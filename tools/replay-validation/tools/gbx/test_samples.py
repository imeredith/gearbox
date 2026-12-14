"""Check Road #1 observations against the underlying records in a local TMX cache.

Run python3 tools/gbx/test_samples.py .cache/tmx after a Release build.
The 107- and 116-byte layouts here cover the five named recordings only.
"""

import itertools
import json
import math
import struct
import subprocess
import sys
from pathlib import Path

DLL = Path(__file__).resolve().parent / "bin/Release/net10.0/GbxExport.dll"


def direction(theta, phi, scale):
    theta *= math.pi / scale
    phi *= math.pi / (2 * scale)
    return math.cos(theta) * math.cos(phi), math.sin(theta) * math.cos(phi), math.sin(phi)


def check_sample(sample, size):
    data = bytes.fromhex(sample["recordHex"])
    assert len(data) == size
    assert tuple(sample["position"]) == struct.unpack_from("<fff", data, 47)

    # Orientation uses three 16-bit angles. The first is half the rotation.
    angle, theta, phi = struct.unpack_from("<Hhh", data, 59)
    angle *= math.pi / 65535
    xyz = [c * math.sin(angle) for c in direction(theta, phi, 32767)]
    assert math.dist(sample["rotation"], [*xyz, math.cos(angle)]) < 5e-7

    # Speed is logarithmic. Velocity is reconstructed from two 8-bit angles.
    log_speed, theta, phi = struct.unpack_from("<hbb", data, 65)
    speed = math.exp(log_speed / 1000)
    assert abs(sample["speed"] - speed * 3.6) < 1e-4
    assert math.dist(sample["velocity"], [c * speed for c in direction(theta, phi, 127)]) < 3e-5

    assert sample["gear"] == data[91] >> 2
    assert sample["rpmRaw"] == data[5]
    assert sample["rpmWordRaw"] == struct.unpack_from("<H", data, 4)[0]
    assert sample["flags31Raw"] == data[31]
    assert abs(sample["steer"] - (data[14] / 127.5 - 1)) < 2e-7
    assert sample["gas"] == data[15] / 255
    assert sample["brake"] == data[16] / 255
    assert sample["groundContact"] == bool(data[89] & 1)
    # The underlying wheel order goes clockwise, the JSON uses FL, FR, RL, RR.
    for i, wheel in enumerate((0, 1, 3, 2)):
        assert sample["material"][i] == data[24 + 2 * wheel]
        assert abs(sample["suspension"][i] - (data[23 + 2 * wheel] / 255 * 4 - 2)) < 2e-7
        turns = struct.unpack_from("<H", data, 6 + 2 * wheel)[0] / 256
        assert abs(sample["wheelRotation"][i] - turns * math.tau) < 0.025


def angular_error(before, sample, after):
    # Central difference: twice the vector part of q_after * inverse(q_before)
    # divided by the 100 ms span. Choose the shortest quaternion arc.
    a, b = before["rotation"], after["rotation"]
    if sum(x * y for x, y in zip(a, b)) < 0:
        b = [-v for v in b]
    omega = []
    for i in range(3):
        j, k = (i + 1) % 3, (i + 2) % 3
        omega.append(20 * (a[3] * b[i] - b[3] * a[i] + a[j] * b[k] - a[k] * b[j]))
    return math.dist(omega, sample["angularVelocityEstimate"])


def check(cache, replay, size, first_ms, count):
    cmd = ["dotnet", DLL, cache / "53794.Map.Gbx", cache / f"{replay}.Replay.Gbx"]
    drive = json.loads(subprocess.check_output(cmd))
    assert drive["validationRaceStartMs"] == 2
    assert drive["inputTicks"] > 0
    assert len(drive["samples"]) == count
    for i, sample in enumerate(drive["samples"]):
        assert sample["timeMs"] == first_ms + i * 50
        check_sample(sample, size)
    racing = [s for s in drive["samples"] if s["timeMs"] <= drive["timeMs"]]
    errors = [angular_error(*window) for window in zip(racing, racing[1:], racing[2:])]
    assert sum(errors) / len(errors) < 0.02
    shifts = [b for a, b in itertools.pairwise(racing) if a["gear"] != b["gear"]]
    assert [s["gear"] for s in shifts] == [2, 3, 4]
    assert all(s["flags31Raw"] == 2 for s in shifts)
    print(f"Verified {count} samples in replay {replay}")


if __name__ == "__main__":
    cache = Path(sys.argv[1])
    for replay in (228007, 93605, 133095, 174852):
        check(cache, replay, 107, 10, 180)
    check(cache, 191528, 116, 0, 240)
