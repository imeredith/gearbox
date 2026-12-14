// SPDX-License-Identifier: GPL-3.0-or-later
//! List candidate maps by placed item model. No packs or simulation required.
use anyhow::{Context, Result, ensure};
use gearbox_gbx::{Map, Replay};
use serde_json::json;
use std::{collections::BTreeMap, env, fs, path::Path};

fn rotating(model: &str) -> bool {
    ["ObstacleRotor", "ObstacleTurnstile"].iter().any(|prefix| {
        model.strip_prefix(prefix).is_some_and(|suffix| suffix.starts_with(|c: char| c.is_ascii_digit()))
    })
}

fn scan(path: &Path) -> Result<()> {
    let name = path.file_name().unwrap_or_default().to_string_lossy().to_ascii_lowercase();
    let map = if name.ends_with(".map.gbx") {
        Map::parse(&fs::read(path)?)?
    } else if name.ends_with(".replay.gbx") {
        let replay = Replay::parse(&fs::read(path)?)?;
        Map::parse(replay.map_gbx.as_deref().context("missing embedded map")?)?
    } else {
        return Ok(());
    };
    let mut models = BTreeMap::new();
    for model in map.items.iter().filter_map(|item| item.model.as_deref()).filter(|m| rotating(m)) {
        *models.entry(model).or_insert(0usize) += 1;
    }
    if !models.is_empty() {
        println!(
            "{}",
            json!({"file":path, "mapUid":map.uid, "playerModel":map.player_model, "items":models})
        );
    }
    Ok(())
}

fn main() -> Result<()> {
    let mut paths = Vec::new();
    for arg in env::args_os().skip(1) {
        let path = Path::new(&arg);
        if path.is_dir() {
            for entry in fs::read_dir(path)? {
                paths.push(entry?.path());
            }
        } else {
            paths.push(path.to_owned());
        }
    }
    ensure!(!paths.is_empty(), "pass archive files or a nonempty files directory");
    paths.sort();
    paths.dedup();
    let mut errors = 0;
    for path in paths {
        if let Err(error) = scan(&path) {
            eprintln!("{}: {error:#}", path.display());
            errors += 1;
        }
    }
    ensure!(errors == 0, "{errors} files could not be scanned");
    Ok(())
}

#[test]
fn excludes_static_frames() {
    assert!(rotating("ObstacleRotor24mWing90X2Level1"));
    assert!(rotating("ObstacleTurnstile4mTripleLeftLevel2"));
    assert!(!rotating("ObstacleRotorFrame16m"));
    assert!(!rotating("ObstaclePillar2m"));
}
