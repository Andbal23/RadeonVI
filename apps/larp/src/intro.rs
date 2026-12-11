//! Bink movie opens: every one is logged, and the boot movies can be
//! skipped (`LARP_SKIP_INTRO`).
//!
//! The title opens its movies through `BinkOpenWithOptions`, imported from
//! its own `Bink2Scarlett.dll`. The import is pointed here; a skipped movie
//! gets the answer Bink gives for a file it cannot open (a null handle), which
//! the title already handles by moving on.
//!
//! `LARP_SKIP_INTRO`:
//! - unset or `0`: nothing is skipped (movies are only logged);
//! - `1`: the movies listed in [`BOOT_MOVIES`] are skipped;
//! - `all`: every movie opened before the title builds its render phases
//!   (the start was pressed, `crate::hooks::world_started`) is skipped;
//! - otherwise a comma-separated list of name fragments (case ignored).

use std::ffi::{CStr, c_char, c_void};
use std::sync::OnceLock;
use std::sync::atomic::{AtomicUsize, Ordering};

const DLL: &str = "bink2scarlett";
const SYMBOL: &str = "BinkOpenWithOptions";

/// `BINKFILEHANDLE`: the name argument is a file handle, not a path.
const BINK_FILE_HANDLE: u32 = 0x0080_0000;
/// `BINKFROMMEMORY`: the name argument points at the movie's bytes in
/// memory (the title reads its movies out of its archives itself).
const BINK_FROM_MEMORY: u32 = 0x0400_0000;

/// Name fragments of the movies the title plays before its menus (filled
/// from logged runs; matched case-insensitively against the opened name).
const BOOT_MOVIES: &[&str] = &[];

static ORIGINAL: AtomicUsize = AtomicUsize::new(0);
static OPENED: AtomicUsize = AtomicUsize::new(0);
static SKIPPED: AtomicUsize = AtomicUsize::new(0);

type OpenWithOptions = unsafe extern "system" fn(*const c_char, *const c_void, u32) -> *mut c_void;

#[derive(Debug, PartialEq, Eq)]
enum Skip {
    Off,
    BeforeWorld,
    Fragments(Vec<String>),
}

fn parse_skip(value: Option<&str>) -> Skip {
    match value.map(str::trim) {
        None | Some("") | Some("0") => Skip::Off,
        Some(v) if v.eq_ignore_ascii_case("all") => Skip::BeforeWorld,
        Some("1") => Skip::Fragments(BOOT_MOVIES.iter().map(|s| s.to_ascii_lowercase()).collect()),
        Some(v) => Skip::Fragments(
            v.split(',').map(|s| s.trim().to_ascii_lowercase()).filter(|s| !s.is_empty()).collect(),
        ),
    }
}

fn skip() -> &'static Skip {
    static SKIP: OnceLock<Skip> = OnceLock::new();
    SKIP.get_or_init(|| parse_skip(std::env::var("LARP_SKIP_INTRO").ok().as_deref()))
}

fn wanted(rule: &Skip, name: &str, world_started: bool) -> bool {
    match rule {
        Skip::Off => false,
        Skip::BeforeWorld => !world_started,
        Skip::Fragments(list) => {
            let name = name.to_ascii_lowercase();
            list.iter().any(|f| name.contains(f.as_str()))
        }
    }
}

/// The opened movie's name, or the handle when the title passes one.
///
/// # Safety
/// `name` must be null or point to a NUL-terminated string when `flags`
/// does not carry [`BINK_FILE_HANDLE`].
unsafe fn describe(name: *const c_char, flags: u32) -> String {
    if flags & BINK_FILE_HANDLE != 0 {
        return format!("file handle {:#x}", name as usize);
    }
    if flags & BINK_FROM_MEMORY != 0 {
        return format!("memory movie at {:#x}", name as usize);
    }
    if name.is_null() {
        return "(null)".into();
    }
    // SAFETY: the caller guarantees a NUL-terminated string.
    unsafe { CStr::from_ptr(name) }.to_string_lossy().into_owned()
}

unsafe extern "system" fn open_with_options(name: *const c_char, options: *const c_void, flags: u32) -> *mut c_void {
    // SAFETY: Bink's contract for this argument, as described on `describe`.
    let movie = unsafe { describe(name, flags) };
    let n = OPENED.fetch_add(1, Ordering::Relaxed) + 1;
    let world = crate::hooks::world_started();
    if wanted(skip(), &movie, world) {
        let s = SKIPPED.fetch_add(1, Ordering::Relaxed) + 1;
        tracing::info!(movie = %movie, flags = format_args!("{flags:#x}"), opened = n, skipped = s, "bink: movie skipped (LARP_SKIP_INTRO)");
        return std::ptr::null_mut();
    }
    tracing::info!(movie = %movie, flags = format_args!("{flags:#x}"), opened = n, world, "bink: movie opened");
    let original = ORIGINAL.load(Ordering::Acquire);
    // SAFETY: `original` is the import's bound target, saved before the
    // slot was pointed here, with this exact signature.
    let original: OpenWithOptions = unsafe { std::mem::transmute::<usize, OpenWithOptions>(original) };
    // SAFETY: arguments passed through unchanged.
    unsafe { original(name, options, flags) }
}

/// Points the title's `BinkOpenWithOptions` import here. Without the import
/// (another build) nothing changes.
pub fn install(image: &larp_loader::LoadedImage) {
    match image.hook_import(DLL, SYMBOL, open_with_options as *const () as usize) {
        Ok(Some(original)) => {
            ORIGINAL.store(original, Ordering::Release);
            let rule = skip();
            println!("intro          bink movie opens logged; skip: {rule:?}");
        }
        Ok(None) => tracing::debug!("intro: the title does not import {SYMBOL}"),
        Err(e) => tracing::warn!("intro: {SYMBOL} import not hooked: {e}"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn skip_settings_parse() {
        assert_eq!(parse_skip(None), Skip::Off);
        assert_eq!(parse_skip(Some(" 0 ")), Skip::Off);
        assert_eq!(parse_skip(Some("ALL")), Skip::BeforeWorld);
        assert_eq!(parse_skip(Some("Legal, rockstar ,")), Skip::Fragments(vec!["legal".into(), "rockstar".into()]));
    }

    #[test]
    fn skip_rules_match() {
        let frags = Skip::Fragments(vec!["intro".into()]);
        assert!(wanted(&frags, "movies/INTRO_01.bk2", true));
        assert!(!wanted(&frags, "movies/loading.bk2", false));
        assert!(wanted(&Skip::BeforeWorld, "anything", false));
        assert!(!wanted(&Skip::BeforeWorld, "anything", true));
        assert!(!wanted(&Skip::Off, "movies/intro.bk2", false));
    }

    #[test]
    fn handles_are_not_read_as_names() {
        // SAFETY: with BINK_FILE_HANDLE set the pointer is never read.
        let s = unsafe { describe(0x1234 as *const c_char, BINK_FILE_HANDLE) };
        assert_eq!(s, "file handle 0x1234");
        // SAFETY: with BINK_FROM_MEMORY set the pointer is never read.
        let s = unsafe { describe(0x5678 as *const c_char, BINK_FROM_MEMORY | 0x0010_4440) };
        assert_eq!(s, "memory movie at 0x5678");
    }
}
