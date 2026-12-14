using System.Buffers.Binary;
using System.Text.Json;
using GBX.NET;
using GBX.NET.Engines.Game;
using GBX.NET.Engines.Scene;
using GBX.NET.Inputs;
using GBX.NET.LZO;

string? output = null, edits = null;
for (var i = 2; i + 1 < args.Length; i += 2)
{
    if (args[i] == "--ghost-out") output = args[i + 1];
    if (args[i] == "--edits") edits = args[i + 1];
}
if (!(args.Length == 2 || output != null && args.Length == (edits == null ? 4 : 6)))
{
    Console.Error.WriteLine("Usage: GbxExport MAP REPLAY [--ghost-out PATH [--edits FILE]]");
    return 2;
}

try
{
    Gbx.LZO = new Lzo();
    Gbx.ZLib = new GBX.NET.ZLib.ZLib();
    var map = Gbx.ParseNode<CGameCtnChallenge>(args[0]);
    var replay = Gbx.ParseNode<CGameCtnReplayRecord>(args[1]);
    var mapUid = map.MapUid;
    if (string.IsNullOrEmpty(mapUid) || replay.Challenge?.MapUid != mapUid)
        throw new InvalidDataException("Map UID differs from the replay's embedded map or is missing.");
    var ghosts = replay.GetGhosts().ToArray();
    if (ghosts.Length != 1)
        throw new InvalidDataException($"Expected one ghost, found {ghosts.Length}.");
    var ghost = ghosts[0];
    if (ghost.Validate_ChallengeUid != mapUid)
        throw new InvalidDataException("Ghost validation UID differs from the map or is missing.");
    if (ghost.PlayerInputs is not [var player])
        throw new InvalidDataException("Expected a single player input stream.");

    var timeMs = ghost.RaceTime?.TotalMilliseconds ?? throw new InvalidDataException("Missing finish time.");
    var checkpointsMs = (ghost.Checkpoints ?? []).Select(c => c.Time?.TotalMilliseconds
        ?? throw new InvalidDataException("Missing checkpoint time.")).ToArray();
    if (timeMs <= 0 || checkpointsMs.Length == 0 || checkpointsMs[^1] != timeMs)
        throw new InvalidDataException("The last checkpoint must be the finish.");

    // Entity order, record size and timing differ across builds. Use GBX.NET's
    // typed vehicle decoder and keep each recorded timestamp, including the tail.
    var vehicles = ghost.RecordData?.EntList
        .Select(e => e.Samples.OfType<CSceneVehicleVis.EntRecordDelta>().ToArray())
        // Some recordings also contain a stationary car at spawn.
        .Where(samples => samples.Any(s => s.Speed > 1)).ToArray() ?? [];
    if (vehicles.Length > 1)
    {
        // Multiplayer replays can include remote cars at irregular intervals.
        // Only disambiguate when exactly one track has the full local cadence.
        var local = vehicles.Where(samples =>
            samples[0].Time.TotalMilliseconds is 0 or 10 &&
            samples[^1].Time.TotalMilliseconds >= timeMs - 50 &&
            samples.Zip(samples.Skip(1)).All(pair =>
                pair.Second.Time.TotalMilliseconds - pair.First.Time.TotalMilliseconds == 50)).ToArray();
        if (local.Length != 1)
            throw new InvalidDataException($"Ambiguous recording with {vehicles.Length} moving vehicles.");
        vehicles = local;
    }
    var vehicle = vehicles.SingleOrDefault() ?? [];

    var offset = player.StartOffset?.TotalMilliseconds ?? throw new InvalidDataException("Missing start offset.");
    if (edits != null)
        InputEditor.Apply(player, offset, edits);

    if (vehicle.Length == 0 && player.Inputs.Count == 0)
        throw new InvalidDataException("Ghost has neither vehicle samples nor inputs.");

    // GBX.NET can re-encode sample bytes during Save. Capture the source
    // observations first, including when exporting a ghost with edited inputs.
    var json = JsonSerializer.Serialize(new
    {
        mapUid,
        timeMs,
        checkpointsMs,
        build = ghost.Validate_ExeVersion ?? "",
        respawns = ghost.Respawns is >= 0 ? ghost.Respawns : null,
        validationRaceStartMs = ghost.Validate_RaceStartTime?.TotalMilliseconds,
        inputStartMs = player.StartTime.TotalMilliseconds,
        inputTicks = player.Ticks,
        startOffsetMs = offset,
        edited = edits != null,
        events = player.Inputs.Select(InputEvent).OfType<object>(),
        sampleDiagnostic = vehicle.Length == 0 ? "No moving vehicle samples decoded. Inputs only." : null,
        samples = vehicle.Select(s => new
        {
            timeMs = s.Time.TotalMilliseconds,
            // Widen the recorded float32s before JSON serialization. A reader
            // parsing the decimal as binary64 then recovers their exact values.
            position = new double[] { s.Position.X, s.Position.Y, s.Position.Z },
            speed = s.Speed,
            velocity = Vector(s.Velocity),
            rotation = new[] { s.Rotation.X, s.Rotation.Y, s.Rotation.Z, s.Rotation.W },
            angularVelocityEstimate = AngularVelocityEstimate(s.Data),
            gear = s.Gear,
            rpmRaw = s.RPM,
            // Retain the neighboring byte and shift-correlated flags without
            // assigning physical units or inferring a countdown.
            rpmWordRaw = s.Data is { Length: 107 or 116 } ? BinaryPrimitives.ReadUInt16LittleEndian(s.Data.AsSpan(4)) : (ushort?)null,
            flags31Raw = s.Data is { Length: 107 or 116 } ? s.Data[31] : (byte?)null,
            steer = s.Steer,
            gas = s.Gas,
            brake = s.Brake,
            groundContact = s.IsGroundContact,
            topContact = s.IsTopContact,
            // Per-wheel fields use front left, front right, rear left, rear right.
            wheelRotation = new[] { s.FLWheelRot, s.FRWheelRot, s.RLWheelRot, s.RRWheelRot },
            suspension = new[] { s.FLDampenLen, s.FRDampenLen, s.RLDampenLen, s.RRDampenLen },
            material = new[] { (int)s.FLGroundContactMaterial, (int)s.FRGroundContactMaterial,
                               (int)s.RLGroundContactMaterial, (int)s.RRGroundContactMaterial },
            slip = new[] { s.FLSlipCoef, s.FRSlipCoef, s.RLSlipCoef, s.RRSlipCoef },
            recordHex = s.Data is null ? null : Convert.ToHexString(s.Data)
        }),
        blocks = (map.Blocks ?? throw new InvalidDataException("Missing blocks.")).Select(b => new
        {
            name = b.Name,
            coord = new[] { b.Coord.X, b.Coord.Y, b.Coord.Z },
            direction = b.Direction.ToString(),
            variant = b.Variant,
            subVariant = b.SubVariant,
            isFree = b.IsFree,
            position = Vector(b.AbsolutePositionInMap),
            yawPitchRoll = Vector(b.YawPitchRoll)
        }),
        items = (map.AnchoredObjects ?? []).Select(i => new
        {
            name = i.ItemModel.Id,
            position = Vector(i.AbsolutePositionInMap),
            yawPitchRoll = Vector(i.YawPitchRoll)
        })
    });
    if (output != null)
    {
        using var buffer = new MemoryStream();
        ghost.Save(buffer);
        var bytes = buffer.ToArray();
        var saved = Gbx.ParseNode<CGameCtnGhost>(new MemoryStream(bytes));
        if (saved.Validate_ChallengeUid != mapUid || saved.RaceTime != ghost.RaceTime ||
            saved.PlayerInputs is not [var decoded] || decoded.Ticks != player.Ticks ||
            decoded.StartOffset != player.StartOffset || !decoded.Inputs.SequenceEqual(player.Inputs))
            throw new InvalidDataException("Ghost inputs or metadata changed during serialization.");
        using var file = new FileStream(output, FileMode.CreateNew);
        file.Write(bytes);
    }
    Console.WriteLine(json);
    return 0;
}
catch (Exception ex)
{
    Console.Error.WriteLine($"GbxExport: {ex.Message}");
    return 1;
}

static float[]? Vector(Vec3? v) => v is { } p ? [p.X, p.Y, p.Z] : null;

// On Road #1 these bytes, decoded like linear velocity, track quaternion
// changes in the world frame (rad/s). This interpretation is empirical.
static double[]? AngularVelocityEstimate(byte[]? data)
{
    if (data is not { Length: 107 or 116 }) return null;
    var magnitude = Math.Exp(BinaryPrimitives.ReadInt16LittleEndian(data.AsSpan(69)) / 1000.0);
    var theta = (sbyte)data[71] * Math.PI / 127;
    var phi = (sbyte)data[72] * Math.PI / 254;
    var xy = magnitude * Math.Cos(phi);
    return [xy * Math.Cos(theta), xy * Math.Sin(theta), magnitude * Math.Sin(phi)];
}

static object? InputEvent(IInput input)
{
    var timeMs = input.Time.TotalMilliseconds;
    object Event(string action, int value) => new { timeMs, action, value };
    return input switch
    {
        Accelerate a => Event("accelerate", a.Pressed ? 1 : 0),
        Brake b => Event("brake", b.Pressed ? 1 : 0),
        Horn h => Event("horn", h.Pressed ? 1 : 0),
        SteerTM2020 s => Event("steer", s.Value),
        Respawn r => Event("respawn", r.Pressed ? 1 : 0),
        RespawnTM2020 => Event("respawn", 1),
        SecondaryRespawn => Event("secondaryRespawn", 1),
        ActionSlot a => new { timeMs, action = "actionSlot", value = a.Pressed ? 1 : 0, slot = a.Slot },
        MouseAccu => null,
        _ => throw new InvalidDataException($"Unsupported input {input.GetType().Name}.")
    };
}
