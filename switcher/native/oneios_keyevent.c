/* Independent recovery volume-key event reader. No grabs, no writes to evdev.
 * Android getevent can spin on POLLERR/POLLHUP without POLLIN. Reopen only
 * after a real delay; the independent EVIOCGKEY polling path remains intact.
 * Output is the existing getevent -lq volume-key subset.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <poll.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define KEY_BYTES (KEY_MAX / 8 + 1)

static void pause_ms(long ms) {
    struct timespec ts = {ms / 1000, (ms % 1000) * 1000000};
    while (nanosleep(&ts, &ts) < 0 && errno == EINTR) {}
}

static int bit(const unsigned char *bits, unsigned key) {
    return (bits[key / 8] >> (key % 8)) & 1;
}

static int event_path(const char *path) {
    const char prefix[] = "/dev/input/event";
    if (strncmp(path, prefix, sizeof(prefix) - 1) != 0) return 0;
    const char *p = path + sizeof(prefix) - 1;
    return *p && p[strspn(p, "0123456789")] == '\0';
}

static int open_keys(const char *path, unsigned char *keys) {
    int fd = open(path, O_RDONLY | O_NONBLOCK | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) return -1;
    struct stat st;
    memset(keys, 0, KEY_BYTES);
    if (fstat(fd, &st) < 0 || !S_ISCHR(st.st_mode) ||
        ioctl(fd, EVIOCGBIT(EV_KEY, KEY_BYTES), keys) < 0 ||
        (!bit(keys, KEY_VOLUMEUP) && !bit(keys, KEY_VOLUMEDOWN))) {
        close(fd);
        return -1;
    }
    return fd;
}

/* -1: bad descriptor/device; 0: idle; 1: readable. Errors win even
 * if POLLIN is also set. Never loop on a disconnected descriptor. */
static int wait_event(int fd, int timeout_ms) {
    struct pollfd p = { .fd = fd, .events = POLLIN };
    int n = poll(&p, 1, timeout_ms);
    if (n < 0) return errno == EINTR ? 0 : -1;
    if (!n) return 0;
    if (p.revents & (POLLERR | POLLHUP | POLLNVAL)) return -1;
    return (p.revents & POLLIN) ? 1 : -1;
}

static const char *key_name(unsigned code) {
    switch (code) {
    case KEY_VOLUMEUP: return "KEY_VOLUMEUP";
    case KEY_VOLUMEDOWN: return "KEY_VOLUMEDOWN";
    default: return NULL;
    }
}

static const char *key_value(int value) {
    return value == 0 ? "UP" : value == 1 ? "DOWN" : NULL;
}

static int emit(unsigned code, int value, unsigned char *down) {
    const char *name = key_name(code), *state = key_value(value);
    if (!name || !state) return 0;
    if (printf("EV_KEY %s %s\n", name, state) < 0 || fflush(stdout) == EOF) return -1;
    unsigned char mask = (unsigned char)(1u << (code % 8));
    if (value) down[code / 8] |= mask;
    else down[code / 8] &= (unsigned char)~mask;
    return 0;
}

/* A dropped evdev queue invalidates event history. Resample the supported
 * keys after SYN_REPORT. A failed resample is a device failure. */
static int resync(int fd, const unsigned char *keys, unsigned char *down) {
    unsigned char state[KEY_BYTES] = {0};
    if (ioctl(fd, EVIOCGKEY(sizeof(state)), state) < 0) return 1;
    const unsigned codes[] = {KEY_VOLUMEUP, KEY_VOLUMEDOWN};
    for (unsigned i = 0; i < sizeof(codes) / sizeof(codes[0]); ++i) {
        unsigned k = codes[i];
        if (bit(keys, k) && emit(k, bit(state, k), down) < 0) return -1;
    }
    return 0;
}

static int stream(int fd, const unsigned char *keys, unsigned char *down) {
    int dropped = 0;
    for (;;) {
        int ready = wait_event(fd, -1);
        if (ready < 0) return 1;
        if (!ready) continue;
        struct input_event events[32];
        ssize_t n = read(fd, events, sizeof(events));
        if (n < 0 && errno == EINTR) continue;
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            pause_ms(10); /* bound even a driver that keeps returning false readiness */
            continue;
        }
        if (n <= 0 || n % (ssize_t)sizeof(events[0])) return 1;
        for (size_t i = 0; i < (size_t)n / sizeof(events[0]); ++i) {
            const struct input_event *e = &events[i];
            if (e->type == EV_SYN && e->code == SYN_DROPPED) {
                dropped = 1;
                continue;
            }
            if (dropped) {
                if (e->type == EV_SYN && e->code == SYN_REPORT) {
                    dropped = 0;
                    int r = resync(fd, keys, down);
                    if (r) return r;
                }
                continue;
            }
            if (e->type == EV_KEY && key_name(e->code) && bit(keys, e->code) &&
                emit(e->code, e->value, down) < 0) return -1;
        }
    }
}

static int self_test(void) {
    int p[2];
    if (pipe(p)) return 1;
    if (wait_event(p[0], 0) != 0 || write(p[1], "x", 1) != 1 ||
        wait_event(p[0], 0) != 1) return 1;
    close(p[1]);
    /* POLLIN | POLLHUP must not be treated as normal readability. */
    if (wait_event(p[0], 0) != -1) return 1;
    close(p[0]);
    if (wait_event(p[0], 0) != -1 ||
        !event_path("/dev/input/event13") || event_path("/dev/input/event") ||
        event_path("/dev/input/event13/other") || event_path("/dev/input/../input/event0") ||
        !key_name(KEY_VOLUMEUP) || !key_name(KEY_VOLUMEDOWN) ||
        key_name(KEY_POWER) || key_value(2) || !key_value(0) || !key_value(1)) return 1;
    puts("KEYEVENT_SELFTEST=PASS");
    return 0;
}

int main(int argc, char **argv) {
    if (argc == 2 && !strcmp(argv[1], "--self-test")) return self_test();
    int probe = argc == 3 && !strcmp(argv[1], "--probe");
    if ((!probe && argc != 2) || !event_path(argv[probe ? 2 : 1])) return 2;
    const char *path = argv[probe ? 2 : 1];
    int unavailable = 0;
    for (;;) {
        unsigned char keys[KEY_BYTES], down[KEY_BYTES] = {0};
        int fd = open_keys(path, keys);
        if (probe) {
            if (fd < 0) return 1;
            close(fd);
            return 0;
        }
        if (fd < 0) {
            if (!unavailable) fprintf(stderr, "keyevent: %s unavailable; retrying with 1s backoff\n", path);
            unavailable = 1;
        } else {
            if (unavailable) fprintf(stderr, "keyevent: %s reopened\n", path);
            unavailable = 0;
            int r = stream(fd, keys, down);
            close(fd);
            if (r < 0) return 1;
            /* Never leave a delivered DOWN stuck after disconnect. The
             * separate state poll still detects chords across devices. */
            if ((bit(down, KEY_VOLUMEUP) && emit(KEY_VOLUMEUP, 0, down) < 0) ||
                (bit(down, KEY_VOLUMEDOWN) && emit(KEY_VOLUMEDOWN, 0, down) < 0)) return 1;
            fprintf(stderr, "keyevent: %s read/poll failed; retrying with 1s backoff\n", path);
            unavailable = 1;
        }
        pause_ms(1000);
    }
}
