# Turnstile contact on replay 233624

**The first unequal solver field is row 3 bias at 92,920 ms.** The first unequal car write is linear velocity X on pass 1, row 3. At the first shared sample at 92,930 ms, all six velocity components differ on a00b0b5. The candidate (`a00b0b5` plus `111ba39`) agrees with the dedicated server throughout these probes.

Untouched 233624 on map 218442 (`pZaoIjFJvYXWLLUb86EZqMuX4E8`), declared 239014 ms. The validator rejected it at 45/117 checkpoints. Baseline finished in 239014 ms with 117, candidate DNF at 45. **Excluded diagnostic, zero qualifying fixes.**

## Executed gameplay path

Offsets are hexadecimal relative to the mapped Linux executable. Calls, return PCs, data and branch destinations were observed. Names and field meanings are inferred from instructions and Gearbox. Indices start at zero.

1. At `93c921` RAX was 92920000000 ns. After `93cafb`, car slot 13 of 14 matched both builds in all 22 words. At `a55846 → 93a740` (vehicle contacts → `Dyna::contact_impulses`, return `a5584b`), R8D was 5 and car velocity was (−17.583277, −0.13527218, 22.916592).
2. Inputs 0–3 took the zero-other path at `93ac60`. Input 4 had flag 2 and handle 0, passing the nonzero and non-FFFFFFFF checks. `93ac09 → 9349a0` (like `Body::velocity_at`) took slot 0's handle and point (655.35376, 10.355658, 1301.99976). The helper read a local center at model +0x40 and returned point velocity through the output buffer at `93ac0e`.
3. `93acbb` jumps to `93ab47` if relative normal speed vn > 0. Single-stepping showed input 1 skipped (+0.027016684), the other four falling through to `93acc1`, including the turnstile. For normal (0.9443672, 2.03538e−7, 0.32889307), bias = vn × weight − dot(other, normal). Weight was zero. Of four 40-byte rows at RDX, only row 3 +0x1c differed before solving. Mass factor was 0.5441156 in all three.
4. `93acf0, 93ad18, 93ad40, 93ad68 → 93ae50` (`solve_contacts`) each took four rows. At `93af91` the first three X stores left −17.583277 unchanged. The fourth applied the turnstile impulse. The fourth pass output remained at return `93ae4e`.

| Observed quantity | a00b0b5 | Server and candidate |
|---|---|---|
| Local center | (0, 0, 0) | (0.79649997, 2, 0.001684189) |
| Other velocity | (1.3485892, 0, 1.0579989) | (1.3542408, 0, 1.4159693) |
| vn | −10.766499 | −10.889570 |
| Bias | −1.6215318 | −1.7446029 |
| First pass X | −12.055004 | −11.991764 |
| Final linear | (−12.024519, 0.14790133, 24.852531) | (−11.961007, 0.15081868, 24.87465) |
| Final angular | (−0.09743233, 3.6514037, 0.13818805) | (−0.09957948, 3.6937125, 0.14101529) |

The second server sample at 92,920 already carries the output. Gearbox reuses the current sample in `tick.rs`. Compare the first occurrence at each time using the 88-byte car state. The next shared sample first differs at car word 16 (+0x40), server `c13f6049` versus baseline `c140646e`. Candidate matched all 22 car words at both boundaries, all rows and all 24 velocity values at pass exits as f32.

Gearbox's `world/src/bodies/decode.rs` now limits visual material cloning to client playback. The preserved center changes the lever arm in `v + ω × (point − world center)`. This explains the measured change. Server model construction, source names and later trajectory agreement were outside the trace.

## Repeat locally

Use this only for offline gameplay replay debugging. Start in `tools/replay-validation/` in a full Gearbox clone containing `a00b0b52d2f1d6790a483b2841b6ebf37091cd14`. The script takes the Git root from `../..`. It needs Linux x86-64 with glibc, Bash, GNU coreutils and sed, Git, Python 3.10+, Python-enabled GDB with hardware breakpoints and permission to debug a child, Rustup with Rust 1.99 and cached Cargo dependencies. Both release builds run offline with a single job.

Supply four local paths. Use the Linux dedicated server executable and its Packs directory, the separate game Packs directory used by Gearbox, and the untouched replay. The SHA-256 pins in `run.sh` identify the exact server and recording. A different executable invalidates the offsets. The script checks both copies before starting GDB and runs the local validator only with `/validatepath=run/`.

```bash
bash tools/turnstile/run.sh /path/to/server/TrackmaniaServer \
  /path/to/server/Packs /path/to/game/Packs /path/to/233624.Replay.Gbx
python3 tools/turnstile/compare.py .cache/turnstile
python3 -m unittest discover -s tests -p test_turnstile.py
```

Start with no `.cache/turnstile` directory. Move a prior run aside before repeating. Keep this directory private. It contains the server and replay copies, a link to server Packs, a disposable clone, the shared Cargo target, both simulator binaries, results and logs. No changes are applied to the source checkout. The last two commands recheck a capture without running the server. The integration test skips when no local result exists.

The private clone starts at the pinned base. Both builds use the same unstaged `probe.patch` and the sibling simulator with embedded-map validation. Only the second build stages `obstacles.patch`, the changes from `111ba39a8c57bd83a06c0ef169f27e8e4b4748c4`. The index must produce tree `f89c78e4f8df23b87f7a3b444bbe8dbe564e8281`. No separate candidate ref is needed. To undo that patch in the disposable clone, run

```bash
git -C .cache/turnstile/sim apply --index -R "$PWD/tools/turnstile/obstacles.patch"
```

Read `comparison.txt` for the first unequal values. The checker verifies call returns, argument counts, contact selection and order, row writes, pass exits and the rejection verdict. It compares f32 bits and checks SHA-256 of the three full text traces to catch changes even in unmatched samples. Formatting changes can therefore fail the check. GDB timestamps are milliseconds and Rust timestamps are nanoseconds. A successful comparison reproduces this rejected run and contributes zero qualifying fixes.
