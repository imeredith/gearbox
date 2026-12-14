import io
import json
import os
import select
import signal
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tmtasengine import batch, benchmark, qualify, reference

# Stands in for tmtas-batch. Replay files hold the reply, or what to do instead of replying.
FAKE = f"""#!{sys.executable}
import os, sys, time
for line in sys.stdin:
    text = open(line.rstrip("\\n")).read()
    if text == "hang":
        if os.fork() == 0:
            open(sys.argv[1] + "/child", "w").write(str(os.getpid()))
        time.sleep(60)
    if text == "die":
        sys.exit(3)
    print(text, flush=True)
"""
# Minimal Gearbox packages. `step` counts runs in a process-wide static and in the shared packs,
# so any state carried between replays changes the reported time.
STUBS = {
    "gbx": """
pub struct Ghost { pub inputs: Vec<()> }
pub struct Map { pub uid: Option<String> }
pub struct Replay { pub map_uid: Option<String>, pub ghosts: Vec<Ghost>, pub action: String }
impl Replay {
    pub fn parse(b: &[u8]) -> anyhow::Result<Self> {
        let action = String::from_utf8(b.to_vec())?;
        anyhow::ensure!(action != "broken", "bad header");
        Ok(Self { map_uid: Some("same".into()), ghosts: vec![Ghost { inputs: vec![()] }], action })
    }
    pub fn embedded_map(&self) -> anyhow::Result<Map> {
        Ok(Map { uid: (self.action != "identity").then(|| "same".into()) })
    }
}""",
    "packs": """
pub mod packs {
    pub struct PackSet { pub uses: std::cell::Cell<i32> }
    impl PackSet {
        pub fn open(dir: &std::path::Path) -> anyhow::Result<Self> {
            anyhow::ensure!(dir.is_dir(), "no packs");
            Ok(Self { uses: Default::default() })
        }
    }
}
pub mod catalog { pub const PAKS: [&str; 1] = ["stub"]; }
pub mod assets {
    pub struct Assets;
    impl Assets {
        pub fn from_packs(_: &crate::packs::PackSet, _: &[&str]) -> anyhow::Result<Self> { Ok(Self) }
    }
}""",
    "run": """
use std::sync::atomic::{AtomicI32, Ordering};
static RUNS: AtomicI32 = AtomicI32::new(0);
pub struct Run { pub t0: i32, pub controls: Vec<()> }
pub struct Record {
    pub respawns: Vec<()>, pub time_ms: i32, pub run: Run, pub checkpoints_ms: Vec<i32>, action: String,
}
pub struct Race { pub finish: Option<i32>, pub checkpoints: Vec<i32> }
pub struct Session { race: Race }
impl Session {
    pub fn track_respawns(&mut self) {}
    pub fn race(&self) -> Option<&Race> { Some(&self.race) }
    pub fn respawn_count(&self) -> u32 { 0 }
    pub fn race_ms(&self) -> i32 { 0 }
}
#[allow(unconditional_recursion)]
fn recurse(n: u64) -> u64 { std::hint::black_box(recurse(n + 1)) + std::hint::black_box(n) }
impl Record {
    pub fn from_replay(r: &gearbox_gbx::Replay) -> anyhow::Result<Self> {
        Ok(Self { respawns: vec![], time_ms: 10, run: Run { t0: 0, controls: vec![] },
            checkpoints_ms: vec![], action: r.action.clone() })
    }
    pub fn open_for_validation(
        &self, _: &gearbox_gbx::Map, packs: &gearbox_packs::packs::PackSet,
    ) -> anyhow::Result<Session> {
        packs.uses.set(packs.uses.get() + 1);
        let runs = 100 * packs.uses.get() + RUNS.fetch_add(1, Ordering::SeqCst);
        match self.action.as_str() {
            "abort" => std::process::abort(),
            "panic" => panic!("stub"),
            "overflow" => { recurse(0); }
            "noisy" => for _ in 0..20000 { eprintln!("diagnostic") },
            _ => {}
        }
        Ok(Session { race: Race { finish: Some(runs), checkpoints: vec![] } })
    }
    pub fn step(&self, _: &mut Session, _: usize) -> bool { true }
    pub fn build_date(&self) -> Option<&str> { None }
}""",
}


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.exe = self.root / "tmtas-batch"
        self.exe.write_text(FAKE)
        self.exe.chmod(0o700)
        self.value = dict(mapUid="map", declaredMs=20, timeMs=20, checkpoints=1, respawns=0)

    def replay(self, rid, content):
        path = self.root / f"{rid}.Replay.Gbx"
        path.write_text(content if isinstance(content, str) else json.dumps(content))
        return path

    def outcome(self, simulate, *args):
        try:
            return simulate(*args)
        except (RuntimeError, ValueError) as exc:
            return type(exc), str(exc)

    def test_batch_keeps_the_single_file_simulation(self):
        single = (qualify.SIM / "src/main.rs").read_text()
        source = batch.batch_source(single)
        body = single.partition('decode controls")?;\n')[2].partition("\n")[2]
        self.assertIn("session.track_respawns()", body)
        self.assertIn(body, source)
        self.assertEqual(source.count("fn main()"), 1)
        for changed in (single.replace("args.next().is_none()", "true"), single + single):
            with self.assertRaisesRegex(ValueError, "main.rs changed"):
                batch.batch_source(changed)

    def test_outcomes_match_single_file_interpretation(self):
        cases = [
            (0, json.dumps(self.value), ""), (0, "not JSON", ""), (1, "", "Error: map UID mismatch\n"),
            (1, "", ""), (101, "", "x" * 900), (-signal.SIGABRT, "", " stack overflow\n"),
            (-signal.SIGABRT, "", ""), (-signal.SIGSEGV, "", "hidden"),
        ]
        with batch.Batch(self.exe, self.root) as runner:
            for code, out, err in cases:
                path = self.replay(1, dict(code=code, stdout=out, stderr=err))
                proc = subprocess.CompletedProcess([], code, out.encode(), err.encode())
                with self.subTest(code=code, stderr=err), patch.object(
                    subprocess, "run", return_value=proc
                ):
                    self.assertEqual(
                        self.outcome(runner.simulate, None, None, path),
                        self.outcome(benchmark.simulate, None, None, path),
                    )

    def test_verify_stops_on_a_difference(self):
        path = self.replay(1, dict(code=101, stdout="", stderr="thread 'main' (12) panicked"))
        same = subprocess.CompletedProcess([], 101, b"", b"thread 'main' (99) panicked")
        with batch.Batch(self.exe, self.root, self.root / "tmtas-sim") as runner:
            with patch.object(subprocess, "run", return_value=same):
                self.assertEqual(self.outcome(runner.simulate, None, None, path)[0], RuntimeError)
            same.returncode = 1
            with patch.object(subprocess, "run", return_value=same):
                with self.assertRaisesRegex(ValueError, "differ for 1.Replay.Gbx"):
                    runner.simulate(None, None, path)

    def cli(self, contents, *options):
        rows = []
        for rid, content in contents.items():
            path = self.replay(rid, content)
            rows.append(dict(
                mapId=5, replayId=rid, mapUid="map", declaredMs=20, replaySha256=reference.sha256(path),
                server=dict(self.value, status="valid", serverSha256="e" * 64),
            ))
        (self.root / "server.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        argv = ["batch", "--reference", self.root / "server.jsonl", "--output", self.root / "out.jsonl",
                "--packs", self.root, "--batch", self.exe, *options]
        single_run = benchmark.simulate
        with patch.object(sys, "argv", list(map(str, argv))), redirect_stderr(io.StringIO()) as err:
            try:
                batch.main()
            finally:
                self.assertIs(benchmark.simulate, single_run)
        return err.getvalue()

    def test_command_writes_the_qualification_format(self):
        good = dict(code=0, stdout=json.dumps(self.value), stderr="")
        bad = dict(code=1, stdout="", stderr="Error: ambiguous driver PRIVATE")
        self.cli({2: bad, 1: good})
        rows = list(map(json.loads, (self.root / "out.jsonl").read_text().splitlines()))
        self.assertEqual([r["id"] for r in rows], [2, 1])
        self.assertEqual([r["data"] for r in rows], [{"error": "replay_error"}, self.value])
        self.assertEqual({r["simSha256"] for r in rows}, {reference.sha256(self.exe)})

    def seed(self, content, **changes):
        """Save the result of one replay as a seed log, with any changes."""
        self.cli({1: content})
        seed = (self.root / "out.jsonl").rename(self.root / "seed.jsonl")
        seed.write_text(json.dumps({**json.loads(seed.read_text()), **changes}) + "\n")
        return seed

    def test_seeded_replay_is_not_sent_to_the_adapter(self):
        good = dict(code=0, stdout=json.dumps(self.value), stderr="")
        # A replay containing "die" would stop the adapter and fail the run.
        seed = self.seed(good, replaySha256=reference.sha256(self.replay(1, "die")))
        self.assertEqual(self.cli({2: good, 1: "die"}, "--seed-from", seed), "Reusing 1 of 2 results\n")
        rows = list(map(json.loads, (self.root / "out.jsonl").read_text().splitlines()))
        self.assertEqual([(r["id"], r["data"]) for r in rows], [(2, self.value), (1, self.value)])

    def test_verify_reruns_and_compares_seeds(self):
        single = self.root / "tmtas-sim"
        single.write_text(f"#!/bin/sh\necho >> '{self.root}/runs'\necho '{json.dumps(self.value)}'\n")
        single.chmod(0o700)
        text = json.dumps(dict(code=0, stdout=json.dumps(self.value) + "\n", stderr=""))
        contents = {2: text + " ", 1: text}
        output = self.root / "out.jsonl"
        options = "--seed-from", self.seed(text), "--verify"
        self.assertEqual(self.cli(contents, *options), "Rechecking 1 of 2 results\n")
        self.assertEqual((self.root / "runs").read_text(), "\n\n")
        before = output.read_bytes()
        output.unlink()
        self.seed(text, data=dict(self.value, timeMs=19))
        output.write_bytes(before)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stop:
            self.cli(contents, *options)
        self.assertIn("Replay 1 no longer gives its seeded result", str(stop.exception.__context__))
        self.assertEqual(output.read_bytes(), before)

    def test_single_file_result_cannot_seed_the_batch_adapter(self):
        good = dict(code=0, stdout=json.dumps(self.value), stderr="")
        single = self.root / "tmtas-sim"
        single.write_bytes(b"single")
        seed = self.seed(good, simSha256=reference.sha256(single))
        with self.assertRaises(SystemExit) as stop:
            self.cli({1: good}, "--seed-from", seed)
        self.assertIn("used another adapter", str(stop.exception.__context__))
        self.assertFalse((self.root / "out.jsonl").exists())

    def test_lost_process_and_timeout_keep_previous_output(self):
        output = self.root / "out.jsonl"
        output.write_text("prior")
        with self.assertRaises(SystemExit):
            self.cli({1: "die"})
        self.assertEqual(output.read_text(), "prior")
        os.mkfifo(self.root / "child")
        started = os.open(self.root / "child", os.O_RDONLY | os.O_NONBLOCK)
        self.addCleanup(os.close, started)
        children = []

        def expire(*args):
            # Let the timeout start only once the replay's own process is running.
            self.assertTrue(select.select([started], [], [], 30)[0], "the replay did not start")
            children.append(os.pidfd_open(int(os.read(started, 32))))
            self.addCleanup(os.close, children[0])
            return select.select(*args)

        with patch.object(batch, "TIMEOUT", 1), patch.object(
            batch, "select", SimpleNamespace(select=expire)
        ), self.assertRaises(SystemExit):
            self.cli({1: "hang"})
        self.assertEqual(output.read_text(), "prior")
        # The replay's own process must not outlive the run. Its pidfd is readable once it has
        # exited, which can be shortly after SIGKILL is sent. Unkilled, it would sleep for 60 s.
        self.assertTrue(select.select(children, [], [], 30)[0], "the replay outlived the run")


@unittest.skipUnless(os.getenv("TM_TEST_BUILD"), "set TM_TEST_BUILD=1 to compile the fork loop")
class ForkTests(unittest.TestCase):
    """Compile the real adapters against stub packages that would expose any shared state."""

    def test_each_replay_starts_from_the_same_state(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        paths = {"gbx": "", "packs": "", "run": ""}
        paths["run"] = 'gearbox-gbx = { path = "../gbx" }\ngearbox-packs = { path = "../packs" }\n'
        for name, code in STUBS.items():
            src = root / "gearbox/packages" / name / "src"
            src.mkdir(parents=True)
            (src / "lib.rs").write_text(code)
            (src.parent / "Cargo.toml").write_text(
                f'[package]\nname = "gearbox-{name}"\nversion = "0.1.0"\nedition = "2024"\n'
                f'[dependencies]\nanyhow = "1"\n{paths[name]}'
            )
        (root / "gearbox/packages/gbx/src/replay.rs").write_text("pub fn embedded_map(")
        (root / "gearbox/packages/run/src/record.rs").write_text("pub fn open_for_validation(")
        main, fork = (qualify.SIM / "src/main.rs"), benchmark.ROOT / "tools/batch/fork.rs"
        for path in (main, fork, qualify.SIM / "Cargo.toml"):
            copy = root / path.relative_to(benchmark.ROOT)
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_text(path.read_text())
        with patch.object(benchmark, "ROOT", root), patch.dict(os.environ, CARGO_TARGET_DIR=str(root / "t")):
            exe = batch.build(root / "gearbox")
        single = exe.with_name("tmtas-sim")
        digests = [reference.sha256(path) for path in (single, exe)]
        self.assertEqual(batch.paired(single, digests[0]), (exe, digests[1]))

        actions = ["ok", "abort", "ok", "panic", "broken", "identity", "noisy", "overflow", "ok"]
        files = []
        for i, action in enumerate(actions):
            files.append(root / f"{i} space.Replay.Gbx")
            files[-1].write_text(action)
        files.append(root / "missing.Replay.Gbx")
        for packs in (root, root / "absent"):
            for order in (files, files[::-1]):
                with batch.Batch(exe, packs) as runner:
                    for path in order:
                        result = runner.run(path)
                        batch.verify(result, exe.with_name("tmtas-sim"), packs, path)
                        if packs == root and path.exists() and path.read_text() == "ok":
                            self.assertEqual(json.loads(result["stdout"])["timeMs"], 100)
                        if packs == root and path.exists() and path.read_text() in ("abort", "overflow"):
                            self.assertEqual(result["code"], -signal.SIGABRT)


if __name__ == "__main__":
    unittest.main()
