#!/usr/bin/env bash
# Install a private, serial Adiak and its Praxic preload probe on glibc Linux.
set -euo pipefail

if [[ $# != 1 || $1 != /* || $1 == *[[:space:]:\$]* ]]; then
    echo 'Usage: install.sh /absolute/private/prefix (no whitespace, : or $)' >&2
    exit 2
fi

here=$(cd -- "$(dirname -- "$0")" && pwd -P)
prefix=$1
mkdir -p "$prefix/downloads"
work=$(mktemp -d "$prefix/build.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
export TMPDIR="$work"

# BLT is the git submodule at this Adiak release. Verify cached downloads too.
unpack() {
    local repo=$1 commit=$2 sha256=$3 filename=$4 target=$5
    local archive="$prefix/downloads/$filename.tar.gz"
    if [[ -f $archive ]]; then
        printf '%s  %s\n' "$sha256" "$archive" | sha256sum --check
    else
        curl -fsSL --retry 3 "https://codeload.github.com/LLNL/$repo/tar.gz/$commit" \
            -o "$work/$filename.tar.gz"
        printf '%s  %s\n' "$sha256" "$work/$filename.tar.gz" | sha256sum --check
        mv "$work/$filename.tar.gz" "$archive"
    fi
    mkdir -p "$target"
    tar -xzf "$archive" -C "$target" --strip-components=1
}

unpack Adiak f08c8375c613e13e9b9c6a1db271cbf8f0d3f3e3 \
    c0ae16b7f3c6428fc0ed2fd66cab9ad7a7e982c9b175111196981c4138d7ce1a \
    adiak-0.5.0 "$work/src"
unpack blt e783e30f2823ee1a208f7f90741b41c1f5a08063 \
    e9705adf1ce96bdad3265163c82433af9e1de779a7c3efd4cc1741246fee5f01 \
    blt-0.7.1 "$work/src/blt"

cmake -S "$work/src" -B "$work/build" -G Ninja \
    -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$prefix" \
    -DBUILD_SHARED_LIBS=OFF -DCMAKE_POSITION_INDEPENDENT_CODE=ON \
    -DENABLE_MPI=OFF -DENABLE_FORTRAN=OFF -DENABLE_DOCS=OFF -DENABLE_EXAMPLES=OFF \
    -DENABLE_BENCHMARKS=OFF -DENABLE_TESTS=ON
cmake --build "$work/build" --parallel 2
ctest --test-dir "$work/build" --output-on-failure --no-tests=error
cmake --install "$work/build"
install -Dm644 -t "$prefix/share/licenses/adiak" "$work/src/LICENSE" "$work/src/NOTICE"

# Keep the Adiak symbols private. No LD_LIBRARY_PATH changes or MPI calls.
cc -std=c11 -O2 -Wall -Wextra -Werror -fPIC -shared -fvisibility=hidden \
    -I"$prefix/include" "$here/probe.c" "$prefix/lib/libadiak.a" -lnettle -ldl \
    -Wl,--exclude-libs,ALL,-z,defs,-z,relro,-z,now -o "$work/libpraxic_adiak.so"
mv "$work/libpraxic_adiak.so" "$prefix/lib/libpraxic_adiak.so"
echo "$prefix/lib/libpraxic_adiak.so"
