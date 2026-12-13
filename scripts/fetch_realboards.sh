#!/usr/bin/env bash
# Fetch the HackRF One ODB++ job used by examples/realboards/hackrf_one/.
#
# The data comes from the openly licensed agni-samples release below.  It is
# cached in a gitignored directory and is never redistributed with openEMC.
# Checksums are pinned so repeated fetches are reproducible.
#
# Usage:
#   bash scripts/fetch_realboards.sh [--force] [--refresh]
#
#   --force    re-download and re-extract even when the cached copy verifies
#   --refresh  re-download the release SHA256SUMS and check it against the pins
#
# Environment:
#   OPENEMC_EXTERNAL_DIR  target cache directory
#                         (default: <repo>/external/agni-samples)
set -euo pipefail

RELEASE="v0.1.22"
ASSET="odb-kicad-${RELEASE}.tar.gz"
MEMBER="odb/kicad/hackrf-one.odb.tgz"
JOB_DIR="hackrf-one"
BASE_URL="https://github.com/panyam/agni-samples/releases/download/${RELEASE}"
ASSET_URL="${BASE_URL}/${ASSET}"
SUMS_URL="${BASE_URL}/SHA256SUMS"

# Pinned from the release's SHA256SUMS (asset) and the fetched job (member).
PINNED_ASSET_SHA256="514271bfc3469ba75a730a4e71c79e39637320596395c91d3ffa13f4b5f2fbd3"
PINNED_MEMBER_SHA256="158ee4cca8d8e6d95da91cfc7f0acc391d3bf8fd5488c82dc71089ccd7ea17d3"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
EXTERNAL_DIR="${OPENEMC_EXTERNAL_DIR:-${REPO_ROOT}/external/agni-samples}"

FORCE=0
REFRESH=0
print_usage() {
    sed -n '2,16p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while (($# > 0)); do
    case "$1" in
        --force) FORCE=1 ;;
        --refresh) REFRESH=1 ;;
        -h|--help) print_usage; exit 0 ;;
        *) echo "error: unknown argument: $1" >&2; print_usage >&2; exit 2 ;;
    esac
    shift
done

for tool in tar sha256sum; do
    command -v "$tool" >/dev/null 2>&1 || {
        echo "error: required tool '$tool' not found" >&2
        exit 1
    }
done
if ! command -v curl >/dev/null 2>&1 && ! command -v wget >/dev/null 2>&1; then
    echo "error: need curl or wget to download the board data" >&2
    exit 1
fi

download() { # url destination
    local url="$1" destination="$2"
    if command -v curl >/dev/null 2>&1; then
        curl --fail --location --silent --show-error --retry 3 --output "$destination" "$url"
    else
        wget --tries=3 --quiet --output-document="$destination" "$url"
    fi
}

sha256_of() {
    sha256sum "$1" | awk '{print $1}'
}

check_sha256() { # path expected [label]
    local path="$1" expected="$2" label="${3:-$1}"
    local actual
    actual="$(sha256_of "$path")"
    if [[ "$actual" != "$expected" ]]; then
        echo "error: ${label} checksum mismatch" >&2
        echo "       expected ${expected}" >&2
        echo "       actual   ${actual}" >&2
        return 1
    fi
}

mkdir -p "$EXTERNAL_DIR"
asset_path="${EXTERNAL_DIR}/${ASSET}"
member_path="${EXTERNAL_DIR}/${MEMBER}"
job_path="${EXTERNAL_DIR}/${JOB_DIR}"
stamp_path="${EXTERNAL_DIR}/.${JOB_DIR}.extracted"

if [[ $REFRESH -eq 1 ]]; then
    echo "==> Refreshing ${SUMS_URL}"
    sums_tmp="${EXTERNAL_DIR}/SHA256SUMS.part"
    download "$SUMS_URL" "$sums_tmp"
    refreshed_asset="$(awk -v name="$ASSET" '$2 == name {print $1}' "$sums_tmp")"
    if [[ -z "$refreshed_asset" ]]; then
        echo "error: ${ASSET} is not listed in the downloaded SHA256SUMS" >&2
        rm -f "$sums_tmp"
        exit 1
    fi
    if [[ "$refreshed_asset" != "$PINNED_ASSET_SHA256" ]]; then
        echo "error: upstream SHA256SUMS changed for ${ASSET}" >&2
        echo "       pinned  ${PINNED_ASSET_SHA256}" >&2
        echo "       refresh ${refreshed_asset}" >&2
        echo "       update the pins in this script after verifying the release." >&2
        rm -f "$sums_tmp"
        exit 1
    fi
    mv "$sums_tmp" "${EXTERNAL_DIR}/SHA256SUMS"
    echo "    SHA256SUMS verified against the pinned asset checksum"
fi

if [[ $FORCE -eq 0 && -f "$asset_path" ]] && check_sha256 "$asset_path" "$PINNED_ASSET_SHA256" "$ASSET" 2>/dev/null; then
    echo "==> Using cached ${asset_path}"
else
    echo "==> Downloading ${ASSET_URL}"
    asset_part="${asset_path}.part"
    rm -f "$asset_part"
    download "$ASSET_URL" "$asset_part"
    check_sha256 "$asset_part" "$PINNED_ASSET_SHA256" "$ASSET"
    mv "$asset_part" "$asset_path"
fi

if [[ $FORCE -eq 0 && -f "$member_path" ]] && check_sha256 "$member_path" "$PINNED_MEMBER_SHA256" "$MEMBER" 2>/dev/null; then
    echo "==> Using cached ${member_path}"
else
    echo "==> Extracting ${MEMBER} from ${ASSET}"
    mkdir -p "$(dirname "$member_path")"
    tar --warning=no-unknown-keyword -xzf "$asset_path" -C "$EXTERNAL_DIR" "$MEMBER"
    check_sha256 "$member_path" "$PINNED_MEMBER_SHA256" "$MEMBER"
fi

job_is_cached() {
    [[ -d "$job_path" && -f "$job_path/matrix/matrix" ]] || return 1
    if [[ -f "$stamp_path" ]]; then
        [[ "$(cat "$stamp_path")" == "$PINNED_MEMBER_SHA256" ]] || return 1
    fi
    return 0
}

if [[ $FORCE -eq 0 ]] && job_is_cached; then
    echo "==> Using extracted job ${job_path}"
else
    echo "==> Extracting job into ${job_path}"
    rm -rf "$job_path"
    tar --warning=no-unknown-keyword -xzf "$member_path" -C "$EXTERNAL_DIR"
    printf '%s\n' "$PINNED_MEMBER_SHA256" > "$stamp_path"
fi

readme_path="${EXTERNAL_DIR}/README.md"
if [[ ! -f "$readme_path" ]]; then
    echo "==> Writing provenance note ${readme_path}"
    cat > "$readme_path" <<EOF
# agni-samples — fetched HackRF One ODB++ job

Local, **gitignored** cache of openly licensed board data used by
\`examples/realboards/hackrf_one/\`. Nothing here is committed or redistributed
by openEMC.

| | |
|---|---|
| Source | <https://github.com/panyam/agni-samples> |
| Release | \`${RELEASE}\`, asset \`${ASSET}\` |
| Asset sha256 | \`${PINNED_ASSET_SHA256}\` |
| Member | \`${MEMBER}\` |
| Member sha256 | \`${PINNED_MEMBER_SHA256}\` |
| Job root | \`${JOB_DIR}/\` |
| Fetched with | \`scripts/fetch_realboards.sh\` on $(date -u +%Y-%m-%d) |

The HackRF One hardware design is **CERN-OHL-P v2**, © 2012–2022 Great Scott
Gadgets. The ODB++ job is a KiCad-derived export; its licence follows the
board. \`external/\` is in the repository \`.gitignore\`; do not \`git add\` it.
EOF
else
    echo "==> Keeping existing provenance note ${readme_path}"
fi

odb_tarball="${member_path}"
echo
echo "ODB++ job:      ${odb_tarball}"
echo "Extracted job:  ${job_path}"
echo "Scenario:       examples/realboards/hackrf_one/scenario_usb_esd.json"
echo "Run it with:    cd \"${REPO_ROOT}\" && venv/bin/openemc-run examples/realboards/hackrf_one/scenario_usb_esd.json"
