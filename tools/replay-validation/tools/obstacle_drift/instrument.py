"""Add the initial body report and the body audit's trace to a disposable Gearbox checkout."""
import sys
from pathlib import Path

from tmtasengine.qualify import adapter_source
from tools.contact_window.instrument import insert

# With BODIES set, print each body's model, state and motion, and stop before driving.
BODIES = '''    if env::var_os("BODIES").is_some() {
        let dyna = &session.dyna;
        let bodies: Vec<_> = dyna.bodies.iter().enumerate().map(|(slot, body)| {
            let motions: Vec<_> = dyna.constraints.iter()
                .filter(|row| dyna.handles.slot(row.body) as usize == slot)
                .map(|row| (&row.placement, &dyna.animations[row.animation as usize])).collect();
            format!("{:?} {:?} {motions:?}", body.model, body.state)
        }).collect();
        let obstacles: Vec<_> = map.items.iter().filter_map(|item| item.model.as_deref())
            .filter(|model| model.contains("Obstacle")).collect();
        println!("{}", json!({"mapUid": map.uid, "declaredMs": record.time_ms,
            "bodies": bodies, "obstacles": obstacles}));
        return Ok(());
    }
'''


def main(checkout, adapter):
    manifest, source = adapter_source(checkout)
    if "replay.embedded_map()" not in source or "record.open_for_validation(" not in source:
        sys.exit("Gearbox validation playback required")
    (adapter / "src").mkdir(parents=True)
    (adapter / "Cargo.toml").write_text(manifest)
    (adapter / "src/main.rs").write_text(source)
    insert(adapter / "src/main.rs", ("", BODIES, "    // Same playback and overrun"))
    hook = Path(__file__).parents[1] / "body_audit/hook.rs"
    insert(checkout / "packages/engine/src/dyna/mod.rs",
           ("", hook.read_text(), "    }\n\n    pub fn update("))


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
