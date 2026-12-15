//! Split a large immediate title submission at dependency-closed list
//! boundaries so the GPU can run one group while the CPU prepares the next.
//! Each group uses the normal late flight path. The title queue and host
//! submission locks keep the groups ordered across concurrent calls.
//!
//! A cut must keep unknown title writes and setup syncs in the first group.
//! Later preparations must neither change what an earlier preparation
//! reads nor consume writes produced by an earlier group's flight. Duplicate
//! title lists use the original batch so they share their detached recording.
//!
//! `LARP_SEND_AS_PREPARED` defaults to live. Set it to `0` or `off` to disable
//! splitting, or `report` to time proposed cuts in a single submission.
//! `LARP_SEND_AS_PREPARED_PARTS` allows two or three groups. The default three
//! target a quarter, a quarter and a half of the batch's preparation weight.

use std::cell::RefCell;
use std::sync::atomic::{AtomicU64, Ordering::Relaxed};
use std::sync::{Mutex, OnceLock};
use std::time::Instant;

use crate::object::This;

const OFF: u8 = 0;
const REPORT: u8 = 1;
const LIVE: u8 = 2;

/// `LARP_SEND_AS_PREPARED_MIN_WEIGHT`: a call below this weight (steps and
/// units of bytes) is not split. Unset, the threshold follows the frames
/// ([`threshold_of`]): with promoted bindings' tiny fills and snapshots
/// weighed by their bytes, no fixed weight fits both a light and a heavy scene.
fn fixed_min_weight() -> Option<u64> {
    static MIN: OnceLock<Option<u64>> = OnceLock::new();
    *MIN.get_or_init(|| {
        std::env::var("LARP_SEND_AS_PREPARED_MIN_WEIGHT")
            .ok()
            .and_then(|v| v.trim().parse().ok())
    })
}

/// No call lighter than this is split, however light the frames are (menus).
const FLOOR: u64 = 16;
/// The most calls planned for a split in one frame without a fixed threshold.
/// Each split is one more submission to the host queue, which under Wine
/// costs about as much as a light call's preparation.
const SPLITS_PER_FRAME: u64 = 2;

static FRAME: AtomicU64 = AtomicU64::new(0);
/// The heaviest call of the frame so far.
static FRAME_HEAVIEST: AtomicU64 = AtomicU64::new(0);
/// The frames' heaviest call, smoothed ([`blend`]).
static TYPICAL: AtomicU64 = AtomicU64::new(0);
static FRAME_SPLITS: AtomicU64 = AtomicU64::new(0);

/// The smoothed heaviest call after a frame whose heaviest weighed `heaviest`.
fn blend(typical: u64, heaviest: u64) -> u64 {
    if typical == 0 { heaviest } else { (3 * typical + heaviest) / 4 }
}

/// The threshold that leaves only calls near the frames' heaviest to split.
fn threshold_of(typical: u64) -> u64 {
    (typical - typical / 4).max(FLOOR)
}

/// Whether a call of `weight` (weighed in full) is to be planned for a
/// split, and the threshold it was held against.
fn heavy(weight: u64) -> (bool, u64) {
    if let Some(fixed) = fixed_min_weight() {
        return (weight >= fixed, fixed);
    }
    let frame = crate::frame::current();
    if FRAME.swap(frame, Relaxed) != frame {
        let heaviest = FRAME_HEAVIEST.swap(0, Relaxed);
        if heaviest != 0 {
            TYPICAL.store(blend(TYPICAL.load(Relaxed), heaviest), Relaxed);
        }
        FRAME_SPLITS.store(0, Relaxed);
    }
    FRAME_HEAVIEST.fetch_max(weight, Relaxed);
    let threshold = threshold_of(TYPICAL.load(Relaxed));
    if weight < threshold {
        return (false, threshold);
    }
    (FRAME_SPLITS.fetch_add(1, Relaxed) < SPLITS_PER_FRAME, threshold)
}

/// What a call is weighed up to: with a fixed threshold no further.
fn weigh_to() -> u64 {
    fixed_min_weight().unwrap_or(u64::MAX)
}

/// Boundaries looked at and found not closed, at most, in one call.
const MAX_TRIES: usize = 4;

/// The switch's value, read once.
fn mode() -> u8 {
    static MODE: OnceLock<u8> = OnceLock::new();
    *MODE.get_or_init(|| {
        let m = match std::env::var("LARP_SEND_AS_PREPARED").unwrap_or_default().trim().to_ascii_lowercase().as_str() {
            "0" | "off" => OFF,
            "report" => REPORT,
            _ => LIVE,
        };
        if m != OFF {
            FIRST_FRAME.store(crate::frame::current(), Relaxed);
            tracing::info!(
                mode = name(m),
                parts = parts(),
                min_weight = %fixed_min_weight().map_or_else(|| "auto".to_owned(), |w| w.to_string()),
                "send as prepared: {}",
                if m == REPORT {
                    "groups planned and timed, behaviour unchanged"
                } else {
                    "each group of a submission goes to the queue once prepared"
                }
            );
        }
        m
    })
}

fn name(m: u8) -> &'static str {
    match m {
        REPORT => "report",
        LIVE => "1",
        _ => "off",
    }
}

/// `LARP_SEND_AS_PREPARED_PARTS`: the most groups a call is split into.
/// Defaults to 2 on <=16T CPUs (cuts extra ExecuteCommandLists/Host::submit
/// overhead on 6C/12T and 8C/16T CPUs while still overlapping GPU work) and 3
/// on >16T CPUs.
fn parts() -> usize {
    static PARTS: OnceLock<usize> = OnceLock::new();
    *PARTS.get_or_init(|| {
        let default = if crate::host::effective_frame_threads() <= 16 {
            2usize
        } else {
            3usize
        };
        std::env::var("LARP_SEND_AS_PREPARED_PARTS")
            .ok()
            .and_then(|v| v.trim().parse().ok())
            .unwrap_or(default)
            .clamp(2, 3)
    })
}

// The counters, since the start.
const CALLS: usize = 0;
const SMALL: usize = 1;
const SPLIT: usize = 2;
const GROUPS: usize = 3;
const EARLY: usize = 4;
const ADVANCE_US: usize = 5;
const SUBMITS: usize = 6;
const OUTSIDE_US: usize = 7;
const PLAN_US: usize = 8;
// Cut-offs: a boundary where a cut was due and could not be made, by the
// first reason found (in this order).
const CUT_TWICE: usize = 9;
const CUT_RUN: usize = 10;
const CUT_TITLE_WRITE: usize = 11;
const CUT_READ_REFRESH: usize = 12;
const CUT_READ_FILL: usize = 13;
const CUT_READ_HOST: usize = 14;
const CUT_READ_COPY: usize = 15;
const MISSED: usize = 16;
const LATER_BLOCKED: usize = 17;
const UNMATCHED: usize = 18;
const ORDER_BAD: usize = 19;
const DEP_UNSENT: usize = 20;
/// Otherwise splittable calls kept whole for a texture readback.
const CUT_READBACK: usize = 21;
const N: usize = 22;

static TOTAL: [AtomicU64; N] = [const { AtomicU64::new(0) }; N];
static FIRST_FRAME: AtomicU64 = AtomicU64::new(0);

fn add(i: usize, n: u64) {
    TOTAL[i].fetch_add(n, Relaxed);
}

/// The weights of the calls weighed since the last line: the heaviest, and
/// how many reached each of [`WEIGHT_STEPS`]. With a fixed threshold a call
/// is weighed only up to it, so its weight here is then a lower bound.
const WEIGHT_STEPS: [u64; 6] = [8, 16, 32, 64, 128, 256];
static WEIGHT_MAX: AtomicU64 = AtomicU64::new(0);
static WEIGHT_AT: [AtomicU64; 6] = [const { AtomicU64::new(0) }; 6];

fn note_weight(weight: u64) -> u64 {
    WEIGHT_MAX.fetch_max(weight, Relaxed);
    for (at, &step) in WEIGHT_AT.iter().zip(&WEIGHT_STEPS) {
        if weight < step {
            break;
        }
        at.fetch_add(1, Relaxed);
    }
    weight
}

/// Says a must-be-zero event, the first few times.
fn said(counter: &str, what: std::fmt::Arguments) {
    static SAID: AtomicU64 = AtomicU64::new(0);
    if SAID.fetch_add(1, Relaxed) < 40 {
        tracing::warn!("send as prepared (LARP_SEND_AS_PREPARED={}): {counter}: {what}", name(mode()));
    }
}

fn reason_name(r: usize) -> &'static str {
    match r {
        CUT_TWICE => "a list named twice",
        CUT_RUN => "a later list may write unknown title memory or order the submission across queues",
        CUT_TITLE_WRITE => "a later preparation writes what an earlier list reads",
        CUT_READ_REFRESH => "a later refresh of another copy over what an earlier list's shaders write",
        CUT_READ_FILL => "a later fill reads what an earlier list writes",
        CUT_READ_HOST => "a later read on the CPU of what an earlier list writes",
        CUT_READ_COPY => "a later title buffer copy touches what an earlier list writes",
        _ => "?",
    }
}

// Read kinds of a list's steps.
const K_REFRESH: u8 = 0;
const K_FILL: u8 = 1;
const K_HOST: u8 = 2;
const K_COPY: u8 = 3;

/// What a title list's host lists do at submission, as the checks need it.
#[derive(Default)]
struct Summary {
    weight: u64,
    /// A step that may write title memory anywhere.
    run: bool,
    /// What its steps read: (copy for a refresh, else 0; from; to; kind).
    reads: Vec<(usize, usize, usize, u8)>,
    /// What it writes for later preparation to see: shaders' declared
    /// writes, read-backs, card copies (owner, from, to; owner 0 matches
    /// every copy).
    writes: Vec<(usize, usize, usize)>,
    /// Title memory its buffer copies write (from, to).
    title_writes: Vec<(usize, usize)>,
}

/// Resource keys only, collected across all title lists in the call.
type TextureWrites = smallvec::SmallVec<[usize; 32]>;

/// The summary of `hosts` (one title list's host lists). With `line` (the
/// flights' writes in the air, joined, and by copy), what planning may take
/// to the card is counted among the writes: copies that meet the flights'
/// writes, and the bytes other copies' flights write under a refresh (a
/// refresh followed by card copies closes them as that copy's writes).
fn summary<'a>(
    hosts: impl Iterator<Item = &'a super::HostList>,
    line: Option<(&[(usize, usize)], &[(usize, usize, usize)])>,
    textures: &mut TextureWrites,
) -> Summary {
    use super::Step;
    let mut s = Summary::default();
    for h in hosts {
        let d = h.deferred();
        // HostList::wrote would lock again and clone every host texture.
        textures.extend(d.wrote.keys().copied());
        s.weight += 1;
        for step in &d.copies {
            match step {
                &Step::Copy(dst, src, len, _) => {
                    s.weight += 1 + (len >> 16) as u64;
                    s.reads.push((0, src, src + len, K_COPY));
                    s.reads.push((0, dst, dst + len, K_COPY));
                    s.title_writes.push((dst, dst + len));
                    // A copy may move to the card when it meets a flight.
                    s.writes.push((0, dst, dst + len));
                }
                &Step::Fill(_, src, len, from) => {
                    // Promoted bindings emit thousands of tiny per-draw CBV/SRV
                    // scratch fills (`FillTable`/`FillUpload`, ~256 B each, ~0.2 ms
                    // total per frame). Weight tiny table/upload fills by 4 KiB
                    // chunks so they don't fool SendPrep into over-splitting calls
                    // into 10-12 D3D12 submissions/frame, while keeping `s.reads`
                    // intact for exact dependency ordering.
                    s.weight += match from {
                        super::StepFrom::FillTable | super::StepFrom::FillUpload => (len >> 12) as u64,
                        _ => 1 + (len >> 16) as u64,
                    };
                    s.reads.push((0, src, src + len, K_FILL));
                }
                &Step::HostRead(src, len, _) => {
                    s.weight += 1;
                    s.reads.push((0, src, src + len, K_HOST));
                }
                Step::Refresh(copy, address, len, _) => {
                    s.weight += 1;
                    let (from, to) = (*address, *address + *len);
                    let mine = std::sync::Arc::as_ptr(copy) as usize;
                    s.reads.push((mine, from, to, K_REFRESH));
                    if let Some((w, by)) = line
                        && super::touches_other(w, by, mine, from, to)
                    {
                        // This may update a GPU-visible copy during
                        // preparation, ahead of every list in the group.
                        s.title_writes.push((from, to));
                        for &(o, a, b) in by.iter().filter(|&&(o, a, b)| o != mine && a < to && from < b) {
                            s.writes.push((o, a.max(from), b.min(to)));
                        }
                    }
                }
                Step::Exact(copy, address, len, _) => {
                    // Promoted bindings emit many tiny per-draw constant/SRV
                    // snapshots (`Step::Exact`). Weight them by 64 KiB DMA size
                    // rather than +1 each so SendPrep doesn't over-split into
                    // 10-12 D3D12 submissions/frame on Wine/vkd3d-proton, while
                    // still recording `s.reads` for exact dependency ordering.
                    s.weight += (*len >> 16) as u64;
                    let (from, to) = (*address, *address + *len);
                    let mine = std::sync::Arc::as_ptr(copy) as usize;
                    s.reads.push((mine, from, to, K_REFRESH));
                }
                Step::GpuWrite(copy, address, len) => {
                    s.weight += 1;
                    s.writes.push((std::sync::Arc::as_ptr(copy) as usize, *address, *address + *len));
                }
                Step::Run(_) => {
                    s.weight += 1;
                    s.run = true;
                }
                Step::Host(_) => {
                    s.weight += 1;
                }
            }
        }
        s.writes.extend(d.writes.iter().map(|&(at, _, len)| (0, at, at.saturating_add(len))));
        for &(_, at, [row, rows, pitch]) in d.backs.iter() {
            if row > 0 && rows > 0 {
                let span = rows.saturating_sub(1).saturating_mul(pitch).saturating_add(row);
                s.writes.push((0, at, at.saturating_add(span)));
            }
        }
    }
    s
}

/// The prefix's writes and reads, joined, for the checks of what follows.
#[derive(Default)]
struct Prefix {
    written: Vec<(usize, usize)>,
    by_copy: Vec<(usize, usize, usize)>,
    read: Vec<(usize, usize)>,
}

impl Prefix {
    fn take(&mut self, summaries: &[Summary]) {
        self.take_with(summaries, std::iter::empty());
    }

    fn take_with(&mut self, summaries: &[Summary], actual: impl Iterator<Item = (usize, usize, usize)>) {
        let writes = summaries.iter().flat_map(|s| s.writes.iter().copied());
        super::extend_writes(&mut self.written, &mut self.by_copy, writes.chain(actual));
        super::join_ranges(
            &mut self.read,
            summaries.iter().flat_map(|s| s.reads.iter().map(|&(_, a, b, _)| (a, b))),
        );
    }
}

/// Whether `copy`'s refresh of `[from, to)` meets a write of another copy
/// (owner 0, a read-back or a card copy of unknown copy, is another to every
/// copy: a copy is never at address 0).
fn meets_other(p: &Prefix, copy: usize, from: usize, to: usize) -> bool {
    super::touches_other(&p.written, &p.by_copy, copy, from, to)
}

/// Why `rest` is not closed against the prefix `p`, if it is not.
fn rest_reason(p: &Prefix, rest: &[Summary]) -> Option<usize> {
    if rest.iter().any(|s| s.run) {
        return Some(CUT_RUN);
    }
    if rest.iter().flat_map(|s| s.title_writes.iter()).any(|&(a, b)| super::touches(&p.read, a, b)) {
        return Some(CUT_TITLE_WRITE);
    }
    if p.written.is_empty() {
        return None;
    }
    for s in rest {
        for &(copy, a, b, kind) in &s.reads {
            let hit = match kind {
                K_REFRESH => meets_other(p, copy, a, b),
                _ => super::touches(&p.written, a, b),
            };
            if hit {
                return Some(match kind {
                    K_REFRESH => CUT_READ_REFRESH,
                    K_FILL => CUT_READ_FILL,
                    K_HOST => CUT_READ_HOST,
                    _ => CUT_READ_COPY,
                });
            }
        }
    }
    None
}

#[derive(Debug, PartialEq, Eq)]
enum Cuts {
    /// No usable cut. Leave the original submission path alone.
    Fallback,
    /// A readback vetoed a usable cut. Submit once under the planning lock.
    Whole,
    /// Title-list boundaries [0, .., n].
    Split(Vec<usize>),
}

struct Plan {
    cuts: Cuts,
    hosts: Vec<usize>,
    summaries: Vec<Summary>,
}

static WEIGH_NS: AtomicU64 = AtomicU64::new(0);
static CACHED_LISTS: AtomicU64 = AtomicU64::new(0);

pub(super) fn cache_weights() -> bool {
    static ON: OnceLock<bool> = OnceLock::new();
    *ON.get_or_init(|| {
        std::env::var("LARP_SENDPREP_CACHE_WEIGHT").as_deref() == Ok("1")
            && fixed_min_weight().is_none()
    })
}

fn step_weight(step: &super::Step) -> u64 {
    use super::{Step, StepFrom};
    match step {
        &Step::Copy(_, _, len, _) => 1 + (len >> 16) as u64,
        &Step::Fill(_, _, len, StepFrom::FillTable | StepFrom::FillUpload) => (len >> 12) as u64,
        &Step::Fill(_, _, len, _) => 1 + (len >> 16) as u64,
        Step::Exact(_, _, len, _) => (*len >> 16) as u64,
        Step::HostRead(..) | Step::Refresh(..) | Step::GpuWrite(..) | Step::Run(_) | Step::Host(_) => 1,
    }
}

pub(super) fn close_weight(steps: &[super::Step]) -> (usize, u64) {
    (steps.len(), steps.iter().map(step_weight).sum())
}

fn quick_weight_hosts<'a>(hosts: impl Iterator<Item = &'a super::HostList>, threshold: u64) -> u64 {
    let start = Instant::now();
    let mut total = 0u64;
    let mut hits = 0;
    'lists: for h in hosts {
        let d = h.deferred();
        total += 1;
        if total >= threshold {
            break;
        }
        // Steps are append-only until Deferred::clear. Fall back for open
        // lists or additions after close. Preserve fixed-threshold cutoffs.
        if threshold == u64::MAX
            && let Some((count, weight)) = d.closed_weight
            && count == d.copies.len()
        {
            total += weight;
            hits += 1;
            continue;
        }
        for step in &d.copies {
            total += step_weight(step);
            if total >= threshold {
                break 'lists;
            }
        }
    }
    if hits != 0 {
        CACHED_LISTS.fetch_add(hits, Relaxed);
    }
    WEIGH_NS.fetch_add(start.elapsed().as_nanos() as u64, Relaxed);
    total
}

/// Fast zero-allocation lower-bound weight estimate for `lists` so small
/// submissions (~85%+ of calls) skip `FastSet`, `line()` locking/cloning,
/// and per-list `Summary` heap allocations completely.
fn quick_weight(lists: &[This], threshold: u64) -> u64 {
    quick_weight_hosts(lists.iter().flat_map(|&l| crate::list::host_lists_of(l)), threshold)
}

fn quick_weight_detached(taken: &[crate::list::Detached], threshold: u64) -> u64 {
    quick_weight_hosts(taken.iter().map(crate::list::Detached::host), threshold)
}

fn plan_detached_with(
    taken: &[crate::list::Detached],
    spans: &[crate::list::DetachedSpan],
    threshold: u64,
) -> Plan {
    let n = spans.len();
    let mut counts = Vec::with_capacity(n);
    let (written, by_copy) = {
        let line = super::line();
        (line.written.clone(), line.by_copy.clone())
    };
    let mut textures = TextureWrites::new();
    let sums: Vec<Summary> = spans
        .iter()
        .map(|span| {
            let slice = &taken[span.start..span.end];
            counts.push(slice.len());
            let mut summary = summary(
                slice.iter().map(crate::list::Detached::host),
                Some((&written, &by_copy)),
                &mut textures,
            );
            summary.run |= span.setup_sync;
            summary
        })
        .collect();
    let cuts = cut_bounds_with(&sums, parts(), threshold, || {
        crate::copyback::buffers::will_copy(&textures)
    });
    Plan { cuts, hosts: counts, summaries: sums }
}

/// Plans the cuts of `lists` (the call's lists that run at once).
#[cfg(test)]
fn plan(lists: &[This]) -> Plan {
    plan_with(lists, fixed_min_weight().unwrap_or(256))
}

fn plan_with(lists: &[This], threshold: u64) -> Plan {
    let mut seen = super::FastSet::<This>::default();
    if lists.iter().copied().filter(|list| !list.is_null()).any(|list| !seen.insert(list)) {
        add(CUT_TWICE, 1);
        return Plan { cuts: Cuts::Fallback, hosts: Vec::new(), summaries: Vec::new() };
    }
    let mut counts = Vec::with_capacity(lists.len());
    let (written, by_copy) = {
        let line = super::line();
        (line.written.clone(), line.by_copy.clone())
    };
    let mut textures = TextureWrites::new();
    let sums: Vec<Summary> = lists.iter().map(|&list| {
        let hosts = crate::list::host_lists_of(list);
        let count = hosts.len();
        let mut summary = summary(hosts.into_iter(), Some((&written, &by_copy)), &mut textures);
        counts.push(count);
        // Keep setup syncs in the first group because they order the whole
        // submission behind earlier work on the other queue.
        summary.run |= crate::list::has_setup_sync(list);
        summary
    }).collect();
    // Check at the last planning step under host.submitted, after releasing
    // line and every deferred lock. Never hold the registry across submit.
    let cuts = cut_bounds_with(&sums, parts(), threshold, || {
        crate::copyback::buffers::will_copy(&textures)
    });
    Plan { cuts, hosts: counts, summaries: sums }
}

#[cfg(test)]
fn cut_bounds(sums: &[Summary], groups: usize) -> Vec<usize> {
    match cut_bounds_with(sums, groups, 256, || false) {
        Cuts::Split(bounds) => bounds,
        Cuts::Fallback => vec![0, sums.len()],
        Cuts::Whole => unreachable!(),
    }
}

fn cut_bounds_with(
    sums: &[Summary],
    groups: usize,
    threshold: u64,
    will_copy: impl FnOnce() -> bool,
) -> Cuts {
    let n = sums.len();
    let total: u64 = sums.iter().map(|s| s.weight).sum();
    if total < threshold {
        add(SMALL, 1);
        return Cuts::Fallback;
    }
    // The remaining cut count is also the shift for the next target:
    // one quarter then one half for three groups, just half for two.
    let mut remaining = groups - 1;
    let mut bounds = Vec::with_capacity(groups + 1);
    bounds.push(0);
    let mut weight = 0u64;
    let mut prefix = Prefix::default();
    let mut covered = 0;
    let mut tries = 0;
    for j in 1..n {
        weight += sums[j - 1].weight;
        if remaining == 0 {
            break;
        }
        if weight < total >> remaining {
            continue;
        }
        prefix.take(&sums[covered..j]);
        covered = j;
        match rest_reason(&prefix, &sums[j..]) {
            None => {
                bounds.push(j);
                while remaining != 0 && weight >= total >> remaining {
                    remaining -= 1;
                }
            }
            Some(why) => {
                add(why, 1);
                // Each look scans what follows: a few, then the rest goes
                // as one group.
                tries += 1;
                if tries >= MAX_TRIES {
                    break;
                }
            }
        }
    }
    add(MISSED, remaining as u64);
    // CUWF #1048: the title reads exposure targets without waiting. Keep
    // their copies behind the whole call, as with send-as-prepared off.
    if bounds.len() == 1 {
        return Cuts::Fallback;
    }
    if will_copy() {
        add(CUT_READBACK, 1);
        return Cuts::Whole;
    }
    bounds.push(n);
    Cuts::Split(bounds)
}

/// The call this thread is sending, for the hooks in `Host::submit`.
struct Call {
    mode: u8,
    bounds: Vec<usize>,
    summaries: Vec<Summary>,
    /// Report: where each group's runs end in the one submission.
    run_ends: Vec<usize>,
    /// Live: the group being submitted.
    group: usize,
    /// The last group sent, and the fence value behind it.
    last_sent: Option<(usize, u64)>,
    /// Live: when each group was sent.
    sends: Vec<Instant>,
    /// The submission under way: its start, and each run's preparation's end.
    begun: Option<Instant>,
    prepared: Vec<Instant>,
}

thread_local! {
    static CALL: RefCell<Option<Call>> = const { RefCell::new(None) };
}

/// Clears this thread's call when the send is over, however it ends.
struct Clear;
impl Drop for Clear {
    fn drop(&mut self) {
        CALL.with(|c| *c.borrow_mut() = None);
    }
}

/// From `crate::queue`'s `submit_cut`, for the lists of a call that run at
/// once, sent ahead ([`super::late`]): `false` with the switch off (the
/// caller sends them as before), else they are sent here.
pub(crate) fn execute(host: &super::Host, lists: &[This], queue: usize) -> bool {
    let m = mode();
    if m == OFF {
        return false;
    }
    line_due();
    add(CALLS, 1);
    if lists.len() < 2 {
        add(SMALL, 1);
        return false;
    }
    let (heavy, threshold) = heavy(note_weight(quick_weight(lists, weigh_to())));
    if !heavy {
        add(SMALL, 1);
        return false;
    }
    let planning = Instant::now();
    let mut submitted = Some(host.submitted.lock().unwrap_or_else(|e| e.into_inner()));
    let plan = plan_with(lists, threshold);
    add(PLAN_US, planning.elapsed().as_micros() as u64);
    let bounds = match plan.cuts {
        Cuts::Fallback => return false,
        Cuts::Whole => {
            // Returning false here would release both ordering locks. A
            // signal could pass us or another call could take the owed copy.
            let (taken, order) = crate::list::detach(lists);
            drop(host.execute_late_group(taken, order, queue, [0; 2], submitted));
            return true;
        }
        Cuts::Split(bounds) => bounds,
    };
    let groups = bounds.len() - 1;
    let _clear = Clear;
    if m == REPORT {
        let (taken, order) = crate::list::detach(lists);
        let mut run_ends = Vec::with_capacity(groups);
        let mut at = 0;
        for g in 0..groups {
            at += plan.hosts[bounds[g]..bounds[g + 1]].iter().sum::<usize>();
            run_ends.push(at);
        }
        if at == order.len() && order.iter().enumerate().all(|(i, &o)| i == o) {
            CALL.with(|c| {
                *c.borrow_mut() = Some(Call {
                    mode: m,
                    bounds,
                    summaries: Vec::new(),
                    run_ends,
                    group: 0,
                    last_sent: None,
                    sends: Vec::new(),
                    begun: None,
                    prepared: Vec::new(),
                })
            });
        } else {
            add(UNMATCHED, 1);
        }
        drop(host.execute_late_group(taken, order, queue, [0; 2], submitted));
        return true;
    }
    CALL.with(|c| {
        *c.borrow_mut() = Some(Call {
            mode: m,
            bounds: bounds.clone(),
            summaries: plan.summaries,
            run_ends: Vec::new(),
            group: 0,
            last_sent: None,
            sends: Vec::new(),
            begun: None,
            prepared: Vec::new(),
        })
    });
    for g in 0..groups {
        CALL.with(|c| {
            if let Some(call) = c.borrow_mut().as_mut() {
                call.group = g;
            }
        });
        let (taken, order) = crate::list::detach(&lists[bounds[g]..bounds[g + 1]]);
        submitted = host.execute_late_group(taken, order, queue, [0; 2], submitted);
    }
    drop(submitted);
    let sends = CALL.with(|c| c.borrow_mut().as_mut().map(|call| std::mem::take(&mut call.sends))).unwrap_or_default();
    add(GROUPS, sends.len() as u64);
    if sends.len() > 1 {
        add(SPLIT, 1);
        add(EARLY, (sends.len() - 1) as u64);
        let last = sends[sends.len() - 1];
        let advance: u64 = sends[..sends.len() - 1].iter().map(|&t| last.duration_since(t).as_micros() as u64).sum();
        add(ADVANCE_US, advance);
    }
    true
}

/// Runs an already-detached submission from `LARP_SUBMIT_AHEAD` (`Ahead::run`)
/// through the same dependency-closed group splitting as [`execute`], keeping
/// `host.submitted` held across groups so the GPU can start earlier groups
/// while `larp-submit-ahead` prepares the rest.
pub(crate) fn execute_detached(
    host: &super::Host,
    taken: Vec<crate::list::Detached>,
    order: Vec<usize>,
    spans: &[crate::list::DetachedSpan],
    queue: usize,
) {
    let m = mode();
    if m == OFF {
        host.execute_late(taken, order, queue, [0; 2]);
        return;
    }
    line_due();
    add(CALLS, 1);
    if spans.len() < 2 || order.len() != taken.len() {
        if order.len() != taken.len() {
            add(CUT_TWICE, 1);
        } else {
            add(SMALL, 1);
        }
        host.execute_late(taken, order, queue, [0; 2]);
        return;
    }
    let (heavy, threshold) = heavy(note_weight(quick_weight_detached(&taken, weigh_to())));
    if !heavy {
        add(SMALL, 1);
        host.execute_late(taken, order, queue, [0; 2]);
        return;
    }
    let planning = Instant::now();
    let mut submitted = Some(host.submitted.lock().unwrap_or_else(|e| e.into_inner()));
    let plan = plan_detached_with(&taken, spans, threshold);
    add(PLAN_US, planning.elapsed().as_micros() as u64);
    let bounds = match plan.cuts {
        Cuts::Fallback | Cuts::Whole => {
            drop(host.execute_late_group(taken, order, queue, [0; 2], submitted));
            return;
        }
        Cuts::Split(bounds) => bounds,
    };
    let groups = bounds.len() - 1;
    let _clear = Clear;
    if m == REPORT {
        let mut run_ends = Vec::with_capacity(groups);
        let mut at = 0;
        for g in 0..groups {
            at += plan.hosts[bounds[g]..bounds[g + 1]].iter().sum::<usize>();
            run_ends.push(at);
        }
        if at == order.len() && order.iter().enumerate().all(|(i, &o)| i == o) {
            CALL.with(|c| {
                *c.borrow_mut() = Some(Call {
                    mode: m,
                    bounds,
                    summaries: Vec::new(),
                    run_ends,
                    group: 0,
                    last_sent: None,
                    sends: Vec::new(),
                    begun: None,
                    prepared: Vec::new(),
                })
            });
        } else {
            add(UNMATCHED, 1);
        }
        drop(host.execute_late_group(taken, order, queue, [0; 2], submitted));
        return;
    }
    CALL.with(|c| {
        *c.borrow_mut() = Some(Call {
            mode: m,
            bounds: bounds.clone(),
            summaries: plan.summaries,
            run_ends: Vec::new(),
            group: 0,
            last_sent: None,
            sends: Vec::new(),
            begun: None,
            prepared: Vec::new(),
        })
    });
    let mut iter = taken.into_iter();
    for g in 0..groups {
        CALL.with(|c| {
            if let Some(call) = c.borrow_mut().as_mut() {
                call.group = g;
            }
        });
        let first_list = bounds[g];
        let end_list = bounds[g + 1];
        let chunk_len = if first_list < end_list {
            spans[end_list - 1].end - spans[first_list].start
        } else {
            0
        };
        let chunk: Vec<crate::list::Detached> = iter.by_ref().take(chunk_len).collect();
        let chunk_order: Vec<usize> = (0..chunk.len()).collect();
        submitted = host.execute_late_group(chunk, chunk_order, queue, [0; 2], submitted);
    }
    debug_assert_eq!(iter.len(), 0);
    drop(submitted);
    let sends = CALL.with(|c| c.borrow_mut().as_mut().map(|call| std::mem::take(&mut call.sends))).unwrap_or_default();
    add(GROUPS, sends.len() as u64);
    if sends.len() > 1 {
        add(SPLIT, 1);
        add(EARLY, (sends.len() - 1) as u64);
        let last = sends[sends.len() - 1];
        let advance: u64 = sends[..sends.len() - 1].iter().map(|&t| last.duration_since(t).as_micros() as u64).sum();
        add(ADVANCE_US, advance);
    }
}

/// `Host::submit`, on entry.
pub(super) fn begin() {
    if mode() == OFF {
        return;
    }
    CALL.with(|c| {
        if let Some(call) = c.borrow_mut().as_mut() {
            call.begun = Some(Instant::now());
            call.prepared.clear();
        }
    });
}

// Live statistics use only the first and last completion time. Report
// mode models every possible cut and needs all intermediate timestamps.
fn sample_run(m: u8, index: usize, runs: usize) -> bool {
    m == REPORT || (m == LIVE && (index == 0 || index + 1 == runs))
}

pub(super) fn prepared(index: usize, runs: usize) {
    if !sample_run(mode(), index, runs) {
        return;
    }
    CALL.with(|c| {
        if let Some(call) = c.borrow_mut().as_mut() {
            call.prepared.push(Instant::now());
        }
    });
}

/// `Host::submit`: the submission's preparing waits for flights or settles
/// them (a read of what they write, a step that may write title memory, a
/// stale refresh under their writes, a fill's wait, the card's compare
/// results low). Counted for the later groups of a split call: the cost the
/// checks did not foresee.
pub(super) fn blocked() {
    if mode() != LIVE {
        return;
    }
    CALL.with(|c| {
        if let Some(call) = c.borrow().as_ref()
            && call.group > 0
        {
            add(LATER_BLOCKED, 1);
        }
    });
}

/// `Host::submit`: the group was sent with its fence signalled behind it.
pub(super) fn sent(sent: &super::Sent, runs: usize) {
    if mode() == OFF {
        return;
    }
    let super::Sent { queue, fence, .. } = sent;
    CALL.with(|c| {
        let mut c = c.borrow_mut();
        let Some(call) = c.as_mut() else { return };
        let now = Instant::now();
        if let Some(begun) = call.begun.take() {
            let outside = match (call.prepared.first(), call.prepared.last()) {
                (Some(&first), Some(&last)) => first.duration_since(begun) + now.duration_since(last),
                _ => now.duration_since(begun),
            };
            add(SUBMITS, 1);
            add(OUTSIDE_US, outside.as_micros() as u64);
        }
        if call.mode == REPORT {
            let groups = call.run_ends.len();
            add(GROUPS, groups as u64);
            if groups > 1 {
                add(SPLIT, 1);
                add(EARLY, (groups - 1) as u64);
            }
            if call.prepared.len() != runs || call.run_ends.last() != Some(&runs) {
                add(UNMATCHED, 1);
                return;
            }
            let advance: u64 = call.run_ends[..groups - 1]
                .iter()
                .filter(|&&end| end > 0)
                .map(|&end| now.duration_since(call.prepared[end - 1]).as_micros() as u64)
                .sum();
            add(ADVANCE_US, advance);
            return;
        }
        // Live: in order, above the group before.
        let g = call.group;
        if let Some((before, value)) = call.last_sent
            && (g <= before || *fence <= value)
        {
            add(ORDER_BAD, 1);
            said(
                "order_violations",
                format_args!("group {g} sent after group {before} (fence {fence} after {value}) on host queue {queue}"),
            );
        }
        call.last_sent = Some((g, *fence));
        call.sends.push(now);
        let end = call.bounds[g + 1];
        let rest = &call.summaries[end..];
        if rest.is_empty() {
            return;
        }
        // Check against this group's actual write ranges, including
        // the card copies that preparation added.
        let mut p = Prefix::default();
        p.take_with(&call.summaries[call.bounds[g]..end], sent.write_ranges());
        if let Some(why) = rest_reason(&p, rest) {
            add(DEP_UNSENT, 1);
            said("sent_with_unsent_dependency", format_args!("group {g} of {}: {}", call.bounds.len() - 1, reason_name(why)));
        }
        add(PLAN_US, now.elapsed().as_micros() as u64);
    });
}

/// The interval's line every 5 s; called at each call with the switch on.
fn line_due() {
    static LINE_MS: AtomicU64 = AtomicU64::new(0);
    static SHOWN: Mutex<([u64; N], u64, u64)> = Mutex::new(([0; N], 0, 0));
    let now = super::now_ms();
    let last = LINE_MS.load(Relaxed);
    if now < last + 5_000 || LINE_MS.compare_exchange(last, now, Relaxed, Relaxed).is_err() {
        return;
    }
    let total: [u64; N] = std::array::from_fn(|i| TOTAL[i].load(Relaxed));
    let frame = crate::frame::current();
    let (d, frames, secs) = {
        let mut shown = SHOWN.lock().unwrap_or_else(|e| e.into_inner());
        let d: [u64; N] = std::array::from_fn(|i| total[i].saturating_sub(shown.0[i]));
        let since = if shown.2 == 0 { FIRST_FRAME.load(Relaxed) } else { shown.1 };
        let secs = (if shown.2 == 0 { 0 } else { now.saturating_sub(shown.2) }) as f64 / 1e3;
        *shown = (total, frame, now.max(1));
        (d, frame.saturating_sub(since).max(1) as f64, secs)
    };
    tracing::info!(
        "sendprep weight: cached={} hits/frame={:.1} submit_us/frame={:.2}",
        cache_weights(),
        CACHED_LISTS.swap(0, Relaxed) as f64 / frames,
        WEIGH_NS.swap(0, Relaxed) as f64 / frames / 1000.0,
    );
    say(&d, frames, &format!("last {secs:.0} s"));
}

fn say(d: &[u64; N], frames: f64, when: &str) {
    let per = |n: u64| n as f64 / frames;
    let ms = |us: u64| us as f64 / 1e3 / frames;
    let outside = if d[SUBMITS] == 0 { 0.0 } else { d[OUTSIDE_US] as f64 / 1e3 / d[SUBMITS] as f64 };
    let heaviest = WEIGHT_MAX.swap(0, Relaxed);
    let at: [u64; 6] = std::array::from_fn(|i| WEIGHT_AT[i].swap(0, Relaxed));
    tracing::info!(
        "send as prepared (LARP_SEND_AS_PREPARED={}) {when}: frames={frames:.0} calls={} split_calls={} small_calls={} \
         groups_per_frame={:.2} sent_early_per_frame={:.2} ms_gained_per_frame={:.2} ({}) \
         outside_steps_ms_per_submission={outside:.3} submissions={} plan_check_ms_per_frame={:.3} \
         later_groups_waited_for_flights={} unmatched={}; cut-offs: named_twice={} run={} title_write={} read_refresh={} \
         read_fill={} read_host={} read_copy={} targets_missed={} readback={}; must be zero: order_violations={} \
         sent_with_unsent_dependency={}; weights: min_weight={} typical_heaviest={} heaviest={heaviest} at_least_8={} at_least_16={} \
         at_least_32={} at_least_64={} at_least_128={} at_least_256={}",
        name(mode()),
        d[CALLS],
        d[SPLIT],
        d[SMALL],
        per(d[GROUPS]),
        per(d[EARLY]),
        ms(d[ADVANCE_US]),
        if mode() == REPORT {
            "upper bound: planned groups' last list prepared to the send"
        } else {
            "early groups on the queue ahead of their call's last"
        },
        d[SUBMITS],
        ms(d[PLAN_US]),
        d[LATER_BLOCKED],
        d[UNMATCHED],
        d[CUT_TWICE],
        d[CUT_RUN],
        d[CUT_TITLE_WRITE],
        d[CUT_READ_REFRESH],
        d[CUT_READ_FILL],
        d[CUT_READ_HOST],
        d[CUT_READ_COPY],
        d[MISSED],
        d[CUT_READBACK],
        d[ORDER_BAD],
        d[DEP_UNSENT],
        fixed_min_weight().unwrap_or_else(|| threshold_of(TYPICAL.load(Relaxed))),
        TYPICAL.load(Relaxed),
        at[0],
        at[1],
        at[2],
        at[3],
        at[4],
        at[5],
    );
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cached_weight_matches_step_units_and_is_cleared_on_reuse() {
        use crate::host::{Deferred, Step, StepFrom};
        let mut d = Deferred::default();
        d.copies.extend([
            Step::Copy(0, 0, 65536, StepFrom::CopyRegion),
            Step::Fill(0, 0, 4095, StepFrom::FillTable),
            Step::Fill(0, 0, 4096, StepFrom::FillUpload),
            Step::Fill(0, 0, 256, StepFrom::FillRoot),
            Step::Host(Box::new(|| {})),
        ]);
        d.closed_weight = Some(close_weight(&d.copies));
        assert_eq!(d.closed_weight, Some((5, 5)));
        d.copies.push(Step::Run(Box::new(|| {})));
        assert_ne!(d.closed_weight.unwrap().0, d.copies.len());
        d.clear();
        assert_eq!(d.closed_weight, None);
        assert_eq!(close_weight(&d.copies), (0, 0));
    }

    #[test]
    fn the_threshold_follows_the_frames_heaviest_call_and_has_a_floor() {
        assert_eq!(threshold_of(0), FLOOR);
        assert_eq!(threshold_of(8), FLOOR);
        assert_eq!(threshold_of(200), 150);
        // The first frame sets it; later ones move it a quarter of the way.
        assert_eq!(blend(0, 120), 120);
        assert_eq!(blend(120, 200), 140);
        assert_eq!(blend(120, 40), 100);
        // A steady scene's heaviest call stays over its own threshold.
        let mut typical = 0;
        for _ in 0..32 {
            typical = blend(typical, 96);
        }
        assert_eq!(typical, 96);
        assert!(96 >= threshold_of(typical) && 64 < threshold_of(typical));
    }

    #[test]
    fn sample_only_live_endpoints_but_keep_every_report_boundary() {
        for n in [0, 1, 2, 3, 1024] {
            let count = |mode| (0..n).filter(|&i| sample_run(mode, i, n)).count();
            assert_eq!(count(OFF), 0);
            assert_eq!(count(LIVE), n.min(2));
            assert_eq!(count(REPORT), n);
        }
        assert!(sample_run(LIVE, 1023, 1024));
        assert!(!sample_run(LIVE, 1022, 1024));
    }

    #[test]
    fn only_heavy_batches_are_split_at_title_list_boundaries() {
        let mut lists = [63, 64, 128].map(|weight| Summary { weight, ..Summary::default() });
        assert_eq!(cut_bounds(&lists, 3), [0, 3]);
        lists[0].weight += 1;
        assert_eq!(cut_bounds(&lists, 3), [0, 1, 2, 3]);
        assert_eq!(cut_bounds(&lists, 2), [0, 2, 3]);
    }

    #[test]
    fn readback_cancels_every_cut_but_only_checks_splittable_calls() {
        let lists = [64, 64, 128].map(|weight| Summary { weight, ..Summary::default() });
        for groups in [2, 3] {
            assert_eq!(cut_bounds_with(&lists, groups, 256, || true), Cuts::Whole);
            assert_eq!(cut_bounds_with(&lists, groups, 512, || unreachable!()), Cuts::Fallback);
        }
        let blocked = [128, 128].map(|weight| Summary { weight, run: true, ..Summary::default() });
        assert_eq!(cut_bounds_with(&blocked, 2, 256, || unreachable!()), Cuts::Fallback);
    }

    #[test]
    fn readback_veto_retains_the_submission_instead_of_returning_it_to_the_caller() {
        let lists = [128, 128].map(|weight| Summary { weight, ..Summary::default() });
        assert_eq!(cut_bounds_with(&lists, 2, 256, || false), Cuts::Split(vec![0, 1, 2]));
        assert_eq!(cut_bounds_with(&lists, 2, 256, || true), Cuts::Whole);
        assert_eq!(cut_bounds_with(&lists, 2, 257, || unreachable!()), Cuts::Fallback);
    }

    #[test]
    fn delayed_cut_consumes_all_targets_already_reached() {
        let mut lists = [65, 64, 64, 66].map(|weight| Summary {
            weight,
            ..Summary::default()
        });
        // The first boundary reaches the quarter but a setup sync blocks it.
        // The next reaches half (rounded down), satisfying both targets.
        lists[1].run = true;
        assert_eq!(cut_bounds(&lists, 3), [0, 2, 4]);
        assert_eq!(cut_bounds(&lists, 2), [0, 2, 4]);
        lists[1].run = false;
        assert_eq!(cut_bounds(&lists, 3), [0, 1, 2, 4]);
    }

    #[test]
    fn duplicate_title_lists_keep_their_single_submission() {
        // The duplicate guard returns before the title lists are inspected.
        let list: This = std::ptr::dangling();
        assert_eq!(plan(&[list, list]).cuts, Cuts::Fallback);
    }

    #[test]
    fn actual_and_planned_writes_share_indexes_without_losing_owners() {
        let mut p = Prefix::default();
        p.take_with(&[Summary { writes: vec![(2, 20, 40)], ..Summary::default() }],
            [(1, 10, 30), (2, 40, 50), (0, 60, 70), (0, 90, 90)].into_iter());
        p.take(&[]);
        assert_eq!(p.written, [(10, 50), (60, 70)]);
        assert_eq!(p.by_copy, [(0, 60, 70), (1, 10, 30), (2, 20, 50)]);
        assert!(meets_other(&p, 2, 20, 21));
        assert!(!meets_other(&p, 2, 30, 50));
        assert!(meets_other(&p, 2, 60, 61));
    }

    #[test]
    fn rejects_a_cut_with_a_dependency_in_either_direction() {
        let mut prefix = Prefix::default();
        prefix.take(&[Summary {
            reads: vec![(1, 10, 20, K_REFRESH)],
            writes: vec![(1, 30, 40)],
            ..Summary::default()
        }]);
        assert_eq!(rest_reason(&prefix, &[Summary { run: true, ..Summary::default() }]), Some(CUT_RUN));
        let write = Summary { title_writes: vec![(19, 22)], ..Summary::default() };
        assert_eq!(rest_reason(&prefix, &[write]), Some(CUT_TITLE_WRITE));
        for (kind, reason) in [(K_REFRESH, CUT_READ_REFRESH), (K_FILL, CUT_READ_FILL), (K_HOST, CUT_READ_HOST), (K_COPY, CUT_READ_COPY)] {
            let read = Summary { reads: vec![(2, 35, 45, kind)], ..Summary::default() };
            assert_eq!(rest_reason(&prefix, &[read]), Some(reason));
        }
        let read = Summary { reads: vec![(1, 35, 45, K_REFRESH), (0, 40, 50, K_HOST)], ..Summary::default() };
        assert_eq!(rest_reason(&prefix, &[read]), None);
    }
}

