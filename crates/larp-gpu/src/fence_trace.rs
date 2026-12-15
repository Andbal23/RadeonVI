//! Opt-in CPU timeline for matching title fence waits to GPU submissions.
//! Event records are drained outside the hot path. Times are microseconds
//! since a process-local epoch, not wall time. See scripts/fence-trace.py.
use std::sync::{Mutex, OnceLock};
use std::time::Instant;

pub fn enabled() -> bool {
    static ON: OnceLock<bool> = OnceLock::new();
    *ON.get_or_init(|| std::env::var("LARP_FENCE_TRACE").as_deref() == Ok("1"))
}

pub(crate) fn us(at: Instant) -> u64 {
    static ZERO: OnceLock<Instant> = OnceLock::new();
    at.saturating_duration_since(*ZERO.get_or_init(|| at))
        .as_micros() as u64
}

static EVENTS: Mutex<Vec<[u64; 5]>> = Mutex::new(Vec::new());

pub(crate) fn event(row: [u64; 5]) {
    EVENTS.lock().unwrap_or_else(|e| e.into_inner()).push(row);
}

pub fn waited(addr: u64, value: u64, start: Instant) {
    if enabled() {
        event([1, addr, value, us(start), us(Instant::now())]);
    }
}

pub(crate) fn report() {
    if enabled() {
        let events = std::mem::take(&mut *EVENTS.lock().unwrap_or_else(|e| e.into_inner()));
        for rows in events.chunks(32) {
            tracing::info!("fence trace us: {rows:?}");
        }
    }
}
