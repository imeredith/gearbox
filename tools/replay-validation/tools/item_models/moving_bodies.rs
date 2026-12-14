// SPDX-License-Identifier: GPL-3.0-or-later
//!
//! moving_bodies PACKS MAP_OR_REPLAY
//!
//! Prints each moving solid a map registers: its collision shape, the path it
//! sweeps in a minute and the map blocks whose cells that path crosses.
mod input;
use gearbox_engine::static_world::{Geometry, Shape};
use gearbox_packs::packs::PackSet;
use std::{collections::BTreeMap, env, fs, path::Path};

fn describe(shapes: &[Shape], id: u32) -> (String, Vec<[f32; 3]>) {
    match &shapes[id as usize].geometry {
        Geometry::Mesh(m) => {
            let mut materials = BTreeMap::<String, usize>::new();
            for t in &m.triangles {
                *materials.entry(format!("{}/{}", t.surface, t.gameplay)).or_default() += 1;
            }
            let points = m.vertices.iter().map(|v| [v.x, v.y, v.z]).collect();
            (
                format!(
                    "mesh {} vertices {} triangles surface/gameplay ids {materials:?}",
                    m.vertices.len(),
                    m.triangles.len()
                ),
                points,
            )
        }
        Geometry::Convex(c) => {
            (format!("convex material {}", c.material), c.vertices.iter().map(|v| [v.x, v.y, v.z]).collect())
        }
        Geometry::Compound(c) => (format!("compound of {}", c.children.len()), Vec::new()),
    }
}

fn main() -> anyhow::Result<()> {
    let args: Vec<String> = env::args().skip(1).collect();
    let packs = PackSet::open(Path::new(&args[0]))?;
    let map = input::map(&args[1], &fs::read(&args[1])?)?;
    let session = gearbox_world::Prepared::new(&map, &packs)?.open(Default::default())?;
    let shapes = &session.world.statics.shapes;
    println!("{:?} moving bodies {}", map.uid, session.dyna.constraints.len());
    let mut known = BTreeMap::new();
    for (n, c) in session.dyna.constraints.iter().enumerate() {
        let Some(gearbox_engine::ShapeId::Shared(id)) = session.state.dynamic_item.get(n).map(|i| i.shape)
        else {
            continue;
        };
        let (text, points) = known.entry(id.0).or_insert_with(|| describe(shapes, id.0));
        let mut low = [f32::MAX; 3];
        let mut high = [f32::MIN; 3];
        for v in points.iter() {
            for a in 0..3 {
                low[a] = low[a].min(v[a]);
                high[a] = high[a].max(v[a]);
            }
        }
        let mut motion = session.dyna.animations[c.animation as usize].clone();
        let mut sweep = [[f32::MAX; 3], [f32::MIN; 3]];
        for step in 0..600 {
            let pose = c.placement * motion.model.transform(step * 100_000_000, motion.phase);
            for corner in 0..8 {
                let p = [0, 1, 2].map(|a| if corner >> a & 1 == 0 { low[a] } else { high[a] });
                let p = pose.transform_point(gearbox_engine::Vec3::new(p[0], p[1], p[2]));
                for (a, x) in [p.x, p.y, p.z].into_iter().enumerate() {
                    sweep[0][a] = sweep[0][a].min(x);
                    sweep[1][a] = sweep[1][a].max(x);
                }
            }
        }
        let mut blocks = BTreeMap::<&str, usize>::new();
        for b in map.blocks.iter().filter(|b| b.free.is_none()) {
            let cell = [b.coord[0] as f32 * 32.0, (b.coord[1] - 8) as f32 * 8.0, b.coord[2] as f32 * 32.0];
            if (0..3).all(|a| sweep[0][a] < cell[a] + [32.0, 8.0, 32.0][a] && sweep[1][a] > cell[a]) {
                *blocks.entry(&b.name).or_default() += 1;
            }
        }
        println!("body {n} shape {} {text}\n  size {low:?} {high:?}", id.0);
        println!(
            "  translation {:?} axis {} {}..{} rotation {:?} phase {}",
            motion.model.translation.segments,
            motion.model.translation_axis,
            motion.model.translation_start,
            motion.model.translation_end,
            motion.model.rotation.segments,
            motion.phase
        );
        println!("  sweep {:?} {:?}\n  blocks {blocks:?}", sweep[0], sweep[1]);
    }
    Ok(())
}
