//! Strict mode keeper (port of strict_gate.Keeper): starts the gate, points the system proxy at it while
//! strict mode is on, and puts the user's setting back when it is turned off. A neighbouring tool the
//! user keeps ("coexist") that holds the system proxy is left alone: strict mode waits.
use crate::gate::{Decider, Gate, DEFAULT_PORT};
use crate::policy::Policy;
use crate::proxy::{self, Setting};
use crate::state;
use serde_json::{json, Value};
use std::path::PathBuf;
use std::sync::atomic::Ordering;
use std::sync::Arc;

pub const FILE: &str = "strict.json";
/// neighbors.TOOLS: (key, name, processes).
pub const TOOLS: &[(&str, &str, &[&str])] = &[
    ("zapret", "Discord Fix / zapret", &["winws.exe", "winws2.exe"]),
    ("goodbyedpi", "GoodbyeDPI", &["goodbyedpi.exe"]),
    ("byedpi", "ByeDPI", &["ciadpi.exe", "byedpi.exe", "byedpiandroid.exe"]),
    ("warp", "Cloudflare WARP", &["warp-svc.exe", "cloudflare warp.exe"]),
    ("proxifier", "Proxifier", &["proxifier.exe"]),
    ("psiphon", "Psiphon", &["psiphon3.exe", "psiphon.exe"]),
    ("outline", "Outline", &["outline.exe", "outlineservice.exe"]),
    ("amnezia", "AmneziaVPN", &["amneziavpn.exe", "amneziavpn-service.exe"]),
    ("wireguard", "WireGuard", &["wireguard.exe"]),
    ("openvpn", "OpenVPN", &["openvpn.exe", "openvpn-gui.exe", "openvpnserv.exe"]),
    ("radmin", "Radmin VPN", &["rvcontrolsvc.exe", "radminvpn.exe"]),
    ("adguard", "AdGuard", &["adguard.exe", "adguardsvc.exe"]),
    ("tor", "Tor", &["tor.exe"]),
    ("fiddler", "Fiddler", &["fiddler.exe", "fiddler everywhere.exe"]),
    ("lantern", "Lantern", &["lantern.exe"]),
];

pub struct Registry {
    pub read: Box<dyn Fn() -> std::io::Result<Setting> + Send>,
    pub write: Box<dyn Fn(&Setting) -> std::io::Result<()> + Send>,
    /// Name of a kept neighbour tool listening on this port, if any.
    pub holder: Box<dyn Fn(u16) -> Option<String> + Send>,
}

impl Registry {
    pub fn system(data: PathBuf) -> Self {
        Self { read: Box::new(proxy::read), write: Box::new(proxy::write), holder: Box::new(move |port| holder(&data, port)) }
    }
}

/// The kept neighbour tool that listens on `port`.
pub fn holder(data: &std::path::Path, port: u16) -> Option<String> {
    let pid = crate::owner::listener(port)?;
    let name = crate::procs::list().into_iter().find(|p| p.pid == pid)?.name.to_lowercase();
    let (key, title, _) = TOOLS.iter().find(|(_, _, processes)| processes.contains(&name.as_str()))?;
    let neighbors = state::read_json(&data.join("neighbors.json")).unwrap_or(Value::Null);
    let mode = neighbors.pointer(&format!("/modes/{key}")).and_then(Value::as_str).unwrap_or("coexist");
    (mode == "coexist").then(|| title.to_string())
}

pub struct Keeper {
    pub data: PathBuf,
    pub policy: Arc<Policy>,
    pub registry: Registry,
    pub runtime: tokio::runtime::Handle,
    pub gate: Option<Arc<Gate>>,
    pub issue: String,
    pub yielded: String,
}

impl Keeper {
    pub fn new(data: PathBuf, policy: Arc<Policy>, registry: Registry, runtime: tokio::runtime::Handle) -> Self {
        Self { data, policy, registry, runtime, gate: None, issue: String::new(), yielded: String::new() }
    }

    fn settings(&self) -> serde_json::Map<String, Value> {
        state::read_json(&self.data.join(FILE)).ok().and_then(|v| v.as_object().cloned()).unwrap_or_default()
    }

    fn update(&self, changes: Value) -> serde_json::Map<String, Value> {
        let mut data = self.settings();
        if let Some(changes) = changes.as_object() {
            data.extend(changes.clone());
        }
        let _ = state::write_json(&self.data.join(FILE), &Value::Object(data.clone()), true);
        data
    }

    /// One pass; call it from the background loop (not from a tokio thread).
    pub fn tick(&mut self) -> std::io::Result<()> {
        let mut state = self.settings();
        let english = crate::policy::english(&self.data);
        if state.get("enabled").and_then(Value::as_bool) != Some(true) {
            if self.gate.is_some() || state.get("claimed").and_then(Value::as_bool) == Some(true) {
                self.release(&state)?;
            }
            self.issue.clear();
            return Ok(());
        }
        if self.gate.is_none() {
            let wanted = state.get("port").and_then(Value::as_u64).map(|p| p as u16).unwrap_or(DEFAULT_PORT);
            let decider: Arc<dyn Decider> = self.policy.clone();
            let gate = self.runtime.block_on(Gate::start(wanted, decider))?;
            if state.get("port").and_then(Value::as_u64) != Some(gate.port as u64) {
                state = self.update(json!({"port": gate.port}));
            }
            self.gate = Some(gate);
        }
        let gate = self.gate.clone().unwrap();
        let ours = format!("127.0.0.1:{}", gate.port);
        let current = (self.registry.read)()?;
        self.yielded.clear();
        if !(current.enable == 1 && current.server == ours) {
            let port = if current.enable == 1 { proxy::local_port(&current.server) } else { None };
            if let Some(name) = port.and_then(|port| (self.registry.holder)(port)) {
                self.yielded = name;
            } else {
                if state.get("claimed").and_then(Value::as_bool) != Some(true) {
                    self.update(json!({"saved": {"enable": current.enable, "server": current.server,
                                                          "override": current.override_}}));
                }
                if let Some(port) = port.filter(|&port| port != gate.port) {
                    self.update(json!({"upstream": port}));
                }
                let mut override_ = current.override_.clone();
                if !override_.contains("<local>") {
                    override_ = [override_.as_str(), "localhost;127.*;<local>"].iter()
                        .filter(|part| !part.is_empty()).cloned().collect::<Vec<_>>().join(";");
                }
                (self.registry.write)(&Setting { enable: 1, server: ours, override_ })?;
                self.update(json!({"claimed": true}));
            }
        }
        for rule in gate.open_rules() {
            if !self.policy.still_fits(&rule) {
                gate.close_rule(&rule);
            }
        }
        self.issue = if self.yielded.is_empty() {
            String::new()
        } else if english {
            format!("{} holds the system proxy. Strict mode is waiting.", self.yielded)
        } else {
            format!("Системный прокси занят программой {}. Строгий режим ждёт.", self.yielded)
        };
        Ok(())
    }

    /// Stop the gate and give the user's proxy setting back, only if it still points at the gate.
    pub fn release(&mut self, state: &serde_json::Map<String, Value>) -> std::io::Result<()> {
        if let Some(gate) = self.gate.take() {
            gate.stop();
        }
        if state.get("claimed").and_then(Value::as_bool) == Some(true) {
            let saved = state.get("saved").cloned().unwrap_or(Value::Null);
            let port = state.get("port").and_then(Value::as_u64).unwrap_or(0);
            let result = (self.registry.read)().and_then(|current| {
                if current.server.ends_with(&format!(":{port}")) {
                    (self.registry.write)(&Setting {
                        enable: saved.get("enable").and_then(Value::as_u64).unwrap_or(0) as u32,
                        server: saved.get("server").and_then(Value::as_str).unwrap_or("").to_string(),
                        override_: saved.get("override").and_then(Value::as_str).unwrap_or("").to_string(),
                    })
                } else {
                    Ok(())
                }
            });
            self.update(json!({"claimed": false, "saved": null}));
            result?;
        }
        Ok(())
    }

    /// The "strict" part of background.json.
    pub fn snapshot(&self) -> Value {
        let Some(gate) = &self.gate else { return json!({"enabled": false}) };
        let counts = &gate.counts;
        json!({"enabled": true, "port": gate.port, "upstream": self.policy.upstream(), "yielded": self.yielded,
               "counts": {"vpn": counts.vpn.load(Ordering::Relaxed), "direct": counts.direct.load(Ordering::Relaxed),
                          "block": counts.block.load(Ordering::Relaxed), "trackers": counts.trackers.load(Ordering::Relaxed)},
               "last_block": gate.last_block.lock().unwrap().clone()})
    }
}
