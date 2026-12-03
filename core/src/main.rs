#![windows_subsystem = "windows"]
//! yaytsegate-core: the background part of Яйцегейт (in progress, see docs/REWRITE.md).
fn main() {
    let folder = ygcore::state::env_dir();
    let rules = ygcore::rules::load(&folder);
    eprintln!("rules: {}", rules.len());
}
