set -euo pipefail
export LC_ALL=C
out=$(realpath -m "${BUILD_DIR:-build}/std")
threads=${RATTLE_THREADS:-8}
mkdir -p "$out"
if [[ ! -f "$out/source.ok" ]]; then
    archive=${RATTLE_SOURCE:-$out/rattle-3237c14.tar.gz}
    if [[ -z ${RATTLE_SOURCE:-} ]]; then
        echo "Downloading Rattle 3237c14 for standard library verification"
        curl -fsSL --retry 3 -o "$archive" https://codeload.github.com/anthropics/rattle/tar.gz/3237c1496bb7566637d2bacf51c67d8c984d4e56
    fi
    echo "4e5d430bc3da0ac290af65d97899923e08cb2941e95258d198666c8b752446f0  $archive" | sha256sum -c -
    mkdir -p "$out/source"
    tar -xf "$archive" -C "$out/source" --strip-components=1
    touch "$out/source.ok"
fi
cd "$out/source/rattle"
source bootstrap/steps.sh
if [[ ! -f "$out/table.ok" ]]; then
    mkdir -p "$out/table"
    write_call_table "$out/table/src"
    touch "$out/table.ok"
fi
sed -En '/name = "(compiler_logic|stated_logic|logic|linux_logic)"/,/^\)/ s@.*"//([^"]+)": "([^"]+)".*@\2 \1/src@p' bazel/BUILD.bazel |
    sed -E 's@antt:std/@antt/lib/@;s@antt:text/@antt/lib/native-text/@;s@antt:(native|reals)/@antt/lib/\1/@;s@antt:@antt/port/@;s@logic/linux/table/@../../table/@' > "$out/libraries"
args=(--threads "$threads" --logic-hashes "$out/logic.hashes")
while read -r key dir; do
    args+=(--logic "$key=$(realpath "$dir")")
done < "$out/libraries"
if [[ ! -f "$out/logic.ok" ]]; then
    printf 'Checking Rattle logic and Linux syscall models\n'
    while read -r key dir; do
        mapfile -t files < <(find -L "$dir" -name '*.antt' -printf '%P\n' | sort)
        bash bazel/hash_library.sh "$key" "$dir" "${files[@]}"
    done < "$out/libraries" > "$out/logic.hashes"
    rattle logic --crate-name linux_logic "${args[@]}" --output "$out/logic"
    touch "$out/logic.ok"
fi
args+=(--checked-logic "$out/logic")
for unit in $(crates library/std); do
    key=$(name "$unit")
    base=$out/$key
    [[ ! -f "$base.ok" ]] || continue
    printf 'Verifying standard library module %s\n' "$key"
    flags=(--crate-name "$key" "${args[@]}")
    for dep in $(dependencies "$unit"); do
        stem=$RATTLE_LIB/$(name "$dep")
        flags+=(--interface "$stem.rti" --codegen-interface "$stem.rtc")
    done
    names=()
    for dep in $(crates "$unit"); do
        names+=("$(name "$dep")")
        if [[ "$dep" != "$unit" ]]; then flags+=(--contracts "$out/$(name "$dep").contracts"); fi
    done
    limits=()
    depth=$(sed -nE 's/.*needs_type_depth = ([0-9]+),/\1/p' "$unit/BUILD.bazel")
    if [[ -n $depth ]]; then limits+=(--max-type-depth "$depth"); fi
    specs=()
    proofs=()
    while read -r file; do specs+=(--antt "${file#*/specs/}=$file"); done < <(find "$unit/specs" -name '*.antt' | sort)
    if [[ -d "$unit/proofs" ]]; then
        while read -r file; do
            proofs+=(--antt "${file#*/proofs/}=$file")
            if [[ $file == */proofs/Impls.antt || $file == */proofs/Impls/* ]]; then
                specs+=(--antt "../proofs/${file#*/proofs/}=$file")
            fi
        done < <(find "$unit/proofs" -name '*.antt' | sort)
    fi
    selection=()
    while read -r module; do selection+=(--unproved-module "$module"); done < <(
        sed -En '/^    unproved = \[/,/^    \],/s/^ +"([^"]+)",/\1/p' "$unit/BUILD.bazel")
    rattle contracts "${flags[@]}" "${limits[@]}" --library-crates "$(IFS=,; echo "${names[*]}")" "${specs[@]}" --output "$base.contracts" "$unit/src/lib.rt"
    rattle theorem "${flags[@]}" "${limits[@]}" --library-crates "$key" "${proofs[@]}" --contracts "$base.contracts" --sliced "${selection[@]}" --output "$base.theorem" "$unit/src/lib.rt"
    rattle typing "${flags[@]}" --library-crates "$key" --sliced --output "$base.typing" "$base.theorem"
    touch "$base.ok"
done
