//! Strict mode gate: a local HTTP proxy in front of the VPN client (port of strict_gate.Gate).
//!
//! For every connection the decider says: through the VPN client's local proxy, straight out, or
//! refused with a small page. Tunnels of a rule can be closed at once when its server stops being active.
use std::collections::HashMap;
use std::net::{Ipv4Addr, SocketAddr, SocketAddrV4};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use tokio::task::AbortHandle;
use tokio::time::timeout;

pub const DEFAULT_PORT: u16 = 10850;
const HEAD_LIMIT: usize = 64 * 1024;
const BLOCK_PAGE: &str = "<!doctype html><meta charset=\"utf-8\"><title>Яйцегейт</title>\n<body style=\"font:16px system-ui;background:#171614;color:#f1ede6;display:grid;place-items:center;height:90vh\">\n<div style=\"max-width:460px;text-align:center\"><div style=\"font-size:54px\">🥚</div>\n<h2>Яйцегейт закрыл доступ</h2><p style=\"color:#b9b2a7\">{reason}</p></div></body>";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Action {
    Vpn,
    Direct,
    Block,
}

#[derive(Debug, Clone)]
pub struct Decision {
    pub action: Action,
    pub reason: String,
    pub rule: Option<String>,
    pub tracker: bool,
}

impl Decision {
    pub fn vpn(rule: Option<String>) -> Self {
        Self { action: Action::Vpn, reason: String::new(), rule, tracker: false }
    }
    pub fn direct() -> Self {
        Self { action: Action::Direct, reason: String::new(), rule: None, tracker: false }
    }
    pub fn block(reason: impl Into<String>, rule: Option<String>) -> Self {
        Self { action: Action::Block, reason: reason.into(), rule, tracker: false }
    }
    pub fn tracker() -> Self {
        Self { action: Action::Block, reason: "Трекер заблокирован.".into(), rule: None, tracker: true }
    }
}

/// Who answers for each connection. `decide` may take seconds (switching a server), it runs off the
/// network threads.
pub trait Decider: Send + Sync + 'static {
    fn decide(&self, host: &str, exe: Option<&str>, pid: Option<u32>) -> Decision;
    fn upstream(&self) -> Option<u16>;
}

#[derive(Default)]
pub struct Counts {
    pub vpn: AtomicU64,
    pub direct: AtomicU64,
    pub block: AtomicU64,
    pub trackers: AtomicU64,
}

pub struct Gate {
    pub port: u16,
    pub counts: Counts,
    pub last_block: Mutex<String>,
    tunnels: Mutex<HashMap<String, Vec<AbortHandle>>>,
    accept: Mutex<Option<AbortHandle>>,
    owners: crate::owner::Owners,
    decider: Arc<dyn Decider>,
}

impl Gate {
    /// Listen on 127.0.0.1:port (or any free port when it is taken) and serve in the background.
    pub async fn start(port: u16, decider: Arc<dyn Decider>) -> std::io::Result<Arc<Gate>> {
        let listener = match TcpListener::bind((Ipv4Addr::LOCALHOST, port)).await {
            Ok(listener) => listener,
            Err(_) => TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).await?,
        };
        let port = listener.local_addr()?.port();
        let gate = Arc::new(Gate {
            port,
            counts: Counts::default(),
            last_block: Mutex::new(String::new()),
            tunnels: Mutex::new(HashMap::new()),
            accept: Mutex::new(None),
            owners: Default::default(),
            decider,
        });
        let serving = gate.clone();
        let task = tokio::spawn(async move {
            loop {
                let Ok((client, peer)) = listener.accept().await else { continue };
                let gate = serving.clone();
                tokio::spawn(async move { gate.handle(client, peer).await });
            }
        });
        *gate.accept.lock().unwrap() = Some(task.abort_handle());
        Ok(gate)
    }

    pub fn stop(&self) {
        if let Some(task) = self.accept.lock().unwrap().take() {
            task.abort();
        }
        for (_, handles) in self.tunnels.lock().unwrap().drain() {
            handles.into_iter().for_each(|handle| handle.abort());
        }
    }

    /// Close every open tunnel of a rule (its server is no longer the active one).
    pub fn close_rule(&self, rule: &str) {
        if let Some(handles) = self.tunnels.lock().unwrap().remove(rule) {
            handles.into_iter().for_each(|handle| handle.abort());
        }
    }

    pub fn open_rules(&self) -> Vec<String> {
        self.tunnels.lock().unwrap().iter().filter(|(_, v)| !v.is_empty()).map(|(k, _)| k.clone()).collect()
    }

    fn owner(&self, peer: SocketAddr) -> (Option<u32>, Option<String>) {
        let SocketAddr::V4(peer) = peer else { return (None, None) };
        let pid = crate::owner::connection_owner(peer, SocketAddrV4::new(Ipv4Addr::LOCALHOST, self.port));
        (pid, pid.and_then(|pid| self.owners.path(pid)))
    }

    async fn handle(self: Arc<Self>, mut client: TcpStream, peer: SocketAddr) {
        let _ = client.set_nodelay(true);
        let Ok(Some((head, rest))) = timeout(Duration::from_secs(20), read_head(&mut client)).await else { return };
        let mut lines = head.split("\r\n");
        let first: Vec<&str> = lines.next().unwrap_or("").split(' ').collect();
        let (method, target) = (first.first().copied().unwrap_or(""), first.get(1).copied().unwrap_or(""));
        let connect = method.eq_ignore_ascii_case("CONNECT");
        let (host, port) = if connect {
            let (host, port) = target.rsplit_once(':').unwrap_or((target, "443"));
            (host.trim_matches(['[', ']']).to_string(), port.parse::<u16>().unwrap_or(443))
        } else {
            let lower = target.to_ascii_lowercase();
            if !lower.starts_with("http://") {
                let _ = client.write_all(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n").await;
                return;
            }
            let host = crate::rules::hostname(target);
            let authority = target[7..].split(['/', '?', '#']).next().unwrap_or("");
            let port = authority.rsplit_once(':').and_then(|(_, p)| p.parse().ok()).unwrap_or(80);
            if host.is_empty() {
                let _ = client.write_all(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n").await;
                return;
            }
            (host, port)
        };
        let headers: Vec<&str> = lines
            .filter(|line| {
                let lower = line.to_ascii_lowercase();
                !line.is_empty() && !lower.starts_with("proxy-connection:") && !lower.starts_with("connection:")
                    && !lower.starts_with("keep-alive:")
            })
            .collect();

        let me = self.clone();
        let asked = host.clone();
        let decision = tokio::task::spawn_blocking(move || {
            let (pid, exe) = me.owner(peer);
            me.decider.decide(&asked, exe.as_deref(), pid)
        })
        .await
        .unwrap_or_else(|_| Decision::block("Внутренняя ошибка Яйцегейта.", None));

        match decision.action {
            Action::Vpn => self.counts.vpn.fetch_add(1, Ordering::Relaxed),
            Action::Direct => self.counts.direct.fetch_add(1, Ordering::Relaxed),
            Action::Block => self.counts.block.fetch_add(1, Ordering::Relaxed),
        };
        if decision.tracker {
            self.counts.trackers.fetch_add(1, Ordering::Relaxed);
            let _ = client.write_all(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\nContent-Length: 0\r\n\r\n").await;
            return;
        }
        if decision.action == Action::Block {
            *self.last_block.lock().unwrap() = format!("{host} · {}", decision.reason);
            let body = BLOCK_PAGE.replace("{reason}", &escape(&decision.reason));
            let reply = format!("HTTP/1.1 403 Forbidden\r\nContent-Type: text/html; charset=utf-8\r\nConnection: close\r\nContent-Length: {}\r\n\r\n{body}", body.len());
            let _ = client.write_all(reply.as_bytes()).await;
            return;
        }
        let upstream = match self.open(&decision, connect, method, target, &host, port, &headers, &mut client).await {
            Ok(stream) => stream,
            Err(_) => {
                let _ = client.write_all(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n").await;
                return;
            }
        };
        let mut upstream = upstream;
        if !rest.is_empty() && upstream.write_all(&rest).await.is_err() {
            return;
        }
        let relay = tokio::spawn(async move {
            let _ = tokio::io::copy_bidirectional(&mut client, &mut upstream).await;
        });
        let key = decision.rule.clone().unwrap_or_default();
        if !key.is_empty() {
            self.tunnels.lock().unwrap().entry(key.clone()).or_default().push(relay.abort_handle());
        }
        let handle_id = relay.id();
        let _ = relay.await;
        if !key.is_empty() {
            if let Some(list) = self.tunnels.lock().unwrap().get_mut(&key) {
                list.retain(|handle| handle.id() != handle_id);
            }
        }
    }

    #[allow(clippy::too_many_arguments)]
    async fn open(&self, decision: &Decision, connect: bool, method: &str, target: &str, host: &str, port: u16,
                  headers: &[&str], client: &mut TcpStream) -> std::io::Result<TcpStream> {
        let connect_to = |address: String| async move {
            timeout(Duration::from_secs(10), TcpStream::connect(address)).await.map_err(std::io::Error::other)?
        };
        if decision.action == Action::Vpn {
            let upstream_port = self.decider.upstream().ok_or_else(|| std::io::Error::other("no VPN"))?;
            let mut upstream = connect_to(format!("127.0.0.1:{upstream_port}")).await?;
            let _ = upstream.set_nodelay(true);
            if connect {
                upstream.write_all(format!("CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n").as_bytes()).await?;
                let (reply, extra) = timeout(Duration::from_secs(20), read_head(&mut upstream)).await
                    .map_err(std::io::Error::other)?.ok_or_else(|| std::io::Error::other("no reply"))?;
                if reply.split(' ').nth(1) != Some("200") {
                    return Err(std::io::Error::other("refused"));
                }
                client.write_all(b"HTTP/1.1 200 Connection established\r\n\r\n").await?;
                if !extra.is_empty() {
                    client.write_all(&extra).await?;
                }
            } else {
                upstream.write_all(request(method, target, headers).as_bytes()).await?;
            }
            Ok(upstream)
        } else {
            let mut upstream = connect_to(format!("{host}:{port}")).await?;
            let _ = upstream.set_nodelay(true);
            if connect {
                client.write_all(b"HTTP/1.1 200 Connection established\r\n\r\n").await?;
            } else {
                let after = &target[7..];
                let path = after.find('/').map(|index| &after[index..]).unwrap_or("/");
                let path = path.split('#').next().unwrap_or("/");
                upstream.write_all(request(method, path, headers).as_bytes()).await?;
            }
            Ok(upstream)
        }
    }
}

fn request(method: &str, target: &str, headers: &[&str]) -> String {
    let mut text = format!("{method} {target} HTTP/1.1\r\n");
    for header in headers {
        text.push_str(header);
        text.push_str("\r\n");
    }
    text.push_str("Connection: close\r\n\r\n");
    text
}

fn escape(text: &str) -> String {
    text.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;")
}

/// Read up to the end of the HTTP head; returns the head (latin-1) and the bytes after it.
async fn read_head(stream: &mut TcpStream) -> Option<(String, Vec<u8>)> {
    let mut data = Vec::with_capacity(1024);
    let mut chunk = [0u8; 8192];
    loop {
        if let Some(end) = data.windows(4).position(|window| window == b"\r\n\r\n") {
            let head: String = data[..end].iter().map(|&byte| byte as char).collect();
            return Some((head, data[end + 4..].to_vec()));
        }
        let read = stream.read(&mut chunk).await.ok()?;
        if read == 0 || data.len() > HEAD_LIMIT {
            return None;
        }
        data.extend_from_slice(&chunk[..read]);
    }
}
