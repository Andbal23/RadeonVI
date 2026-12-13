# RadeonVI 0.7.3 on an RX 6800 XT

The short tests below check the render path and the cost of filtering. They cover one scene on one machine. The default still respects each sampler's original filtering level.

## Configuration

- Ryzen 7 5700X, 32 GB RAM, RX 6800 XT 16 GB with ReBAR, Mesa RADV 26.3.2 and GE-Proton11-17.
- A private Mutter Wayland display at 3440×1440, 120 Hz, SDR. FSR 3.1.6 Quality rendered at 2288×960. Hardware ray tracing was enabled. Frame generation, depth of field, heat haze and motion blur were disabled. The limit was 60 FPS, sharpening 0.2 and mip bias `auto-soft`.
- One warm run per configuration, using copies of the same save and scripted controller input. The right stick moved at 68 seconds and returned to neutral at 85 seconds. Character movement and loading times can vary. A full-resolution capture followed the timed section, before a controlled stop at 96 seconds.
- Mean FPS uses the frame count divided by the summed duration of complete engine Present batches inside each time window. The stationary window covers about 15 seconds of samples, the camera turn about 10 seconds. These windows start relative to the engine build log line. They exclude loading and the transition between scenes.
- The 1% low is the reciprocal of the average duration of the slowest 1% of recorded frames. At this sample size it depends on only a few frames. Version 0.7.2 reports batch summaries only, so its lows are unavailable.

## Results

| Engine | Minimum AF | Submit ahead | Stationary FPS | Turn FPS | Turn 1% low | Turn frames over 50 ms |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| 0.7.2 | Original | Off | 34.96 | 31.04 | — | — |
| 0.7.3 | Original | Off | 34.94 | 31.49 | 19.74 | 2 |
| 0.7.3 | 16× | Off | 35.12 | 30.78 | 16.74 | 8 |
| 0.7.3 | 16× | On | 34.75 | 31.43 | 15.14 | 1 |

With 16× filtering the submission thread reduced the number of frames above 50 ms in this turn, but the slowest few frames took longer on average. Leave submit ahead off for now. An earlier attempt ended before the turn and was excluded.

The 0.7.3 log confirmed a dynamic sampler changed from 1× to 16×. The captures showed the same ultrawide framing, but the scenes were not pixel-identical. They cannot establish a visual quality ranking. Average FPS at the original settings was close to 0.7.2. Repeat each option several times in a longer scene before deciding on a default.

The default 0.7.3 run averaged about 89% GPU activity and 169 W while stationary, then 85% and 161 W during the turn. These are device-wide readings sampled by `amdgpu_top --no-pc -J -s 500` over approximately 15 seconds per phase. They can include other desktop clients.

## Balanced trial

A separate run used FSR Balanced (2000×832), sharpening 0.4, 8× minimum filtering and the normal submission path. Stationary FPS rose to 35.85, but turning averaged 30.81 FPS with a 16.72 FPS 1% low and seven frames over 50 ms. Several settings changed together. This does not isolate the cost of 8× filtering. For this scene, start with Quality and original filtering to keep the higher internal resolution.

## Reproducing the analysis

Use the repository checkout for the analysis script. Set `LARP_LOG=info` and `LARP_LOG_PRESENT_US=1` on 0.7.3. Use `--aniso off` or `--aniso 16` to change filtering. To test the separate submission thread, set `LARP_SUBMIT_AHEAD=1` and check for the activation message. Keep all other arguments and the camera path fixed.

```sh
python3 scripts/present_stats.py game.log --start 50 --end 68
python3 scripts/present_stats.py game.log --start 69 --end 85.5
bash scripts/verify-log.sh game.log
```

MangoHud did not write a CSV on this display. The engine reports CPU-side intervals at Present return. They do not measure display scanout. Both versions triggered the verifier's DXGI `Unknown interface query` check during startup. The measured runs entered the scene with no untranslated shaders or missing quad masks. The verifier still reports failure. These logs are unsuitable for PortWatch submission.

## Handoff

- Before another benchmark, create a private prefix from the resolved source directory. Verify that the resolved destination lies inside the temporary test directory. A copied prefix symlink can point back to a live installation. The launch script synchronizes graphics DLLs on startup.
- Check which component makes the startup DXGI query. Keep the existing verifier active. Repeat with a working external frame logger on a physical display.
- Compare 8× and original filtering at the same Quality setting with multiple runs in alternating order. Check camera motion and static surface detail at matching positions before changing defaults.
