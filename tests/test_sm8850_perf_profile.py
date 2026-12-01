#!/usr/bin/env python3
"""Offline shell contract for full takeover telemetry; never contacts a device."""
from pathlib import Path
import os
import hashlib
import subprocess
import tempfile
import unittest

SOURCE = (Path(__file__).resolve().parents[1] / "switcher/assets/oneios_switch.sh").read_text()


def block(name):
    return SOURCE.split("# BEGIN " + name, 1)[1].split("# END " + name, 1)[0]


class PerfProfile(unittest.TestCase):
    def test_positional_tokens_preserve_original_thermal_args(self):
        body = 'MODE=$1\nFW_PERF_PROFILE=off\n' + block("FRAMEWORK_PERF_PROFILE_ARGS")
        body += '\nprintf "%s\\n" "$FW_PERF_PROFILE" "$@"'
        for mode, original in (("--framework-check", ["run", "180"]),
                               ("--framework-session", ["run", "ACK", "SESSION", "RISK", "180"])):
            for thermal in ([], ["I_ACCEPT_SOFT_GUARD_OFF_180S"]):
                for token, profile in (("", "off"), ("perf-off", "off"),
                                       ("perf-frame", "frame"), ("perf-task", "task"),
                                       ("perf-frame-task", "frame-task")):
                    with self.subTest(mode=mode, thermal=thermal, token=token):
                        args = [mode, *original, *thermal]
                        p = subprocess.run(["sh", "-c", body, "test", *args, *([token] if token else [])],
                                           check=True, capture_output=True, text=True)
                        self.assertEqual([profile, *args], p.stdout.splitlines())

    def test_cpu_profile_combines_with_thermal_and_perf_tokens(self):
        body = 'MODE=$1\nFW_CPU_PROFILE=default\nFW_PERF_PROFILE=off\n' + block("FRAMEWORK_CPU_PROFILE_ARGS") + block("FRAMEWORK_PERF_PROFILE_ARGS")
        body += '\nprintf "%s\\n" "$FW_CPU_PROFILE" "$FW_PERF_PROFILE" "$@"'
        for mode, original in (("--framework-check", ["run", "180"]),
                               ("--framework-session", ["run", "ACK", "SESSION", "RISK", "180"])):
            for thermal in ([], ["I_ACCEPT_SOFT_GUARD_OFF_180S"]):
                for perf in ([], ["perf-frame-task"]):
                    for cpu in ([], ["cpu-prime-first"], ["cpu-default"], ["cpu-legacy"]):
                        args = [mode, *original, *thermal]
                        p = subprocess.run(["sh", "-c", body, "test", *args, *perf, *cpu],
                                           check=True, capture_output=True, text=True)
                        self.assertEqual(["legacy" if cpu == ["cpu-legacy"] else "default",
                                          "frame-task" if perf else "off", *args], p.stdout.splitlines())
        self.assertIn('set -- "$@" --set sm8850-prime-first=1', SOURCE)
        self.assertIn('legacy) set -- "$@" --set sm8850-prime-first=0', SOURCE)
        self.assertIn('SM8850_CPU_PROFILE_ABI=2', SOURCE)
        self.assertLess(SOURCE.index("grep -Fq 'SM8850_CPU_PROFILE=PRIME_FIRST_ACTIVE'"),
                        SOURCE.index('APFS_DATA_CLONE=CONSUMED_ONE_SHOT_BEFORE_FRAMEWORK_STOP'))

    def test_stock_guest_candidate_is_explicit_and_fail_closed(self):
        self.assertIn('180:stock-ui-v1:perf-frame:cpu-default:own-presence-1', SOURCE)
        self.assertIn('guest_pin=ONEIOS_CPU_GUEST_KERNEL_SHA256_UNSET', SOURCE)
        claim = SOURCE.index('APFS_DATA_CLONE=CONSUMED_ONE_SHOT_BEFORE_FRAMEWORK_STOP')
        self.assertIn("grep -Fq 'STOCK_OWNER_GUEST_CPU_PROFILE=1'", SOURCE)
        self.assertLess(SOURCE.index('stock owner lacks explicit guest CPU profile admission'), claim)
        self.assertLess(SOURCE.index('guest CPU kernel identity mismatch'), claim)
        self.assertLess(SOURCE.index('guest CPU kernel marker missing'), claim)
        body = 'MODE=$1\nFW_OWN_PRESENCE=0\nFW_CPU_PROFILE=default\nFW_PERF_PROFILE=off\n'
        body += block("FRAMEWORK_OWN_PRESENCE_ARGS") + block("FRAMEWORK_CPU_PROFILE_ARGS") + block("FRAMEWORK_PERF_PROFILE_ARGS")
        body += '\nprintf "%s\\n" "$FW_OWN_PRESENCE" "$FW_CPU_PROFILE" "$FW_PERF_PROFILE" "$@"'
        for args in (["--framework-check", "run", "180", "stock-ui-v1"],
                     ["--framework-session", "run", "ACK", "SESSION", "RISK", "180", "stock-ui-v1"]):
            p = subprocess.run(["sh", "-c", body, "test", *args, "perf-frame", "cpu-default", "own-presence-1"],
                               check=True, capture_output=True, text=True)
            self.assertEqual(["1", "default", "frame", *args], p.stdout.splitlines())

    def test_edge_spill_admission_and_namespace_reentry(self):
        body = 'MODE=$1\nFW_MODE=$2\nFW_EDGE_SPILL=default\nframework_block() { exit 3; }\n'
        body += block("FRAMEWORK_EDGE_SPILL_ARGS")
        body += '\nprintf "%s\\n" "$FW_EDGE_SPILL" "$@"'
        check = ["--framework-check", "run", "180", "stock-ui-v1", "perf-frame", "cpu-default", "own-presence-1"]
        live = ["--framework-session", "run", "ACK", "SESSION",
                "I_ACCEPT_SM8850_FIRST_STOCK_BOOT_180S_REBOOT_RISK", "180",
                "stock-ui-v1", "perf-frame", "cpu-default", "own-presence-1"]
        for args in (check, live):
            for mode in ("0", "1", "2"):
                p = subprocess.run(["sh", "-c", body, "test", *args, "edge-spill-" + mode],
                                   check=True, capture_output=True, text=True)
                self.assertEqual([mode, *args], p.stdout.splitlines())
            p = subprocess.run(["sh", "-c", body, "test", *args], check=True,
                               capture_output=True, text=True)
            self.assertEqual(["default", *args], p.stdout.splitlines())
            for bad in (args[:-1] + ["edge-spill-0"],
                        [*args, "edge-spill-3"], [*args, "edge-spill-0", "edge-spill-1"],
                        ["cpu-legacy" if a == "cpu-default" else a for a in args] + ["edge-spill-1"],
                        ["600" if a == "180" else a for a in args] + ["edge-spill-2"],
                        ["perf-off" if a == "perf-frame" else a for a in args] + ["edge-spill-0"],
                        ["stock-startup-v1" if a == "stock-ui-v1" else a for a in args] + ["edge-spill-0"]):
                p = subprocess.run(["sh", "-c", body, "test", *bad], capture_output=True, text=True)
                self.assertEqual(3, p.returncode, bad)
        bad = live.copy()
        bad[4] = "BAD_RISK"
        self.assertEqual(3, subprocess.run(["sh", "-c", body, "test", *bad, "edge-spill-0"]).returncode)
        self.assertIn('set -- "$@" "edge-spill-$FW_EDGE_SPILL"', SOURCE)
        claim = SOURCE.index('APFS_DATA_CLONE=CONSUMED_ONE_SHOT_BEFORE_FRAMEWORK_STOP')
        for anchor in ('Edge A/B kernel marker missing', 'Edge A/B profile changed during admission',
                       '> "$CTL/framework.edge-spill"'):
            self.assertLess(SOURCE.index(anchor), claim)

    def test_edge_spill_runtime_boot_arg(self):
        body = block("FRAMEWORK_EDGE_RUNTIME_ARGS")
        body = body.replace('edge_spill=$(cat /data/control/framework.edge-spill 2>/dev/null) ||', 'edge_spill=$1 ||')
        body = body.replace('$(cat /data/control/framework.stock-profile 2>/dev/null)', '$5')
        body = body.replace('$(cat /data/control/framework.duration 2>/dev/null)', '$6')
        body = 'die_inner() { exit 71; }\nown_presence=$2\ncpu_profile=$3\nperf_profile=$4\nown_boot_arg=" oneios-own-presence=1 oneios-cpu-diag=1"\n' + body
        body += '\nprintf "BOOT=%s\\n" "$own_boot_arg"'
        for mode in ("default", "0", "1", "2"):
            p = subprocess.run(["sh", "-c", body, "test", mode, "1", "default", "frame", "ui-v1", "180"],
                               check=True, capture_output=True, text=True)
            self.assertIn("BOOT= oneios-own-presence=1 oneios-cpu-diag=1" +
                          ("" if mode == "default" else " oneios-edge-spill=" + mode), p.stdout.splitlines())
        for args in (("3","1","default","frame","ui-v1","180"),
                     ("0","0","default","frame","ui-v1","180"),
                     ("0","1","legacy","frame","ui-v1","180"),
                     ("0","1","default","off","ui-v1","180"),
                     ("0","1","default","frame","startup-v1","180"),
                     ("0","1","default","frame","ui-v1","600")):
            self.assertEqual(71, subprocess.run(["sh","-c",body,"test",*args],capture_output=True).returncode)

    def test_display_query_retry_exact_stock_edge0(self):
        body = block("FRAMEWORK_DISPLAY_QUERY_RETRY")
        body = body.replace("/data/image.conf", '"$IMAGE_CONF"')
        body = ('die_inner() { exit 70; }\nSTOCK_INNER=$1\nedge_spill=$2\n'
                'IMAGE_CONF=$3\nset -- --set frame-trace=1\n') + body
        body += '\nprintf "ARG=%s\\n" "$@"'
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "image.conf"
            for build, stock, edge, want, requested in (
                ("24A446","1","0",0,True),
                ("24A446","1","1",0,False),
                ("24A446","1","2",0,False),
                ("24A446","0","0",0,False),
                ("24A447","1","0",70,False),
            ):
                conf.write_text("format=1\nbuild=" + build + "\n")
                p = subprocess.run(["sh","-c",body,"test",stock,edge,str(conf)],
                                   text=True,capture_output=True)
                self.assertEqual(p.returncode,want,p.stdout+p.stderr)
                self.assertEqual(requested,
                    "ARG=text-fixup=dyld_shared_cache_arm64e.01,40ea868,0090621e,0090661e" in p.stdout.splitlines())
                if want == 0:
                    self.assertIn("ARG=frame-trace=1",p.stdout)
        self.assertLess(SOURCE.index("display retry fixup requires exact SystemOS inventory pin"),
                        SOURCE.index("APFS_DATA_CLONE=CONSUMED_ONE_SHOT_BEFORE_FRAMEWORK_STOP"))

    def test_edge_panel_gate_fails_closed_before_data_claim(self):
        body = block("FRAMEWORK_EDGE_PANEL_GATE") + '''
T=$1
framework_edge_power_dump() {
    [ "$DUMP" != fail ] || return 1
    printf '%s\n' "$DUMP"
}
DUMP=$2
framework_edge_panel_supported
'''
        with tempfile.TemporaryDirectory() as tmp:
            panel = Path(tmp) / "sys/class/backlight/panel0-backlight"
            panel.mkdir(parents=True)
            cases = (
                ("0","0","  mWakefulness=Awake\n  Display Power: state=ON",0),
                ("314","0","  mWakefulness=Awake\n  Display Power: state=ON",0),
                ("0","0","mWakefulness=Awake",0),
                (None,"0","mWakefulness=Awake",0),
                ("314","4","mWakefulness=Awake",0),
                ("0","4","mWakefulness=Awake",0),
                ("314","NA","mWakefulness=Awake",1),
                ("314",None,"mWakefulness=Awake",1),
                ("314","0","mWakefulness=Asleep",0),
                ("314","0","mWakefulness=Dozing",0),
                ("314","0","mWakefulness=Awake\nDisplay Power: state=OFF",0),
                ("0","0","mWakefulness=Awake\nDisplay Power: state=DOZE",0),
                ("0","0","mWakefulness=Awake\nDisplay Power: state=OFF\nDisplay Power: state=ON",0),
                ("0","0","mWakefulness=Awake\nmWakefulness=Asleep",0),
                ("314","0","",0),
                ("314","0","fail",0),
                ("0","4","mWakefulness=Dozing\nDisplay Power: state=DOZE",0),
                ("0","4","fail",0),
                ("0","1","mWakefulness=Awake",1),
                ("0","2","mWakefulness=Dozing",1),
                ("0","3","mWakefulness=Awake",1),
                ("0","5","mWakefulness=Awake",1),
                ("0","","mWakefulness=Awake",1),
            )
            for actual,power,dump,expected in cases:
                for name,value in (("actual_brightness",actual),("max_brightness","12750"),("brightness","314"),("bl_power",power)):
                    p = panel / name
                    if value is None:
                        p.unlink(missing_ok=True)
                    else:
                        p.write_text(value+"\n")
                proc = subprocess.run(["sh","-c",body,"test",tmp,dump],capture_output=True,text=True)
                self.assertEqual(expected,proc.returncode,(actual,power,dump,proc.stdout,proc.stderr))
        claim=SOURCE.index("APFS_DATA_CLONE=CONSUMED_ONE_SHOT_BEFORE_FRAMEWORK_STOP")
        self.assertLess(SOURCE.index("EDGE_PANEL_PREFLIGHT=PASS"),claim)
        self.assertLess(SOURCE.index("EDGE_PANEL_STOP_GATE=PASS"),claim)
        self.assertIn('$SH "$SELF_RETURN" switch-panel-off',SOURCE)
        self.assertIn("if ! framework_edge_panel_supported || ! framework_stock_panel_dex; then",SOURCE)
        self.assertNotIn('> "$panel/',block("FRAMEWORK_EDGE_PANEL_GATE"))

    def test_edge_awake_stop_gate_wakes_once_and_refuses_unproven(self):
        body = block("FRAMEWORK_EDGE_PANEL_GATE") + '''
framework_edge_power_dump() { cat "$T/power"; }
timeout() {
    printf '%s\\n' "$*" >> "$T/calls"
    if [ "$MODE" = wake ]; then printf 'mWakefulness=Awake\\n' > "$T/power"; fi
}
T=$1; MODE=$2
framework_edge_wake_before_stop
'''
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            panel = root / "sys/class/backlight/panel0-backlight"
            panel.mkdir(parents=True)
            (panel / "bl_power").write_text("0\n")
            for initial, mode, want, calls in (
                ("Awake", "wake", 0, 0),
                ("Dozing", "wake", 0, 1),
                ("Dozing", "stay", 1, 1),
                ("Unknown", "stay", 1, 1),
            ):
                (root / "power").write_text("mWakefulness=" + initial + "\n")
                (root / "calls").write_text("")
                result = subprocess.run(["sh", "-c", body, "test", tmp, mode],
                                        capture_output=True, text=True)
                self.assertEqual(want, result.returncode, result.stdout + result.stderr)
                self.assertEqual(calls, len((root / "calls").read_text().splitlines()))
        self.assertLess(SOURCE.index("if ! framework_edge_wake_before_stop; then"),
                        SOURCE.index("# BEGIN SM8850_DATA_CLAIM_AT_STOP_GATE"))

    def test_stock_panel_handoff_is_pinned_and_owner_released(self):
        claim=SOURCE.index("APFS_DATA_CLONE=CONSUMED_ONE_SHOT_BEFORE_FRAMEWORK_STOP")
        self.assertLess(SOURCE.index("exact stock display power handoff dex not staged"),claim)
        self.assertIn("ONEIOS_STOCK_DISPLAY_DEX_SHA256_UNSET",block("STOCK_PANEL_DEX_PIN"))
        self.assertIn('sha256sum "$dex"',block("STOCK_PANEL_DEX_PIN"))
        body=SOURCE.split("    --stock-display)",1)[1].split("    --inner|--stock-inner)",1)[0]
        self.assertLess(body.index("framework_stock_admitted ||"),body.index('set -- "$@" --stock-panel-on'))
        self.assertLess(body.index("framework_stock_panel_dex ||"),body.index('set -- "$@" --stock-panel-on'))
        self.assertEqual(1,SOURCE.count('set -- "$@" --stock-panel-on'))

    def test_stock_artifact_gate_selects_exact_dex_only_for_edge(self):
        pins = {
            "xnuhost": "edc22242ab58f625e78c651afa6a2390bc2eefcbbfbfa6097a1c9a64a0222c41",
            "oneios-stock-session": "aa0e102a00210a1d6a2100595e32d02f8df3701a6d241f11c098c7149ef08d0d",
            "oneios-display": "b670ddbc1d9fbcb02fe40e74553cff4ac73d939ea9cb64bbe9e4528a0f07a24c",
            "oneios-display.dex": "44cc35c41dfeeea389301cd01f54bbdc8813a1515565650af9887ea3f3e98ced",
            "liboneios-display.so": "62728b9cbcbb1b16c7154abea4d90df3febb454bc4263c71afb10b523ba790c6",
            "thermalctl": "527a81c056f304e0e0b462cf008c3ab791f10acd5b8a7ada9b67df7b1c56208f",
        }
        old = {name: ("original:" + name).encode() for name in pins}
        new_dex = b"new exact display handoff candidate"
        gate = block("STOCK_STARTUP_ARTIFACT_PIN")
        for name, pin in pins.items():
            self.assertEqual(1, gate.count(pin + ":" + name))
            gate = gate.replace(pin, hashlib.sha256(old[name]).hexdigest())
        panel = block("STOCK_PANEL_DEX_PIN")
        marker = "ONEIOS_STOCK_DISPLAY_DEX_SHA256_UNSET"
        self.assertEqual(1, panel.count(marker))
        new_pin = hashlib.sha256(new_dex).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp)
            bins = stage / "runtime/bin"
            bins.mkdir(parents=True)
            manifest = stage / "thermal.guard.manifest"
            def check(mode, dex, expected, corrupt=None, boot="current", pinned=True):
                for name,data in old.items():
                    (bins / name).write_bytes(data)
                (bins / "oneios-display.dex").write_bytes(dex)
                if corrupt is not None:
                    (bins / corrupt).write_bytes(b"corrupt")
                manifest.write_text("v1 " + boot + " 28\n")
                body = (
                    'STAGE=$1\nFW_EDGE_SPILL=$2\n'
                    'root_only() { [ -f "$1" ] && [ ! -L "$1" ]; }\n'
                    'boot_id() { printf current; }\n'
                    + panel.replace(marker, new_pin if pinned else marker)
                    + gate + '\nframework_stock_startup_qualified'
                )
                p = subprocess.run(["sh","-c",body,"test",tmp,mode],
                                   capture_output=True,text=True)
                self.assertEqual(expected,p.returncode,(mode,corrupt,boot,pinned,p.stdout,p.stderr))
                if expected == 0:
                    self.assertEqual(mode != "default",
                                     "STOCK_DISPLAY_DEX_ADMISSION=EXACT_EDGE_HANDOFF_PIN" in p.stdout)
            check("default",old["oneios-display.dex"],0)
            check("default",new_dex,1)
            for mode in ("0","1","2"):
                check(mode,new_dex,0)
                check(mode,old["oneios-display.dex"],1)
                check(mode,b"unrecognized dex",1)
                check(mode,new_dex,1,pinned=False)
                check(mode,new_dex,1,boot="stale")
                for name in pins:
                    check(mode,new_dex,1,corrupt=name)
            check("3",new_dex,1)
        claim=SOURCE.index("APFS_DATA_CLONE=CONSUMED_ONE_SHOT_BEFORE_FRAMEWORK_STOP")
        self.assertLess(SOURCE.index("framework_stock_startup_qualified ||"),claim)

    def test_unknown_token_is_not_stripped(self):
        body = 'MODE=$1\nFW_PERF_PROFILE=off\n' + block("FRAMEWORK_PERF_PROFILE_ARGS")
        body += '\nprintf "%s\\n" "$FW_PERF_PROFILE" "$@"'
        p = subprocess.run(["sh", "-c", body, "test", "--framework-check", "run", "180", "perf-unknown"],
                           check=True, capture_output=True, text=True)
        self.assertEqual(["off", "--framework-check", "run", "180", "perf-unknown"], p.stdout.splitlines())

    def test_runtime_arguments_and_verbose_trace(self):
        # Replace only the root-owned file read; execute the actual case and
        # argument expansion, with no Android shell or real control directory.
        body = block("FRAMEWORK_PERF_RUNTIME_ARGS").replace(
            'perf_profile=$(cat /data/control/framework.perf-profile 2>/dev/null) ||',
            'perf_profile=$1 ||')
        body = 'die_inner() { exit 71; }\n' + body
        body += '\nprintf "ARG=%s\\n" "$@"\nprintf "VERBOSE=%s\\n" "${ONEIOS_GPU_TRACE-unset}"'
        for profile, expected in (("off", ["ARG="]), ("frame", ["ARG=--set", "ARG=frame-trace=1"]),
                                  ("task", ["ARG=--set", "ARG=perf-task=1"]),
                                  ("frame-task", ["ARG=--set", "ARG=frame-trace=1", "ARG=--set", "ARG=perf-task=1"])):
            with self.subTest(profile=profile):
                p = subprocess.run(["sh", "-c", body, "test", profile],
                                   env={**os.environ, "ONEIOS_GPU_TRACE": "1"}, check=True,
                                   capture_output=True, text=True)
                self.assertEqual(expected, [line for line in p.stdout.splitlines() if line.startswith("ARG=")])
                self.assertIn("VERBOSE=" + ("1" if profile == "off" else "unset"), p.stdout.splitlines())
        p = subprocess.run(["sh", "-c", body, "test", "invalid"], capture_output=True, text=True)
        self.assertEqual(71, p.returncode)

    def test_metadata_and_exec_are_wired(self):
        self.assertIn('printf \'%s\\n\' "$FW_PERF_PROFILE" > "$CTL/framework.perf-profile"', SOURCE)
        # Archive the previous session and persist the new profile before
        # the late one-shot claim. A pre-stop wake/setup refusal must not
        # consume Data; after claim, all paths remain one-shot.
        early = SOURCE.index('framework_block "isolated APFS Data clone was already consumed"')
        claim = SOURCE.index('APFS_DATA_CLONE=CONSUMED_ONE_SHOT_BEFORE_FRAMEWORK_STOP')
        archive = SOURCE.index('archive=$(mktemp -d "$STAGE/logs/session.XXXXXX")', early)
        create = SOURCE.index('mkdir -p "$CTL/base" "$CTL/keys" "$SESSION/tmp"', archive)
        launch = SOURCE.index('> "$CTL/framework.launch"', create)
        perf = SOURCE.index('> "$CTL/framework.perf-profile"', launch)
        cpu = SOURCE.index('> "$CTL/framework.cpu-profile"', perf)
        stop = SOURCE.index('if ! stop_android_framework; then', claim)
        inner = SOURCE.index('--inner 8>&- </dev/null >>"$SESSION/xnuhost.log"', stop)
        self.assertLess(early, archive)
        self.assertLess(archive, create)
        self.assertLess(create, launch)
        self.assertLess(launch, perf)
        self.assertLess(perf, cpu)
        self.assertLess(cpu, claim)
        self.assertLess(claim, stop)
        self.assertLess(stop, inner)
        # The profile token and native capabilities must be checked before
        # Data is claimed; a metadata write failure aborts before stop.
        for anchor in ('# END FRAMEWORK_CPU_PROFILE_ARGS',
                       '# END FRAMEWORK_PERF_PROFILE_ARGS',
                       "grep -Fq 'SM8850_CPU_PROFILE=PRIME_FIRST_ACTIVE'",
                       "grep -Fq 'frame-trace'",
                       "grep -Fq 'perf-task: enabled'"):
            self.assertLess(SOURCE.index(anchor), claim)
        self.assertIn('framework_setup_failed "could not record CPU placement profile"', SOURCE)
        self.assertIn('printf "failed\\n" > "$CTL/state"\n    exit 4', SOURCE)
        self.assertIn('--hz 60 "$@"', SOURCE)
        self.assertIn('framework_setup_failed "could not record performance instrumentation profile"', SOURCE)

if __name__ == "__main__":
    unittest.main()
