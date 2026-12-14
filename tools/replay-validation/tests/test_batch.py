import io
import json
import os
import resource
import select
import signal
import subprocess
import sys
import tempfile
import time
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


# Also a stand-in for tmtas-batch. It logs each replay, and a file named after the replay tells it
# to fail, so an interrupted replay keeps its bytes when the run is resumed.
RESUMABLE = f"""#!{sys.executable}
import os, signal, sys, time
for line in sys.stdin:
    path = line.rstrip("\\n")
    name = os.path.basename(path).split(".")[0]
    open(sys.argv[1] + "/ran", "a").write(name + " ")
    fault = sys.argv[1] + "/fault" + name
    fault = open(fault).read() if os.path.exists(fault) else ""
    if fault == "hang":
        time.sleep(60)
    if fault == "late":
        time.sleep(1.5)
    if fault == "kill":
        os.kill(os.getpid(), signal.SIGKILL)
    print(fault if fault.startswith("{{") else open(path).read(), flush=True)
"""


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.exe = self.root / "tmtas-batch"
        self.exe.write_text(RESUMABLE)
        self.exe.chmod(0o700)
        self.reference, self.output = self.root / "server.jsonl", self.root / "out.jsonl"
        self.log = self.root / "partial/checkpoint.jsonl"
        self.rows = []
        for rid in (4, 2, 3, 1):
            value = dict(mapUid="map", declaredMs=20, timeMs=20 + rid, checkpoints=1, respawns=0)
            reply = dict(code=0, stdout=json.dumps(value), stderr="")
            if rid == 2:
                reply = dict(code=1, stdout="", stderr="Error: ambiguous driver PRIVATE")
            path = self.root / f"{rid}.Replay.Gbx"
            path.write_text(json.dumps(reply))
            self.rows.append(dict(
                mapId=5, replayId=rid, mapUid="map", declaredMs=20, replaySha256=reference.sha256(path),
                server=dict(value, status="valid", serverSha256="e" * 64),
            ))
        self.save_reference(self.rows)
        self.assertEqual(self.run_batch(checkpoint=None), ([4, 2, 3, 1], ""))
        self.full = self.output.read_bytes()
        self.lines = self.full.splitlines(keepends=True)
        self.output.write_bytes(b"prior")

    def save_reference(self, rows):
        self.reference.write_text("".join(json.dumps(r) + "\n" for r in rows))

    def argv(self, *options, checkpoint=True):
        if checkpoint:
            options += "--checkpoint", self.log
        return list(map(str, [
            "batch", "--reference", self.reference, "--output", self.output, "--packs", self.root,
            "--batch", self.exe, *options,
        ]))

    def ran(self):
        """The replays that the adapter was given since the last call."""
        path = self.root / "ran"
        found = path.read_text().split() if path.exists() else []
        path.unlink(missing_ok=True)
        return list(map(int, found))

    def run_batch(self, *options, checkpoint=True):
        with (
            patch.object(sys, "argv", self.argv(*options, checkpoint=checkpoint)),
            redirect_stderr(io.StringIO()) as err,
        ):
            batch.main()
        return self.ran(), err.getvalue()

    def refuse(self, message, *options):
        """The run must fail with this message, keeping the previous output."""
        with self.assertRaises(SystemExit) as stop:
            self.run_batch(*options)
        self.assertRegex(str(stop.exception.__context__), message)
        self.assertEqual(self.output.read_bytes(), b"prior")
        return self.ran()

    def fault(self, rid, action):
        path = self.root / f"fault{rid}"
        path.write_text(action)
        return path

    def saved(self, *lines):
        self.log.parent.mkdir(exist_ok=True)
        self.log.write_bytes(b"".join(lines))

    def edited(self, index, **changes):
        return json.dumps({**json.loads(self.lines[index]), **changes}).encode() + b"\n"

    def test_killed_command_resumes_to_the_same_output(self):
        fault = self.fault(3, "hang")
        argv = [sys.executable, "-m", "tmtasengine.batch", *self.argv()[1:]]
        proc = subprocess.Popen(argv, cwd=benchmark.ROOT, stderr=subprocess.DEVNULL)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        deadline = time.monotonic() + 30
        ran = self.root / "ran"
        while not ran.exists() or ran.read_text() != "4 2 3 ":
            self.assertLess(time.monotonic(), deadline, "the third replay did not start")
            self.assertIsNone(proc.poll())
            time.sleep(0.01)
        # Another run can't share the checkpoint meanwhile.
        ran.unlink()
        self.assertEqual(self.refuse("another run is using this checkpoint"), [])
        children = Path(f"/proc/{proc.pid}/task/{proc.pid}/children").read_text().split()
        proc.kill()
        self.assertEqual(proc.wait(30), -signal.SIGKILL)
        for pid in map(int, children):  # The stub adapter sleeps on, as a real one finishes its replay.
            os.kill(pid, signal.SIGKILL)
        self.assertEqual(self.output.read_bytes(), b"prior")
        self.assertEqual(self.log.read_bytes(), b"".join(self.lines[:2]))
        fault.unlink()
        self.assertEqual(self.run_batch(), ([3, 1], "Reusing 2 of 4 results\n"))
        self.assertEqual(self.output.read_bytes(), self.full)
        # A finished checkpoint holds every result, so nothing runs again.
        self.output.unlink()
        self.assertEqual(self.run_batch(), ([], "Reusing 4 of 4 results\n"))
        self.assertEqual(self.output.read_bytes(), self.full)
        self.assertEqual(self.log.read_bytes(), self.full)

    def test_lost_adapter_keeps_completed_results(self):
        fault = self.fault(3, "kill")
        self.assertEqual(self.refuse("stopped early with exit -9"), [4, 2, 3])
        fault.write_text(json.dumps(dict(code=-signal.SIGKILL, stdout="", stderr="")))
        self.assertEqual(self.refuse("Gearbox exit -9"), [3])
        self.assertEqual(self.log.read_bytes(), b"".join(self.lines[:2]))
        fault.unlink()
        self.assertEqual(self.run_batch()[0], [3, 1])
        self.assertEqual(self.output.read_bytes(), self.full)

    def test_late_reply_is_never_saved_as_the_next_replay(self):
        self.fault(2, "late")
        with patch.object(batch, "TIMEOUT", 1):
            self.assertEqual(self.refuse("timed out"), [4, 2])
        self.assertEqual(self.log.read_bytes(), self.lines[0])

    def test_passing_faults_are_not_saved(self):
        for code, stderr in ((-signal.SIGABRT, ""), (101, "Gearbox timed out")):
            with self.subTest(code=code):
                self.log.unlink(missing_ok=True)
                fault = self.fault(3, json.dumps(dict(code=code, stdout="", stderr=stderr)))
                self.run_batch()
                self.assertNotEqual(self.output.read_bytes(), self.full)
                self.assertEqual(self.log.read_bytes(), b"".join((*self.lines[:2], self.lines[3])))
                fault.unlink()
                self.assertEqual(self.run_batch()[0], [3])
                self.assertEqual(self.output.read_bytes(), self.full)

    def test_malformed_result_is_not_saved(self):
        self.fault(2, json.dumps(dict(code=0, stdout='{"timeMs": 20}', stderr="")))
        self.refuse("Replay 2: missing map UID")
        self.assertEqual(self.log.read_bytes(), self.lines[0])

    def test_row_cut_short_at_any_byte_runs_again(self):
        row = self.lines[1]
        for size in (1, 5, 6, 7, len(row) // 2, len(row) - 1):
            with self.subTest(size=size):
                self.saved(self.lines[0], row[:size])
                ran, err = self.run_batch()
                self.assertEqual(ran, [2, 3, 1])
                self.assertIn("dropped an incomplete last row\nReusing 1 of 4 results\n", err)
                self.assertEqual(self.output.read_bytes(), self.full)
                self.assertEqual(self.log.read_bytes(), self.full)
        for start in (b"", self.lines[0][:30]):
            self.saved(start)
            self.assertEqual(self.run_batch()[0], [4, 2, 3, 1])
            self.assertEqual(self.log.read_bytes(), self.full)

    def test_doubtful_checkpoint_is_refused_unchanged(self):
        first, second = self.lines[:2]
        for message, lines in {
            "malformed or incomplete": [first, second[:40] + b"\n"],
            "incomplete JSONL": [first, b"\0" * 20],
            "malformed": [first, second[:40] + first],
            "repeated": [first, second, first],
            "replay 4 is repeated": [first, self.edited(0, data={"error": "identity"})],
            "used another adapter": [first, self.edited(1, simSha256="f" * 64)],
            "doesn't belong": [first, self.edited(1, replaySha256="f" * 64)],
            "replay 9 doesn't belong": [first, self.edited(1, id=9)],
            "replay 2 doesn't belong": [first, self.edited(1, data={"error": "transient"})],
            "different map": [first, self.edited(1, map=6)],
            "unknown error": [first, self.edited(1, data={"error": "Gearbox exit 1"})],
            "both hashes": [first, b'{"id":2}\n'],
            "missing replayId|missing id": [self.reference.read_bytes()],
            # Nothing is repaired while another row is in doubt.
            "another adapter": [self.edited(0, simSha256="f" * 64), second[:40]],
        }.items():
            with self.subTest(message):
                self.saved(*lines)
                self.assertEqual(self.refuse(message), [])
                self.assertEqual(self.log.read_bytes(), b"".join(lines))

    def test_changed_replay_or_adapter_stops_the_resume(self):
        self.saved(*self.lines[:2])
        path = self.root / "4.Replay.Gbx"
        path.write_text(path.read_text() + " ")
        self.assertEqual(self.refuse("SHA-256 mismatch"), [])
        self.rows[0]["replaySha256"] = reference.sha256(path)
        self.save_reference(self.rows)
        self.assertEqual(self.refuse("replay 4 doesn't belong"), [])
        self.exe.write_text(RESUMABLE + "# rebuilt\n")
        self.assertEqual(self.refuse("used another adapter"), [])
        self.assertEqual(self.log.read_bytes(), b"".join(self.lines[:2]))

    def test_checkpoint_must_be_a_separate_file(self):
        seed = self.root / "seed.jsonl"
        seed.write_bytes(self.lines[0])
        link = self.root / "link"
        link.symlink_to(seed)
        for path in (self.reference, self.output, self.exe, seed, link, self.root / "new.Replay.Gbx"):
            before = path.read_bytes() if path.exists() else None
            self.log = path
            with self.subTest(path.name):
                self.assertEqual(self.refuse("Choose a checkpoint separate", "--seed-from", seed), [])
                self.assertEqual(path.read_bytes() if path.exists() else None, before)

    def test_seeds_and_checkpoint_add_up(self):
        seed = self.root / "seed.jsonl"
        seed.write_bytes(self.lines[1])
        fault = self.fault(1, "kill")
        self.assertEqual(self.refuse("stopped early", "--seed-from", seed), [4, 3, 1])
        # Only this run's own results are saved.
        self.assertEqual(self.log.read_bytes(), self.lines[0] + self.lines[2])
        fault.unlink()
        # An overlapping log is fine when it agrees and stops the run when it doesn't.
        seed.write_bytes(self.edited(0, data={"error": "identity"}))
        self.assertEqual(self.refuse("conflicts with another", "--seed-from", seed), [])
        seed.write_bytes(self.lines[0] + self.lines[1])
        ran, err = self.run_batch("--seed-from", seed)
        self.assertEqual((ran, err), ([1], "Reusing 3 of 4 results\n"))
        self.assertEqual(self.output.read_bytes(), self.full)

    def test_verify_rechecks_the_checkpoint(self):
        single = self.root / "tmtas-sim"
        single.write_text(f"""#!{sys.executable}
import json, sys
reply = json.load(open(sys.argv[2]))
print(reply["stdout"], end="")
print(reply["stderr"], end="", file=sys.stderr)
sys.exit(reply["code"])
""")
        single.chmod(0o700)
        self.saved(*self.lines[:2])
        ran, err = self.run_batch("--verify")
        self.assertEqual((ran, err), ([4, 2, 3, 1], "Rechecking 2 of 4 results\n"))
        self.assertEqual(self.output.read_bytes(), self.full)
        self.assertEqual(self.log.read_bytes(), self.full)
        self.output.write_bytes(b"prior")
        wrong = self.edited(0, data={"error": "identity"})
        self.saved(wrong)
        self.assertEqual(self.refuse("Replay 4 no longer gives its seeded result", "--verify"), [4])
        # A replay on which the adapters differ is not saved.
        self.saved(self.lines[0])
        self.fault(3, json.dumps(dict(code=0, stdout="{}", stderr="")))
        self.assertEqual(self.refuse("results differ for 3.Replay.Gbx", "--verify"), [4, 2, 3])
        self.assertEqual(self.log.read_bytes(), b"".join(self.lines[:2]))

    def test_failed_write_stops_and_can_be_resumed(self):
        # A full disk can cut a row short without killing the run.
        soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
        ignored = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        self.addCleanup(signal.signal, signal.SIGXFSZ, ignored)
        self.addCleanup(resource.setrlimit, resource.RLIMIT_FSIZE, (soft, hard))
        resource.setrlimit(resource.RLIMIT_FSIZE, (len(self.lines[0]) + 40, hard))
        self.assertEqual(self.refuse("could not save replay 2"), [4, 2])
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
        self.assertEqual(self.log.read_bytes(), self.lines[0] + self.lines[1][:40])
        self.assertEqual(self.run_batch()[0], [2, 3, 1])
        self.assertEqual(self.output.read_bytes(), self.full)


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
