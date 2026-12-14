"""Summarize an offline Gearbox before/after run as Markdown for a pull request.

    python3 -m tmtasengine.pr_summary results.jsonl baseline.jsonl candidate.jsonl

Exits 1 (after printing) if there are regressions or too few qualifying replays,
and 2 without printing if the inputs aren't comparable.
"""

import argparse
import json
import re
import sys
from pathlib import Path

from .benchmark import error_kind, regression, signed_splits, verdict

LIMIT = 60_000
COUNTS = ("timeMs", "checkpoints", "respawns")
LABELS = {
    "exact": "exact",
    "mismatch": "mismatch",
    "error": "error",
    "unsupported_vehicle": "out-of-scope vehicle",
    "identity": "wrong map or run",
    "neither_finished": "neither finished",
    "no_server_finish": "only Gearbox finished",
    "no_gearbox_finish": "only server finished",
    "incomplete": "incomplete server result",
}


def _integer(value):
    return type(value) is int and value >= 0


def _check_run(run, where):
    """Accept an error or a complete decoded result, nothing in between."""
    if not isinstance(run, dict):
        raise ValueError(f"{where}: missing data")
    if "error" in run:
        if not isinstance(run["error"], str) or not run["error"]:
            raise ValueError(f"{where}: empty error")
        return
    if not isinstance(run.get("mapUid"), str) or not _integer(run.get("declaredMs")):
        raise ValueError(f"{where}: missing map UID or declared time")
    for field in COUNTS:
        if field not in run or not (run[field] is None or _integer(run[field])):
            raise ValueError(f"{where}: missing or malformed {field}")


def _index(rows, key, name):
    found = {}
    for number, row in enumerate(rows, 1):
        rid = row.get(key) if isinstance(row, dict) else None
        if not _integer(rid):
            raise ValueError(f"{name} row {number}: missing {key}")
        if rid in found:
            raise ValueError(f"{name}: replay {rid} is repeated")
        found[rid] = row
    if not found:
        raise ValueError(f"{name}: no rows")
    return found


def _exclusion(server):
    if "error" in server:
        return "Server error"
    if server["timeMs"] is None:
        return "Server DNF"
    if server["timeMs"] != server["declaredMs"]:
        return "Server time differs from declared"
    if server["status"] != "valid":
        return "Server rejection"
    return None


def _split_change(baseline, candidate):
    matched = [
        run.get("splits") is not None and signed_splits(run["splits"]) == run.get("declaredSplits")
        for run in (baseline, candidate)
    ]
    return {
        (True, False): "splits no longer match the recording",
        (False, True): "splits now match the recording",
    }.get(tuple(matched), "splits changed")


def compare(results, baseline, candidate):
    """Check that the three logs are comparable and classify every replay."""
    results = _index(results, "replayId", "results")
    runs = {
        "baseline": _index(baseline, "id", "baseline"),
        "candidate": _index(candidate, "id", "candidate"),
    }
    for name, rows in runs.items():
        if rows.keys() != results.keys():
            ids = sorted(rows.keys() ^ results.keys())
            raise ValueError(f"{name}: {len(ids)} replay IDs differ from results: {ids[:5]}")
        if any("simSha256" in row for row in rows.values()):
            builds = {row.get("simSha256") for row in rows.values()}
            if len(builds) != 1 or not re.fullmatch(r"[0-9a-f]{64}", str(next(iter(builds)))):
                raise ValueError(f"{name}: expected one adapter SHA-256")

    # Legacy logs omitted hashes entirely. Never silently fill a gap in hashed logs.
    hashed = any(
        "replaySha256" in run or "simSha256" in run
        for rows in runs.values() for run in rows.values()
    )
    hashes, servers, report = {}, set(), []
    for rid in sorted(results):
        row = results[rid]
        if (
            not _integer(row.get("mapId"))
            or not isinstance(row.get("mapUid"), str)
            or not _integer(row.get("declaredMs"))
        ):
            raise ValueError(f"results: replay {rid} lacks map or declared time")
        digest = row.get("replaySha256")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError(f"results: replay {rid} lacks a SHA-256")
        if digest in hashes:
            raise ValueError(f"results: replays {hashes[digest]} and {rid} are the same file")
        hashes[digest] = rid
        server = row.get("server")
        _check_run(server, f"server result {rid}")
        if "error" not in server:
            if server.get("status") not in ("valid", "invalid", "unknown", "dnf"):
                raise ValueError(f"server result {rid}: missing status")
            if not re.fullmatch(r"[0-9a-f]{64}", str(server.get("serverSha256"))):
                raise ValueError(f"server result {rid}: missing server SHA-256")
            servers.add(server["serverSha256"])

        item = {"id": rid, "map": row["mapId"], "server": server}
        for name, rows in runs.items():
            run = rows[rid]
            if run.get("map") != row["mapId"]:
                raise ValueError(f"{name}: replay {rid} has a different map ID")
            if hashed and run.get("replaySha256") != digest:
                raise ValueError(f"{name}: replay {rid} has a different SHA-256")
            _check_run(run.get("data"), f"{name} {rid}")
            item[name] = run["data"]
            item[f"{name}Verdict"] = verdict({**row, "gearbox": run["data"]})
        before, after = item["baselineVerdict"], item["candidateVerdict"]

        # Error text holds paths and thread IDs, so two errors are the same result.
        item["changed"] = not (before == after == "error") and (
            any(
                item["baseline"].get(k) != item["candidate"].get(k)
                for k in (*COUNTS, "mapUid", "declaredMs")
            )
            or signed_splits(item["baseline"].get("splits"))
            != signed_splits(item["candidate"].get("splits"))
        )
        item["regression"] = regression(server, item["baseline"], item["candidate"])
        item["reason"] = _exclusion(server)
        item["outOfScope"] = "unsupported_vehicle" in (before, after) and not item["regression"]
        if item["outOfScope"]:
            item["reason"] = "Out-of-scope vehicle"
        if item["reason"] is None and "error" in item["baseline"]:
            kind = error_kind(item["baseline"]["error"])
            if kind != "adapter_error":
                item["reason"] = f"Excluded baseline error ({kind})"
        item["qualifies"] = (
            # A decoded baseline for another map or run is a harness fault, not a fix.
            before not in ("exact", "identity") and after == "exact" and item["reason"] is None
        )
        if item["reason"] is None and after != "exact":
            item["reason"] = "Candidate not exact"
        elif item["reason"] is None and not item["qualifies"]:
            item["reason"] = "Already exact" if before == "exact" else "Baseline map or run differs"
            # The server reports no splits, so this is a diagnostic and not a regression.
            if before == "exact" and item["changed"]:
                item["reason"] += f", {_split_change(item['baseline'], item['candidate'])}"
        report.append(item)
    if len(servers) != 1:
        raise ValueError(f"results: expected one server build, found {len(servers)}")
    return report


def _run(run):
    if "error" in run:
        return "error"
    time = "DNF" if run["timeMs"] is None else run["timeMs"]
    cp, respawns = ("?" if run[k] is None else run[k] for k in ("checkpoints", "respawns"))
    return f"{time} / {cp} / {respawns}"


def _table(items, reason=False):
    head = ["Replay", "Map", "Declared", "Server", "Before", "After"]
    if reason:
        head += ["Verdict", "Why not counted"]
    lines = ["| " + " | ".join(head) + " |", "|" + " ---: |" * 3 + " --- |" * (len(head) - 3)]
    for item in items:
        declared = item["server"].get("declaredMs", "?")
        cells = [item["id"], item["map"], declared]
        cells += [_run(item[k]) for k in ("server", "baseline", "candidate")]
        if reason:
            before, after = (LABELS[item[f"{k}Verdict"]] for k in ("baseline", "candidate"))
            cells += [f"{before} → {after}", item["reason"]]
        lines.append("| " + " | ".join(map(str, cells)) + " |")
    return lines


def render(report, base=None, head=None):
    excluded = [r["id"] for r in report if r["outOfScope"]]
    server = next(r["server"]["serverSha256"] for r in report if "error" not in r["server"])
    report = [r for r in report if not r["outOfScope"]]
    fixed = [r for r in report if r["qualifies"]]
    lost = [r for r in report if r["regression"]]
    other = [r for r in report if r["changed"] and not r["qualifies"] and not r["regression"]]
    exact = [sum(r[f"{k}Verdict"] == "exact" for r in report) for k in ("baseline", "candidate")]
    fixed_maps = len({r["map"] for r in fixed})
    out = ["## Replay validation", ""]
    if base and head:
        out += [f"Gearbox `{base}` → `{head}`, dedicated server SHA-256 `{server[:12]}`.", ""]
    else:
        out += [f"Dedicated server SHA-256 `{server[:12]}`.", ""]
    out += [
        f"- Replays tested: {len(report)} on {len({r['map'] for r in report})} maps",
        f"- Fixed: **{len(fixed)}** on {fixed_maps} {'map' if fixed_maps == 1 else 'maps'}",
        f"- Regressions: **{len(lost)}**"
        + (f" ({', '.join(str(r['id']) for r in lost)})" if lost else ""),
        f"- Exact matches with the server: {exact[0]} → {exact[1]}",
        "",
        "Results are finish time in ms / checkpoints / respawns. A match needs all three equal.",
        "Fixed replays did not match before, match now, and are valid on the server at exactly",
        "the time declared in the replay. Replay and map IDs are from TMX.",
        "",
        "### Fixed replays",
        "",
        *(_table(fixed) if fixed else ["None."]),
        "",
    ]
    if excluded:
        out += ["Out-of-scope vehicle replay IDs excluded from comparison", "", ", ".join(map(str, excluded)), ""]
    if lost:
        out += ["### Regressions", "", *_table(lost, reason=True), ""]
    out += [
        f"### Other changed results, not counted ({len(other)})",
        "",
        *(_table(other, reason=True) if other else ["None."]),
        "",
        "<details>",
        f"<summary>All {len(report)} replay IDs tested, including controls</summary>",
        "",
        ", ".join(str(r["id"]) for r in report),
        "",
        "</details>",
        "",
    ]
    text = "\n".join(out)
    if len(text.encode()) >= LIMIT:
        raise ValueError(f"Markdown is {len(text.encode())} bytes, limit {LIMIT}")
    return text


def _load(path):
    with path.open() as stream:
        return [json.loads(line) for line in stream]


def _commit(value):
    if not re.fullmatch(r"[0-9a-f]{7,40}", value):
        raise argparse.ArgumentTypeError("expected a commit hash")
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description="Summarize a Gearbox before/after run.")
    parser.add_argument("results", type=Path, help="benchmark results with server data")
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--base", type=_commit, help="baseline Gearbox commit")
    parser.add_argument("--head", type=_commit, help="candidate Gearbox commit")
    parser.add_argument("--minimum", type=int, default=1, help="qualifying replays (default 1)")
    args = parser.parse_args(argv)
    if bool(args.base) != bool(args.head):
        parser.error("Supply --base and --head together")
    try:
        report = compare(*map(_load, (args.results, args.baseline, args.candidate)))
        text = render(report, args.base, args.head)
    except (OSError, ValueError) as exc:
        print(f"pr_summary: {exc}", file=sys.stderr)
        return 2
    print(text, end="")
    fixed = sum(r["qualifies"] for r in report)
    lost = sum(r["regression"] for r in report)
    if fixed < args.minimum or lost:
        print(
            f"pr_summary: {fixed} of {args.minimum} qualifying, {lost} regressions", file=sys.stderr
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
