//! Files shared with the old Python app in %LOCALAPPDATA%\Yaytsegate (same names, same JSON).
use serde_json::Value;
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};

pub const APP_ID: &str = "Yaytsegate";

/// The data folder: %LOCALAPPDATA%\Yaytsegate (like product.data_dir()).
pub fn env_dir() -> PathBuf {
    let base = std::env::var_os("LOCALAPPDATA")
        .map(PathBuf::from)
        .or_else(|| std::env::var_os("USERPROFILE").map(PathBuf::from))
        .unwrap_or_else(|| PathBuf::from("."));
    base.join(APP_ID)
}

fn backup_of(path: &Path) -> PathBuf {
    let mut name = path.file_name().unwrap_or_default().to_os_string();
    name.push(".bak");
    path.with_file_name(name)
}

/// Like automatic.read_json: a damaged file falls back to its last good copy.
pub fn read_json(path: &Path) -> std::io::Result<Value> {
    let text = fs::read_to_string(path)?;
    match serde_json::from_str(text.trim_start_matches('\u{feff}')) {
        Ok(value) => Ok(value),
        Err(error) => {
            let spare = backup_of(path);
            let text = fs::read_to_string(&spare).map_err(|_| std::io::Error::other(error))?;
            serde_json::from_str(&text).map_err(std::io::Error::other)
        }
    }
}

/// Like automatic.write_json: write to a private temp file, flush to disk, then replace.
/// `backup` keeps a .bak copy (every file except the frequently written status).
pub fn write_json(path: &Path, value: &Value, backup: bool) -> std::io::Result<()> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    let text = serde_json::to_string(value).map_err(std::io::Error::other)?;
    let mut name = path.file_name().unwrap_or_default().to_os_string();
    name.push(format!(".{}.core.tmp", std::process::id()));
    let temp = path.with_file_name(name);
    {
        let mut file = fs::File::create(&temp)?;
        file.write_all(text.as_bytes())?;
        file.sync_all()?;
    }
    let mut last = None;
    for _ in 0..20 {
        match fs::rename(&temp, path) {
            Ok(()) => {
                last = None;
                break;
            }
            Err(error) => {
                last = Some(error);
                std::thread::sleep(std::time::Duration::from_millis(25));
            }
        }
    }
    if let Some(error) = last {
        let _ = fs::remove_file(&temp);
        return Err(error);
    }
    if backup {
        let _ = fs::write(backup_of(path), text);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn round_trip_and_backup() {
        let folder = std::env::temp_dir().join(format!("ygcore-state-{}", std::process::id()));
        let file = folder.join("x.json");
        write_json(&file, &serde_json::json!({"a": 1}), true).unwrap();
        assert_eq!(read_json(&file).unwrap()["a"], 1);
        fs::write(&file, "{broken").unwrap();
        assert_eq!(read_json(&file).unwrap()["a"], 1, "falls back to .bak");
        let _ = fs::remove_dir_all(folder);
    }
}
