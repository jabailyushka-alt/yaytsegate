//! Running processes (name, pid, parent) without psutil: one Toolhelp snapshot.
#[repr(C)]
struct Entry {
    size: u32,
    usage: u32,
    pid: u32,
    heap: usize,
    module: u32,
    threads: u32,
    parent: u32,
    priority: i32,
    flags: u32,
    exe: [u16; 260],
}

#[link(name = "kernel32")]
extern "system" {
    fn CreateToolhelp32Snapshot(flags: u32, pid: u32) -> isize;
    fn Process32FirstW(snapshot: isize, entry: *mut Entry) -> i32;
    fn Process32NextW(snapshot: isize, entry: *mut Entry) -> i32;
    fn CloseHandle(handle: isize) -> i32;
}

#[derive(Debug, Clone)]
pub struct Process {
    pub pid: u32,
    pub parent: u32,
    pub name: String,
}

pub fn list() -> Vec<Process> {
    let mut out = Vec::new();
    unsafe {
        let snapshot = CreateToolhelp32Snapshot(2, 0);
        if snapshot == -1 || snapshot == 0 {
            return out;
        }
        let mut entry: Entry = std::mem::zeroed();
        entry.size = std::mem::size_of::<Entry>() as u32;
        let mut ok = Process32FirstW(snapshot, &mut entry);
        while ok != 0 {
            let end = entry.exe.iter().position(|&c| c == 0).unwrap_or(entry.exe.len());
            out.push(Process { pid: entry.pid, parent: entry.parent, name: String::from_utf16_lossy(&entry.exe[..end]) });
            ok = Process32NextW(snapshot, &mut entry);
        }
        CloseHandle(snapshot);
    }
    out
}

#[cfg(test)]
mod tests {
    #[test]
    fn sees_itself() {
        let me = std::process::id();
        assert!(super::list().iter().any(|p| p.pid == me && p.name.to_lowercase().ends_with(".exe")));
    }
}
