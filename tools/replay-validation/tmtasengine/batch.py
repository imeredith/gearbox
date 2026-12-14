"""Qualify a hashed replay corpus offline, loading the game packs once for all replays."""

import argparse
import hashlib
import json
import os
import re
import select
import shutil
import signal
import subprocess
from pathlib import Path

from . import benchmark, qualify
from .reference import sha256

TIMEOUT = 120  # per replay, as in benchmark.simulate
ADAPTERS = ("tmtas-sim", "tmtas-batch")
PAIR = "tmtas-batch.sha256"  # Both hashes, written when the two adapters are built together.
# The single-file adapter's argument parsing and pack loading, and their batch replacements.
SUBSTITUTIONS = (
    ('''fn main() -> Result<()> {
    let mut args = env::args_os().skip(1);
    let packs = args.next().context("expected Packs directory")?;
    let file = args.next().context("expected a replay")?;
    ensure!(args.next().is_none(), "expected exactly one replay");
''', "fn run(file: std::ffi::OsString, packs: Result<PackSet>) -> Result<()> {\n"),
    ('PackSet::open(Path::new(&packs)).context("open game packs")?', "packs?"),
)


def batch_source(source):
    for old, new in SUBSTITUTIONS:
        if source.count(old) != 1:
            raise ValueError("tools/sim/src/main.rs changed. Update tmtasengine.batch to match")
        source = source.replace(old, new)
    return source + (benchmark.ROOT / "tools/batch/fork.rs").read_text()


def build(checkout):
    """Build the batch and single-file adapters together, from the same checkout and dependencies."""
    checkout = checkout.resolve()
    manifest, source = qualify.adapter_source(checkout)
    key = hashlib.sha256(str(checkout).encode()).hexdigest()[:16]
    root = benchmark.ROOT / ".cache/batch" / key
    (root / "src/bin").mkdir(parents=True, exist_ok=True)
    (root / "Cargo.toml").write_text(re.sub(r'^anyhow = .*', r'\g<0>\nlibc = "0.2"', manifest, flags=re.M))
    (root / "src/main.rs").write_text(source)
    (root / "src/bin/tmtas-batch.rs").write_text(batch_source(source))
    target = Path(os.getenv("CARGO_TARGET_DIR", root / "target")).resolve()
    subprocess.run(
        ["cargo", "+stable", "build", "--release", "--offline", "-j", os.getenv("CARGO_BUILD_JOBS", "1"),
         "--target-dir", target],
        cwd=root, check=True,
    )
    # Keep the binaries here so that the target directory can be cleaned.
    (root / PAIR).unlink(missing_ok=True)
    for name in ADAPTERS:
        shutil.copy2(target / "release" / name, root / name)
    (root / PAIR).write_text("".join(f"{sha256(root / name)}  {name}\n" for name in ADAPTERS))
    return root / "tmtas-batch"


def paired(single, digest):
    """The batch adapter built with this single-file adapter, and its hash."""
    exe = single.resolve().with_name("tmtas-batch")
    found = sha256(exe)
    expected = "".join(f"{h}  {name}\n" for h, name in zip((digest, found), ADAPTERS, strict=True))
    if exe.with_name(PAIR).read_text() != expected:
        raise ValueError(f"{exe} was not built with {single.name}. Rebuild both with tmtasengine.batch")
    return exe, found


class Batch:
    """One adapter process for many replays. `simulate` stands in for `benchmark.simulate`."""

    def __init__(self, exe, packs, single=None):
        self.single = single
        self.proc = subprocess.Popen(
            [exe, packs], stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True
        )

    def __enter__(self):
        return self

    def __exit__(self, *_):
        # The group includes a replay that is still running.
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.proc.wait()
        self.proc.stdout.close()
        try:
            self.proc.stdin.close()
        except BrokenPipeError:
            pass

    def run(self, path):
        name = os.fsencode(path)
        if b"\n" in name:
            raise ValueError("A replay path contains a newline")
        self.proc.stdin.write(name + b"\n")
        self.proc.stdin.flush()
        if not select.select([self.proc.stdout], [], [], TIMEOUT)[0]:
            raise subprocess.TimeoutExpired(self.proc.args, TIMEOUT)
        line = self.proc.stdout.readline()
        if not line.endswith(b"\n"):
            # An OSError stops qualification. A RuntimeError would count against this replay.
            code = self.proc.wait(TIMEOUT)
            raise ChildProcessError(f"The batch adapter stopped early with exit {code}")
        return json.loads(line)

    def simulate(self, _exe, packs, path):
        result = self.run(path)
        if self.single:
            verify(result, self.single, packs, path)
        code, detail = result["code"], result["stderr"].strip()
        if code == -signal.SIGABRT:
            raise RuntimeError(f"Gearbox SIGABRT: {detail}"[:500])
        if code < 0:
            raise RuntimeError(f"Gearbox exit {code}")
        if code:
            raise RuntimeError(detail[:500] or f"Gearbox exit {code}")
        return json.loads(result["stdout"])


class Difference(ValueError):
    """The two adapters disagree, so no batch result can be trusted."""


class Reusable:
    """A batch process that starts on first use, and again after `stop`.

    The first `checks` replays also run in the single-file adapter it was built with.
    """

    def __init__(self, single, digest, packs, checks):
        self.single, self.packs, self.checks = single, packs, checks
        self.exe, self.digest = paired(single, digest)
        self.batch = None

    def simulate(self, _exe, packs, path):
        if self.batch is None:
            if sha256(self.exe) != self.digest:
                raise Difference("The batch adapter changed during the check")
            self.batch = Batch(self.exe, self.packs)
        compared = self.checks > 0
        self.batch.single = self.single if compared else None
        try:
            return self.batch.simulate(None, packs, path)
        except (OSError, ValueError, subprocess.SubprocessError):
            compared = False  # A RuntimeError is the replay's own result, so it counts.
            raise
        finally:
            self.checks -= compared

    def stop(self):
        if self.batch:
            self.batch.__exit__()
            self.batch = None


def verify(result, single, packs, path):
    proc = subprocess.run([single, packs, path], capture_output=True, check=False, timeout=TIMEOUT)
    expected = {
        "code": proc.returncode,
        "stdout": proc.stdout.decode(errors="replace"),
        "stderr": proc.stderr.decode(errors="replace"),
    }
    # A panic names its process, so two single-file runs differ there too.
    for item in (result, expected):
        item["stderr"] = re.sub(r"(?m)^(thread '.*?') \(\d+\)", r"\1", item["stderr"])
    if result != expected:
        raise Difference(f"Batch and single-file results differ for {Path(path).name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, required=True, help="server JSONL")
    parser.add_argument("--replays", type=Path, help="defaults to the reference directory")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--packs", type=Path, default=Path(os.getenv("TM_PACKS", benchmark.DEFAULT_PACKS)))
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--gearbox", type=Path, help="build against this local Gearbox checkout")
    source.add_argument("--batch", type=Path, help="prebuilt tmtas-batch")
    parser.add_argument(
        "--verify", action="store_true",
        help="also run the tmtas-sim beside the batch adapter on every replay, seeded or not, "
        "and stop at a difference",
    )
    qualify.add_seed_option(parser)
    parser.add_argument(
        "--checkpoint", type=Path, metavar="JSONL",
        help="save each result here as it finishes, and resume from it after an interruption. "
        "Resume only with the same packs",
    )
    args = parser.parse_args()
    single_run = benchmark.simulate
    try:
        exe = (build(args.gearbox) if args.gearbox else args.batch).resolve(strict=True)
        single = exe.with_name("tmtas-sim").resolve(strict=True) if args.verify else None
        with Batch(exe, args.packs, single) as batch:
            # qualify keeps the hashing, error and output rules. Only this process is affected.
            benchmark.simulate = batch.simulate
            qualify.qualify(
                args.reference, args.replays or args.reference.parent, args.output, exe, args.packs,
                seed_from=args.seed_from, recheck=args.verify,
                checkpoint=args.checkpoint,
            )
    except (OSError, KeyError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Qualification failed: {exc}\n")
    finally:
        benchmark.simulate = single_run


if __name__ == "__main__":
    main()
