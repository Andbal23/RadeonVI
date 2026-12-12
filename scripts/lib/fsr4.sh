#!/usr/bin/env bash
# FSR 4 resolution logic for RadeonVI (WP-B).
# Sourced by scripts/run-linux.sh.
#
# Interface:
#   fsr4_resolve
#
# Inputs (env):
#   LARP_FSR4                off|auto|int8|int8_lite|int8_rdna2|fp8 (default: auto)
#   LARP_FSR4_PROVIDER       sdk|driver (default: sdk; fp8/int8_lite/int8_rdna2 force driver)
#   LARP_FSR4_FORCE          1 allows fp8 on non-RDNA4
#   LARP_GPU_GC              overrides GC detection (e.g. 12.0.0, 11.0.0, 10.3.0)
#   LARP_FSR4_DRIVER_VERSION driver DLL version (default: 4.1.1)
#   LARP_FSR4_ALLOW_UNPINNED 1 allows unpinned SHA-256 versions (default: 0)
#   FSR4_DRY_RUN             1 skips downloading/provisioning (for --check/--print-env/--detect)
#   HW_GPU_VENDOR, HW_GPU_GEN, HW_GPU_IS_APU, HW_GPU_GC (from hwdetect.sh)
#   PROTON_DIR, WINEPREFIX, STEAM_COMPAT_DATA_PATH, DXIL_SPIRV_CONFIG
#
# Outputs (env/shell vars):
#   amdxc_ovr / FSR4_AMDXC_OVR   "amdxc64=d" or "amdxc64=b"
#   FSR4_MODE                    resolved mode
#   FSR4_PROVIDER                none|sdk|driver
#   FSR4_GEN                     resolved GPU generation
#   FSR4_GC                      resolved GC version
#   FSR4_BANNER                  short banner string
#   FSR4_LOG_HEADER              "run-linux: fsr4=... provider=... gen=... gc=..."

_fsr4_gen_from_gc() {
    local gc="$1"
    case "$gc" in
        12.*) echo "rdna4" ;;
        11.5.*) echo "rdna3.5" ;;
        11.*) echo "rdna3" ;;
        10.3.*) echo "rdna2" ;;
        *) echo "unknown" ;;
    esac
}

_fsr4_proton_supports_driver() {
    local proton_dir="${1:-}"
    [[ -n "$proton_dir" ]] || return 1
    local dll="" cand
    for cand in \
        "$proton_dir/files/lib/wine/x86_64-windows/amdxc64.dll" \
        "$proton_dir/files/lib64/wine/x86_64-windows/amdxc64.dll"; do
        if [[ -f "$cand" ]]; then
            dll="$cand"
            break
        fi
    done
    [[ -n "$dll" ]] || return 1
    grep -qa "UpdateFfxApiProviderEx" "$dll" 2>/dev/null && grep -qa "int8_rdna2" "$dll" 2>/dev/null
}

_fsr4_append_dxil_spirv_cfg() {
    local flag="$1"
    local cur="${DXIL_SPIRV_CONFIG:-}"
    case ",$cur," in
        *,"$flag",*) ;;
        ,,) export DXIL_SPIRV_CONFIG="$flag" ;;
        *) export DXIL_SPIRV_CONFIG="$cur,$flag" ;;
    esac
}

fsr4_resolve() {
    local script_dir root_dir
    script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    root_dir="$(cd "$script_dir/../.." && pwd)"

    # Always keep FG on FSR 3.1, unset watermarks, drop no-op PROTON_FSR4_UPGRADE
    export LARP_FSR_FG_VERSION=3.1
    unset FSR_WATERMARK FSR_FG_WATERMARK PROTON_FSR4_UPGRADE

    local gc="${LARP_GPU_GC:-${HW_GPU_GC:-unknown}}"
    local gen="${HW_GPU_GEN:-unknown}"
    if [[ -n "${LARP_GPU_GC:-}" ]]; then
        gen="$(_fsr4_gen_from_gc "$LARP_GPU_GC")"
    elif [[ "$gen" == "unknown" && "$gc" != "unknown" ]]; then
        gen="$(_fsr4_gen_from_gc "$gc")"
    fi

    local vendor="${HW_GPU_VENDOR:-0x1002}"
    local is_apu="${HW_GPU_IS_APU:-0}"
    if [[ -z "${LARP_GPU_GC:-}" && -n "${HW_GPU_VENDOR:-}" && "$vendor" != "0x1002" ]]; then
        gen="non-amd"
    fi

    local req="${LARP_FSR4:-auto}"
    local resolved=""
    case "$req" in
        off|int8|int8_lite|int8_rdna2|fp8)
            resolved="$req"
            ;;
        auto|"")
            if [[ "$gen" == "non-amd" ]]; then
                resolved="off"
            else
                case "$gen" in
                    rdna4) resolved="fp8" ;;
                    rdna3)
                        if [[ "$is_apu" == "1" ]]; then
                            resolved="off"
                        else
                            resolved="int8"
                        fi
                        ;;
                    rdna3.5) resolved="off" ;;
                    rdna2) resolved="off" ;;
                    *) resolved="off" ;;
                esac
            fi
            ;;
        *)
            echo "warning: unknown LARP_FSR4='$req', falling back to off" >&2
            resolved="off"
            ;;
    esac

    # Guard fp8 on non-RDNA4 unless LARP_FSR4_FORCE=1
    if [[ "$resolved" == "fp8" && "$gen" != "rdna4" && "${LARP_FSR4_FORCE:-0}" != "1" ]]; then
        echo "warning: LARP_FSR4=fp8 requires RDNA4 (gen=$gen); falling back to int8 (set LARP_FSR4_FORCE=1 to override)" >&2
        resolved="int8"
    fi

    local provider="${LARP_FSR4_PROVIDER:-sdk}"
    case "$resolved" in
        off) provider="none" ;;
        fp8|int8_lite|int8_rdna2) provider="driver" ;;
        int8)
            if [[ "$provider" != "driver" ]]; then
                provider="sdk"
            fi
            ;;
    esac

    amdxc_ovr="amdxc64=d"
    if [[ "$resolved" == "off" ]]; then
        export LARP_FSR_VERSION=3.1
        unset FSR4_UPGRADE FSR4_MODEL MLFG_UPGRADE
    elif [[ "$provider" == "sdk" ]]; then
        export LARP_FSR_VERSION=4
        unset FSR4_UPGRADE FSR4_MODEL MLFG_UPGRADE
    else
        # driver provider
        local driver_ok=1
        if ! _fsr4_proton_supports_driver "${PROTON_DIR:-}"; then
            echo "warning: Proton amdxc64.dll lacks UpdateFfxApiProviderEx/int8_rdna2; falling back to sdk int8" >&2
            driver_ok=0
        elif [[ "${FSR4_DRY_RUN:-0}" != "1" ]]; then
            local prov_py="$root_dir/scripts/fsr4-provision.py"
            local prov_args=(--version "${LARP_FSR4_DRIVER_VERSION:-4.1.1}")
            if [[ -n "${WINEPREFIX:-}" ]]; then
                prov_args+=(--prefix "$WINEPREFIX")
            fi
            if [[ -n "${STEAM_COMPAT_DATA_PATH:-}" ]]; then
                prov_args+=(--compat-dir "$STEAM_COMPAT_DATA_PATH")
            fi
            if [[ "${LARP_FSR4_ALLOW_UNPINNED:-0}" == "1" ]]; then
                prov_args+=(--allow-unpinned)
            fi
            if ! python3 -I "$prov_py" "${prov_args[@]}"; then
                echo "warning: fsr4-provision.py failed; falling back to sdk int8" >&2
                driver_ok=0
            fi
        fi

        if [[ "$driver_ok" == "1" ]]; then
            export LARP_FSR_VERSION=4
            amdxc_ovr="amdxc64=b"
            export FSR4_UPGRADE=1
            export MLFG_UPGRADE=0
            if [[ "$resolved" == "fp8" ]]; then
                unset FSR4_MODEL
            else
                export FSR4_MODEL="$resolved"
            fi
            if [[ "$gen" == "rdna3" || "$gen" == "rdna3.5" ]]; then
                _fsr4_append_dxil_spirv_cfg "wmma_rdna3_workaround"
            fi
        else
            resolved="int8"
            provider="sdk"
            export LARP_FSR_VERSION=4
            amdxc_ovr="amdxc64=d"
            unset FSR4_UPGRADE FSR4_MODEL MLFG_UPGRADE
        fi
    fi

    export FSR4_AMDXC_OVR="$amdxc_ovr"
    export FSR4_MODE="$resolved"
    export FSR4_PROVIDER="$provider"
    export FSR4_GEN="$gen"
    export FSR4_GC="$gc"
    export FSR4_BANNER="fsr4=${resolved} provider=${provider}"
    export FSR4_LOG_HEADER="run-linux: fsr4=${resolved} provider=${provider} gen=${gen} gc=${gc}"
}
