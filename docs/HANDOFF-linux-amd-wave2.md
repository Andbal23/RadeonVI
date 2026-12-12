# Handoff: Linux + AMD Wave 2 (feat/linux-amd-perf)

Repo: `https://github.com/Andbal23/RadeonVI` (fork of `skuza-oss/vodka`), branch `feat/linux-amd-perf`.
Target: PortWatch #1 (`scripts/auto-bench.py --preset portwatch-rt`: 4K, FSR Quality, HW-RT, FG off;
ranked on avg FPS, 1% low, 0.1% low, stability, 4K visual parity). Quality-preserving changes only.

## State at handoff

The "Wave 2" commit (`749bbbd`) is **built with 0 warnings** (`scripts/build-linux.sh`, 107/107 1M + 2M DXILs), **passes all 32 unit tests under Proton Wine**, and is pushed to `https://github.com/Andbal23/RadeonVI` (default branch `feat/linux-amd-perf`, branding **RadeonVI** in `README.md`, `.github/FUNDING.yml`, `.github/assets/banner.svg`).
Live smoke and A/B testing are recorded in [the Linux benchmark results](../README-LINUX-AMD.md#wave-2-ab-benchmark). The smoke completed in 4K HDR10 with zero critical errors, zero untranslated shaders, two full-size PNGs, a persisted `drawn-pipelines.txt`, and measured FSR GPU time. The captures cover the opening outdoor scene.

Startup with `LARP_SKIP_INTRO=boot` can stall before the main menu. The Linux launcher now defaults to `off`, which was verified to reach the world. The benchmark sets an info log level by default so inherited `RUST_LOG=warn` still allows world-entry detection and frame timing.

The Wave 2 reference bundle passed ZIP integrity and local path checks. It contains the sanitized game log, 2,729 MangoHud frames, and two 3840×2160 overlay captures. The release log reported 10.2 direct ReBAR flushes per frame with zero copy-queue submits.

Baseline to beat (`ab-bench.py` label `base-pw`, 3 runs, RX 6800 XT 16 GB, Mesa 26.3, GE-Proton):
avg **36.0 FPS**, 1% low **4.4**, 0.1% low **1.34**, VRAM 15.6/16 GiB + 2.1 GiB GTT spill.

## What Wave 2 changed (one commit)

| Area | Files | Toggle to disable (for bisecting) |
|---|---|---|
| Async, LUT-based HDR10 screenshot capture (was a ~730 ms Present-thread stall + accidental `2^n` captures; this alone caused the bad lows) | `capture.rs`, `host.rs` (present path, `execute_own` now returns `(number, fence)`) | `LARP_CAPTURE_ON_DEMAND=0` restores `2^n` captures |
| Drawn-PSO keep-warm, in-world PSO worker cap 3 to 6. Since the v0.6.3 merge the keep-warm is upstream's preload tiers (`LARP_PRELOAD_NO_DEPTH`, `drawn` under Wine); the worker cap stays ours | `pipeline/created.rs`, `pipeline/make.rs` | `LARP_PRELOAD_NO_DEPTH=off` (`run-linux.sh` still maps `LARP_KEEP_DRAWN_PIPELINES=0` to it) |
| VRAM: alias pool share, tex block 32 MB, kept mips 256 MB, window-mapped 2 GB, placement cap 70%, idle card heap trim, card-budget headroom 3072 | `run-linux.sh`, `cardmem.rs`, `shadow.rs`, `heaps.rs` | `LARP_ALIAS_SHARE=0`, `LARP_TEX_BLOCK_MB`, `LARP_KEPT_MIPS_MB`, `LARP_WINDOW_MAPPED_MB` |
| ReBAR `GPU_UPLOAD` fed heap written directly (skips copy queue). Since the v0.6.3 merge this is upstream's stripe-guarded `LARP_HEAP_DIRECT` (LarpCity #5707), on by default in `run-linux.sh`; our unguarded path was removed | `heapfeed.rs`, `heapfeed/direct.rs`, `shadow.rs::fed_copy`, `host.rs::uav_buffer_in_mapped_heap` | `LARP_HEAP_DIRECT=0` (`LARP_FED_REBAR=0` still maps to it) |
| Small uploads inlined into the graphics prelude instead of copy queue; heap-scatter threshold 64 to 8 | `host.rs::prelude_copy_send`, `small_send`, `heap_send` | `LARP_INLINE_COPIES=0` |
| One reused `RayQuery` per shader in 49 RT replacement shaders (RADV gives each RayQuery its own 1 KB LDS stack). ACO: `f22a76fc` occupancy 6 to 12, `6d7fe774` 5 to 10, VGPR 192 to 96 | `shaders/replace/*.compute.hlsl`, `larp-shader/src/emit/{rayquery,lower}.rs` | (revert files) |
| AMD shader opt default `0x7DFF` = `FAST_F16` (1-op `v_cvt_pkrtz_f16_f32`) + `FAST_MUL_LEGACY` | `larp-shader/src/emit/{mod,bitcode,bitcode/opt,lower,shader}.rs` | `LARP_SHADER_OPT=15615` (old default) |
| DoF composite `456f02b5` descriptor loads coalesced; Wave64 on 3 `numthreads(64)` shaders | 4 HLSLs | (revert files) |
| Async-compute correctness: 5 bugs behind the old `LARP_SUBRENDER_WORKERS=5` -> `0x887A0005` (mixed DIRECT/COMPUTE list pools, compute barrier enum offset +8 instead of +6, DIRECT `check` list on compute queue, `twin_out` draw on compute list, `copyback` kepts on compute) | `barriers.rs`, `list.rs`, `list/thin.rs`, `copyback/buffers.rs`, `host.rs` | async compute only activates with `LARP_SUBRENDER_WORKERS=5` (default stays 8) |
| RT: scoped UAV barriers instead of global, pooled PostBuild buffers; FSR GPU time zone; stack arrays | `rt.rs`, `fsr.rs` | (revert files) |
| ~~`stage_lists` in-place fast path for owed tables~~ Removed in the v0.6.3 merge: upstream's persistent-table snapshot fix (`TableSnapshot`) replaced it. A re-port must re-check `tablefill::writes` under the `table_reading` guard and read records through `table_record` | `draw.rs` | n/a |
| Optional Bink boot-movie skip (`flags & 0x8`, before world, first 8 opens) | `apps/larp/src/intro.rs`, `run-linux.sh` | `LARP_SKIP_INTRO=off` (Linux default) |
| HDR: auto `WAYLANDDRV_PRIMARY_MONITOR`, `WAYLANDDRV_FORCE_HDR=1`; `ionice` before `gamemoderun`; `VKD3D_CONFIG += no_default_heap_robustness` | `run-linux.sh` | `LARP_VKD3D_HEAP_ROBUSTNESS=1` |
| Lab bundle scrubbing, ANSI-safe log parsing, driver/kernel/repo metadata, credits | `launcher/vodka_launcher.py`, `scripts/auto-bench.py`, `README-LINUX-AMD.md` | n/a |

## Upstream v0.6.3 merge

`feat/linux-amd-perf` now sits on upstream `v0.6.3`. The merge commit lists every conflict decision. Changes to Linux behaviour:

- `run-linux.sh` sets `LARP_HEAP_DIRECT=1`, `LARP_PRELOAD_NO_DEPTH=drawn` and `LARP_STREAM_THIN=off`. The last setting stops upstream's streaming-pressure texture thinning (LarpCity #5691) from dropping far and middle streamed textures one or more mips while the card is past its target. With `--card-budget` at VRAM minus 3072 MB, the card is past its target almost all the time. `LARP_STREAM_THIN=pool` keeps only the relief for refusal storms. `on` restores upstream's behaviour.
- `scripts/verify-log.sh` reports the `% in place` figure for `LARP_HEAP_DIRECT`, the preload mode, the startup drain, the froxel retirement and the thinning mode.
- `scripts/auto-bench.py` starts tapping into the world when it sees `pipelines: startup queue drained`. It falls back to 60 s after the render phases are built. It starts the measured window only after the drain, because v0.6.3 no longer holds menu input during startup compilation.
- `6697dff15287e544.compute` (the volumetric froxel march) stays in `RETIRED_ALL`. Both DXIL variants are still compiled.
- These must be measured before they become defaults: `LARP_HEAP_DIRECT=0/1` (the Wave 2 log showed 10.2 flushes per frame and 0 copy-queue submits; now read `% in place`), `LARP_SUBMIT_AHEAD=1`, `LARP_OBJECT_DIRECT=1`, `LARP_PRELOAD_NO_DEPTH=auto`, `LARP_GPU_DETILE=0`, `LARP_COMPACT_TEXTURES`, `MIMALLOC_PURGE_DELAY=1000` and `LARP_STREAM_THIN=pool`. Then check `--card-budget` again against the new target, which is budget minus budget/32 with a 160 MB minimum.

## Validation and remaining work

1. **Unit tests — DONE (32/32 PASS under Proton Wine)** *(requires `LD_LIBRARY_PATH` + `WINEPATH` pointing at GE-Proton's `lib/vkd3d/x86_64-windows`, `lib/wine/vkd3d-proton/x86_64-windows`, `lib/wine/dxvk/x86_64-windows` + `WINEDEBUG=-all`)*:
   - `larp-shader` (`fast_f16`, `half_sum`): **PASS (2/2)**.
   - `larp-gpu` (`barriers::copy_source_layout_tests`, `capture::tests`, `cardmem::tests`, `heapfeed::tests`, `rt::build_batch_tests`, `rt::compaction_tests`): **PASS (27/27, 1 ignored manual bench)**.
   - `vodka` (`apps/larp` `intro::tests`): **PASS (3/3)**.
2. **Wave 2 smoke and A/B — done.** The 4K HDR10 smoke and all three `wave2` A/B runs passed. The separate 30 FPS FSR Balanced smoke with 2× frame generation also reached the world. The intro default fix applies to normal game launches.
3. **4K visual checks.** The opening outdoor scene covers character faces, palms and shadows. Matching water, depth-of-field and ground-cover scenes remain to be checked.
4. **Alternate settings — measured.** The five-worker configuration used the compute queue and completed three runs. Its 1% low proxy regressed. Transfer queue, unlocked feed, DCC stores and non-staggered submits completed one screening run each. [Results and defaults](../README-LINUX-AMD.md#wave-2-ab-benchmark)
5. **Wave 3 shader work.** The three foliage source files now use the shared heap layout and compile on both heap sizes. An isolated run applied all three replacements, measured draws for `adc5c689` and `89a62261`, and showed no geometry break-up in the opening scene. Keep the production translations active while checking the ground-cover and gas-station cases.
6. **Wave 3 performance work.** The local shader store supplied references for all nine requested hashes. Offline RADV trials with postponed loads, lane-private LDS and a serial bent-normal filter still used more than 64 VGPRs for `940c2635` and `2dc364df`. The four hand-written replacements and the idle BLAS demote/compaction port remain open. VIctory-xmem (`lobomfz/VIctory-xmem`, GPLv3) retains immutable build inputs and replaces its ledger entries at a GPU card point. RadeonVI's title-sized sparse ranges and in-place update path require equivalent input and lifetime handling before demotion.
7. **PortWatch.** The Wave 2 reference bundle is ready for comparison. After Wave 3 passes, repeat `VODKA_LAB_RECORD=1 python3 scripts/auto-bench.py --preset portwatch-rt --portwatch-evidence` and verify the exported ZIP before using the `Andbal23/RadeonVI` URL in the `4lwayz/portwatch-vi` nomination. The MiniXS Playability site accepts official MiniXS releases.
8. **Phase 2 — RadeonVI Launcher (after Wave 2 + Wave 3 + PortWatch #1)**:
   - Upgrade GTK4 + Libadwaita launcher to **Xmemlauncher + MiniXS + PortWatch Labs** level, in its own dedicated public repo **`Andbal23/RadeonVI-Launcher`** (or cleanly packaged via local GitHub Releases, **NO GitHub Actions workflows!**):
     - Automatic System & Readiness Check (`GAME_DIR`, Proton/Wine, `ntsync`, ReBAR, Mesa RADV, `gamemode` group + `lib32-gamemode`, `vodka.exe`/DXIL freshness) with 1-click fixes.
     - Shader & Pipeline Cache manager (`1M`/`2M` DXIL, `drawn-pipelines.txt`, Mesa/vkd3d caches, warm & safe prune).
     - Gamescope wrapper UI + `--play` headless instant-launch flag + hardware-tailored recommendations.
     - Self-updater (`git ls-remote` / GitHub Releases) + sanitized diagnostic/crash report + Wave 2/3 & post-processing UI controls + full **RadeonVI** branding.
     - Local packaging without GitHub Actions: portable **`RadeonVI-Launcher-x86_64.AppImage`** built locally via `/usr/bin/appimagetool` (already installed) + optional local Flatpak bundle script, uploaded directly via `gh release create`.

## Rules

- Push only to the `andbal23` remote (`git@github.com:Andbal23/RadeonVI.git`); `origin` push is disabled on purpose. No upstream PR without asking.
- Commit author must stay `Andbal23 <91387090+Andbal23@users.noreply.github.com>`; no personal paths, emails, or local folder names in tracked files.
- **No GitHub Actions**: do not create or trigger `.github/workflows` runs; build & release artifacts locally (`appimagetool`, `gh release`).
- Never run builds or heavy work during a benchmark; always warn the user before one.
- Talk to the user in Hungarian.
