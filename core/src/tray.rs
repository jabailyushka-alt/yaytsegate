//! The tray icon of the core: the old tray's menu (settings, rules, update, turn off) and balloons.
use std::os::windows::process::CommandExt;
use std::path::PathBuf;
use std::process::Command;
use std::sync::atomic::{AtomicIsize, Ordering};
use std::sync::{Arc, Mutex, OnceLock};

#[derive(Clone, Debug)]
pub enum Click {
    Nothing,
    Open { browser: String, url: String },
    InstallUpdate,
}

#[derive(Default)]
pub struct Shared {
    pub update: Mutex<Option<String>>,
    balloons: Mutex<Vec<(String, String, Click)>>,
    last_click: Mutex<Option<Click>>,
    window: AtomicIsize,
    pub data: PathBuf,
}

static SHARED: OnceLock<Arc<Shared>> = OnceLock::new();

const WM_TRAY: u32 = 0x8000 + 1;
const WM_BALLOON: u32 = 0x8000 + 2;

#[repr(C)]
struct NotifyIcon {
    size: u32,
    window: isize,
    id: u32,
    flags: u32,
    callback: u32,
    icon: isize,
    tip: [u16; 128],
    state: u32,
    state_mask: u32,
    info: [u16; 256],
    timeout: u32,
    info_title: [u16; 64],
    info_flags: u32,
    guid: [u8; 16],
    balloon_icon: isize,
}

#[repr(C)]
struct WindowClass {
    size: u32,
    style: u32,
    procedure: extern "system" fn(isize, u32, usize, isize) -> isize,
    class_extra: i32,
    window_extra: i32,
    instance: isize,
    icon: isize,
    cursor: isize,
    background: isize,
    menu_name: *const u16,
    class_name: *const u16,
    small_icon: isize,
}

#[repr(C)]
struct Point {
    x: i32,
    y: i32,
}

#[link(name = "user32")]
extern "system" {
    fn RegisterClassExW(class: *const WindowClass) -> u16;
    fn CreateWindowExW(ex: u32, class: *const u16, name: *const u16, style: u32, x: i32, y: i32, w: i32, h: i32,
                       parent: isize, menu: isize, instance: isize, param: isize) -> isize;
    fn DefWindowProcW(window: isize, message: u32, w: usize, l: isize) -> isize;
    fn GetMessageW(message: *mut [u8; 64], window: isize, min: u32, max: u32) -> i32;
    fn TranslateMessage(message: *const [u8; 64]) -> i32;
    fn DispatchMessageW(message: *const [u8; 64]) -> isize;
    fn PostMessageW(window: isize, message: u32, w: usize, l: isize) -> i32;
    fn RegisterWindowMessageW(name: *const u16) -> u32;
    fn CreatePopupMenu() -> isize;
    fn AppendMenuW(menu: isize, flags: u32, id: usize, text: *const u16) -> i32;
    fn TrackPopupMenu(menu: isize, flags: u32, x: i32, y: i32, reserved: i32, window: isize, rect: isize) -> i32;
    fn DestroyMenu(menu: isize) -> i32;
    fn GetCursorPos(point: *mut Point) -> i32;
    fn SetForegroundWindow(window: isize) -> i32;
    fn LoadIconW(instance: isize, name: usize) -> isize;
    fn LoadImageW(instance: isize, name: usize, kind: u32, width: i32, height: i32, flags: u32) -> isize;
    fn GetSystemMetrics(index: i32) -> i32;
}
#[link(name = "kernel32")]
extern "system" {
    fn GetModuleHandleW(name: *const u16) -> isize;
}
#[link(name = "shell32")]
extern "system" {
    fn Shell_NotifyIconW(message: u32, data: *mut NotifyIcon) -> i32;
    fn ExtractIconExW(file: *const u16, index: i32, large: *mut isize, small: *mut isize, count: u32) -> u32;
}

fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain(Some(0)).collect()
}

fn copy(target: &mut [u16], text: &str) {
    let units: Vec<u16> = text.encode_utf16().take(target.len() - 1).collect();
    target[..units.len()].copy_from_slice(&units);
    target[units.len()] = 0;
}

fn english() -> bool {
    SHARED.get().is_some_and(|shared| crate::policy::english(&shared.data))
}

fn tr(russian: &str, english_text: &str) -> String {
    if english() { english_text.into() } else { russian.into() }
}

fn icon() -> isize {
    unsafe {
        let own = LoadImageW(GetModuleHandleW(std::ptr::null()), 1, 1, GetSystemMetrics(49), GetSystemMetrics(50), 0);
        if own != 0 {
            return own;
        }
    }
    if let Some(exe) = crate::live::old_exe() {
        let (mut large, mut small) = (0isize, 0isize);
        let path = wide(&exe.to_string_lossy());
        if unsafe { ExtractIconExW(path.as_ptr(), 0, &mut large, &mut small, 1) } > 0 && small != 0 {
            return small;
        }
    }
    unsafe { LoadIconW(0, 32512) }
}

fn base(window: isize) -> NotifyIcon {
    let mut data: NotifyIcon = unsafe { std::mem::zeroed() };
    data.size = std::mem::size_of::<NotifyIcon>() as u32;
    data.window = window;
    data.id = 1;
    data
}

fn add(window: isize) {
    let mut data = base(window);
    data.flags = 0x1 | 0x2 | 0x4; // message, icon, tip
    data.callback = WM_TRAY;
    data.icon = icon();
    copy(&mut data.tip, "Яйцегейт");
    unsafe { Shell_NotifyIconW(0, &mut data) }; // NIM_ADD
}

pub fn remove() {
    if let Some(shared) = SHARED.get() {
        let mut data = base(shared.window.load(Ordering::Relaxed));
        unsafe { Shell_NotifyIconW(2, &mut data) }; // NIM_DELETE
    }
}

/// Spawn the old exe with arguments, without waiting.
pub fn old(args: &[&str], breakaway: bool) {
    let Some(mut command) = crate::live::old_command() else { return };
    command.args(args);
    if breakaway && command.creation_flags(0x0100_0000).spawn().is_ok() {
        return;
    }
    let Some(mut command) = crate::live::old_command() else { return };
    let _ = command.args(args).spawn();
}

fn show_menu(window: isize) {
    let Some(shared) = SHARED.get() else { return };
    let rules = crate::rules::load(&shared.data);
    unsafe {
        let menu = CreatePopupMenu();
        AppendMenuW(menu, 0, 1, wide(&tr("Открыть настройки", "Open settings")).as_ptr());
        let sub = CreatePopupMenu();
        for (index, rule) in rules.iter().enumerate().take(200) {
            AppendMenuW(sub, 0, 100 + index, wide(&rule.name.replace('&', "&&")).as_ptr());
        }
        if rules.is_empty() {
            AppendMenuW(sub, 0x1 | 0x2, 0, wide(&tr("Нет правил", "No rules")).as_ptr()); // grayed
        }
        AppendMenuW(menu, 0x10, sub as usize, wide(&tr("Правила", "Rules")).as_ptr()); // MF_POPUP
        if let Some(version) = shared.update.lock().unwrap().clone() {
            let text = tr(&format!("Перезапустить и обновить до {version}"), &format!("Restart and update to {version}"));
            AppendMenuW(menu, 0, 2, wide(&text).as_ptr());
        }
        AppendMenuW(menu, 0x800, 0, std::ptr::null()); // separator
        AppendMenuW(menu, 0, 3, wide(&tr("Выключить Яйцегейт", "Turn Yaytsegate off")).as_ptr());
        let mut point = Point { x: 0, y: 0 };
        GetCursorPos(&mut point);
        SetForegroundWindow(window);
        let chosen = TrackPopupMenu(menu, 0x100 | 0x8, point.x, point.y, 0, window, 0); // RETURNCMD | RIGHTBUTTON
        PostMessageW(window, 0, 0, 0);
        DestroyMenu(menu);
        match chosen {
            1 => old(&[], false),
            2 => old(&["--core-task", "install-update"], false),
            3 => turn_off(),
            id if id >= 100 => {
                if let Some(rule) = rules.get(id as usize - 100) {
                    old(&["--open-rule", &rule.id], false);
                }
            }
            _ => {}
        }
    }
}

fn turn_off() {
    std::thread::spawn(|| {
        let asked = crate::live::ask_old(&["--core-task", "confirm-off"], std::time::Duration::from_secs(600));
        if asked.as_deref() == Ok("off") {
            // Away from the scheduled task's job: turning off stops that task, and the core with it.
            old(&["--turn-off"], true);
            remove();
        }
    });
}

fn clicked(click: Click) {
    match click {
        Click::Open { browser, url } => {
            let _ = Command::new(browser).arg(url).creation_flags(0).spawn();
        }
        Click::InstallUpdate => old(&["--core-task", "install-update"], false),
        Click::Nothing => {}
    }
}

extern "system" fn procedure(window: isize, message: u32, w: usize, l: isize) -> isize {
    static RECREATED: OnceLock<u32> = OnceLock::new();
    let recreated = *RECREATED.get_or_init(|| unsafe { RegisterWindowMessageW(wide("TaskbarCreated").as_ptr()) });
    if message == recreated {
        add(window);
        return 0;
    }
    match message {
        WM_TRAY => {
            match (l & 0xFFFF) as u32 {
                0x202 => old(&[], false),                    // left click: the window
                0x205 | 0x7B => show_menu(window),           // right click / context menu
                0x405 => {                                   // balloon clicked
                    if let Some(click) = SHARED.get().and_then(|s| s.last_click.lock().unwrap().take()) {
                        clicked(click);
                    }
                }
                _ => {}
            }
            0
        }
        WM_BALLOON => {
            let Some(shared) = SHARED.get() else { return 0 };
            let items = std::mem::take(&mut *shared.balloons.lock().unwrap());
            if let Some((title, text, click)) = items.into_iter().last() {
                let mut data = base(window);
                data.flags = 0x10; // NIF_INFO
                copy(&mut data.info_title, &title);
                copy(&mut data.info, &text);
                data.info_flags = 0x1; // NIIF_INFO
                *shared.last_click.lock().unwrap() = Some(click);
                unsafe { Shell_NotifyIconW(1, &mut data) }; // NIM_MODIFY
            }
            0
        }
        _ => unsafe { DefWindowProcW(window, message, w, l) },
    }
}

impl Shared {
    /// Show a balloon; clicking it does `click`.
    pub fn balloon(&self, title: &str, text: &str, click: Click) {
        self.balloons.lock().unwrap().push((title.into(), text.into(), click));
        let window = self.window.load(Ordering::Relaxed);
        if window != 0 {
            unsafe { PostMessageW(window, WM_BALLOON, 0, 0) };
        }
    }
}

/// Start the tray on its own thread.
pub fn start(data: PathBuf) -> Arc<Shared> {
    let shared = Arc::new(Shared { data, ..Default::default() });
    let _ = SHARED.set(shared.clone());
    std::thread::Builder::new().name("tray".into()).spawn(|| unsafe {
        let name = wide("YaytsegateCoreTray");
        let class = WindowClass { size: std::mem::size_of::<WindowClass>() as u32, style: 0, procedure,
            class_extra: 0, window_extra: 0, instance: 0, icon: 0, cursor: 0, background: 0,
            menu_name: std::ptr::null(), class_name: name.as_ptr(), small_icon: 0 };
        RegisterClassExW(&class);
        let window = CreateWindowExW(0, name.as_ptr(), name.as_ptr(), 0, 0, 0, 0, 0, 0, 0, 0, 0);
        if let Some(shared) = SHARED.get() {
            shared.window.store(window, Ordering::Relaxed);
        }
        add(window);
        let mut message = [0u8; 64];
        while GetMessageW(&mut message, 0, 0, 0) > 0 {
            TranslateMessage(&message);
            DispatchMessageW(&message);
        }
    }).expect("tray thread");
    shared
}
