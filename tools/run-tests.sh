set -euo pipefail
out=$(realpath "${BUILD_DIR:-build}")
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
limit=$(ulimit -Sn)
if [[ $limit == unlimited || $limit -gt 128 ]]; then ulimit -Sn 128; fi
test_limit=32
if [[ $limit != unlimited && $limit -lt 32 ]]; then test_limit=$limit; fi
rounds=${ROUNDS:-1}
if [[ ! $rounds =~ ^[1-9][0-9]*$ ]]; then echo "Invalid test round count" >&2; exit 1; fi
timeout 15 "$out/basic"
printf 'Checking shared ring fallback when a worker cannot create its own ring\n'
(ulimit -Sn 4; timeout 15 "$out/basic")
for ((i = 0; i < rounds; i++)); do
    timeout 15 "$out/standard"
    (cd "$work"; ulimit -Sn "$test_limit"; timeout 25 "$out/test")
    if [[ -n $(find "$work" -mindepth 1 -print -quit) ]]; then
        echo "Filesystem tests left files behind" >&2
        exit 1
    fi
done
timeout 35 "${PYTHON:-python3}" -B tests/interop.py "$out/echo"
