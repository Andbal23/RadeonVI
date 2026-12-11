# VODKA Linux + AMD (RDNA 2)

A Linux + AMD RDNA 2 fork of [`skuza-oss/vodka`](https://github.com/skuza-oss/vodka) (`v0.5.5`), combining proven Linux/AMD optimizations from **`VIctory-xmem`**, **`larpcity/larp`**, and **`iceboerg00/larp-amd`**.

## Key Linux + AMD RDNA 2 Improvements

1. **Dual-Heap Replacement Shaders (`1M` NVIDIA + `2M` AMD `heap-2097152`)**
   - Parameterized all 107 replacement HLSL shaders in `shaders/replace/` via `view_heap_layout.hlsli` (`HEAP_VIEW_SLOT = 1703935`, `NULL_SLOT = 2097151`, `TITLE_LIMIT = 1703934` on 2M heaps) instead of hardcoded NVIDIA 1M slots (`606783` / `999999`).
   - Compiled all 107 replacement HLSLs natively on Linux using Microsoft's Linux `dxc` (`apps/larp/build.rs`) into both `target/shader-replace/` and `target/shader-replace/heap-2097152/`.
   - Auto-selects `heap-2097152` at runtime in `crates/larp-gpu/src/shader_replace.rs` when the host descriptor heap holds 2,097,152 views (`RADV`), enabling all VODKA compute optimizations (including `CS_CloudDensityField`, `FinalGather`, `CS_GenerateMaterialMasks`, `CS_CalcRasterClassificationListCounts`) without out-of-bounds descriptor faults.
   - Unlocks 8 safe NVIDIA-only retired graphics-stage replacements (`LARP_AMD_GRAPHICS_REPLACE=1`, default on on AMD: `PS_DeferredTextured`, `PS_DeferredTexturedStdNC`, `PS_CompositeIndirectDrawBlend`, zero-GS tiled-lighting/DoF vertex passes) while keeping ped pre-skinning & hair visibility shaders (`f841ad74`, `5bd95fde`, `2d0cace6`) on the bit-exact translated path so character faces stay clean (`usable=102`).
   - Compiles wave-independent 64/1024-thread shaders (`0908c3a85098c08c`, `a25ed0e3d4d521ba`, `eae3498e6553afa8`) with `[WaveSize(64)]` (`-DLARP_RDNA_WAVE64=1`) for native RDNA 2 wave execution.

2. **RDNA 2 Native Float Lowering & RADV-Safe Shader Optimizer (`crates/larp-shader`)**
   - Ported `VIctory-xmem`'s RDNA float lowering (`host_amd()`, 5-bit `host_float_bits()` defaulting to `31` on AMD):
     - Native `FMax` / `FMin` (`v_max_f32` / `v_min_f32`)
     - NaN-safe `legacy_mul` single-operand zero-check (`0 * Inf = 0` preserved)
     - Native `med3` clamp (`v_med3_f32`)
     - Native `fract` (`v_fract_f32`)
     - Native `trig_turns` (`x * 2*pi` with per-instruction `fast` flag via `Module::mark_fast` so Mesa RADV's `nir_normalize_sin_cos` folds directly to `v_sin_f32` / `v_cos_f32`)
   - When `VendorId == 0x1002` (AMD) and `LARP_SHADER_OPT` is unset, defaults to `15615` (`bitcode::opt::ALL`: `DEAD | FOLD | REUSE | FACTS | LOADS | FIXED | INT_RANGE | IDIOMS | GUARDS | WIDE | DOM_LOADS`) with `FAST_MUL_LEGACY (256)` and `FAST_FP (512)` disabled — eliminating RADV ACO `f2f32` crashes and white NaN bloom squares while keeping `FMad` contraction (`allow_fmad_contract`) and `LARP_F16_NATIVE=1` active.
   - Gates `rewrite_interval_scan_loops()` on `host_uses_wave32()` so `WIDE` coalesces raw SRV loads cleanly on Wave64 GPUs.

3. **Hardware FSR 3.1 Selector & Frame Generation Stability (`crates/larp-gpu`, `crates/larp-hle`, `apps/larp`)**
   - Added `LARP_FSR_VERSION` and `LARP_FSR_FG_VERSION` (`ffxOverrideVersion` = `5` in `ffx.rs`, `fsr.rs`, `fsrfg.rs`), allowing `3.1` to select hardware FSR `3.1.6` / `3.1.7` on RDNA 2 instead of emulated FSR 4.
   - Passed `DEPTH_INFINITE` (`1 << 4`), the title's `viewSpaceToMetersFactor` (`meters`), and simulation `frame_ms` into `fsrfg::Prepare` to stabilize car-rear and horizon disocclusion in FSR Frame Generation.
   - Enabled `LARP_MIP_BIAS` (`auto-soft`) under FSR (`fsr.rs::create` & `dispatch`), restoring Series X-grade texture sharpness when upscaling.
   - Added `LARP_SEPARATE_UI_4K` (default `1`) so `3840x2160` keeps the separate 4K HUD plane (`uiOverlay`) active and composited over generated frames instead of interpolating the minimap and bottom HUD.

4. **Linux Build & Runner (`scripts/build-linux.sh`, `scripts/run-linux.sh`)**
   - Cross-compiles `vodka.exe` (`x86_64-pc-windows-msvc`, `-C target-cpu=x86-64-v3`) on Linux with `clang-cl`, `lld-link`, and Linux `dxc`.
   - `scripts/run-linux.sh` configures `AMD_VULKAN_ICD=RADV`, `RADV_PERFTEST=rt`, `RADV_EXPERIMENTAL=transfer_queue`, `radv_disable_dcc_stores=true`, `GLIBC_TUNABLES=glibc.pthread.rseq=0`, `WINEFSYNC=1`, `LARP_ASYNC_COMPUTE=1`, `LARP_MIP_BIAS=auto-soft`, `LARP_RT_FAST_TRACE=all`, `LARP_WEATHER_FIX=1`, automatic `--card-budget` VRAM headroom (`vram_mb - 2560`, e.g. `13824 MB` on 16 GB cards to prevent system RAM spill), optional custom Mesa ICD (`MESA_ICD`) and custom `vkd3d-proton` (`VKD3D_DLL_DIR`), and `--4k` / `--1440p` presets.
   - **Important:** Never set `RADV_DEBUG=nosmemmitigation` with VODKA — unlike `VIctory-xmem`, VODKA creates `VK_BUFFER_CREATE_SPARSE_RESIDENCY_BIT` reserved buffers, so disabling RADV's null-PRT SMEM mitigation can hang `gfx_0.0.0` on unmapped sparse pages.

## Building & Running on Linux

```bash
# 1. Build vodka.exe + 1M and 2M (heap-2097152) DXILs
./scripts/build-linux.sh

# 2. Configure ~/.config/vodka-linux-amd/linux.env (or ./linux.env)
#    with GAME_DIR=/path/to/game
./scripts/run-linux.sh --4k     # 3840x2160 (default, Wayland HDR10 if available)
./scripts/run-linux.sh --1440p  # 2560x1440
./scripts/run-linux.sh --hdr    # force native Wayland HDR10 (LARP_HDR_PAPER_WHITE=200)
./scripts/run-linux.sh --sdr    # force SDR mode
```

In-game hotkeys: `F9` performance HUD, `F10` live settings & controls, `Alt+Enter` borderless fullscreen.

## Credits

- **VODKA (`skuza-oss/vodka`):** Base compatibility layer, replacement HLSLs, `sendprep`, `heapfeed`, `warm-manifest-v1.bin`, `F10` overlay, XeSS/FSR/DLSS integration.
- **VIctory-xmem (`lobomfz/VIctory-xmem`):** RDNA native float lowering (`max_min`, `med3`, `fract`, `trig_turns`), `nir_normalize_sin_cos` RADV insight, `memory_allocator_skip_image_heap_clear`, `radv_disable_dcc_stores=true`.
- **LarpCity (`larpcity/larp`) & `iceboerg00/larp-amd`:** 2M descriptor heap layout (`heap-2097152`), Linux Proton/RADV tuning, `LARP_FSR_VERSION` / `LARP_FSR_FG_VERSION` naming.
