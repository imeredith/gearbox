// SPDX-License-Identifier: GPL-3.0-or-later
//! Find the ghost and input stream that dedicated server build 128182 validates.
//! Fail closed unless the replay holds one possible driver. See README.md for the evidence.
use anyhow::{Context, Result, bail, ensure};
use gearbox_gbx::{Ghost, Replay, container::Container};
use serde_json::{Value, json};

const TIME: u32 = 0x0309_2005;
const RESPAWNS: u32 = 0x0309_2008;
const SCORE: u32 = 0x0309_200A;
const INPUTS: u32 = 0x0309_201D;
/// Repeats the result. The server keeps these values, while Gearbox skips the chunk.
const RESULT: u32 = 0x0309_202B;

/// The one payload of this chunk. The server's choice for a missing or repeated one is untested.
fn chunk<'a>(ghost: &Ghost, body: &'a [u8], id: u32) -> Result<&'a [u8]> {
    let mut found = ghost.chunks.iter().filter(|chunk| chunk.0 == id);
    match (found.next(), found.next()) {
        (Some((_, range)), None) => body.get(range.clone()).context("chunk outside the body"),
        _ => bail!("expected one chunk {id:08X}"),
    }
}

fn word(bytes: &[u8], index: usize) -> Result<i32> {
    let bytes = bytes.get(4 * index..4 * index + 4).context("short chunk")?;
    Ok(i32::from_le_bytes(bytes.try_into()?))
}

/// The server's test: the first input stream has ticks, and the ghost has any kind of result.
fn eligible(ghost: &Ghost, body: &[u8]) -> Result<bool> {
    let result = chunk(ghost, body, RESULT)?;
    ensure!(word(result, 0)? == 1, "unknown result version");
    let [time, score, respawns] = [word(result, 1)?, word(result, 2)?, word(result, 3)?];
    for (id, value) in [(TIME, time), (SCORE, score), (RESPAWNS, respawns)] {
        ensure!(word(chunk(ghost, body, id)?, 0)? == value, "chunk {id:08X} disagrees with the result");
    }
    chunk(ghost, body, INPUTS)?;
    Ok(ghost.inputs.first().is_some_and(|stream| stream.ticks > 0)
        && (time != -1 || respawns != -1 || score != 0))
}

/// Keep only the driver in `replay` and describe the choice.
///
/// `traced` names a ghost that `run.sh` saw the server select. It allows a replay with several
/// possible drivers to be played as a control, but only for that ghost.
pub fn driver(replay: &mut Replay, file: &[u8], traced: Option<usize>) -> Result<Value> {
    let ghosts = replay.ghosts.len();
    // The official adapter's own gate. Nothing to select, so never reject what it accepts.
    if ghosts == 1 && replay.ghosts[0].inputs.len() == 1 && traced.is_none_or(|index| index == 0) {
        return Ok(
            json!({"ghost": 0, "stream": 0, "ghosts": 1, "streams": 1, "eligible": [0], "rule": "single"}),
        );
    }
    let body = Container::parse(file)?.body;
    let mut found = Vec::new();
    for (index, ghost) in replay.ghosts.iter().enumerate() {
        if eligible(ghost, &body).with_context(|| format!("ambiguous driver: ghost {index}"))? {
            found.push(index);
        }
    }
    let &first = found.first().context("ambiguous driver: no ghost has both inputs and a result")?;
    match traced {
        Some(index) => {
            ensure!(index == first, "ambiguous driver: the server selects ghost {first}, not {index}")
        }
        None => ensure!(found.len() == 1, "ambiguous driver: {} possible ghosts {found:?}", found.len()),
    }
    let mut ghost = replay.ghosts.swap_remove(first);
    ensure!(ghost.race_time_ms.is_some(), "ambiguous driver: ghost {first} is an incomplete race");
    ensure!(
        ghost.validate_map_uid.is_some() && ghost.validate_map_uid == replay.map_uid,
        "ambiguous driver: ghost {first} names another map"
    );
    // The server loads record 0 and never reads the others or their start times.
    let streams = ghost.inputs.len();
    ghost.inputs.truncate(1);
    replay.ghosts = vec![ghost];
    let rule = if traced.is_some() { "traced" } else { "only candidate" };
    Ok(
        json!({"ghost": first, "stream": 0, "ghosts": ghosts, "streams": streams, "eligible": found, "rule": rule}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    const SKIP: u32 = 0x534B_4950;
    const FACADE: u32 = 0xFACA_DE01;
    const CLASS_REPLAY: u32 = 0x0309_3000;
    const CLASS_GHOST: u32 = 0x0309_2000;
    const NONE: i32 = -1;
    /// time, score, respawns
    const UNFINISHED: [i32; 3] = [NONE, 0, NONE];

    /// A ghost whose older chunks hold `old` and whose newer chunk holds `new`.
    fn ghost(old: [i32; 3], new: [i32; 3], ticks: &[u32]) -> Vec<u32> {
        let mut words = vec![TIME, old[0] as u32, RESPAWNS, old[2] as u32, SCORE, old[1] as u32];
        // Format 4: version, start time, race offset, ticks and an empty payload per stream.
        words.extend([INPUTS, SKIP, 8 + 20 * ticks.len() as u32, 4, ticks.len() as u32]);
        for (index, &ticks) in ticks.iter().enumerate() {
            words.extend([12, 100_000 - index as u32, -1510i32 as u32, ticks, 0]);
        }
        words.extend([RESULT, SKIP, 16, 1]);
        words.extend(new.map(|value| value as u32));
        words.push(FACADE);
        words
    }

    fn same(result: [i32; 3], ticks: &[u32]) -> Vec<u32> {
        ghost(result, result, ticks)
    }

    fn replay(ghosts: &[Vec<u32>]) -> Vec<u8> {
        let mut words = vec![CLASS_REPLAY, 0, 4, 0, 0x0309_3014, 10, ghosts.len() as u32];
        for (index, ghost) in ghosts.iter().enumerate() {
            words.extend([index as u32 + 1, CLASS_GHOST]);
            words.extend(ghost);
        }
        words.extend([0, 0, FACADE]);
        let mut bytes = b"GBX\x06\0BUUR".to_vec();
        bytes.extend(words.into_iter().flat_map(u32::to_le_bytes));
        bytes
    }

    fn select(ghosts: &[Vec<u32>], traced: Option<usize>) -> Result<(Value, Replay)> {
        let file = replay(ghosts);
        let mut replay = Replay::parse(&file)?;
        assert_eq!(replay.ghosts.len(), ghosts.len());
        replay.map_uid = Some("map".into());
        replay.ghosts.iter_mut().for_each(|ghost| ghost.validate_map_uid = Some("map".into()));
        let driver = driver(&mut replay, &file, traced)?;
        assert_eq!((replay.ghosts.len(), replay.ghosts[0].inputs.len()), (1, 1));
        Ok((driver, replay))
    }

    fn rejects(ghosts: &[Vec<u32>], traced: Option<usize>, message: &str) {
        let error = format!("{:#}", select(ghosts, traced).err().expect("accepted"));
        assert!(error.starts_with("ambiguous driver") && error.contains(message), "{error}");
    }

    #[test]
    fn the_only_ghost_with_a_result_drives_56821() {
        let idle = || same(UNFINISHED, &[979]);
        let ghosts = [idle(), idle(), same([12600, 0, NONE], &[2218]), idle(), same(UNFINISHED, &[])];
        let (driver, replay) = select(&ghosts, None).unwrap();
        assert_eq!(
            (&driver["ghost"], &driver["ghosts"], &driver["eligible"]),
            (&json!(2), &json!(5), &json!([2]))
        );
        assert_eq!((replay.ghosts[0].race_time_ms, replay.ghosts[0].inputs[0].ticks), (Some(12600), 2218));
    }

    #[test]
    fn the_first_stream_drives_250651() {
        for ticks in [[2035, 1882], [1882, 2035]] {
            let (driver, replay) = select(&[same([18710, 4, 0], &ticks)], None).unwrap();
            assert_eq!((&driver["stream"], &driver["streams"]), (&json!(0), &json!(2)));
            assert_eq!(replay.ghosts[0].inputs[0].ticks, ticks[0] as usize);
        }
    }

    #[test]
    fn several_results_need_the_traced_ghost() {
        // 180549: the server takes the first, which is neither the fastest nor the slowest.
        let mut ghosts = vec![same(UNFINISHED, &[9])];
        ghosts.extend([12934, 12976, 11368].map(|time| same([time, 0, NONE], &[2000])));
        rejects(&ghosts, None, "3 possible ghosts [1, 2, 3]");
        for wrong in [0, 2, 3, 9] {
            rejects(&ghosts, Some(wrong), "selects ghost 1");
        }
        let (driver, replay) = select(&ghosts, Some(1)).unwrap();
        assert_eq!((&driver["rule"], replay.ghosts[0].race_time_ms), (&json!("traced"), Some(12934)));
    }

    #[test]
    fn an_unfinished_ghost_with_respawns_or_score_is_a_candidate() {
        for partial in [[NONE, 0, 0], [NONE, 1, NONE]] {
            let ghosts = [same(partial, &[979]), same([12600, 0, NONE], &[2218])];
            rejects(&ghosts, None, "2 possible ghosts");
            rejects(&ghosts, Some(0), "incomplete race");
        }
        // Without ticks in its first stream it cannot drive, even when a later stream has some.
        let ghosts = [same([1, 0, 0], &[0, 5]), same([12600, 0, NONE], &[2218])];
        assert_eq!(select(&ghosts, None).unwrap().0["ghost"], 1);
    }

    #[test]
    fn missing_repeated_or_conflicting_results_are_rejected() {
        let finished = [12600, 0, NONE];
        for old in [UNFINISHED, [12600, 1, NONE], [12600, 0, 0]] {
            rejects(&[same(UNFINISHED, &[9]), ghost(old, finished, &[9])], None, "disagrees");
        }
        let mut repeated = same(finished, &[9]);
        repeated.splice(0..0, [TIME, 12600]);
        rejects(&[same(UNFINISHED, &[9]), repeated], None, "expected one chunk 03092005");
        rejects(&[same(finished, &[9]), vec![FACADE]], None, "expected one chunk 0309202B");
        rejects(&[same(UNFINISHED, &[9]), same(UNFINISHED, &[9])], None, "no ghost has both");
        rejects(&[], None, "no ghost has both");
    }

    #[test]
    fn the_official_single_driver_gate_is_unchanged() {
        // Gearbox alone decides here, also for metadata this rule would refuse.
        assert_eq!(select(&[ghost(UNFINISHED, [5, 0, 0], &[9])], None).unwrap().0["rule"], "single");
        rejects(&[same([5, 0, 0], &[9])], Some(1), "selects ghost 0");
    }

    #[test]
    fn a_driver_for_another_map_is_rejected() {
        let file = replay(&[same(UNFINISHED, &[9]), same([12600, 0, NONE], &[9])]);
        for uid in [None, Some("other".to_string())] {
            let mut replay = Replay::parse(&file).unwrap();
            replay.map_uid = Some("map".into());
            replay.ghosts[1].validate_map_uid = uid;
            assert!(driver(&mut replay, &file, None).unwrap_err().to_string().contains("another map"));
        }
    }
}
