"""Inventory original replay files offline and extend a pinned server reference.

Hashes the supplied originals, matches them with their TMX listing and reuses
trusted server results for identical bytes. Never starts the server, Gearbox
or a download.
"""

import argparse
import hashlib
import json
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from . import pr_summary
from .archive_check import UID, read_time, sanitized
from .benchmark import error_kind
from .reference import sha256

SHA = re.compile(r"[0-9a-f]{64}")
REPLAY = re.compile(r"([1-9][0-9]*)\.Replay\.Gbx", re.IGNORECASE)
TERMINAL = {"server_error", "replay_error"}  # Never worth another server run.
CARS = {"carsport", "carsnow", "carrally", "cardesert"}


def dump(row):
    return json.dumps(row, separators=(",", ":")) + "\n"


def read_rows(path, *, live=False):
    """Decode a JSONL file once, with the digest of exactly the bytes used."""
    data = path.read_bytes()
    if live:
        data = data[: data.rfind(b"\n") + 1]  # A writer may still be appending.
    rows = []
    for number, line in enumerate(data.splitlines(), 1):
        try:
            row = json.loads(line)
        except ValueError as exc:
            raise ValueError(f"{path}:{number}: invalid JSON") from exc
        if not isinstance(row, dict):
            raise ValueError(f"{path}:{number}: expected an object")
        rows.append(row)
    return rows, hashlib.sha256(data).hexdigest()


def claim(mid, uid, ms):
    """The TMX identity (map ID, map UID, time) given by a listing, or None."""
    if any(type(n) is not int or n <= 0 for n in (mid, ms)):
        return None
    return (mid, uid, ms) if isinstance(uid, str) and UID.fullmatch(uid) else None


def header(data):
    """Map UID, saved time and car from the replay's plain-text header."""
    head = data[:65536].partition(b"</header>")[0]

    def attr(pattern):
        match = re.search(pattern, head)
        return match[1].decode(errors="replace") if match else None

    ms = attr(rb'<times best="(\d+)"')
    return (
        attr(rb'<map uid="([^"]+)"'),
        int(ms) if ms else None,
        attr(rb'<playermodel id="([^"]*)"'),
    )


def server_result(row, digest):
    """Reduce a logged server run to a verdict, an error kind or None.

    An error without an executable hash can't be tied to this build.
    """
    data = row.get("server")
    if not isinstance(data, dict):
        return None
    hashes = {r["serverSha256"] for r in (row, data) if "serverSha256" in r}
    if hashes - {digest}:
        return None
    if "error" in data:
        error = str(data["error"])
        kind = error if error in TERMINAL else error_kind(error, server=True)
        if kind not in TERMINAL:
            return None
        return {"error": kind if hashes else f"unattributed_{kind}"}
    if not hashes:
        return None
    try:
        return {**sanitized(data, True), "serverSha256": digest}
    except (KeyError, TypeError, ValueError):
        return None


class Inventory:
    def __init__(self, server):
        self.server = server
        self.inputs = []
        self.claims = defaultdict(set)  # replay ID: TMX identities
        self.files = defaultdict(dict)  # SHA-256: {replay ID: path}
        self.found = defaultdict(set)  # SHA-256: input labels
        self.headers = {}
        self.missing = []
        self.reference = {}  # SHA-256: pinned row
        self.verdicts = defaultdict(list)  # SHA-256: distinct server results
        self.known = None  # SHA-256s in earlier manifests, when supplied

    def add_input(self, kind, **details):
        label = f"{kind}-{1 + sum(i['kind'] == kind for i in self.inputs)}"
        self.inputs.append({"input": label, "kind": kind, **details})
        return label

    def add_file(self, label, rid, path):
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            self.missing.append({"input": label, "replayId": rid})
            return
        if not data.startswith(b"GBX"):
            raise ValueError(f"Invalid replay: {path}")
        sha = hashlib.sha256(data).hexdigest()
        self.files[sha].setdefault(rid, path.resolve())
        self.found[sha].add(label)
        self.headers[sha] = header(data)

    def add_claim(self, rid, identity):
        if identity:
            self.claims[rid].add(identity)

    def add_reference(self, path):
        rows, digest = read_rows(path)
        self.add_input("reference", sha256=digest, rows=len(rows))
        ids = {row["replayId"]: sha for sha, row in self.reference.items()}
        for row in rows:
            rid, sha = row.get("replayId"), row.get("replaySha256")
            identity = claim(row.get("mapId"), row.get("mapUid"), row.get("declaredMs"))
            result = server_result(row, self.server)
            if type(rid) is not int or rid <= 0 or not identity or not SHA.fullmatch(str(sha)):
                raise ValueError(f"{path}: malformed identity for replay {rid}")
            if not result:
                raise ValueError(f"{path}: replay {rid} lacks a result from the pinned server")
            old = self.reference.get(sha)
            if ids.setdefault(rid, sha) != sha or (
                old and (old["replayId"], *self.identity(old)) != (rid, *identity)
            ):
                raise ValueError(f"{path}: replay {rid} conflicts with another reference row")
            self.reference.setdefault(sha, row)
            self.add_claim(rid, identity)
            if old and ("error" in result) != ("error" in old["server"]) or any(
                "error" not in r and r != result for r in self.verdicts[sha]
            ):
                raise ValueError(f"{path}: replay {rid} conflicts with another reference result")
            self.add_result(sha, result)

    @staticmethod
    def identity(row):
        return row["mapId"], row["mapUid"], row["declaredMs"]

    def add_result(self, sha, result):
        if result not in self.verdicts[sha]:
            self.verdicts[sha].append(result)

    def add_archive(self, root):
        database = (root / "archive.sqlite3").resolve()
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            maps = db.execute("""
                SELECT map_id, uid, replay_ids FROM maps
                WHERE downloaded = 1 AND replay_count > 0 ORDER BY map_id
            """).fetchall()
        rows = [(mid, uid, rid) for mid, uid, ids in maps for rid in json.loads(ids)]
        label = self.add_input("archive", maps=len(maps), replays=len(rows))
        for mid, uid, rid in rows:
            if type(rid) is not int or rid <= 0:
                raise ValueError("Invalid archive replay ID")
            self.add_file(label, rid, root / f"files/{rid}.Replay.Gbx")
            try:
                ms = read_time(root / "files", mid, rid, uid)
            except (OSError, ValueError, TypeError, AttributeError, KeyError):
                continue
            self.add_claim(rid, claim(mid, uid, ms))

    def add_sample(self, manifest, files):
        rows, digest = read_rows(manifest)
        replays = [(row, replay) for row in rows for replay in row["replays"]]
        label = self.add_input("sample", sha256=digest, maps=len(rows), replays=len(replays))
        for row, replay in replays:
            rid = replay["replayId"]
            identity = claim(row["mapId"], row["mapUid"], replay["declaredMs"])
            if type(rid) is not int or rid <= 0 or not identity:
                raise ValueError(f"{manifest}: malformed replay {rid}")
            self.add_file(label, rid, files / f"{rid}.Replay.Gbx")
            self.add_claim(rid, identity)

    def add_originals(self, path):
        """Add one replay, or a folder with any TMX listings cached beside its replays."""
        folder = path.is_dir()
        paths = sorted(path.iterdir()) if folder else [path]
        replays = [(int(m[1]), p) for p in paths if (m := REPLAY.fullmatch(p.name))]
        if not replays:
            raise ValueError(f"Expected ID.Replay.Gbx: {path}")
        label = self.add_input("originals", replays=len(replays))
        for rid, replay in replays:
            self.add_file(label, rid, replay)
        uids, times = defaultdict(set), []
        for file in paths if folder else []:
            if file.suffix != ".json":
                continue
            try:
                page = json.loads(file.read_bytes())
            except ValueError:
                continue
            rows = page.get("Results") if isinstance(page, dict) else None
            match = re.fullmatch(r"(?:records-)?(\d+)(?:&after=\d+)?\.json", file.name)
            for row in rows if isinstance(rows, list) else []:
                if row.get("MapUid"):
                    uids[row.get("MapId")].add(row["MapUid"])
                elif match and row.get("HasFile") is True:
                    times.append((int(match[1]), row.get("ReplayId"), row.get("ReplayTime")))
        for mid, rid, ms in times:
            for uid in uids[mid]:
                self.add_claim(rid, claim(mid, uid, ms))

    def add_results(self, path):
        rows, digest = read_rows(path, live=True)
        used = 0
        for row in rows:
            sha = row.get("replaySha256")
            if isinstance(sha, str) and (result := server_result(row, self.server)):
                self.add_result(sha, result)
                used += 1
        self.add_input("results", sha256=digest, rows=len(rows), used=used)

    def add_known(self, path):
        """Note the files of an earlier manifest, so later ones can be listed as new."""
        rows, digest = read_rows(path)
        shas = {row.get("replaySha256") for row in rows}
        if not all(isinstance(sha, str) and SHA.fullmatch(sha) for sha in shas):
            raise ValueError(f"{path}: expected a replaySha256 on every row")
        self.known = (self.known or set()) | shas
        self.add_input("known", sha256=digest, rows=len(rows))

    def classify(self, sha, shas):
        """Describe one file. Any issue keeps an unpinned file out of both lists."""
        ids = self.files[sha]
        pinned = self.reference.get(sha)
        claims = {self.identity(pinned)} if pinned else {c for rid in ids for c in self.claims[rid]}
        uid, saved, car = self.headers[sha]
        row = {
            "replayId": min([r for r in ids if self.claims[r]] or ids), "replaySha256": sha,
            **(pinned or {}), "headerUid": uid, "headerMs": saved, "car": car,
        }
        issues = []
        if not claims:
            issues.append("unlisted")
        elif len(claims) > 1:
            issues.append("conflicting_listing")
        else:
            row["mapId"], row["mapUid"], row["declaredMs"] = next(iter(claims))
            if uid != row["mapUid"]:
                issues.append("map_uid")
            if saved != row["declaredMs"]:
                issues.append("saved_time")
        if any(len(shas[rid]) > 1 for rid in ids):
            issues.append("conflicting_files")
        if car and car.lower() not in CARS:
            issues.append("vehicle")

        errors = {r["error"] for r in self.verdicts[sha] if "error" in r}
        results = [r for r in self.verdicts[sha] if "error" not in r]
        if errors & TERMINAL:
            issues += sorted(errors & TERMINAL)  # Never retried, whatever another log says.
        elif not results:
            issues += sorted(errors)
        if len(results) > 1:
            issues.append("conflicting_verdicts")
        elif results:
            row["server"] = results[0]
            if len(claims) == 1 and any(
                results[0][k] != row[k] for k in ("mapUid", "declaredMs")
            ):
                issues.append("server_identity")
        row["disposition"] = (
            "reference" if pinned else "excluded" if issues
            else "added" if results else "unresolved"
        )
        row["issues"] = issues
        return row

    def build(self):
        shas = defaultdict(set)
        for sha, row in self.reference.items():
            shas[row["replayId"]].add(sha)
            if row["replayId"] not in self.files[sha]:
                raise ValueError(f"Missing original matching reference replay {row['replayId']}")
        for sha, ids in self.files.items():
            for rid in ids:
                shas[rid].add(sha)

        rows = []
        for sha in self.files:
            row = self.classify(sha, shas)
            aliases = sorted(self.files[sha].keys() - {row["replayId"]})
            if aliases:
                row["aliases"] = aliases
            row["inputs"] = sorted(self.found[sha])
            rows.append(row)
        rows.sort(key=lambda r: (r["replayId"], r["replaySha256"]))

        keys = ("replayId", "mapId", "mapUid", "declaredMs", "replaySha256", "server")
        union = [*self.reference.values()]
        union += [{k: r[k] for k in keys} for r in rows if r["disposition"] == "added"]
        if union:  # The schema and uniqueness rules of the before/after comparison.
            probe = [{"id": r["replayId"], "map": r["mapId"], "data": {"error": "-"}} for r in union]
            pr_summary.compare(union, probe, probe)
        manifest = {}
        for r in rows:
            if r["disposition"] == "unresolved":
                item = manifest.setdefault(
                    (r["mapId"], r["mapUid"]),
                    {"mapId": r["mapId"], "mapUid": r["mapUid"], "replays": []},
                )
                item["replays"].append({k: r[k] for k in ("replayId", "declaredMs")})
        return rows, union, list(manifest.values())


def outcome(row):
    """Separate identity issues and changed times from results at the saved time."""
    if row["issues"]:
        return "excluded"
    if "server" not in row:
        return "unresolved"
    server = row["server"]
    changed = server["status"] == "valid" and server["timeMs"] != row["declaredMs"]
    return "changed_time" if changed else server["status"]


def write(inventory, output):
    rows, union, manifest = inventory.build()
    contents = {"inventory": rows, "reference": union, "unresolved": manifest}
    new = None
    if inventory.known is not None:
        new = [{**r, "outcome": outcome(r)} for r in rows
               if r["replaySha256"] not in inventory.known]
        contents["new"] = new
        for name in ("valid", "unresolved"):
            contents[f"new-{name}"] = [r for r in new if r["outcome"] == name]
    summary = {
        "serverSha256": inventory.server,
        "inputs": inventory.inputs,
        "missing": inventory.missing,
        "files": len(rows),
        "dispositions": Counter(r["disposition"] for r in rows),
        "issues": Counter(issue for r in rows for issue in r["issues"]),
        "addedStatuses": Counter(
            r["server"]["status"] for r in rows if r["disposition"] == "added"
        ),
        "outputs": {},
    }
    if new is not None:
        summary["newOutcomes"] = Counter(r["outcome"] for r in new)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "inventory"
        (stage / "replays").mkdir(parents=True)
        for row in rows:
            if row["disposition"] != "excluded":
                rid = row["replayId"]
                target = inventory.files[row["replaySha256"]][rid]
                (stage / f"replays/{rid}.Replay.Gbx").symlink_to(target)
        for name, lines in contents.items():
            data = "".join(map(dump, lines)).encode()
            (stage / f"{name}.jsonl").write_bytes(data)
            summary["outputs"][f"{name}.jsonl"] = {
                "rows": len(lines), "sha256": hashlib.sha256(data).hexdigest(),
            }
        (stage / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        stage.rename(output)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    many = dict(action="append", default=[], type=Path)
    parser.add_argument("--server", type=Path, help="dedicated server to hash, never started")
    parser.add_argument("--server-sha256", metavar="SHA256", help="expected server digest")
    parser.add_argument("--reference", **many, metavar="JSONL", help="pinned server results")
    parser.add_argument("--archive", **many, metavar="DIR", help="tmtasengine.archive data")
    parser.add_argument("--sample", action="append", default=[], nargs=2, type=Path,
                        metavar=("JSONL", "DIR"), help="sample manifest and its replay folder")
    parser.add_argument("--originals", **many, metavar="PATH",
                        help="untouched ID.Replay.Gbx file or folder")
    parser.add_argument("--results", **many, metavar="JSONL",
                        help="benchmark or archive_check log from the same server and packs")
    parser.add_argument("--known", **many, metavar="JSONL",
                        help="earlier manifest with replaySha256, to list files beyond it as new")
    parser.add_argument("--output", type=Path, required=True, metavar="DIR", help="new folder")
    args = parser.parse_args(argv)
    digest = args.server_sha256
    if digest is None and args.server is None:
        parser.error("Supply --server, --server-sha256 or both")
    if digest is not None and not SHA.fullmatch(digest):
        parser.error("--server-sha256 must be 64 lowercase hex digits")
    if not (args.archive or args.sample or args.originals):
        parser.error("Supply replay files with --archive, --sample or --originals")
    try:
        output = args.output.resolve()
        folders = [*args.archive, *(files for _, files in args.sample), *args.originals]
        if output.exists() or any(output.is_relative_to(p.resolve()) for p in folders):
            raise ValueError("Choose a new output folder outside the replay folders")
        if args.server:
            actual = sha256(args.server)
            if digest not in (None, actual):
                raise ValueError(f"Expected server {digest}, got {actual}")
            digest = actual
        inventory = Inventory(digest)
        for path in args.reference:
            inventory.add_reference(path)
        for path in args.archive:
            inventory.add_archive(path)
        for manifest, files in args.sample:
            inventory.add_sample(manifest, files)
        for path in args.originals:
            inventory.add_originals(path)
        for path in args.results:
            inventory.add_results(path)
        for path in args.known:
            inventory.add_known(path)
        summary = write(inventory, output)
    except (OSError, KeyError, TypeError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"Inventory failed: {exc}\n")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
