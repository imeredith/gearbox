"""Report findings from append-only archive_check and map_load.follow logs."""

import argparse
import json
import time
from contextlib import ExitStack
from pathlib import Path

from .archive_check import utc_timestamp
from .benchmark import signed_splits


def findings(row):
    if "replayId" not in row:
        if row["stage"] not in ("ok", "skipped"):
            yield {"kind": row["stage"], "error": row.get("error", "")}
        return

    # A baseline adapter error can be a real recovery. A regression can also
    # occur on a control that does not qualify for credit.
    if row["regression"]:
        yield {"kind": "regression"}
    elif row["qualifies"]:
        yield {"kind": "gain"}
    elif row["disposition"] == "server_time_mismatch" and row.get("candidateVerdict") != "exact":
        # The server accepted a different finish time. Keep this diagnostic
        # separate from gains at the recorded time.
        yield {"kind": "server_time_mismatch"}
    elif row["retry"] or row["disposition"] in (
        "mismatch", "incomplete", "adapter_error", "server_error", "replay_error", "identity",
    ):
        yield {"kind": row["disposition"]}

    # These are recording times. The current server may differ from them.
    if row.get("candidateVerdict") == "exact" and row["disposition"] in ("exact", "adapter_error"):
        run = row["candidate"]
        saved, actual = run.get("declaredSplits"), signed_splits(run.get("splits"))
        if not saved or actual is None:
            yield {"kind": "missing_splits"}
        elif saved != actual:
            yield {"kind": "split_difference", "saved": saved, "actual": actual}


def read_complete(stream):
    while True:
        offset = stream.tell()
        line = stream.readline()
        if not line.endswith(b"\n"):
            stream.seek(offset)
            return
        row = json.loads(line)
        for finding in findings(row):
            keys = ("mapId", "replayId", "disposition", "candidateVerdict")
            yield {**{k: row[k] for k in keys if k in row}, **finding}


def skip_history(stream):
    # An entry may already be partially written when the reader starts.
    end = stream.seek(0, 2)
    while end:
        start = max(0, end - 4096)
        stream.seek(start)
        newline = stream.read(end - start).rfind(b"\n")
        if newline >= 0:
            stream.seek(start + newline + 1)
            return
        end = start
    stream.seek(0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", type=Path, nargs="+")
    parser.add_argument("--follow-until", type=utc_timestamp)
    parser.add_argument("--new-only", action="store_true", help="Skip previously completed lines")
    args = parser.parse_args()
    if args.new_only and args.follow_until is None:
        parser.error("--new-only requires --follow-until")
    with ExitStack() as stack:
        streams = [stack.enter_context(path.open("rb")) for path in args.logs]
        if args.new_only:
            for stream in streams:
                skip_history(stream)
        while True:
            for stream in streams:
                for finding in read_complete(stream):
                    print(json.dumps({"log": stream.name, **finding}), flush=True)
            if args.follow_until is None or time.time() >= args.follow_until:
                break
            time.sleep(max(0, min(5, args.follow_until - time.time())))


if __name__ == "__main__":
    main()
