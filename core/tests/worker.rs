//! The loop with fake hooks: a starting rule app gets its server, the status file is written.
use serde_json::json;
use std::sync::{Arc, Mutex};
use ygcore::policy::{Hooks, Policy};
use ygcore::state;
use ygcore::worker::Worker;

#[test]
fn rule_app_gets_its_server() {
    let data = std::env::temp_dir().join(format!("ygcore-worker-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&data);
    std::fs::create_dir_all(&data).unwrap();
    state::write_json(&data.join("routing-rules.json"), &json!([]), false).unwrap();
    let selected = Arc::new(Mutex::new(Some("a".to_string())));
    let switched = Arc::new(Mutex::new(Vec::new()));
    let (read, write, log) = (selected.clone(), selected.clone(), switched.clone());
    let hooks = Hooks {
        proxy_port: Box::new(|| Some(1)),
        selected: Box::new(move || read.lock().unwrap().clone()),
        port_alive: Box::new(|_| true),
        prepare: Box::new(move |profile| {
            log.lock().unwrap().push(profile.map(str::to_string));
            *write.lock().unwrap() = profile.map(str::to_string);
            Ok(())
        }),
        private_exe: Box::new(|_| None),
        running: Box::new(Default::default),
        zoned: Box::new(|_| false),
    };
    let policy = Arc::new(Policy::new(data.clone(), hooks));
    let mut worker = Worker::new(data.clone(), policy, None, "v2rayN");
    worker.step(None);
    assert!(switched.lock().unwrap().is_empty());
    let status = state::read_json(&data.join("background.json")).unwrap();
    assert_eq!(status["active"], "a");
    assert_eq!(status["pid"], std::process::id());

    // This test program itself becomes a rule app with server "b": it is already running, so it counts as started.
    let me = std::env::current_exe().unwrap().to_string_lossy().to_string();
    std::thread::sleep(std::time::Duration::from_millis(20));
    state::write_json(&data.join("routing-rules.json"),
                      &json!([{"id": "me", "kind": "app", "name": "Test", "target": me, "profile": "b"}]), false).unwrap();
    worker.step(Some(std::process::id()));
    assert_eq!(*switched.lock().unwrap(), vec![Some("b".to_string())]);
    assert_eq!(worker.active.as_deref(), Some("b"));
    worker.step(Some(std::process::id()));
    assert_eq!(switched.lock().unwrap().len(), 1, "no second switch while nothing changed");
}
