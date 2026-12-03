//! yaytsegate-core: the background part of Яйцегейт (replaces `Yaytsegate.exe --background`).
#![windows_subsystem = "windows"]
use std::sync::Arc;
use ygcore::{keeper, live, policy, state, worker};

#[link(name = "kernel32")]
extern "system" {
    fn CreateMutexW(attributes: isize, owner: i32, name: *const u16) -> isize;
    fn GetLastError() -> u32;
}

fn main() {
    // The same lock as the old background: only one of them runs.
    // YG_INSTANCE gives a test copy a lock of its own.
    let suffix = std::env::var("YG_INSTANCE").map(|value| format!(".{value}")).unwrap_or_default();
    let name: Vec<u16> = format!("Local\\Yaytsegate.Background{suffix}").encode_utf16().chain(Some(0)).collect();
    let lock = unsafe { CreateMutexW(0, 0, name.as_ptr()) };
    if lock == 0 || unsafe { GetLastError() } == 183 {
        std::process::exit(1);
    }
    let data = state::env_dir();
    let _ = std::fs::create_dir_all(&data);
    let runtime = tokio::runtime::Builder::new_multi_thread().worker_threads(2).enable_all().build()
        .expect("runtime");
    let policy = Arc::new(policy::Policy::new(data.clone(), live::v2rayn(&data)));
    let keeper = keeper::Keeper::new(data.clone(), policy.clone(), keeper::Registry::system(data.clone()),
                                     runtime.handle().clone());
    let tray = ygcore::tray::start(data.clone());
    {
        let (data, policy) = (data.clone(), policy.clone());
        std::thread::Builder::new().name("chores".into())
            .spawn(move || ygcore::chores::run(data, policy, tray)).expect("chores thread");
    }
    let mut worker = worker::Worker::new(data, policy, Some(keeper), "v2rayN");
    let fronts = worker::foreground::watch();
    let mut front = Some(worker::foreground::current());
    loop {
        worker.step(front.take());
        front = fronts.recv_timeout(worker.next_wake()).ok();
        while let Ok(newer) = fronts.try_recv() {
            front = Some(newer);
        }
    }
}
