# Input tail trace

**See which controls the dedicated server plays, and what it does once a recording's inputs end.** This prints steer, gas and brake each time they change within a window of the race. After the last recorded tick the server releases everything, even if the driver still held the gas. It runs only the server, never Gearbox.

This is a diagnostic. It adds no qualifying fixes. Use `pr_summary` to count those.

## Run it

You need Linux x86-64, Bash, GNU coreutils, util-linux, Python 3.11+, a Python-enabled GDB with permission to debug a child, a hardware breakpoint and unprivileged user namespaces. Start in `tools/replay-validation/` with the dedicated server, its own Packs directory and an untouched `ID.Replay.Gbx`.

```bash
bash tools/input_tail/run.sh /path/to/server/TrackmaniaServer /path/to/server/Packs \
  /path/to/59206.Replay.Gbx 21900
python3 -B -m unittest tests.test_input_tail      # no game files needed
```

The last two arguments are optional: the first and last race time to trace, in whole milliseconds. Without them you get the whole race, which can be hundreds of lines.

- **Build pin:** the server must have SHA-256 `3b6107824feea402bd32c888e994dcd6df4a10afc8676a2647ac9560ccf0d779`. The script checks its copy and stops on any other build. Don't override it.
- **Private and offline:** the server copy runs in a network namespace that has only an unused loopback interface.
- **Read only:** GDB sets one hardware breakpoint and reads registers and memory. The server's code and data aren't changed. The replay is validated once without GDB and once with it, and the script fails if the two verdicts differ.

Results go to a new folder `.cache/input_tail/ID/`. Move or delete it before tracing the same replay again, also for another window. It holds `report.txt`, `trace.json`, both verdicts, the logs and a 30 MB server copy in `server/`. The verdicts contain account IDs, so keep them out of Git.

## Read the result

Expected for the untouched recording 59206 on map 28634, from 21900 ms:

```
map sE2IuZhOo6vbpGi06Ukw5vcTakd rejected Time 22069 NbCheckpoints 2 NbRespawns 0
race 21900 hasInput 1 mode 2 bits 0x2 steer 0.000000 gas 0 brake 1
race 22000 hasInput 1 mode 0 bits 0x0 steer 0.000000 gas 0 brake 0
91 ticks from 21900 to 22800
all zero from 22000
```

- `Time` is the server's finish. Here the brake is released at 22000 ms and the car finishes at 22069 ms, so the last 69 ms run without input. Gearbox must release it too to get the same time.
- If `all zero from` isn't earlier than `Time`, the release can't affect the result. The server keeps ticking for a while after the finish.
- `all zero in the whole window` gives no release time. Start the window earlier.
- A driver who lets go of everything before the end keeps mode 2 and isn't reported as `all zero`.
- The first line of a window shows the controls at that moment, not a change.

| Untouched recording | Map | Release | Server finish | Held until then |
|---:|---:|---:|---:|---|
| 19506 | 21206 | 18680 | 19368 | gas |
| 59206 | 28634 | 22000 | 22069 | brake |
| 3361 | 1993 | 12120 | 12124 | gas |

The server rejects all three because its finish differs from the saved time, so none can qualify as a fix.

## What the server does

The offset is hexadecimal, relative to the pinned executable. Names are inferred.

At `11eddb5` the control record for the tick is ready at `r15`: a word whose low four bits are the mode, then steer, gas and brake as floats. `r13` holds the clock and `r12+218` the race start. After the last recorded tick the record is all zero, while `hasInput` stays 1.
