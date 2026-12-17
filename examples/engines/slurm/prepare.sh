#!/usr/bin/env bash
# Extract one self-contained set of Slurm packages. No install or service hooks.
set -euo pipefail
umask 077
target=${PRAXIC_SLURM_ROOT:-"$HOME/.cache/praxic/fieldtrial/slurm/root-25.11.4"}
if [[ $target != /* || -e $target || -L $target ]]; then
    echo "Expected a new absolute PRAXIC_SLURM_ROOT, got $target" >&2
    exit 1
fi
parent=$(dirname "$target")
mkdir -p "$parent"
cd "$(mktemp -d "$parent/packages.XXXXXXXX")"
mkdir root

extract_package() {
    local url=$1 digest=$2 file=${1##*/}
    curl --fail --location --silent --show-error --retry 2 --max-time 60 --output "$file" "$url"
    printf '%s  %s\n' "$digest" "$file" | sha256sum --strict --check
    dpkg-deb --show "$file" >> root/packages.tsv
    dpkg-deb --extract "$file" root
}

# All daemons (including slurmstepd), clients and plugins come from the same
# Debian snapshot. The additional shared libraries are from Ubuntu 26.04.
debian=https://snapshot.debian.org/archive/debian/20260325T000000Z/pool/main/s/slurm-wlm
ubuntu=https://archive.ubuntu.com/ubuntu/pool
extract_package "$debian/slurmctld_25.11.4-1_amd64.deb" \
    bac245fbff08c8df4bf0cb60ff00da967512699bfa106b4f97afd03ad5b0be4f
extract_package "$debian/slurmd_25.11.4-1_amd64.deb" \
    ea3a47aed7dbac9d651553b0b2bca5a6b4aae4f36bc7f96f31fda3e9e335bc47
extract_package "$debian/slurm-client_25.11.4-1_amd64.deb" \
    0570fda5fbaabe855c36cf6b002f484183bbe059e7be0534424a523a153cc36a
extract_package "$debian/slurm-wlm-basic-plugins_25.11.4-1_amd64.deb" \
    5c41175f3c8785bdec728f4f1fdc2790aa9eaf1bfb9ca05fa82d3b06c239f0f7
extract_package "$ubuntu/universe/libb/libb64/libb64-0d_1.2-5build2_amd64.deb" \
    9feb233065910083303cb150f86d662e259068b4084fe38e836ef8f82c648c57
extract_package "$ubuntu/main/h/http-parser/libhttp-parser2.9_2.9.4-6build2_amd64.deb" \
    f4bf97a3153fec7a3092f49c5a373609d7566795aaf181f4dfeff4f69c4b3072
extract_package "$ubuntu/universe/libj/libjwt/libjwt2_1.17.2-1build1_amd64.deb" \
    16b0ad858baf5f0e5b18187ca10396303407222e2df54b68bf2780ba5604eb3c
extract_package "$ubuntu/universe/l/lua5.1/liblua5.1-0_5.1.5-12_amd64.deb" \
    cf11ff661f23e13692ec062f910480015125f570ffc5ebe46c90a181f87c1d24

lib="$PWD/root/usr/lib/x86_64-linux-gnu"
LD_LIBRARY_PATH="$lib:$lib/slurm-wlm" ldd root/usr/sbin/slurm*-wlm \
    root/usr/bin/{sbatch,scontrol,sinfo,squeue,scancel} "$lib"/slurm-wlm/*.so >dependencies.log
if grep 'not found' dependencies.log >&2; then
    echo "Missing runtime libraries. See $PWD/dependencies.log" >&2
    exit 1
fi
mv -T root "$target"
echo "Extracted Slurm to $target"
