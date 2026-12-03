//! Where each connection goes (port of strict_gate.Policy.decide).
//!
//! The order is the old one: programs of neighbour tools go straight out, a private-only site in an
//! ordinary browser is refused, trackers are refused, traffic without a rule follows the VPN when it is
//! up, a rule's traffic needs the VPN and the rule's server (switching it when needed), and a rule site
//! in a browser waits while a leak risk is unanswered.
use crate::gate::{Decider, Decision};
use crate::rules::{self, Rule};
use crate::state;
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{Duration, Instant};

pub const BROWSER_EXES: &[&str] = &["firefox.exe", "chrome.exe", "msedge.exe", "brave.exe", "vivaldi.exe",
    "opera.exe", "chromium.exe", "browser.exe", "librewolf.exe", "waterfox.exe", "mullvadbrowser.exe",
    "floorp.exe", "zen.exe", "yandex.exe", "iexplore.exe", "thorium.exe", "arc.exe"];
/// neighbors.TOOLS entries that carry apps of their own: (key, processes, apps).
const TOOL_APPS: &[(&str, &[&str], &[&str])] = &[
    ("zapret", &["winws.exe", "winws2.exe"], &["discord.exe", "discordptb.exe", "discordcanary.exe"]),
];
const BUILTIN_TRACKERS: &str = include_str!("trackers.json");

pub fn english(data: &Path) -> bool {
    std::fs::read_to_string(data.join("language.txt")).map(|text| text.trim() == "en").unwrap_or(false)
}

/// What the policy asks the outside world. Everything is replaceable for tests.
pub struct Hooks {
    /// The VPN client's local proxy port.
    pub proxy_port: Box<dyn Fn() -> Option<u16> + Send + Sync>,
    /// The active server id while the client runs.
    pub selected: Box<dyn Fn() -> Option<String> + Send + Sync>,
    pub port_alive: Box<dyn Fn(u16) -> bool + Send + Sync>,
    /// Make the client use this server (None: any approved one).
    pub prepare: Box<dyn Fn(Option<&str>) -> Result<(), String> + Send + Sync>,
    /// The private browser's exe for the browser name in privacy.json.
    pub private_exe: Box<dyn Fn(&str) -> Option<String> + Send + Sync>,
    /// Lower-case names of running processes (for neighbour tools).
    pub running: Box<dyn Fn() -> HashSet<String> + Send + Sync>,
    /// True when this pid (or a parent) is a browser Yaytsegate started with the VPN zone.
    pub zoned: Box<dyn Fn(u32) -> bool + Send + Sync>,
}

/// The leak risk the background check found (risk_check), answered per rule by the user.
#[derive(Default)]
pub struct Risks {
    pub current: Mutex<Option<String>>,
    pub accepted: Mutex<HashMap<String, String>>,
    pub warnings: Mutex<Vec<Value>>,
    last: Mutex<HashMap<String, Instant>>,
}

impl Risks {
    pub fn blocking(&self, rule: &Rule) -> Option<String> {
        let risk = self.current.lock().unwrap().clone()?;
        if self.accepted.lock().unwrap().get(&rule.id) == Some(&risk) {
            return None;
        }
        Some(risk)
    }

    pub fn warn(&self, host: &str, rule: &Rule, risk: &str) {
        if !once_in(&self.last, &rule.id, Duration::from_secs(30)) {
            return;
        }
        let mut items = self.warnings.lock().unwrap();
        items.push(json!({"host": host, "name": rule.name, "url": rule.target, "rule": rule.id, "risk": risk}));
        let extra = items.len().saturating_sub(3);
        items.drain(..extra);
    }

    pub fn take(&self) -> Vec<Value> {
        std::mem::take(&mut *self.warnings.lock().unwrap())
    }
}

fn once_in(last: &Mutex<HashMap<String, Instant>>, key: &str, gap: Duration) -> bool {
    let mut last = last.lock().unwrap();
    if last.get(key).is_some_and(|moment| moment.elapsed() < gap) {
        return false;
    }
    last.insert(key.to_string(), Instant::now());
    true
}

/// Tracker domains: the built-in short list and the downloaded sorted list (lists/trackers.txt).
pub struct Trackers {
    builtin: Vec<String>,
    file: PathBuf,
    loaded: Mutex<(Option<std::time::SystemTime>, Vec<String>)>,
}

impl Trackers {
    pub fn new(data: &Path) -> Self {
        let builtin = serde_json::from_str(BUILTIN_TRACKERS).unwrap_or_default();
        Self { builtin, file: data.join("lists").join("trackers.txt"), loaded: Mutex::new((None, Vec::new())) }
    }

    pub fn contains(&self, host: &str) -> bool {
        let host = host.trim_matches('.').to_lowercase();
        if self.builtin.iter().any(|item| host == *item || host.ends_with(&format!(".{item}"))) {
            return true;
        }
        let stamp = std::fs::metadata(&self.file).and_then(|meta| meta.modified()).ok();
        let mut loaded = self.loaded.lock().unwrap();
        if loaded.0 != stamp {
            let mut lines: Vec<String> = std::fs::read_to_string(&self.file).unwrap_or_default()
                .lines().map(str::trim).filter(|line| !line.is_empty()).map(str::to_string).collect();
            lines.sort_unstable();
            *loaded = (stamp, lines);
        }
        let parts: Vec<&str> = host.split('.').collect();
        (0..parts.len().saturating_sub(1)).any(|start| loaded.1.binary_search(&parts[start..].join(".")).is_ok())
    }
}

struct Cached<T> {
    value: Option<(T, Instant)>,
}

impl<T: Clone> Cached<T> {
    fn get(&mut self, seconds: f64, produce: impl FnOnce() -> T) -> T {
        if let Some((value, stamp)) = &self.value {
            if stamp.elapsed().as_secs_f64() <= seconds {
                return value.clone();
            }
        }
        let value = produce();
        self.value = Some((value.clone(), Instant::now()));
        value
    }
    fn forget(&mut self) {
        self.value = None;
    }
}

impl<T> Default for Cached<T> {
    fn default() -> Self {
        Self { value: None }
    }
}

#[derive(Default)]
struct Caches {
    rules: Cached<Vec<Rule>>,
    bypass: Cached<HashSet<String>>,
    trackers_on: Cached<bool>,
    warn_on: Cached<bool>,
    upstream: Cached<Option<u16>>,
    selected: Cached<Option<String>>,
    private: Cached<Option<String>>,
}

pub struct Policy {
    pub data: PathBuf,
    pub hooks: Hooks,
    pub risks: Risks,
    pub trackers: Trackers,
    pub notices: Mutex<Vec<Value>>,
    notice_times: Mutex<HashMap<String, Instant>>,
    caches: Mutex<Caches>,
    switching: Mutex<(Option<Instant>, Option<String>)>,
}

fn file(data: &Path, name: &str) -> Value {
    state::read_json(&data.join(name)).ok().filter(Value::is_object).unwrap_or_else(|| json!({}))
}

fn exe_name(exe: &str) -> String {
    Path::new(exe).file_name().map(|name| name.to_string_lossy().to_lowercase()).unwrap_or_default()
}

impl Policy {
    pub fn new(data: PathBuf, hooks: Hooks) -> Self {
        let trackers = Trackers::new(&data);
        Self { data, hooks, risks: Risks::default(), trackers, notices: Mutex::default(),
               notice_times: Mutex::default(), caches: Mutex::default(), switching: Mutex::new((None, None)) }
    }

    fn tr(&self, russian: String, english: String) -> String {
        if self::english(&self.data) { english } else { russian }
    }

    fn privacy(&self) -> Value {
        file(&self.data, "privacy.json")
    }

    /// automatic.json "approved": the ids of ticked servers (None when the file is missing).
    fn approvals(&self) -> Vec<String> {
        file(&self.data, "automatic.json").get("approved").and_then(Value::as_array).map(|items| {
            items.iter().filter_map(|item| item.get(0).and_then(Value::as_str).map(str::to_string)).collect()
        }).unwrap_or_default()
    }

    fn pinned(&self) -> serde_json::Map<String, Value> {
        file(&self.data, "sticky-servers.json").as_object().cloned().unwrap_or_default()
    }

    /// global_mode.rule_profile: the rule's own server, or for "keep the server" the one it got first.
    pub fn profile(&self, rule: &Rule) -> Option<String> {
        if rule.profile.as_deref().is_some_and(|p| !p.is_empty()) || !rule.keep_server {
            return rule.profile.clone().filter(|p| !p.is_empty());
        }
        let server = self.pinned().get(&rule.id)?.as_str()?.to_string();
        self.approvals().contains(&server).then_some(server)
    }

    pub fn remember(&self, rule: &Rule, server: &str) {
        if !rule.keep_server || rule.profile.as_deref().is_some_and(|p| !p.is_empty()) {
            return;
        }
        let mut data = self.pinned();
        if data.get(&rule.id).and_then(Value::as_str) == Some(server) {
            return;
        }
        data.insert(rule.id.clone(), Value::String(server.to_string()));
        let _ = state::write_json(&self.data.join("sticky-servers.json"), &Value::Object(data), true);
    }

    pub fn selected(&self) -> Option<String> {
        let mut caches = self.caches.lock().unwrap();
        caches.selected.get(0.4, || (self.hooks.selected)())
    }

    /// global_mode.satisfied, and "keep the server" remembers the first fitting server.
    fn satisfied(&self, rule: &Rule) -> bool {
        let Some(server) = self.selected() else { return false };
        let fits = match self.profile(rule) {
            Some(profile) => server == profile,
            None => {
                let approvals = self.approvals();
                approvals.is_empty() || approvals.contains(&server)
            }
        };
        if fits {
            self.remember(rule, &server);
        }
        fits
    }

    fn strict_upstream_hint(&self) -> Option<u16> {
        let strict = file(&self.data, "strict.json");
        strict.get("upstream").and_then(Value::as_u64).map(|port| port as u16)
    }

    fn bypass(&self) -> HashSet<String> {
        let neighbors = file(&self.data, "neighbors.json");
        let mut names: HashSet<String> = neighbors.get("bypass").and_then(Value::as_array).map(|items| {
            items.iter().filter_map(Value::as_str).map(exe_name).collect()
        }).unwrap_or_default();
        if neighbors.get("scan").and_then(Value::as_bool) != Some(false) {
            let running = (self.hooks.running)();
            for (key, processes, apps) in TOOL_APPS {
                let mode = neighbors.pointer(&format!("/modes/{key}")).and_then(Value::as_str).unwrap_or("coexist");
                if mode == "coexist" && processes.iter().any(|name| running.contains(*name)) {
                    names.extend(apps.iter().map(|app| app.to_string()));
                }
            }
        }
        names
    }

    fn rule_for(&self, host: &str, exe: Option<&str>) -> Option<Rule> {
        let rules = self.caches.lock().unwrap().rules.get(2.0, || rules::load(&self.data));
        rules::rule_for(&rules, host, exe).cloned()
    }

    fn not_private(&self, rule: &Rule, host: &str, exe: &str) -> Option<Decision> {
        if !BROWSER_EXES.contains(&exe_name(exe).as_str()) {
            return None;
        }
        let private = self.caches.lock().unwrap().private.get(10.0, || {
            let name = self.privacy().get("private_browser").and_then(Value::as_str).unwrap_or("").to_string();
            if name.is_empty() { None } else { (self.hooks.private_exe)(&name) }
        })?;
        if rules::normcase(&private) == rules::normcase(exe) {
            return None;
        }
        if once_in(&self.notice_times, &rule.id, Duration::from_secs(60)) {
            let mut items = self.notices.lock().unwrap();
            items.push(json!({"host": host, "name": rule.name, "browser": private, "url": rule.target}));
            let extra = items.len().saturating_sub(5);
            items.drain(..extra);
        }
        let stem = Path::new(&private).file_stem().map(|s| s.to_string_lossy().to_string()).unwrap_or_default();
        Some(Decision::block(self.tr(
            format!("«{}» открывается только в приватном браузере ({stem}). Так этот сайт не свяжут с тобой.", rule.name),
            format!("“{}” opens only in the private browser ({stem}), so the site can't be tied to you.", rule.name),
        ), Some(rule.id.clone())))
    }

    fn risky(&self, rule: &Rule, host: &str, name: &str, pid: Option<u32>) -> Option<Decision> {
        if rule.kind != "site" || !BROWSER_EXES.contains(&name) {
            return None;
        }
        let warn = self.caches.lock().unwrap().warn_on.get(5.0, || {
            self.privacy().get("warn_risks").and_then(Value::as_bool).unwrap_or(true)
        });
        if !warn || pid.is_some_and(|pid| (self.hooks.zoned)(pid)) {
            return None;
        }
        let risk = self.risks.blocking(rule)?;
        self.risks.warn(host, rule, &risk);
        Some(Decision::block(self.tr(
            "Сайт подождёт: Яйцегейт заметил риск утечки и спрашивает, что делать.".into(),
            "The site waits: Yaytsegate noticed a leak risk and asks what to do.".into(),
        ), Some(rule.id.clone())))
    }

    pub fn forget_selected(&self, upstream: bool) {
        let mut caches = self.caches.lock().unwrap();
        caches.selected.forget();
        if upstream {
            caches.upstream.forget();
        }
    }

    fn decide_rule(&self, rule: &Rule) -> Decision {
        let id = Some(rule.id.clone());
        if self.satisfied(rule) {
            return Decision::vpn(id);
        }
        let mut switching = self.switching.lock().unwrap();
        self.forget_selected(false);
        if self.satisfied(rule) {
            return Decision::vpn(id);
        }
        let profile = self.profile(rule);
        if let (Some(moment), Some(previous)) = &*switching {
            if Some(previous) != profile.as_ref() && moment.elapsed() < Duration::from_secs(4) {
                return Decision::block(self.tr("Сервер только что переключён для другого правила.".into(),
                                               "The server was just switched for another rule.".into()), id);
            }
        }
        if let Err(error) = (self.hooks.prepare)(profile.as_deref()) {
            return Decision::block(self.tr(format!("Не удалось включить сервер для «{}»: {error}", rule.name),
                                           format!("Could not switch the server for “{}”: {error}", rule.name)), id);
        }
        *switching = (Some(Instant::now()), profile);
        self.forget_selected(true);
        if !self.satisfied(rule) || self.upstream().is_none() {
            return Decision::block(self.tr("Нужный сервер не подтвердил подключение.".into(),
                                           "The required server did not confirm the connection.".into()), id);
        }
        Decision::vpn(id)
    }

    /// Whether a rule's open tunnels may stay: the VPN is up and the rule's server is still the active one.
    pub fn still_fits(&self, rule_id: &str) -> bool {
        let rules = self.caches.lock().unwrap().rules.get(2.0, || rules::load(&self.data));
        match rules.iter().find(|rule| rule.id == rule_id) {
            Some(rule) => self.satisfied(rule) && self.upstream().is_some(),
            None => false,
        }
    }

    pub fn take_notices(&self) -> Vec<Value> {
        std::mem::take(&mut *self.notices.lock().unwrap())
    }
}

impl Decider for Policy {
    fn upstream(&self) -> Option<u16> {
        let mut caches = self.caches.lock().unwrap();
        caches.upstream.get(2.0, || {
            let port = (self.hooks.proxy_port)().or_else(|| self.strict_upstream_hint());
            port.filter(|&port| (self.hooks.port_alive)(port))
        })
    }

    fn decide(&self, host: &str, exe: Option<&str>, pid: Option<u32>) -> Decision {
        let name = exe.map(exe_name).unwrap_or_default();
        if !name.is_empty() {
            let bypass = self.caches.lock().unwrap().bypass.get(5.0, || self.bypass());
            if bypass.contains(&name) {
                return Decision::direct();
            }
        }
        let rule = self.rule_for(host, exe);
        if let (Some(rule), Some(exe)) = (&rule, exe) {
            if rule.private_only {
                if let Some(refusal) = self.not_private(rule, host, exe) {
                    return refusal;
                }
            }
        }
        if rule.is_none() {
            let on = self.caches.lock().unwrap().trackers_on.get(3.0, || {
                self.privacy().get("block_trackers").and_then(Value::as_bool).unwrap_or(false)
            });
            if on && self.trackers.contains(host) {
                let mut decision = Decision::tracker();
                decision.reason = self.tr("Трекер заблокирован.".into(), "Tracker blocked.".into());
                return decision;
            }
        }
        let upstream = self.upstream();
        let Some(rule) = rule else {
            if upstream.is_some() {
                return Decision::vpn(None);
            }
            if file(&self.data, "strict.json").get("kill_all").and_then(Value::as_bool) == Some(true) {
                return Decision::block(self.tr("VPN выключен, а интернет без VPN запрещён.".into(),
                                               "The VPN is off and traffic without it is blocked.".into()), None);
            }
            return Decision::direct();
        };
        if upstream.is_none() {
            return Decision::block(self.tr(
                format!("«{}» открывается только через VPN, а он сейчас выключен.", rule.name),
                format!("“{}” works only through the VPN, which is off.", rule.name)), Some(rule.id.clone()));
        }
        if let Some(refusal) = self.risky(&rule, host, &name, pid) {
            return refusal;
        }
        self.decide_rule(&rule)
    }
}

/// zone_browser.controlled: the pid or one of its 4 nearest parents is a zoned browser.
pub fn zoned(data: &Path, pid: u32) -> bool {
    let registry = file(data, "zone-browsers.json");
    let Some(map) = registry.as_object() else { return false };
    if map.is_empty() {
        return false;
    }
    let processes = crate::procs::list();
    let parents: HashMap<u32, u32> = processes.iter().map(|p| (p.pid, p.parent)).collect();
    let browsers: HashSet<u32> = map.keys().filter_map(|key| key.parse().ok())
        .filter(|pid| parents.contains_key(pid)).collect();
    let mut current = pid;
    for _ in 0..5 {
        if browsers.contains(&current) {
            return true;
        }
        match parents.get(&current) {
            Some(&parent) if parent != 0 && parent != current => current = parent,
            _ => return false,
        }
    }
    false
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::gate::Action;
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::sync::Arc;

    struct World {
        selected: Arc<Mutex<Option<String>>>,
        switches: Arc<AtomicUsize>,
    }

    fn policy(name: &str, rules: Value, extra: &[(&str, Value)], vpn: bool) -> (Policy, World) {
        let data = std::env::temp_dir().join(format!("ygcore-policy-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&data);
        std::fs::create_dir_all(&data).unwrap();
        state::write_json(&data.join(rules::FILE), &rules, false).unwrap();
        for (file, value) in extra {
            state::write_json(&data.join(file), value, false).unwrap();
        }
        let selected = Arc::new(Mutex::new(Some("a".to_string())));
        let switches = Arc::new(AtomicUsize::new(0));
        let (read, write, count) = (selected.clone(), selected.clone(), switches.clone());
        let hooks = Hooks {
            proxy_port: Box::new(move || vpn.then_some(10808)),
            selected: Box::new(move || read.lock().unwrap().clone()),
            port_alive: Box::new(|_| true),
            prepare: Box::new(move |profile| {
                count.fetch_add(1, Ordering::SeqCst);
                *write.lock().unwrap() = Some(profile.unwrap_or("a").to_string());
                Ok(())
            }),
            private_exe: Box::new(|_| Some("C:\\Tor\\firefox.exe".into())),
            running: Box::new(|| ["winws.exe".to_string()].into_iter().collect()),
            zoned: Box::new(|_| false),
        };
        (Policy::new(data, hooks), World { selected, switches })
    }

    fn rule(id: &str, kind: &str, target: &str, extra: Value) -> Value {
        let mut value = json!({"id": id, "kind": kind, "name": id, "target": target});
        value.as_object_mut().unwrap().extend(extra.as_object().unwrap().clone());
        value
    }

    #[test]
    fn plain_traffic_follows_the_vpn_or_kill_switch() {
        let (on, _) = policy("plain-on", json!([]), &[], true);
        assert_eq!(on.decide("example.com", None, None).action, Action::Vpn);
        let (off, _) = policy("plain-off", json!([]), &[], false);
        assert_eq!(off.decide("example.com", None, None).action, Action::Direct);
        let (killed, _) = policy("plain-kill", json!([]), &[("strict.json", json!({"kill_all": true}))], false);
        assert_eq!(killed.decide("example.com", None, None).action, Action::Block);
    }

    #[test]
    fn rule_switches_server_once() {
        let rules = json!([rule("yt", "site", "https://youtube.com", json!({"profile": "b"}))]);
        let (policy, world) = policy("switch", rules, &[], true);
        let decision = policy.decide("i.ytimg.com", Some("C:\\app\\chrome.exe"), None);
        assert_eq!(decision.action, Action::Vpn);
        assert_eq!(decision.rule.as_deref(), Some("yt"));
        assert_eq!(world.selected.lock().unwrap().as_deref(), Some("b"));
        policy.decide("youtube.com", None, None);
        assert_eq!(world.switches.load(Ordering::SeqCst), 1);
    }

    #[test]
    fn rule_without_vpn_is_blocked() {
        let rules = json!([rule("yt", "site", "https://youtube.com", json!({}))]);
        let (policy, _) = policy("novpn", rules, &[], false);
        assert_eq!(policy.decide("youtube.com", None, None).action, Action::Block);
    }

    #[test]
    fn keep_server_remembers_first() {
        let rules = json!([rule("gm", "site", "https://gmail.com", json!({"keep_server": true}))]);
        let approved = json!({"approved": [["a", "A"], ["b", "B"]]});
        let (policy, world) = policy("keep", rules, &[("automatic.json", approved)], true);
        assert_eq!(policy.decide("gmail.com", None, None).action, Action::Vpn);
        let pinned = state::read_json(&policy.data.join("sticky-servers.json")).unwrap();
        assert_eq!(pinned["gm"], "a");
        *world.selected.lock().unwrap() = Some("b".into());
        std::thread::sleep(Duration::from_millis(450));
        assert_eq!(policy.decide("gmail.com", None, None).action, Action::Vpn);
        assert_eq!(world.selected.lock().unwrap().as_deref(), Some("a"));
    }

    #[test]
    fn neighbours_trackers_private_and_risk() {
        let rules = json!([rule("p", "site", "https://secret.org", json!({"private_only": true})),
                           rule("d", "app", "C:\\D\\discord.exe", json!({}))]);
        let privacy = json!({"block_trackers": true, "private_browser": "Tor Browser"});
        let (policy, _) = policy("mixed", rules, &[("privacy.json", privacy)], true);
        assert_eq!(policy.decide("discord.com", Some("C:\\D\\Discord.exe"), None).action, Action::Direct);
        assert!(policy.decide("mc.yandex.ru", Some("C:\\x\\chrome.exe"), None).tracker);
        let refused = policy.decide("secret.org", Some("C:\\x\\chrome.exe"), None);
        assert_eq!(refused.action, Action::Block);
        assert_eq!(policy.take_notices().len(), 1);
        assert_eq!(policy.decide("secret.org", Some("C:\\Tor\\firefox.exe"), None).action, Action::Vpn);
        *policy.risks.current.lock().unwrap() = Some("zone".into());
        assert_eq!(policy.decide("secret.org", Some("C:\\Tor\\firefox.exe"), None).action, Action::Block);
        assert_eq!(policy.risks.take().len(), 1);
        policy.risks.accepted.lock().unwrap().insert("p".into(), "zone".into());
        assert_eq!(policy.decide("secret.org", Some("C:\\Tor\\firefox.exe"), None).action, Action::Vpn);
    }

    #[test]
    fn downloaded_tracker_list() {
        let (policy, _) = policy("list", json!([]), &[], true);
        std::fs::create_dir_all(policy.data.join("lists")).unwrap();
        std::fs::write(policy.data.join("lists").join("trackers.txt"), "zzz.example\nads.example.net\n").unwrap();
        assert!(policy.trackers.contains("x.ads.example.net"));
        assert!(!policy.trackers.contains("example.net"));
    }
}
