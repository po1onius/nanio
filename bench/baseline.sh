set -euo pipefail
cd "$(dirname "$0")/.."
out=$(realpath -m "${BUILD_DIR:-build}/bench/previous")
revision=$(git rev-parse --verify "${BENCH_REV:-14df003b7157a983aebfb18a269ae7220f2a3ca6}^{commit}")
mkdir -p "$out" "$out/../../std"
if [[ ! -e "$out/std" && ! -L "$out/std" ]]; then
    ln -s ../../std "$out/std"
fi
rm -f -- "$out/workload.sha256" "$out/binaries.sha256"
src=$(mktemp -d "$out/checkout-XXXXXXXX")
trap 'rm -rf -- "$src"' EXIT
mkdir -p "$src/bench"
git archive "$revision" -- dispatch src ffi proofs specs tools examples | tar -xf - -C "$src"
cp bench/*.rt "$src/bench/"
entry=main.rt
if ! grep -Fxq 'pub mod task;' "$src/src/lib.rt"; then entry=legacy.rt; fi
printf '正在构建对照版本 %s，使用 %s 入口和相同的 Rattle 测试负载\n' "$revision" "$entry"
(
    cd "$src"
    BUILD_DIR="$out" bash tools/build.sh release "bench/$entry" nanio
)
printf '%s\n' "$revision" >"$out/revision.txt"
printf '%s\n' "$entry" >"$out/entry.txt"
(
    cd "$out"
    sha256sum nanio nanio.axioms nanio.verdict revision.txt entry.txt >binaries.sha256
)
(cd bench && "${PYTHON:-python3}" -B -c 'from pathlib import Path; from run import workload_digest; import sys; print(workload_digest(Path(sys.argv[1])))' "$src/bench") >"$out/workload.sha256"
