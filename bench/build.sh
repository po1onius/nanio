set -euo pipefail
cd "$(dirname "$0")/.."
out=$(realpath -m "${BUILD_DIR:-build}/bench")
mkdir -p "$out/rattle" "$out/../std"
if [[ ! -e "$out/rattle/std" && ! -L "$out/rattle/std" ]]; then
    ln -s ../../std "$out/rattle/std"
fi
export CARGO_TARGET_DIR="$out/target"
export RUSTFLAGS="-C target-cpu=x86-64-v3"
manifest=bench/tokio/Cargo.toml
if ! command -v cargo >/dev/null || ! command -v rustc >/dev/null; then
    exec guix shell rust rust:cargo -- bash bench/build.sh
fi
digest=$(cd bench && "${PYTHON:-python3}" -B -c 'from run import source_digest; print(source_digest())')
rm -f -- "$out/source.sha256" "$out/binaries.sha256"
printf 'Building standard Tokio, experimental Tokio io_uring and the standalone TCP client\n'
rattle_path=$(command -v rattle || echo "$(guix build rattle@0.0-0.3237c14)/bin/rattle")
uring_prefix=${LIBURING:-$(guix build liburing)}
{
    realpath "$rattle_path"
    realpath "$uring_prefix"
    "${CC:-cc}" --version | head -1
} >"$out/toolchain.txt"
rustc -vV >"$out/rustc.txt"
cargo --version >>"$out/rustc.txt"
cargo build --release --locked --manifest-path "$manifest"
cp "$CARGO_TARGET_DIR/release/tokio-bench" "$out/tokio"
cp "$CARGO_TARGET_DIR/release/client" "$out/client"
RUSTFLAGS="$RUSTFLAGS --cfg tokio_unstable" cargo build --release --locked --manifest-path "$manifest" --features uring --bin tokio-bench
cp "$CARGO_TARGET_DIR/release/tokio-bench" "$out/tokio-ring"
printf 'Verifying and optimizing the nanio benchmark\n'
BUILD_DIR="$out/rattle" bash tools/build.sh release bench/main.rt nanio
(
    cd "$out"
    sha256sum tokio tokio-ring client rattle/nanio rattle/nanio.axioms rattle/nanio.verdict >binaries.sha256
)
printf '%s\n' "$digest" >"$out/source.sha256"
