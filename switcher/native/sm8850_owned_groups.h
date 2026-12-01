/* SPDX-License-Identifier: MIT */
#ifndef ONEIOS_SM8850_OWNED_GROUPS_H
#define ONEIOS_SM8850_OWNED_GROUPS_H

#include <stdbool.h>
#include <sys/types.h>

/*
 * Native userspace actuator primitives, NOT a complete thermal controller.
 * The root session creator must create these private leaf groups, pin their
 * identities, own all membership transitions, and keep the independent
 * monitor/deadline outside them. Fresh-leaf creation is explicit; only the
 * separate blocked-start launcher API may join newly created children.
 * Never use these primitives on a legacy live session.
 */
struct oneios_group_id { dev_t dev; ino_t ino; };
struct oneios_owned_groups {
    int cpu_parent, freezer_parent, cpu, freezer;
    struct oneios_group_id cpu_id, freezer_id;
    char name[46]; /* oneios_guest. + 32 lowercase hex + NUL */
    unsigned cpu_pct;
    long cpu_period_us; /* pinned for this private leaf; never change live */
    bool fault, freeze_confirmed;
};

/* Bind /dev/cpuctl and /sys/fs/cgroup private leaves of the same token.
 * The initial quota must already match the creator's requested budget.
 * On failure the handle is closed. Returns 0 or -1 (errno).
 */
int oneios_owned_groups_open(struct oneios_owned_groups *g, const char *token,
    struct oneios_group_id cpu_id, struct oneios_group_id freezer_id,
    unsigned initial_pct);

/* Create fresh, empty, token-owned leaves; never adopt an existing name.
 * initial_pct is explicit and must be qualified by the external owner.
 * No membership migration or launch. Failure may leave an unconfirmed
 * empty leaf for trusted cleanup; never reuse that token. */
int oneios_owned_groups_create(struct oneios_owned_groups *, const char *token,
                               unsigned initial_pct);
/* After retirement only. Verify both leaves are empty and identity-pinned.
 * Does not thaw or move anything. Partial deletion is reported as failure. */
int oneios_owned_groups_remove_empty(struct oneios_owned_groups *);
/* Terminal kill of the pinned private v2 leaf only. Never thaw or
 * claim GPU drain. Verify empty separately. */
int oneios_owned_groups_kill(struct oneios_owned_groups *);

/* Shorter refill interval for the stock UI candidate only. Requires fresh,
 * empty, verified owned leaves before any worker joins. Same aggregate
 * percentage; decrease quota before changing period. No live retuning. */
int oneios_owned_groups_prepare_ui_latency(struct oneios_owned_groups *);

/* Aggregate CFS bandwidth of eight CPUs; NOT MHz or utilization clamp. */
int oneios_owned_cpu_set(struct oneios_owned_groups *g, unsigned pct);

/* Request v2 CPU freeze and wait for cgroup.events frozen=1.
 * Failure leaves any freeze request intact and latches fault.
 * A successful CPU freeze does NOT prove GPU/IO quiescence.
 */
int oneios_owned_freeze(struct oneios_owned_groups *g, unsigned timeout_ms);

/* Explicit resume primitive ONLY after the caller has verified its
 * thermal/session/GPU resume conditions. No thaw after a latched fault.
 */
int oneios_owned_thaw(struct oneios_owned_groups *g, unsigned timeout_ms);

/* Read-only health check of pinned leaves, quota and freezer request/ACK.
 * A mismatch latches fault. It cannot clear the fault or change state.
 */
int oneios_owned_groups_verify(struct oneios_owned_groups *g, bool frozen);

/* Closing handles changes no quotas, no membership, and never thaws. */
void oneios_owned_groups_close(struct oneios_owned_groups *g);
#endif
