<p align="center">
  <img src=".github/assets/banner.svg" alt="RadeonVI — Linux + AMD RDNA 2 / RDNA 3 Engine" width="100%">
</p>

<div align="center">

![Platform](https://img.shields.io/badge/Platform-Linux%20(Wayland%20%7C%20X11)-blue?logo=linux&logoColor=white)
![GPU](https://img.shields.io/badge/GPU-AMD%20RDNA%202%20%7C%20RDNA%203-ED1C24?logo=amd&logoColor=white)
![Driver](https://img.shields.io/badge/Driver-Mesa%20RADV%20%2B%20GE--Proton-ff6b35)
![License](https://img.shields.io/github/license/Andbal23/RadeonVI)
[![Stars](https://img.shields.io/github/stars/Andbal23/RadeonVI?style=social)](https://github.com/Andbal23/RadeonVI/stargazers)
![Views](https://komarev.com/ghpvc/?username=Andbal23&repo=RadeonVI&label=Views&color=ec4899)

**[🐧 Linux + AMD Architecture & Tuning](README-LINUX-AMD.md)** · **[☕ Buy Me a Coffee](https://www.buymeacoffee.com/andbal)** · **[❤️ Ko-fi](https://ko-fi.com/andbal)**

</div>

---

**RadeonVI** (`vodka-linux-amd`) is a Linux-first, AMD Radeon (RDNA 2 / RDNA 3) Xbox Series compatibility and performance engine forked from [`skuza-oss/vodka`](https://github.com/skuza-oss/vodka) (`v0.6.3`, originally derived from `larp` / `VIctory`).

Where upstream compatibility layers focus exclusively on Windows + NVIDIA hardware, **RadeonVI** is engineered from the shader compiler up for **Mesa RADV (ACO)**, **GE-Proton + ntsync**, **Resizable BAR**, and **Native Wayland 10-bit HDR10** — targeting **Xbox Series X visual parity**, zero shader drops, rock-solid frame pacing (`1%` / `0.1%` lows), and native desktop tooling on Linux.

> **Legal & Asset Notice:** This repository contains **zero** copyrighted game executables, assets, saves, shader caches, or proprietary SDK binaries. Supply your own legally obtained Xbox Series title copy. Replacement HLSL shaders are written from scratch or adapted from the layer's own translation pipeline under GPLv3.

---

## Why RadeonVI Exists

| Subsystem | Upstream Windows Layers | **RadeonVI** (Linux + AMD RADV) |
| :--- | :--- | :--- |
| **Build & Shader Pipeline** | Windows MSVC host; 1M heap; skips graphics shader replacements on non-NVIDIA | **Native Linux cross-build** + dual `1M` / `2M` (`heap-2097152`) DXIL packs via Linux `dxc` (**104 active AMD shaders**) |
| **RDNA 2 / 3 Shader Lowering** | Stock `min/max/med3/fract` + legacy NVIDIA assumptions | **`host_amd` RDNA lowering** + `FAST_F16` (`v_cvt_pkrtz_f16_f32`) + **`[WaveSize(64)]` / partial-wave FP16 `half_sum`** -> **0 dropped dispatches** |
| **Ray Tracing (RADV ACO)** | Multiple `RayQuery` objects per shader allocate separate 1 KB LDS stacks on RADV | **Unified single-`RayQuery` lowering** (2x wave occupancy & -50% VGPRs in RADV ACO) + scoped UAV barriers + pooled PostBuild scratch |
| **G-Buffer Foliage & Character Faces** | Disabled graphics replacements or full-draw alpha artifacts | **Exact quad-sample mask variant translation** + AMD foliage shaders unlocked at **100% 4K visual parity** + safe translated face/hair |
| **Memory & PCIe Transfers** | GTT staging copies over `copy_queue` + `VirtualQuery` NVIDIA DXCache stalls | **Stripe-guarded ReBAR `GPU_UPLOAD` FedHeap** (upstream `LARP_HEAP_DIRECT`, on by default in `run-linux.sh`), inline graphics-prelude small uploads, `LARP_ALIAS_SHARE=1`, aggressive VRAM trim |
| **Display, Capture & FSR** | SDR XWayland fallback + blocking synchronous screenshot dumps | **Native Wayland HDR10 (`1499 nits`, `G2084_NONE_P2020`)**, async PQ-to-sRGB LUT PNG capture, **FSR 3.1.6** startup mip-bias (`-0.585` / `-0.788`) & FG disocclusion fix |
| **Desktop Experience** | PowerShell scripts + Edge WebView2 Windows launcher | **Native GTK4 + Libadwaita Launcher**, `.desktop` integration, MangoHud `--hud`, **PortWatch Labs** sanitized bundle exporter, hands-free `/dev/uinput` 360° A/B harness |

---

## Quick Start (Linux)

### 1. Prerequisites
- **GPU:** AMD Radeon RX 6000 / 7000 series (RDNA 2 / RDNA 3, 16 GB VRAM recommended for 4K) with **Resizable BAR (Smart Access Memory)** enabled in BIOS and up-to-date **Mesa RADV** (`vulkan-radeon`).
- **Proton:** **GE-Proton 11+** (provides `ntsync`, `winewayland.drv`, and `VkLayer_GE_hdr_colorspace` for native HDR10).
- **Build Toolchain:** `rustup` (`x86_64-pc-windows-msvc` target), `clang`, `lld`, `llvm`, Linux `dxc`, and an MSVC/Windows SDK sysroot (`MSVC_SDK`).
- **GUI Launcher:** Python 3 with `python-gobject`, `gtk4`, and `libadwaita`.

### 2. Build Binary & 1M / 2M Replacement Shaders
```bash
./scripts/build-linux.sh
```
This compiles `vodka.exe` (`-C target-cpu=x86-64-v3`) and builds both `1M` and `2M` (`-DLARP_VIEW_HEAP_SIZE=2097152u -DLARP_RDNA_WAVE64=1`) replacement DXIL packs in `target/`.

### 3. Configure Paths (`linux.env`)
Create an untracked `linux.env` in the repository root (or configure paths graphically inside the Launcher's **Paths & Build** tab):
```bash
GAME_DIR="/path/to/your/game"
PROTON_DIR="/path/to/GE-Proton11-17-x86_64"
VODKA_RUNTIME_DIR="/path/to/vodka-runtime"   # fsr/, xess/, SDL3.dll
```

### 4. Launch Game or GTK4 Desktop UI
```bash
# Launch 4K HDR10 directly via CLI (Wayland native HDR10 + RADV + FSR)
./scripts/run-linux.sh --4k --hdr

# Launch 4K HDR10 with MangoHud telemetry overlay (FPS, 1%/0.1% lows, VRAM)
./scripts/run-linux.sh --4k --hdr --hud

# Launch the native GTK4 + Libadwaita Desktop Launcher
python3 launcher/vodka_launcher.py

# Install application menu desktop entry
./scripts/install-desktop.sh
```

> **One-time Linux OS tip (better 1% / 0.1% lows):** Ensure `lib32-gamemode` is installed and your user is in the `gamemode` group (`sudo pacman -S --needed lib32-gamemode && sudo usermod -aG gamemode "$USER"`) so `gamemoded` can raise CPU frequency scaling from `powersave` to `performance` under Wine.

---

## Automated Benchmarking & PortWatch Verification

RadeonVI includes a reproducible, hands-free `/dev/uinput` Xbox 360 virtual controller harness (`scripts/auto-bench.py`) and multi-run A/B statistical comparator (`scripts/ab-bench.py`):

```bash
# Single PortWatch RT verification run (4K, HDR10, FSR Quality, HW-RT, FG off)
python3 scripts/auto-bench.py --preset portwatch-rt --hdr

# Multi-run A/B experiment (does not pollute lab_runs.json)
VODKA_LAB_RECORD=0 python3 scripts/ab-bench.py run --label test --runs 3 --preset portwatch-rt
python3 scripts/ab-bench.py compare base test

# Check log health (0 critical errors, HDR10 swapchain, active mip-bias, 0 untranslated shaders)
./scripts/verify-log.sh /tmp/vodka_amd_play.log
```

### Verified Linux + AMD Baseline (`RX 6800 XT 16 GB`, `Ryzen 7 5700X`, `4K HDR10`, `GE-Proton 11`)
Detailed per-preset numbers live in [README-LINUX-AMD.md](README-LINUX-AMD.md). Highlights from earlier verified runs on this tree:

| Configuration | Output | Static Avg | 360° Spin Avg | Critical Errors | Untranslated Shaders |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **PortWatch Lab RT** (`4K`, FSR Quality, HW-RT, FG Off) | **HDR10** | **35.4 FPS** (max 44.8) | **30.0 FPS** | **0** | **0** |
| **4K HDR10 FSR Balanced** (`FG Off`) | **HDR10** | **35.4 FPS** | **34.9 FPS** | **0** | **0** |
| **4K HDR10 FSR Balanced + FG 2x** (`FSR 3.1.6`) | **HDR10** | **~73.5 eff.** (`36.8 base`) | **~60.0 eff.** (`30.0 base`) | **0** | **0** |

**Wave 2 A/B result.** Three `portwatch-rt` runs on the RX 6800 XT averaged **38.29 FPS**, up **6.3%** from the `base-pw` average of **36.02 FPS**. All three reached the world with HDR10 active, frame generation off and zero critical errors. [Test method and frame pacing](README-LINUX-AMD.md#wave-2-ab-benchmark)

For in-depth architecture notes, troubleshooting, and tuning flags, see **[README-LINUX-AMD.md](README-LINUX-AMD.md)**.

---

## Support the Project

<div align="center">

[![Buy Me A Coffee](https://img.shields.io/badge/Buy%20Me%20A%20Coffee-Donate-yellow?style=for-the-badge&logo=buy-me-a-coffee)](https://www.buymeacoffee.com/andbal)
[![Ko-fi](https://img.shields.io/badge/Ko--fi-Support-red?style=for-the-badge&logo=ko-fi)](https://ko-fi.com/andbal)

</div>

---

## License & Credits

RadeonVI ([`Andbal23/RadeonVI`](https://github.com/Andbal23/RadeonVI)) is licensed under **GNU General Public License v3.0 or later (`GPL-3.0-or-later`)**. See [LICENSE](LICENSE) and [GPLv3 §6](https://www.gnu.org/licenses/gpl-3.0.html#section6).

- **GPLv3 §5(a) modification notice:** Modified in 2026 from upstream [`skuza-oss/vodka`](https://github.com/skuza-oss/vodka) (`v0.6.3`) with Linux cross-compilation, dual `1M`/`2M` AMD replacement shaders, RDNA 2 native lowering & `FAST_F16`, unified single-`RayQuery` RADV optimizations, ReBAR `GPU_UPLOAD` FedHeap enabled by default through upstream's stripe-guarded `LARP_HEAP_DIRECT`, async LUT HDR10 capture, Wayland HDR10 integration, native GTK4 + Libadwaita launcher, and automated A/B verification tools.
- **GPLv3 §6 corresponding source:** Binary releases are always accompanied by the complete corresponding source code, build scripts, and replacement HLSL files in this repository.

### Upstream & Community Acknowledgements
- **[VODKA (`skuza-oss/vodka`)](https://github.com/skuza-oss/vodka)** — Direct upstream base compatibility layer, replacement HLSL foundation, `sendprep`, `heapfeed`, `warm-manifest-v1.bin`, `F10` overlay, and upscaler/FG framework.
- **[VIctory-xmem (`lobomfz/VIctory-xmem`)](https://github.com/lobomfz/VIctory-xmem)** — RDNA native float lowering, RADV driver insights (`radv_disable_dcc_stores`, `memory_allocator_skip_image_heap_clear`), and HWRT/memory architecture inspiration.
- **[LarpCity (`larpcity/larp`)](https://github.com/larpcity/larp)** & **[`iceboerg00/larp-amd`](https://github.com/iceboerg00/larp-amd)** — 2M descriptor heap layout (`heap-2097152`), Linux Proton/RADV research, and FSR override conventions.
- **Broader ecosystem:** **[VIctory](https://github.com/Marvisak/VIctory)** (Marvisak), **[XCL](https://github.com/ivall/xcl)** (ivall), **[CNF-larp-GTA-6](https://github.com/roystonfernz21/CNF-larp-GTA-6)**, **[Community Enhanced larp](https://github.com/gamingwithhomie/larp)**, **Darner**, **OceanDrive**, **GIMZZY**, **[VI-Ultrawide](https://github.com/outcome/VI-Ultrawide)** (outcome), **DropItLikeItsHot**, **MiniXS**, and **Boxon**.
