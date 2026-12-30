set -euo pipefail
export LC_ALL=C
cd "$(dirname "$0")/.."
project=$PWD
out=$(realpath -m "${BUILD_DIR:-build}")
mode=${1:-verify}
threads=${RATTLE_THREADS:-8}
mkdir -p "$out"
case $mode in
    verify|release|std|dev) ;;
    *) echo "Invalid build mode $mode" >&2; exit 2 ;;
esac
if ! command -v rattle >/dev/null; then
    prefix=$(guix build rattle@0.0-0.3237c14)
    export PATH="$prefix/bin:$PATH"
fi
export RATTLE_LIB=${RATTLE_LIB:-$(dirname "$(realpath "$(command -v rattle)")")/../lib/rattle}
uring=${LIBURING:-$(guix build liburing)}
read -r -a cflags <<< "${CFLAGS:-}"
read -r -a ldflags <<< "${LDFLAGS:-}"
std=$out/std
args=(--threads "$threads")
contracts=()
objects=()
theorems=()
exports=()
interfaces=()
common=()
if [[ $mode != dev ]]; then
    if [[ ! -f "$std/std.ok" ]]; then bash tools/verify-std.sh; fi
    if [[ $mode == std ]]; then exit 0; fi
    cd "$std/source/rattle"
    common=(--logic-hashes "$std/logic.hashes" --checked-logic "$std/logic")
    while read -r key dir; do
        common+=(--logic "$key=$std/source/rattle/$dir")
    done < "$std/libraries"
fi
for key in core os access global alloc heap std; do
    contracts+=(--contracts "$std/$key.contracts")
    theorems+=("$std/$key.theorem")
    objects+=("$RATTLE_LIB/$key.rto")
    exports+=("$RATTLE_LIB/$key.rtg")
done

add_interface() {
    interfaces+=(--interface "$1.rti" --codegen-interface "$1.rtc")
}

check_defaults() {
    local file=$1 key=$2 profile=$3
    grep -Fxq '#![total]' "$file" || { echo "$file is missing crate-wide total" >&2; exit 1; }
    if [[ $key == app && $profile == std ]]; then
        echo "Standard waker entry point preserves the caller's panic contract"
        return
    fi
    grep -Fxq '#![never_panics]' "$file" || { echo "$file is missing crate-wide never_panics" >&2; exit 1; }
}

compile_crate() {
    local key=$1 dir=$2 file=$3 base=$out/$1 path
    local flags=(--crate-name "$key" "${args[@]}")
    local sources=("${flags[@]}" "${interfaces[@]}")
    local specs=() proofs=()
    printf 'Compiling %s\n' "$file"
    check_defaults "$file" "$key" "${4:-native}"
    if [[ $key != app ]]; then
        rattle interface "${sources[@]}" --output "$base.rti" --codegen-output "$base.rtc" "$file"
    fi
    rattle bodies "${sources[@]}" --output "$base.rtb" --export-output "$base.rtg" "$file"
    if [[ $mode != dev ]]; then
        for path in "$dir"/specs/*.antt; do
            if [[ -e $path ]]; then specs+=(--antt "${path##*/}=$path"); fi
        done
        for path in "$dir"/proofs/*.antt; do
            if [[ -e $path ]]; then proofs+=(--antt "${path##*/}=$path"); fi
        done
        if [[ $key == app && ${#proofs[@]} == 0 ]]; then
            proofs+=(--antt "Lib.antt=$project/examples/proofs/Lib.antt")
        fi
        printf 'Checking contracts, proofs and types for %s\n' "$key"
        rattle contracts "${sources[@]}" "${common[@]}" "${contracts[@]}" "${specs[@]}" --output "$base.contracts" "$file"
        rattle theorem "${sources[@]}" "${common[@]}" "${contracts[@]}" --contracts "$base.contracts" "${proofs[@]}" --output "$base.theorem" "$file"
        rattle typing "${flags[@]}" "${common[@]}" "${contracts[@]}" --output "$base.typing" "$base.theorem"
    fi
    rattle object "${flags[@]}" --output "$base.rto" "$base.rtb" "${exports[@]}"
    add_interface "$base"
    contracts+=(--contracts "$base.contracts")
    theorems+=("$base.theorem")
    objects+=("$base.rto")
    exports+=("$base.rtg")
}

link_app() (
    local file=$1 name=$2
    if [[ $file != /* ]]; then file=$project/$file; fi
    compile_crate app "$(dirname "$file")" "$file" "${3:-native}"
    local target=$out/$name
    rattle imports --crate-name app --output "$target.imports.o" "${objects[@]}"
    "${CC:-cc}" "$target.imports.o" "$out/uring.o" -L"$uring/lib" -Wl,-rpath,"$uring/lib" -luring -pthread "${ldflags[@]}" -o "$target.image"
    local link=(--crate-name app --image "$target.image" --output "$target" "${args[@]}")
    if [[ $mode == dev ]]; then
        rattle link --unproved "${link[@]}" "${objects[@]}"
        exit 0
    fi
    local axioms=() symbol
    local trusted=(nio_log nio_ring nio_exit nio_wait nio_interrupt nio_peek nio_cancel nio_submit
        nio_copy nio_release nio_close nio_socket nio_addr nio_try_recv nio_try_send nio_nodelay nio_clock)
    for symbol in "${trusted[@]}"; do
        axioms+=(--axiom "nanio::ffi::$symbol")
    done
    if [[ $mode == release ]]; then link+=(-O3 --whole-program); fi
    if ! rattle verdict "${link[@]}" "${common[@]}" "${axioms[@]}" "${theorems[@]}" >"$target.verdict" 2>&1; then
        cat "$target.verdict" >&2
        exit 1
    fi
    awk -v RS='' '/^axiom / {
        if ($2 !~ /^nanio::ffi::nio_[a-z_0-9]+,$/ || !index($0, "\n    #[never_panics]\n")) {
            print "Unexpected external assumption", $2 > "/dev/stderr"
            exit 1
        }
        n++
    } END { if (!n) exit 1; printf "Checked %d external no-panic assumptions\n", n }' "$target.axioms"
    if ! diff -u "$project/ffi/assumptions.txt" "$target.axioms"; then
        echo "External assumptions differ from reviewed declarations. Check symbols, types, layouts and contracts." >&2
        exit 1
    fi
    printf 'Built %s\n' "$target"
)

opcodes() {
    sed -En '/^    [A-Z_]+ = [0-9]+,$/p' "$1"
}

if ! cmp <(opcodes "$project/src/ffi.rt") <(opcodes "$project/ffi/uring.c"); then
    echo "Rattle and C I/O operation codes differ" >&2
    exit 1
fi

add_interface "$RATTLE_LIB/core"
add_interface "$RATTLE_LIB/std"
compile_crate dispatch "$project/dispatch" "$project/dispatch/src/lib.rt"
trial=("${args[@]}" "${common[@]}" "${interfaces[@]}" "${contracts[@]}")
compile_crate nanio "$project" "$project/src/lib.rt"
"${CC:-cc}" -std=gnu11 -O2 -Wall -Wextra -Werror -Wconversion -Wshadow -isystem "$uring/include" "${cflags[@]}" -c "$project/ffi/uring.c" -o "$out/uring.o"
case ${2:-} in
    '') ;;
    proof-check)
        [[ $mode == verify ]] || { echo "Counterexamples require full library and entry point proofs" >&2; exit 2; }
        link_app tests/main.rt proof-test
        link_app tests/standard.rt proof-standard std
        "${PYTHON:-python3}" -B "$project/tests/proof_check.py" "$project" "$out" "${trial[@]}"
        ;;
    suite)
        link_app tests/main.rt test
        link_app tests/standard.rt standard std
        link_app examples/basic.rt basic
        link_app examples/echo.rt echo
        ;;
    *) link_app "$2" "${3:-app}" "${4:-native}" ;;
esac
