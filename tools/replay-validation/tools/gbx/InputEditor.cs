using System.Collections;
using System.Text.Json;
using System.Text.Json.Serialization;
using Player = GBX.NET.Engines.Game.CGameCtnGhost.PlayerInputData;

static class InputEditor
{
    record Edit(string Action, int FromMs, int ToMs, int Value);

    public static void Apply(Player player, int offset, string path)
    {
        if (player.Version != Player.EVersion._2020_07_20 || player.Data is null)
            throw new InvalidDataException("Editing requires TM2020 input version 12.");
        var options = new JsonSerializerOptions
        {
            PropertyNamingPolicy = JsonNamingPolicy.CamelCase,
            RespectRequiredConstructorParameters = true,
            UnmappedMemberHandling = JsonUnmappedMemberHandling.Disallow
        };
        var edits = JsonSerializer.Deserialize<Edit[]>(File.ReadAllText(path), options);
        if (edits is not { Length: > 0 })
            throw new InvalidDataException("Supply a nonempty JSON array of edits.");
        foreach (var edit in edits)
        {
            if (edit.FromMs < offset || edit.ToMs > offset + 10L * player.Ticks ||
                edit.FromMs >= edit.ToMs || (edit.FromMs - offset) % 10 != 0 || (edit.ToMs - offset) % 10 != 0)
                throw new InvalidDataException("Edit windows must be within recorded ticks and aligned to 10 ms.");
            if (edit.Action switch
            {
                "steer" => edit.Value is < -127 or > 127,
                "accelerate" or "brake" => edit.Value is not (0 or 1),
                _ => true
            })
                throw new InvalidDataException("Expected steer (-127..127), accelerate (0/1) or brake (0/1).");
        }

        // Follow GBX.NET PlayerInputData.ProcessTrackmaniaInputs. Copy state,
        // mouse and character bits verbatim, rewriting only the vehicle delta.
        var input = new BitArray(player.Data);
        var output = new BitArray(checked(input.Length + 10 * player.Ticks));
        int read = 0, written = 0;
        int Copy(int count)
        {
            int value = 0;
            for (int i = 0; i < count; i++)
            {
                bool bit = input[read++];
                output[written++] = bit;
                if (bit) value |= 1 << i;
            }
            return value;
        }

        int mode = 0, original = 0, previous = 0;
        for (int tick = 0; tick < player.Ticks; tick++)
        {
            if (Copy(1) == 0)
            {
                if (Copy(1) == 1) Copy(2);
                else
                {
                    mode = Copy(4);
                    if (mode is 12 or 13)
                        throw new InvalidDataException("Float steering is unsupported.");
                    Copy(30);
                }
            }
            if (Copy(1) == 0) Copy(32);

            int time = checked(offset + 10 * tick);
            bool vehicle = mode is 2 or 3 or 4;
            if (vehicle && !input[read++])
            {
                original = 0;
                for (int i = 0; i < 10; i++)
                    if (input[read++]) original |= 1 << i;
            }

            // Keep the original state advancing through an edit so release at
            // ToMs restores even changes that occurred inside the window.
            int current = original;
            foreach (var edit in edits)
            {
                if (time < edit.FromMs || time >= edit.ToMs) continue;
                if (!vehicle) throw new InvalidDataException($"No vehicle input at {time} ms.");
                current = edit.Action switch
                {
                    "steer" => (current & ~255) | (edit.Value & 255),
                    "accelerate" => (current & ~256) | (edit.Value << 8),
                    _ => (current & ~512) | (edit.Value << 9)
                };
            }
            if (vehicle)
            {
                output[written++] = current == previous;
                if (current != previous)
                    for (int i = 0; i < 10; i++) output[written++] = (current & (1 << i)) != 0;
                previous = current;
            }
            else if (mode != 0 && Copy(1) == 0) Copy(8);
        }
        while (read < input.Length)
            if (input[read++]) throw new InvalidDataException("Unrecognized trailing input data.");
        output.Length = written;
        var data = new byte[(written + 7) / 8];
        output.CopyTo(data, 0);
        player.Data = data;
    }
}
