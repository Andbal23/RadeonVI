#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"

# Optional persistent user env (never tracked in git)
for cfg in "${XDG_CONFIG_HOME:-$HOME/.config}/vodka-linux-amd/linux.env" "$root/linux.env"; do
    if [[ -f "$cfg" ]]; then
        # shellcheck disable=SC1090
        source "$cfg"
    fi
done

res_mode="4k"
log_file="/tmp/vodka_amd_play.log"
extra_args=()
while [[ $# -gt 0 ]]; do
    case "$1" in
        --4k) res_mode="4k"; shift ;;
        --1440p) res_mode="1440p"; shift ;;
        --log) log_file="${2:?--log requires a path}"; shift 2 ;;
        *) extra_args+=("$1"); shift ;;
    esac
done

if [[ -z "${LARP_RESOLUTION:-}" ]]; then
    if [[ "$res_mode" == "1440p" ]]; then
        export LARP_RESOLUTION="2560x1440"
    else
        export LARP_RESOLUTION="3840x2160"
    fi
fi

# Locate vodka.exe (dist layout beside script, or cargo target)
vodka_exe="${VODKA_EXE:-}"
if [[ -z "$vodka_exe" ]]; then
    for cand in "$root/vodka.exe" "$root/target/x86_64-pc-windows-msvc/release/vodka.exe"; do
        if [[ -f "$cand" ]]; then
            vodka_exe="$cand"
            break
        fi
    done
fi
if [[ -z "$vodka_exe" || ! -f "$vodka_exe" ]]; then
    echo "error: vodka.exe not found. Run $root/scripts/build-linux.sh first." >&2
    exit 1
fi

# Locate game executable
game_exe="${GAME_EXE:-}"
if [[ -z "$game_exe" && -n "${GAME_DIR:-}" ]]; then
    game_exe="$GAME_DIR/game_scarlett_master.exe"
fi
if [[ -z "$game_exe" || ! -f "$game_exe" ]]; then
    echo "error: GAME_EXE or GAME_DIR must point to GTA6 (game_scarlett_master.exe)." >&2
    exit 1
fi
game_win="Z:${game_exe//\//\\}"

# Locate Proton (GE-Proton or Proton - Experimental)
if [[ -z "${PROTON_DIR:-}" ]]; then
    for cand in \
        "$HOME/.local/share/Steam/compatibilitytools.d"/GE-Proton* \
        "$HOME/.local/share/Steam/steamapps/common/Proton - Experimental"; do
        if [[ -x "$cand/files/bin/wine" ]]; then
            PROTON_DIR="$cand"
            break
        fi
    done
fi
wine_bin="${PROTON_DIR:+$PROTON_DIR/files/bin/wine}"
if [[ -z "$wine_bin" || ! -x "$wine_bin" ]]; then
    echo "error: Proton wine binary not found. Set PROTON_DIR." >&2
    exit 1
fi

# Wine / Proton prefix (run wine directly so CUI stdout/stderr logs are preserved)
export STEAM_COMPAT_CLIENT_INSTALL_PATH="${STEAM_COMPAT_CLIENT_INSTALL_PATH:-$HOME/.local/share/Steam}"
export STEAM_COMPAT_DATA_PATH="${STEAM_COMPAT_DATA_PATH:-${XDG_DATA_HOME:-$HOME/.local/share}/vodka-linux-amd/proton_compat}"
export WINEPREFIX="${WINEPREFIX:-$STEAM_COMPAT_DATA_PATH/pfx}"
export WINESERVER="${WINESERVER:-$PROTON_DIR/files/bin/wineserver}"
if [[ -d "$PROTON_DIR/files/lib/x86_64-linux-gnu" ]]; then
    export LD_LIBRARY_PATH="$PROTON_DIR/files/lib/x86_64-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi
export WINEDEBUG="${WINEDEBUG:--all}"
mkdir -p "$WINEPREFIX"

# Linux + AMD RADV stack
export AMD_VULKAN_ICD=RADV
export RADV_PERFTEST="${RADV_PERFTEST:-rt}"
export RADV_EXPERIMENTAL="${RADV_EXPERIMENTAL:-transfer_queue}"
export radv_disable_dcc_stores="${radv_disable_dcc_stores:-true}"
export MESA_SHADER_CACHE_MAX_SIZE="${MESA_SHADER_CACHE_MAX_SIZE:-32G}"
export GLIBC_TUNABLES="${GLIBC_TUNABLES:-glibc.pthread.rseq=0}"
export WINEFSYNC="${WINEFSYNC:-1}"
export PROTON_FSR4_UPGRADE="${PROTON_FSR4_UPGRADE:-0}"
export SDL_JOYSTICK_DISABLE_UDEV="${SDL_JOYSTICK_DISABLE_UDEV:-1}"

# Do NOT set RADV_DEBUG=nosmemmitigation here: VODKA allocates VK_BUFFER_CREATE_SPARSE_RESIDENCY_BIT
# reserved buffers (RT structures, positions pool, streamed geometry), so disabling RADV's null-PRT SMEM
# mitigation causes unmapped sparse page reads to hang gfx_0.0.0 and trigger a GPU reset.
if [[ -n "${MESA_ICD:-}" && -f "$MESA_ICD" ]]; then
    export VK_DRIVER_FILES="$MESA_ICD"
fi

if [[ -z "${LSFG_PROCESS:-}" ]]; then
    export DISABLE_LSFG=1
fi
if [[ -z "${LSFGVK_PROFILE:-}" ]]; then
    export DISABLE_LSFGVK=1
fi

# Optional custom vkd3d-proton DLLs (e.g. VIctory-xmem's deps/vkd3d/build/libs)
vkd3d_cfg="dxr11,pipeline_library_app_cache"
dll_overrides="dxgi=n,b;d3dcompiler_47=n,b;amdxc64=d;winemenubuilder.exe=d"
if [[ -n "${VKD3D_DLL_DIR:-}" && -f "$VKD3D_DLL_DIR/d3d12/d3d12.dll" && -f "$VKD3D_DLL_DIR/d3d12core/d3d12core.dll" ]]; then
    export WINEDLLPATH="$VKD3D_DLL_DIR/d3d12:$VKD3D_DLL_DIR/d3d12core${WINEDLLPATH:+:$WINEDLLPATH}"
    dll_overrides="d3d12=n;d3d12core=n;$dll_overrides"
    vkd3d_cfg="$vkd3d_cfg,memory_allocator_skip_image_heap_clear"
fi
export VKD3D_CONFIG="${VKD3D_CONFIG:-$vkd3d_cfg}"
export WINEDLLOVERRIDES="${WINEDLLOVERRIDES:-$dll_overrides}"

# Runtime data, cache, and upscaler/FG paths
data_root="${LARP_DATA_LINUX:-${XDG_DATA_HOME:-$HOME/.local/share}/vodka-linux-amd/data}"
cache_root="${LARP_CACHE_LINUX:-${XDG_CACHE_HOME:-$HOME/.cache}/vodka-linux-amd}"
mkdir -p "$data_root" "$cache_root/mesa-cache" "$cache_root/vkd3d-cache"
export LARP_DATA_DIR="${LARP_DATA_DIR:-Z:${data_root//\//\\}}"
export LARP_CACHE_DIR="${LARP_CACHE_DIR:-Z:${cache_root//\//\\}}"
export MESA_SHADER_CACHE_DIR="${MESA_SHADER_CACHE_DIR:-$cache_root/mesa-cache}"
export VKD3D_SHADER_CACHE_PATH="${VKD3D_SHADER_CACHE_PATH:-$cache_root/vkd3d-cache}"

runtime_dir="${VODKA_RUNTIME_DIR:-$root}"
if [[ -z "${LARP_FSR_PATH:-}" && -d "$runtime_dir/fsr" ]]; then
    export LARP_FSR_PATH="Z:${runtime_dir//\//\\}\\fsr"
fi
if [[ -z "${LARP_XESS_PATH:-}" && -d "$runtime_dir/xess" ]]; then
    export LARP_XESS_PATH="Z:${runtime_dir//\//\\}\\xess"
fi
if [[ -z "${LARP_SDL_PATH:-}" && -f "$runtime_dir/SDL3.dll" ]]; then
    export LARP_SDL_PATH="Z:${runtime_dir//\//\\}"
fi

# AMD RDNA 2 + Linux VODKA tuning
export LARP_AGILITY="${LARP_AGILITY:-0}"
export LARP_FSR_VERSION="${LARP_FSR_VERSION:-3.1}"
export LARP_FSR_FG_VERSION="${LARP_FSR_FG_VERSION:-3.1}"
export LARP_SEPARATE_UI_4K="${LARP_SEPARATE_UI_4K:-1}"
export LARP_VSYNC="${LARP_VSYNC:-0}"
export LARP_NO_TEARING="${LARP_NO_TEARING:-1}"
export LARP_OPT_FEED_UNLOCKED="${LARP_OPT_FEED_UNLOCKED:-0}"
export LARP_ASYNC_COMPUTE="${LARP_ASYNC_COMPUTE:-1}"
export LARP_AMD_GRAPHICS_REPLACE="${LARP_AMD_GRAPHICS_REPLACE:-1}"
export LARP_MIP_BIAS="${LARP_MIP_BIAS:-auto-soft}"
export LARP_RT_FAST_TRACE="${LARP_RT_FAST_TRACE:-all}"
export LARP_WEATHER_FIX="${LARP_WEATHER_FIX:-1}"
export LARP_NO_LIVE_QUADS="${LARP_NO_LIVE_QUADS:-0}"
export LARP_DEFER_LISTS="${LARP_DEFER_LISTS:-1}"
export LARP_FAST_HEAP_TABLES="${LARP_FAST_HEAP_TABLES:-1}"
export LARP_PIPELINE_HOLD="${LARP_PIPELINE_HOLD:-drawn}"
export LARP_GUARD_HOT="${LARP_GUARD_HOT:-40}"
export LARP_DSTORAGE_WORKERS="${LARP_DSTORAGE_WORKERS:-10}"
export LARP_DSTORAGE_STAGING_MB="${LARP_DSTORAGE_STAGING_MB:-128}"
export LARP_PIPELINE_WORKERS="${LARP_PIPELINE_WORKERS:-12}"
export LARP_PIPELINE_BACKGROUND_THREADS="${LARP_PIPELINE_BACKGROUND_THREADS:-6}"

# Auto-detect dedicated VRAM headroom so VODKA trims caches before spilling into shared RAM
card_budget_mb="${LARP_CARD_BUDGET_MB:-}"
if [[ -z "$card_budget_mb" ]]; then
    for vram_file in /sys/class/drm/card*/device/mem_info_vram_total; do
        if [[ -r "$vram_file" ]]; then
            vram_bytes="$(<"$vram_file")"
            if [[ "$vram_bytes" =~ ^[0-9]+$ ]] && (( vram_bytes > 0 )); then
                vram_mb=$((vram_bytes / 1048576))
                if (( vram_mb >= 12288 )); then
                    card_budget_mb=$((vram_mb - 2560))
                fi
                break
            fi
        fi
    done
fi
budget_args=()
if [[ -n "$card_budget_mb" && "$card_budget_mb" != "0" ]]; then
    budget_args=(--card-budget "$card_budget_mb")
fi

echo "==> Launching VODKA Linux+AMD ($LARP_RESOLUTION)"
echo "    Exe:         $vodka_exe"
echo "    Wine:        $wine_bin"
echo "    Mesa ICD:    ${VK_DRIVER_FILES:-system} (RADV_DEBUG=${RADV_DEBUG:-default})"
echo "    vkd3d:       ${VKD3D_DLL_DIR:-proton-builtin} ($VKD3D_CONFIG)"
echo "    Card budget: ${card_budget_mb:-auto} MB | Async compute: $LARP_ASYNC_COMPUTE | Mip bias: $LARP_MIP_BIAS | RT fast trace: $LARP_RT_FAST_TRACE"
echo "    Log:         $log_file"

: > "$log_file"
exec "$wine_bin" "$vodka_exe" run "$game_win" --execute --console series-x "${budget_args[@]}" "${extra_args[@]}" >"$log_file" 2>&1
