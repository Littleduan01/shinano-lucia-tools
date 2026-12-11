//! RPF9 mod loader for Darner and Windows LarpCity (`darner_rpf_mods.dll`).
//!
//! Drop into the runtime's `mods\` directory and place rebuilt `.rpf` archives
//! in its `rpf\` subdirectory. For LarpCity use `Larp\mods\` next to `bin\`.
//!
//! 1. Hooks `kernelbase!CreateFileW` (catching both Win32 and Darner DirectStorage
//!    file opens) to redirect matching `.rpf` reads to `mods\rpf\...`.
//! 2. Watches `LdrRegisterDllNotification` for the runtime's mapped title image
//!    and disables the RPF9 TOC RSA signature
//!    check in memory (`sete dl` -> `xor dl, dl; nop`).

#![allow(non_snake_case)]

use std::ffi::c_void;
use std::fs::{File, OpenOptions};
use std::io::Write;
use std::os::windows::ffi::OsStrExt;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU8, AtomicUsize, Ordering};
use std::sync::{Mutex, OnceLock};

use minhook::MinHook;
use windows_sys::Win32::Foundation::{GetLastError, HANDLE, HINSTANCE, INVALID_HANDLE_VALUE, MAX_PATH};
use windows_sys::Win32::Storage::FileSystem::{
    FILE_CURRENT, FILE_SHARE_DELETE, FILE_SHARE_READ, FILE_SHARE_WRITE, SetFilePointerEx,
};
use windows_sys::Win32::System::IO::OVERLAPPED;
use windows_sys::Win32::System::Diagnostics::Debug::{
    FlushInstructionCache, IMAGE_NT_HEADERS64, IMAGE_SCN_MEM_EXECUTE, IMAGE_SECTION_HEADER,
};
use windows_sys::Win32::System::LibraryLoader::{
    DisableThreadLibraryCalls, GetModuleFileNameW, GetModuleHandleA, GetProcAddress,
};
use windows_sys::Win32::System::Memory::{PAGE_EXECUTE_READWRITE, VirtualProtect};
use windows_sys::Win32::System::SystemServices::{DLL_PROCESS_ATTACH, IMAGE_DOS_HEADER};
use windows_sys::Win32::System::Threading::GetCurrentProcess;

const GENERIC_WRITE: u32 = 0x4000_0000;
const GENERIC_ALL: u32 = 0x1000_0000;

/// Byte signature of the archive signature check switch inside `game_scarlett_master.exe`:
/// `mov al, [rdx+8]; test al, 1; sete dl; jmp <open>`
const SIG_CHECK_PAT: [u8; 9] = [0x8A, 0x42, 0x08, 0xA8, 0x01, 0x0F, 0x94, 0xC2, 0xE9];
const PATCH_XOR_DL_NOP: [u8; 3] = [0x30, 0xD2, 0x90];

type CreateFileWFn = unsafe extern "system" fn(
    lpFileName: *const u16,
    dwDesiredAccess: u32,
    dwShareMode: u32,
    lpSecurityAttributes: *const c_void,
    dwCreationDisposition: u32,
    dwFlagsAndAttributes: u32,
    hTemplateFile: HANDLE,
) -> HANDLE;

type CreateFile2Fn = unsafe extern "system" fn(
    lpFileName: *const u16,
    dwDesiredAccess: u32,
    dwShareMode: u32,
    dwCreationDisposition: u32,
    pCreateExParams: *mut c_void,
) -> HANDLE;

type ReOpenFileFn = unsafe extern "system" fn(
    hOriginalFile: HANDLE,
    dwDesiredAccess: u32,
    dwShareMode: u32,
    dwFlagsAndAttributes: u32,
) -> HANDLE;

type ReadFileFn = unsafe extern "system" fn(
    hFile: HANDLE,
    lpBuffer: *mut c_void,
    nNumberOfBytesToRead: u32,
    lpNumberOfBytesRead: *mut u32,
    lpOverlapped: *mut OVERLAPPED,
) -> i32;

type CloseHandleFn = unsafe extern "system" fn(hObject: HANDLE) -> i32;

type DuplicateHandleFn = unsafe extern "system" fn(
    hSourceProcessHandle: HANDLE,
    hSourceHandle: HANDLE,
    hTargetProcessHandle: HANDLE,
    lpTargetHandle: *mut HANDLE,
    dwDesiredAccess: u32,
    bInheritHandle: i32,
    dwOptions: u32,
) -> i32;

type NtReadFileFn = unsafe extern "system" fn(
    fileHandle: HANDLE,
    event: HANDLE,
    apcRoutine: *mut c_void,
    apcContext: *mut c_void,
    ioStatusBlock: *mut c_void,
    buffer: *mut c_void,
    length: u32,
    byteOffset: *const i64,
    key: *const u32,
) -> i32;

#[repr(C)]
struct UnicodeString {
    length: u16,
    maximum_length: u16,
    buffer: *const u16,
}

#[repr(C)]
struct LdrDllLoadedNotificationData {
    flags: u32,
    full_dll_name: *const UnicodeString,
    base_dll_name: *const UnicodeString,
    dll_base: *mut c_void,
    size_of_image: u32,
}

type LdrDllNotificationCallback =
    unsafe extern "system" fn(reason: u32, data: *const LdrDllLoadedNotificationData, ctx: *mut c_void);

type LdrRegisterDllNotificationFn = unsafe extern "system" fn(
    flags: u32,
    callback: LdrDllNotificationCallback,
    ctx: *mut c_void,
    cookie: *mut *mut c_void,
) -> i32;

struct ModEntry {
    /// Lowercase suffix starting with `\`, e.g. `\packs.rpf` or `\pack\story000\story000.rpf`.
    suffix_lower: Vec<u16>,
    /// NUL-terminated UTF-16 full host path to the rebuilt `.rpf`.
    target_wide: Vec<u16>,
    /// Human-readable target path for logging.
    target_display: String,
}

struct State {
    rpf_root_lower: String,
    mods: Vec<ModEntry>,
    log: Mutex<Option<File>>,
}

static STATE: OnceLock<State> = OnceLock::new();
static ORIG_CREATE_FILE_W: AtomicUsize = AtomicUsize::new(0);
static ORIG_CREATE_FILE_2: AtomicUsize = AtomicUsize::new(0);
static ORIG_REOPEN_FILE: AtomicUsize = AtomicUsize::new(0);
static ORIG_READ_FILE: AtomicUsize = AtomicUsize::new(0);
static ORIG_CLOSE_HANDLE: AtomicUsize = AtomicUsize::new(0);
static ORIG_DUPLICATE_HANDLE: AtomicUsize = AtomicUsize::new(0);
static ORIG_NT_READ_FILE: AtomicUsize = AtomicUsize::new(0);
static LOGGED_OPENS: AtomicUsize = AtomicUsize::new(0);
static PATCHED_IMAGE: AtomicBool = AtomicBool::new(false);

const MAX_TRACKED_HANDLES: usize = 256;
// Tag: 0 = unused, 1 = mod:packs.rpf, 2 = orig:packs.rpf, 3 = mod:common.rpf, 4 = orig:common.rpf, 5 = other mod
static TRACK_HANDLE: [AtomicUsize; MAX_TRACKED_HANDLES] = [const { AtomicUsize::new(0) }; MAX_TRACKED_HANDLES];
static TRACK_TAG: [AtomicU8; MAX_TRACKED_HANDLES] = [const { AtomicU8::new(0) }; MAX_TRACKED_HANDLES];
static TRACK_SLOTS: AtomicUsize = AtomicUsize::new(0);
static MOD_PACKS_READS: AtomicUsize = AtomicUsize::new(0);
static MOD_CD7A_READS: AtomicUsize = AtomicUsize::new(0);
static MOD_COMMON_READS: AtomicUsize = AtomicUsize::new(0);
static ORIG_PACKS_READS: AtomicUsize = AtomicUsize::new(0);
static MOD_PACKS_NT_READS: AtomicUsize = AtomicUsize::new(0);
static MOD_CD7A_NT_READS: AtomicUsize = AtomicUsize::new(0);
static ORIG_PACKS_NT_READS: AtomicUsize = AtomicUsize::new(0);

fn track_handle(h: HANDLE, tag: u8) {
    if h.is_null() || h == INVALID_HANDLE_VALUE || tag == 0 {
        return;
    }
    let hv = h as usize;
    let n = TRACK_SLOTS.load(Ordering::Acquire).min(MAX_TRACKED_HANDLES);
    for i in 0..n {
        if TRACK_HANDLE[i].load(Ordering::Relaxed) == 0 {
            if TRACK_HANDLE[i]
                .compare_exchange(0, hv, Ordering::AcqRel, Ordering::Relaxed)
                .is_ok()
            {
                TRACK_TAG[i].store(tag, Ordering::Release);
                return;
            }
        }
    }
    let idx = TRACK_SLOTS.fetch_add(1, Ordering::AcqRel);
    if idx < MAX_TRACKED_HANDLES {
        TRACK_TAG[idx].store(tag, Ordering::Release);
        TRACK_HANDLE[idx].store(hv, Ordering::Release);
    }
}

fn lookup_handle(h: HANDLE) -> u8 {
    if h.is_null() || h == INVALID_HANDLE_VALUE {
        return 0;
    }
    let hv = h as usize;
    let n = TRACK_SLOTS.load(Ordering::Acquire).min(MAX_TRACKED_HANDLES);
    for i in 0..n {
        if TRACK_HANDLE[i].load(Ordering::Relaxed) == hv {
            return TRACK_TAG[i].load(Ordering::Acquire);
        }
    }
    0
}

fn untrack_handle(h: HANDLE) {
    if h.is_null() || h == INVALID_HANDLE_VALUE {
        return;
    }
    let hv = h as usize;
    let n = TRACK_SLOTS.load(Ordering::Acquire).min(MAX_TRACKED_HANDLES);
    for i in 0..n {
        if TRACK_HANDLE[i].load(Ordering::Relaxed) == hv {
            TRACK_TAG[i].store(0, Ordering::Release);
            TRACK_HANDLE[i].store(0, Ordering::Release);
        }
    }
}

fn classify_rpf(lower: &[u16], redirected: bool) -> u8 {
    let packs = to_lower_utf16_backslash("\\packs.rpf");
    let common = to_lower_utf16_backslash("\\common.rpf");
    if lower.ends_with(&packs) {
        if redirected { 1 } else { 2 }
    } else if lower.ends_with(&common) {
        if redirected { 3 } else { 4 }
    } else if redirected {
        5
    } else {
        0
    }
}

fn log_line(msg: &str) {
    let Some(state) = STATE.get() else {
        return;
    };
    let Ok(mut guard) = state.log.lock() else {
        return;
    };
    if let Some(f) = guard.as_mut() {
        let _ = writeln!(f, "{msg}");
        let _ = f.flush();
    }
}

fn to_lower_utf16_backslash(s: &str) -> Vec<u16> {
    s.encode_utf16()
        .map(|c| {
            if c == b'/' as u16 {
                b'\\' as u16
            } else if c >= b'A' as u16 && c <= b'Z' as u16 {
                c + 32
            } else {
                c
            }
        })
        .collect()
}

fn collect_rpfs(root: &Path, dir: &Path, out: &mut Vec<ModEntry>) {
    let Ok(entries) = std::fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() {
            collect_rpfs(root, &path, out);
        } else if path
            .extension()
            .is_some_and(|e| e.eq_ignore_ascii_case("rpf"))
        {
            if let Ok(rel) = path.strip_prefix(root) {
                let rel_str = format!("\\{}", rel.to_string_lossy());
                let suffix_lower = to_lower_utf16_backslash(&rel_str);
                let target_wide: Vec<u16> = path
                    .as_os_str()
                    .encode_wide()
                    .chain(std::iter::once(0))
                    .collect();
                out.push(ModEntry {
                    suffix_lower,
                    target_wide,
                    target_display: path.display().to_string(),
                });
            }
        }
    }
}

unsafe fn utf16_slice<'a>(ptr: *const u16) -> &'a [u16] {
    let mut len = 0usize;
    while *ptr.add(len) != 0 {
        len += 1;
    }
    std::slice::from_raw_parts(ptr, len)
}

unsafe extern "system" fn hk_create_file_w(
    lp_file_name: *const u16,
    dw_desired_access: u32,
    mut dw_share_mode: u32,
    lp_security_attributes: *const c_void,
    dw_creation_disposition: u32,
    dw_flags_and_attributes: u32,
    h_template_file: HANDLE,
) -> HANDLE {
    let orig_addr = ORIG_CREATE_FILE_W.load(Ordering::Acquire);
    let orig: CreateFileWFn = std::mem::transmute(orig_addr);

    let mut chosen_ptr = lp_file_name;
    let mut track_tag: u8 = 0;
    let mut was_rpf = false;
    let mut path_str_opt: Option<String> = None;

    if !lp_file_name.is_null() && (dw_desired_access & (GENERIC_WRITE | GENERIC_ALL)) == 0 {
        let raw = utf16_slice(lp_file_name);
        // Fast check for `.rpf` suffix before allocating/lowercasing.
        if raw.len() > 4 {
            let tail = &raw[raw.len() - 4..];
            let is_rpf = tail[0] == b'.' as u16
                && (tail[1] == b'r' as u16 || tail[1] == b'R' as u16)
                && (tail[2] == b'p' as u16 || tail[2] == b'P' as u16)
                && (tail[3] == b'f' as u16 || tail[3] == b'F' as u16);

            if is_rpf {
                was_rpf = true;
                if let Some(state) = STATE.get() {
                    let lower: Vec<u16> = raw
                        .iter()
                        .map(|&c| {
                            if c == b'/' as u16 {
                                b'\\' as u16
                            } else if c >= b'A' as u16 && c <= b'Z' as u16 {
                                c + 32
                            } else {
                                c
                            }
                        })
                        .collect();
                    let path_str = String::from_utf16_lossy(raw);
                    let path_lower = path_str.replace('/', "\\").to_ascii_lowercase();
                    let count = LOGGED_OPENS.fetch_add(1, Ordering::Relaxed);
                    let mut redirected = false;
                    if count < 400 {
                        log_line(&format!("open {path_str}"));
                    }
                    if !path_lower.starts_with(&state.rpf_root_lower) {
                        for m in &state.mods {
                            if lower.ends_with(&m.suffix_lower) {
                                chosen_ptr = m.target_wide.as_ptr();
                                dw_share_mode |=
                                    FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE;
                                redirected = true;
                                log_line(&format!("  -> {}", m.target_display));
                                break;
                            }
                        }
                    }
                    track_tag = classify_rpf(&lower, redirected);
                    if track_tag != 0 {
                        path_str_opt = Some(path_str);
                    }
                }
            }
        }
    }

    let h = orig(
        chosen_ptr,
        dw_desired_access,
        dw_share_mode,
        lp_security_attributes,
        dw_creation_disposition,
        dw_flags_and_attributes,
        h_template_file,
    );
    if was_rpf && track_tag != 0 {
        if h == INVALID_HANDLE_VALUE {
            let err = GetLastError();
            log_line(&format!(
                "  open FAILED tag={track_tag} err={err} path={}",
                path_str_opt.as_deref().unwrap_or("?")
            ));
        } else {
            track_handle(h, track_tag);
            if track_tag == 1 || track_tag == 2 || track_tag == 3 {
                log_line(&format!(
                    "  handle={:p} tag={track_tag} access={:#x} flags={:#x}",
                    h, dw_desired_access, dw_flags_and_attributes
                ));
            }
        }
    }
    h
}

unsafe extern "system" fn hk_create_file_2(
    lp_file_name: *const u16,
    dw_desired_access: u32,
    mut dw_share_mode: u32,
    dw_creation_disposition: u32,
    p_create_ex_params: *mut c_void,
) -> HANDLE {
    let orig_addr = ORIG_CREATE_FILE_2.load(Ordering::Acquire);
    let orig: CreateFile2Fn = std::mem::transmute(orig_addr);

    let mut chosen_ptr = lp_file_name;
    let mut track_tag: u8 = 0;

    if !lp_file_name.is_null() && (dw_desired_access & (GENERIC_WRITE | GENERIC_ALL)) == 0 {
        let raw = utf16_slice(lp_file_name);
        if raw.len() > 4 {
            let tail = &raw[raw.len() - 4..];
            let is_rpf = tail[0] == b'.' as u16
                && (tail[1] == b'r' as u16 || tail[1] == b'R' as u16)
                && (tail[2] == b'p' as u16 || tail[2] == b'P' as u16)
                && (tail[3] == b'f' as u16 || tail[3] == b'F' as u16);
            if is_rpf {
                if let Some(state) = STATE.get() {
                    let lower: Vec<u16> = raw
                        .iter()
                        .map(|&c| {
                            if c == b'/' as u16 {
                                b'\\' as u16
                            } else if c >= b'A' as u16 && c <= b'Z' as u16 {
                                c + 32
                            } else {
                                c
                            }
                        })
                        .collect();
                    let path_str = String::from_utf16_lossy(raw);
                    let path_lower = path_str.replace('/', "\\").to_ascii_lowercase();
                    log_line(&format!("open2 {path_str}"));
                    let mut redirected = false;
                    if !path_lower.starts_with(&state.rpf_root_lower) {
                        for m in &state.mods {
                            if lower.ends_with(&m.suffix_lower) {
                                chosen_ptr = m.target_wide.as_ptr();
                                dw_share_mode |=
                                    FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE;
                                redirected = true;
                                log_line(&format!("  ->2 {}", m.target_display));
                                break;
                            }
                        }
                    }
                    track_tag = classify_rpf(&lower, redirected);
                }
            }
        }
    }

    let h = orig(
        chosen_ptr,
        dw_desired_access,
        dw_share_mode,
        dw_creation_disposition,
        p_create_ex_params,
    );
    if track_tag != 0 && h != INVALID_HANDLE_VALUE {
        track_handle(h, track_tag);
        log_line(&format!("  handle2={:p} tag={track_tag}", h));
    }
    h
}

unsafe extern "system" fn hk_reopen_file(
    h_original_file: HANDLE,
    dw_desired_access: u32,
    dw_share_mode: u32,
    dw_flags_and_attributes: u32,
) -> HANDLE {
    let orig_addr = ORIG_REOPEN_FILE.load(Ordering::Acquire);
    let orig: ReOpenFileFn = std::mem::transmute(orig_addr);
    let h = orig(
        h_original_file,
        dw_desired_access,
        dw_share_mode,
        dw_flags_and_attributes,
    );
    let tag = lookup_handle(h_original_file);
    if tag != 0 {
        if h == INVALID_HANDLE_VALUE {
            log_line(&format!("reopen {:p} tag={tag} FAILED err={}", h_original_file, GetLastError()));
        } else {
            track_handle(h, tag);
            log_line(&format!("reopen {:p} -> {:p} tag={tag} flags={:#x}", h_original_file, h, dw_flags_and_attributes));
        }
    }
    h
}

unsafe extern "system" fn hk_read_file(
    h_file: HANDLE,
    lp_buffer: *mut c_void,
    n_bytes: u32,
    lp_bytes_read: *mut u32,
    lp_overlapped: *mut OVERLAPPED,
) -> i32 {
    let tag = lookup_handle(h_file);
    if tag != 0 {
        let off = if !lp_overlapped.is_null() {
            let ov = &*lp_overlapped;
            ((ov.Anonymous.Anonymous.OffsetHigh as u64) << 32) | (ov.Anonymous.Anonymous.Offset as u64)
        } else {
            let mut pos: i64 = 0;
            SetFilePointerEx(h_file, 0, &mut pos, FILE_CURRENT);
            pos as u64
        };
        match tag {
            1 => {
                let n = MOD_PACKS_READS.fetch_add(1, Ordering::Relaxed);
                if n < 80 || (n < 5000 && (off == 0 || off >= 0x11a070000)) || (n % 10000 == 0) {
                    if off >= 0x11a070000 {
                        let c = MOD_CD7A_READS.fetch_add(1, Ordering::Relaxed);
                        if c < 250 {
                            log_line(&format!("read mod:packs #{n} (cd7a#{c}) off={off:#x} len={n_bytes:#x}"));
                        }
                    } else {
                        log_line(&format!("read mod:packs #{n} off={off:#x} len={n_bytes:#x}"));
                    }
                }
            }
            2 | 4 => {
                let n = ORIG_PACKS_READS.fetch_add(1, Ordering::Relaxed);
                if n < 150 || (n % 5000 == 0) {
                    log_line(&format!("WARN read ORIG tag={tag} #{n} off={off:#x} len={n_bytes:#x}"));
                }
            }
            3 => {
                let n = MOD_COMMON_READS.fetch_add(1, Ordering::Relaxed);
                if n < 40 {
                    log_line(&format!("read mod:common #{n} off={off:#x} len={n_bytes:#x}"));
                }
            }
            _ => {}
        }
    }
    let orig_addr = ORIG_READ_FILE.load(Ordering::Acquire);
    let orig: ReadFileFn = std::mem::transmute(orig_addr);
    orig(h_file, lp_buffer, n_bytes, lp_bytes_read, lp_overlapped)
}

unsafe extern "system" fn hk_close_handle(h_object: HANDLE) -> i32 {
    untrack_handle(h_object);
    let orig_addr = ORIG_CLOSE_HANDLE.load(Ordering::Acquire);
    let orig: CloseHandleFn = std::mem::transmute(orig_addr);
    orig(h_object)
}

unsafe extern "system" fn hk_duplicate_handle(
    h_source_process: HANDLE,
    h_source_handle: HANDLE,
    h_target_process: HANDLE,
    lp_target_handle: *mut HANDLE,
    dw_desired_access: u32,
    b_inherit_handle: i32,
    dw_options: u32,
) -> i32 {
    let orig_addr = ORIG_DUPLICATE_HANDLE.load(Ordering::Acquire);
    let orig: DuplicateHandleFn = std::mem::transmute(orig_addr);
    let ok = orig(
        h_source_process,
        h_source_handle,
        h_target_process,
        lp_target_handle,
        dw_desired_access,
        b_inherit_handle,
        dw_options,
    );
    if ok != 0 && !lp_target_handle.is_null() {
        let tag = lookup_handle(h_source_handle);
        if tag != 0 {
            let dst = *lp_target_handle;
            track_handle(dst, tag);
            log_line(&format!("dup {:p} -> {:p} tag={tag}", h_source_handle, dst));
        }
    }
    ok
}

unsafe extern "system" fn hk_nt_read_file(
    file_handle: HANDLE,
    event: HANDLE,
    apc_routine: *mut c_void,
    apc_context: *mut c_void,
    io_status_block: *mut c_void,
    buffer: *mut c_void,
    length: u32,
    byte_offset: *const i64,
    key: *const u32,
) -> i32 {
    let tag = lookup_handle(file_handle);
    if tag != 0 {
        let off = if !byte_offset.is_null() {
            *byte_offset as u64
        } else {
            0
        };
        match tag {
            1 => {
                let n = MOD_PACKS_NT_READS.fetch_add(1, Ordering::Relaxed);
                if n < 30 || off >= 0x11a070000 || (n % 50000 == 0) {
                    if off >= 0x11a070000 {
                        let c = MOD_CD7A_NT_READS.fetch_add(1, Ordering::Relaxed);
                        if c < 100 {
                            log_line(&format!("ntread mod:packs #{n} (cd7a#{c}) off={off:#x} len={length:#x}"));
                        }
                    } else {
                        log_line(&format!("ntread mod:packs #{n} off={off:#x} len={length:#x}"));
                    }
                }
            }
            2 | 4 => {
                let n = ORIG_PACKS_NT_READS.fetch_add(1, Ordering::Relaxed);
                if n < 100 || (n % 10000 == 0) {
                    log_line(&format!("WARN ntread ORIG tag={tag} #{n} off={off:#x} len={length:#x}"));
                }
            }
            _ => {}
        }
    }
    let orig_addr = ORIG_NT_READ_FILE.load(Ordering::Acquire);
    let orig: NtReadFileFn = std::mem::transmute(orig_addr);
    orig(
        file_handle,
        event,
        apc_routine,
        apc_context,
        io_status_block,
        buffer,
        length,
        byte_offset,
        key,
    )
}

unsafe fn patch_signature_check(base: *mut u8) {
    let dos = &*(base as *const IMAGE_DOS_HEADER);
    if dos.e_magic != 0x5A4D {
        log_line("patch_signature_check: invalid DOS magic");
        return;
    }
    let nt = &*(base.add(dos.e_lfanew as usize) as *const IMAGE_NT_HEADERS64);
    if nt.Signature != 0x0000_4550 {
        log_line("patch_signature_check: invalid NT signature");
        return;
    }
    let sec_ptr = (nt as *const IMAGE_NT_HEADERS64 as *const u8)
        .add(std::mem::size_of::<u32>() + std::mem::size_of::<windows_sys::Win32::System::Diagnostics::Debug::IMAGE_FILE_HEADER>() + nt.FileHeader.SizeOfOptionalHeader as usize)
        as *const IMAGE_SECTION_HEADER;
    let sections = std::slice::from_raw_parts(sec_ptr, nt.FileHeader.NumberOfSections as usize);

    let mut hits = 0usize;
    let mut hit_rva = 0usize;

    for sec in sections {
        if (sec.Characteristics & IMAGE_SCN_MEM_EXECUTE) == 0 {
            continue;
        }
        let vsize = unsafe { sec.Misc.VirtualSize } as usize;
        let len = vsize.min(sec.SizeOfRawData as usize);
        if len < SIG_CHECK_PAT.len() {
            continue;
        }
        let slice = std::slice::from_raw_parts(base.add(sec.VirtualAddress as usize), len);
        for i in 0..=len - SIG_CHECK_PAT.len() {
            if slice[i..i + SIG_CHECK_PAT.len()] == SIG_CHECK_PAT {
                hit_rva = sec.VirtualAddress as usize + i;
                hits += 1;
            }
        }
    }

    if hits != 1 {
        log_line(&format!(
            "archive signature switch: expected 1 hit, found {hits} (not patched)"
        ));
        return;
    }

    let patch_addr = base.add(hit_rva + 5);
    let mut old_prot: u32 = 0;
    if VirtualProtect(
        patch_addr.cast(),
        PATCH_XOR_DL_NOP.len(),
        PAGE_EXECUTE_READWRITE,
        &mut old_prot,
    ) == 0
    {
        log_line("archive signature switch: VirtualProtect failed");
        return;
    }
    std::ptr::copy_nonoverlapping(
        PATCH_XOR_DL_NOP.as_ptr(),
        patch_addr,
        PATCH_XOR_DL_NOP.len(),
    );
    VirtualProtect(
        patch_addr.cast(),
        PATCH_XOR_DL_NOP.len(),
        old_prot,
        &mut old_prot,
    );
    FlushInstructionCache(GetCurrentProcess(), patch_addr.cast(), PATCH_XOR_DL_NOP.len());
    log_line(&format!(
        "archive signature check OFF at RVA {:#x} ({:p})",
        hit_rva, patch_addr
    ));
}

unsafe extern "system" fn on_dll_notification(
    reason: u32,
    data: *const LdrDllLoadedNotificationData,
    _ctx: *mut c_void,
) {
    if reason != 1 || data.is_null() || PATCHED_IMAGE.load(Ordering::Acquire) {
        return;
    }
    let d = &*data;
    if d.base_dll_name.is_null() || d.size_of_image < (64u32 << 20) {
        return;
    }
    let name_us = &*d.base_dll_name;
    if name_us.buffer.is_null() || name_us.length == 0 {
        return;
    }
    let slice = std::slice::from_raw_parts(name_us.buffer, name_us.length as usize / 2);
    let name = String::from_utf16_lossy(slice);
    let lower = name.to_ascii_lowercase();
    if lower.starts_with("darner-image-")
        || lower.starts_with("victory-image-")
        || lower.starts_with("larp-image-")
    {
        if !PATCHED_IMAGE.swap(true, Ordering::AcqRel) {
            log_line(&format!(
                "game image loaded: {name} at {:p} (size={:#x})",
                d.dll_base, d.size_of_image
            ));
            patch_signature_check(d.dll_base.cast());
        }
    }
}

unsafe fn init_loader(inst: HINSTANCE) {
    let mut buf = [0u16; MAX_PATH as usize];
    let n = GetModuleFileNameW(inst, buf.as_mut_ptr(), MAX_PATH) as usize;
    let dll_path = PathBuf::from(String::from_utf16_lossy(&buf[..n]));
    let dll_dir = dll_path.parent().unwrap_or_else(|| Path::new("."));
    let rpf_dir = dll_dir.join("rpf");
    let log_path = dll_dir.join("darner_rpf_mods.log");
    let dstorage_flag = dll_dir.join("enable_dstorage_log.txt");
    if dstorage_flag.exists() {
        let dstorage_log_path = dll_dir.join("dstorage.log");
        std::env::set_var("DARNER_DSTORAGE_LOG", &dstorage_log_path);
    }

    let log_file = OpenOptions::new()
        .create(true)
        .write(true)
        .truncate(true)
        .open(&log_path)
        .ok();

    let mut mods = Vec::new();
    collect_rpfs(&rpf_dir, &rpf_dir, &mut mods);
    // Longest paths first so nested or specific paths match cleanly.
    mods.sort_by(|a, b| b.suffix_lower.len().cmp(&a.suffix_lower.len()));

    let rpf_root_lower = rpf_dir
        .to_string_lossy()
        .replace('/', "\\")
        .to_ascii_lowercase();

    let _ = STATE.set(State {
        rpf_root_lower,
        mods,
        log: Mutex::new(log_file),
    });

    if let Some(st) = STATE.get() {
        log_line(&format!(
            "darner_rpf_mods initialized: {} rebuilt .rpf under {}",
            st.mods.len(),
            rpf_dir.display()
        ));
        for m in &st.mods {
            log_line(&format!("  mod: {}", m.target_display));
        }
    }

    // Hook kernelbase APIs via MinHook so both Darner Win32 I/O and DirectStorage open_file / reads are tracked and redirected.
    let kb = GetModuleHandleA(b"kernelbase.dll\0".as_ptr());
    if !kb.is_null() {
        let install_hook = |module: *mut c_void, name: &[u8], label: &str, detour: *mut c_void, slot: &AtomicUsize| {
            if let Some(target) = GetProcAddress(module as _, name.as_ptr()) {
                let target_ptr = target as *mut c_void;
                match MinHook::create_hook(target_ptr, detour) {
                    Ok(trampoline) => {
                        slot.store(trampoline as usize, Ordering::Release);
                        if let Err(e) = MinHook::enable_hook(target_ptr) {
                            log_line(&format!("MinHook enable {label} failed: {e:?}"));
                        } else {
                            log_line(&format!("{label} hooked at {:p}", target_ptr));
                        }
                    }
                    Err(e) => {
                        log_line(&format!("MinHook create_hook {label} failed: {e:?}"));
                    }
                }
            } else {
                log_line(&format!("{label} not found"));
            }
        };
        install_hook(kb as _, b"CreateFileW\0", "CreateFileW", hk_create_file_w as *mut c_void, &ORIG_CREATE_FILE_W);
        install_hook(kb as _, b"CreateFile2\0", "CreateFile2", hk_create_file_2 as *mut c_void, &ORIG_CREATE_FILE_2);
        install_hook(kb as _, b"ReOpenFile\0", "ReOpenFile", hk_reopen_file as *mut c_void, &ORIG_REOPEN_FILE);
        install_hook(kb as _, b"ReadFile\0", "ReadFile", hk_read_file as *mut c_void, &ORIG_READ_FILE);
        install_hook(kb as _, b"CloseHandle\0", "CloseHandle", hk_close_handle as *mut c_void, &ORIG_CLOSE_HANDLE);
        install_hook(kb as _, b"DuplicateHandle\0", "DuplicateHandle", hk_duplicate_handle as *mut c_void, &ORIG_DUPLICATE_HANDLE);
        let ntdll_h = GetModuleHandleA(b"ntdll.dll\0".as_ptr());
        if !ntdll_h.is_null() {
            install_hook(ntdll_h as _, b"NtReadFile\0", "NtReadFile", hk_nt_read_file as *mut c_void, &ORIG_NT_READ_FILE);
        }
    } else {
        log_line("kernelbase.dll not loaded");
    }

    // Register before the runtime maps the title image.
    let ntdll = GetModuleHandleA(b"ntdll.dll\0".as_ptr());
    if !ntdll.is_null() {
        if let Some(reg_ptr) = GetProcAddress(ntdll, b"LdrRegisterDllNotification\0".as_ptr()) {
            let reg: LdrRegisterDllNotificationFn = std::mem::transmute(reg_ptr);
            let mut cookie: *mut c_void = std::ptr::null_mut();
            let status = reg(0, on_dll_notification, std::ptr::null_mut(), &mut cookie);
            log_line(&format!("LdrRegisterDllNotification status={status:#x}"));
        }
    }
}

#[no_mangle]
pub unsafe extern "system" fn DllMain(
    inst: HINSTANCE,
    reason: u32,
    _reserved: *mut c_void,
) -> i32 {
    if reason == DLL_PROCESS_ATTACH {
        DisableThreadLibraryCalls(inst);
        init_loader(inst);
    }
    1
}
