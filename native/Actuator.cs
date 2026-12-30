using System.Runtime.InteropServices;
using System.Text.Json;

internal static class Actuator
{
    [StructLayout(LayoutKind.Sequential)]
    struct Mouse { public int X, Y; public uint Data, Flags, Time; public nuint Extra; }
    [StructLayout(LayoutKind.Sequential)]
    struct Key { public ushort Vk, Scan; public uint Flags, Time; public nuint Extra; }
    [StructLayout(LayoutKind.Explicit)]
    struct Payload { [FieldOffset(0)] public Mouse Mouse; [FieldOffset(0)] public Key Key; }
    [StructLayout(LayoutKind.Sequential)]
    struct Input { public uint Type; public Payload Data; }
    [DllImport("user32")] static extern uint SendInput(uint count, Input[] inputs, int size);
    [DllImport("user32")] static extern nint GetForegroundWindow();
    [DllImport("user32")] static extern short GetAsyncKeyState(int vk);

    static Input Keyboard(ushort vk, ushort scan, uint flags) =>
        new() { Type = 1, Data = new() { Key = new() { Vk = vk, Scan = scan, Flags = flags } } };

    public static object Dispatch(JsonElement data)
    {
        var target = (nint)data.GetProperty("hwnd").GetInt64();
        var release = false;
        Input[] events;
        switch (data.GetProperty("kind").GetString())
        {
            case "mouse":
                var flags = data.GetProperty("flags").GetUInt32();
                release = flags is 4 or 16 or 64;
                if (!release && flags is not (2 or 8 or 32 or 0xc001 or 0x800 or 0x1000))
                    throw new ArgumentException();
                var mouse = new Mouse {
                    Flags = flags, X = data.GetProperty("x").GetUInt16(), Y = data.GetProperty("y").GetUInt16(),
                    Data = unchecked((uint)data.GetProperty("data").GetInt32())
                };
                events = [new Input { Data = new() { Mouse = mouse } }];
                break;
            case "vk":
                release = data.GetProperty("up").GetBoolean();
                events = [Keyboard(data.GetProperty("vk").GetByte(), 0, release ? 2u : 0u)];
                break;
            case "char":
                var ch = data.GetProperty("ch").GetString()!;
                if (ch.EnumerateRunes().Count() != 1) throw new ArgumentException();
                events = ch switch {
                    "\n" => [Keyboard(13, 0, 0), Keyboard(13, 0, 2)],
                    "\t" => [Keyboard(9, 0, 0), Keyboard(9, 0, 2)],
                    _ => ch.SelectMany(c => new[] { Keyboard(0, c, 4), Keyboard(0, c, 6) }).ToArray()
                };
                break;
            default: throw new ArgumentException();
        }
        // Preview and stale/invalid targets cannot reach SendInput.
        if (data.TryGetProperty("preview", out var preview) && preview.GetBoolean())
            return new { ok = true, count = events.Length, size = Marshal.SizeOf<Input>() };
        if (!release && (target == 0 || GetForegroundWindow() != target ||
            GetAsyncKeyState(27) < 0 || Environment.TickCount64 > data.GetProperty("expires").GetInt64()))
            return new { ok = false, sent = 0 };
        var sent = SendInput((uint)events.Length, events, Marshal.SizeOf<Input>());
        if (sent != events.Length && sent % 2 == 1 && events.Length > 1)
            SendInput(1, [events[sent]], Marshal.SizeOf<Input>());
        return new { ok = sent == events.Length, sent };
    }
}
