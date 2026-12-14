"""Compare Gearbox and the dedicated server on identical, unmodified replay files."""

import argparse
import json
import os
import re
import signal
import subprocess
import sys
from pathlib import Path

from . import reference

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SIM = ROOT / "tools/sim/target/release/tmtas-sim"
DEFAULT_PACKS = Path.home() / ".local/share/Steam/steamapps/common/Trackmania/Packs"


def simulate(exe, packs, path):
    proc = subprocess.run([exe, packs, path], capture_output=True, check=False, timeout=120)
    # Rust aborts (e.g. stack overflow) can be reproducible on a single replay.
    if proc.returncode == -signal.SIGABRT:
        detail = proc.stderr.decode(errors="replace").strip()
        raise RuntimeError(f"Gearbox SIGABRT: {detail}"[:500])
    if proc.returncode < 0:
        raise RuntimeError(f"Gearbox exit {proc.returncode}")
    if proc.returncode:
        detail = proc.stderr.decode(errors="replace").strip()
        raise RuntimeError(detail[:500] or f"Gearbox exit {proc.returncode}")
    return json.loads(proc.stdout)


def run_server(server, path):
    try:
        result = reference.validate(server, None, path, timeout=120)
        raw = result["raw"]
        return {
            "mapUid": raw["MapUid"],
            "declaredMs": raw["DeclaredResult"]["Time"],
            "serverSha256": result["serverSha256"],
            **{k: result[k] for k in ("status", "timeMs", "checkpoints", "respawns")},
        }
    except (RuntimeError, KeyError, ValueError, TypeError) as exc:
        return {"error": str(exc)[:500]}


def error_kind(message, *, server=False):
    """Classify raw diagnostics and the redacted codes saved by archive_check."""
    detail = message.lower()
    if not server and (
        detail.startswith("gearbox sigabrt:") or detail == f"gearbox exit {-signal.SIGABRT}"
    ):
        return "adapter_error"
    if detail in ("identity", "replay_error", "transient"):
        return detail
    if server and detail.partition(":")[0] in ("server exited with -11", "server exited with -6"):
        return "server_error"
    if server and re.fullmatch(
        r"no validated result for .+\.replay\.gbx: incomplete race", detail.partition("\n")[0].rstrip()
    ):
        return "replay_error"
    if "map uid mismatch" in detail:
        return "identity"
    if any(k in detail for k in (
        "ambiguous driver", "decode replay", "decode controls", "missing embedded map",
        "replay has no embedded map",
    )):
        return "replay_error"
    if server or any(k in detail for k in ("timed out", "open game packs", "gearbox exit -")):
        return "transient"
    # Gearbox Car::from_name accepts these four official models case-insensitively.
    car = re.fullmatch(
        r"(?:error: )?(?:prepare world\s+caused by:\s+)?unsupported session car ([a-z0-9_-]+)",
        detail.strip(),
    )
    if detail == "unsupported_vehicle" or (
        car and car[1] not in ("carsport", "carsnow", "carrally", "cardesert")
    ):
        return "unsupported_vehicle"
    return "adapter_error"


def signed_splits(splits):
    """Read Gearbox split times as i32, as recordings and the server store them.

    Gearbox subtracts the race start in u32, so a checkpoint reached during the
    countdown wraps. Logs keep the raw value. Use this only to compare or report.
    """
    if splits is None:
        return None
    return [ms - 2**32 if 2**31 <= ms < 2**32 else ms for ms in splits]


def verdict(row):
    server, sim = row["server"], row["gearbox"]
    if "error" in sim and error_kind(sim["error"]) == "unsupported_vehicle":
        return "unsupported_vehicle"
    if "error" in server or "error" in sim:
        return "error"
    if any(
        r["mapUid"] != row["mapUid"] or r["declaredMs"] != row["declaredMs"] for r in (server, sim)
    ):
        return "identity"
    if server["timeMs"] is None:
        return "neither_finished" if sim["timeMs"] is None else "no_server_finish"
    if sim["timeMs"] is None:
        return "no_gearbox_finish"
    fields = ("timeMs", "checkpoints", "respawns")
    if server["status"] == "unknown" or any(server[k] is None for k in fields):
        return "incomplete"
    if all(server[k] == sim[k] for k in fields):
        return "exact"
    return "mismatch"


def regression(server, baseline, candidate):
    """Detect lost agreement, including the counts a server can report on a DNF.

    Runs are judged by the map and time the server read from the file, so a
    conflicting listing cannot hide a loss.
    """
    row = {"mapUid": server.get("mapUid"), "declaredMs": server.get("declaredMs"), "server": server}
    before, after = (verdict({**row, "gearbox": run}) for run in (baseline, candidate))
    # The car name comes from the parsed map, so a reader bug can invent an
    # unofficial one. Agreement with a server finish outweighs that diagnostic.
    if before == "exact":
        return after != "exact"
    if "unsupported_vehicle" in (before, after):
        return False
    if "error" in candidate and "error" not in baseline:
        return True
    if before != "neither_finished":
        return False
    return after != before or any(
        server[k] is not None and baseline[k] == server[k] and candidate[k] != server[k]
        for k in ("checkpoints", "respawns")
    )


def check(item, replay, args):
    path = args.cache / f"{int(replay['replayId'])}.Replay.Gbx"
    row = {
        "mapId": item["mapId"],
        "mapUid": item["mapUid"],
        **replay,
        "replaySha256": reference.sha256(path),
    }
    row["server"] = run_server(args.server, path)
    try:
        row["gearbox"] = simulate(args.sim, args.packs, path)
    except (RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        row["gearbox"] = {"error": str(exc)[:500]}
    row["comparison"] = verdict(row)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path(".cache/benchmark"))
    parser.add_argument(
        "--server",
        type=Path,
        default=Path(os.getenv("TM_SERVER", ".cache/server/TrackmaniaServer")),
    )
    parser.add_argument("--sim", type=Path, default=DEFAULT_SIM)
    parser.add_argument("--packs", type=Path, default=Path(os.getenv("TM_PACKS", DEFAULT_PACKS)))
    parser.add_argument("--results", type=Path, default=Path(".cache/benchmark/results.jsonl"))
    args = parser.parse_args()
    if not (args.server.is_file() and args.sim.is_file() and args.packs.is_dir()):
        parser.error("Check --sim, --server and --packs")
    with args.results.open("a+") as log:
        log.seek(0)
        done = {r["replayId"]: r["replaySha256"] for r in map(json.loads, log)}
        for item in map(json.loads, sys.stdin):
            for replay in item["replays"]:
                rid = int(replay["replayId"])
                if rid in done:
                    if reference.sha256(args.cache / f"{rid}.Replay.Gbx") != done[rid]:
                        raise ValueError(f"Replay {rid} changed since last run")
                    continue
                row = check(item, replay, args)
                print(json.dumps(row, separators=(",", ":")), file=log, flush=True)
                done[rid] = row["replaySha256"]


if __name__ == "__main__":
    main()
