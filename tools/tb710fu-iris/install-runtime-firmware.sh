#!/bin/bash
# Run on the tablet with a local image that matches Tb710fuIrisInputs.h.
set -euo pipefail
cd "$(dirname "$0")"
with_sensors=false
if [[ ${1:-} == --with-sensors ]]; then
    with_sensors=true
    shift
fi
header=../../package/Tb710fuIris/Tb710fuIrisInputs.h
expected=$(sed -n '/^#define TB710FU_IRIS_SHA256 /,/^}/p' "$header" |
    grep -Eo '0x[[:xdigit:]]{2}' | cut -c3-4 | tr -d '\n')
[[ ${#expected} == 64 ]] || exit 1
dir=/private/var/firmware/qcom/sm8650/xiaoxin/gt
dest="$dir/vpu33_4v.mbn"
grep -Fqx "#define TB710FU_IRIS_VFS_PATH \"$dest\"" "$header"
verify() {
    [[ -f "$1" && ! -L "$1" ]] && [[ $(shasum -a 256 < "$1" | awk '{print $1}') == "$2" ]]
}
install_one() (
    local dest=$1 source_image=$2 expected=$3 stage
    if [[ -e "$dest" || -L "$dest" ]]; then
        verify "$dest" "$expected" || { echo "Unexpected existing firmware. Preserving it." >&2; exit 1; }
        echo "Runtime firmware already verified"
        exit 0
    fi
    : "${source_image:?pass the absolute path to the pinned VPU image}"
    [[ $source_image == /* ]] && verify "$source_image" "$expected" || { echo "Invalid runtime firmware" >&2; exit 1; }
    sudo mkdir -p "$dir"
    stage=$(sudo mktemp "$dir/.${dest##*/}.XXXXXXXX")
    trap 'sudo unlink "$stage"' EXIT
    sudo install -o root -g wheel -m 0644 "$source_image" "$stage"
    verify "$stage" "$expected" || exit 1
    sudo ln -h "$stage" "$dest"
    verify "$dest" "$expected"
    echo "Runtime firmware installed and verified"
)
if $with_sensors; then
    assets="$(cd ../../assets/verified && pwd)"
    sensor_sha=$(awk '$2 == "sensors.pack" {print $1}' "$assets/SHA256SUMS.txt")
    verify "$assets/sensors.pack" "$sensor_sha" || { echo "Invalid sensor pack" >&2; exit 1; }
fi
install_one "$dest" "${1:-}" "$expected"
if $with_sensors; then
    install_one "$dir/sensors.pack" "$assets/sensors.pack" "$sensor_sha"
    echo "Sensor pack verified on Data. The sensor driver reads it at startup."
fi
