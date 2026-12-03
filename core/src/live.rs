//! The real collaborators of the policy: v2rayN, running processes and the old exe for rare heavy work.
use crate::policy::Hooks;
use std::io::Read;
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

const NO_WINDOW: u32 = 0x0800_0000;

/// The old Python exe: YG_OLD_EXE, else Yaytsegate.exe next to the core.
pub fn old_exe() -> Option<PathBuf> {
    if let Some(path) = std::env::var_os("YG_OLD_EXE") {
        return Some(PathBuf::from(path));
    }
    let here = std::env::current_exe().ok()?;
    let candidate = here.parent()?.join("Yaytsegate.exe");
    candidate.is_file().then_some(candidate)
}

/// A command for the old exe (in development YG_OLD_SCRIPT is put first: python + settings_app.py).
pub fn old_command() -> Option<Command> {
    let mut command = Command::new(old_exe()?);
    if let Some(script) = std::env::var_os("YG_OLD_SCRIPT") {
        command.arg(script);
    }
    Some(command)
}

/// Run the old exe with arguments; its answer is the first line it writes. Err holds what it said.
pub fn ask_old(args: &[&str], limit: Duration) -> Result<String, String> {
    let mut command = old_command().ok_or("Yaytsegate.exe not found")?;
    command.args(args).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped()).creation_flags(NO_WINDOW);
    let mut child = command.spawn().map_err(|error| error.to_string())?;
    let started = Instant::now();
    let status = loop {
        if let Some(status) = child.try_wait().map_err(|error| error.to_string())? {
            break status;
        }
        if started.elapsed() > limit {
            let _ = child.kill();
            return Err("timed out".into());
        }
        std::thread::sleep(Duration::from_millis(50));
    };
    let mut out = String::new();
    let mut err = String::new();
    if let Some(mut pipe) = child.stdout.take() {
        let _ = pipe.read_to_string(&mut out);
    }
    if let Some(mut pipe) = child.stderr.take() {
        let _ = pipe.read_to_string(&mut err);
    }
    if status.success() {
        Ok(out.lines().next().unwrap_or("").trim().to_string())
    } else {
        let err = err.trim();
        Err(if err.is_empty() { format!("exit {status}") } else { err.to_string() })
    }
}

/// Hooks for v2rayN. The v2rayN folder is looked up again at most every 30 s.
pub fn v2rayn(data: &Path) -> Hooks {
    let root: Arc<Mutex<(Option<Instant>, Option<PathBuf>)>> = Arc::new(Mutex::new((None, None)));
    let find = {
        let data = data.to_path_buf();
        move || -> Option<PathBuf> {
            let mut root = root.lock().unwrap();
            if root.0.is_none_or(|moment| moment.elapsed() > Duration::from_secs(30)) {
                *root = (Some(Instant::now()), crate::v2rayn::root(&data));
            }
            root.1.clone()
        }
    };
    let find = Arc::new(find);
    let (port_root, selected_root) = (find.clone(), find.clone());
    let data_dir = data.to_path_buf();
    Hooks {
        proxy_port: Box::new(move || port_root().and_then(|root| crate::v2rayn::proxy_port(&root))),
        selected: Box::new(move || {
            let root = selected_root()?;
            if crate::v2rayn::running(&root) { crate::v2rayn::selected(&root) } else { None }
        }),
        port_alive: Box::new(crate::v2rayn::port_alive),
        prepare: Box::new(|profile| ask_old(&["--switch", profile.unwrap_or("-")], Duration::from_secs(60)).map(|_| ())),
        private_exe: Box::new(|name| {
            ask_old(&["--private-exe", name], Duration::from_secs(20)).ok().filter(|path| !path.is_empty())
        }),
        running: Box::new(|| crate::procs::list().into_iter().map(|p| p.name.to_lowercase()).collect()),
        zoned: Box::new(move |pid| crate::policy::zoned(&data_dir, pid)),
    }
}
