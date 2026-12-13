# Ultrawide and AMD testing

## Playing

Choose a resolution on **Play** or run `./scripts/run-linux.sh --resolution 3440x1440 --sdr`.
The wide sizes are 2560×1080, 3440×1440, 3840×1600, 5120×2160, 3840×1080 and 5120×1440.
Use `--resolution auto` to try the hardware tier default without overwriting a saved size.
The explicit wide and 16:10 modes start the built-in resolution, camera and UI patches.
These modes ignore `uw-options.ini`. Restart after changing resolution.

Try FSR Quality first. The launchers pair it with sharpening 0.2 and `LARP_MIP_BIAS=auto-soft`.
Check fine foliage and distant fences in motion. If they shimmer, switch mip bias off.
Balanced and Performance reduce render scale. Leave frame generation off when comparing base FPS.
Enable **Direct buffer writes** only for a comparison on a Resizable BAR system.
`LARP_OBJECT_DIRECT=1` is separate from the existing `LARP_HEAP_DIRECT` default.

## Changes reviewed on 2026-12-13

| Source | Relevant difference | Decision for this fork |
| --- | --- | --- |
| [VODKA 0.7.0](https://github.com/skuza-oss/vodka/commit/ad61e45734ef790fe2de3f16e425eb566e48fc2d) | VI-Ultrawide integration and allocation fixes | Ported the size and UI handling, including pause map scaling and tile padding. Kept the local separate 4K HUD option and Linux AMD shader paths. The base is still 0.6.3. |
| [VIctory-xmem](https://github.com/lobomfz/VIctory-xmem/tree/508e6954dbc1f46649936d6616ea09ac901de05e) | Setup checks and graphics choices next to launch controls | Applied this layout to the English Linux launchers. Show display settings, estimated FSR dimensions and readiness before starting. |
| [larp-amd](https://github.com/iceboerg00/larp-amd/tree/3b762b79156dc5cef91aef785ef18b902bef998b) | Detects stalled compilation | Added a 180-second inactivity timer to startup and render-phase waits. Every completion resets it. Pending work stays queued. |
| [Freaky LARP](https://gitlab.com/freaky-larp-group/freaky-larp/-/tree/1d40a7e0197b6ce044f0da4da103d40dd196bf24) | Direct writes into mapped GPU memory | Its resource ownership and barriers differ. Exposed and measured this fork's existing guarded object path. Busy buffers retain queued copies. |
| [MiniXS](https://github.com/Androtim/MiniXS/tree/8a58d63b2cd66435ad793b5ccfa008dedda8e1a0) | Reuses CPU scratch per texture slice and budgets streaming separately | Reused the slice list, borrowed whole layouts and packed only CPU upload footprints. The separate pager budget cannot be applied directly to the overall video memory budget here. |

## Local runs

Ryzen 7 5700X, Radeon RX 6800 XT 16 GB with ReBAR, 32 GB RAM, RADV 26.3.1,
GE-Proton 11-17 and a local vkd3d-proton build based on 71cae09.
The Series X 1.0.2.1 title ran on a headless Mutter Wayland monitor at 120 Hz in SDR.
Ray tracing was active. FSR 3.1.6 Quality used 2288×960 at 3440×1440 and 3408×960 at 5120×1440.
The cap was 60 FPS with frame generation off. Runs used a separate prefix, copied saves and warm caches.

| Build and output | Object writes | Sharpening / bias | Static FPS | Turning FPS | Turning p99 (ms) |
| --- | --- | --- | ---: | ---: | ---: |
| A · 3440×1440 | Off | 0.6 / off | 33.84 | 32.10 | 54.77 |
| A · 3440×1440 | On | 0.6 / off | 34.62 | 35.20 | 45.53 |
| A · 3440×1440 | Off | 0.2 / auto-soft | 33.82 | 33.43 | 44.30 |
| A · 5120×1440 | Off | 0.2 / off | 30.38 | 29.83 | 57.43 |
| B · 3440×1440 | Off | 0.6 / off | 35.06 | 35.63 | 50.83 |
| B · 3440×1440 | On | 0.6 / off | 35.16 | 31.57 | 57.40 |

A and B are local release builds based on `befaa0e6ab2f` with the ultrawide changes.
B also contains the texture slice optimization. Both have 109 DXIL files per heap size.
The test used the same saved scene and input script. Each session was stopped by timeout
after 110 seconds. A camera turn was requested from seconds 80 to 100. Two on-demand
captures were requested around seconds 68 and 92. Captures can affect pacing.

The values are arithmetic means of the engine's roughly five-second reports ending in
[55, 80) seconds (five windows) or [85, 100) seconds (three windows) from the build log line.
The p99 column averages the reported window percentiles. Whole-run percentiles and 1% lows
would require individual frame data. The six runs logged zero critical errors and zero
untranslated shaders in `scripts/verify-log.sh`.

Turning performance with direct object writes improved in A and regressed in B.
Leave the switch off by default. These short sequential runs cannot isolate the effect of
the CPU texture changes, rank the forks or establish the best sharpening setting.
Only two wide outputs were tested in-game. The other sizes have automated coverage.
HDR, frame generation, Series S, long sessions and physical monitor behavior remain unverified
in this experiment.

## Rechecking

Use `scripts/run-linux.sh --check --resolution 3440x1440` to check the selected driver
and paths. For a longer local test with MangoHud and the usual uinput setup, run

```sh
python3 scripts/auto-bench.py --resolution 3440x1440 --sdr --mode quality --fg off --frames
```

Check `health.output_size` against the requested output and `health.max_render` for the
upscaler context. The PortWatch evidence mode retains its separate 4K HDR10 requirements.

## RadeonVI 0.6.4 release changes after the above runs

This release also adapts the following fixes from the linked VODKA 0.7.0 tree.

- Four adaptive shadow shaders reuse the allocation mask computed before branching. Seven ray tracing shaders clamp negative ray starts to zero and keep invalid intervals out of the query. The RadeonVI descriptor limits and shared ray queries are preserved.
- Tiled textures with incompatible overlapping HDR formats get distinct storage. Packed geometry sizing now checks block records beyond the old 4096-record limit.
- Descriptor reuse clears old per-frame views and consults the retained host resource when a title object is gone. Allocation can find a free run spanning the search cursor.
- Streaming uploads take the newest fully covering write directly, preserve chronological order for partial overlaps and wake waiting submitters on completion of the last writer.
- Reflection quality changes take effect on restart. A separate compute queue remains enabled on RDNA 2, consistent with the RX 6000 shadow fix in larp-amd 4.7.3.

The table describes the earlier A and B builds. It cannot establish the performance impact of these additional changes.
