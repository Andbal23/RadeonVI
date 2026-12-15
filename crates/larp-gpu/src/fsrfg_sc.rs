//! AMD FidelityFX official `FfxFrameInterpolationSwapChain` backend.
//!
//! Adapted from `freaky-larp` (`fsrfg_sc.rs`, GPL-3.0-or-later).
//! Enabled by default on AMD GPUs whenever FSR frame generation is active at
//! launch (`LARP_FSR_SWAPCHAIN=0` falls back to VODKA's manual `NO_SWAP_CHAIN`
//! pacer). Wraps the host DXGI swap chain via
//! `FFX_API_CREATE_CONTEXT_DESC_TYPE_FRAMEGENERATIONSWAPCHAIN_FOR_HWND_DX12`
//! so AMD's runtime owns the presentation thread, native flip pacing,
//! asynchronous compute optical flow + interpolation (`allow_async = true`),
//! and HUD-less UI composition.

use std::ffi::c_void;
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicU64, Ordering::Relaxed};
use std::sync::{Mutex, OnceLock};
use std::time::Instant;

use windows::Win32::Foundation::HWND;
use windows::Win32::Graphics::Direct3D12::{
    D3D12_COMMAND_LIST_TYPE_DIRECT, D3D12_FENCE_FLAG_NONE, ID3D12CommandAllocator, ID3D12CommandQueue, ID3D12Device,
    ID3D12Fence, ID3D12GraphicsCommandList, ID3D12Resource,
};
use windows::Win32::Graphics::Dxgi::Common::DXGI_FORMAT;
use windows::Win32::Graphics::Dxgi::{DXGI_SWAP_CHAIN_DESC1, IDXGIFactory2, IDXGISwapChain3};
use windows::core::Interface;

use crate::ffx::{self, Header, OK, Resource};
use crate::host::Host;

const ENABLE_ASYNC_WORKLOAD_SUPPORT: u32 = 1 << 0;
const HEADERS_VERSION: u32 = (4 << 22) | 1;

#[repr(C)]
struct CreateSwapChainForHwndDx12 {
    header: Header,
    swapchain: *mut *mut c_void,
    hwnd: *mut c_void,
    desc: *const DXGI_SWAP_CHAIN_DESC1,
    fullscreen_desc: *const c_void,
    dxgi_factory: *mut c_void,
    game_queue: *mut c_void,
}

#[repr(C)]
struct WaitForPresentsDx12 {
    header: Header,
}

#[repr(C)]
struct CreateDesc {
    header: Header,
    flags: u32,
    display: [u32; 2],
    max_render: [u32; 2],
    format: u32,
}

#[repr(C)]
struct CreateVersion {
    header: Header,
    version: u32,
}

#[repr(C)]
struct OverrideVersion {
    header: Header,
    id: u64,
}

#[repr(C)]
struct Configure {
    header: Header,
    swap_chain: *mut c_void,
    present_callback: *const c_void,
    present_callback_context: *mut c_void,
    generation_callback: *const c_void,
    generation_callback_context: *mut c_void,
    enabled: bool,
    allow_async: bool,
    hudless: Resource,
    flags: u32,
    only_generated: bool,
    rect: [i32; 4],
    frame: u64,
}

#[repr(C)]
struct PrepareV2 {
    header: Header,
    frame: u64,
    flags: u32,
    list: *mut c_void,
    render: [u32; 2],
    jitter: [f32; 2],
    vectors_scale: [f32; 2],
    frame_ms: f32,
    reset: bool,
    near: f32,
    far: f32,
    fov: f32,
    meters: f32,
    depth: Resource,
    vectors: Resource,
    position: [f32; 3],
    up: [f32; 3],
    right: [f32; 3],
    forward: [f32; 3],
}

#[repr(C)]
struct DispatchGenerate {
    header: Header,
    list: *mut c_void,
    picture: Resource,
    outputs: [Resource; 4],
    count: u32,
    reset: bool,
    transfer: u32,
    luminance: [f32; 2],
    rect: [i32; 4],
    frame: u64,
}

const _: () = {
    assert!(std::mem::size_of::<CreateDesc>() == 40);
    assert!(std::mem::size_of::<Configure>() == 144);
    assert!(std::mem::size_of::<PrepareV2>() == 232);
    assert!(std::mem::size_of::<DispatchGenerate>() == 312);
};

struct OwnList {
    allocator: ID3D12CommandAllocator,
    list: ID3D12GraphicsCommandList,
    sent: u64,
}

#[derive(Clone, Copy, PartialEq, Eq)]
struct FgKey {
    display: [u32; 2],
    max_render: [u32; 2],
    format: i32,
    flags: u32,
}

struct ScState {
    sc_ctx: usize,
    swap_chain_raw: usize,
    fg_ctx: usize,
    fg_key: Option<FgKey>,
    frame_id: u64,
    last_present: Option<Instant>,
    previous_sizes: Option<[[u32; 2]; 3]>,
    enabled: bool,
    fence: ID3D12Fence,
    sent: u64,
    lists: Vec<OwnList>,
    retiring: Vec<(u64, Box<dyn std::any::Any + Send>)>,
    logged_active: bool,
    version: String,
}

static STATE: Mutex<Option<ScState>> = Mutex::new(None);
static LIVE: AtomicBool = AtomicBool::new(false);
static SHOWN_PER_FRAME: AtomicU32 = AtomicU32::new(1);
static NEXT_RESET: AtomicBool = AtomicBool::new(false);
static DISPATCH_ERRORS: AtomicU64 = AtomicU64::new(0);

/// `LARP_FSR_SWAPCHAIN`: use AMD's official `FfxFrameInterpolationSwapChain`
/// proxy swap chain instead of VODKA's manual `NO_SWAP_CHAIN` pacer.
/// On by default on AMD whenever FSR frame generation is requested at launch
/// (via `settings.ini` or `LARP_FRAME_GENERATION`). Disabled automatically when
/// frame generation is off (e.g. PortWatch Lab runs) or when `LARP_FSR_SWAPCHAIN=0`.
pub(crate) fn wanted(is_amd: bool) -> bool {
    static WANTED: OnceLock<bool> = OnceLock::new();
    *WANTED.get_or_init(|| {
        if crate::xefg::on() {
            return false;
        }
        let explicit = std::env::var("LARP_FSR_SWAPCHAIN")
            .ok()
            .map(|v| v.trim().to_ascii_lowercase());
        if matches!(explicit.as_deref(), Some("0" | "off" | "false" | "no")) {
            return false;
        }
        if matches!(explicit.as_deref(), Some("1" | "on" | "true" | "yes")) {
            return is_amd || crate::dlssfg::asked_fsr_swapchain(is_amd);
        }
        crate::dlssfg::asked_fsr_swapchain(is_amd)
    })
}

/// `LARP_FSR_SWAPCHAIN_ASYNC`: allow AMD's swap chain to run optical flow +
/// frame interpolation asynchronously on a compute queue (default `true`;
/// set `=0` / `off` / `false` for synchronous graphics-queue execution).
fn allow_async() -> bool {
    static ON: OnceLock<bool> = OnceLock::new();
    *ON.get_or_init(|| match std::env::var("LARP_FSR_SWAPCHAIN_ASYNC").ok().as_deref().map(str::trim) {
        Some("0" | "off" | "false" | "no") => false,
        _ => true,
    })
}

/// True once AMD's `FfxFrameInterpolationSwapChain` is active.
pub(crate) fn live() -> bool {
    LIVE.load(Relaxed)
}

/// Number of frames shown per title present (for the FPS overlay).
pub(crate) fn shown_per_frame() -> u32 {
    SHOWN_PER_FRAME.load(Relaxed).max(1)
}

/// Status line for the F10 settings menu when `live()` is true.
pub(crate) fn status() -> Option<(String, u32)> {
    if !live() {
        return None;
    }
    let guard = STATE.lock().unwrap_or_else(|e| e.into_inner());
    let st = guard.as_ref()?;
    let shown = SHOWN_PER_FRAME.load(Relaxed).max(1);
    Some((st.version.clone(), shown))
}

/// Callback invoked by AMD's `FfxFrameInterpolationSwapChain` on its internal
/// interpolation command list (async compute when `allow_async()` is true).
unsafe extern "C" fn fg_dispatch_cb(params: *mut DispatchGenerate, user_ctx: *mut c_void) -> u32 {
    if params.is_null() || user_ctx.is_null() {
        return ffx::PARAMETER;
    }
    let Some(api) = ffx::api() else {
        return ffx::ERROR;
    };
    let mut handle: ffx::Context = user_ctx;
    // SAFETY: `params` is a valid `ffxDispatchDescFrameGeneration` prepared by AMD's swapchain
    // and `user_ctx` is our live `CREATE_FRAMEGENERATION` context handle.
    unsafe {
        if NEXT_RESET.swap(false, Relaxed) {
            (*params).reset = true;
        }
        let res = (api.dispatch)(&mut handle, &(*params).header);
        if res != OK {
            let n = DISPATCH_ERRORS.fetch_add(1, Relaxed);
            if n < 5 {
                tracing::warn!(res, "FSR swapchain: frameGenerationCallback dispatch failed");
            }
        }
        res
    }
}

fn pinned_version() -> Option<(u64, String)> {
    static PINNED: OnceLock<Option<(u64, String)>> = OnceLock::new();
    PINNED
        .get_or_init(|| ffx::requested_version_id(ffx::CREATE_FRAMEGENERATION, "LARP_FSR_FG_VERSION", None))
        .clone()
}

/// Creates AMD's `FfxFrameInterpolationSwapChain` wrapping the window's DXGI
/// swap chain when `wanted()` is true. Returns `None` on failure so `host.rs`
/// falls back cleanly to the standard swap chain.
pub(crate) fn create_swap_chain(
    device: &ID3D12Device,
    queue: &ID3D12CommandQueue,
    factory: &IDXGIFactory2,
    hwnd: HWND,
    desc: &DXGI_SWAP_CHAIN_DESC1,
    is_amd: bool,
) -> Option<IDXGISwapChain3> {
    if !wanted(is_amd) {
        return None;
    }
    if let Err(why) = ffx::prepare() {
        tracing::warn!("FSR swapchain: FidelityFX runtime unavailable ({why}); falling back");
        return None;
    }
    let api = ffx::api()?;

    // SAFETY: plain fence creation on the live host device.
    let fence = unsafe { device.CreateFence::<ID3D12Fence>(0, D3D12_FENCE_FLAG_NONE) }.ok()?;

    let mut sc_ctx: ffx::Context = std::ptr::null_mut();
    let mut sc_raw: *mut c_void = std::ptr::null_mut();
    let mut create = CreateSwapChainForHwndDx12 {
        header: Header::new(ffx::CREATE_FRAMEGENERATIONSWAPCHAIN_FOR_HWND_DX12),
        swapchain: &mut sc_raw,
        hwnd: hwnd.0,
        desc,
        fullscreen_desc: std::ptr::null(),
        dxgi_factory: factory.as_raw(),
        game_queue: queue.as_raw(),
    };
    // SAFETY: valid `ffxCreateContextDescFrameGenerationSwapChainForHwndDX12` with live COM objects.
    let res = unsafe { (api.create)(&mut sc_ctx, &mut create.header, std::ptr::null()) };
    if res != OK || sc_ctx.is_null() || sc_raw.is_null() {
        tracing::warn!(res, "FSR swapchain: CreateContext(SwapChainForHwndDX12) failed; falling back");
        return None;
    }

    // SAFETY: `sc_raw` is an owned AddRef'd `IDXGISwapChain4*` (subtype of `IDXGISwapChain3`).
    let swap_chain = unsafe { IDXGISwapChain3::from_raw(sc_raw) };
    let mut guard = STATE.lock().unwrap_or_else(|e| e.into_inner());
    if let Some(mut old) = guard.take() {
        let display = old.fg_key.map_or([0, 0], |k| k.display);
        disable_fg(api, &mut old, display);
        if old.fg_ctx != 0 {
            let mut h = old.fg_ctx as ffx::Context;
            // SAFETY: presents drained and FG disabled before destroying previous context.
            let _ = unsafe { (api.destroy)(&mut h, std::ptr::null()) };
        }
        if old.sc_ctx != 0 {
            let mut h = old.sc_ctx as ffx::Context;
            // SAFETY: previous swapchain context drained before destroy.
            let _ = unsafe { (api.destroy)(&mut h, std::ptr::null()) };
        }
    }
    *guard = Some(ScState {
        sc_ctx: sc_ctx as usize,
        swap_chain_raw: swap_chain.as_raw() as usize,
        fg_ctx: 0,
        fg_key: None,
        frame_id: 1,
        last_present: None,
        previous_sizes: None,
        enabled: false,
        fence,
        sent: 0,
        lists: Vec::new(),
        retiring: Vec::new(),
        logged_active: false,
        version: String::new(),
    });
    LIVE.store(true, Relaxed);
    tracing::info!(
        async_workloads = allow_async(),
        buffers = desc.BufferCount,
        "FSR swapchain: FfxFrameInterpolationSwapChain initialized (LARP_FSR_SWAPCHAIN=1)"
    );
    Some(swap_chain)
}

fn wait_for_presents(api: &ffx::Api, sc_ctx: usize) {
    if sc_ctx == 0 {
        return;
    }
    let mut handle = sc_ctx as ffx::Context;
    let wait = WaitForPresentsDx12 {
        header: Header::new(ffx::DISPATCH_FRAMEGENERATIONSWAPCHAIN_WAIT_FOR_PRESENTS_DX12),
    };
    // SAFETY: live swapchain context handle and valid wait desc.
    let _ = unsafe { (api.dispatch)(&mut handle, &wait.header) };
}

fn disable_fg(api: &ffx::Api, st: &mut ScState, size: [u32; 2]) {
    if !st.enabled || st.fg_ctx == 0 {
        st.enabled = false;
        SHOWN_PER_FRAME.store(1, Relaxed);
        return;
    }
    let mut handle = st.fg_ctx as ffx::Context;
    let cfg = Configure {
        header: Header::new(ffx::CONFIGURE_FRAMEGENERATION),
        swap_chain: st.swap_chain_raw as *mut c_void,
        present_callback: std::ptr::null(),
        present_callback_context: std::ptr::null_mut(),
        generation_callback: std::ptr::null(),
        generation_callback_context: std::ptr::null_mut(),
        enabled: false,
        allow_async: allow_async(),
        hudless: Resource::NONE,
        flags: 0,
        only_generated: false,
        rect: [0, 0, size[0] as i32, size[1] as i32],
        frame: st.frame_id,
    };
    // SAFETY: live FG context and valid disable configure desc.
    let _ = unsafe { (api.configure)(&mut handle, &cfg.header) };
    wait_for_presents(api, st.sc_ctx);
    st.enabled = false;
    SHOWN_PER_FRAME.store(1, Relaxed);
}

fn ensure_fg_context(api: &ffx::Api, host: &Host, st: &mut ScState, key: FgKey) -> bool {
    if st.fg_ctx != 0 && st.fg_key == Some(key) {
        return true;
    }
    if st.fg_ctx != 0 {
        disable_fg(api, st, key.display);
        let mut old = st.fg_ctx as ffx::Context;
        // SAFETY: swapchain presents have been drained and FG disabled before destroy.
        let _ = unsafe { (api.destroy)(&mut old, std::ptr::null()) };
        st.fg_ctx = 0;
        st.fg_key = None;
    }

    let pinned = pinned_version();
    let create = |version: Option<u32>| -> (u32, ffx::Context) {
        let mut backend = ffx::BackendDx12 {
            header: Header::new(ffx::CREATE_BACKEND_DX12),
            device: host.device.as_raw(),
        };
        let mut version_desc = CreateVersion {
            header: Header::new(ffx::CREATE_FRAMEGENERATION_VERSION),
            version: version.unwrap_or(0),
        };
        let mut override_desc = OverrideVersion {
            header: Header::new(ffx::OVERRIDE_VERSION),
            id: pinned.as_ref().map_or(0, |(id, _)| *id),
        };
        let mut desc = CreateDesc {
            header: Header::new(ffx::CREATE_FRAMEGENERATION),
            flags: key.flags,
            display: key.display,
            max_render: key.max_render,
            format: ffx::surface_format(DXGI_FORMAT(key.format)),
        };
        desc.header.next = &mut backend.header;
        let mut tail = &mut backend.header;
        if version.is_some() {
            tail.next = &mut version_desc.header;
            tail = &mut version_desc.header;
        }
        if pinned.is_some() {
            tail.next = &mut override_desc.header;
        }
        let mut handle: ffx::Context = std::ptr::null_mut();
        // SAFETY: chained creation descriptors live for the duration of the call.
        let res = unsafe { (api.create)(&mut handle, &mut desc.header, std::ptr::null()) };
        (res, handle)
    };

    let (mut res, mut handle) = create(Some(HEADERS_VERSION));
    if res == ffx::UNKNOWN_DESCTYPE || res == ffx::PARAMETER {
        (res, handle) = create(None);
    }
    if res != OK || handle.is_null() {
        tracing::warn!(res, "FSR swapchain: CREATE_FRAMEGENERATION context failed");
        return false;
    }
    let provider = ffx::provider(&mut handle).unwrap_or_else(|| "?".to_owned());
    st.fg_ctx = handle as usize;
    st.fg_key = Some(key);
    st.version = provider.clone();
    tracing::info!(
        display = ?key.display,
        render = ?key.max_render,
        format = key.format,
        flags = format_args!("0x{:x}", key.flags),
        version = %provider,
        async_workloads = allow_async(),
        "FSR swapchain: frame generation context created"
    );
    true
}

fn run_prepare(host: &Host, st: &mut ScState, record: impl FnOnce(&ID3D12GraphicsCommandList)) -> bool {
    // SAFETY: our fence.
    let finished = unsafe { st.fence.GetCompletedValue() };
    // Keep retired inputs/hudless alive until BOTH the prepare fence has
    // completed AND at least 2 subsequent presents have passed, so AMD's
    // async compute interpolation queue never reads a dropped resource.
    let current_sent = st.sent;
    st.retiring.retain(|(v, _)| *v > finished || *v + 2 > current_sent);
    let idx = match st.lists.iter().position(|l| l.sent <= finished) {
        Some(i) => i,
        None => {
            // SAFETY: plain DIRECT allocator & list creation.
            let made = unsafe {
                (|| -> windows::core::Result<OwnList> {
                    let allocator: ID3D12CommandAllocator =
                        host.device.CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT)?;
                    let list: ID3D12GraphicsCommandList =
                        host.device.CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, &allocator, None)?;
                    list.Close()?;
                    Ok(OwnList { allocator, list, sent: 0 })
                })()
            };
            match made {
                Ok(l) => {
                    st.lists.push(l);
                    st.lists.len() - 1
                }
                Err(e) => {
                    tracing::warn!(error = %e, "FSR swapchain: could not allocate prepare command list");
                    return false;
                }
            }
        }
    };
    let own = &mut st.lists[idx];
    // SAFETY: list's previous submission has completed on `queues[GRAPHICS]`.
    let ran = unsafe {
        (|| -> windows::core::Result<()> {
            own.allocator.Reset()?;
            own.list.Reset(&own.allocator, None)?;
            record(&own.list);
            own.list.Close()?;
            host.run_own(&own.list, &st.fence, st.sent + 1)
        })()
    };
    match ran {
        Ok(()) => {
            st.sent += 1;
            own.sent = st.sent;
            true
        }
        Err(e) => {
            tracing::warn!(error = %e, "FSR swapchain: prepare command list failed");
            false
        }
    }
}

/// Configures AMD's `FfxFrameInterpolationSwapChain` and records
/// `DISPATCH_FRAMEGENERATION_PREPARE_V2` right before `IDXGISwapChain::Present`.
pub(crate) fn before_present(
    host: &Host,
    size: [u32; 2],
    format: DXGI_FORMAT,
    hudless: Option<(&ID3D12Resource, u32)>,
) {
    if !live() {
        return;
    }
    let Some(api) = ffx::api() else { return };
    let mut guard = STATE.lock().unwrap_or_else(|e| e.into_inner());
    let Some(st) = guard.as_mut() else { return };

    let wanted_each = crate::dlssfg::asked_count();
    let inputs = if wanted_each != 0 { crate::dlssfg::take_for_fsrfg_sc() } else { None };
    let now = Instant::now();
    let frame_ms = st
        .last_present
        .replace(now)
        .map_or(33.333, |p| (now.duration_since(p).as_secs_f32() * 1000.0).clamp(1.0, 200.0));

    let Some(inputs) = inputs else {
        disable_fg(api, st, size);
        st.previous_sizes = None;
        return;
    };

    let mut flags = crate::fsrfg::flags(
        inputs.depth_inverted,
        inputs.depth_infinite,
        inputs.vectors_jittered,
        inputs.vectors_at_output,
        format,
    );
    if allow_async() {
        flags |= ENABLE_ASYNC_WORKLOAD_SUPPORT;
    }
    let key = FgKey {
        display: size,
        max_render: inputs.render,
        format: format.0,
        flags,
    };
    if !ensure_fg_context(api, host, st, key) {
        SHOWN_PER_FRAME.store(1, Relaxed);
        return;
    }

    let sizes = [inputs.render, inputs.vectors_size, size];
    let reset = inputs.reset || st.previous_sizes.replace(sizes) != Some(sizes);
    NEXT_RESET.store(reset, Relaxed);

    st.frame_id = st.frame_id.wrapping_add(1).max(1);
    let frame_id = st.frame_id;
    let fg_ctx = st.fg_ctx;

    let hudless_res = hudless.map_or(Resource::NONE, |(tex, state)| ffx::resource(tex, state));
    let mut handle = fg_ctx as ffx::Context;
    let cfg = Configure {
        header: Header::new(ffx::CONFIGURE_FRAMEGENERATION),
        swap_chain: st.swap_chain_raw as *mut c_void,
        present_callback: std::ptr::null(),
        present_callback_context: std::ptr::null_mut(),
        generation_callback: fg_dispatch_cb as *const c_void,
        generation_callback_context: fg_ctx as *mut c_void,
        enabled: true,
        allow_async: allow_async(),
        hudless: hudless_res,
        flags: 0,
        only_generated: false,
        rect: [0, 0, size[0] as i32, size[1] as i32],
        frame: frame_id,
    };
    // SAFETY: live FG context and valid configure desc pointing to our live swapchain and callback.
    let cfg_res = unsafe { (api.configure)(&mut handle, &cfg.header) };
    if cfg_res != OK {
        tracing::warn!(cfg_res, "FSR swapchain: CONFIGURE_FRAMEGENERATION failed");
        SHOWN_PER_FRAME.store(1, Relaxed);
        return;
    }

    let [right, up, forward, position] = inputs.axes;
    let mv_scale = inputs.vectors_scale.map(|v| if v == 0.0 { 1.0 } else { v });
    let mut prep_res = OK;
    let ran = run_prepare(host, st, |list| {
        let mut h = fg_ctx as ffx::Context;
        let prepare = PrepareV2 {
            header: Header::new(ffx::DISPATCH_FRAMEGENERATION_PREPARE_V2),
            frame: frame_id,
            flags: 0,
            list: list.as_raw(),
            render: inputs.render,
            jitter: inputs.jitter,
            vectors_scale: mv_scale,
            frame_ms,
            reset,
            near: inputs.planes[0],
            far: inputs.planes[1],
            fov: inputs.fov,
            meters: inputs.meters,
            depth: ffx::resource(&inputs.depth, ffx::STATE_COMPUTE_READ),
            vectors: ffx::resource(&inputs.vectors, ffx::STATE_COMPUTE_READ),
            position,
            up,
            right,
            forward,
        };
        // SAFETY: open graphics command list and live depth/motion vector textures in COMPUTE_READ.
        prep_res = unsafe { (api.dispatch)(&mut h, &prepare.header) };
    });

    if !ran || prep_res != OK {
        tracing::warn!(ran, prep_res, "FSR swapchain: DISPATCH_FRAMEGENERATION_PREPARE_V2 failed");
        disable_fg(api, st, size);
        return;
    }

    let sent = st.sent;
    st.retiring.push((sent, inputs.keep));
    if let Some((tex, _)) = hudless {
        st.retiring.push((sent, Box::new(tex.clone())));
    }
    st.enabled = true;
    SHOWN_PER_FRAME.store(2, Relaxed);
    if !st.logged_active {
        st.logged_active = true;
        tracing::info!(
            display = ?size,
            render = ?inputs.render,
            hudless = hudless.is_some(),
            async_workloads = allow_async(),
            "FSR swapchain: active (2x via FfxFrameInterpolationSwapChain)"
        );
    }
}

/// Drains pending interpolated presents before swapchain resize.
pub(crate) fn resizing() {
    if !live() {
        return;
    }
    let Some(api) = ffx::api() else { return };
    let mut guard = STATE.lock().unwrap_or_else(|e| e.into_inner());
    let Some(st) = guard.as_mut() else { return };
    let display = st.fg_key.map_or([0, 0], |k| k.display);
    disable_fg(api, st, display);
    st.previous_sizes = None;
}
