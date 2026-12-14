# Offline body audit

Run from `tools/replay-validation` on Linux x86-64. Install Python 3.10+,
GDB with Python and local debugging permission, flock, Rust 1.99 and the
cached Cargo dependencies. Use a trusted clean combined Gearbox checkout
with validation playback, installed game Packs, and the Linux dedicated
server with its sibling Packs directory. The GDB offsets only apply to
the exact executable SHA-256 pinned in `audit.py`. Never override the pin.

Supply a trusted server JSONL and matching candidate JSONL from
`tmtasengine.qualify` for the same IDs. Keep the **actual uninstrumented
adapter binary** used for that candidate log. Use original TMX recordings
named `<id>.Replay.Gbx` in a local directory. Only official Stadium, Snow,
Rally and Desert cars including switches are in scope. Hashes verify identity
against your supplied logs. They cannot establish original TMX provenance.

Set the path variables below to your local files and directories. Use a
fresh private work directory outside the checkouts. The last build argument
defaults to the enclosing Gearbox root. Point it at a different clean
checkout to audit that checkout's committed HEAD.

```bash
python3 -B -m unittest discover -s tests -p test_body_audit.py
WORK=$(mktemp -d)
BUILD=$(nice bash tools/body_audit/build.sh "$WORK" "${GEARBOX:-../..}") || exit 1

# Optional when starting from a small server log and a local adapter
nice python3 -B -m tmtasengine.qualify --reference "$REFERENCE" \
    --replays "$REPLAYS" --packs "$PACKS" --sim "$ADAPTER" \
    --output "$WORK/candidate.jsonl"
CANDIDATE=$WORK/candidate.jsonl

nice python3 -B -m tools.body_audit.audit --build "$BUILD" \
    --server "$SERVER" --packs "$PACKS" --adapter "$ADAPTER" \
    --replays "$REPLAYS" --reference "$REFERENCE" --candidate "$CANDIDATE" \
    --ids "$REPLAY_ID"
```

For existing logs skip the optional command and set CANDIDATE to that
file. Pass multiple IDs after `--ids`, or explicitly select all eligible
rows with `--all`. A requested ineligible ID fails. The build instruments
only a fresh Git archive and saves a standalone probe. Keep BUILD for
resume. WORK/target can be discarded after builds finish.

Both logs must agree on map IDs and recording hashes. The audit checks
adapter and server hashes, single ghost and input stream, embedded map UID,
valid server finish at saved time, checkpoint and respawn counts, and exact
instrumented adapter output. The server revalidates a temporary copy.
There is no baseline comparison or fix credit. Shared DNFs, altered times
and synthetic recordings cannot establish a qualifying fix.

## Reading the checkpoints

Each completed replay, including a divergence, produces one atomic JSON
file in the printed directory. A failed capture leaves no checkpoint.
Resume checks recording identity again. Log, probe, server, script and pack
metadata changes select a different directory. Pack metadata tracks paths,
sizes and modification times. Use unchanged installations for comparisons.

The two read-only server observations are specific to the pinned executable.
The probe samples the same post-kinematic point. Each body is 22 little-endian
float words in rotation, position, quaternion, velocity and angular velocity
order. Body SHA-256 covers ordered `<qI` time in ns and body count followed
by all body bytes. Car SHA-256 uses the same time, the unique Gearbox vehicle
slot and the 88 bytes at that slot on each side. Car attribution assumes
corresponding body ordering. The full array comparison is independent of
that attribution when layouts agree.

- Start at 20 ms after the clamped countdown. End with the tick starting
  at `endMs - 10`, including all its substeps. Report prelude and tail counts
  separately. The traces do not cover every internal vehicle field.
- Preserve call order within each 10 ms tick. For two server calls at the
  tick boundary versus one Gearbox call, pair the first and count the
  extra world update in `extraServer`. Gearbox can reuse the last sample
  in `Session::dyna_step`. Other timing differences skip that tick and
  resume at the next shared tick. Layout differences skip the affected call.
- `complete` means capture finished. `fullCoverage` is false for any
  skipped tick, layout mismatch, extra server update or car gap.
  Check `coverage`, `timing`, `layout`, `different` and `carDifferent` together.
  Matching hashes alone say nothing about skipped calls. The first differing
  word is recorded in byte order with zero-based slot, word and call index.
  Respawn runs have their own phase. When the vehicle is absent, only the
  body array contributes and `noCarNs` records inclusive sample ranges.
- This audit measures state agreement. It awards no new fixes.

## Explaining body-count gaps

`gaps.py` explains layout gaps in one replay. It recaptures the replay
because the audit keeps no raw traces. It uses the same gates, probe and
pinned server, and writes no checkpoint. The output keeps the strict result
unchanged under `strict`. Explained calls still count in `layout`, and
coverage stays `unmatched`.

```bash
nice python3 -B -m tools.body_audit.gaps --build "$BUILD" \
    --server "$SERVER" --packs "$PACKS" --adapter "$ADAPTER" \
    --replays "$REPLAYS" --reference "$REFERENCE" --candidate "$CANDIDATE" \
    --id "$REPLAY_ID"
```

During a car switch the server keeps the outgoing car's body for one tick
and appends the incoming one. Gearbox reuses the body. `retainedOutgoingCar`
requires all of the following in one tick, bit for bit:

- Every server call has one more body than its paired Gearbox call, and the
  car is Gearbox's last body.
- Shared bodies match, and the last server body matches Gearbox's car.
- The server body before it stays frozen at the car's last state from the
  previous tick and differs from the incoming car.
- Both neighbouring ticks match completely, and the incoming car's last
  state opens the next tick.

Any other gap is `unexplained`, with the failed checks listed in `failed`.
`activeCar` and `shared` are state differences to investigate. `layout`
means the body order has not been verified for this rule. `extraServer`
counts calls in that tick with no Gearbox sample. Only their cars are checked.
The traces do not name car models, so confirm a new switch pattern in the
engines before relying on this label.
