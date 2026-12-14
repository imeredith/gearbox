// SPDX-License-Identifier: GPL-3.0-or-later
//!
//! item_models PACKS MAP_OR_REPLAY [--match TEXT]
//!
//! Prints every anchored item whose model matches TEXT, where its model was
//! found (map or packs), the decoded model tree and the raw node list of each
//! file it reaches. Offline and read only. Run with a private XDG_CACHE_HOME.
mod input;
use gearbox_packs::catalog::{Catalog, EntModel, PAKS, Source};
use gearbox_packs::packs::PackSet;
use std::{
    collections::{BTreeMap, BTreeSet},
    env, fs,
    path::Path,
};

fn tree(models: &[&Catalog], model: &EntModel, depth: usize, files: &mut BTreeSet<String>) {
    let pad = "  ".repeat(depth);
    println!("{pad}{model:?}");
    match model {
        EntModel::Prefab(path) => {
            if !path.contains('#') {
                files.insert(path.clone());
            }
            let Some(prefab) = models.iter().find_map(|c| c.index.prefabs.get(path)) else {
                println!("{pad}  MISSING PREFAB");
                return;
            };
            for e in &prefab.ents {
                println!("{pad}  - at {:?} rot {:?} params {:x?}", e.position, e.rotation, e.params_class);
                tree(models, &e.model, depth + 2, files);
            }
        }
        EntModel::Static { source: Some(p), .. }
        | EntModel::Dyna { source: Some(p), .. }
        | EntModel::Other { path: Some(p), .. } => {
            files.insert(p.clone());
        }
        _ => {}
    }
}

fn main() -> anyhow::Result<()> {
    let args: Vec<String> = env::args().skip(1).collect();
    let packs = PackSet::open(Path::new(&args[0]))?;
    let map = input::map(&args[1], &fs::read(&args[1])?)?;
    let wanted = args.iter().position(|a| a == "--match").map(|i| args[i + 1].as_str()).unwrap_or("");
    let assets = gearbox_packs::assets::Assets::from_packs(&packs, &PAKS)?;
    let names: Vec<(String, String)> =
        map.embedded.files.iter().filter_map(|f| Some((f.model_path()?, f.path.clone()))).collect();
    let files = gearbox_packs::embedded::Files::new(
        map.embedded.files.iter().map(|f| (f.path.as_str(), f.data.as_slice())),
        &packs,
    );
    let embedded =
        gearbox_packs::catalog::crawl_embedded(&files, &names, &assets.index, assets.surface_count());
    println!("map {:?} embedded files {}", map.uid, map.embedded.files.len());
    for e in &embedded.index.errors {
        println!("embedded error {e}");
    }
    let stock = gearbox_packs::catalog::cached(&packs)?;
    let mut placed = BTreeMap::<(String, u16), Vec<&gearbox_gbx::map::Item>>::new();
    for item in &map.items {
        if let Some(name) = item.model.as_ref().filter(|n| n.contains(wanted)) {
            placed.entry((name.clone(), item.flags >> 8)).or_default().push(item);
        }
    }
    for ((name, variant), items) in placed {
        let stock_path = assets.find_anchored_item(items[0], "Stadium");
        let (origin, path, item) = match embedded.index.items.get(&name) {
            Some(item) => ("embedded", name.as_str(), item),
            None => match stock_path {
                Some(p) => ("packs", p, &assets.index.items[p]),
                None => {
                    println!("\n{name}: UNKNOWN x{}", items.len());
                    continue;
                }
            },
        };
        println!("\n{name} variant {variant} x{} from {origin} {path}", items.len());
        for i in &items {
            println!(
                "  placed at {:?} ypr {:?} pivot {:?} scale {} flags {:#x} waypoint {:?}",
                i.position, i.yaw_pitch_roll, i.pivot, i.scale, i.flags, i.waypoint
            );
        }
        let mut reached = BTreeSet::new();
        reached.insert(names.iter().find(|(n, _)| n == &name).map_or(path.to_owned(), |(_, f)| f.clone()));
        for m in item.models(variant as usize) {
            tree(&[&embedded, &stock], m, 1, &mut reached);
        }
        for f in reached {
            match files.read_path(&f).and_then(|b| Ok((gearbox_packs::nodes::layout(&b)?, b))) {
                Ok((l, b)) => {
                    println!("  file {f} class {:#010x} bytes {}", l.head.class_id, b.len());
                    for i in l.head.ref_files.keys() {
                        println!("    ref {i} {:?}", l.head.ref_path(&f, *i));
                    }
                    for n in &l.nodes {
                        println!("    node {} class {:#010x} {}..{:?}", n.index, n.class_id, n.start, n.end);
                    }
                }
                Err(e) => println!("  file {f}: {e:#}"),
            }
        }
    }
    Ok(())
}
