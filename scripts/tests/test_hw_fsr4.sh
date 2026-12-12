#!/usr/bin/env bash
# Offline unit tests for hwdetect.sh, fsr4.sh, verify-log.sh, and ab-bench.py iq-ab.
set -euo pipefail

root="$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

assert_eq() {
    local got="$1" want="$2" msg="$3"
    if [[ "$got" != "$want" ]]; then
        echo "FAIL: $msg: got '$got', want '$want'" >&2
        exit 1
    fi
}

make_gpu() {
    local drm="$1" card="$2" did="$3" vram_mb="$4" vis_mb="$5" maj="$6" min="$7" rev="$8"
    local dev="$drm/$card/device"
    mkdir -p "$dev/ip_discovery/die/0/GC/0"
    echo "0x1002" > "$dev/vendor"
    echo "0x$did" > "$dev/device"
    echo "$((vram_mb * 1048576))" > "$dev/mem_info_vram_total"
    echo "$((vis_mb * 1048576))" > "$dev/mem_info_vis_vram_total"
    echo "$maj" > "$dev/ip_discovery/die/0/GC/0/major"
    echo "$min" > "$dev/ip_discovery/die/0/GC/0/minor"
    echo "$rev" > "$dev/ip_discovery/die/0/GC/0/revision"
}

make_meminfo() {
    local path="$1" ram_mb="$2"
    echo "MemTotal:       $((ram_mb * 1024)) kB" > "$path"
}

# 1. T1 RDNA2 dGPU (6800 XT 16G + 32G RAM + Mesa 26.3.2) + 0x164e iGPU present
drm1="$tmp/drm1"
make_gpu "$drm1" card0 "164e" 512 512 10 3 6
make_gpu "$drm1" card1 "73bf" 16368 16368 10 3 0
mem1="$tmp/mem1"
make_meminfo "$mem1" 32768

(
    export HW_SYS_DRM_ROOT="$drm1"
    export HW_PROC_MEMINFO="$mem1"
    export HW_MESA_VERSION="26.3.2"
    export HW_NPROC_OVERRIDE=16
    source "$root/scripts/lib/hwdetect.sh"
    source "$root/scripts/lib/fsr4.sh"
    hw_detect
    hw_apply_defaults
    FSR4_DRY_RUN=1 fsr4_resolve
    assert_eq "$HW_GPU_DID" "73bf" "prefers dGPU over 164e iGPU"
    assert_eq "$HW_TIER" "t1" "16G+32G -> t1"
    assert_eq "$HW_GPU_GEN" "rdna2" "gc 10.3.0 -> rdna2"
    assert_eq "$LARP_CARD_BUDGET_MB" "14732" "t1 card budget"
    assert_eq "$LARP_STREAM_THIN" "off" "t1 stream thin"
    assert_eq "$LARP_RT_COPY_SRV" "1" "rdna2 RT_COPY_SRV"
    assert_eq "$LARP_BARRIER_PFP_SYNC" "1" "rdna2 + mesa 26.3 PFP_SYNC"
    assert_eq "$FSR4_MODE" "off" "rdna2 auto -> off"
    assert_eq "$LARP_FSR_VERSION" "3.1" "off sets 3.1"
    assert_eq "$LARP_FSR_FG_VERSION" "3.1" "FG always 3.1"
    assert_eq "$amdxc_ovr" "amdxc64=d" "off sets amdxc64=d"
)

# 2. 0x164e Raphael iGPU alone -> T3, NOT treated as RDNA2 dGPU
drm2="$tmp/drm2"
make_gpu "$drm2" card0 "164e" 512 512 10 3 6
(
    export HW_SYS_DRM_ROOT="$drm2"
    export HW_PROC_MEMINFO="$mem1"
    export HW_MESA_VERSION="26.3.2"
    source "$root/scripts/lib/hwdetect.sh"
    source "$root/scripts/lib/fsr4.sh"
    hw_detect
    hw_apply_defaults
    FSR4_DRY_RUN=1 fsr4_resolve
    assert_eq "$HW_GPU_IS_APU" "1" "164e is APU"
    assert_eq "$HW_TIER" "t3" "164e -> t3"
    assert_eq "${LARP_RT_COPY_SRV:-unset}" "unset" "164e does not get RDNA2 RT_COPY_SRV"
    assert_eq "${LARP_BARRIER_PFP_SYNC:-unset}" "unset" "164e does not get RDNA2 PFP_SYNC"
    assert_eq "$FSR4_MODE" "off" "APU auto -> off"
)

# 3. T2 RDNA3 12GB (12272 MiB) + 16GB RAM -> T2, FSR4=int8 sdk, fp8 guarded
drm3="$tmp/drm3"
make_gpu "$drm3" card0 "747e" 12272 12272 11 0 1
mem3="$tmp/mem3"
make_meminfo "$mem3" 16384
(
    export HW_SYS_DRM_ROOT="$drm3"
    export HW_PROC_MEMINFO="$mem3"
    export HW_MESA_VERSION="26.1.0"
    source "$root/scripts/lib/hwdetect.sh"
    source "$root/scripts/lib/fsr4.sh"
    hw_detect
    hw_apply_defaults
    FSR4_DRY_RUN=1 fsr4_resolve
    assert_eq "$HW_TIER" "t2" "12G+16G -> t2"
    assert_eq "$HW_GPU_GEN" "rdna3" "11.0.1 -> rdna3"
    assert_eq "$LARP_CARD_BUDGET_MB" "11045" "t2 card budget (12272 - 1227)"
    assert_eq "$LARP_STREAM_THIN" "pool" "t2 stream thin"
    assert_eq "$LARP_RESOLUTION" "2560x1440" "t2 1440p"
    assert_eq "$FSR4_MODE" "int8" "rdna3 dGPU auto -> int8"
    assert_eq "$FSR4_PROVIDER" "sdk" "int8 default provider -> sdk"
    assert_eq "$LARP_FSR_VERSION" "4" "sdk sets 4"

    # fp8 on RDNA3 without force falls back to int8
    LARP_FSR4=fp8 FSR4_DRY_RUN=1 fsr4_resolve 2>/dev/null
    assert_eq "$FSR4_MODE" "int8" "fp8 guarded on rdna3"
)

# 4. RDNA4 (gc 12.0.0) + driver Proton DLL -> fp8 driver
drm4="$tmp/drm4"
make_gpu "$drm4" card0 "7550" 16384 16384 12 0 0
proton_ok="$tmp/proton_ok"
mkdir -p "$proton_ok/files/lib/wine/x86_64-windows"
printf 'UpdateFfxApiProviderEx\0int8_rdna2\0' > "$proton_ok/files/lib/wine/x86_64-windows/amdxc64.dll"
(
    export HW_SYS_DRM_ROOT="$drm4"
    export HW_PROC_MEMINFO="$mem1"
    export PROTON_DIR="$proton_ok"
    source "$root/scripts/lib/hwdetect.sh"
    source "$root/scripts/lib/fsr4.sh"
    hw_detect
    hw_apply_defaults
    FSR4_DRY_RUN=1 fsr4_resolve
    assert_eq "$HW_GPU_GEN" "rdna4" "12.0.0 -> rdna4"
    assert_eq "$FSR4_MODE" "fp8" "rdna4 auto -> fp8"
    assert_eq "$FSR4_PROVIDER" "driver" "fp8 forces driver"
    assert_eq "$amdxc_ovr" "amdxc64=b" "driver sets amdxc64=b"
    assert_eq "$FSR4_UPGRADE" "1" "driver sets FSR4_UPGRADE=1"
    assert_eq "${FSR4_MODEL:-unset}" "unset" "fp8 leaves FSR4_MODEL unset"

    # RDNA3 + driver adds wmma_rdna3_workaround
    LARP_GPU_GC="11.0.0" LARP_FSR4="int8" LARP_FSR4_PROVIDER="driver" FSR4_DRY_RUN=1 fsr4_resolve
    assert_eq "$FSR4_MODEL" "int8" "int8 driver sets FSR4_MODEL=int8"
    [[ "$DXIL_SPIRV_CONFIG" == *wmma_rdna3_workaround* ]] || { echo "FAIL: missing wmma_rdna3_workaround"; exit 1; }
)

# 5. hw_find_proton: sort -Vr and skip GE-Proton11 < 11-16
fake_home="$tmp/home"
ct="$fake_home/.local/share/Steam/compatibilitytools.d"
for v in GE-Proton10-20 GE-Proton11-15 GE-Proton11-17 GE-Proton11-9; do
    mkdir -p "$ct/$v/files/bin"
    printf '#!/bin/sh\n' > "$ct/$v/files/bin/wine"
    chmod +x "$ct/$v/files/bin/wine"
    echo "1700000000 $v" > "$ct/$v/version"
done
(
    export HOME="$fake_home"
    export XDG_DATA_HOME="$fake_home/.local/share"
    source "$root/scripts/lib/hwdetect.sh"
    found="$(hw_find_proton)"
    assert_eq "$(basename "$found")" "GE-Proton11-17" "hw_find_proton picks 11-17"
)

# 6. verify-log.sh FSR4 mismatch vs match
log_bad="$tmp/bad.log"
cat > "$log_bad" <<'EOF'
run-linux: fsr4=int8 provider=sdk gen=rdna3 gc=11.0.0
FSR: the title's upscaler context made flags=0x0 max_render=2560x1440 max_upscale=3840x2160 headers=3.1.6 runs="3.1.6"
EOF
if bash "$root/scripts/verify-log.sh" "$log_bad" >"$tmp/vbad.out" 2>&1; then
    echo "FAIL: verify-log.sh should fail when FSR 4 requested but 3.1.6 runs" >&2
    exit 1
fi
grep -q "CRITICAL: FSR 4 requested (int8) but 3.1.6 runs" "$tmp/vbad.out"

log_good="$tmp/good.log"
cat > "$log_good" <<'EOF'
run-linux: fsr4=int8 provider=sdk gen=rdna3 gc=11.0.0
LARP_MIP_BIAS: 12 samplers; the title's own biases: <-1: 8
FSR: the title's upscaler context made flags=0x0 max_render=2560x1440 max_upscale=3840x2160 headers=3.1.6 runs="4.1.2"
EOF
bash "$root/scripts/verify-log.sh" "$log_good" >"$tmp/vgood.out" 2>&1
grep -q "Title Bias:  active" "$tmp/vgood.out"

# 7. ab-bench.py iq-ab --img-a --img-b with synthetic 3840x2160 PNGs
magick -size 3840x2160 xc:navy "$tmp/a.png"
magick -size 3840x2160 xc:royalblue "$tmp/b.png"
python3 "$root/scripts/ab-bench.py" iq-ab --item IQ-TEST --img-a "$tmp/a.png" --img-b "$tmp/b.png" --out-dir "$tmp/iq_out" > /dev/null
[[ -f "$tmp/iq_out/diff.png" && -f "$tmp/iq_out/iq_ab.json" && -f "$tmp/iq_out/roi_face_a.png" ]]

echo "ALL_HW_FSR4_TESTS_PASSED"
