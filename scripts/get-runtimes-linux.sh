#!/usr/bin/env bash
# Fetch and SHA-256 verify the 3 AMD FidelityFX SDK 2.4.0 DLLs (and LICENSE.md)
# from GPUOpen commit 7539ae8b6568ad29ed78a753404351daf3b5cca7, matching
# scripts/get-runtimes.ps1.
set -euo pipefail

root="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
dest="${VODKA_RUNTIME_DIR:-$root}/fsr"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dest) dest="${2:?--dest requires a path}"; shift 2 ;;
        -h|--help)
            echo "Usage: scripts/get-runtimes-linux.sh [--dest PATH]"
            echo "Downloads AMD FidelityFX SDK 2.4.0 DLLs into \$VODKA_RUNTIME_DIR/fsr (or --dest)."
            exit 0
            ;;
        *) echo "Unknown option: $1" >&2; exit 1 ;;
    esac
done

base="https://github.com/GPUOpen-LibrariesAndSDKs/FidelityFX-SDK/raw/7539ae8b6568ad29ed78a753404351daf3b5cca7/Kits/FidelityFX"

files=(
    "amd_fidelityfx_loader_dx12.dll|e2191d3c0828be45eb8affd4e3ec0378f2293adc345b772a7170edcf3b021ecb|signedbin/amd_fidelityfx_loader_dx12.dll"
    "amd_fidelityfx_upscaler_dx12.dll|aad4fccccb29084a655f9a4f9f613bd22c8c03fb4a0f8840148cc6543b4ccace|signedbin/amd_fidelityfx_upscaler_dx12.dll"
    "amd_fidelityfx_framegeneration_dx12.dll|e6843252f58b0341a0d80f6a20bc0d840643ee95bc48c22cac08745344577bb6|signedbin/amd_fidelityfx_framegeneration_dx12.dll"
    "LICENSE.md|32357259b965d6a8001e9e508ba60eda6034027c5923a7d226ffbaff813c2bfb|docs/license.md"
)

mkdir -p "$dest"

for entry in "${files[@]}"; do
    IFS='|' read -r name expected_sha rel_src <<<"$entry"
    target="$dest/$name"
    if [[ -f "$target" ]]; then
        actual="$(sha256sum "$target" | awk '{ print tolower($1) }')"
        if [[ "$actual" == "$expected_sha" ]]; then
            echo "  [ ok ] $name (already verified)"
            continue
        fi
    fi

    tmp="$(mktemp "$dest/.$name.XXXXXX")"
    trap 'rm -f "$tmp"' EXIT
    echo "  [get ] $name"
    curl --location --fail --silent --show-error --retry 2 --proto '=https' --proto-redir '=https' \
        --output "$tmp" "$base/$rel_src"
    actual="$(sha256sum "$tmp" | awk '{ print tolower($1) }')"
    if [[ "$actual" != "$expected_sha" ]]; then
        echo "error: SHA-256 mismatch for $name: got $actual, expected $expected_sha" >&2
        rm -f "$tmp"
        exit 1
    fi
    chmod 0644 "$tmp"
    mv -f "$tmp" "$target"
    trap - EXIT
done

echo "==> FidelityFX SDK 2.4.0 verified in $dest"
