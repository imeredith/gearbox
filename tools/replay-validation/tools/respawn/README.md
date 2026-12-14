# Respawn presses during the countdown

**The server ignored every respawn pressed before the race start in the replays traced here.** Replay 182736 presses respawn at −1530 ms. The dedicated server never calls its respawn function or increments its counter, and reports 13981 ms, 2 checkpoints and 0 respawns. Gearbox 32662a8 and a00b0b5 match the time and splits but count 1.

This tool shows what the Linux server does with each respawn press in one recording. It doesn't run or change Gearbox and adds no qualifying fixes.

## Run it

You need Linux x86-64, Bash, GNU coreutils, util-linux, Python 3.10+, a Python-enabled GDB with hardware breakpoints, and unprivileged user namespaces. Nothing is built. Start in `tools/replay-validation/` with the dedicated server, its own Packs directory and an untouched `ID.Replay.Gbx`.

```bash
bash tools/respawn/run.sh /path/to/server/TrackmaniaServer /path/to/server/Packs /path/to/182736.Replay.Gbx
python3 tools/respawn/check.py .cache/respawn/182736
python3 -m unittest discover -s tests -p test_respawn.py
```

The script takes about 4 seconds for 182736. The last two commands recheck a saved capture without starting the server.

- **Build:** offsets fit only the server with SHA-256 `3b6107824feea402bd32c888e994dcd6df4a10afc8676a2647ac9560ccf0d779`. The script checks its copy and stops on any other build.
- **Private and offline:** the script starts its own copy of the server with `/validatepath=run/`, in a network namespace that has only an unused loopback interface. It can't attach to a running server. Don't adapt it to one.
- **Read only:** GDB sets hardware execution breakpoints and reads memory. The script also runs the server without GDB and requires the same result.
- **Output:** `.cache/respawn/ID/` holds the trace, both results, `report.txt` and private copies of the server and replay. Keep it out of Git. The script won't overwrite it, so move or delete it before repeating, including after a failed run.

## Read the report

| Press | Meaning |
|---|---|
| `never copied to the buffer` | The press is in the recording, but the server skipped that entry during the countdown. |
| `held in the buffer, gate shut` | The press was in the player's input before the start, but the respawn check skipped it. |
| `returned 1, counted` | The respawn function ran and the counter went up by one. |
| `returned N` | The function ran without a count. |
| `not called` | The press was read in the race, but the function didn't run. |
| `after the simulation` | The server stopped before this press. |

These recordings are pinned by SHA-256. The check fails if their result or any press changes. Other recordings get the consistency checks only.

| Replay | Server result | Presses |
|---|---|---|
| 182736 | 13981 ms, 2 checkpoints, 0 respawns | −1530 ms never copied |
| 235556 | 19946 ms, 3 checkpoints, 1 respawn | 940 ms counted |
| 173867 | 37899 ms, 2 checkpoints, 1 respawn | −1520 ms held, 20530 ms counted |
| 223371 | 294956 ms, 19 checkpoints, 9 respawns | −1550 ms held, 9 counted, 24550 ms returned 2 |

## What the server does

Offsets are hexadecimal, relative to the server image. The input entries, gate value, respawn calls, return values and counts were observed. The copy rule and the jump come from the disassembly, and the trace agrees with them. Names are inferred from the stripped code.

1. `119f0f0` copies one 32-byte entry per tick into the player's input at +0x188. Until 10 ms before the start it repeats the first recorded entry. It then copies the entry for −10 ms and continues in order. The trace checks this rule on every tick. In 182736 the press is the second entry, so it's skipped.
2. `11edb77` stores a gate for each player. It opens at the race start (+0x218), 2200 ms on the server clock in these runs. While it's shut, `11eddd1` jumps past the test of respawn bits 0x1020 at `11eddda`. This is why the held presses in 173867 and 223371 do nothing.
3. After the gate opens, `11edf8f` calls the respawn function `11efed0`. If it returns 1, the counter goes up at `12126be`.

## Limits

- The trace begins after the first input copy, so it misses the first server tick. In an accepted run no count can be lost there, because the traced counts must add up to the final `NbRespawns`.
- No pinned recording presses respawn at exactly −10 ms. The gate should block it, but that case is untested.
- `NbRespawns` 4294967295 under `DeclaredResult` means the recording declares no count. Compare only `ValidatedResult`.
- A rejected run has no server count to compare. Its trace is a diagnostic only.
- This is dedicated validation. It doesn't show how the game client treats a countdown press.
