// SPDX-License-Identifier: GPL-3.0-or-later
//! Emit saved vehicle positions and the local Gearbox playback in one JSON document.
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
    ensure!(
        map.uid.as_ref().is_some_and(|uid| !uid.is_empty()) && map.uid == replay.map_uid,
        "map UID mismatch"
    );
    ensure!(replay.ghosts.len() == 1 && replay.ghosts[0].inputs.len() == 1, "ambiguous driver");
    let record = Record::from_replay(&replay).context("decode controls")?;
    let ghost = &replay.ghosts[0];
    ensure!(record.time_ms > 0, "missing saved finish");
    ensure!(
        matches!(ghost.player_model.as_deref(), Some("CarSport" | "CarSnow" | "CarRally" | "CarDesert")),
        "unsupported player model"
    );
    let mut vehicles = ghost.record_entities().filter(|e| e.samples.iter().any(|s| s.vehicle.is_some()));
    let entity = vehicles.next().context("no saved vehicle")?;
    ensure!(vehicles.next().is_none(), "ambiguous saved vehicles");
    let mut saved = Vec::new();
    for sample in &entity.samples {
        let vehicle = sample.vehicle.as_ref().context("undecoded vehicle sample")?;
        saved.push((sample.time_ms, vehicle.position));
    }
    let packs = PackSet::open(Path::new(&packs)).context("open game packs")?;
    let mut session = record.open_for_validation(&map, &packs).context("prepare world")?;
    // Same playback and overrun as Record::drive_from. Retain the session to
    // report actual respawns and crossing times, which Driven doesn't expose.
    if !record.respawns.is_empty() {
        session.track_respawns();
    }
    let duration = (i64::from(record.time_ms) - i64::from(record.run.t0)).max(0);
    let ticks = (duration as usize).div_ceil(10).max(record.run.controls.len());
    let mut trace = Vec::new();
    let mut respawn_ms = Vec::new();
    let mut immediate_ms = Vec::new();
    for tick in 0..ticks + 100 {
        let start_ms = session.race_ms();
        ensure!(record.step(&mut session, tick), "respawn unavailable at tick {tick}");
        // A repeated input can restart the saved animation without increasing the count.
        if record.respawns.iter().any(|r| r.tick == tick) {
            respawn_ms.push(start_ms);
            if session.vehicle().frozen_until <= session.clock.now {
                immediate_ms.push(start_ms);
            }
        }
        trace.push((session.race_ms(), session.vehicle().pos.quantize(0.001).to_array()));
        if session.race().is_some_and(|race| race.finish.is_some()) {
            break;
        }
    }
    let race = session.race().context("missing race")?;
    println!(
        "{}",
        json!({
            "saved": saved, "trace": trace, "playerModel": ghost.player_model,
            "mapUid": map.uid, "declaredMs": record.time_ms, "timeMs":race.finish,
            "checkpoints": race.checkpoints.len(), "respawns":session.respawn_count(),
            "respawnMs": respawn_ms, "immediateRespawnMs": immediate_ms,
            "splits":race.checkpoints, "declaredSplits":ghost.checkpoints_ms,
            "endMs":session.race_ms(), "buildDate":record.build_date()
        })
    );
    Ok(())
}
