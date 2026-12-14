// SPDX-License-Identifier: GPL-3.0-or-later
//! missing_items PACKS < MAP_OR_REPLAY_PATHS
//!
//! Prints one JSON line per file, naming every placed item and custom block without an asset.
//! It parses maps and lists pack files, but never prepares a map, so it reports the same
//! omissions whether or not this build tolerates them. Build as an example of gearbox-packs.
use anyhow::{Context, bail, ensure};
use gearbox_gbx::{Map, Replay, map::EmbeddedData};
use gearbox_packs::packs::{PackSet, environment};
use std::{
    collections::{BTreeMap, HashMap},
    env, fs, io,
    panic::{AssertUnwindSafe, catch_unwind},
    path::Path,
};

#[derive(Debug, PartialEq)]
enum Asset {
    Found,
    /// Neither the map's embedded list, its files nor the packs have the name.
    Unresolved,
    /// The embedded list has the name, but there is no such file.
    ListedMissing,
    /// Something matches in part, so neither presence nor absence is certain.
    Uninspectable(String),
}

fn key(name: &str) -> String {
    name.replace('/', "\\").to_lowercase()
}

/// Item files of the installed packs, by lower-case file name.
struct PackItems(HashMap<String, Vec<String>>);

impl PackItems {
    fn new(paths: impl Iterator<Item = String>) -> anyhow::Result<Self> {
        let mut items = HashMap::<_, Vec<_>>::new();
        for path in paths.map(|path| key(&path)).filter(|path| path.ends_with(".item.gbx")) {
            let file = path.rsplit('\\').next().unwrap_or(&path).to_owned();
            items.entry(file).or_default().push(path);
        }
        let packs = Self(items);
        ensure!(packs.covers("Stadium"), "no Stadium items in the packs, so nothing can be called missing");
        Ok(packs)
    }

    fn covers(&self, environment: &str) -> bool {
        let folder = key(environment) + "\\items\\";
        self.0.values().flatten().any(|path| path.starts_with(&folder))
    }

    /// Follows the loader: official items go by bare name, custom ones only by their full path.
    fn find(&self, name: &str, environment: Option<&str>) -> Asset {
        let name = key(name);
        let named = |file: &str| self.0.get(file.rsplit('\\').next().unwrap_or(file)).into_iter().flatten();
        if name.ends_with(".gbx") {
            return if named(&name).any(|path| *path == name) { Asset::Found } else { Asset::Unresolved };
        }
        let suffix = format!("\\{name}.item.gbx");
        let paths: Vec<_> = named(&suffix).filter(|path| path.ends_with(&suffix)).collect();
        let Some(environment) = environment else {
            return Asset::Uninspectable("unknown item collection".into());
        };
        let own = key(environment) + "\\items\\";
        if paths.iter().any(|path| path.starts_with(&own) || path.starts_with("stadium\\items\\")) {
            Asset::Found
        } else if let Some(path) = paths.first() {
            Asset::Uninspectable(format!("only found at {path} in the packs"))
        } else if !self.covers(environment) {
            Asset::Uninspectable(format!("no {environment} items in the packs"))
        } else {
            Asset::Unresolved
        }
    }
}

fn find(embedded: &EmbeddedData, packs: &PackItems, name: &str, environment: Option<&str>) -> Asset {
    let error = match embedded.item_file(name) {
        Ok(_) => return Asset::Found,
        Err(error) => error,
    };
    let packed = packs.find(name, environment);
    if packed == Asset::Found {
        return packed;
    }
    let name = key(name);
    let ident = |ident: &[Option<String>; 3]| ident[0].as_deref().is_some_and(|other| key(other) == name);
    let partial = embedded.files.iter().find(|file| {
        let path = key(&file.path);
        path == name
            || path.ends_with(&format!("\\{name}"))
            || file.item_model.as_ref().is_some_and(|model| ident(&model.ident))
    });
    if let Some(file) = partial {
        Asset::Uninspectable(format!("{error:#}, but the map contains {}", file.path))
    } else if embedded.models.iter().any(ident) {
        Asset::ListedMissing
    } else {
        packed
    }
}

fn scan(map: &Map, packs: &PackItems) -> Vec<serde_json::Value> {
    let map_environment = environment(map.collection.as_deref().or(map.decoration_collection.as_deref()));
    // (kind, name, author, environment) -> placements, waypoints
    let mut placed = BTreeMap::<_, (usize, usize)>::new();
    for item in &map.items {
        let environment = environment(item.collection.as_deref()).or(map_environment);
        let count =
            placed.entry(("item", item.model.as_deref(), item.author.as_deref(), environment)).or_default();
        count.0 += 1;
        count.1 += usize::from(item.waypoint.is_some());
    }
    for block in map.blocks.iter().chain(&map.baked_blocks) {
        let Some(end) = block.name.len().checked_sub("_CustomBlock".len()) else { continue };
        if block.name.get(end..).is_some_and(|suffix| suffix.eq_ignore_ascii_case("_CustomBlock")) {
            let count = placed.entry(("block", Some(&block.name[..end]), None, map_environment)).or_default();
            count.0 += 1;
            count.1 += usize::from(block.waypoint.is_some());
        }
    }
    let mut assets = Vec::new();
    for ((kind, name, author, environment), (placements, waypoints)) in placed {
        let asset = match name {
            Some(name) => find(&map.embedded, packs, name, environment),
            None => Asset::Uninspectable("placement without a name".into()),
        };
        let (status, reason) = match asset {
            Asset::Found => continue,
            Asset::Unresolved => ("unresolved", None),
            Asset::ListedMissing => ("listed_missing", None),
            Asset::Uninspectable(reason) => ("uninspectable", Some(reason)),
        };
        assets.push(serde_json::json!({
            "status": status, "kind": kind, "name": name, "author": author,
            "placements": placements, "waypoints": waypoints, "reason": reason,
        }));
    }
    assets
}

fn read(path: &str) -> anyhow::Result<Map> {
    let bytes = fs::read(path).context("cannot read the file")?;
    if path.to_ascii_lowercase().ends_with(".replay.gbx") {
        Replay::parse(&bytes)?.embedded_map()
    } else {
        Map::parse(&bytes)
    }
}

fn result(assets: &[serde_json::Value]) -> &'static str {
    if assets.iter().any(|asset| asset["status"] != "uninspectable") {
        "missing"
    } else if !assets.is_empty() {
        "uninspectable"
    } else {
        "complete"
    }
}

fn main() -> anyhow::Result<()> {
    let args: Vec<_> = env::args_os().skip(1).collect();
    let [folder] = args.as_slice() else { bail!("usage: missing_items PACKS < MAP_OR_REPLAY_PATHS") };
    let set = PackSet::open(Path::new(folder))?;
    let packs = PackItems::new(set.files().map(|(file, _)| set.paks[file.pak].file_path(file.file)))?;
    for path in io::stdin().lines() {
        let path = path?;
        let scanned = catch_unwind(AssertUnwindSafe(|| -> anyhow::Result<_> {
            let map = read(&path)?;
            let assets = scan(&map, &packs);
            Ok((map.uid, assets))
        }));
        let (uid, assets, error) = match scanned {
            Ok(Ok((uid, assets))) => (uid, assets, None),
            Ok(Err(error)) => (None, Vec::new(), Some(format!("{error:#}"))),
            Err(_) => (None, Vec::new(), Some("panic".into())),
        };
        let result = if error.is_some() { "uninspectable" } else { result(&assets) };
        let row = serde_json::json!({
            "path": path, "parsedUid": uid, "result": result, "error": error, "assets": assets,
        });
        println!("{row}");
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use gearbox_gbx::map::{EmbeddedFile, EmbeddedItemModel};

    const LIGHT: &str = "Lights\\Red.Item.Gbx";

    fn packs() -> PackItems {
        let paths = ["Stadium\\Items\\Gate.Item.Gbx", "RedIsland\\Items\\Palm.Item.Gbx", "Stadium\\Red.Gbx"];
        PackItems::new(paths.into_iter().map(String::from)).unwrap()
    }

    fn embedded(listed: &[&str], files: &[(&str, Option<&str>)]) -> EmbeddedData {
        let ident = |name: &str| [Some(name.to_owned()), None, None];
        let file = |&(path, model): &(&str, Option<&str>)| EmbeddedFile {
            path: path.into(),
            data: Vec::new(),
            item_model: model.map(|name| EmbeddedItemModel { ident: ident(name), item_type: 1 }),
        };
        EmbeddedData {
            models: listed.iter().map(|name| ident(name)).collect(),
            files: files.iter().map(file).collect(),
            textures: Vec::new(),
        }
    }

    fn check(listed: &[&str], files: &[(&str, Option<&str>)], name: &str) -> Asset {
        find(&embedded(listed, files), &packs(), name, Some("Stadium"))
    }

    #[test]
    fn embedded_assets_resolve_by_path_or_internal_name() {
        assert_eq!(check(&[], &[("Items\\Lights\\Red.Item.Gbx", Some("x"))], LIGHT), Asset::Found);
        assert_eq!(check(&[LIGHT], &[("Items\\Renamed.Item.Gbx", Some(LIGHT))], LIGHT), Asset::Found);
        assert_eq!(check(&[], &[("Items/lights/RED.Item.Gbx", Some("x"))], LIGHT), Asset::Found);
    }

    #[test]
    fn absent_assets_are_unresolved_unless_the_map_lists_them() {
        assert_eq!(check(&[], &[], LIGHT), Asset::Unresolved);
        let other = "Other.Item.Gbx";
        assert_eq!(check(&[other], &[("Items\\Other.Item.Gbx", Some(other))], LIGHT), Asset::Unresolved);
        // A longer name with the same ending is another item.
        assert_eq!(check(&[], &[("Items\\My Lights\\Red.Item.Gbx", None)], LIGHT), Asset::Unresolved);
        assert_eq!(check(&["lights/red.item.gbx"], &[], LIGHT), Asset::ListedMissing);
    }

    #[test]
    fn partial_matches_are_neither_found_nor_missing() {
        let twice = [("Items\\A.Item.Gbx", Some(LIGHT)), ("Items\\B.Item.Gbx", Some(LIGHT))];
        for files in [&twice[..], &[("Items\\Lights\\Red.Item.Gbx", None)]] {
            assert!(matches!(check(&[LIGHT], files, LIGHT), Asset::Uninspectable(_)));
        }
    }

    #[test]
    fn official_items_need_packs_for_their_environment() {
        let packs = packs();
        assert_eq!(packs.find("gate", Some("RedIsland")), Asset::Found);
        assert_eq!(packs.find("Palm", Some("RedIsland")), Asset::Found);
        assert_eq!(packs.find("Gone", Some("Stadium")), Asset::Unresolved);
        assert_eq!(packs.find("Stadium\\Items\\Gate.Item.Gbx", None), Asset::Found);
        // A custom item sharing only its file name with an official one isn't that item.
        assert_eq!(packs.find("Mine\\Gate.Item.Gbx", Some("Stadium")), Asset::Unresolved);
        for (name, environment) in [("Palm", Some("Stadium")), ("Gone", Some("BlueBay")), ("Gate", None)] {
            assert!(matches!(packs.find(name, environment), Asset::Uninspectable(_)), "{name}");
        }
        assert!(PackItems::new(std::iter::empty()).is_err());
    }

    #[test]
    fn scan_reports_custom_blocks_and_leaves_out_stock_ones() {
        let mut map = Map { collection: Some("26".into()), ..Default::default() };
        assert_eq!(result(&scan(&map, &packs())), "complete");
        let block = |name: &str| gearbox_gbx::map::Block {
            name: name.into(),
            dir: 0,
            coord: [0; 3],
            flags: 0,
            variant: 0,
            sub_variant: 0,
            waypoint: None,
            free: None,
            skin: None,
        };
        map.blocks = vec![block("RoadTechStart"), block("Wall.Block.Gbx_CustomBlock")];
        let assets = scan(&map, &packs());
        assert_eq!(assets.len(), 1);
        assert_eq!(assets[0]["name"], "Wall.Block.Gbx");
        assert_eq!(result(&assets), "missing");
    }
}
