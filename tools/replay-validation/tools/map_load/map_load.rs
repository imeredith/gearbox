// SPDX-License-Identifier: GPL-3.0-or-later
//! Build as an example of gearbox-world in an isolated Gearbox checkout.
use gearbox_gbx::Map;
use gearbox_packs::packs::PackSet;
use std::{env, fs, io, path::Path};

fn main() -> anyhow::Result<()> {
    let packs = PackSet::open(Path::new(&env::args_os().nth(1).expect("Packs directory")))?;
    for line in io::stdin().lines() {
        let path = line?;
        let mut stage = "read";
        let mut uid = String::new();
        let result =
            std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| -> anyhow::Result<()> {
                let bytes = fs::read(&path)?;
                stage = "map";
                let map = Map::parse(&bytes)?;
                uid = map.uid.clone().unwrap_or_default();
                stage = "prepare";
                let world = gearbox_world::Prepared::new(&map, &packs)?;
                stage = "open";
                world.open(Default::default())?;
                Ok(())
            }));
        let error = match result {
            Ok(Ok(())) => {
                stage = "ok";
                String::new()
            }
            Ok(Err(e)) => format!("{e:#}"),
            Err(_) => "panic".into(),
        };
        println!("{uid}\t{stage}\t{}", error.escape_default());
    }
    Ok(())
}
