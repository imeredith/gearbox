// SPDX-License-Identifier: GPL-3.0-or-later
use gearbox_gbx::{Map, Replay};

pub fn map(path: &str, bytes: &[u8]) -> anyhow::Result<Map> {
    if path.to_ascii_lowercase().ends_with(".replay.gbx") {
        Replay::parse(bytes)?.embedded_map()
    } else {
        Map::parse(bytes)
    }
}
