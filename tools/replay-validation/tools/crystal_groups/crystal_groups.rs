// SPDX-License-Identifier: GPL-3.0-or-later
//! crystal_groups THREADS [--layers-only] < LIST_OF_MAPS_AND_REPLAYS > scan.jsonl
//!
//! Records every custom item and block that the game rebuilds from its crystal
//! when a map loads. Reads embedded files only: no packs, placement or driving.
//! See README.md for the output.
use gearbox_gbx::{Map, Replay};
use gearbox_packs::{
    crystal::{collision, record, record_collision, record_layers, trigger},
    nodes::layout,
    prefab::{Ctx, NodeLink},
};
use serde_json::{Value, json};
use std::{
    collections::{HashMap, HashSet},
    io::{self, BufRead, Write},
    sync::Mutex,
};

const CRYSTAL: u32 = 0x0900_3000;

fn map(path: &str, bytes: &[u8]) -> anyhow::Result<Map> {
    if path.to_ascii_lowercase().ends_with(".replay.gbx") {
        Replay::parse(bytes)?.embedded_map()
    } else {
        Map::parse(bytes)
    }
}

/// The crystals that the catalog compiles, like catalog/items.rs and blocks.rs.
fn crystals(ctx: &Ctx<'_>) -> anyhow::Result<Vec<usize>> {
    let nodes = &ctx.layout.nodes;
    if let Some(n) = nodes.iter().find(|n| n.class_id == 0x2e02_6000) {
        let mut r = gearbox_gbx::reader::Reader::new(ctx.buf);
        r.skip(n.start + 12)?; // chunk, version, item type
        let link = ctx.noderef(&mut r, |_, r, class| {
            anyhow::ensure!(class == CRYSTAL, "edition crystal class {class:#x}");
            Ok(r.pos())
        })?;
        return Ok(if let NodeLink::Inline(start) = link { vec![start] } else { vec![] });
    }
    let Some(n) = nodes.iter().find(|n| n.class_id == 0x2e02_5000) else { return Ok(vec![]) };
    let block = gearbox_packs::custom_block::read(ctx, n.start)?;
    let mut starts: Vec<_> =
        block.mobils.iter().filter(|_| !block.compiled).filter_map(|m| m.crystal).collect();
    starts.sort_unstable();
    starts.dedup();
    Ok(starts)
}

fn hash(data: &[u8]) -> String {
    gearbox_packs::md5::md5(data).iter().map(|b| format!("{b:02x}")).collect()
}

fn message(error: Box<dyn std::any::Any + Send>) -> String {
    let text = error.downcast_ref::<String>().cloned();
    format!("panic: {}", text.or(error.downcast_ref::<&str>().map(|s| s.to_string())).unwrap_or_default())
}

fn modified(events: &[Value]) -> bool {
    events.iter().any(|e| e["event"] == "modifier" && e["enabled"] == true)
}

fn unused(events: &[Value]) -> bool {
    let groups = events.iter().filter(|e| e["event"] == "geometry").flat_map(|e| e["groups"].as_array());
    groups.flatten().any(|g| g[1] == 0)
}

/// One record per crystal. Only those with modifiers or unused groups keep their layers.
fn analyze(path: &str, data: &[u8], build: bool) -> Vec<Value> {
    let run = || -> anyhow::Result<Vec<Value>> {
        let buf = gearbox_packs::embedded::plain_gbx(data)?;
        let l = layout(&buf)?;
        let ctx = Ctx { buf: &buf, layout: &l, path };
        let mut out = Vec::new();
        for start in crystals(&ctx)? {
            let parsed = record_layers(&ctx, start);
            let layers = record::take();
            let mut versions: Vec<_> = layers.iter().filter_map(|e| e["version"].as_u64()).collect();
            versions.sort_unstable();
            versions.dedup();
            let mut row = json!({"start": start, "versions": versions, "modified": modified(&layers), "unused": unused(&layers)});
            if let Err(e) = parsed {
                row["parseError"] = format!("{e:#}").into();
            }
            if build && modified(&layers) {
                let built = std::panic::catch_unwind(|| record_collision(&ctx, start));
                row["build"] = record::take().into();
                match built {
                    Ok(Ok(c)) => {
                        row["builtFaces"] = c.geometry.iter().map(|g| g.faces.len()).sum::<usize>().into();
                        // Material names aren't resolved, so this covers geometry and order only.
                        let parts = [collision(&c), trigger(&c)].map(|s| s.map_err(|e| format!("{e:#}")));
                        row["surface"] = hash(format!("{parts:?}").as_bytes()).into();
                    }
                    Ok(Err(e)) => row["buildError"] = format!("{e:#}").into(),
                    Err(e) => row["buildError"] = message(e).into(),
                }
            }
            if modified(&layers) || unused(&layers) {
                row["layers"] = layers.into();
            }
            out.push(row);
        }
        Ok(out)
    };
    run().unwrap_or_else(|e| vec![json!({"readError": format!("{e:#}")})])
}

fn main() -> anyhow::Result<()> {
    let threads: usize = std::env::args().nth(1).unwrap_or("1".into()).parse()?;
    let build = std::env::args().nth(2).is_none_or(|a| a != "--layers-only");
    std::panic::set_hook(Box::new(|_| {}));
    let lines = Mutex::new(io::stdin().lock().lines().collect::<Result<Vec<_>, _>>()?.into_iter());
    // Hashes of the embedded files already analyzed.
    let seen = Mutex::new(HashSet::<String>::new());
    let emit = |row: Value| writeln!(io::stdout().lock(), "{row}").unwrap();
    std::thread::scope(|s| {
        for _ in 0..threads {
            std::thread::Builder::new()
                .stack_size(64 << 20)
                .spawn_scoped(s, || {
                    loop {
                        let next = lines.lock().unwrap().next();
                        let Some(path) = next else { break };
                        let parsed = std::fs::read(&path).map_err(Into::into).and_then(|b| map(&path, &b));
                        let map = match parsed {
                            Ok(map) => map,
                            Err(e) => {
                                emit(json!({"file": path, "error": format!("{e:#}")}));
                                continue;
                            }
                        };
                        let mut placed = HashMap::<String, u32>::new();
                        let names = map.items.iter().filter_map(|i| i.model.as_deref());
                        for name in names.chain(map.blocks.iter().map(|b| b.name.as_str())) {
                            let name = name.strip_suffix("_CustomBlock").unwrap_or(name);
                            *placed.entry(name.replace('/', "\\").to_lowercase()).or_default() += 1;
                        }
                        let mut items = Vec::new();
                        for f in &map.embedded.files {
                            let id = hash(&f.data);
                            let names = [f.model_path(), f.item_model.as_ref().and_then(|m| m.ident[0].clone())];
                            let names: HashSet<_> =
                                names.into_iter().flatten().map(|n| n.replace('/', "\\").to_lowercase()).collect();
                            let count: u32 = names.iter().filter_map(|n| placed.get(n)).sum();
                            items.push(json!([id, f.path, count]));
                            if seen.lock().unwrap().insert(id.clone()) {
                                let rows = analyze(&f.path, &f.data, build);
                                if !rows.is_empty() {
                                    emit(json!({"item": id, "path": f.path, "crystals": rows}));
                                }
                            }
                        }
                        emit(json!({"file": path, "uid": map.uid, "items": items}));
                    }
                })
                .unwrap();
        }
    });
    Ok(())
}
