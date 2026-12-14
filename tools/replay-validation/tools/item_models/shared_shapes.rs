// SPDX-License-Identifier: GPL-3.0-or-later
//!
//! shared_shapes PACKS < LIST_OF_MAPS_AND_REPLAYS
//!
//! Finds collision shape links that point back to a shape archived earlier in
//! the same file. Reads the raw archives, so it doesn't depend on how the
//! catalog resolves them. Prints one JSON line per file with such links, with
//! the number of placements of the owning item, then a count. An argument of
//! `--packs` after PACKS scans the game packs instead of standard input.
use gearbox_gbx::{Map, Replay, reader::Reader};
use gearbox_packs::{
    nodes::{Layout, layout},
    packs::PackSet,
    prefab::{Ctx, Model, NodeLink},
};
use std::{env, fs, io, path::Path};

const DYNA: u32 = 0x0914_4000;
const WAYPOINT_TRIGGER: u32 = 0x0917_8000;
const TRIGGER: u32 = 0x0917_9000;
const STATIC: u32 = 0x0915_9000;
const ITEM_ENTITY: u32 = 0x2e02_7000;

/// Back-references to the static object or trigger shape of an item's entity model.
fn entity(ctx: &Ctx<'_>, start: usize) -> Option<String> {
    let mut r = Reader::new(ctx.buf);
    r.skip(start).ok()?;
    if r.u32().ok()? != ITEM_ENTITY || r.u32().ok()? < 4 {
        return None;
    }
    if let NodeLink::Earlier(i) = ctx.noderef(&mut r, |c, r, _| c.static_object(r)).ok()? {
        return Some(format!("static -> {i}"));
    }
    match ctx.noderef(&mut r, |c, r, _| c.surface(r)).ok()? {
        NodeLink::Earlier(i) => Some(format!("trigger -> {i}")),
        _ => None,
    }
}

fn links(buf: &[u8], l: &Layout, path: &str) -> Vec<String> {
    let ctx = Ctx { buf, layout: l, path };
    let mut out = Vec::new();
    let note = |node: u32, kind: &str, link: &NodeLink<gearbox_packs::surface::Surface>| {
        let NodeLink::Earlier(i) = link else { return None };
        let class = l.nodes.iter().find(|n| n.index == *i).map_or(0, |n| n.class_id);
        Some(format!("{kind} node {node} -> {i} class {class:#010x}"))
    };
    for n in &l.nodes {
        if n.class_id == ITEM_ENTITY {
            if let Some(shared) = entity(&ctx, n.start) {
                out.push(format!("entity node {} {shared}", n.index));
            }
            continue;
        }
        if ![DYNA, WAYPOINT_TRIGGER, TRIGGER, STATIC].contains(&n.class_id) {
            continue;
        }
        let mut r = Reader::new(buf);
        if r.skip(n.start).is_err() {
            continue;
        }
        match ctx.model(&mut r, n.class_id) {
            Ok(Model::DynaObject(d)) => {
                out.extend(note(n.index, "dyna", &d.dyna_shape));
                out.extend(note(n.index, "dyna-static", &d.static_shape));
            }
            Ok(Model::StaticObject(s)) => out.extend(note(n.index, "static", &s.shape)),
            Ok(Model::Trigger { shape, .. }) => out.extend(note(n.index, "trigger", &shape)),
            _ => {}
        }
    }
    out
}

fn main() -> anyhow::Result<()> {
    let args: Vec<String> = env::args().skip(1).collect();
    let (mut seen, mut failed, mut hits) = (0, 0, 0);
    if args.get(1).is_some_and(|a| a == "--packs") {
        let packs = PackSet::open(Path::new(&args[0]))?;
        for (r, _) in packs.files() {
            let name = packs.paks[r.pak].file_path(r.file);
            if !name.to_ascii_lowercase().ends_with(".gbx") {
                continue;
            }
            let Ok(buf) = packs.read(r) else { continue };
            let Ok(l) = layout(&buf) else { continue };
            seen += 1;
            let found = links(&buf, &l, &name);
            if !found.is_empty() {
                hits += 1;
                println!("{{\"pack\":{name:?},\"links\":{found:?}}}");
            }
        }
    } else {
        for line in io::stdin().lines() {
            let path = line?;
            let bytes = fs::read(&path)?;
            let map = if path.to_ascii_lowercase().ends_with(".replay.gbx") {
                Replay::parse(&bytes).and_then(|r| r.embedded_map())
            } else {
                Map::parse(&bytes)
            };
            let Ok(map) = map else {
                failed += 1;
                continue;
            };
            seen += 1;
            for f in &map.embedded.files {
                let Ok(buf) = gearbox_packs::embedded::plain_gbx(&f.data) else { continue };
                let Ok(l) = layout(&buf) else { continue };
                let found = links(&buf, &l, &f.path);
                if found.is_empty() {
                    continue;
                }
                hits += 1;
                let names = [f.model_path(), f.item_model.as_ref().and_then(|m| m.ident[0].clone())];
                let placed = map
                    .items
                    .iter()
                    .filter(|i| i.model.is_some() && names.contains(&i.model))
                    .map(|i| i.flags >> 8)
                    .collect::<Vec<_>>();
                println!(
                    "{{\"file\":{path:?},\"uid\":{:?},\"item\":{:?},\"placedVariants\":{placed:?},\"links\":{found:?}}}",
                    map.uid.as_deref().unwrap_or(""),
                    f.path
                );
            }
        }
    }
    eprintln!("read {seen} unreadable {failed} files with shared shapes {hits}");
    Ok(())
}
