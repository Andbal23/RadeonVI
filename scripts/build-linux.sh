#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
cd "$root"

# Locate DXC (native Linux compiler for replacement HLSLs)
if [[ -z "${DXC:-}" ]]; then
    if [[ -x "$root/tools/dxc/bin/dxc" ]]; then
        export DXC="$root/tools/dxc/bin/dxc"
    elif command -v dxc >/dev/null 2>&1; then
        export DXC="$(command -v dxc)"
    else
        echo "error: dxc not found. Set DXC=/path/to/dxc or place it in $root/tools/dxc/bin/dxc" >&2
        exit 1
    fi
fi

# Locate MSVC / Windows SDK sysroot for x86_64-pc-windows-msvc cross-compilation
sdk="${MSVC_SDK:-}"
if [[ -z "$sdk" ]]; then
    for cand in "$root/deps/msvc" "$root/../VIctory-xmem/deps/msvc" "${XDG_CACHE_HOME:-$HOME/.cache}/xwin"; do
        if [[ -d "$cand/VC" && -d "$cand/Windows Kits" ]]; then
            sdk="$cand"
            break
        fi
    done
fi
if [[ -z "$sdk" || ! -d "$sdk" ]]; then
    echo "error: MSVC/Windows SDK sysroot not found. Set MSVC_SDK=/path/to/msvc" >&2
    exit 1
fi

export CARGO_BUILD_TARGET=x86_64-pc-windows-msvc
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$root/target}"
compat_inc="$CARGO_TARGET_DIR/msvc-compat-inc"
mkdir -p "$compat_inc"
intsafe_src=$(find "$sdk/Windows Kits" -iname "intsafe.h" -print -quit 2>/dev/null || true)
if [[ -n "$intsafe_src" ]]; then
    ln -sfn "$intsafe_src" "$compat_inc/Intsafe.h"
fi
export CARGO_TARGET_X86_64_PC_WINDOWS_MSVC_LINKER="${CARGO_TARGET_X86_64_PC_WINDOWS_MSVC_LINKER:-lld-link}"
export CARGO_TARGET_X86_64_PC_WINDOWS_MSVC_RUSTFLAGS="-C target-cpu=x86-64-v3 -Clink-arg=/winsysroot:$sdk ${EXTRA_RUSTFLAGS:-}"
export CC_x86_64_pc_windows_msvc="${CC_x86_64_pc_windows_msvc:-clang-cl}"
export CXX_x86_64_pc_windows_msvc="${CXX_x86_64_pc_windows_msvc:-clang-cl}"
export AR_x86_64_pc_windows_msvc="${AR_x86_64_pc_windows_msvc:-llvm-lib}"
export CFLAGS_x86_64_pc_windows_msvc="--target=x86_64-pc-windows-msvc -march=x86-64-v3 -Wno-unused-command-line-argument -fuse-ld=lld-link -winsysroot $sdk -imsvc $compat_inc"
export CXXFLAGS_x86_64_pc_windows_msvc="$CFLAGS_x86_64_pc_windows_msvc"

export VODKA_BUILD_ID="${VODKA_BUILD_ID:-$(git rev-parse --short=12 HEAD 2>/dev/null || echo linux-amd)-rdna2}"

profile="${PROFILE:-release}"
args=(build -p larp --target x86_64-pc-windows-msvc)
if [[ "$profile" == "diag" ]]; then
    args+=(--release --features diagnostics)
else
    args+=(--release)
fi

echo "==> Building vodka.exe ($profile) + 1M/2M replacement DXILs"
echo "    DXC: $DXC"
echo "    SDK: $sdk"
cargo "${args[@]}"

exe="$CARGO_TARGET_DIR/x86_64-pc-windows-msvc/release/vodka.exe"
dxil_1m=$(find "$CARGO_TARGET_DIR/shader-replace" -maxdepth 1 -name '*.dxil' | wc -l)
dxil_2m=$(find "$CARGO_TARGET_DIR/shader-replace/heap-2097152" -maxdepth 1 -name '*.dxil' | wc -l)
echo "==> Build OK: $exe"
echo "    1M DXILs: $dxil_1m | 2M AMD DXILs: $dxil_2m"
