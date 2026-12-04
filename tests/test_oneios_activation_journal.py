import os
import shutil
import subprocess
import tempfile
import time

from pathlib import Path

source_path = (
    Path(__file__).resolve().parents[1]
    / "app-android/app/src/full/assets/root/oneios_root.sh"
)

source = source_path.read_text()

stage_lock = source[
    source.index("stage_ok() {"):
    source.index("kind_ok() {")
]

ownership = source[
    source.index("mine() {"):
    source.index("boot_id() {")
]

journal = source[
    source.index("stage_recover() {"):
    source.index("\ndo_begin() {")
]

assert 'mktemp -d "$j.done-XXXXXX"' in journal

harness = r'''
set -u

STAGE="$1"
ACTION="$2"
KIND="$3"
TRACE="$4"

T=fixture
OWNER=$(id -u)

[ "$OWNER" != 0 ] || exit 90

case "$STAGE" in
    /tmp/oneios-journal-*) ;;
    *) exit 91 ;;
esac

die() {
    echo "FAILED: $*"
    exit 4
}

refuse() {
    echo "@@REFUSED $*"
    exit 2
}

counter=0

hook() {
    counter=$((counter + 1))

    printf '%s|%s\n' "$counter" "$*" >> "$TRACE"

    if [ "${PAUSE_AFTER:-0}" = "$counter" ]; then
        command touch "$TRACE.ready"

        while [ ! -f "$TRACE.release" ]; do
            sleep 0.02
        done
    fi

    if [ "${FAULT_AFTER:-0}" = "$counter" ]; then
        kill -KILL "$$"
    fi

    return 0
}

mv() {
    command mv "$@" || return $?
    hook mv "$@"
}

rm() {
    command rm "$@" || return $?
    hook rm "$@"
}

mkdir() {
    command mkdir "$@" || return $?
    hook mkdir "$@"
}

touch() {
    command touch "$@" || return $?
    hook touch "$@"
}
''' + ownership + stage_lock + journal + r'''

stage_lock

case "$ACTION" in
    activate) stage_activate "$KIND" ;;
    recover) stage_recover "$KIND" ;;
    *) exit 92 ;;
esac
'''

shells = [shutil.which("bash")]

mksh = os.environ.get("ONEOS_TEST_MKSH", "")

if mksh and os.access(mksh, os.X_OK):
    shells.append(mksh)

passed = 0
failed = 0
concurrency_blockers = 0

def invoke(shell, stage, action, kind, trace, fault=0):
    trace.unlink(missing_ok=True)

    env = dict(os.environ)
    env["FAULT_AFTER"] = str(fault)
    env["PAUSE_AFTER"] = "0"

    return subprocess.run(
        [
            shell, "-c", harness, "journal-fixture",
            str(stage), action, kind, str(trace)
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )

def seed(stage, kind, existing):
    stage.mkdir(mode=0o700)

    if existing:
        (stage / kind).mkdir()
        (stage / kind / "payload").write_text("old")

        for suffix in (".sha256", ".ids", ".conf"):
            (stage / (kind + suffix)).write_text(
                "old" + suffix
            )

    (stage / (kind + ".new")).mkdir()

    (stage / (kind + ".new") / "payload").write_text("new")

    for suffix in (".sha256", ".ids"):
        (stage / (kind + ".new" + suffix)).write_text(
            "new" + suffix
        )

    (stage / (kind + ".conf.new")).write_text("new.conf")
    (stage / "unrelated").write_text("untouched")

def verify(stage, kind, expected):
    paths = [
        (stage / kind / "payload", ""),
        (stage / (kind + ".sha256"), ".sha256"),
        (stage / (kind + ".ids"), ".ids"),
        (stage / (kind + ".conf"), ".conf"),
    ]

    if expected is None:
        assert not (stage / kind).exists()

        for path, suffix in paths[1:]:
            assert not path.exists(), str(path)
    else:
        for path, suffix in paths:
            assert path.read_text() == expected + suffix, str(path)

    assert not (stage / (kind + ".activate")).exists()
    assert (stage / "unrelated").read_text() == "untouched"

def check(label, fn):
    global passed, failed

    try:
        fn()
        passed += 1
        print(f"PASS {label}", flush=True)
    except Exception as e:
        failed += 1
        print(f"FAIL {label}: {e!r}", flush=True)

with tempfile.TemporaryDirectory(
    prefix="oneios-journal-", dir="/tmp"
) as directory:
    top = Path(directory)

    for shell in shells:
        name = Path(shell).name

        for kind in ("runtime", "image"):
            for existing in (False, True):
                case = top / f"{name}-{kind}-{int(existing)}"
                case.mkdir()

                baseline = case / "baseline"
                trace = case / "trace"

                seed(baseline, kind, existing)

                result = invoke(
                    shell, baseline, "activate", kind, trace
                )

                assert result.returncode == 0, result.stderr
                verify(baseline, kind, "new")

                events = trace.read_text().splitlines()

                commit = next(
                    i for i, line in enumerate(events, 1)
                    if "|touch " in line and line.endswith("/committed")
                )

                old = "old" if existing else None

                print(
                    f"PLAN shell={name} kind={kind} "
                    f"existing={existing} points={len(events)} "
                    f"commit_point={commit}",
                    flush=True,
                )

                # Crash after every observed mutating command.
                for point in range(1, len(events) + 1):

                    def activation_crash():
                        stage = case / f"activate-{point}"
                        seed(stage, kind, existing)

                        result = invoke(
                            shell, stage, "activate", kind,
                            trace, fault=point
                        )

                        assert result.returncode == -9, result

                        recovered = invoke(
                            shell, stage, "recover", kind, trace
                        )

                        assert recovered.returncode == 0, recovered

                        verify(
                            stage, kind,
                            "new" if point >= commit else old
                        )

                    check(
                        f"{name}/{kind}/existing={existing}"
                        f"/activation-crash-{point}",
                        activation_crash,
                    )

                # Crash again while rolling back an interrupted activation.
                interrupted = case / "interrupted"
                seed(interrupted, kind, existing)

                result = invoke(
                    shell, interrupted, "activate", kind,
                    trace, fault=commit - 1
                )

                assert result.returncode == -9

                sample = case / "rollback-sample"
                shutil.copytree(interrupted, sample)

                result = invoke(
                    shell, sample, "recover", kind, trace
                )

                assert result.returncode == 0
                verify(sample, kind, old)

                recovery_points = len(trace.read_text().splitlines())

                for point in range(1, recovery_points + 1):

                    def rollback_crash():
                        stage = case / f"rollback-{point}"
                        shutil.copytree(interrupted, stage)

                        result = invoke(
                            shell, stage, "recover", kind,
                            trace, fault=point
                        )

                        assert result.returncode == -9, result

                        result = invoke(
                            shell, stage, "recover", kind, trace
                        )

                        assert result.returncode == 0, result
                        verify(stage, kind, old)

                    check(
                        f"{name}/{kind}/existing={existing}"
                        f"/rollback-crash-{point}",
                        rollback_crash,
                    )


        import hashlib

        # Public verbs must refuse while another process owns
        # the stage lock. Test both same-shell and mixed-shell
        # contention, without executing anything on Android.

        fake_root = top / f"{name}-public-root"
        stage = fake_root / "data/local/tmp/oneios"
        stage.parent.mkdir(parents=True)

        seed(stage, "runtime", True)

        trace = top / f"{name}-concurrent-trace"
        ready = Path(str(trace) + ".ready")
        release = Path(str(trace) + ".release")

        env = dict(os.environ)
        env["FAULT_AFTER"] = "0"
        env["PAUSE_AFTER"] = "3"

        owner = subprocess.Popen(
            [shell, "-c", harness, "journal-fixture",
             str(stage), "activate", "runtime", str(trace)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        try:
            deadline = time.monotonic() + 10

            while not ready.exists():
                if owner.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError(
                        "activation did not reach barrier"
                    )
                time.sleep(0.02)

            backup = stage / "runtime.activate/runtime/payload"

            assert backup.read_text() == "old"

            digest = hashlib.sha256(b"x").hexdigest()

            commands = (
                ["begin", "runtime"],
                ["begin", "image"],
                ["receive", "runtime", "x", "1", digest, "0644"],
                ["finish", "runtime", "2", "0.1.0", "1",
                 "bin/xnuhost", "1", "0"],
                ["script", "oneios_switch.sh", "1", digest],
                ["remove"],
            )

            for contender_shell in shells:
                contender_name = Path(contender_shell).name

                contender = invoke(
                    contender_shell, stage, "recover", "runtime",
                    top / f"{name}-{contender_name}-contender"
                )

                assert contender.returncode == 2, contender
                assert "another staging operation is running" in contender.stdout

                for args in commands:
                    result = subprocess.run(
                        [contender_shell, str(source_path), *args],
                        env={
                            **os.environ,
                            "ONEIOS_TEST_ROOT": str(fake_root),
                        },
                        input="x",
                        text=True,
                        capture_output=True,
                        timeout=10,
                    )

                    assert result.returncode == 2, (args, result)
                    assert "another staging operation is running" in result.stdout

                    assert owner.poll() is None
                    assert backup.read_text() == "old"

                    print(
                        f"PUBLIC_VERB_LOCK=PASS "
                        f"owner={name} "
                        f"contender={contender_name} "
                        f"args={args}",
                        flush=True,
                    )

                print(
                    f"CONTENTION_PAIR=PASS "
                    f"owner={name} contender={contender_name}",
                    flush=True,
                )

            release.touch()

            stdout, stderr = owner.communicate(timeout=10)

            assert owner.returncode == 0, (stdout, stderr)
            verify(stage, "runtime", "new")

            result = invoke(
                shell, stage, "recover", "runtime", trace
            )

            assert result.returncode == 0, result
            verify(stage, "runtime", "new")

            print(f"CONCURRENT_RECOVERY=PASS shell={name}")

        except Exception as e:
            concurrency_blockers += 1
            print(f"CONCURRENT_RECOVERY=FAIL shell={name}: {e!r}")

        finally:
            release.touch()

            if owner.poll() is None:
                owner.kill()
                owner.communicate(timeout=10)

print(f"JOURNAL_CRASH_TESTS_PASS={passed}")
print(f"JOURNAL_CRASH_TESTS_FAIL={failed}")
print(f"JOURNAL_CONCURRENCY_BLOCKERS={concurrency_blockers}")

raise SystemExit(
    1 if failed or concurrency_blockers else 0
)
