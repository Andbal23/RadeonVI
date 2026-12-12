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
hdr_flag=""
hud_flag="${VODKA_HUD:-}"
log_file="/tmp/vodka_amd_play.log"
extra_args=()
while [[ $# -gt 0 ]]; do
    case "$1" in
        --4k) res_mode="4k"; shift ;;
        --1440p) res_mode="1440p"; shift ;;
        --hdr) hdr_flag="1"; shift ;;
        --sdr) hdr_flag="0"; shift ;;
        --card-times) export LARP_CARD_TIMES=1; shift ;;
        --hud) hud_flag="1"; shift ;;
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
if [[ -n "${RADV_PERFTEST:-}" ]]; then
    export RADV_PERFTEST
fi
if [[ -n "${RADV_EXPERIMENTAL:-}" ]]; then
    export RADV_EXPERIMENTAL
fi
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
vkd3d_cfg="pipeline_library_app_cache"
if [[ "${LARP_VKD3D_HEAP_ROBUSTNESS:-0}" != "1" ]]; then
    vkd3d_cfg="$vkd3d_cfg,no_default_heap_robustness"
fi
dll_overrides="dxgi=n,b;d3dcompiler_47=n,b;amdxc64=d;winemenubuilder.exe=d"
if [[ -n "${VKD3D_DLL_DIR:-}" && -f "$VKD3D_DLL_DIR/d3d12/d3d12.dll" && -f "$VKD3D_DLL_DIR/d3d12core/d3d12core.dll" ]]; then
    export WINEDLLPATH="$VKD3D_DLL_DIR/d3d12:$VKD3D_DLL_DIR/d3d12core${WINEDLLPATH:+:$WINEDLLPATH}"
    dll_overrides="d3d12=n;d3d12core=n;$dll_overrides"
    vkd3d_cfg="$vkd3d_cfg,memory_allocator_skip_image_heap_clear"
fi

# Native Wayland HDR10 (winewayland.drv + VkLayer_GE_hdr_colorspace)
wayland_drv="$PROTON_DIR/files/lib/wine/x86_64-windows/winewayland.drv"
hdr_layer_dir="$PROTON_DIR/files/share/hdr-colorspace/explicit_layer.d"
if [[ -n "$hdr_flag" ]]; then
    want_hdr="$hdr_flag"
elif [[ -n "${LARP_HDR:-}" ]]; then
    want_hdr="$LARP_HDR"
elif [[ -n "${WAYLAND_DISPLAY:-}" && -f "$wayland_drv" ]]; then
    want_hdr="1"
else
    want_hdr="0"
fi
display_desc="x11 (SDR)"
if [[ "$want_hdr" == "1" && -n "${WAYLAND_DISPLAY:-}" && -f "$wayland_drv" ]]; then
    export WINE_GRAPHICS_DRIVER=wayland
    export WINE_USE_EGL=1
    export WINE_DISABLE_FULLSCREEN_HACK=1
    export WINE_MOVE_HACK=1
    export DXVK_HDR=1
    export WAYLANDDRV_FORCE_HDR="${WAYLANDDRV_FORCE_HDR:-1}"
    if [[ -z "${WAYLANDDRV_PRIMARY_MONITOR:-}" ]]; then
        xrandr_bin="$PROTON_DIR/files/bin/xrandr"
        if [[ ! -x "$xrandr_bin" ]]; then
            xrandr_bin="$(command -v xrandr || true)"
        fi
        if [[ -n "$xrandr_bin" && -x "$xrandr_bin" ]]; then
            primary_mon="$("$xrandr_bin" 2>/dev/null | awk 'found == 0 && $2 == "connected" && $3 == "primary" { print $1; found = 1 }' || true)"
            if [[ -n "$primary_mon" ]]; then
                export WAYLANDDRV_PRIMARY_MONITOR="$primary_mon"
            fi
        fi
    fi
    dll_overrides="$dll_overrides;winewayland.drv=b"
    if [[ -d "$hdr_layer_dir" ]]; then
        export VK_ADD_LAYER_PATH="$hdr_layer_dir${VK_ADD_LAYER_PATH:+:$VK_ADD_LAYER_PATH}"
        if [[ -n "${VK_LAYER_PATH:-}" ]]; then
            export VK_LAYER_PATH="$hdr_layer_dir:$VK_LAYER_PATH"
        fi
        export WINE_HDR_COLORSPACE_LAYER=1
    fi
    export LARP_HDR=1
    export LARP_HDR_PAPER_WHITE="${LARP_HDR_PAPER_WHITE:-200}"
    display_desc="wayland (HDR10, primary=${WAYLANDDRV_PRIMARY_MONITOR:-auto}, paper_white=${LARP_HDR_PAPER_WHITE} nits)"
else
    export LARP_HDR=0
fi

export VKD3D_CONFIG="${VKD3D_CONFIG:-$vkd3d_cfg}${VKD3D_CONFIG_EXTRA:+,$VKD3D_CONFIG_EXTRA}"

# Optional MangoHud overlay (Vulkan layer): FPS, 1%/0.1% lows, frame times, GPU stats.
if [[ "$hud_flag" == "1" ]]; then
    if [[ -f /usr/share/vulkan/implicit_layer.d/MangoHud.x86_64.json || -n "$(command -v mangohud)" ]]; then
        export MANGOHUD=1
        export MANGOHUD_CONFIGFILE="${MANGOHUD_CONFIGFILE:-$root/config/mangohud.conf}"
    else
        echo "warning: --hud requested but MangoHud is not installed" >&2
    fi
fi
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
export LARP_HEAP_GAP="${LARP_HEAP_GAP:-4096}"
export LARP_ASYNC_COMPUTE="${LARP_ASYNC_COMPUTE:-1}"
export LARP_AMD_GRAPHICS_REPLACE="${LARP_AMD_GRAPHICS_REPLACE:-1}"
export LARP_MIP_BIAS="${LARP_MIP_BIAS:-auto-soft}"
export LARP_RT_FAST_TRACE="${LARP_RT_FAST_TRACE:-all}"
export LARP_WEATHER_FIX="${LARP_WEATHER_FIX:-1}"
export LARP_NO_LIVE_QUADS="${LARP_NO_LIVE_QUADS:-0}"
export LARP_DEFER_LISTS="${LARP_DEFER_LISTS:-1}"
export LARP_FAST_HEAP_TABLES="${LARP_FAST_HEAP_TABLES:-1}"
# Startup preload of the graphics pipelines drawn in earlier runs (plus bake
# and cull) is upstream's LARP_PRELOAD_NO_DEPTH (default drawn under Wine).
# The old LARP_KEEP_DRAWN_PIPELINES=0 bisect switch maps to it being off.
case "${LARP_KEEP_DRAWN_PIPELINES:-}" in
    0|off|false|no) export LARP_PRELOAD_NO_DEPTH="${LARP_PRELOAD_NO_DEPTH:-off}" ;;
esac
unset LARP_KEEP_DRAWN_PIPELINES
export LARP_PRELOAD_NO_DEPTH="${LARP_PRELOAD_NO_DEPTH:-drawn}"
# The fed graphics heap in ReBAR (GPU_UPLOAD) memory, written in place behind
# upstream's per-stripe guard (LARP_HEAP_DIRECT, LarpCity #5707). Replaces the
# unguarded LARP_FED_REBAR path; LARP_FED_REBAR=0 still turns it off.
case "${LARP_FED_REBAR:-}" in
    0|off|false|no) export LARP_HEAP_DIRECT="${LARP_HEAP_DIRECT:-0}" ;;
esac
unset LARP_FED_REBAR
export LARP_HEAP_DIRECT="${LARP_HEAP_DIRECT:-1}"
# Streaming-pressure texture thinning (cardmem, LarpCity #5691) drops far and
# middle streamed textures below the title's mip choice whenever the card is
# past its target, a visible cut at 4K. Off for PortWatch runs; `pool` keeps
# only the refusal-storm relief, `on` is upstream's behaviour.
export LARP_STREAM_THIN="${LARP_STREAM_THIN:-off}"
# Some boot movies must complete before the title can open its main menu.
export LARP_SKIP_INTRO="${LARP_SKIP_INTRO:-off}"
export LARP_ALIAS_SHARE="${LARP_ALIAS_SHARE:-1}"
export LARP_TEX_BLOCK_MB="${LARP_TEX_BLOCK_MB:-32}"
export LARP_KEPT_MIPS_MB="${LARP_KEPT_MIPS_MB:-256}"
export LARP_DRIVER_CACHE_TRIM="${LARP_DRIVER_CACHE_TRIM:-0}"
export LARP_OPT_RELEASE_HELD="${LARP_OPT_RELEASE_HELD:-1}"
export LARP_GUARD_HOT="${LARP_GUARD_HOT:-40}"
export LARP_DSTORAGE_WORKERS="${LARP_DSTORAGE_WORKERS:-10}"
export LARP_PIPELINE_WORKERS="${LARP_PIPELINE_WORKERS:-12}"
export LARP_IN_WORLD_PIPELINE_WORKERS="${LARP_IN_WORLD_PIPELINE_WORKERS:-3}"

# Auto-detect dedicated VRAM headroom so VODKA trims caches before spilling into shared RAM
card_budget_mb="${LARP_CARD_BUDGET_MB:-}"
if [[ -z "$card_budget_mb" ]]; then
    for vram_file in /sys/class/drm/card*/device/mem_info_vram_total; do
        if [[ -r "$vram_file" ]]; then
            vram_bytes="$(<"$vram_file")"
            if [[ "$vram_bytes" =~ ^[0-9]+$ ]] && (( vram_bytes > 0 )); then
                vram_mb=$((vram_bytes / 1048576))
                if (( vram_mb >= 12288 )); then
                    card_budget_mb=$((vram_mb - 3072))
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

cpu_gov=""
if [[ -r /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor ]]; then
    cpu_gov="$(</sys/devices/system/cpu/cpu0/cpufreq/scaling_governor)"
fi
launch_prefix=()
if [[ "${LARP_IONICE:-1}" != "0" ]] && command -v ionice >/dev/null 2>&1; then
    launch_prefix+=(ionice -c 2 -n 0)
fi
if [[ "${LARP_GAMEMODE:-1}" != "0" ]] && command -v gamemoderun >/dev/null 2>&1; then
    launch_prefix+=(gamemoderun)
fi

echo "==> Launching VODKA Linux+AMD ($LARP_RESOLUTION)"
echo "    Exe:         $vodka_exe"
echo "    Wine:        $wine_bin"
echo "    Display:     $display_desc"
echo "    Mesa ICD:    ${VK_DRIVER_FILES:-system} (RADV_DEBUG=${RADV_DEBUG:-default})"
echo "    vkd3d:       ${VKD3D_DLL_DIR:-proton-builtin} ($VKD3D_CONFIG)"
echo "    Card budget: ${card_budget_mb:-auto} MB | Async compute: $LARP_ASYNC_COMPUTE | Mip bias: $LARP_MIP_BIAS | RT fast trace: $LARP_RT_FAST_TRACE"
echo "    OS Stack:    prefix='${launch_prefix[*]:-none}' | CPU governor=${cpu_gov:-unknown}"
if [[ "$cpu_gov" == "powersave" ]]; then
    echo "    Tip: CPU governor is 'powersave'; add your user to the 'gamemode' group for max 1%/0.1% lows."
fi
if [[ "${LARP_GAMEMODE:-1}" != "0" ]] && command -v gamemoderun >/dev/null 2>&1 && [[ ! -e /usr/lib32/libgamemodeauto.so.0 ]]; then
    echo "    Tip: install 'lib32-gamemode' to silence 32-bit Wine LD_PRELOAD warnings."
fi
echo "    Log:         $log_file"

: > "$log_file"
exec "${launch_prefix[@]}" "$wine_bin" "$vodka_exe" run "$game_win" --execute --console series-x "${budget_args[@]}" "${extra_args[@]}" >"$log_file" 2>&1
