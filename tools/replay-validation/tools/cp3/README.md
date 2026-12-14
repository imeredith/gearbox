# Replay 60768 on map 27001

**The current Linux server computes 11,108 ms for CP3.** Both run-relative subtractions were observed in the debugger. Gearbox a00b0b5 agrees. The original records 11,106 ms (GameBuild 2021-10-28). This trace cannot explain the older recording. No qualifying fix.

The server queued 8608, 11068, 13308 and 19938 ms. Subtracting the observed 2200 ms start gives 6408, 8868, 11108 and 17738 ms. ValidatedResult reports 17738 ms, four checkpoints and zero respawns. Map UID is `G43YTbznlipxcwYMmHE9Iohfve5`.

## Crossing path

Hex offsets are relative to the stripped server image. Addresses, branch operands and results are observed. Descriptive names and field meanings are inferred from disassembly and Gearbox's `packages/engine/src/vehicle/contacts.rs` (trigger_time), `race/trigger.rs`, `dyna/bodies.rs` and `dyna/solver/contacts.rs`.

1. The substep call at `a54275` enters `a54d50` (contact processing). The CP3 invocation returns to `a5427a`. The layer byte at item +0x11 is 1. It clears the bit test against 0x250004 and takes the equality branch at `a555d3` to `a55729`. The list at +0x40 exists. Flags at +0x20 are 2, so `a5573b` selects contact timing, skipping the plain tick load (13300).
2. `a55763` calls `936250` (contact time). Mode at RDI +0x7a3c is zero, taking `93629d` for inline point velocity. The alternate call to `93a560` is skipped. The contact vectors at +0x10 and +0x28 appear to be penetration and world point. The code combines them with body motion and the other item's basis. Gearbox models the quotient as negative dot product of local velocity and penetration divided by squared local speed plus approximately 1e-5.
3. At `9364b7`, 9.584531784 / 9588.41015625 gives 0.000999595504 s. SIMD comparisons and masks select the lower bound 0.0010000000475 s. At `9364ed` the float32 subtraction from 0.0024999997113 s leaves just under 1.5 ms. Conversion to double, multiplication by 1e9 and truncation add **1,499,999 ns** to 13,307,500,000 ns. The integer division by one million returns **13308** in EAX, one nanosecond short of 13309 ms.
4. `a55768` stores EAX at contact +0x4c, then the 88-byte record is copied. `cbc616` stores 13308 in the merged entry. The duplicate comparison at `cbc716` sees 13308 twice and the unsigned minimum retains it. The previous trigger 9 differs from 3 at `120b226`, so execution reaches the normal queue at `120b101`. `120b133` writes the timestamp at event +0x28.
5. `120ac90` calls `11fb950` with 13308 on the stack. At `11fbb0d` and `11fbb15` both start fields are 2200. ECX and R12D at `11fbb19` both contain **11108**.

## Independent Gearbox check

The isolated a00b0b5 build logged the same numerator, denominator, substep duration and clamped time in closest_time_ms. Its epoch is 60000 ms and input t0 is −1550 ms (session.rs), so its start is 61550 ms. The matching contact goes from 72,657,500,000 to 72,658,999,999 ns. Both clocks therefore yield **11,108,999,999 ns** relative to start before whole-millisecond truncation. This checks the crossing arithmetic only. No full body comparison was needed.

## Reproduction

Run from a private server copy with Packs and only the original in UserData/Replays/run. Set `trace` to the absolute path of this folder's window.gdb. The script uses hardware execution breakpoints and reads memory without changing game state.

```sh
sha256sum -c <<'HASH'
3b6107824feea402bd32c888e994dcd6df4a10afc8676a2647ac9560ccf0d779  TrackmaniaServer
4556ed65b21c94c72f3080ceecc070324928cbbf39d0bea3fe3e91478ecb0114  UserData/Replays/run/60768.Replay.Gbx
HASH
DEBUGINFOD_URLS='' nice gdb -nx -batch -x "$trace" --args ./TrackmaniaServer /validatepath=run/
```
