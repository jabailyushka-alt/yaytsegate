//! The Windows system proxy (HKCU Internet Settings), as strict_gate.read_proxy/write_proxy.
const INET: &str = "Software\\Microsoft\\Windows\\CurrentVersion\\Internet Settings";
const HKCU: isize = 0x8000_0001u32 as i32 as isize;

#[link(name = "advapi32")]
extern "system" {
    fn RegOpenKeyExW(key: isize, sub: *const u16, options: u32, access: u32, result: *mut isize) -> i32;
    fn RegQueryValueExW(key: isize, name: *const u16, reserved: *mut u32, kind: *mut u32, data: *mut u8, size: *mut u32) -> i32;
    fn RegSetValueExW(key: isize, name: *const u16, reserved: u32, kind: u32, data: *const u8, size: u32) -> i32;
    fn RegCloseKey(key: isize) -> i32;
}
#[link(name = "wininet")]
extern "system" {
    fn InternetSetOptionW(handle: isize, option: u32, buffer: *const u8, length: u32) -> i32;
}

#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Setting {
    pub enable: u32,
    pub server: String,
    pub override_: String,
}

fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain(Some(0)).collect()
}

struct Key(isize);
impl Drop for Key {
    fn drop(&mut self) {
        unsafe { RegCloseKey(self.0) };
    }
}

fn open(access: u32) -> std::io::Result<Key> {
    let mut key = 0;
    let code = unsafe { RegOpenKeyExW(HKCU, wide(INET).as_ptr(), 0, access, &mut key) };
    if code != 0 {
        return Err(std::io::Error::from_raw_os_error(code));
    }
    Ok(Key(key))
}

fn query(key: &Key, name: &str) -> Option<(u32, Vec<u8>)> {
    let name = wide(name);
    let (mut kind, mut size) = (0u32, 0u32);
    unsafe {
        if RegQueryValueExW(key.0, name.as_ptr(), std::ptr::null_mut(), &mut kind, std::ptr::null_mut(), &mut size) != 0 {
            return None;
        }
        let mut data = vec![0u8; size as usize];
        if RegQueryValueExW(key.0, name.as_ptr(), std::ptr::null_mut(), &mut kind, data.as_mut_ptr(), &mut size) != 0 {
            return None;
        }
        data.truncate(size as usize);
        Some((kind, data))
    }
}

fn text(data: &[u8]) -> String {
    let units: Vec<u16> = data.chunks_exact(2).map(|pair| u16::from_le_bytes([pair[0], pair[1]])).collect();
    let end = units.iter().position(|&unit| unit == 0).unwrap_or(units.len());
    String::from_utf16_lossy(&units[..end])
}

pub fn read() -> std::io::Result<Setting> {
    let key = open(0x20019)?; // KEY_READ
    let enable = match query(&key, "ProxyEnable") {
        Some((4, data)) if data.len() >= 4 => u32::from_le_bytes([data[0], data[1], data[2], data[3]]),
        _ => 0,
    };
    let string = |name| query(&key, name).map(|(_, data)| text(&data)).unwrap_or_default();
    Ok(Setting { enable, server: string("ProxyServer"), override_: string("ProxyOverride") })
}

pub fn write(setting: &Setting) -> std::io::Result<()> {
    let key = open(0x0002)?; // KEY_SET_VALUE
    let check = |code: i32| if code == 0 { Ok(()) } else { Err(std::io::Error::from_raw_os_error(code)) };
    unsafe {
        let enable = setting.enable.to_le_bytes();
        check(RegSetValueExW(key.0, wide("ProxyEnable").as_ptr(), 0, 4, enable.as_ptr(), 4))?;
        for (name, value) in [("ProxyServer", &setting.server), ("ProxyOverride", &setting.override_)] {
            let data = wide(value);
            check(RegSetValueExW(key.0, wide(name).as_ptr(), 0, 1, data.as_ptr().cast(), (data.len() * 2) as u32))?;
        }
        InternetSetOptionW(0, 39, std::ptr::null(), 0); // settings changed
        InternetSetOptionW(0, 37, std::ptr::null(), 0); // refresh
    }
    Ok(())
}

/// The local port in a proxy server string ("127.0.0.1:10808" or "http=127.0.0.1:1;https=...").
pub fn local_port(server: &str) -> Option<u16> {
    server.split(';').find_map(|part| {
        let value = part.rsplit_once('=').map_or(part, |(_, value)| value).trim();
        let (host, port) = value.rsplit_once(':')?;
        let local = ["127.0.0.1", "localhost", "[::1]"].contains(&host.to_lowercase().as_str());
        if local { port.parse().ok() } else { None }
    })
}

#[cfg(test)]
mod tests {
    #[test]
    fn ports() {
        assert_eq!(super::local_port("127.0.0.1:10808"), Some(10808));
        assert_eq!(super::local_port("http=localhost:1;https=127.0.0.1:2"), Some(1));
        assert_eq!(super::local_port("proxy.example:8080"), None);
    }

    #[test]
    fn reads_without_changing() {
        assert!(super::read().is_ok());
    }
}
