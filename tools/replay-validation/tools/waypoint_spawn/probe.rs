// SPDX-License-Identifier: GPL-3.0-or-later
//! waypoint_spawn MAP.Map.Gbx > gearbox.jsonl
//!
//! Prints Gearbox's item-local spawn pose (12 f32 words as bits) for every item file
//! embedded in a map. Reads the map file only: no packs, placements or driving.
//! The last line is {"done": true, ...}, so a cut-off file is recognisable.
use gearbox_gbx::Map;
use gearbox_packs::spawn::{item_landmark, item_waypoint_tag};
use serde_json::json;
use std::panic::{AssertUnwindSafe, catch_unwind};

fn hex(words: &[u32]) -> Vec<String> {
    words.iter().map(|w| format!("{w:08x}")).collect()
}

fn caught<T>(f: impl FnOnce() -> anyhow::Result<T>) -> Result<T, String> {
    match catch_unwind(AssertUnwindSafe(f)) {
        Ok(Ok(v)) => Ok(v),
        Ok(Err(e)) => Err(format!("{e:#}")),
        Err(_) => Err("panic".into()),
    }
}

fn main() -> anyhow::Result<()> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    anyhow::ensure!(args.len() == 1, "usage: waypoint_spawn MAP.Map.Gbx");
    let map = Map::parse(&std::fs::read(&args[0])?)?;
    let files: Vec<_> = map.embedded.files.iter().collect();
    let is = |path: &str, suffix: &str| path.to_ascii_lowercase().ends_with(suffix);
    println!(
        "{}",
        json!({"mapUid": map.uid, "embeddedFiles": files.len(),
               "embeddedBlocks": files.iter().filter(|f| is(&f.path, ".block.gbx")).count()})
    );
    let mut items = 0;
    for file in files.iter().filter(|f| is(&f.path, ".item.gbx")) {
        items += 1;
        let mut row = json!({"path": file.path});
        match caught(|| item_waypoint_tag(&file.data)) {
            Ok(tag) => row["tag"] = json!(tag),
            Err(e) => row["tagError"] = json!(e),
        }
        match caught(|| item_landmark(&file.data)) {
            Ok(pose) => row["pose"] = json!(hex(&pose)),
            Err(e) => row["error"] = json!(e),
        }
        println!("{row}");
    }
    println!("{}", json!({"done": true, "items": items}));
    Ok(())
}
