//! Site and app rules (routing-rules.json), shared with the old app (routing_rules.py, strict_gate.py).
use serde::Deserialize;
use std::path::Path;

#[derive(Debug, Clone, Deserialize, PartialEq)]
pub struct Rule {
    pub id: String,
    pub kind: String,
    pub name: String,
    pub target: String,
    #[serde(default)]
    pub profile: Option<String>,
    #[serde(default)]
    pub browser: Option<String>,
    #[serde(default)]
    pub keep_server: bool,
    #[serde(default)]
    pub private_only: bool,
    #[serde(default)]
    pub isolated: bool,
    #[serde(default)]
    pub parent: Option<String>,
}

pub const FILE: &str = "routing-rules.json";

/// Sites that live on several domains: a rule for the first covers the others (strict_gate.FAMILIES).
pub const FAMILIES: &[(&str, &[&str])] = &[
    ("youtube.com", &["youtu.be", "googlevideo.com", "ytimg.com", "ggpht.com", "youtube-nocookie.com",
                      "youtubei.googleapis.com", "youtube.googleapis.com", "yt.be"]),
    ("instagram.com", &["cdninstagram.com", "fbcdn.net", "igcdn.com"]),
    ("facebook.com", &["fbcdn.net", "fb.com", "facebook.net", "fbsbx.com"]),
    ("x.com", &["twitter.com", "twimg.com", "t.co"]),
    ("twitter.com", &["x.com", "twimg.com", "t.co"]),
    ("discord.com", &["discord.gg", "discordapp.com", "discordapp.net", "discord.media", "discordcdn.com"]),
    ("chatgpt.com", &["openai.com", "oaistatic.com", "oaiusercontent.com", "chat.openai.com"]),
    ("openai.com", &["chatgpt.com", "oaistatic.com", "oaiusercontent.com"]),
    ("claude.ai", &["anthropic.com", "claudeusercontent.com", "claude.com"]),
    ("netflix.com", &["nflxvideo.net", "nflximg.net", "nflxext.com", "nflxso.net"]),
    ("tiktok.com", &["tiktokcdn.com", "tiktokv.com", "ttwstatic.com", "byteoversea.com", "ibytedtos.com"]),
    ("spotify.com", &["scdn.co", "spotifycdn.com", "spotify.net"]),
    ("twitch.tv", &["ttvnw.net", "jtvnw.net", "twitchcdn.net"]),
    ("linkedin.com", &["licdn.com"]),
    ("soundcloud.com", &["sndcdn.com"]),
    ("medium.com", &["medium.org"]),
    ("notion.so", &["notion.site", "notion.com"]),
    ("figma.com", &["figma.net"]),
    ("gemini.google.com", &["bard.google.com"]),
];

/// The host of a URL, lower case, without "www." handling (like urlsplit(url).hostname).
pub fn hostname(url: &str) -> String {
    let rest = url.split_once("://").map(|(_, rest)| rest).unwrap_or(url);
    let authority = rest.split(['/', '?', '#']).next().unwrap_or("");
    let authority = authority.rsplit_once('@').map(|(_, host)| host).unwrap_or(authority);
    let host = if let Some(inner) = authority.strip_prefix('[') {
        inner.split(']').next().unwrap_or("")
    } else {
        authority.split(':').next().unwrap_or("")
    };
    host.to_lowercase()
}

/// The domains a site rule covers: its own host (without www.) plus its family.
pub fn site_domains(rule: &Rule) -> Vec<String> {
    let mut host = hostname(&rule.target).trim_matches('.').to_string();
    if let Some(stripped) = host.strip_prefix("www.") {
        host = stripped.to_string();
    }
    let mut domains = vec![host.clone()];
    for (root, related) in FAMILIES {
        if host == *root || host.ends_with(&format!(".{root}")) {
            for item in *related {
                if !domains.iter().any(|known| known == item) {
                    domains.push(item.to_string());
                }
            }
        }
    }
    domains
}

pub fn matches(host: &str, domains: &[String]) -> bool {
    let host = host.to_lowercase();
    let host = host.trim_matches('.');
    domains.iter().any(|item| host == item || host.ends_with(&format!(".{item}")))
}

/// Windows path comparison (os.path.normcase).
pub fn normcase(path: &str) -> String {
    path.replace('/', "\\").to_lowercase()
}

pub fn load(folder: &Path) -> Vec<Rule> {
    crate::state::read_json(&folder.join(FILE))
        .ok()
        .and_then(|value| serde_json::from_value::<Vec<Rule>>(value).ok())
        .unwrap_or_default()
}

/// The rule for a connection: an app rule for the program first, then the first site rule for the host.
pub fn rule_for<'a>(rules: &'a [Rule], host: &str, exe: Option<&str>) -> Option<&'a Rule> {
    if let Some(exe) = exe {
        let wanted = normcase(exe);
        if let Some(rule) = rules.iter().find(|rule| rule.kind == "app" && normcase(&rule.target) == wanted) {
            return Some(rule);
        }
    }
    rules.iter().find(|rule| rule.kind == "site" && matches(host, &site_domains(rule)))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn site(target: &str) -> Rule {
        Rule { id: "a".into(), kind: "site".into(), name: "n".into(), target: target.into(), profile: None,
               browser: None, keep_server: false, private_only: false, isolated: false, parent: None }
    }

    #[test]
    fn families_and_subdomains() {
        let rule = site("https://www.youtube.com/");
        let domains = site_domains(&rule);
        assert!(matches("i.ytimg.com", &domains));
        assert!(matches("WWW.YouTube.com.", &domains));
        assert!(!matches("notyoutube.com", &domains));
    }

    #[test]
    fn hostnames() {
        assert_eq!(hostname("https://user@Example.com:8443/a?b"), "example.com");
        assert_eq!(hostname("http://[::1]:80/"), "::1");
        assert_eq!(hostname("example.org"), "example.org");
    }

    #[test]
    fn app_rule_wins() {
        let mut app = site("C:/Apps/Discord.exe");
        app.kind = "app".into();
        app.id = "b".into();
        let rules = vec![site("https://discord.com"), app];
        assert_eq!(rule_for(&rules, "discord.com", Some(r"c:\apps\discord.exe")).unwrap().id, "b");
        assert_eq!(rule_for(&rules, "cdn.discordapp.com", None).unwrap().id, "a");
    }
}
