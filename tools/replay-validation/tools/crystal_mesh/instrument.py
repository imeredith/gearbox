"""Make a disposable Gearbox checkout save its crystal meshes, and write an adapter that only opens the map."""
import sys
from pathlib import Path

from tmtasengine.qualify import adapter_source
from tools.contact_window.instrument import insert

# One file per call, in the format of server.gdb.
DUMP = '''    {
        use std::sync::atomic::{AtomicUsize, Ordering};
        static COUNT: AtomicUsize = AtomicUsize::new(0);
        let dir = std::env::var_os("CRYSTAL_MESH_DIR").context("CRYSTAL_MESH_DIR")?;
        let index = COUNT.fetch_add(1, Ordering::Relaxed);
        let data: Vec<u8> = vertices.iter().flatten().flat_map(|v| v.to_le_bytes())
            .chain(triangles.iter().flat_map(|t| t.v).flat_map(|v| v.to_le_bytes())).collect();
        let name = format!("{index}-{}-{}", vertices.len(), triangles.len());
        std::fs::write(std::path::Path::new(&dir).join(name), data)?;
    }
'''
OPENED = '''    if env::var_os("CRYSTAL_MESH_DIR").is_some() {
        println!("{}", json!({"mapUid": map.uid, "opened": true}));
        return Ok(());
    }
'''


def main(checkout, adapter):
    manifest, source = adapter_source(checkout)
    if "replay.embedded_map()" not in source or "record.open_for_validation(" not in source:
        sys.exit("Gearbox validation playback required")
    insert(checkout / "packages/packs/src/crystal.rs",
           ("", DUMP, "    Ok(Surface {\n        version: 4,\n        surf_version: 2,\n"
                      "        surf: (!triangles.is_empty()).then_some("))
    (adapter / "src").mkdir(parents=True, exist_ok=True)
    (adapter / "Cargo.toml").write_text(manifest)
    (adapter / "src/main.rs").write_text(source)
    insert(adapter / "src/main.rs", ("", OPENED, "    // Same playback and overrun"))


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
