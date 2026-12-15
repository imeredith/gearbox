// SPDX-License-Identifier: GPL-3.0-or-later
//! landmarks PACKS FILE.Map.Gbx|FILE.Replay.Gbx... > landmarks.jsonl
//!
//! Prints Gearbox's world landmarks in race order (index, flags, group, placed order, world pose
//! bits and the block or item they come from), the default start and, for a replay with one
//! driver, the recorded start index and the pose the validation session spawns at. Offline:
//! reads the files and the game packs, drives nothing. Every failure is an `error` row with
//! its stage (a map's world is also opened); each file ends with an `end` row and the output with {"done": true, ...}.
//! Built as an example of gearbox-run, which has no serde_json, so JSON is written by hand.
use anyhow::{Context, Result, ensure};
use gearbox_engine::race::{RaceWaypoint, WaypointFlags};
use gearbox_gbx::{Map, Replay};
use gearbox_packs::packs::PackSet;
use gearbox_run::Record;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::path::Path;

fn text(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 2);
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

fn opt(s: Option<&str>) -> String {
    s.map_or_else(|| "null".into(), text)
}

fn bits(words: &[f32]) -> String {
    let words: Vec<_> = words.iter().map(|w| format!("\"{:08x}\"", w.to_bits())).collect();
    format!("[{}]", words.join(","))
}

fn caught<T>(f: impl FnOnce() -> Result<T>) -> Result<T, String> {
    match catch_unwind(AssertUnwindSafe(f)) {
        Ok(Ok(v)) => Ok(v),
        Ok(Err(e)) => Err(format!("{e:#}")),
        Err(_) => Err("panic".into()),
    }
}

struct Out<'a> {
    file: &'a str,
}

impl Out<'_> {
    fn row(&self, event: &str, fields: &str) {
        let sep = if fields.is_empty() { "" } else { "," };
        println!("{{\"file\":{},\"event\":{}{sep}{fields}}}", text(self.file), text(event));
    }
    fn error(&self, stage: &str, error: &str) {
        self.row("error", &format!("\"stage\":{},\"error\":{}", text(stage), text(error)));
    }
}

/// Where each landmark comes from: blocks first, in map order, then items, in map order.
/// Block names are given only when the placed block waypoints match the block landmark count.
fn sources(
    map: &Map,
    packs: &PackSet,
    assets: &gearbox_world::statics::MapAssets<'_>,
    total: usize,
) -> Result<Vec<String>> {
    let tags = gearbox_world::statics::item_waypoint_tags(map, &assets.assets, packs)?;
    let items: Vec<_> = map
        .items
        .iter()
        .zip(&tags)
        .filter_map(|(item, tag)| Some((item, tag.as_deref()?)))
        .map(|(item, kind)| {
            format!("\"source\":\"item\",\"name\":{},\"kind\":{}", opt(item.model.as_deref()), text(kind))
        })
        .collect();
    ensure!(items.len() <= total, "{} item landmarks but {total} landmarks", items.len());
    let count = total - items.len();
    let placed: Vec<_> = map.blocks.iter().filter(|b| b.waypoint.is_some()).collect();
    let blocks = if placed.len() == count {
        placed
            .iter()
            .map(|b| {
                let tag = b.waypoint.as_ref().and_then(|w| w.tag.as_deref());
                format!("\"source\":\"block\",\"name\":{},\"tag\":{}", text(&b.name), opt(tag))
            })
            .collect()
    } else {
        vec!["\"source\":\"block\",\"name\":null".to_string(); count]
    };
    Ok(blocks.into_iter().chain(items).collect())
}

fn landmark(out: &Out, index: usize, w: &RaceWaypoint, source: &str) {
    let group = if w.group == u32::MAX { "null".into() } else { w.group.to_string() };
    let pose = w.pose.to_array();
    let respawn = w.respawn_pose.to_array();
    let respawn_pose = if respawn.map(f32::to_bits) == pose.map(f32::to_bits) {
        String::new()
    } else {
        format!(",\"respawnPose\":{}", bits(&respawn))
    };
    out.row(
        "landmark",
        &format!(
            "\"index\":{index},\"flags\":{},\"group\":{group},\"order\":{},\"respawn\":{},\"pose\":{}{respawn_pose},{source}",
            w.flags.0,
            w.order,
            w.respawn,
            bits(&pose),
        ),
    );
}

/// A failed stage and its message.
type Failure = (&'static str, String);

fn at(stage: &'static str) -> impl Fn(String) -> Failure {
    move |e| (stage, e)
}

fn probe(out: &Out, packs: &PackSet) -> Result<(), Failure> {
    let bytes = caught(|| Ok(std::fs::read(out.file)?)).map_err(at("read"))?;
    let replay = if out.file.to_ascii_lowercase().ends_with(".replay.gbx") {
        Some(caught(|| Replay::parse(&bytes)).map_err(at("parse"))?)
    } else {
        None
    };
    let map = caught(|| match &replay {
        Some(r) => {
            let map = r.embedded_map().context("decode embedded map")?;
            ensure!(map.uid.is_some() && map.uid == r.map_uid, "map UID mismatch");
            Ok(map)
        }
        None => Map::parse(&bytes),
    })
    .map_err(at("parse"))?;
    out.row(
        "map",
        &format!(
            "\"input\":{},\"mapUid\":{},\"blocks\":{},\"items\":{}",
            text(if replay.is_some() { "replay" } else { "map" }),
            opt(map.uid.as_deref()),
            map.blocks.len(),
            map.items.len()
        ),
    );
    let (gameplay, sources) = caught(|| {
        let assets =
            gearbox_world::statics::MapAssets::from_packs(packs, &gearbox_packs::catalog::PAKS, &map)?;
        let gameplay = gearbox_world::gameplay::build(&map, &assets, 0, 0)?;
        let sources = sources(&map, packs, &assets, gameplay.race.rules.waypoints.len())?;
        Ok((gameplay, sources))
    })
    .map_err(at("landmarks"))?;
    let waypoints = &gameplay.race.rules.waypoints;
    for (index, (w, source)) in waypoints.iter().zip(&sources).enumerate() {
        landmark(out, index, w, source);
    }
    out.row(
        "default",
        &format!(
            "\"index\":{},\"checkpointsPerLap\":{}",
            gameplay.spawn, gameplay.race.rules.checkpoints_per_lap
        ),
    );
    let Some(replay) = replay else {
        // A map has no recorded start. Check that its world opens, as a replay's does below.
        return caught(|| {
            gearbox_world::Prepared::new(&map, packs)?.open(Default::default())?;
            Ok(())
        })
        .map_err(at("open"));
    };

    // The same driver rule as tools/sim: one ghost with one input stream.
    if !(replay.ghosts.len() == 1 && replay.ghosts[0].inputs.len() == 1) {
        let mut streams = std::collections::BTreeMap::new();
        for g in &replay.ghosts {
            *streams.entry(g.inputs.len()).or_insert(0) += 1;
        }
        let streams: Vec<_> = streams.iter().map(|(n, ghosts)| format!("{ghosts} with {n}")).collect();
        let e = format!(
            "ambiguous driver: {} ghosts, input streams: {}; see tools/driver",
            replay.ghosts.len(),
            if streams.is_empty() { "none".into() } else { streams.join(", ") }
        );
        return Err(("driver", e));
    }
    let ghost = &replay.ghosts[0];
    let recorded = ghost.start_landmark.map_or_else(|| "null".into(), |i| i.to_string());
    out.row(
        "record",
        &format!(
            "\"recordedStart\":{recorded},\"raceTimeMs\":{},\"exe\":{}",
            ghost.race_time_ms.map_or_else(|| "null".into(), |t| t.to_string()),
            opt(ghost.exe_version.as_deref())
        ),
    );
    let session =
        caught(|| Record::from_replay(&replay)?.open_for_validation(&map, packs)).map_err(at("spawn"))?;
    let rules = &session.race.rules.waypoints;
    if rules.len() != waypoints.len()
        || rules.iter().zip(waypoints).any(|(a, b)| {
            a.flags != b.flags || a.pose.to_array().map(f32::to_bits) != b.pose.to_array().map(f32::to_bits)
        })
    {
        return Err(("spawn", "the validation world has other landmarks than the map".into()));
    }
    let Some(player) = session.race.players.first() else {
        return Err(("spawn", "the validation session has no player".into()));
    };
    let index = player.player.landmark as usize;
    let Some(start) = waypoints.get(index) else {
        return Err(("spawn", format!("spawned at landmark {index}, outside {} landmarks", waypoints.len())));
    };
    if !start.flags.contains(WaypointFlags::SPAWN) {
        return Err(("spawn", format!("spawned at landmark {index} without the start flag")));
    }
    let body = session.body();
    out.row(
        "spawn",
        &format!(
            "\"landmark\":{index},\"pos\":{},\"rot\":{}",
            bits(&body.pos.to_array()),
            bits(&body.rot.to_array())
        ),
    );
    Ok(())
}

fn main() -> Result<()> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    ensure!(args.len() >= 2, "usage: landmarks PACKS FILE.Map.Gbx|FILE.Replay.Gbx...");
    let packs = PackSet::open(Path::new(&args[0])).context("open game packs")?;
    let mut errors = 0;
    for file in &args[1..] {
        let out = Out { file };
        if let Err((stage, e)) = probe(&out, &packs) {
            out.error(stage, &e);
            errors += 1;
        }
        out.row("end", "");
    }
    println!("{{\"done\":true,\"files\":{},\"errors\":{errors}}}", args.len() - 1);
    Ok(())
}
