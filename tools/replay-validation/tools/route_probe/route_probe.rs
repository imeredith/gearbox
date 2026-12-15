// SPDX-License-Identifier: GPL-3.0-or-later
//!
//! route_probe [--beam N] PACKS MAP_OR_REPLAY EDITS_OUT.json SECONDS GOAL...
//!
//! Diagnostic only. Searches synthetic inputs (a beam search over 11 fixed
//! control sets held for 300 ms) that steer the car from the map's start
//! towards each GOAL in turn. A GOAL is a world point `X,Y,Z`, or a point in
//! the local frame of a moving body that follows the body: `mN:X,Y,Z` uses the
//! body numbering of `tools/item_models/moving_bodies`, `bN:X,Y,Z` the position
//! in Gearbox's body array at the race start. It writes the inputs as input
//! editor edits to a new file and prints a JSON report of the closest approach
//! of the car's origin to each goal. A small distance is not a contact.
use anyhow::{Context, Result, bail, ensure};
use gearbox_engine::dyna::{BodyHandle, Dyna, constants::ACTIVE_HANDLE};
use gearbox_engine::{Controls, Session, Vec3, ghost::PlaybackTarget};
use gearbox_packs::packs::PackSet;
use serde_json::json;
use std::{collections::HashSet, env, fs, io::Write, path::Path};

#[path = "../item_models/input.rs"]
mod input;

/// (steer -127..127, accelerate 0/1, brake 0/1), in the input editor's units.
const ACTS: [(i32, u8, u8); 11] = [
    (0, 1, 0),
    (-127, 1, 0),
    (127, 1, 0),
    (-50, 1, 0),
    (50, 1, 0),
    (-127, 1, 1),
    (127, 1, 1),
    (0, 0, 1),
    (-127, 0, 1),
    (127, 0, 1),
    (0, 0, 0),
];
/// Ticks each choice is held: 300 ms.
const CHUNK: usize = 30;
const BEAM: usize = 80;
const MAX_BEAM: usize = 1000;
const MAX_SECONDS: usize = 120;
/// The search moves on to the next goal once the car's origin came this close.
const REACH_M: f32 = 6.0;
const USAGE: &str = "usage: route_probe [--beam N] PACKS MAP_OR_REPLAY EDITS_OUT.json SECONDS GOAL...\n\
    GOAL is X,Y,Z (world), mN:X,Y,Z (moving_bodies body N) or bN:X,Y,Z (body array position N)";

#[derive(Clone, Debug, PartialEq)]
enum Frame {
    World,
    /// Body number N of `moving_bodies`: kinematic constraint N.
    Moving(usize),
    /// Position N in `Dyna::bodies` when the race starts.
    Array(usize),
}

#[derive(Clone, Debug, PartialEq)]
struct Goal {
    text: String,
    frame: Frame,
    point: [f32; 3],
}

fn parse_goal(text: &str) -> Result<Goal> {
    let (frame, point) = match text.split_once(':') {
        None => (Frame::World, text),
        Some((tag, point)) => {
            let number =
                |n: &str| n.parse::<usize>().with_context(|| format!("goal {text:?}: bad body number"));
            let frame = match (tag.get(..1), tag.get(1..)) {
                (Some("m"), Some(n)) => Frame::Moving(number(n)?),
                (Some("b"), Some(n)) => Frame::Array(number(n)?),
                _ => bail!("goal {text:?}: expected X,Y,Z, mN:X,Y,Z or bN:X,Y,Z"),
            };
            (frame, point)
        }
    };
    let v: Vec<f32> = point
        .split(',')
        .map(|x| x.trim().parse::<f32>())
        .collect::<Result<_, _>>()
        .with_context(|| format!("goal {text:?}: coordinates must be numbers"))?;
    ensure!(v.len() == 3, "goal {text:?}: expected three coordinates, got {}", v.len());
    ensure!(v.iter().all(|x| x.is_finite()), "goal {text:?}: coordinates must be finite");
    Ok(Goal { text: text.to_string(), frame, point: [v[0], v[1], v[2]] })
}

struct Args {
    beam: usize,
    packs: String,
    map: String,
    out: String,
    seconds: usize,
    goals: Vec<Goal>,
}

fn parse_args(mut a: Vec<String>) -> Result<Args> {
    let mut beam = BEAM;
    if a.first().is_some_and(|x| x == "--beam") {
        ensure!(a.len() > 1, "--beam needs a number\n{USAGE}");
        beam =
            a[1].parse().ok().filter(|b| (1..=MAX_BEAM).contains(b)).with_context(|| {
                format!("--beam must be a whole number from 1 to {MAX_BEAM}, got {:?}", a[1])
            })?;
        a.drain(..2);
    }
    ensure!(a.len() >= 5, "{USAGE}");
    let seconds =
        a[3].parse().ok().filter(|s| (1..=MAX_SECONDS).contains(s)).with_context(|| {
            format!("SECONDS must be a whole number from 1 to {MAX_SECONDS}, got {:?}", a[3])
        })?;
    let goals = a[4..].iter().map(|g| parse_goal(g)).collect::<Result<_>>()?;
    let out = a[2].clone();
    let lower = out.to_ascii_lowercase();
    ensure!(lower.ends_with(".json"), "EDITS_OUT must be a new .json file, got {out:?}");
    ensure!(!Path::new(&out).exists(), "{out:?} exists; route_probe never overwrites a file");
    Ok(Args { beam, packs: a[0].clone(), map: a[1].clone(), out, seconds, goals })
}

/// A goal resolved against the opened session: the frame's body handle, if any.
#[derive(Clone, Copy)]
struct Target {
    handle: Option<BodyHandle>,
    point: Vec3,
}

fn live(d: &Dyna, h: BodyHandle) -> bool {
    d.handles.next.get(h.0 as usize) == Some(&ACTIVE_HANDLE)
}

fn resolve(s: &Session, g: &Goal) -> Result<Target> {
    let d = &s.dyna;
    let car = s.vehicle().body;
    let handle = match g.frame {
        Frame::World => None,
        Frame::Moving(n) => Some(
            d.constraints
                .get(n)
                .with_context(|| {
                    format!("goal {:?}: the map has {} moving bodies", g.text, d.constraints.len())
                })?
                .body,
        ),
        Frame::Array(n) => {
            ensure!(n < d.bodies.len(), "goal {:?}: the body array has {} entries", g.text, d.bodies.len());
            Some(BodyHandle(d.handles.reverse[n]))
        }
    };
    if let Some(h) = handle {
        ensure!(h.0 != car, "goal {:?} names the car's own body", g.text);
        ensure!(live(d, h), "goal {:?} names a body that is not active", g.text);
    }
    Ok(Target { handle, point: Vec3::new(g.point[0], g.point[1], g.point[2]) })
}

/// The goal's world position now, or None once its body has left the world.
fn at(s: &Session, t: &Target) -> Option<Vec3> {
    match t.handle {
        None => Some(t.point),
        Some(h) => live(&s.dyna, h).then(|| s.dyna.state(h).pose().transform_point(t.point)),
    }
}

fn dist(a: Vec3, b: Vec3) -> f32 {
    (a - b).dot(a - b).sqrt()
}

fn gap(s: &Session, t: &Target) -> Option<(f32, [f32; 3])> {
    let p = at(s, t)?;
    let c = s.vehicle().pos;
    Some((dist(c, p), p.to_array()))
}

#[derive(Clone, Copy, Debug)]
struct Near {
    distance: f32,
    race_ms: i32,
    car: [f32; 3],
    target: [f32; 3],
}

const FAR: Near = Near { distance: f32::MAX, race_ms: 0, car: [0.0; 3], target: [0.0; 3] };

// Keep refining earlier distances, but a visit before a goal becomes active cannot
// satisfy it. Advance at most once per 10 ms sample, even within a control chunk.
fn measure(near: &mut [Near], goal: usize, samples: impl Iterator<Item = Option<Near>>) -> usize {
    for (best, sample) in near[..=goal].iter_mut().zip(samples) {
        if let Some(sample) = sample
            && sample.distance < best.distance
        {
            *best = sample;
        }
    }
    if near[goal].distance < REACH_M && goal + 1 < near.len() { goal + 1 } else { goal }
}

#[derive(Clone)]
struct Node {
    s: Session,
    path: Vec<usize>,
    goal: usize,
    near: Vec<Near>,
    speed: f32,
    /// The race time at which the car left the world and Gearbox freed its body.
    left: Option<i32>,
}

fn main() {
    if let Err(e) = run() {
        eprintln!("route_probe: {e:#}");
        std::process::exit(2);
    }
}

fn run() -> Result<()> {
    let args = parse_args(env::args().skip(1).collect())?;
    let packs = PackSet::open(Path::new(&args.packs)).context("open packs")?;
    let bytes = fs::read(&args.map).with_context(|| format!("read {}", args.map))?;
    let map = input::map(&args.map, &bytes).context("parse map")?;
    let mut s = gearbox_world::Prepared::new_for_target(&map, &packs, PlaybackTarget::DedicatedServer)
        .context("prepare")?
        .open(Default::default())
        .context("open")?;
    // No recording: hold no input through the countdown, as the game reads none before 0 ms.
    while s.race_ms() < 0 {
        s.step(Controls::default());
    }
    let targets: Vec<Target> = args.goals.iter().map(|g| resolve(&s, g)).collect::<Result<_>>()?;
    let goals_json: Vec<_> = args
        .goals
        .iter()
        .zip(&targets)
        .map(|(g, t)| {
            let array = t.handle.map(|h| s.dyna.handles.slot(h));
            let moving = t.handle.and_then(|h| s.dyna.constraints.iter().position(|c| c.body == h));
            json!({"goal": g.text, "movingBody": moving, "bodyArray": array, "local": g.point,
                   "worldAtStart": at(&s, t).map(|p| p.to_array())})
        })
        .collect();
    let start = s.vehicle().pos.to_array();
    eprintln!(
        "start {start:?} at {} ms, {} moving bodies, {} bodies",
        s.race_ms(),
        s.dyna.constraints.len(),
        s.dyna.bodies.len()
    );

    let mut beam =
        vec![Node { s, path: vec![], goal: 0, near: vec![FAR; targets.len()], speed: 0.0, left: None }];
    let mut best: Option<Node> = None;
    let chunks = args.seconds * 1000 / (CHUNK * 10);
    for step in 0..chunks {
        if beam.is_empty() {
            eprintln!("stopped: the car left the world on every candidate");
            break;
        }
        let mut next: Vec<(f32, Node)> = vec![];
        let mut gone = vec![];
        for n in &beam {
            for (i, &(steer, gas, brake)) in ACTS.iter().enumerate() {
                let mut m = n.clone();
                m.path.push(i);
                let c = Controls { gas: gas.into(), brake: brake.into(), steer: steer as f32 / 127.0 };
                let mut last = m.s.vehicle().pos;
                for _ in 0..CHUNK {
                    last = m.s.vehicle().pos;
                    m.s.step(c);
                    // A freed car keeps its last position, so stop measuring and branching here.
                    if m.s.try_body().is_none() {
                        m.left = Some(m.s.race_ms());
                        break;
                    }
                    let samples = targets.iter().map(|t| {
                        let (distance, target) = gap(&m.s, t)?;
                        Some(Near {
                            distance,
                            race_ms: m.s.race_ms(),
                            car: m.s.vehicle().pos.to_array(),
                            target,
                        })
                    });
                    m.goal = measure(&mut m.near, m.goal, samples);
                }
                if m.left.is_some() {
                    gone.push(m);
                    continue;
                }
                m.speed = dist(m.s.vehicle().pos, last) * 100.0;
                let d = gap(&m.s, &targets[m.goal]).map_or(f32::MAX, |g| g.0);
                next.push((d, m));
            }
        }
        next.sort_by(|(da, a), (db, b)| b.goal.cmp(&a.goal).then_with(|| da.total_cmp(db)));
        // Keep one node per goal, 4 m cell and 6 m/s speed band, so the beam stays diverse.
        let mut seen = HashSet::new();
        beam.clear();
        for (_, n) in next {
            let p = n.s.vehicle().pos.to_array();
            if seen.insert((n.goal, p.map(|x| (x / 4.0).floor() as i32), (n.speed / 6.0) as i32)) {
                beam.push(n);
            }
            if beam.len() == args.beam {
                break;
            }
        }
        let key = |n: &Node| (n.goal, -n.near[n.goal].distance);
        for n in beam.iter().chain(&gone) {
            if best.as_ref().is_none_or(|b| key(n) > key(b)) {
                best = Some(n.clone());
            }
        }
        if let Some(t) = beam.first() {
            eprintln!(
                "{} ms goal {} pos {:?} closest {:?}",
                (step + 1) * CHUNK * 10,
                t.goal,
                t.s.vehicle().pos.to_array(),
                t.near.iter().map(|n| n.distance).collect::<Vec<_>>()
            );
        }
    }
    let b = best.context("no route")?;
    let edits: Vec<_> = b
        .path
        .iter()
        .enumerate()
        .flat_map(|(i, &k)| {
            let (from, to, (steer, gas, brake)) = (i * CHUNK * 10, (i + 1) * CHUNK * 10, ACTS[k]);
            [("steer", steer), ("accelerate", gas.into()), ("brake", brake.into())]
                .map(|(action, value)| json!({"action": action, "fromMs": from, "toMs": to, "value": value}))
        })
        .collect();
    let mut f = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&args.out)
        .with_context(|| format!("create {}", args.out))?;
    f.write_all(serde_json::to_string(&edits)?.as_bytes())?;
    let closest: Vec<_> = b
        .near
        .iter()
        .zip(goals_json)
        .map(|(n, mut g)| {
            let found = n.distance < f32::MAX;
            g["closestM"] = json!(found.then_some(n.distance));
            g["atRaceMs"] = json!(found.then_some(n.race_ms));
            g["carOrigin"] = json!(found.then_some(n.car));
            g["goalWorld"] = json!(found.then_some(n.target));
            g
        })
        .collect();
    let report = json!({
        "diagnosticOnly": true,
        "note": "synthetic inputs from a search; distances are between the car's origin and the goal point, not contacts",
        "map": map.uid,
        "edits": args.out,
        "seconds": args.seconds,
        "beam": args.beam,
        "start": start,
        "currentGoal": b.goal,
        "goals": closest,
        "end": {"raceMs": b.s.race_ms(), "car": b.s.vehicle().pos.to_array(),
                "checkpoints": b.s.race().map_or(0, |r| r.checkpoints.len()),
                "finish": b.s.race().and_then(|r| r.finish), "carLeftAtRaceMs": b.left},
    });
    println!("{}", serde_json::to_string_pretty(&report)?);
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn args(a: &[&str]) -> Result<Args> {
        parse_args(a.iter().map(|s| s.to_string()).collect())
    }

    #[test]
    fn passing_a_later_goal_first_does_not_count() {
        let mut near = [FAR; 3];
        let samples =
            |distances: [f32; 3]| distances.into_iter().map(|distance| Some(Near { distance, ..FAR }));
        let mut goal = measure(&mut near, 0, samples([40., 0.4, 12.]));
        assert_eq!(goal, 0);
        goal = measure(&mut near, goal, samples([3., 40., 15.]));
        assert_eq!(goal, 1);
        assert_eq!(near[1].distance, FAR.distance);
        goal = measure(&mut near, goal, samples([2., 45., 1.]));
        assert_eq!(goal, 1);
        assert_eq!(near[1].distance, 45.);
        goal = measure(&mut near, goal, samples([10., 1., 1.]));
        assert_eq!(goal, 2);
        assert_eq!(near[2].distance, FAR.distance);
        assert_eq!(measure(&mut near, goal, samples([20., 10., 2.])), 2);
        assert_eq!(near[2].distance, 2.);
    }

    #[test]
    fn goals_parse() {
        assert_eq!(parse_goal("1,2.5,-3").unwrap().frame, Frame::World);
        assert_eq!(parse_goal("m57:0,0,1").unwrap().frame, Frame::Moving(57));
        assert_eq!(
            parse_goal("b3: 0, 0 ,1").unwrap(),
            Goal { text: "b3: 0, 0 ,1".into(), frame: Frame::Array(3), point: [0.0, 0.0, 1.0] }
        );
    }

    #[test]
    fn bad_goals_fail() {
        for g in [
            "",
            "1,2",
            "1,2,3,4",
            "x,1,2",
            "1,nan,2",
            "1,inf,2",
            "q1:0,0,0",
            "m:0,0,0",
            "m-1:0,0,0",
            "b1.5:0,0,0",
            ":1,2,3",
            "m1:",
        ] {
            assert!(parse_goal(g).is_err(), "{g:?} parsed");
        }
    }

    #[test]
    fn bad_arguments_fail() {
        let dir = std::env::temp_dir().join(format!("route_probe_test_{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let out = dir.join("new.json");
        let out = out.to_str().unwrap();
        let taken = dir.join("taken.json");
        fs::write(&taken, "[]").unwrap();
        let taken = taken.to_str().unwrap();
        assert!(args(&["P", "M", out, "5", "1,2,3"]).is_ok());
        assert_eq!(args(&["--beam", "7", "P", "M", out, "5", "1,2,3"]).unwrap().beam, 7);
        for bad in [
            vec!["P", "M", out, "5"],
            vec!["P", "M", out, "0", "1,2,3"],
            vec!["P", "M", out, "121", "1,2,3"],
            vec!["P", "M", out, "1.5", "1,2,3"],
            vec!["P", "M", out, "-1", "1,2,3"],
            vec!["--beam", "0", "P", "M", out, "5", "1,2,3"],
            vec!["--beam", "1001", "P", "M", out, "5", "1,2,3"],
            vec!["--beam"],
            vec!["P", "M", "edits.Ghost.Gbx", "5", "1,2,3"],
            vec!["P", "M", "M", "5", "1,2,3"],
            vec!["P", "M", taken, "5", "1,2,3"],
            vec!["P", "M", out, "5", "1,2,3", "b1:1,2"],
        ] {
            assert!(args(&bad).is_err(), "{bad:?} accepted");
        }
        assert_eq!(fs::read_to_string(taken).unwrap(), "[]");
        fs::remove_dir_all(dir).unwrap();
    }
}
