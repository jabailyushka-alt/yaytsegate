//! Background chores of the old tray, handed to the old exe (`--core-task`) on a timetable:
//! starting the VPN at logon, lists, cleanup, forgetting old browser policies, updates, the leak-risk
//! check through the VPN and its question, and the private-browser notices.
use crate::live::ask_old;
use crate::policy::Policy;
use crate::tray::{Click, Shared};
use serde_json::Value;
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

#[link(name = "kernel32")]
extern "system" {
    fn GetTickCount64() -> u64;
}

fn booting() -> bool {
    (unsafe { GetTickCount64() }) < 600_000
}

struct Job {
    name: &'static str,
    next: Instant,
    every: Option<Duration>,
    limit: Duration,
    busy: Arc<AtomicBool>,
}

impl Job {
    fn new(name: &'static str, first: u64, every: Option<u64>, limit: u64) -> Self {
        Self { name, next: Instant::now() + Duration::from_secs(first), every: every.map(Duration::from_secs),
               limit: Duration::from_secs(limit), busy: Arc::default() }
    }
}

fn strict_watching(data: &Path) -> bool {
    let read = |name: &str| crate::state::read_json(&data.join(name)).unwrap_or(Value::Null);
    read("strict.json").get("enabled").and_then(Value::as_bool) == Some(true)
        && read("privacy.json").get("warn_risks").and_then(Value::as_bool) != Some(false)
}

/// Runs forever on its own thread.
pub fn run(data: std::path::PathBuf, policy: Arc<Policy>, tray: Arc<Shared>) {
    let boot = booting();
    let pick = |normal: u64, at_boot: u64| if boot { at_boot } else { normal };
    let mut jobs = vec![
        Job::new("start-vpn", 0, None, 180),
        Job::new("forget-old", pick(20, 240), None, 120),
        Job::new("lists", pick(90, 300), Some(6 * 3600), 300),
        Job::new("cleanup", 60, Some(300), 600),
        Job::new("update", pick(30, 180), Some(1800), 600),
    ];
    // YG_SKIP_CHORES=a,b leaves jobs out (tests on a machine whose registry must stay as it is).
    let skip = std::env::var("YG_SKIP_CHORES").unwrap_or_default();
    jobs.retain(|job| !skip.split(',').any(|name| name.trim() == job.name));
    let mut risk_next = Instant::now() + Duration::from_secs(pick(3, 120));
    let mut risk_zone = String::new();
    let risk_busy = Arc::new(AtomicBool::new(false));
    let asking = Arc::new(AtomicBool::new(false));
    let zone = Arc::new(std::sync::Mutex::new(String::new()));
    loop {
        for job in &mut jobs {
            if Instant::now() < job.next || job.busy.load(Ordering::Relaxed) {
                continue;
            }
            job.next = Instant::now() + job.every.unwrap_or(Duration::from_secs(u64::MAX / 4));
            job.busy.store(true, Ordering::Relaxed);
            let (name, limit, busy, tray) = (job.name, job.limit, job.busy.clone(), tray.clone());
            std::thread::spawn(move || {
                let result = ask_old(&["--core-task", name], limit);
                if name == "update" {
                    if let Ok(text) = &result {
                        if let Some(version) = text.strip_prefix("installing ") {
                            let english = crate::policy::english(&tray.data);
                            let message = if english { format!("Updating to {version}…") } else { format!("Обновляюсь до версии {version}…") };
                            tray.balloon("Яйцегейт", &message, Click::Nothing);
                        } else if let Some(version) = text.strip_prefix("available ") {
                            *tray.update.lock().unwrap() = Some(version.to_string());
                        }
                    }
                }
                busy.store(false, Ordering::Relaxed);
            });
        }
        // The leak-risk check through the VPN, every 5 minutes while strict mode watches for risks.
        if Instant::now() >= risk_next && !risk_busy.load(Ordering::Relaxed) {
            risk_next = Instant::now() + Duration::from_secs(20);
            if strict_watching(&data) {
                if let Some(port) = crate::gate::Decider::upstream(&*policy) {
                    risk_next = Instant::now() + Duration::from_secs(300);
                    risk_busy.store(true, Ordering::Relaxed);
                    let (policy, busy, zone) = (policy.clone(), risk_busy.clone(), zone.clone());
                    std::thread::spawn(move || {
                        if let Ok(text) = ask_old(&["--core-task", "risk-check", &port.to_string()], Duration::from_secs(60)) {
                            if let Ok(found) = serde_json::from_str::<Value>(&text) {
                                let risk = found.get("risk").and_then(Value::as_str).unwrap_or("").to_string();
                                *policy.risks.current.lock().unwrap() = (!risk.is_empty()).then_some(risk);
                                *zone.lock().unwrap() = found.get("zone").and_then(Value::as_str).unwrap_or("").to_string();
                            }
                        }
                        busy.store(false, Ordering::Relaxed);
                    });
                }
            }
        }
        risk_zone.clone_from(&zone.lock().unwrap());
        // A rule site waits for an answer about the risk: ask once at a time.
        let warnings = policy.risks.take();
        if let Some(mut item) = warnings.into_iter().last() {
            if !asking.swap(true, Ordering::Relaxed) {
                item["zone"] = Value::String(risk_zone.clone());
                let (policy, asking) = (policy.clone(), asking.clone());
                std::thread::spawn(move || {
                    let answer = ask_old(&["--core-task", "risk-dialog", &item.to_string()], Duration::from_secs(3600));
                    if answer.as_deref() == Ok("open") {
                        let rule = item["rule"].as_str().unwrap_or("").to_string();
                        let risk = item["risk"].as_str().unwrap_or("").to_string();
                        policy.risks.accepted.lock().unwrap().insert(rule, risk);
                    }
                    asking.store(false, Ordering::Relaxed);
                });
            }
        }
        // A private-only site refused in an ordinary browser: a balloon that opens it privately.
        for item in policy.take_notices() {
            let name = item["name"].as_str().unwrap_or("");
            let browser = item["browser"].as_str().unwrap_or("").to_string();
            let stem = Path::new(&browser).file_stem().map(|s| s.to_string_lossy().to_string()).unwrap_or_default();
            let (title, text) = if crate::policy::english(&data) {
                ("Private browser only".to_string(),
                 format!("“{name}” didn't open in an ordinary browser so it can't be tied to you. Click to open it in {stem}."))
            } else {
                ("Только в приватном браузере".to_string(),
                 format!("«{name}» не открылся в обычном браузере, чтобы его не связали с тобой. Нажми, чтобы открыть в {stem}."))
            };
            let url = item["url"].as_str().unwrap_or("").to_string();
            tray.balloon(&title, &text, Click::Open { browser, url });
        }
        std::thread::sleep(Duration::from_millis(1500));
    }
}
