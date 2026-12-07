#!/bin/sh
# Test the production stock clock functions against a private fake sysfs.
# Run: mksh switcher/tests/stock-clocks-test.sh
set -eu
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
SW="$ROOT/switcher/assets/oneios_switch.sh"
D=$(mktemp -d)
trap 'rm -rf "$D"' EXIT HUP INT TERM
T="$D/sysroot" CTL="$D/control"
mkdir -p "$CTL/base"
# Extract the actual functions, without running the switcher's top-level code.
for f in stock_clock_mode stock_clock_target stock_baseline_ok stock_clamp_node stock_clocks_apply clock_readback clocks_tops; do
    eval "$(sed -n "/^$f()/,/^}/p" "$SW")"
done
G=/sys/devices/system/cpu/cpufreq_limit/cpufreq_max_limit
P0=/sys/devices/system/cpu/cpufreq/policy0/scaling_max_freq
P6=/sys/devices/system/cpu/cpufreq/policy6/scaling_max_freq
GM=/sys/kernel/gpu/gpu_max_clock
GH=/sys/class/kgsl/kgsl-3d0/max_gpuclk
floor=/sys/devices/system/cpu/cpufreq/policy6/scaling_min_freq
put() { mkdir -p "$T$(dirname "$1")"; printf '%s\n' "$2" > "$T$1"; }
get() { cat "$T$1"; }
eq() { [ "$(get "$1")" = "$2" ] || { echo "FAIL: $1 expected $2 got $(get "$1")"; exit 1; }; }
echo stock > "$CTL/base/clock-mode"
printf '%s\n' "$G 3398400 -1" "$P0 3187200 3628800" "$P6 3398400 4742400" "$GM 902 1300" "$GH 902000000 1300000000" "$floor 883200 768000" > "$CTL/base/clocks"
put "$G" 3398400; put "$P0" 3187200; put "$P6" 3398400; put "$GM" 902; put "$GH" 902000000; put "$floor" 883200
clocks_tops
eq "$G" 3398400; eq "$P0" 3187200; eq "$P6" 3398400; eq "$GM" 902; eq "$GH" 902000000; eq "$floor" 883200
[ -s "$CTL/clocks.set" ]
echo 'ok 1: stock mode keeps One UI limits and floors'
put "$G" -1; put "$P0" 3628800; put "$P6" 2438400; put "$GM" 1300; put "$GH" 800000000
clocks_tops
eq "$G" 3398400; eq "$P0" 3187200; eq "$P6" 2438400; eq "$GM" 902; eq "$GH" 800000000
echo 'ok 2: only lower maxima; preserve stricter live limits'
stock_clamp_node "$P6" 2039040
eq "$P6" 2039040
stock_clamp_node "$P6" 3398400
eq "$P6" 2039040
echo 'ok 3: cap relaxation cannot raise a stricter live limit'
if stock_clock_target 3398400 garbage >/dev/null; then exit 1; fi
if stock_clock_target 0 3398400 >/dev/null; then exit 1; fi
put "$P6" -1
if stock_clamp_node "$P6" 3398400; then exit 1; fi
put "$P6" 2039040
cp "$CTL/base/clocks" "$CTL/base/original"
sed '/gpu_max_clock/d' "$CTL/base/original" > "$CTL/base/clocks"
if clocks_tops; then exit 1; fi
echo 'ok 4: invalid live limits and incomplete baseline refused'
cp "$CTL/base/original" "$CTL/base/clocks"
rm "$CTL/base/clock-mode"
clocks_tops
eq "$G" -1; eq "$P0" 3628800; eq "$P6" 4742400; eq "$GM" 1300; eq "$GH" 1300000000; eq "$floor" 768000
echo 'ok 5: non-qualification path unchanged'
echo STOCK_CLOCKS_TEST=PASS
