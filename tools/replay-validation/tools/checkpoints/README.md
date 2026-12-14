# Checkpoint times, server against Gearbox

**On replay 15641 only the recording differs.** The current Linux server and Gearbox a00b0b5 compute the same five times. There is no Gearbox error to fix and no qualifying gain.

| 15641, map 123 | CP1 | CP2 | CP3 | CP4 | Finish |
|---|---|---|---|---|---|
| Recording (game build 2020-11-05) | 7803 | 11234 | 17368 | 20776 | 21845 |
| Dedicated server | 7804 | 11232 | 17365 | 20774 | 21845 |
| Gearbox a00b0b5 | 7804 | 11232 | 17365 | 20774 | 21845 |

The run is accepted at 21845 ms with 5 checkpoints and 0 respawns. The body audit from the shared tools branch compared 7,697 server and Gearbox states on this run and found no difference. It skipped 222 repeated server updates at tick boundaries that have no Gearbox sample. Why the 2020 build recorded other times was not traced.

## Other recordings

The reference `server1980.jsonl` and a00b0b5 log contain 1,514 accepted runs with an equal finish, checkpoint count and respawn count. This count includes four on an earlier version of the listed map, which are excluded from PR gains. Seven have a recorded split that differs from Gearbox. The server agrees with Gearbox on every split of all seven.

| Replay | Recorded minus server, ms |
|---|---|
| 15641 | −1, 2, 3, 2, 0 |
| 1849 | 0, −3, 13, 0 |
| 59725 | 0, 0, 0, 0, −1, 0 |
| 91899 | 0, 0, 1, 0 |
| 178456 | 2, 2, 2, 3, 0 |
| 60768 | 0, 0, −2, 0 |
| 120383 | 9, 9, 8, 0, 7, 0, 0 |

In a random control of 32 other runs (12 with respawns), server, Gearbox and recording agree on every split. The remaining runs were not traced. None of this counts as a fix, since the finish already matched.

## Checkpoints reached during the countdown

On map 4691 the car starts inside CP1, so each side records CP1 in its first playback tick. Those ticks differ, so **a CP1 difference there doesn't show a physics error**. Times below are in ms relative to the race start.

| Replay | Server result | Recording CP1 | Gearbox b95a267 CP1 | Server CP1 | Later splits, Gearbox and server |
|---|---|---|---|---|---|
| 225830 | valid, 16694 | −1581 | −1581 | −181 | 9610, 16694 |
| 108005 | valid, 16416 | −1530 | −1521 | −181 | 9598, 16416 |
| 64946 | rejected, 16351 | −1550 | −1541 | −181 | 9796, 16351 |
| 79637 | non-finish | −1491 | −1491 | −181 | 9631 |

- The server starts every one of these runs at −190 ms. Its clock reads 2010 and the race start is 2200. CP1 follows 9 ms into that tick.
- Gearbox starts at the recorded input offset, or at −1500 ms when the recording has none. CP1 also follows 9 ms into that tick. Started at −190 ms as a diagnostic, it gives −181 and the same later splits on all four.
- 108005 and 64946 saved the start of the first tick, without the 9 ms. Why is not known.

Gearbox logs such a time as a wrapped u32. This tool reads it as signed, and still reports `gearboxMatchesServer` as false because −1581 and −181 are different times. No finish changes and nothing here qualifies as a fix.

Replay 17418 on map 20876 is the older pattern instead. Server and Gearbox agree on 3084, 8875, 12172, 14622, 19838 and 23718. Only the 2020-11-05 recording differs, with 14625 and 19835 for CP4 and CP5.

## Use

Needs Linux x86-64, GDB with Python, `unshare` with user namespaces, the pinned server beside its Packs, a server reference and a `tmtasengine.qualify` log of one Gearbox build. Nothing is built or downloaded. Each replay takes about three seconds.

```bash
python3 -m tools.checkpoints.compare --server .cache/server/TrackmaniaServer \
  --reference server.jsonl --candidate gearbox.jsonl --replays /path/to/originals --ids 15641
```

Every replay prints one JSON line with `serverMs`, `gearboxMs`, `recordedMs` and two verdicts.

| `gearboxMatchesServer` | `recordingMatchesServer` | Meaning |
|---|---|---|
| true | true | All agree |
| true | false | Only the recording differs |
| false | either | Gearbox differs from the current server. Find the first unequal state with the body audit |

Exit 0 means Gearbox matched the server on every replay, 1 means at least one differed, and 2 means a replay could not be compared.

## How it works

`trace.gdb` reads registers at two instructions, `11fbb0d` and `11fbb19` in the pinned executable, around the subtractions found in the 60768 trace. The server runs in a temporary copy without network access, and nothing in the process is changed. Another server build needs new offsets, so the tool refuses it.

The handler subtracts two start times. The first gives the race time. The second start can move on during a run. On 142927 it changes from 2200 to 36780 after CP3, while the first still leads to the reported finish. The tool uses the first and fails if it ever changes.

It also fails if the traced verdict differs from the reference, the number of crossings differs from the server's checkpoint count, or the last crossing isn't the reported finish. Before launching the server, the tool requires a valid result from the pinned build, matching replay identity and the same embedded map in both logs.
