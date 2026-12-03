//! What the core needs to know about v2rayN (clients.V2rayN, catalog.selected, gate.configs/root).
use serde_json::Value;
use std::path::{Path, PathBuf};

pub const EXE: &str = "v2rayN.exe";

/// v2rayN's settings folder: next to the exe, or %LOCALAPPDATA%\v2rayN\guiConfigs for v2rayN 7.
pub fn configs(root: &Path) -> PathBuf {
    let own = root.join("guiConfigs");
    if own.join("guiNDB.db").is_file() {
        return own;
    }
    if let Some(local) = std::env::var_os("LOCALAPPDATA") {
        let local = PathBuf::from(local).join("v2rayN").join("guiConfigs");
        if local.join("guiNDB.db").is_file() {
            return local;
        }
    }
    own
}

pub fn valid(root: &Path) -> bool {
    root.is_absolute() && root.join(EXE).is_file() && configs(root).join("guiNDB.db").is_file()
}

/// The v2rayN folder: the one the app remembered (v2ray-path.txt), else the folder of a running v2rayN.
pub fn root(data: &Path) -> Option<PathBuf> {
    if let Ok(text) = std::fs::read_to_string(data.join("v2ray-path.txt")) {
        let root = PathBuf::from(text.trim().trim_start_matches('\u{feff}'));
        if valid(&root) {
            return Some(root);
        }
    }
    crate::procs::list().into_iter()
        .filter(|p| p.name.eq_ignore_ascii_case(EXE))
        .filter_map(|p| crate::owner::image_path(p.pid))
        .map(|path| PathBuf::from(path).parent().map(Path::to_path_buf).unwrap_or_default())
        .find(|root| valid(root))
}

type Parsed = (PathBuf, Option<std::time::SystemTime>, Option<Value>);
static SETTINGS: std::sync::Mutex<Option<Parsed>> = std::sync::Mutex::new(None);

/// guiNConfig.json, parsed again only when the file changes.
fn settings(root: &Path) -> Option<Value> {
    let path = configs(root).join("guiNConfig.json");
    let stamp = std::fs::metadata(&path).and_then(|meta| meta.modified()).ok();
    let mut cache = SETTINGS.lock().unwrap();
    if let Some((cached, when, value)) = &*cache {
        if *cached == path && *when == stamp && stamp.is_some() {
            return value.clone();
        }
    }
    let value = std::fs::read(&path).ok().and_then(|bytes| {
        let text = String::from_utf8_lossy(&bytes).into_owned();
        serde_json::from_str(text.trim_start_matches('\u{feff}')).ok()
    });
    *cache = Some((path, stamp, value.clone()));
    value
}

/// The active server's id (IndexId).
pub fn selected(root: &Path) -> Option<String> {
    settings(root)?.get("IndexId")?.as_str().filter(|id| !id.is_empty()).map(str::to_string)
}

/// v2rayN's local proxy port (Inbound[0].LocalPort).
pub fn proxy_port(root: &Path) -> Option<u16> {
    let config = settings(root)?;
    let inbound = config.get("Inbound").or_else(|| config.get("inbound"))?;
    inbound.get(0)?.get("LocalPort")?.as_u64().filter(|&p| p > 0 && p < 65536).map(|p| p as u16)
}

static LAST_PID: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);

/// v2rayN from `root` is running. The last pid is checked first (one OpenProcess), the full process
/// list only when it is gone.
pub fn running(root: &Path) -> bool {
    use std::sync::atomic::Ordering;
    let expected = crate::rules::normcase(&root.join(EXE).to_string_lossy());
    let ours = |pid: u32| crate::owner::image_path(pid).map(|path| crate::rules::normcase(&path)) == Some(expected.clone());
    let last = LAST_PID.load(Ordering::Relaxed);
    if last != 0 && ours(last) {
        return true;
    }
    let found = crate::procs::list().into_iter()
        .filter(|p| p.name.eq_ignore_ascii_case(EXE))
        .find(|p| ours(p.pid))
        .map_or(0, |p| p.pid);
    LAST_PID.store(found, Ordering::Relaxed);
    found != 0
}

pub fn port_alive(port: u16) -> bool {
    let address = std::net::SocketAddr::from(([127, 0, 0, 1], port));
    std::net::TcpStream::connect_timeout(&address, std::time::Duration::from_millis(400)).is_ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_selected_and_port() {
        let root = std::env::temp_dir().join(format!("ygcore-v2-{}", std::process::id()));
        std::fs::create_dir_all(root.join("guiConfigs")).unwrap();
        std::fs::write(root.join(EXE), b"").unwrap();
        std::fs::write(root.join("guiConfigs").join("guiNDB.db"), b"").unwrap();
        std::fs::write(root.join("guiConfigs").join("guiNConfig.json"),
                       "\u{feff}{\"IndexId\":\"abc\",\"Inbound\":[{\"LocalPort\":10808}]}").unwrap();
        assert!(valid(&root));
        assert_eq!(selected(&root).as_deref(), Some("abc"));
        assert_eq!(proxy_port(&root), Some(10808));
        let _ = std::fs::remove_dir_all(root);
    }
}
