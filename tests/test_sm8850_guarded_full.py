#!/usr/bin/env python3
"""Host-only safety contract for SM8850 GPU3D full-run throttle and duration.

No ADB, root, sysfs mutation, watchdog open or Framework stop.
"""
from pathlib import Path
import os
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
ASSET = ROOT / "switcher/assets"
CAP = ASSET / "oneios_sm8850_thermal_cap.sh"
GUARD = ASSET / "oneios_sm8850_thermal_takeover_guard.sh"
SWITCH = ASSET / "oneios_switch.sh"

NORMAL = [39000, 39000, 40000, 285, 306, 340]


def policy(cpu, prev=0):
    sample = [cpu, *NORMAL[1:]]
    return subprocess.run(
        ["sh", str(CAP), "--policy", str(prev), *map(str, sample)],
        capture_output=True, text=True, timeout=6,
    )


class FullRunThermalContract(unittest.TestCase):
    def test_shell_syntax(self):
        for source in [CAP, GUARD, SWITCH]:
            with self.subTest(source=source):
                p = subprocess.run(["sh", "-n", str(source)], capture_output=True, text=True)
                self.assertEqual(0, p.returncode, p.stderr)

    def test_throttle_bands_and_80c_is_not_return(self):
        for temp, band in [(39000, "1:60"), (55000, "2:40"),
                           (65000, "3:28"), (72000, "4:18"),
                           (77000, "5:12"), (80000, "6:8"),
                           (89999, "6:8")]:
            with self.subTest(temp=temp):
                p = policy(temp)
                self.assertEqual(0, p.returncode, p.stderr)
                self.assertEqual(band, p.stdout.strip())

    def test_live_boot_baseline_starts_strict_at_40_percent(self):
        # Production uses previous level=2 at its FIRST post-stop sample,
        # even if the temperature is initially only 39 C. It must never
        # write the CPU minimum or bypass the independent emergency guard.
        source = CAP.read_text()
        self.assertIn('level=2\n        seq=0', source)
        self.assertIn('P0_CPU_CAP=BOOT_STRICT_BASELINE_REQUESTED pct=40', source)
        self.assertLess(
            source.index('if framework_down_for_cpu_cap; then'),
            source.index('P0_CPU_CAP=BOOT_STRICT_BASELINE_REQUESTED pct=40'),
        )
        self.assertEqual("2:40", policy(39000, prev=2).stdout.strip())
        for temp, level in ((55000, "2:40"),
                            (65000, "3:28"),
                            (72000, "4:18"),
                            (77000, "5:12"),
                            (80000, "6:8"),
                            (89999, "6:8")):
            with self.subTest(temp=temp):
                p = policy(temp, prev=2)
                self.assertEqual(0, p.returncode, p.stderr)
                self.assertEqual(level, p.stdout.strip())
        self.assertEqual(2, policy(90000, prev=2).returncode)

    def test_emergency_remains_distinct(self):
        self.assertEqual(2, policy(90000).returncode)
        self.assertNotEqual(0, policy(0).returncode)
        self.assertEqual("6:8", policy(39000, prev=6).stdout.strip())

    def test_experimental_policy_keeps_throttling_without_software_temp_abort(self):
        # The default mode still returns 2 at 90 C. The separately opted-in
        # mode requests 8% rather than a userspace reboot for the same input.
        for temp, expected in ((39000, "3:28"), (80000, "6:8"),
                               (90000, "6:8"), (101100, "6:8")):
            with self.subTest(temp=temp):
                p = subprocess.run([
                    "sh", str(CAP), "--policy-floor", "3", str(temp),
                    *map(str, NORMAL[1:])
                ], capture_output=True, text=True, timeout=6)
                self.assertEqual(0, p.returncode, p.stderr)
                self.assertEqual(expected, p.stdout.strip())
        self.assertEqual(2, policy(90000).returncode)

    def test_no_userspace_guard_or_cap_abort_only_on_explicit_180s(self):
        switch = SWITCH.read_text()
        cap = CAP.read_text()
        self.assertIn('I_ACCEPT_SOFT_GUARD_OFF_180S', switch)
        self.assertIn('[ "$FW_DURATION" = 180 ]', switch)
        self.assertIn('SM8850_SOFT_THERMAL_GUARD=OFF_NOT_SPAWNED', switch)
        self.assertIn('THERMAL_GUARD=OFF_NO_PROCESS_NO_HEARTBEAT_NO_SOFT_RETURN', switch)
        self.assertIn('CPU_THROTTLE=OFF_NO_ROOT_CAP_WORKER', switch)
        self.assertIn('sm8850_no_userspace_thermal() {', switch)
        self.assertIn('! sm8850_no_userspace_thermal', switch)
        self.assertIn("printf 'disabled-180s\\n'", switch)
        self.assertNotIn('--run-best-effort "$CTL" "$WD_GEN"', switch)
        self.assertIn('SM8850_CPU_CAP=DISABLED_NO_ROOT_WORKER', switch)
        self.assertIn('SM8850_CPU_CAP_ADMISSION=DISABLED_NO_ROOT_WORKER', switch)
        self.assertLess(switch.index('SM8850_CPU_CAP=DISABLED_NO_ROOT_WORKER'),
                        switch.index('APFS_DATA_CLONE=CONSUMED_ONE_SHOT_BEFORE_FRAMEWORK_STOP'))
        self.assertIn('P0_CPU_CAP=BEST_EFFORT_APPLY_FAILED_NO_RETURN', cap)
        self.assertIn('apply_cap "" 28 lenient', cap)
        # A new fixed-frequency helper has NO thermal guard heartbeat.
        helper = cap.split('    --run-best-effort)', 1)[1].split(
            '    --run|--run-prearmed|--run-prearmed-floor)', 1)[0]
        self.assertNotIn('thermal.guard.heartbeat', helper)
        self.assertNotIn('thermal.cap.fault', helper)
        self.assertNotIn('fault ', helper)
        self.assertIn('framework_down_for_cpu_cap', helper)
        self.assertNotIn('> "$pol/scaling_min_freq"', cap)
        # The protected mode must still exist and remain strict.
        self.assertIn('apply_cap "" "$pct" strict', cap)
        self.assertIn('framework_thermal_guard_healthy', switch)
        self.assertIn('framework_thermal_cap_healthy', switch)

    def test_detached_live_no_guard_requires_explicit_profile_argument(self):
        source = SWITCH.read_text()
        self.assertIn('[ "$#" -le 4 ] || framework_block "unexpected duration/profile arguments"', source)
        self.assertIn('[ "$#" -le 7 ] || framework_block "unexpected duration/profile arguments"', source)
        self.assertIn('FW_PROFILE_ARG=${4:-}', source)
        self.assertIn('FW_PROFILE_ARG=${7:-}', source)
        self.assertIn('no-soft-guard env was set but live thermal profile token is missing', source)
        self.assertIn('SM8850_LIVE_THERMAL_PROFILE=NO_SOFT_GUARD_EXPLICIT_180S', source)
        self.assertIn('SM8850_LIVE_THERMAL_PROFILE=ROOT_GUARD_DEFAULT', source)
        self.assertLess(source.index('FW_PROFILE_ARG=${7:-}'),
                        source.index('APFS_DATA_CLONE=CONSUMED_ONE_SHOT_BEFORE_FRAMEWORK_STOP'))

    def test_no_guard_requires_new_xnuhost_before_consuming_apfs_data(self):
        switch = SWITCH.read_text()
        old = "SM8850_FULL_BRIDGES=ACTIVE"
        new = "SM8850_FULL_BRIDGES=ADMITTED_NO_USERSPACE_THERMAL_180S"
        self.assertIn("grep -Fq '" + old + "'", switch)
        self.assertIn("grep -Fq '" + new + "'", switch)
        self.assertIn('SM8850_NO_GUARD_XNUHOST_ADMISSION=STAGED_RUNTIME_COMPATIBLE', switch)
        self.assertLess(switch.index(new),
                        switch.index('APFS_DATA_CLONE=CONSUMED_ONE_SHOT_BEFORE_FRAMEWORK_STOP'))
        self.assertIn('staged xnuhost lacks current 180s no-thermal-guard admission', switch)
        self.assertIn('ONEIOS_BENCH_THERMAL_BRIDGE=ACTIVE_WITH_NO_ROOT_THERMAL_MONITOR', switch)

    def test_root_guard_is_fullrun_only(self):
        guard = GUARD.read_text()
        cap = CAP.read_text()
        self.assertIn('[ "$(cat "$CTL/framework.mode" 2>/dev/null)" = run ]', guard)
        self.assertIn('[ "$(cat "$CTL/framework.mode" 2>/dev/null)" = run ]', cap)
        for token in ("cpu-hw-trip-*", '"$CPU_MAX" -lt 90000',
                      '"$GPU_MAX" -lt 95000', "thermal.guard.fault"):
            self.assertIn(token, guard)
        self.assertNotIn("setprop sys.powerctl", guard)
        self.assertIn('target=$mn', cap)
        self.assertIn('read_single_value 2>/dev/null < "$pol/scaling_min_freq"', cap)
        self.assertIn('target=$active_min', cap)
        self.assertIn('P0_CPU_CAP=MIN_FLOOR_LIMITED', cap)
        # Appended thermal-cap logs span multiple boots, so each floor-limited
        # line must now carry the exact owner boot and watcher generation.
        self.assertIn('boot=${BOOT:-fixture} generation=${GEN:-fixture}', cap)
        self.assertIn('if [ "$cur" -gt "$target" ]; then', cap)
        self.assertIn('"$got" -le "$target"', cap)
        self.assertNotIn('> "$pol/scaling_min_freq"', cap)
        self.assertIn('apply_cap "" "$pct" strict', cap)
        self.assertIn('framework_down_for_cpu_cap() {', cap)
        # The default prearm and the experimental floor-aware prearm
        # share the same live worker; assert the combined case-arm.
        self.assertIn('--run|--run-prearmed|--run-prearmed-floor)', cap)
        self.assertIn(
            'if [ "$MODE" = --run-prearmed ] || [ "$MODE" = --run-prearmed-floor ]; then',
            cap,
        )
        self.assertIn('atom thermal.cap.prearmed "v1 $BOOT $GEN $$ $BIRTH"', cap)
        self.assertIn('if framework_down_for_cpu_cap; then', cap)
        self.assertIn('P0_CPU_CAP=PREARMED_READ_ONLY', cap)
        self.assertIn('P0_CPU_CAP=FRAMEWORK_DOWN_VERIFIED_START_STRICT', cap)
        self.assertLess(
            cap.index('if framework_down_for_cpu_cap; then'),
            cap.index('apply_cap "" "$pct" strict'),
        )
        self.assertIn('fault "unachievable_cpu_cap_floor level=$desired pct=$pct"', cap)
        self.assertIn('P0_CPU_CAP=UNENFORCEABLE_MIN_VOTE', cap)

    def test_bounded_duration_and_affinity(self):
        s = SWITCH.read_text()
        self.assertIn('FW_DURATION=600', s)
        self.assertIn('FW_DURATION=${6:-600}', s)
        self.assertIn('"$FW_DURATION" -ge 60', s)
        self.assertIn('"$FW_DURATION" -le 600', s)
        self.assertIn('fw_seconds=$FW_DURATION', s)
        self.assertIn('--set bridges=1 --set sm8850-full-bridges=1 --set touch-sleep=0 --set cpu-affinity-bench=0 --set cpu-pin=1', s)
        self.assertIn('framework_thermal_guard_healthy()', s)
        self.assertIn('framework_thermal_cap_healthy()', s)
        self.assertIn('"$CTL/thermal.guard.required"', s)
        self.assertIn('"$CTL/thermal.cap.required"', s)
        self.assertIn('--run "$CTL" "$STAGE/thermal.guard.manifest" "$WD_GEN"', s)
        self.assertIn('--run-prearmed "$CTL" "$WD_GEN"', s)
        self.assertNotIn('--run "$CTL" "$WD_GEN"', s)
        self.assertIn('framework_thermal_cap_prearmed()', s)
        self.assertIn('thermal.cap.prearm.required', s)
        self.assertIn('CPU_THROTTLE=PREARMED_ACTIVATED_POST_STOP_STRICT', s)
        self.assertLess(
            s.index('CPU_THROTTLE=PREARMED_READ_ONLY_NO_SYSFS_WRITES_BEFORE_FRAMEWORK_STOP'),
            s.index('if ! stop_android_framework; then'),
        )
        self.assertLess(
            s.index('if ! stop_android_framework; then'),
            s.index('CPU_THROTTLE=PREARMED_ACTIVATED_POST_STOP_STRICT'),
        )
        self.assertIn('ONEIOS_GPU_3D_MODE=REQUIRED_FAIL_CLOSED_NO_2D_FALLBACK', s)

    def test_archived_smoke_remains_valid_after_manual_android_reboot(self):
        source = SWITCH.read_text()
        gate = source.split("sm8850_old_smoke_valid() {", 1)[1].split(
            'SM8850_PREVIOUS_REBOOT_SMOKE=VERIFIED_DEADLINE_REQUEST_ONLY', 1
        )[0]
        # Preserve rooted, original-boot smoke provenance checks and the
        # mandatory presence of a verified historical session.
        self.assertIn('root_only "$sr_ctl" && root_only "$sr_outcome_path"', gate)
        self.assertIn('[ "${sr_marker%%.*}" = "$sr_boot" ]', gate)
        self.assertIn('[ "$(cat "$sr_ctl/framework.mode" 2>/dev/null)" = smoke ]', gate)
        self.assertIn('sm8850_old_smoke_valid "$sr_archive/control" "$sr_archive/return.outcome"', gate)
        self.assertIn('[ -n "$smoke_proof" ] ||', gate)
        # A manual reboot can report "reboot". It is not evidence about
        # the historical smoke run and cannot invalidate it.
        self.assertNotIn(
            '[ "$(getprop ro.boot.bootreason)" = reboot,oneios-sm8850-reboot-return ]',
            gate,
        )
        self.assertIn(
            'SM8850_CURRENT_BOOT_REASON=INFORMATIONAL_ONLY:',
            source,
        )

    def test_full_hardware_bridges_enable_explicitly_and_require_matching_runtime(self):
        source = SWITCH.read_text()
        # Explicitly activate the REAL bridges=1 profile, not the prior
        # brightness-only surrogate. The generic CPU topology, battery and
        # thermal host bridges now execute along with display/TSP control.
        self.assertIn(
            '--set bridges=1 --set sm8850-full-bridges=1 --set touch-sleep=0',
            source,
        )
        self.assertIn('--set cpu-affinity-bench=0 --set cpu-pin=1', source)
        self.assertNotIn('--set bridges=0 --set panel-bridge=1', source)
        self.assertIn('ONEIOS_CPU_PLACEMENT_BRIDGE=ACTIVE_BRIDGES_1_CPU_PIN_1', source)
        self.assertIn('SM8850_FULL_BRIDGES=ACTIVE', source)
        self.assertIn('staged xnuhost lacks full bridges=1 Framework profile', source)
        # If the native artifact is stale, fail before the one-shot Data
        # consumption, the Framework stop and any root bridge mutation.
        self.assertLess(
            source.index("grep -Fq 'SM8850_FULL_BRIDGES=ACTIVE'"),
            source.index('APFS_DATA_CLONE=CONSUMED_ONE_SHOT_BEFORE_FRAMEWORK_STOP'),
        )
        self.assertLess(
            source.index("grep -Fq 'SM8850_FULL_BRIDGES=ACTIVE'"),
            source.index('if ! stop_android_framework; then'),
        )

    def test_wake_boost_settles_before_framework_cutoff(self):
        source = SWITCH.read_text()
        wake = source.index('# SM8850: the Android KEYCODE_WAKEUP request')
        cutoff = source.index('printf \'%s\\n\' "$((fw_start + 45))" > "$CTL/framework.cutoff"')
        stop = source.index('if ! stop_android_framework; then')
        self.assertLess(wake, cutoff)
        self.assertLess(cutoff, stop)
        # Protected mode wakes once; experimental mode adds a bounded pulse train
        # and an immediate pre-stop wake.
        # Three existing wake calls and one bounded Edge wake call.
        self.assertEqual(4, source.count('input keyevent KEYCODE_WAKEUP'))
        self.assertIn('timeout 3 input keyevent KEYCODE_WAKEUP', source)
        self.assertIn('EDGE_PANEL_AWAKE=OBSERVED_AFTER_WAKE', source)
        self.assertIn('[ "$FW_STOCK" = 0 ] && [ -z "$armed" ]', source)
        self.assertIn('if [ "$FW_SOFT_THERMAL_OFF" = 1 ]; then', source)
        self.assertIn('FRAMEWORK_PANEL_WAKE=EXPERIMENTAL_4_WAKEUP_PULSES_EVERY_2S_PRE_STOP', source)
        self.assertIn('FRAMEWORK_FINAL_WAKE=KEYCODE_WAKEUP_IMMEDIATELY_PRE_STOP', source)
        self.assertIn('while [ "$wake_pulses" -lt 4 ]; do', source)
        self.assertIn('[ "$wake_pulses" -ge 4 ] || sleep 2', source)
        self.assertIn('CPU_MIN_COOLDOWN=THREE_HEALTHY_SAMPLES', source)
        self.assertIn('switch-panel-wake-refused', source)
        self.assertIn('[ "$wake_stable" -ge 3 ]', source)
        self.assertIn('[ "$wake_elapsed" -ge 8 ]', source)
        self.assertIn('[ "$wake_elapsed" -lt 20 ]', source)

    def test_wake_boost_cooldown_synthetic_without_phone_access(self):
        source = SWITCH.read_text()
        marker = '# SM8850: the Android KEYCODE_WAKEUP request'
        stop = 'if [ "$FRAMEWORK" = 1 ] && [ -z "$armed" ]; then\n    if fw_start='
        self.assertEqual(1, source.count(marker))
        self.assertEqual(1, source.count(stop))
        fragment = marker + source.split(marker, 1)[1].split(stop, 1)[0]
        fragment = fragment.replace(
            '/sys/devices/system/cpu/cpufreq/policy0',
            '$TEST_ROOT/policy0',
        ).replace(
            '/sys/devices/system/cpu/cpufreq/policy6',
            '$TEST_ROOT/policy6',
        )
        # There are no shell calls to the phone: all sysfs is fake and all
        # Android commands (wake, pidof, getprop, sleep) are stubbed.
        fixture = textwrap.dedent("""\
            #!/bin/sh
            set -eu
            FRAMEWORK=1 FW_MODE=run armed= FW_SOFT_THERMAL_OFF="${TEST_SOFT_OFF:-0}"
            FW_STOCK="${TEST_STOCK:-0}"
            SESSION="$TEST_ROOT/session"
            mkdir -p "$SESSION"
            watchdog_uint() {
                case "$1" in ''|*[!0-9]*) return 1;; esac
                return 0
            }
            framework_thermal_guard_healthy() {
                [ "$FW_SOFT_THERMAL_OFF" = 0 ] || { echo UNEXPECTED_THERMAL_GUARD_CALL >&2; return 1; }
                th_cpu="${TEST_HOT_CPU:-40000}"
                th_gpu=40000 th_ddr=40000
                return 0
            }
            getprop() { printf 'running\\n'; }
            pidof() { [ "$1" = system_server ]; }
            timeout() {
                [ "$1" = 5 ] && [ "$2" = input ] &&
                    [ "$3" = keyevent ] && [ "$4" = KEYCODE_WAKEUP ] || return 1
                [ "${TEST_WAKE_FAIL:-0}" = 0 ] || return 1
                printf '1228800\\n' > "$TEST_ROOT/policy0/scaling_min_freq"
                printf '883200\\n' > "$TEST_ROOT/policy6/scaling_min_freq"
            }
            sleep() {
                n=$(cat "$TEST_ROOT/count")
                n=$((n + 1))
                echo "$n" > "$TEST_ROOT/count"
                if [ "${TEST_NEVER_RELEASE:-0}" = 0 ] && [ "$n" -ge 6 ]; then
                    printf '384000\\n' > "$TEST_ROOT/policy0/scaling_min_freq"
                    printf '768000\\n' > "$TEST_ROOT/policy6/scaling_min_freq"
                fi
            }
            __FRAGMENT__
            echo "MOCK_ARMED=$armed"
            """).replace("__FRAGMENT__", fragment)
        # Stock mode must bypass this legacy wake/thermal fragment.
        # The missing fake sysfs files are deliberate in this case.
        with tempfile.TemporaryDirectory() as td:
            result = subprocess.run(
                ["sh", "-c", fixture],
                env={
                    **os.environ,
                    "TEST_ROOT": td,
                    "TEST_STOCK": "1",
                    "TEST_WAKE_FAIL": "1",
                },
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(
                0, result.returncode,
                (result.stdout, result.stderr),
            )
            self.assertIn("MOCK_ARMED=\n", result.stdout)
            self.assertNotIn("FRAMEWORK_PANEL_WAKE=", result.stdout)
            self.assertNotIn("UNEXPECTED_THERMAL_GUARD_CALL", result.stderr)

        for never_release, hot_cpu, expected in (
            ("0", "40000", "CPU_MIN_COOLDOWN=THREE_HEALTHY_SAMPLES"),
            ("1", "40000", "BLOCKED_BEFORE_FRAMEWORK_STOP"),
            ("0", "65000", "BLOCKED_BEFORE_FRAMEWORK_STOP"),
        ):
            with self.subTest(never_release=never_release, hot_cpu=hot_cpu), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                for policy, floor in (("policy0", 384000), ("policy6", 768000)):
                    p = root / policy
                    p.mkdir()
                    for name in ("cpuinfo_min_freq", "scaling_min_freq"):
                        (p / name).write_text(str(floor) + "\n")
                (root / "count").write_text("0\n")
                for shell in ("sh",):
                    proc = subprocess.run([shell, "-c", fixture],
                        env={**os.environ, "TEST_ROOT": str(root),
                             "TEST_NEVER_RELEASE": never_release, "TEST_HOT_CPU": hot_cpu},
                        capture_output=True, text=True, timeout=10)
                    self.assertEqual(0, proc.returncode, (proc.stdout, proc.stderr))
                    self.assertIn(expected, proc.stdout)
                    if never_release == "0" and hot_cpu == "40000":
                        self.assertIn("MOCK_ARMED=\n", proc.stdout)
                    else:
                        self.assertIn("MOCK_ARMED=switch-panel-wake-refused", proc.stdout)

        # Exact-180s no-userspace-thermal branch must neither call the
        # software guard nor wait for CPU floor / temperature verification.
        # This executes the same extracted switch fragment in a fake sysfs.
        for wake_fails in ("0", "1"):
            with self.subTest(no_guard_wake_failure=wake_fails), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                for policy, floor in (("policy0", 384000), ("policy6", 768000)):
                    p = root / policy
                    p.mkdir()
                    for name in ("cpuinfo_min_freq", "scaling_min_freq"):
                        (p / name).write_text(str(floor) + "\n")
                (root / "count").write_text("0\n")
                proc = subprocess.run(
                    ["sh", "-c", fixture],
                    env={**os.environ, "TEST_ROOT": str(root),
                         "TEST_SOFT_OFF": "1", "TEST_WAKE_FAIL": wake_fails},
                    capture_output=True, text=True, timeout=10,
                )
                self.assertEqual(0, proc.returncode, (proc.stdout, proc.stderr))
                self.assertNotIn("UNEXPECTED_THERMAL_GUARD_CALL", proc.stderr)
                self.assertNotIn("CPU_MIN_COOLDOWN=THREE_HEALTHY_SAMPLES", proc.stdout)
                if wake_fails == "0":
                    self.assertIn(
                        "FRAMEWORK_PANEL_WAKE=EXPERIMENTAL_4_WAKEUP_PULSES_EVERY_2S_PRE_STOP",
                        proc.stdout,
                    )
                    self.assertIn("MOCK_ARMED=\n", proc.stdout)
                    self.assertEqual("3", (root / "count").read_text().strip())
                else:
                    self.assertIn("FRAMEWORK_PANEL_WAKE=BLOCKED_BEFORE_FRAMEWORK_STOP", proc.stdout)
                    self.assertIn("MOCK_ARMED=switch-panel-wake-refused", proc.stdout)
                    self.assertEqual("0", (root / "count").read_text().strip())

    def test_data_claim_after_wake_and_recovery_before_stop(self):
        source = SWITCH.read_text()
        begin = source.index("# BEGIN SM8850_DATA_CLAIM_AT_STOP_GATE")
        end = source.index("# END SM8850_DATA_CLAIM_AT_STOP_GATE")
        early = source.index('framework_block "isolated APFS Data clone was already consumed"')
        wake = source.index("FRAMEWORK_PANEL_WAKE=BLOCKED_BEFORE_FRAMEWORK_STOP")
        abort = source.index('$SH "$STAGE/oneios_return.sh" switch-not-armed', wake)
        lock = source.index('until mkdir "$CTL/stop.lock"')
        ready = source.index('framework_recovery_ready &&', lock)
        stop = source.index('if ! stop_android_framework; then')
        inner = source.index('unshare -m /system/bin/sh "$SELF" --inner', stop)
        self.assertLess(early, wake)
        self.assertLess(wake, abort)
        self.assertLess(abort, lock)
        self.assertLess(lock, ready)
        self.assertLess(ready, begin)
        self.assertLess(begin, end)
        self.assertLess(end, stop)
        self.assertLess(stop, inner)
        self.assertEqual(1, source.count('> "$STAGE/data.consumed"'))
        self.assertNotIn('> "$STAGE/data.consumed"', source[:begin])
        self.assertNotIn('rm -f "$STAGE/data.consumed"', source)
        self.assertIn('return_asked &&', source[begin:end])

    def test_data_claim_stop_gate_synthetic(self):
        source = SWITCH.read_text()
        fragment = source.split("# BEGIN SM8850_DATA_CLAIM_AT_STOP_GATE\n", 1)[1].split(
            "# END SM8850_DATA_CLAIM_AT_STOP_GATE", 1)[0]
        fixture = textwrap.dedent("""\
            FRAMEWORK=1 FW_MODE="$TEST_MODE" STAGE="$TEST_ROOT"
            FW_LAUNCH=0123456789abcdef0123456789abcdef
            SH=sh SELF_RETURN="$TEST_ROOT/return.sh"
            boot_id() { echo test-boot; }
            release_stop_lock() { echo MOCK_RELEASE; }
            return_asked() { [ "$TEST_CANCEL" = 1 ]; }
            end_for_return() { echo MOCK_CANCEL; exit 4; }
            chmod() {
                [ "$TEST_CHMOD_FAIL" = 0 ] || return 1
                command chmod "$@"
            }
            __FRAGMENT__
            echo MOCK_STOP_BOUNDARY
            """).replace("__FRAGMENT__", fragment)
        for name, mode, initial, cancel, chmod_fail, rc, final in (
            ("fresh", "run", "absent", "0", "0", 0, "claimed"),
            ("used", "run", "used", "0", "0", 4, "used"),
            ("symlink", "run", "link", "0", "0", 4, "link"),
            ("claim_failed", "run", "directory", "0", "0", 4, "directory"),
            ("cancel_after_claim", "run", "absent", "1", "0", 4, "claimed"),
            ("chmod_failed", "run", "absent", "0", "1", 4, "claimed"),
            ("smoke", "smoke", "absent", "0", "0", 0, "absent"),
        ):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                marker = root / "data.consumed"
                (root / "return.sh").write_text("echo MOCK_RETURN\n")
                if initial == "used":
                    marker.write_text("old-boot old-launch\n")
                elif initial == "link":
                    marker.symlink_to(root / "missing")
                elif initial == "directory":
                    marker.mkdir()
                p = subprocess.run(["sh", "-c", fixture],
                    env={**os.environ, "TEST_ROOT": td, "TEST_MODE": mode,
                         "TEST_CANCEL": cancel, "TEST_CHMOD_FAIL": chmod_fail},
                    capture_output=True, text=True, timeout=5)
                self.assertEqual(rc, p.returncode, (p.stdout, p.stderr))
                self.assertEqual(rc == 0, "MOCK_STOP_BOUNDARY" in p.stdout)
                if final == "claimed":
                    self.assertEqual("test-boot 0123456789abcdef0123456789abcdef\n", marker.read_text())
                    self.assertEqual(0o600, marker.stat().st_mode & 0o777)
                elif final == "used":
                    self.assertEqual("old-boot old-launch\n", marker.read_text())
                elif final == "link":
                    self.assertTrue(marker.is_symlink())
                    self.assertFalse((root / "missing").exists())
                elif final == "directory":
                    self.assertTrue(marker.is_dir())
                else:
                    self.assertFalse(marker.exists())
                if rc == 4:
                    self.assertIn("MOCK_RELEASE", p.stdout)
                    self.assertIn("MOCK_CANCEL" if cancel == "1" else "MOCK_RETURN", p.stdout)

    def test_final_wakeup_precedes_framework_stop(self):
        source = SWITCH.read_text()
        start = source.index('stop_android_framework() {')
        end = source.index('\n}\n', start) + 2
        body = source[start:end]
        self.assertEqual(1, body.count('input keyevent KEYCODE_WAKEUP'))
        self.assertIn('FRAMEWORK_FINAL_WAKE=FAILED_BEFORE_FRAMEWORK_STOP', body)
        self.assertIn('FRAMEWORK_FINAL_WAKE=KEYCODE_WAKEUP_IMMEDIATELY_PRE_STOP', body)
        self.assertLess(body.index('input keyevent KEYCODE_WAKEUP'),
                        body.index('> "$CTL/stopped"'))
        # Match the actual shell statement, not the earlier comment
        # "Never run input AFTER setprop ctl.stop zygote".
        stop_command = '\n    setprop ctl.stop zygote\n'
        self.assertEqual(1, body.count(stop_command))
        self.assertLess(body.index('> "$CTL/stopped"'),
                        body.index(stop_command))
    def test_cpu_cap_framework_down_gate_synthetic(self):
        # Execute the REAL gate on a fake control directory. No phone,
        # no root privileges, and no cpufreq writes.
        source = CAP.read_text()
        begin = source.index('framework_down_for_cpu_cap() {')
        end = source.index('\n}', begin) + 2
        func = source[begin:end]
        script = textwrap.dedent("""\
            #!/bin/sh
            CTL="$TEST_ROOT/control"
            getprop() {
                case "$1" in
                    init.svc.zygote) printf '%s\\n' "$TEST_ZYGOTE" ;;
                    init.svc.zygote_next) printf '%s\\n' "$TEST_ZYGOTE_NEXT" ;;
                    init.svc.zygote_secondary) printf '%s\\n' "$TEST_ZYGOTE_SECONDARY" ;;
                    *) return 2 ;;
                esac
            }
            pidof() {
                [ "$1" = system_server ] && [ "$TEST_SYSTEM_SERVER" = 1 ]
            }
            __GATE__
            if framework_down_for_cpu_cap; then
                echo CPU_CAP_STOP_GATE=PASS
            else
                echo CPU_CAP_STOP_GATE=BLOCKED
            fi
            """).replace("__GATE__", func)
        cases = (
            ("0", "stopped", "stopped", "stopped", "0", "BLOCKED"),
            ("1", "running", "stopped", "stopped", "0", "BLOCKED"),
            ("1", "stopped", "running", "stopped", "0", "BLOCKED"),
            ("1", "stopped", "stopped", "running", "0", "BLOCKED"),
            ("1", "stopped", "stopped", "stopped", "1", "BLOCKED"),
            ("1", "stopped", "stopped", "stopped", "0", "PASS"),
            ("1", "stopped", "stopped", "", "0", "PASS"),
        )
        for marker, zygote, znext, secondary, server, result in cases:
            with self.subTest(marker=marker, zygote=zygote, server=server), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                ctl = root / "control"
                ctl.mkdir()
                if marker == "1":
                    (ctl / "stopped").write_text("test marker\n")
                env = {**os.environ, "TEST_ROOT": str(root),
                       "TEST_ZYGOTE": zygote, "TEST_ZYGOTE_NEXT": znext,
                       "TEST_ZYGOTE_SECONDARY": secondary,
                       "TEST_SYSTEM_SERVER": server}
                res = subprocess.run(["sh", "-c", script], env=env,
                                     capture_output=True, text=True, timeout=5)
                self.assertEqual(0, res.returncode, (res.stdout, res.stderr))
                self.assertIn(f"CPU_CAP_STOP_GATE={result}", res.stdout)

    def test_thermal_arms_before_framework_stop(self):
        s = SWITCH.read_text()
        self.assertLess(
            s.index('THERMAL_GUARD=ARMED_ROOT'),
            s.index('=== [3/5]'),
        )
        self.assertIn('independent thermal monitor/cap missing, stale', s)
        self.assertIn('root thermal sensor manifest not qualified on current boot', s)
        self.assertLess(s.index('=== [3/5]'), s.index('CPU_THROTTLE=PREARMED_ACTIVATED_POST_STOP_STRICT'))


@unittest.skipIf(os.geteuid() == 0, "root may not use the fixture write mode")
class SyntheticCpufreqTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="oneios-cpu-cap-test.", dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.policies = {}
        for name, max_hz, min_hz, current in (
            ("policy0", 3600000, 384000, 3600000),
            ("policy6", 4742400, 768000, 2200000),
        ):
            folder = self.root / "sys/devices/system/cpu/cpufreq" / name
            folder.mkdir(parents=True)
            (folder / "cpuinfo_max_freq").write_text(str(max_hz))
            (folder / "cpuinfo_min_freq").write_text(str(min_hz))
            (folder / "scaling_min_freq").write_text(str(min_hz))
            (folder / "scaling_max_freq").write_text(str(current))
            self.policies[name] = folder

    def apply(self, pct):
        return subprocess.run(["sh", str(CAP), "--fixture-step",
                               str(self.root), str(pct)],
                              capture_output=True, text=True, timeout=7)

    def read(self, name):
        return int((self.policies[name] / "scaling_max_freq").read_text())

    def apply_strict(self, pct):
        return subprocess.run(["sh", str(CAP), "--fixture-strict-step",
                               str(self.root), str(pct)],
                              capture_output=True, text=True, timeout=7)

    def test_monotonic_never_raise_and_minimum_floor(self):
        for percentage in (60, 40, 28, 18, 12, 8, 60):
            with self.subTest(pct=percentage):
                p = self.apply(percentage)
                self.assertEqual(0, p.returncode, p.stderr)
        self.assertEqual(384000, self.read("policy0"))
        self.assertEqual(768000, self.read("policy6"))

    def test_external_tighter_vote_is_not_lifted(self):
        p = self.apply(60)
        self.assertEqual(0, p.returncode, p.stderr)
        self.assertEqual(2160000, self.read("policy0"))
        self.assertEqual(2200000, self.read("policy6"))

    def test_dynamic_samsung_scaling_min_floor_and_recovery(self):
        # On the actual SM-S948B, policy0 scaling_min varied from 384000
        # to 1228800 kHz while the vendor max stayed at 2112000 kHz.
        (self.policies["policy0"] / "scaling_min_freq").write_text("1228800")
        (self.policies["policy6"] / "scaling_min_freq").write_text("2112000")
        p = self.apply(8)
        self.assertEqual(0, p.returncode, p.stderr)
        self.assertEqual(1228800, self.read("policy0"))
        self.assertEqual(2112000, self.read("policy6"))
        self.assertIn("MIN_FLOOR_LIMITED policy=policy0", p.stdout)
        self.assertIn("MIN_FLOOR_LIMITED policy=policy6", p.stdout)
        # When Samsung lowers its minimum vote, a subsequent cap tick can
        # throttle further without ever writing to scaling_min_freq itself.
        (self.policies["policy0"] / "scaling_min_freq").write_text("384000")
        (self.policies["policy6"] / "scaling_min_freq").write_text("768000")
        p = self.apply(8)
        self.assertEqual(0, p.returncode, p.stderr)
        self.assertEqual(384000, self.read("policy0"))
        self.assertEqual(768000, self.read("policy6"))

    def set_min(self, name, value):
        (self.policies[name] / "scaling_min_freq").write_text(str(value))

    def read_min(self, name):
        return int((self.policies[name] / "scaling_min_freq").read_text())

    def apply_strict_model(self, pct, model):
        # Source the REAL worker functions, but simulate kernel arbitration
        # with disposable regular files. The override is in the test only,
        # never in the shipped worker or the real /sys tree.
        source = CAP.read_text().split("\nMODE=${1:-}", 1)[0]
        self.assertIn("strict_apply_cap()", source)
        script = source + "\n" + textwrap.dedent(model) + "\n" + """
case "$1" in /tmp/oneios-cpu-cap-test.*) ;; *) exit 99 ;; esac
[ "$(id -u)" != 0 ] && [ -d "$1" ] && [ ! -L "$1" ] || exit 99
apply_cap "$1" "$2" strict
"""
        return subprocess.run(["sh", "-c", script, "oneios-qos-model",
                               str(self.root), str(pct)],
                              capture_output=True, text=True, timeout=7)

    def test_strict_unclamped_minimum_still_fails_closed_after_lowering(self):
        # Regular files do not implement kernel QoS arbitration. The
        # requested MAX may be written, but no false success is allowed.
        for floor0, floor6, pct in (
            (2112000, 2112000, 40),
            (3398400, 3763200, 60),
        ):
            with self.subTest(floor0=floor0, floor6=floor6, pct=pct):
                self.set_min("policy0", floor0)
                self.set_min("policy6", floor6)
                for name, value in (("policy0", 3600000), ("policy6", 4742400)):
                    (self.policies[name] / "scaling_max_freq").write_text(str(value))
                p = self.apply_strict(pct)
                self.assertNotEqual(0, p.returncode)
                self.assertIn("MAX_FIRST_MIN_CONFLICT", p.stdout)
                self.assertIn("MAX_FIRST_READBACK_FAILED", p.stdout)
                self.assertIn("UNENFORCEABLE_MIN_VOTE", p.stdout)
                self.assertIn("BLOCKED fixture_policy_failed", p.stderr)
                self.assertNotIn("FIXTURE_APPLIED", p.stdout)
                self.assertEqual(3600000 // 100 * pct, self.read("policy0"))
                self.assertEqual(4742400 // 100 * pct, self.read("policy6"))
                self.assertEqual(floor0, self.read_min("policy0"))
                self.assertEqual(floor6, self.read_min("policy6"))

    def test_strict_max_first_model_accepts_clamped_effective_minimums(self):
        self.set_min("policy0", 3600000)
        self.set_min("policy6", 4742400)
        p = self.apply_strict_model(40, r"""
            strict_write_ceiling() {
                printf '%s\n' "$2" > "$1/scaling_max_freq" || return 1
                read_single_value < "$1/scaling_min_freq" || return 1
                if [ "$READ_VALUE" -gt "$2" ]; then
                    printf '%s\n' "$2" > "$1/scaling_min_freq"
                fi
            }
        """)
        self.assertEqual(0, p.returncode, (p.stdout, p.stderr))
        self.assertIn("MAX_FIRST_CONFLICT_READBACK_OK", p.stdout)
        self.assertEqual(1440000, self.read("policy0"))
        self.assertEqual(1896960, self.read("policy6"))
        self.assertEqual(self.read("policy0"), self.read_min("policy0"))
        self.assertEqual(self.read("policy6"), self.read_min("policy6"))

    def test_strict_max_first_model_allows_bounded_settle(self):
        self.set_min("policy0", 3600000)
        self.set_min("policy6", 4742400)
        p = self.apply_strict_model(40, r"""
            sleep() {
                [ "$1" = 0.05 ] || return 1
                for p in "$strict_base/policy0" "$strict_base/policy6"; do
                    read_single_value < "$p/scaling_max_freq" || return 1
                    printf '%s\n' "$READ_VALUE" > "$p/scaling_min_freq" || return 1
                done
            }
        """)
        self.assertEqual(0, p.returncode, (p.stdout, p.stderr))
        self.assertIn("MAX_FIRST_CONFLICT_READBACK_OK", p.stdout)

    def test_strict_max_first_model_rejects_ignored_write(self):
        p = self.apply_strict_model(40, "strict_write_ceiling() { return 0; }")
        self.assertEqual(1, p.returncode, (p.stdout, p.stderr))
        self.assertIn("MAX_FIRST_READBACK_FAILED", p.stdout)
        self.assertNotIn("MAX_FIRST_CONFLICT_READBACK_OK", p.stdout)
        self.assertEqual(3600000, self.read("policy0"))

    def test_strict_max_first_rechecks_first_cluster_after_second_write(self):
        p = self.apply_strict_model(40, r"""
            strict_write_ceiling() {
                printf '%s\n' "$2" > "$1/scaling_max_freq" || return 1
                case "$1" in
                    */policy6)
                        printf '%s\n' 3600000 > "$strict_base/policy0/scaling_max_freq" ;;
                esac
            }
        """)
        self.assertEqual(1, p.returncode, (p.stdout, p.stderr))
        self.assertIn("MAX_FIRST_READBACK_FAILED policy=policy0", p.stdout)

    def test_strict_max_first_does_not_raise_tighter_existing_maximum(self):
        (self.policies["policy0"] / "scaling_max_freq").write_text("998400")
        p = self.apply_strict(40)
        self.assertEqual(0, p.returncode, (p.stdout, p.stderr))
        self.assertEqual(998400, self.read("policy0"))
        self.assertEqual(1896960, self.read("policy6"))

    def test_strict_max_first_rejects_missing_or_extra_policy_before_write(self):
        extra = self.policies["policy0"].parent / "policy1"
        extra.mkdir()
        for f in self.policies["policy0"].iterdir():
            (extra / f.name).write_text(f.read_text())
        old = {n: self.read(n) for n in self.policies}
        p = self.apply_strict(40)
        self.assertNotEqual(0, p.returncode)
        self.assertEqual(old, {n: self.read(n) for n in self.policies})

    def test_strict_only_rejects_an_actual_ceiling_conflict(self):
        # At 60%, 2.112 GHz is below the requested limit on both
        # clusters; the cap is still enforceable at this temperature.
        (self.policies["policy0"] / "scaling_min_freq").write_text("2112000")
        (self.policies["policy6"] / "scaling_min_freq").write_text("2112000")
        p = self.apply_strict(60)
        self.assertEqual(0, p.returncode, (p.stdout, p.stderr))
        self.assertEqual(2160000, self.read("policy0"))
        self.assertEqual(2200000, self.read("policy6"))

    def test_strict_allows_real_throttling_after_minimum_vote_releases(self):
        (self.policies["policy0"] / "scaling_min_freq").write_text("384000")
        (self.policies["policy6"] / "scaling_min_freq").write_text("768000")
        p = self.apply_strict(40)
        self.assertEqual(0, p.returncode, (p.stdout, p.stderr))
        self.assertEqual(1440000, self.read("policy0"))
        self.assertEqual(1896960, self.read("policy6"))
        self.assertIn("FIXTURE_APPLIED pct=40 strict=strict", p.stdout)

    def test_experimental_floor_aware_underclock_keeps_vendor_vote(self):
        (self.policies["policy0"] / "scaling_min_freq").write_text("2112000")
        (self.policies["policy6"] / "scaling_min_freq").write_text("2112000")
        p = subprocess.run(["sh", str(CAP), "--fixture-floor-step",
                            str(self.root), "28"],
                           capture_output=True, text=True, timeout=7)
        self.assertEqual(0, p.returncode, (p.stdout, p.stderr))
        self.assertEqual(2112000, self.read("policy0"))
        self.assertEqual(2112000, self.read("policy6"))
        self.assertIn("MIN_FLOOR_LIMITED policy=policy0", p.stdout)
        self.assertIn("MIN_FLOOR_LIMITED policy=policy6", p.stdout)
        # Later Samsung release permits a genuinely lower effective ceiling.
        (self.policies["policy0"] / "scaling_min_freq").write_text("384000")
        (self.policies["policy6"] / "scaling_min_freq").write_text("768000")
        p = subprocess.run(["sh", str(CAP), "--fixture-floor-step",
                            str(self.root), "28"],
                           capture_output=True, text=True, timeout=7)
        self.assertEqual(0, p.returncode, (p.stdout, p.stderr))
        self.assertEqual(1008000, self.read("policy0"))
        self.assertEqual(1327872, self.read("policy6"))

    def test_invalid_or_missing_active_scaling_min_is_rejected(self):
        scaling_min = self.policies["policy0"] / "scaling_min_freq"
        scaling_min.unlink()
        self.assertNotEqual(0, self.apply(8).returncode)
        scaling_min.write_text("9999999")
        self.assertNotEqual(0, self.apply(8).returncode)
        scaling_min.write_text("100000")
        self.assertNotEqual(0, self.apply(8).returncode)

    def test_invalid_policy_and_live_root_are_blocked(self):
        self.assertNotEqual(0, subprocess.run(
            ["sh", str(CAP), "--fixture-step", "/sys", "60"],
            capture_output=True, text=True, timeout=7).returncode)
        (self.policies["policy6"] / "cpuinfo_min_freq").unlink()
        self.assertNotEqual(0, self.apply(60).returncode)


if __name__ == "__main__":
    unittest.main()
