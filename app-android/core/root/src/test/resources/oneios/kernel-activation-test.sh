#!/usr/bin/env mksh
# Production kernel activation/restore regression under mksh. It runs the real app root script (not a finish-kernel
# stub), builds the AHB1 manifest shape with and without the optional kernel.kc.hashes entry, and then uses the
# real oneios-tool phone image-check contract against a stand-in ADB phone.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
ROOTSH=${ONEIOS_ROOT_SH:-}
if [ -z "$ROOTSH" ]; then
    p=$HERE
    while [ "$p" != / ] && [ ! -f "$p/app-android/app/src/full/assets/root/oneios_root.sh" ]; do p=$(dirname "$p"); done
    ROOTSH=$p/app-android/app/src/full/assets/root/oneios_root.sh
fi
[ -f "$ROOTSH" ] || { echo "FAIL: no oneios_root.sh (set ONEIOS_ROOT_SH)"; exit 1; }
TOOL=${ONEIOS_TOOL:?set ONEIOS_TOOL to the real oneios-tool binary}
FAKE_ADB=${ONEIOS_FAKE_ADB:?set ONEIOS_FAKE_ADB to tools/oneios-tool/tests/phone/fake-adb.sh}
MKSH=${MKSH:-mksh}
D=$(mktemp -d)
trap 'if [ "${KEEP:-0}" != 1 ]; then rm -rf "$D"; else echo "TEST_DIR=$D"; fi' EXIT HUP INT TERM

make_case() { # <dir> <with-hashes-entry>
    case_dir=$1 with=$2
    T=$case_dir/root
    STAGE=$T/data/local/tmp/oneios
    BID=xnu-12377.121.6-ios-27.0.1-24A446-test
    OLD_BID=old-bid
    mkdir -p "$STAGE/image" "$STAGE/kb" "$STAGE/make-kernel/out" "$STAGE/kernel-build/$BID" "$STAGE/kernel-build/$OLD_BID" "$T/proc/sys/kernel/random"
    chmod 700 "$STAGE" "$STAGE/image" "$STAGE/kb" "$STAGE/make-kernel" "$STAGE/make-kernel/out" "$STAGE/kernel-build" "$STAGE/kernel-build/$BID" "$STAGE/kernel-build/$OLD_BID"
    printf 'test-boot\n' > "$T/proc/sys/kernel/random/boot_id"
    printf 'format=1\nversion=0.1.0\nsession_abi=1\nxnuhost=1\nimage_formats=1\nplaceholder=0\n' > "$STAGE/runtime.conf"
    xnu=$case_dir/xnu.macho
    kcache=$case_dir/kernelcache.macho
    printf 'xnu payload\n' > "$xnu"
    printf 'kernelcache payload\n' > "$kcache"
    cp "$kcache" "$STAGE/kb/kernelcache.macho"
    xnu_sha=$(sha256sum "$xnu" | cut -d' ' -f1)
    kc_sha=$(sha256sum "$kcache" | cut -d' ' -f1)
    printf '%s  kernel/xnu.macho\n' "$xnu_sha" > "$STAGE/runtime.sha256"
    printf '%s\n' "$kc_sha" > "$STAGE/kb/kernelcache.sha256"
    printf '{"inputs": {"kernel": {"sha256": "%s"}, "kernelcache": {"sha256": "%s"}}}\n' "$xnu_sha" "$kc_sha" > "$STAGE/make-kernel/out/kernel.kc.build.json"
    printf '{}\n' > "$STAGE/make-kernel/out/kernel.kc.prelink.json"
    printf '{}\n' > "$STAGE/make-kernel/out/kernel.kc.binds.json"
    printf '{}\n' > "$STAGE/kernel-build/$BID/kernel.kc.binds.json"
    printf '{}\n' > "$STAGE/kernel-build/$OLD_BID/kernel.kc.binds.json"
    printf 'old kernel\n' > "$STAGE/image/kernel.kc"
    printf 'old hashes\n' > "$STAGE/image/kernel.kc.hashes"
    printf 'os image\n' > "$STAGE/image/os.img"
    printf 'os hashes\n' > "$STAGE/image/os.img.hashes"
    old_kc_sha=$(sha256sum "$STAGE/image/kernel.kc" | cut -d' ' -f1)
    old_h_sha=$(sha256sum "$STAGE/image/kernel.kc.hashes" | cut -d' ' -f1)
    old_os_sha=$(sha256sum "$STAGE/image/os.img" | cut -d' ' -f1)
    old_os_h_sha=$(sha256sum "$STAGE/image/os.img.hashes" | cut -d' ' -f1)
    old_kc_size=$(stat -c %s "$STAGE/image/kernel.kc")
    old_h_size=$(stat -c %s "$STAGE/image/kernel.kc.hashes")
    old_os_size=$(stat -c %s "$STAGE/image/os.img")
    {
        printf '{\n'
        printf '  "format": 1,\n  "name": "oneios-image",\n  "os": "iOS",\n  "version": "27.0.1",\n  "build": "24A446",\n  "device": "iPhone18,2",\n'
        printf '  "data": {\n    "seed": "apfs-seed",\n    "volume_uuid": "11111111-2222-3333-4444-555555555555",\n    "volume_name": "Data",\n    "case_sensitive": true,\n    "store_gib": 8\n  },\n'
        printf '  "files": [\n'
        printf '    {\n      "path": "kernel.kc",\n      "size": %s,\n      "sha256": "%s",\n      "role": "kernel",\n      "format": "kernel-collection",\n      "read_only": true,\n      "hashes": "kernel.kc.hashes"\n    },\n' "$old_kc_size" "$old_kc_sha"
        if [ "$with" = yes ]; then
            printf '    {\n      "path": "kernel.kc.hashes",\n      "size": %s,\n      "sha256": "%s",\n      "role": "hashes",\n      "format": "oneios-hash-list-1"\n    },\n' "$old_h_size" "$old_h_sha"
        fi
        printf '    {\n      "path": "os.img",\n      "size": %s,\n      "sha256": "%s",\n      "role": "os",\n      "format": "apfs-raw",\n      "read_only": true,\n      "hashes": "os.img.hashes",\n      "apfs": {\n        "block_size": 4096,\n        "volume_uuid": "AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE",\n        "volume_name": "System"\n      }\n    }\n' "$old_os_size" "$old_os_sha"
        printf '  ],\n  "tweaks": {\n    "preserve": "yes"\n  }\n}\n'
    } > "$STAGE/image/manifest.json"
    (
        cd "$STAGE/image"
        sha256sum kernel.kc kernel.kc.hashes os.img os.img.hashes manifest.json > "$STAGE/image.sha256"
    )
    (
        cd "$STAGE/image"
        for f in kernel.kc kernel.kc.hashes os.img os.img.hashes manifest.json; do
            printf '%s %s\n' "$(stat -c '%d:%i:%s:%Y' "$f")" "$f"
        done > "$STAGE/image.ids"
    )
    printf 'format=1\nversion=27.0.1\nbuild=24A446\nkernel_build_id=%s\nkernel_kc_sha256=%s\n' "$OLD_BID" "$old_kc_sha" > "$STAGE/image.conf"
    chmod 600 "$STAGE/runtime.conf" "$STAGE/runtime.sha256" "$STAGE/kb/kernelcache.macho" "$STAGE/kb/kernelcache.sha256" "$STAGE/make-kernel/out/"* "$STAGE/kernel-build/$BID/"* "$STAGE/kernel-build/$OLD_BID/"* "$STAGE/image.sha256" "$STAGE/image.ids" "$STAGE/image.conf"
    chmod 644 "$STAGE/image/"*
    printf 'new kernel payload\n' > "$STAGE/make-kernel/out/kernel.kc"
    printf 'new hashes payload\n' > "$STAGE/make-kernel/out/kernel.kc.hashes"
    chmod 600 "$STAGE/make-kernel/out/kernel.kc" "$STAGE/make-kernel/out/kernel.kc.hashes"
    new_kc_sha=$(sha256sum "$STAGE/make-kernel/out/kernel.kc" | cut -d' ' -f1)
    new_h_sha=$(sha256sum "$STAGE/make-kernel/out/kernel.kc.hashes" | cut -d' ' -f1)
    new_kc_size=$(stat -c %s "$STAGE/make-kernel/out/kernel.kc")
    new_h_size=$(stat -c %s "$STAGE/make-kernel/out/kernel.kc.hashes")
    cp "$STAGE/image/manifest.json" "$case_dir/manifest.before"
    cp "$STAGE/image.sha256" "$case_dir/image.sha256.before"
    cp "$STAGE/image.ids" "$case_dir/image.ids.before"
    cp "$STAGE/image.conf" "$case_dir/image.conf.before"
    cp "$STAGE/image/kernel.kc" "$case_dir/kernel.before"
    cp "$STAGE/image/kernel.kc.hashes" "$case_dir/hashes.before"
}

check_image() {
    install_su
    ( PATH="$T/.fake/bin:$PATH" FAKE_PHONE="$T" ANDROID_SERIAL=FAKE0001 ADB="$FAKE_ADB" "$TOOL" phone image-check ) > "$case_dir/check" 2>&1
}

assert_manifest() { # <with> <new-size> <new-sha> <new-h-size> <new-h-sha>
    with=$1; ns=$2; nh=$3; hs=$4; hh=$5
    grep -Fq "\"size\": $ns," "$STAGE/image/manifest.json" || fail "kernel.kc size not rewritten"
    grep -Fq "\"sha256\": \"$nh\"" "$STAGE/image/manifest.json" || fail "kernel.kc sha not rewritten"
    grep -Fq '"volume_uuid": "11111111-2222-3333-4444-555555555555"' "$STAGE/image/manifest.json" || fail "Data metadata changed"
    grep -Fq '"volume_name": "System"' "$STAGE/image/manifest.json" || fail "APFS metadata changed"
    grep -Fq '"preserve": "yes"' "$STAGE/image/manifest.json" || fail "tweaks changed"
    if [ "$with" = yes ]; then
        grep -Fq "\"size\": $hs," "$STAGE/image/manifest.json" || fail "hashes size not rewritten"
        grep -Fq "\"sha256\": \"$hh\"" "$STAGE/image/manifest.json" || fail "hashes sha not rewritten"
        [ "$(awk '/"path": *"kernel\.kc\.hashes"/ { n++ } END { print n + 0 }' "$STAGE/image/manifest.json")" = 1 ] || fail "hashes entry count"
    else
        if awk '/"path": *"kernel\.kc\.hashes"/ { found = 1 } END { exit !found }' "$STAGE/image/manifest.json"; then
            fail "optional hashes entry was added"
        fi
    fi
    [ "$(awk '$2 == "kernel.kc" { print $1 }' "$STAGE/image.sha256")" = "$nh" ] || fail "image.sha256 kernel"
    [ "$(awk '$2 == "kernel.kc.hashes" { print $1 }' "$STAGE/image.sha256")" = "$hh" ] || fail "image.sha256 hashes"
    [ "$(awk '$2 == "kernel.kc" { print $1 }' "$STAGE/image.ids")" = "$(stat -c '%d:%i:%s:%Y' "$STAGE/image/kernel.kc")" ] || fail "image.ids kernel"
    [ "$(awk '$2 == "kernel.kc.hashes" { print $1 }' "$STAGE/image.ids")" = "$(stat -c '%d:%i:%s:%Y' "$STAGE/image/kernel.kc.hashes")" ] || fail "image.ids hashes"
    [ "$(awk -F= '$1 == "kernel_kc_sha256" { print $2 }' "$STAGE/image.conf" | tail -n 1)" = "$nh" ] || fail "image.conf kernel sha"
    check_image || { cat "$case_dir/check"; fail "image-check refused the activated set"; }
}

run_case() { # <name> <with>
    case_dir=$1 with=$2
    make_case "$D/$case_dir" "$with"
    ONEIOS_TEST_ROOT="$T" "$MKSH" "$ROOTSH" finish kernel "$new_kc_sha" "$BID" > "$case_dir/finish" 2>&1 || { cat "$case_dir/finish"; fail "finish kernel failed"; }
    grep -q '^@@OK finish kernel ' "$case_dir/finish" || { cat "$case_dir/finish"; fail "finish kernel did not report success"; }
    check_image || { cat "$case_dir/check"; fail "image-check refused the activated set"; }
    assert_manifest "$with" "$new_kc_size" "$new_kc_sha" "$new_h_size" "$new_h_sha"
    ONEIOS_TEST_ROOT="$T" "$MKSH" "$ROOTSH" restore kernel > "$case_dir/restore" 2>&1 || { cat "$case_dir/restore"; fail "restore kernel failed"; }
    cmp -s "$case_dir/manifest.before" "$STAGE/image/manifest.json" || fail "restore did not put the old manifest back"
    cmp -s "$case_dir/image.sha256.before" "$STAGE/image.sha256" || fail "restore did not put image.sha256 back"
    awk '$2 != "kernel.kc" && $2 != "kernel.kc.hashes" && $2 != "manifest.json"' "$case_dir/image.ids.before" > "$case_dir/ids.stable.before"
    awk '$2 != "kernel.kc" && $2 != "kernel.kc.hashes" && $2 != "manifest.json"' "$STAGE/image.ids" > "$case_dir/ids.stable.after"
    cmp -s "$case_dir/ids.stable.before" "$case_dir/ids.stable.after" || fail "restore changed unrelated image.ids entries"
    for f in kernel.kc kernel.kc.hashes manifest.json; do
        [ "$(awk -v p="$f" '$2 == p { print $1 }' "$STAGE/image.ids")" = "$(stat -c '%d:%i:%s:%Y' "$STAGE/image/$f")" ] ||
            fail "restore left image.ids stale for $f"
    done
    cmp -s "$case_dir/image.conf.before" "$STAGE/image.conf" || fail "restore did not put image.conf back"
    cmp -s "$case_dir/kernel.before" "$STAGE/image/kernel.kc" || fail "restore did not put kernel.kc back"
    cmp -s "$case_dir/hashes.before" "$STAGE/image/kernel.kc.hashes" || fail "restore did not put kernel.kc.hashes back"
    check_image || { cat "$case_dir/check"; fail "image-check refused the restored set"; }
    echo "ok: $case_dir (hashes entry $with)"
}

fail() { echo "FAIL: $*"; exit 1; }

# The real image-check needs the stand-in ADB's root su.
mkdir -p "$D/bin"
cat > "$D/bin/su" <<'EOF'
#!/bin/sh
[ "${1:-}" = -c ] || { echo "su: only -c is supported here" >&2; exit 2; }
shift
if [ "${1:-}" = "sh -s" ]; then
    [ -n "${FAKE_REWRITE:-}" ] || { echo "su: FAKE_REWRITE is missing" >&2; exit 2; }
    "$FAKE_REWRITE" | sh -s
    exit $?
fi
exec sh -c "$1"
EOF
chmod 700 "$D/bin/su"
printf '#!/bin/sh\necho 0\n' > "$D/bin/id"
chmod 700 "$D/bin/id"
# fake-adb sets PATH to $FAKE_PHONE/.fake/bin; install the stand-in root tools for it too.
install_su() {
    mkdir -p "$T/.fake/bin"
    cp "$D/bin/su" "$T/.fake/bin/su"
    cp "$D/bin/id" "$T/.fake/bin/id"
    chmod 700 "$T/.fake/bin/su" "$T/.fake/bin/id"
}

run_case with-hashes yes
run_case without-hashes no
echo 'KERNEL_ACTIVATION_MKSH_TEST=PASS'
