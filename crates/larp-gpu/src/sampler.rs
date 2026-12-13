//! Samplers as the host describes them, from the console's sampler
//! description (`CreateSamplerX`), which names the hardware's sampler
//! fields. (Immediate samplers in shader code come decoded with the
//! translation.)
//!
//! The layer's own texture LOD bias policy (`LARP_MIP_BIAS`) is applied on
//! top of what is decoded here, in `crate::mip_bias`.

use std::sync::OnceLock;

use windows::Win32::Graphics::Direct3D12::*;

/// `LARP_TITLE_LEVEL_BIAS`: `0` or `off` drops the console description's
/// secondary LOD bias (word 12), the title's upscaler bias, as before it was
/// read. On by default.
pub(crate) const SECONDARY_SWITCH: &str = "LARP_TITLE_LEVEL_BIAS";

/// Whether the secondary LOD bias of the console's descriptions is used.
pub(crate) fn secondary_on() -> bool {
    static ON: OnceLock<bool> = OnceLock::new();
    *ON.get_or_init(|| {
        !std::env::var(SECONDARY_SWITCH)
            .is_ok_and(|v| matches!(v.trim().to_ascii_lowercase().as_str(), "0" | "off" | "false"))
    })
}

/// Optional floor for already anisotropic texture samplers. Leave static
/// samplers, shadow comparisons and non-mipmapped effects as authored.
fn aniso_floor(value: &str) -> u32 {
    match value.trim() {
        "2" => 2,
        "4" => 4,
        "8" => 8,
        "16" => 16,
        _ => 0,
    }
}

fn raise_anisotropy(mut desc: D3D12_SAMPLER_DESC, floor: u32) -> D3D12_SAMPLER_DESC {
    if desc.Filter == D3D12_FILTER_ANISOTROPIC
        && desc.ComparisonFunc == D3D12_COMPARISON_FUNC_NEVER
        && desc.MinLOD < desc.MaxLOD
        && desc.MaxAnisotropy < floor
    {
        desc.MaxAnisotropy = floor;
    }
    desc
}

pub(crate) fn texture_filter(desc: D3D12_SAMPLER_DESC) -> D3D12_SAMPLER_DESC {
    static FLOOR: OnceLock<u32> = OnceLock::new();
    let floor = *FLOOR.get_or_init(|| std::env::var("LARP_ANISO_MIN").map_or(0, |v| aniso_floor(&v)));
    if floor == 0 {
        return desc;
    }
    let out = raise_anisotropy(desc, floor);
    if out.MaxAnisotropy != desc.MaxAnisotropy {
        static FIRST: std::sync::Once = std::sync::Once::new();
        FIRST.call_once(|| tracing::info!("LARP_ANISO_MIN: first eligible sampler raised from {}x to {floor}x", desc.MaxAnisotropy));
    }
    out
}

/// The fields both forms share.
#[derive(Debug, Clone, Copy, PartialEq)]
struct Fields {
    /// Point 0, bilinear 1, anisotropic point 2, anisotropic bilinear 3.
    mag: u32,
    min: u32,
    /// None 0, point 1, linear 2.
    mip: u32,
    /// Plain 0, minimum 1, maximum 2.
    mode: u32,
    /// Host address modes.
    address: [u32; 3],
    anisotropy: u32,
    /// Host comparison function.
    compare: u32,
    min_lod: f32,
    max_lod: f32,
    bias: f32,
    border: [f32; 4],
}

impl Fields {
    fn host(&self) -> D3D12_SAMPLER_DESC {
        let linear = |f: u32| u32::from(f == 1 || f == 3);
        let aniso = self.mag >= 2 || self.min >= 2;
        // The console compares when the instruction says so, with the
        // sampler's function; the host needs a comparison sampler for that.
        // A sampler given a real test (less ... greater-or-equal) is one;
        // never, always and none are plain samplers.
        const LESS: u32 = 2;
        const GREATER_EQUAL: u32 = 7;
        let compares = (LESS..=GREATER_EQUAL).contains(&self.compare);
        let reduction = match self.mode {
            1 => 2,
            2 => 3,
            _ => u32::from(compares),
        };
        let filter = if aniso {
            0x55
        } else {
            linear(self.min) << 4 | linear(self.mag) << 2 | u32::from(self.mip == 2)
        };
        D3D12_SAMPLER_DESC {
            Filter: D3D12_FILTER((reduction << 7 | filter) as i32),
            AddressU: D3D12_TEXTURE_ADDRESS_MODE(self.address[0] as i32),
            AddressV: D3D12_TEXTURE_ADDRESS_MODE(self.address[1] as i32),
            AddressW: D3D12_TEXTURE_ADDRESS_MODE(self.address[2] as i32),
            MipLODBias: self.bias,
            MaxAnisotropy: if aniso {
                self.anisotropy.clamp(1, 16)
            } else {
                1
            },
            ComparisonFunc: D3D12_COMPARISON_FUNC(self.compare.max(1) as i32),
            BorderColor: self.border,
            MinLOD: self.min_lod,
            // Without a mip filter the console samples mip 0 only.
            MaxLOD: if self.mip == 0 {
                self.min_lod
            } else {
                self.max_lod
            },
        }
    }
}

/// `LOD_BIAS_SEC`'s range: six bits, four of them fraction.
const SECONDARY: (f32, f32) = (-2.0, 31.0 / 16.0);

/// A bias word as a number: one that is no number is no bias.
fn number(v: f32) -> f32 {
    if v.is_finite() { v } else { 0.0 }
}

/// The secondary LOD bias (word 12) the console's sampler would apply: held
/// to the hardware field's range, 0 when the word is no number or when
/// [`SECONDARY_SWITCH`] turns it off.
///
/// This is where the title puts the bias of its upscaler. When that bias
/// changes (`log2` of the render size over the output's, less one: -1.585
/// at FSR Quality's two thirds, -2 at half), the title makes again the
/// samplers it marks for the bias, with the value in this word and nothing
/// in word 11.
pub(crate) fn secondary_bias(words: &[u32; 27]) -> f32 {
    if secondary_on() { number(f32::from_bits(words[12])).clamp(SECONDARY.0, SECONDARY.1) } else { 0.0 }
}

/// The host's level bias for the console description's two, its LOD bias
/// (word 11) and its secondary LOD bias (word 12, already held to its
/// field's range by [`secondary_bias`]): their sum, within what the host
/// takes.
///
/// The console's sampler has both: `LOD_BIAS` (bits 0-13 of word 2, signed
/// 5.8) and `LOD_BIAS_SEC` (bits 14-19, signed 1.4), each added to the
/// computed level.
fn level_bias(first: f32, second: f32) -> f32 {
    (number(first) + number(second).clamp(SECONDARY.0, SECONDARY.1))
        .clamp(D3D12_MIP_LOD_BIAS_MIN, D3D12_MIP_LOD_BIAS_MAX)
}

/// The console's sampler description (27 words): flags, magnification,
/// minification, mip and depth filters, filter mode, three address modes,
/// minimum and maximum LOD, LOD bias, secondary bias, anisotropy, its bias
/// and threshold, comparison, border color, then tuning words.
pub(crate) fn console(words: &[u32; 27]) -> D3D12_SAMPLER_DESC {
    let f = |i: usize| f32::from_bits(words[i]);
    let desc = Fields {
        mag: words[1],
        min: words[2],
        mip: words[3],
        mode: words[5],
        address: [words[6], words[7], words[8]],
        min_lod: f(9),
        max_lod: f(10),
        bias: if secondary_on() { level_bias(f(11), f(12)) } else { f(11) },
        anisotropy: words[13],
        compare: words[16],
        border: [f(17), f(18), f(19), f(20)],
    }
    .host();
    if diag::on() {
        diag::add(words, desc.MaxAnisotropy);
    }
    desc
}

/// `LARP_SAMPLER_DIAG=1`: one INFO line with a histogram of the console
/// descriptions' anisotropy word (word 13), split by whether the
/// description's filters are anisotropic, with the `MaxAnisotropy` the host
/// sampler was given for each value. It is there to confirm how the title
/// encodes the field (a ratio 1..16, or the hardware's `ANISO_RATIO` 0..4
/// for 1x..16x) before the decode is changed; nothing about the samplers
/// changes. Logged once, after [`diag::SAMPLERS`] descriptions or the first
/// description made [`diag::AFTER`] after the first.
mod diag {
    use std::collections::BTreeMap;
    use std::sync::atomic::{AtomicBool, Ordering::Relaxed};
    use std::sync::{Mutex, OnceLock};
    use std::time::{Duration, Instant};

    /// Descriptions counted before the line is logged.
    pub(super) const SAMPLERS: u64 = 1024;
    /// Or the time after the first description (the title makes its world
    /// samplers again once the upscaler's bias is known).
    pub(super) const AFTER: Duration = Duration::from_secs(120);

    /// Whether the switch is on.
    pub(super) fn on() -> bool {
        static ON: OnceLock<bool> = OnceLock::new();
        *ON.get_or_init(|| std::env::var("LARP_SAMPLER_DIAG").is_ok_and(|v| !v.is_empty() && v.trim() != "0"))
            && !DONE.load(Relaxed)
    }

    /// Set once the line is logged: the counting stops.
    static DONE: AtomicBool = AtomicBool::new(false);

    #[derive(Default)]
    pub(super) struct Histogram {
        first: Option<Instant>,
        total: u64,
        /// Word 13 -> (descriptions, the host's MaxAnisotropy for it), for
        /// anisotropic filters ([0]) and the others ([1]).
        words: [BTreeMap<u32, (u64, u32)>; 2],
        /// Anisotropic descriptions' words 14 and 15 (the anisotropy's bias
        /// and threshold), the first few kinds.
        tuning: BTreeMap<(u32, u32), u64>,
    }

    impl Histogram {
        pub(super) fn add(&mut self, words: &[u32; 27], host: u32) {
            self.total += 1;
            let aniso = words[1] >= 2 || words[2] >= 2;
            let entry = self.words[usize::from(!aniso)].entry(words[13]).or_insert((0, host));
            entry.0 += 1;
            if aniso && (self.tuning.len() < 16 || self.tuning.contains_key(&(words[14], words[15]))) {
                *self.tuning.entry((words[14], words[15])).or_default() += 1;
            }
        }

        pub(super) fn line(&self) -> String {
            let list = |m: &BTreeMap<u32, (u64, u32)>| {
                if m.is_empty() {
                    return "none".to_string();
                }
                m.iter().map(|(w, (n, host))| format!("{w}: {n} (host {host}x)")).collect::<Vec<_>>().join(", ")
            };
            let tuning = self
                .tuning
                .iter()
                .map(|((bias, threshold), n)| format!("{bias:#x}/{threshold:#x}: {n}"))
                .collect::<Vec<_>>()
                .join(", ");
            format!(
                "LARP_SAMPLER_DIAG: {} console samplers; anisotropy word (13) by value, anisotropic filters: {}; other filters: {}; anisotropic words 14/15: {}",
                self.total,
                list(&self.words[0]),
                list(&self.words[1]),
                if tuning.is_empty() { "none".to_string() } else { tuning }
            )
        }
    }

    pub(super) fn add(words: &[u32; 27], host: u32) {
        static HISTOGRAM: OnceLock<Mutex<Histogram>> = OnceLock::new();
        let mut h = HISTOGRAM.get_or_init(Mutex::default).lock().unwrap_or_else(|e| e.into_inner());
        if DONE.load(Relaxed) {
            return;
        }
        let first = *h.first.get_or_insert_with(Instant::now);
        h.add(words, host);
        if h.total >= SAMPLERS || first.elapsed() >= AFTER {
            DONE.store(true, Relaxed);
            tracing::info!("{}", h.line());
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn anisotropy_floor_is_opt_in_and_never_weakens_a_sampler() {
        for v in ["", "off", "-1", "3", "17", "32", "invalid"] {
            assert_eq!(aniso_floor(v), 0);
        }
        for v in [2, 4, 8, 16] {
            assert_eq!(aniso_floor(&v.to_string()), v);
        }
        let base = D3D12_SAMPLER_DESC {
            Filter: D3D12_FILTER_ANISOTROPIC,
            ComparisonFunc: D3D12_COMPARISON_FUNC_NEVER,
            MaxAnisotropy: 4,
            MipLODBias: -0.75,
            MaxLOD: 12.0,
            ..Default::default()
        };
        for floor in [0, 2, 4, 8, 16] {
            let out = raise_anisotropy(base, floor);
            assert_eq!(out.MaxAnisotropy, floor.max(4));
            assert_eq!(out.MipLODBias, base.MipLODBias);
        }
        for desc in [
            D3D12_SAMPLER_DESC { Filter: D3D12_FILTER_MIN_MAG_MIP_LINEAR, ..base },
            D3D12_SAMPLER_DESC { Filter: D3D12_FILTER_COMPARISON_ANISOTROPIC, ..base },
            D3D12_SAMPLER_DESC { Filter: D3D12_FILTER_MINIMUM_ANISOTROPIC, ..base },
            D3D12_SAMPLER_DESC { Filter: D3D12_FILTER_MAXIMUM_ANISOTROPIC, ..base },
            D3D12_SAMPLER_DESC { ComparisonFunc: D3D12_COMPARISON_FUNC_LESS, ..base },
            D3D12_SAMPLER_DESC { MaxLOD: 0.0, ..base },
        ] {
            assert_eq!(raise_anisotropy(desc, 16).MaxAnisotropy, 4);
        }
    }

    /// A console description with these two bias words and nothing else.
    fn described(first: f32, second: f32) -> [u32; 27] {
        let mut words = [0u32; 27];
        words[11] = first.to_bits();
        words[12] = second.to_bits();
        words
    }

    #[test]
    fn the_secondary_bias_reaches_the_host_sampler() {
        if !secondary_on() {
            return; // the environment turns it off
        }
        // As the title writes its upscaler's bias: the second word alone.
        assert_eq!(console(&described(0.0, -2.0)).MipLODBias, -2.0);
        assert_eq!(console(&described(0.0, -1.585)).MipLODBias, -1.585);
        assert_eq!(secondary_bias(&described(0.0, -1.585)), -1.585);
        // A description with none has none.
        assert_eq!(console(&described(0.0, 0.0)).MipLODBias, 0.0);
        assert_eq!(secondary_bias(&described(0.5, 0.0)), 0.0);
        // The first alone, as before, and the two together.
        assert_eq!(console(&described(0.5, 0.0)).MipLODBias, 0.5);
        assert_eq!(console(&described(0.5, -1.5)).MipLODBias, -1.0);
    }

    #[test]
    fn a_bias_stays_within_what_the_hardware_and_the_host_take() {
        // The second stops at its field's ends.
        assert_eq!(level_bias(0.0, -2.585), -2.0);
        assert_eq!(level_bias(0.0, 3.0), 1.9375);
        // The sum stops at the host's.
        assert_eq!(level_bias(-15.0, -2.0), -16.0);
        assert_eq!(level_bias(15.0, 1.0), 15.99);
        // A word that is no number is none.
        assert_eq!(level_bias(f32::NAN, -2.0), -2.0);
        assert_eq!(level_bias(0.5, f32::INFINITY), 0.5);
        if secondary_on() {
            assert_eq!(secondary_bias(&described(0.0, f32::NAN)), 0.0);
            assert_eq!(secondary_bias(&described(0.0, -2.585)), -2.0);
        }
    }

    #[test]
    fn the_anisotropy_histogram_counts_words_by_filter() {
        let mut h = diag::Histogram::default();
        let mut aniso = [0u32; 27];
        (aniso[1], aniso[2], aniso[13], aniso[14], aniso[15]) = (3, 3, 4, 0x10, 0x20);
        h.add(&aniso, 4);
        h.add(&aniso, 4);
        aniso[13] = 16;
        h.add(&aniso, 16);
        let mut linear = [0u32; 27];
        (linear[1], linear[2]) = (1, 1);
        h.add(&linear, 1);
        let line = h.line();
        assert!(line.contains("4 console samplers"), "{line}");
        assert!(line.contains("anisotropic filters: 4: 2 (host 4x), 16: 1 (host 16x)"), "{line}");
        assert!(line.contains("other filters: 0: 1 (host 1x)"), "{line}");
        assert!(line.contains("0x10/0x20: 3"), "{line}");
        // The decode itself is unchanged: word 13 is the ratio, clamped.
        assert_eq!(console(&aniso).MaxAnisotropy, 16);
        aniso[13] = 4;
        assert_eq!(console(&aniso).MaxAnisotropy, 4);
        aniso[13] = 0;
        assert_eq!(console(&aniso).MaxAnisotropy, 1);
    }

    #[test]
    fn the_title_bias_is_decoded_for_every_filter() {
        let linear = Fields {
            mag: 1,
            min: 1,
            mip: 2,
            mode: 0,
            address: [1; 3],
            anisotropy: 8,
            compare: 1,
            min_lod: 0.0,
            max_lod: 8.0,
            bias: -1.5,
            border: [0.0; 4],
        };
        // The decode carries the title's bias as it is; which samplers the
        // layer's own policy changes is `crate::mip_bias`'s.
        for f in [linear, Fields { compare: 2, ..linear }, Fields { mip: 0, ..linear }, Fields { min: 3, ..linear }] {
            assert_eq!(f.host().MipLODBias, -1.5);
        }
    }
}
