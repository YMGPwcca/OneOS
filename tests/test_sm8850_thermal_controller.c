/* Host-only controller tests. Mock providers and cgroup transport, never
 * open real cgroupfs, GPU or vendor frequency interfaces. The actual group
 * primitives have their own filesystem/ACK fixtures. */
#include "../switcher/native/sm8850_thermal_controller.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifdef ONEIOS_RAW_SOURCE_TEST
#include "../switcher/native/sm8850_thermal_source.h"
#include <time.h>
#endif

static unsigned checks;
#define CHECK(x) do { checks++; if (!(x)) { fprintf(stderr, "FAIL line %d: %s\n", __LINE__, #x); exit(1); } } while (0)

static const struct oneios_thermal_identity id = {
    "51ca8a7b-7fe0-4075-be5f-6a9029b8d392",
    "51ca8a7b-7fe0-4075-be5f-6a9029b8d392.123.456",
    "ee7c626acb814d92901a8672dc8169ef"
};
struct fixture {
    struct oneios_thermal_controller c;
    struct oneios_owned_groups g;
    uint64_t now;
#ifdef ONEIOS_RAW_SOURCE_TEST
    bool use_clock;
#endif
    unsigned freq;
    bool owned, gpu_closed, drain_failed, resume_failed, freeze_failed,
        freq_failed, expire_on_thaw;
    char trace[256];
    size_t used;
};
static struct fixture *active;
static void trace(struct fixture *x, char ch)
{
    CHECK(x->used + 1 < sizeof x->trace);
    x->trace[x->used++] = ch; x->trace[x->used] = 0;
}
static void clear_trace(struct fixture *x) { x->used = 0; x->trace[0] = 0; }

int oneios_owned_groups_verify(struct oneios_owned_groups *g, bool frozen)
{
    return g == &active->g && !g->fault && g->freeze_confirmed == frozen ? 0 : -1;
}
int oneios_owned_cpu_set(struct oneios_owned_groups *g, unsigned pct)
{
    CHECK(g == &active->g && active->owned);
    if (g->fault) return -1;
    trace(active, pct > g->cpu_pct ? 'C' : 'c');
    g->cpu_pct = pct;
    return 0;
}
int oneios_owned_freeze(struct oneios_owned_groups *g, unsigned ms)
{
    CHECK(g == &active->g && active->owned && ms <= 2000);
    trace(active, 'F');
    if (active->freeze_failed) { g->fault = true; return -1; }
    g->freeze_confirmed = true;
    return 0;
}
int oneios_owned_thaw(struct oneios_owned_groups *g, unsigned ms)
{
    CHECK(g == &active->g && active->owned && ms <= 2000 && active->gpu_closed);
    trace(active, 'T');
    if (g->fault || !g->freeze_confirmed) return -1;
    g->freeze_confirmed = false;
    if (active->expire_on_thaw) active->now += 3000;
    return 0;
}
static int now_ms(void *ctx, uint64_t *v)
{
#ifdef ONEIOS_RAW_SOURCE_TEST
    if (((struct fixture *)ctx)->use_clock) {
        struct timespec t;
        if (clock_gettime(CLOCK_BOOTTIME,&t)) return -1;
        *v=(uint64_t)t.tv_sec*1000+(uint64_t)t.tv_nsec/1000000;
        return 0;
    }
#endif
    *v=((struct fixture *)ctx)->now; return 0;
}
static int session(void *ctx, const struct oneios_thermal_identity *key)
{
    return ((struct fixture *)ctx)->owned && !strcmp(key->token, id.token) &&
        !strcmp(key->generation, id.generation) && !strcmp(key->boot, id.boot) ? 0 : -1;
}
static int verify_freq(void *ctx, unsigned pct)
{
    struct fixture *x = ctx;
    return x->owned && x->freq == pct ? 0 : -1;
}
static int set_freq(void *ctx, unsigned pct)
{
    struct fixture *x = ctx;
    CHECK(x->owned);
    trace(x, pct > x->freq ? 'V' : 'v');
    if (x->freq_failed) return -1;
    x->freq = pct; return 0;
}
static int quiesce(void *ctx, unsigned ms)
{
    struct fixture *x = ctx;
    CHECK(x->owned && ms <= 2000);
    trace(x, 'Q');
    if (x->drain_failed) return -1;
    x->gpu_closed = true; return 0;
}
static int verify_gpu(void *ctx, bool paused)
{
    return ((struct fixture *)ctx)->gpu_closed == paused ? 0 : -1;
}
static int resume(void *ctx, unsigned ms)
{
    struct fixture *x = ctx;
    CHECK(x->owned && !x->g.freeze_confirmed && x->gpu_closed && ms <= 2000);
    trace(x, 'R');
    if (x->resume_failed) return -1;
    x->gpu_closed = false; return 0;
}
static const struct oneios_thermal_ops ops = {
    now_ms, session, verify_freq, set_freq, quiesce, verify_gpu, resume
};
static void setup(struct fixture *x)
{
    memset(x, 0, sizeof *x); active = x;
    x->owned = true; x->freq = x->g.cpu_pct = 70;
    snprintf(x->g.name, sizeof x->g.name, "oneios_guest.%s", id.token);
    CHECK(!oneios_thermal_controller_init(&x->c, &x->g, &id, &ops, x, 70, 20));
    CHECK(!x->used);
}
static struct oneios_thermal_sample sample(uint64_t seq, int temp)
{
    return (struct oneios_thermal_sample){
        .id = id, .seq = seq, .ms = seq * 1000, .cpu_mc = temp,
        .gpu_mc = 40000, .ddr_mc = 40000, .battery_dc = 300,
        .lrp_dc = 300, .board_ap_dc = 400
    };
}
static enum oneios_thermal_result tick(struct fixture *x, uint64_t seq, int temp)
{
    struct oneios_thermal_sample s = sample(seq, temp);
    x->now = s.ms;
    return oneios_thermal_controller_tick(&x->c, &s);
}
static void normal_and_hard(void)
{
    struct fixture x; setup(&x);
    for (unsigned i = 1; i <= 20; i++) CHECK(tick(&x, i, 44000) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.freq == 100 && x.g.cpu_pct == 100);
    clear_trace(&x);
    CHECK(tick(&x, 21, 70000) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.freq == 90 && x.g.cpu_pct == 90 && !strcmp(x.trace, "cv"));
    CHECK(tick(&x, 22, 80000) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.freq == 20 && x.g.cpu_pct == 10 && x.c.policy.hard);
    CHECK(tick(&x, 23, 70001) == ONEIOS_THERMAL_RUNNING && x.c.policy.hard);
    CHECK(tick(&x, 24, 70000) == ONEIOS_THERMAL_RUNNING && !x.c.policy.hard);
    CHECK(x.freq == 20 && x.g.cpu_pct == 10);
}
static void pause_and_resume(void)
{
    struct fixture x; setup(&x);
    CHECK(tick(&x, 1, 90000) == ONEIOS_THERMAL_PAUSED);
    CHECK(!strcmp(x.trace, "cvQF"));
    CHECK(x.freq == 20 && x.g.cpu_pct == 10 && x.g.freeze_confirmed && x.gpu_closed);
    clear_trace(&x);
    for (unsigned i = 2; i < 6; i++) CHECK(tick(&x, i, 65000) == ONEIOS_THERMAL_PAUSED);
    CHECK(!x.used);
    CHECK(tick(&x, 6, 65000) == ONEIOS_THERMAL_RUNNING);
    CHECK(!strcmp(x.trace, "TR") && !x.g.freeze_confirmed && !x.gpu_closed);
    CHECK(x.freq == 20 && x.g.cpu_pct == 10);
}
static void stale_duplicate_and_wrong_session(void)
{
    struct fixture x; setup(&x);
    CHECK(tick(&x, 1, 44000) == ONEIOS_THERMAL_RUNNING);
    struct oneios_thermal_sample s = sample(1, 44000);
    x.now = 2000;
    CHECK(oneios_thermal_controller_tick(&x.c, &s) == ONEIOS_THERMAL_RUNNING);
    CHECK(!x.used);
    x.now = 3001;
    CHECK(oneios_thermal_controller_tick(&x.c, &s) == ONEIOS_THERMAL_FAULT_QUIESCED);
    clear_trace(&x);
    CHECK(tick(&x, 4, 44000) == ONEIOS_THERMAL_FAULT_QUIESCED && !x.used);

    setup(&x);
    CHECK(tick(&x, 1, 44000) == ONEIOS_THERMAL_RUNNING);
    s.cpu_mc = 80000; x.now = 1000;
    CHECK(oneios_thermal_controller_tick(&x.c, &s) == ONEIOS_THERMAL_FAULT_QUIESCED);

    setup(&x);
    x.owned = false;
    CHECK(tick(&x, 1, 90000) == ONEIOS_THERMAL_FAULT_UNCONFIRMED && !x.used);

    setup(&x); s = sample(1, 44000); s.id.token[0] = 'a'; x.now = s.ms;
    CHECK(oneios_thermal_controller_tick(&x.c, &s) == ONEIOS_THERMAL_FAULT_QUIESCED);
}
static void failure_paths(void)
{
    struct fixture x; setup(&x); x.drain_failed = true;
    CHECK(tick(&x, 1, 90000) == ONEIOS_THERMAL_FAULT_UNCONFIRMED);
    CHECK(x.g.freeze_confirmed && !x.gpu_closed);
    clear_trace(&x);
    CHECK(tick(&x, 2, 40000) == ONEIOS_THERMAL_FAULT_UNCONFIRMED && !x.used);

    setup(&x); x.freeze_failed = true;
    CHECK(tick(&x, 1, 90000) == ONEIOS_THERMAL_FAULT_UNCONFIRMED);
    CHECK(!x.g.freeze_confirmed && x.gpu_closed);

    setup(&x); x.freq = 90; /* readback drift: no write against an unverified vote */
    CHECK(tick(&x, 1, 44000) == ONEIOS_THERMAL_FAULT_QUIESCED);
    CHECK(x.freq == 90 && !strchr(x.trace, 'v') && !strchr(x.trace, 'V'));

    setup(&x); x.freq_failed = true;
    CHECK(tick(&x, 1, 80000) == ONEIOS_THERMAL_FAULT_QUIESCED);
    CHECK(x.g.freeze_confirmed && x.freq == 70);

    for (unsigned kind = 0; kind < 2; kind++) {
        setup(&x);
        CHECK(tick(&x, 1, 90000) == ONEIOS_THERMAL_PAUSED);
        for (unsigned i = 2; i < 6; i++) CHECK(tick(&x, i, 65000) == ONEIOS_THERMAL_PAUSED);
        x.resume_failed = kind == 0; x.expire_on_thaw = kind == 1;
        clear_trace(&x);
        CHECK(tick(&x, 6, 65000) == ONEIOS_THERMAL_FAULT_QUIESCED);
        CHECK(x.g.freeze_confirmed && x.gpu_closed);
        CHECK(strchr(x.trace, 'T') && strchr(x.trace, 'F'));
        if (kind) CHECK(!strchr(x.trace, 'R'));
    }
}
static void refusal_and_missing(void)
{
    struct fixture x; setup(&x);
    struct oneios_thermal_controller c;
    struct oneios_thermal_ops incomplete = ops; incomplete.frequency_set = NULL;
    CHECK(oneios_thermal_controller_init(&c, &x.g, &id, &incomplete, &x, 70, 20) != 0);
    CHECK(oneios_thermal_controller_tick(&c, NULL) == ONEIOS_THERMAL_REFUSED);
    CHECK(!x.used);
    CHECK(oneios_thermal_controller_tick(&x.c, NULL) == ONEIOS_THERMAL_FAULT_QUIESCED);
}

static void setup_stock_policy(struct fixture *x, bool interactive)
{
    memset(x, 0, sizeof *x); active = x;
    x->owned = true; x->freq = 73; x->g.cpu_pct = 100;
    snprintf(x->g.name, sizeof x->g.name, "oneios_guest.%s", id.token);
    if (interactive) CHECK(!setenv("ONEIOS_STOCK_CPU_POLICY", "interactive-v1", 1));
    else CHECK(!unsetenv("ONEIOS_STOCK_CPU_POLICY"));
    struct oneios_thermal_ops stock = ops;
    stock.frequency_verify = NULL; stock.frequency_set = NULL;
    CHECK(!oneios_thermal_controller_init_stock(&x->c, &x->g, &id, &stock, x));
    CHECK(x->c.stock_managed && !x->c.freq_applied && !x->used);
    CHECK(x->c.stock_interactive == interactive);
}
static void setup_stock_v2(struct fixture *x)
{
    memset(x, 0, sizeof *x); active = x;
    x->owned = true; x->freq = 73; x->g.cpu_pct = 35;
    snprintf(x->g.name, sizeof x->g.name, "oneios_guest.%s", id.token);
    CHECK(!setenv("ONEIOS_STOCK_CPU_POLICY", "interactive-v2", 1));
    struct oneios_thermal_ops stock = ops;
    stock.frequency_verify = NULL; stock.frequency_set = NULL;
    CHECK(!oneios_thermal_controller_init_stock(&x->c, &x->g, &id, &stock, x));
    CHECK(x->c.stock_managed && x->c.stock_graduated && !x->c.stock_interactive);
    x->c.policy.cpu_pct = 35;
    x->g.cpu_pct = 35;
}
static void setup_stock(struct fixture *x) { setup_stock_policy(x, false); }
static enum oneios_thermal_result stock_tick(struct fixture *x, uint64_t seq, int temp, int sev)
{
    struct oneios_thermal_sample raw = sample(seq, temp);
    struct oneios_thermal_native_sample native = {id, seq, raw.ms, sev};
    x->now = raw.ms;
    return oneios_thermal_controller_tick_stock(&x->c, &raw, sev < 0 ? NULL : &native);
}
static void stock_native_and_raw(void)
{
    struct fixture x; setup_stock(&x);
    CHECK(stock_tick(&x, 1, 65000, 2) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 60 && x.freq == 73 && !strcmp(x.trace, "c"));
    CHECK(stock_tick(&x, 2, 65000, 3) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 25 && x.freq == 73);
    CHECK(stock_tick(&x, 3, 80000, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 10 && x.c.policy.hard && x.freq == 73);
    CHECK(stock_tick(&x, 4, 70001, 0) == ONEIOS_THERMAL_RUNNING && x.c.policy.hard);
    CHECK(stock_tick(&x, 5, 70000, 0) == ONEIOS_THERMAL_RUNNING && !x.c.policy.hard);
    clear_trace(&x);
    for (unsigned i=6; i<22; i++) CHECK(stock_tick(&x, i, 45000, -1) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 10 && !x.used); // HAL loss cannot authorize recovery.
    for (unsigned i=22; i<=60; i++) CHECK(stock_tick(&x, i, 44000, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct > 40 && x.freq == 73 && !strchr(x.trace,'V') && !strchr(x.trace,'v'));

    setup_stock(&x);
    CHECK(stock_tick(&x, 1, 95000, -1) == ONEIOS_THERMAL_PAUSED);
    CHECK(x.g.cpu_pct == 10 && !strcmp(x.trace, "cQF"));
    clear_trace(&x);
    for (unsigned i=2; i<=10; i++) CHECK(stock_tick(&x, i, 64000, -1) == ONEIOS_THERMAL_PAUSED);
    CHECK(!x.used);
    for (unsigned i=11; i<15; i++) CHECK(stock_tick(&x, i, 64000, 0) == ONEIOS_THERMAL_PAUSED);
    CHECK(stock_tick(&x, 15, 64000, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(!strcmp(x.trace, "TR") && x.freq == 73);

    setup_stock(&x);
    CHECK(stock_tick(&x, 1, 55000, 4) == ONEIOS_THERMAL_PAUSED);
    CHECK(x.g.cpu_pct == 10 && x.freq == 73 && !strcmp(x.trace,"cQF"));
    CHECK(stock_tick(&x, 2, 55000, 3) == ONEIOS_THERMAL_PAUSED);
    CHECK(oneios_thermal_controller_tick(&x.c, NULL) == ONEIOS_THERMAL_FAULT_QUIESCED);
    CHECK(x.freq == 73);
}
static enum oneios_thermal_result stock_tick_ms(struct fixture *x, uint64_t seq,
                                                uint64_t ms, int temp, int sev)
{
    struct oneios_thermal_sample raw = sample(seq, temp);
    struct oneios_thermal_native_sample native = {id, seq, ms, sev};
    raw.ms = ms;
    x->now = ms;
    return oneios_thermal_controller_tick_stock(&x->c, &raw, sev < 0 ? NULL : &native);
}
/* Replay the Control A shape: the stock owner starts at 10% demand, the
 * generic cool path raises it in 5-point steps, and a fresh rising CPU
 * sample below 70 C triggers the two-sample forecast and drops it to 10.
 * The exact predicate is production source; this test never changes it. */
static void stock_predictive_quota_replay(void)
{
    struct fixture x; setup_stock(&x);
    x.g.cpu_pct = 10;
    x.c.policy.cpu_pct = 10;
    uint64_t seq = 1, ms = 1000;
    for (unsigned i = 0; i < 60; i++, seq++, ms += 100)
        CHECK(stock_tick_ms(&x, seq, ms, 44000, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct > 10 && x.g.cpu_pct <= 35);
    CHECK(!x.c.paused && !x.c.fault);
    clear_trace(&x);
    CHECK(stock_tick_ms(&x, seq++, ms, 60000, 0) == ONEIOS_THERMAL_RUNNING); ms += 100;
    CHECK(x.g.cpu_pct == 10 && !x.c.paused && !x.c.fault);
    CHECK(strchr(x.trace, 'c') != NULL);
    CHECK(stock_tick_ms(&x, seq++, ms, 66000, 0) == ONEIOS_THERMAL_RUNNING); ms += 100;
    CHECK(x.g.cpu_pct == 10 && !x.c.paused && !x.c.fault);
    /* At the target, without a rising pair, the 10% demand is sustained. */
    for (unsigned i = 0; i < 100; i++, seq++, ms += 100)
        CHECK(stock_tick_ms(&x, seq, ms, 65000, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 10 && !x.c.paused && !x.c.fault);
    /* Repeated cooling and fresh approach produce the observed oscillation,
     * but never a pause, a fault, or an increase above the qualified band. */
    unsigned drops = 0;
    for (unsigned cycle = 0; cycle < 4; cycle++) {
        for (unsigned i = 0; i < 60; i++, seq++, ms += 100)
            CHECK(stock_tick_ms(&x, seq, ms, 44000, 0) == ONEIOS_THERMAL_RUNNING);
        CHECK(x.g.cpu_pct > 10);
        CHECK(stock_tick_ms(&x, seq++, ms, 60000, 0) == ONEIOS_THERMAL_RUNNING); ms += 100;
        CHECK(stock_tick_ms(&x, seq++, ms, 66000, 0) == ONEIOS_THERMAL_RUNNING); ms += 100;
        CHECK(x.g.cpu_pct == 10 && !x.c.paused && !x.c.fault);
        drops++;
    }
    CHECK(drops == 4);
}

static enum oneios_thermal_result stock_tick_v2_raw(
    struct fixture *x, uint64_t seq, uint64_t ms, int cpu, int gpu,
    int battery, int lrp, int board, int sev)
{
    struct oneios_thermal_sample raw = sample(seq, cpu);
    raw.ms = ms;
    raw.gpu_mc = gpu;
    raw.battery_dc = battery;
    raw.lrp_dc = lrp;
    raw.board_ap_dc = board;
    struct oneios_thermal_native_sample native = {id, seq, ms, sev};
    x->now = ms;
    return oneios_thermal_controller_tick_stock(&x->c, &raw, sev < 0 ? NULL : &native);
}

/* A stricter raw auxiliary cap must win over the graduated floor. */
static void stock_v2_auxiliary_precedence(void)
{
    static const unsigned limits[][4] = {
        {340,370,450,40}, {370,400,500,28}, {400,430,550,18},
        {420,450,600,12}, {440,470,650,10}
    };
    for (unsigned i = 0; i < sizeof limits / sizeof limits[0]; i++) {
        for (unsigned field = 0; field < 3; field++) {
            struct fixture x;
            setup_stock_v2(&x);
            x.g.cpu_pct = 50; x.c.policy.cpu_pct = 50;
            struct oneios_thermal_sample raw = sample(1, 70200);
            raw.gpu_mc = 40000;
            raw.battery_dc = field == 0 ? (int)limits[i][0] : 300;
            raw.lrp_dc = field == 1 ? (int)limits[i][1] : 300;
            raw.board_ap_dc = field == 2 ? (int)limits[i][2] : 400;
            struct oneios_thermal_native_sample native = {id, 1, raw.ms, 0};
            x.now = raw.ms;
            CHECK(oneios_thermal_controller_tick_stock(&x.c, &raw, &native) == ONEIOS_THERMAL_RUNNING);
            CHECK((unsigned)x.g.cpu_pct == (limits[i][3] < 40 ? limits[i][3] : 40));

            /* The same auxiliary ceiling must apply to a predictive cut. */
            setup_stock_v2(&x);
            x.g.cpu_pct = 70; x.c.policy.cpu_pct = 70;
            CHECK(stock_tick_v2_raw(&x, 1, 1000, 64000, 40000, 300, 300, 400, 0) == ONEIOS_THERMAL_RUNNING);
            CHECK(stock_tick_v2_raw(&x, 2, 1100, 68000, 40000,
                  field == 0 ? (int)limits[i][0] : 300,
                  field == 1 ? (int)limits[i][1] : 300,
                  field == 2 ? (int)limits[i][2] : 400, 0) == ONEIOS_THERMAL_RUNNING);
            CHECK((unsigned)x.g.cpu_pct == (limits[i][3] < 50 ? limits[i][3] : 50));
        }
    }
}

static void stock_v2_hard_precedence(void)
{
    for (unsigned gpu = 0; gpu < 2; gpu++) {
        struct fixture x; setup_stock_v2(&x);
        x.g.cpu_pct = 50; x.c.policy.cpu_pct = 50;
        struct oneios_thermal_sample raw = sample(1, 70200);
        raw.gpu_mc = gpu ? 82000 : 40000;
        raw.ddr_mc = gpu ? 40000 : 82000;
        raw.board_ap_dc = 400;
        struct oneios_thermal_native_sample native = {id, 1, raw.ms, 0};
        x.now = raw.ms;
        CHECK(oneios_thermal_controller_tick_stock(&x.c, &raw, &native) == ONEIOS_THERMAL_RUNNING);
        CHECK(x.g.cpu_pct == 10 && x.c.policy.hard && !x.c.paused);
    }

    /* Hard latch remains hard while any junction is still above 70 C. */
    struct fixture x; setup_stock_v2(&x);
    x.g.cpu_pct = 50; x.c.policy.cpu_pct = 50;
    CHECK(stock_tick_v2_raw(&x, 1, 1000, 70200, 82000, 300, 300, 400, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 10 && x.c.policy.hard);
    CHECK(stock_tick_v2_raw(&x, 2, 2000, 70200, 40000, 300, 300, 400, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 10 && x.c.policy.hard);
    CHECK(stock_tick_v2_raw(&x, 3, 3000, 68000, 40000, 300, 300, 400, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(!x.c.policy.hard && x.g.cpu_pct == 10);
}

static void stock_v2_floor_and_no_raise(void)
{
    static const struct { unsigned current, expected; } cases[] = {
        {20, 10}, {25, 25}, {26, 25}, {30, 25}, {34, 25},
        {35, 25}, {36, 26}, {40, 30}, {50, 40}
    };
    for (unsigned i = 0; i < sizeof cases / sizeof cases[0]; i++) {
        struct fixture x; setup_stock_v2(&x);
        x.g.cpu_pct = cases[i].current; x.c.policy.cpu_pct = cases[i].current;
        CHECK(stock_tick_v2_raw(&x, 1, 1000, 70200, 40000, 300, 300, 400, 0) == ONEIOS_THERMAL_RUNNING);
        CHECK(x.g.cpu_pct == cases[i].expected);
    }
}

/* v2 must inherit v1's two-sample slope filter; a single spike is filtered,
 * while two consecutive rises may reduce gradually. */
static void stock_v2_predictive_filter(void)
{
    struct fixture x; setup_stock_v2(&x);
    x.g.cpu_pct = 70; x.c.policy.cpu_pct = 70;
    CHECK(stock_tick_v2_raw(&x, 1, 1000, 60000, 40000, 300, 300, 400, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(stock_tick_v2_raw(&x, 2, 1100, 64000, 40000, 300, 300, 400, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 70 && x.c.stock_rise_streak == 1);
    CHECK(stock_tick_v2_raw(&x, 3, 1200, 68000, 40000, 300, 300, 400, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 50 && x.c.stock_rise_streak >= 2);

    setup_stock_v2(&x);
    x.g.cpu_pct = 30; x.c.policy.cpu_pct = 30;
    CHECK(stock_tick_v2_raw(&x, 1, 1000, 70200, 40000, 300, 300, 400, -1) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 20); /* missing HAL telemetry cannot restore a floor */
    setup_stock_v2(&x);
    x.g.cpu_pct = 50; x.c.policy.cpu_pct = 50;
    CHECK(stock_tick_v2_raw(&x, 1, 1000, 70200, 40000, 300, 300, 400, 4) == ONEIOS_THERMAL_PAUSED);
    CHECK(x.g.cpu_pct == 10 && x.c.paused);
}

/* interactive-v2 keeps the 70C target but reduces measured demand in
 * graduated steps instead of synchronizing every vCPU into 10% at the first
 * sample at or above 70C. The v1 measured cut remains the negative control. */
static void stock_graduated_policy(void)
{
    struct fixture x; setup_stock_v2(&x);
    CHECK(stock_tick_ms(&x, 1, 1000, 70200, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 25 && !x.c.paused && !x.c.fault);
    CHECK(stock_tick_ms(&x, 2, 1100, 71000, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 25 && !x.c.paused && !x.c.fault);
    CHECK(stock_tick_ms(&x, 3, 1200, 71800, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 25 && !x.c.paused && !x.c.fault);
    CHECK(stock_tick_ms(&x, 4, 1300, 75000, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 20 && !x.c.paused && !x.c.fault);
    CHECK(stock_tick_ms(&x, 5, 1400, 80000, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 10 && x.c.policy.hard && !x.c.paused);

    setup_stock_v2(&x);
    CHECK(stock_tick(&x, 1, 55000, 4) == ONEIOS_THERMAL_PAUSED);
    CHECK(x.g.cpu_pct == 10 && x.g.freeze_confirmed && x.gpu_closed);

    /* The existing v1 measured path remains the 10% negative control. */
    setup_stock_policy(&x, true);
    x.g.cpu_pct = 35; x.c.policy.cpu_pct = 35;
    CHECK(stock_tick_ms(&x, 1, 1000, 70200, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 10 && !x.c.paused && !x.c.fault);
}

/* The opt-in candidate must keep the 70C target and the hard/native paths,
 * but it must not return to 10% on a single predictive sample or oscillate
 * between 10% and 35% during sustained moderate load. The production
 * selector is read once by controller init; this test sets the exact env
 * string and otherwise uses the same mocked providers as the baseline. */
static void stock_interactive_policy(void)
{
    struct fixture x; setup_stock_policy(&x, true);
    /* Two consecutive rising samples are required. One rise is filtered. */
    CHECK(stock_tick_ms(&x, 1, 1000, 60000, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 100);
    CHECK(stock_tick_ms(&x, 2, 1100, 64000, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 100 && !x.c.paused && !x.c.fault);
    /* The second consecutive rise reduces gradually by 20 points. */
    CHECK(stock_tick_ms(&x, 3, 1200, 68000, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 80 && !x.c.paused && !x.c.fault);
    /* Another projected rise reduces again; it never jumps to 10%. */
    CHECK(stock_tick_ms(&x, 4, 1300, 69000, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 60 && !x.c.paused && !x.c.fault);
    /* The measured target remains an immediate 10% cut. */
    CHECK(stock_tick_ms(&x, 5, 1400, 70000, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 10 && !x.c.paused && !x.c.fault);
    /* A single sampled rise after the cut does not authorize a new drop. */
    CHECK(stock_tick_ms(&x, 6, 1500, 64000, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 10 && !x.c.paused && !x.c.fault);
    /* Native severity and raw severe remain fail-closed, not candidate
     * exceptions. */
    setup_stock_policy(&x, true);
    CHECK(stock_tick(&x, 1, 55000, 4) == ONEIOS_THERMAL_PAUSED);
    CHECK(x.g.cpu_pct == 10 && x.g.freeze_confirmed && x.gpu_closed);
    setup_stock_policy(&x, false);
    CHECK(stock_tick_ms(&x, 1, 1000, 60000, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(stock_tick_ms(&x, 2, 1100, 66000, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 10); /* serialized baseline negative control */
}
/* The 27 predictive markers in the latest physical stock-owner.log, in
 * order, as (previous_cpu_mc, cpu_mc). Replaying them through the actual
 * production controller must not authorize a full 10% cut merely because
 * the forecast crossed the 70C target; the interactive-v1 candidate must
 * stay at or above its 50% predictive floor and must not pause or fault. */
static const unsigned observed_pairs[][2] = {
    {60600, 62900}, {59800, 65200}, {57600, 62300}, {56300, 60000},
    {58800, 62300}, {54400, 60700}, {57100, 62900}, {58300, 61900},
    {57600, 61100}, {59400, 62500}, {55700, 60000}, {56300, 60700},
    {56800, 60700}, {54900, 61500}, {59000, 62300}, {57100, 60300},
    {53200, 60300}, {56000, 61700}, {58400, 61500}, {56100, 60300},
    {62900, 65200}, {54800, 61500}, {58300, 61400}, {58400, 63900},
    {54100, 60000}, {60200, 63700}, {58400, 62900}
};

static void stock_observed_predictive_replay(void)
{
    struct fixture x; setup_stock_policy(&x, true);
    uint64_t seq = 1, ms = 1000;
    for (unsigned i = 0; i < sizeof observed_pairs / sizeof observed_pairs[0]; i++) {
        CHECK(stock_tick_ms(&x, seq++, ms, (int)observed_pairs[i][0], 0) == ONEIOS_THERMAL_RUNNING);
        ms += 100;
        CHECK(stock_tick_ms(&x, seq++, ms, (int)observed_pairs[i][1], 0) == ONEIOS_THERMAL_RUNNING);
        ms += 100;
        CHECK(!x.c.paused && !x.c.fault);
        CHECK(x.g.cpu_pct >= 50);
    }
    CHECK(x.g.cpu_pct >= 50);
}

static void stock_target_and_spike(void)
{
    struct fixture x; setup_stock(&x);
    CHECK(stock_tick(&x, 1, 49000, 0) == ONEIOS_THERMAL_RUNNING);
    clear_trace(&x);
    CHECK(stock_tick(&x, 2, 65600, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 10 && !x.c.paused && !x.c.fault);
    CHECK(!strcmp(x.trace, "c"));
    clear_trace(&x);
    CHECK(stock_tick(&x, 3, 70000, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(stock_tick(&x, 4, 79000, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 10 && !x.used);
    CHECK(stock_tick(&x, 5, 93800, 0) == ONEIOS_THERMAL_PAUSED);
    CHECK(!strcmp(x.trace, "QF") && x.c.paused && !x.c.fault);
    clear_trace(&x);
    for (unsigned i=6; i<10; ++i)
        CHECK(stock_tick(&x, i, 64000, 0) == ONEIOS_THERMAL_PAUSED);
    CHECK(stock_tick(&x, 10, 64000, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(!strcmp(x.trace, "TR") && !x.c.fault && x.g.cpu_pct == 10);
    for (unsigned i=11; i<=60; ++i)
        CHECK(stock_tick(&x, i, 44000, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct > 40 && x.freq == 73);
    setup_stock(&x);
    CHECK(stock_tick(&x, 1, 70000, 0) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 10 && !strcmp(x.trace, "c"));
    setup_stock(&x);
    x.drain_failed = true;
    CHECK(stock_tick(&x, 1, 93800, 0) == ONEIOS_THERMAL_FAULT_UNCONFIRMED);
    CHECK(x.c.fault && x.g.cpu_pct == 10);
}
static void stock_identity_and_refusal(void)
{
    struct fixture x; setup_stock(&x);
    struct oneios_thermal_controller c;
    struct oneios_thermal_ops mixed = ops;
    CHECK(oneios_thermal_controller_init_stock(&c, &x.g, &id, &mixed, &x) != 0);
    mixed.frequency_set = NULL;
    CHECK(oneios_thermal_controller_init_stock(&c, &x.g, &id, &mixed, &x) != 0);
    CHECK(stock_tick(&x, 1, 65000, 3) == ONEIOS_THERMAL_RUNNING);
    clear_trace(&x);
    for (uint64_t i=2; i<20; i++) {
        struct oneios_thermal_sample raw = sample(i, 44000);
        struct oneios_thermal_native_sample stale = {id, 1, 1000, 0};
        x.now = raw.ms;
        CHECK(oneios_thermal_controller_tick_stock(&x.c, &raw, &stale) == ONEIOS_THERMAL_RUNNING);
    }
    CHECK(x.g.cpu_pct == 25 && !x.used); // stale or conflicting native replay
    struct oneios_thermal_sample hot = sample(20, 80000);
    struct oneios_thermal_native_sample wrong = {id,20,hot.ms,0};
    wrong.id.token[0] = 'a'; x.now = hot.ms;
    CHECK(oneios_thermal_controller_tick_stock(&x.c, &hot, &wrong) == ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct == 10 && x.freq == 73);
    CHECK(oneios_thermal_controller_tick(&x.c, NULL) == ONEIOS_THERMAL_FAULT_QUIESCED);
    CHECK(x.freq == 73 && !strchr(x.trace,'v') && !strchr(x.trace,'V'));
    setup(&x);
    CHECK(oneios_thermal_controller_tick_stock(&x.c, &hot, &wrong) == ONEIOS_THERMAL_REFUSED);
}

#ifdef ONEIOS_RAW_SOURCE_TEST
static void fixture_write(const char *root,const char *rel,const char *value)
{
    char path[1024];
    int n=snprintf(path,sizeof path,"%s%s",root,rel);
    CHECK(n>0 && (size_t)n<sizeof path);
    FILE *f=fopen(path,"w"); CHECK(f);
    CHECK(fputs(value,f)>=0 && fclose(f)==0);
}
static void stock_source_fixture(const char *root)
{
    struct fixture x; setup_stock(&x); x.use_clock=true;
    struct oneios_raw_source src;
    struct oneios_thermal_sample s={0};
    CHECK(oneios_raw_source_open(&src,&id)!=0);
    CHECK(!oneios_raw_source_fixture(&src,&id,root));
    CHECK(!oneios_raw_source_read(&src,&s) && s.seq==1 &&
          s.cpu_mc==45000 && s.gpu_mc==42000 && s.ddr_mc==40000 &&
          s.battery_dc==300 && s.lrp_dc==300 && s.board_ap_dc==400);
    CHECK(oneios_stock_source_tick(&src,&x.c,NULL)==ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct==100 && x.freq==73 && !x.used);
    fixture_write(root,"/sys/class/thermal/thermal_zone2/temp","80000\n");
    CHECK(oneios_stock_source_tick(&src,&x.c,NULL)==ONEIOS_THERMAL_RUNNING);
    CHECK(x.g.cpu_pct==10 && x.c.policy.hard && x.freq==73);
    fixture_write(root,"/sys/class/thermal/thermal_zone2/temp","104800\n");
    CHECK(oneios_stock_source_tick(&src,&x.c,NULL)==ONEIOS_THERMAL_PAUSED);
    CHECK(x.g.freeze_confirmed && x.gpu_closed && x.freq==73);
    uint64_t seq=src.seq;
    fixture_write(root,"/sys/class/thermal/thermal_zone2/type","cpu-wrong\n");
    CHECK(oneios_raw_source_read(&src,&s)!=0 && src.seq==seq);
    CHECK(oneios_stock_source_tick(&src,&x.c,NULL)==ONEIOS_THERMAL_FAULT_QUIESCED);
    CHECK(x.g.freeze_confirmed && x.gpu_closed && x.freq==73);
    fixture_write(root,"/sys/class/thermal/thermal_zone2/type","cpu-1\n");
    fixture_write(root,"/sys/class/thermal/thermal_zone2/temp","45000\n45000\n");
    CHECK(oneios_raw_source_read(&src,&s)!=0 && src.seq==seq);
    fixture_write(root,"/sys/class/thermal/thermal_zone2/temp","45000\n");
    fixture_write(root,"/proc/sys/kernel/random/boot_id","wrong\n");
    CHECK(oneios_raw_source_read(&src,&s)!=0 && src.seq==seq);
    fixture_write(root,"/proc/sys/kernel/random/boot_id","51ca8a7b-7fe0-4075-be5f-6a9029b8d392\n");
    const char *manifest="/data/adb/oneios-m3q-framework/thermal.guard.manifest";
    fixture_write(root,manifest,"v1 51ca8a7b-7fe0-4075-be5f-6a9029b8d392 3\nz 2 cpu-1 cpu\nz 2 gpuss-0 gpu\nz 4 ddr ddr\n");
    CHECK(oneios_raw_source_fixture(&src,&id,root)!=0 && !src.ready);
    printf("STOCK_SOURCE_CONTROLLER=PASS checks=%u DEVICE_ACCESS=NONE\n",checks);
}
#endif

/* Batch interface used ONLY by the host parity test. A trajectory starts
 * with three explicit budgets, followed by valid sample rows. */
static int policy_trace(void)
{
    struct oneios_thermal_policy p = {0};
    if (scanf("%u %u %u", &p.freq_pct, &p.cpu_pct, &p.floor_pct) != 3) return 2;
    struct oneios_thermal_sample s = {0};
    int n;
    while ((n = scanf("%" SCNu64 " %" SCNu64 " %d %d %d %d %d %d",
                     &s.seq, &s.ms, &s.cpu_mc, &s.gpu_mc, &s.ddr_mc,
                     &s.battery_dc, &s.lrp_dc, &s.board_ap_dc)) == 8) {
        enum oneios_thermal_action a = oneios_thermal_policy_step(&p, &s);
        const char *label;
        switch (a) {
        case ONEIOS_THERMAL_DUPLICATE: label = "NO_NEW_SAMPLE"; break;
        case ONEIOS_THERMAL_COOL: label = "COOL"; break;
        case ONEIOS_THERMAL_HOLD: label = "HOLD"; break;
        case ONEIOS_THERMAL_SOFT: label = "SOFT"; break;
        case ONEIOS_THERMAL_HARD: label = "HARD"; break;
        case ONEIOS_THERMAL_RECOVERY_MINIMUM: label = "RECOVERY_MINIMUM"; break;
        case ONEIOS_THERMAL_QUIESCE: label = "QUIESCE_TEMPERATURE"; break;
        case ONEIOS_THERMAL_RESUME_MINIMUM: label = "RESUME_MINIMUM"; break;
        default: return 2;
        }
        printf("%s %u %u %d %d %u %" PRIu64 " %" PRIu64 " %" PRIu64 "\n",
            label, p.freq_pct, p.cpu_pct, (int)p.hard, (int)p.paused,
            p.cool_samples, p.last_seq, p.last_ms, p.last_change_ms);
    }
    return n == EOF ? 0 : 2;
}

int main(int argc, char **argv)
{
#ifdef ONEIOS_RAW_SOURCE_TEST
    if (argc == 3 && !strcmp(argv[1],"--source-fixture")) {
        stock_source_fixture(argv[2]); return 0;
    }
#endif
    if (argc == 2 && !strcmp(argv[1], "--policy")) return policy_trace();
    if (argc != 1) return 2;
    normal_and_hard(); pause_and_resume(); stale_duplicate_and_wrong_session();
    failure_paths(); refusal_and_missing();
    stock_native_and_raw(); stock_predictive_quota_replay(); stock_interactive_policy();
    stock_graduated_policy();
    stock_v2_auxiliary_precedence();
    stock_v2_hard_precedence();
    stock_v2_floor_and_no_raise();
    stock_v2_predictive_filter();
    stock_observed_predictive_replay();
    stock_target_and_spike(); stock_identity_and_refusal();
    printf("THERMAL_CONTROLLER=PASS checks=%u DEVICE_ACCESS=NONE\n", checks);
    return 0;
}
