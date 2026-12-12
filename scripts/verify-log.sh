#!/usr/bin/env bash
set -euo pipefail

log_file="${1:-/tmp/vodka_amd_play.log}"
if [[ ! -f "$log_file" ]]; then
    echo "error: log file not found: $log_file" >&2
    exit 1
fi

echo "==> VODKA Linux+AMD Log Verification: $log_file"

critical_pattern='ACO ERROR|GPUVM|device[ _](removed|lost|hung)|0x887A0005|sparse residency|unhandled exception|panic!'
err_count=$(grep -ciE "$critical_pattern" "$log_file" || true)
echo "    Critical errors (ACO/GPUVM/0x887A0005/sparse/panic/crash): $err_count"

build_line=$(grep -m1 "VODKA-BUILD-ID:" "$log_file" || true)
echo "    Build:       ${build_line:-not found}"

replace_line=$(grep "shader_replace: using 2M-heap" "$log_file" | tail -n1 || true)
echo "    2M Shaders:  ${replace_line:-not found}"

mip_line=$(grep "LARP_MIP_BIAS:" "$log_file" | head -n1 || true)
mip_sum=$(grep "LARP_MIP_BIAS:.*samplers;" "$log_file" | tail -n1 || true)
echo "    Mip Bias:    ${mip_line:-not found}"
if [[ -n "$mip_sum" ]]; then
    echo "    Mip Summary: $mip_sum"
fi

untrans_count=$(grep -c "shader: does not translate" "$log_file" || true)
quad_miss=$(grep -c "quad mask variant: none" "$log_file" || true)
echo "    Untranslated Shaders: $untrans_count | Quad-Mask Missing: $quad_miss"

fsr_line=$(grep "FSR: the title's upscaler context made" "$log_file" | tail -n1 || true)
echo "    FSR Upscale: ${fsr_line:-not found}"
fsr_time=$(grep -Eo 'layer: FSR upscale [0-9.]+' "$log_file" | tail -n1 || true)
echo "    FSR GPU:     ${fsr_time:+${fsr_time#layer: FSR upscale } ms/frame}"

# Upstream's stripe-guarded ReBAR fed heap (LARP_HEAP_DIRECT=1, LarpCity #5707).
direct_on=$(grep -c 'the fed graphics heap in card memory the CPU maps (LARP_HEAP_DIRECT=1)' "$log_file" || true)
direct_line=$(grep -o 'the fed graphics heap written in place (LARP_HEAP_DIRECT=1) per frame:.*' "$log_file" | tail -n1 || true)
direct_pct=$(grep -Eo '[0-9.]+ % in place' <<<"$direct_line" || true)
if (( direct_on > 0 )); then
    echo "    ReBAR Heap:  on, ${direct_pct:-no per-frame line yet}"
    if [[ -n "$direct_line" ]]; then echo "                 $direct_line"; fi
else
    echo "    ReBAR Heap:  off (copy queue; LARP_HEAP_DIRECT unset or no GPU upload heaps)"
fi

preload_line=$(grep -o 'pipelines: graphics_no_depth startup preload mode.*' "$log_file" | tail -n1 || true)
drained_line=$(grep -o 'pipelines: startup queue drained.*' "$log_file" | tail -n1 || true)
echo "    PSO Preload: ${preload_line:-not logged}"
echo "    PSO Drained: ${drained_line:-not logged}"

froxel_retired=$(grep -c 'shader replacement 6697dff15287e544\.compute\.[a-z]* is retired' "$log_file" || true)
echo "    Froxel 6697: $( (( froxel_retired > 0 )) && echo retired || echo 'not logged as retired')"

thin_mode=$(grep -o 'streaming pressure: .*(LARP_STREAM_THIN)' "$log_file" | tail -n1 || true)
thin_count=$(grep -c 'streaming pressure: far streamed textures thinned to level [1-9]' "$log_file" || true)
echo "    Tex Thin:    ${thin_mode:-on (upstream default)}; thinning steps: $thin_count"

fg_ctx=$(grep "FSR frame generation: context made" "$log_file" | tail -n1 || true)
echo "    FSR FG Ctx:  ${fg_ctx:-not found}"

fg_inputs=$(grep "frame generation: the first frame with inputs" "$log_file" | tail -n1 || true)
echo "    FG Inputs:   ${fg_inputs:-not yet in-world}"

hdr_dxgi=$(grep "HDR display output queried via DXGI" "$log_file" | tail -n1 || true)
hdr_sc=$(grep "swap chain: HDR10" "$log_file" | tail -n1 || true)
echo "    HDR DXGI:    ${hdr_dxgi:-not queried}"
echo "    HDR SwapCh:  ${hdr_sc:-HDR10 activation not logged}"

world_fps=$(grep -E "fps,.*draws/frame" "$log_file" | grep -v "1 draws/frame\|4 draws/frame\|9 draws/frame\|11 draws/frame" | tail -n 5 || true)
if [[ -n "$world_fps" ]]; then
    echo "    Recent In-World FPS:"
    echo "$world_fps" | sed 's/^/      /'
else
    last_fps=$(grep "fps," "$log_file" | tail -n 1 || true)
    echo "    Latest FPS:  ${last_fps:-none}"
fi

if (( err_count > 0 )); then
    echo "==> FAIL: $err_count critical error(s) found:"
    grep -im10 -E "$critical_pattern" "$log_file"
    exit 2
fi
echo "==> PASS: 0 critical GPU/shader/crash errors"
