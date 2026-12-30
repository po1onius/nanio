set -euo pipefail
export LC_ALL=C
project=$(dirname "$0")/..

opcodes() {
    sed -En '/^    [A-Z_]+ = [0-9]+,$/p' "$1"
}

rattle_ops=$(opcodes "$project/src/ffi.rt")
c_ops=$(opcodes "$project/ffi/uring.c")
if [[ -z $rattle_ops || $rattle_ops != "$c_ops" ]]; then
    echo "Rattle and C I/O operation codes differ" >&2
    exit 1
fi

if [[ $# == 0 ]]; then exit 0; fi
awk -v RS='' '/^axiom / {
    if ($2 !~ /^nanio::ffi::nio_[a-z_0-9]+,$/ || !index($0, "\n    #[never_panics]\n")) {
        print "Unexpected external assumption", $2 > "/dev/stderr"
        exit 1
    }
    n++
} END { if (!n) exit 1; printf "Checked %d external no-panic assumptions\n", n }' "$1"
if ! diff -u "$project/ffi/assumptions.txt" "$1"; then
    echo "External assumptions differ from reviewed declarations. Check symbols, types, layouts and contracts." >&2
    exit 1
fi
