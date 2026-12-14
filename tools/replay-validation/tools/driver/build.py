# SPDX-License-Identifier: GPL-3.0-or-later
"""Build diagnostic adapters that select the driver as the dedicated server does.

They are generated from tools/sim and tools/trajectory, whose own gate stays unchanged.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from tmtasengine import benchmark, qualify

HERE = Path(__file__).resolve().parent
ADAPTERS = {"driver-sim": "tools/sim/src/main.rs", "driver-trajectory": "tools/trajectory/src/main.rs"}
SUBSTITUTIONS = (
    ("fn main() -> Result<()> {", "#[path = {select}]\nmod select;\n\nfn main() -> Result<()> {"),
    ('''    ensure!(args.next().is_none(), "expected exactly one replay");
    let replay = Replay::parse(&fs::read(file)?).context("decode replay")?;
''', '''    let traced = args.next().map(|ghost| ghost.to_str().context("ghost index")?.parse::<usize>().context("ghost index"));
    let traced = traced.transpose()?;
    ensure!(args.next().is_none(), "expected one replay and at most one ghost index");
    let bytes = fs::read(file)?;
    let mut replay = Replay::parse(&bytes).context("decode replay")?;
'''),
    ('''    ensure!(replay.ghosts.len() == 1 && replay.ghosts[0].inputs.len() == 1, "ambiguous driver");
''', "    let driver = select::driver(&mut replay, &bytes, traced)?;\n"),
    ("        json!({\n", '        json!({\n            "driver": driver,\n'),
)


def driver_source(source):
    for old, new in SUBSTITUTIONS:
        if source.count(old) != 1:
            raise ValueError("An official adapter changed. Update tools/driver/build.py to match")
        source = source.replace(old, new.replace("{select}", json.dumps(str(HERE / "select.rs"))))
    return source


def build(checkout, test=False):
    checkout = checkout.resolve()
    manifest, sim = qualify.adapter_source(checkout)
    if "replay.embedded_map()" not in sim or "record.open_for_validation(" not in sim:
        raise ValueError("Gearbox validation playback required")
    key = hashlib.sha256(str(checkout).encode()).hexdigest()[:16]
    root = benchmark.ROOT / ".cache/driver" / key
    (root / "src/bin").mkdir(parents=True, exist_ok=True)
    (root / "Cargo.toml").write_text(re.sub(r"^name = .*", 'name = "replay-driver"', manifest, count=1, flags=re.M))
    # Pin the dependencies that the checkout was tested with.
    shutil.copy2(checkout / "Cargo.lock", root / "Cargo.lock")
    for name, path in ADAPTERS.items():
        (root / f"src/bin/{name}.rs").write_text(driver_source((benchmark.ROOT / path).read_text()))
    target = Path(os.getenv("CARGO_TARGET_DIR", root / "target")).resolve()
    action = ["test", "--bin", "driver-sim"] if test else ["build"]
    subprocess.run(
        ["cargo", "+stable", *action, "--release", "--offline", "-j", os.getenv("CARGO_BUILD_JOBS", "1"),
         "--target-dir", target],
        cwd=root, check=True,
    )
    if not test:
        # Keep the binaries here so that the target directory can be cleaned.
        for name in ADAPTERS:
            shutil.copy2(target / "release" / name, root / name)
    return root


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gearbox", type=Path, help="local Gearbox checkout")
    parser.add_argument("--test", action="store_true", help="run the selection tests instead")
    args = parser.parse_args()
    print(build(args.gearbox, args.test))


if __name__ == "__main__":
    main()
