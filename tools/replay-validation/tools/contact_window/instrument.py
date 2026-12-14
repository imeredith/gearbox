"""Add the matching contact log to a disposable Gearbox checkout and write its adapter."""
import os
import sys
from pathlib import Path

from tmtasengine.qualify import adapter_source

TRACE = '''pub mod trace {
    use super::{Body, BodyHandle, Dyna};
    use crate::Vec3;
    use std::{env, fs::File, io::Write, sync::{Mutex, atomic::{AtomicI64, Ordering}}};
    pub static NOW: AtomicI64 = AtomicI64::new(0);
    static OUT: Mutex<Option<File>> = Mutex::new(None);
    pub fn bits(values: &[f32]) -> Vec<u32> { values.iter().map(|v| v.to_bits()).collect() }
    pub fn vec(v: Vec3) -> Vec<u32> { bits(&v.to_array()) }
    pub fn velocity(body: &Body) -> Vec<u32> { [vec(body.state.vel), vec(body.state.ang_vel)].concat() }
    pub fn body(dyna: &Dyna, handle: BodyHandle) -> String {
        let b = dyna.body(handle);
        let s = &b.state;
        let state = [bits(&s.rot.to_array()), vec(s.pos), bits(&s.quat.to_array()), velocity(b)].concat();
        format!("\\"slot\\":{},\\"state\\":{state:?},\\"center\\":{:?}", dyna.handles.slot(handle), vec(b.model.center()))
    }
    pub fn on() -> bool {
        let window = env::var("WINDOW").unwrap();
        let mut ends = window.split(' ').map(|v| v.parse::<i64>().unwrap() * 1_000_000);
        (ends.next().unwrap()..=ends.next().unwrap()).contains(&NOW.load(Ordering::Relaxed))
    }
    pub fn emit(kind: &str, fields: String) {
        let mut out = OUT.lock().unwrap();
        let out = out.get_or_insert_with(|| File::create(env::var("OUT").unwrap()).unwrap());
        writeln!(out, "{{\\"k\\":\\"{kind}\\",\\"t\\":{},{fields}}}", NOW.load(Ordering::Relaxed)).unwrap();
    }
}

'''
ENTER = '''        let on = trace::on();
        if on {
            let w = trace::bits(&weights[..contacts.len()]);
            trace::emit("enter", format!("\\"n\\":{},\\"weights\\":{w:?},\\"mass\\":[{}],\\"inverse\\":{:?}",
                contacts.len(), mass.to_bits(), trace::vec(inverse)));
            trace::emit("car", trace::body(self, handle));
            for (i, c) in contacts.iter().enumerate() {
                let other = c.other.map_or("null".into(), |h| format!("{{{}}}", trace::body(self, h)));
                trace::emit("contact", format!("\\"i\\":{i},\\"point\\":{:?},\\"normal\\":{:?},\\"other\\":{other}",
                    trace::vec(c.point), trace::vec(c.normal)));
            }
        }
        let mut index = 0;
'''
SPEED = '''            if on {
                trace::emit("speed", format!("\\"i\\":{index},\\"vn\\":[{}],\\"other\\":{:?}", vn.to_bits(), trace::vec(other)));
                index += 1;
            }
'''
ROWS = '''        if on {
            let rows: Vec<_> = rows.iter().map(|r| [trace::vec(r.point), trace::vec(r.normal),
                trace::bits(&[r.bias, r.mass_factor, r.impulse])].concat()).collect();
            trace::emit("rows", format!("\\"rows\\":{rows:?}"));
        }
        let mut passes = 0;
'''
PASS = '''            passes += 1;
            if on && passes < 4 && SOLVER_EPSILON <= residual.abs() {
                trace::emit("pass", format!("\\"vel\\":{:?}", trace::velocity(&self.bodies[slot])));
            }
'''
DONE = '''        if on {
            trace::emit("done", format!("\\"vel\\":{:?}", trace::velocity(&self.bodies[slot])));
        }
'''
BODY = '''        gearbox_engine::dyna::trace::emit("body", format!("\\"slot\\":{},\\"path\\":{path:?},\\"modifier\\":{:?}",
            self.bodies.len(), placement.modifier.unwrap_or("")));
'''
LIST = '''    if crate::dyna::trace::on() {
        use crate::{collision::ContactFlags, dyna::trace::{bits, emit, vec}};
        emit("list", format!("\\"n\\":{}", list.len()));
        for (i, c) in list.as_slice().iter().enumerate() {
            let entry = geometry.entry(c.other_entry());
            let item = geometry.entry_item(c.other_entry()).id;
            let other = if c.flags.contains(ContactFlags::OTHER_POINT) { format!("{:?}", vec(c.other_point)) } else { "null".into() };
            emit("contact", format!("\\"i\\":{i},\\"item\\":{item},\\"placement\\":{:?},\\"point\\":{:?},\\"other_point\\":{other},\\"normal\\":{:?},\\"penetration\\":{:?},\\"material\\":{},\\"car_material\\":{},\\"flags\\":{}",
                bits(&entry.iso.to_array()), vec(c.point), vec(c.normal), vec(c.penetration),
                c.material_b, c.material_a, c.flags.bits()));
            if let crate::shape::Shape::Mesh(mesh) = geometry.shape(entry.shape) {
                emit("mesh", format!("\\"i\\":{i},\\"size\\":\\"{}-{}\\"",
                    mesh.vertices.len(), mesh.triangles.len()));
            }
        }
    }
'''


def insert(path, *edits):
    code = path.read_text()
    for before, text, after in edits:
        if code.count(before + after) != 1:
            sys.exit(f"unexpected source in {path} near {(before + after).strip()!r}")
        code = code.replace(before + after, before + text + after)
    path.write_text(code)


def main(checkout, adapter):
    manifest, source = adapter_source(checkout)
    if "replay.embedded_map()" not in source or "record.open_for_validation(" not in source:
        sys.exit("Gearbox validation playback required")
    packages = checkout / "packages"
    dyna = packages / "engine/src/dyna"
    insert(dyna / "mod.rs",
           ("", TRACE, "pub trait Collision {\n"),
           ("", "        trace::NOW.store(t, std::sync::atomic::Ordering::Relaxed);\n",
            "        for motion in &mut self.animations {\n"))
    if os.environ.get("STAGE") == "before-solver":
        insert(packages / "engine/src/vehicle/contacts.rs", ("    list.sort(geometry);\n", LIST, ""))
    else:
        instrument_solver(packages)
    (adapter / "src").mkdir(parents=True, exist_ok=True)
    (adapter / "Cargo.toml").write_text(manifest)
    (adapter / "src/main.rs").write_text(source)


def instrument_solver(packages):
    insert(packages / "engine/src/dyna/solver/mod.rs",
           ("use super::constants::{NULL_INDEX, SOLVER_EPSILON};\n", "use super::trace;\n", ""),
           ("        let saved = self.bodies[slot].inertia.clone();\n", ENTER, ""),
           ("            let vn = r.dot_yxz(n);\n", SPEED, ""),
           ("", ROWS, "        let mut residual = 0.0;\n        for _ in 0..4 {\n"),
           ("            residual = solve_contacts(&mut self.bodies, &mut rows);\n", PASS, ""),
           ("        }\n", DONE, "        self.bodies[slot].place_at_center(true);\n        rows.clear();\n"))
    insert(packages / "world/src/bodies/decode.rs", ("", BODY, "        self.bodies.push(Instance {\n"))


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
