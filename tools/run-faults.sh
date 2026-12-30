set -euo pipefail
cd "$(dirname "$0")/.."
out=$(realpath -m "${BUILD_DIR:-build}/faults")
includes=()
if [[ -n ${LIBURING:-} ]]; then includes+=(-isystem "$LIBURING/include"); fi
mkdir -p "$out"
"${CC:-cc}" -std=gnu11 -O2 -Wall -Wextra -Werror -Wconversion -Wshadow "${includes[@]}" -c tests/faults.c -o "$out/faults.o"
wrap="-Wl,--wrap=io_uring_queue_init,--wrap=nio_interrupt,--wrap=nio_cancel,--wrap=nio_wait,--wrap=nio_peek"
export BUILD_DIR="$out" LDFLAGS="${LDFLAGS:-} $out/faults.o $wrap"
unset NANIO_TEST_SUITE NANIO_TEST_LEGACY NANIO_TEST_CANCEL_BUSY NANIO_TEST_CANCEL_CQE
bash tools/build.sh dev tests/faults.rt faults
timeout 10 "$out/faults"
NANIO_TEST_LEGACY=1 timeout 10 "$out/faults"
NANIO_TEST_CANCEL_BUSY=1 timeout 10 "$out/faults"
NANIO_TEST_CANCEL_CQE=1 timeout 10 "$out/faults"
printf 'Running the full native suite without extended wait arguments\n'
bash tools/build.sh dev tests/main.rt legacy
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
(cd "$work"; NANIO_TEST_SUITE=1 NANIO_TEST_LEGACY=1 timeout 35 "$out/legacy")
