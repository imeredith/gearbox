// SPDX-License-Identifier: GPL-3.0-or-later
//! Report one native Gearbox run. Use the same embedded map as /validatepath.
use anyhow::{Context, Result, ensure};
use gearbox_gbx::Replay;
use gearbox_packs::packs::PackSet;
use gearbox_run::Record;
use serde_json::json;
use std::{env, fs, path::Path};

fn main() -> Result<()> {
    let mut args = env::args_os().skip(1);
    let packs = args.next().context("expected Packs directory")?;
    let file = args.next().context("expected a replay")?;
    ensure!(args.next().is_none(), "expected exactly one replay");
    let replay = Replay::parse(&fs::read(file)?).context("decode replay")?;
    let map = replay.embedded_map().context("decode embedded map")?;
    ensure!(map.uid.is_some() && map.uid == replay.map_uid, "map UID mismatch");
    ensure!(replay.ghosts.len() == 1 && replay.ghosts[0].inputs.len() == 1, "ambiguous driver");
    let record = Record::from_replay(&replay).context("decode controls")?;
    let packs = PackSet::open(Path::new(&packs)).context("open game packs")?;
    let mut session = record.open_for_validation(&map, &packs).context("prepare world")?;
    // Same playback and overrun as Record::drive_from. Retain the session to
    // report actual respawns and crossing times, which Driven doesn't expose.
    if !record.respawns.is_empty() {
        session.track_respawns();
    }
    let duration = (i64::from(record.time_ms) - i64::from(record.run.t0)).max(0);
    let ticks = (duration as usize).div_ceil(10).max(record.run.controls.len());
    for tick in 0..ticks + 100 {
        ensure!(record.step(&mut session, tick), "respawn unavailable at tick {tick}");
        if session.race().is_some_and(|race| race.finish.is_some()) {
            break;
        }
    }
    let race = session.race().context("missing race")?;
    println!(
        "{}",
        json!({
            "mapUid": map.uid, "declaredMs": record.time_ms, "timeMs":race.finish,
            "checkpoints": race.checkpoints.len(), "respawns":session.respawn_count(),
            "splits":race.checkpoints, "declaredSplits":record.checkpoints_ms,
            "endMs":session.race_ms(), "buildDate":record.build_date()
        })
    );
    Ok(())
}
