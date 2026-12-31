using System.IO;
using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Text.Json;
using Microsoft.Win32.SafeHandles;

// Private, one-parent pipe. A reader cannot submit input. Each parent owns its
// own short-lived workers, so a stalled provider cannot block a key release.
internal static class Program
{
    [DllImport("kernel32")] static extern bool GetNamedPipeClientProcessId(SafePipeHandle pipe, out uint pid);
    [DllImport("user32")] static extern bool SetProcessDpiAwarenessContext(nint context);

    [MTAThread]
    static int Main(string[] args)
    {
        if (args.Length != 3 || !Guid.TryParseExact(args[0], "N", out _) ||
            !uint.TryParse(args[1], out var parent) || args[2] is not ("view" or "input")) return 1;
        SetProcessDpiAwarenessContext(-4);
        using var pipe = new NamedPipeServerStream("Jarvis-" + args[0], PipeDirection.InOut,
            1, PipeTransmissionMode.Byte, PipeOptions.CurrentUserOnly | PipeOptions.Asynchronous);
        using var connect = new CancellationTokenSource(5000);
        try
        {
            pipe.WaitForConnectionAsync(connect.Token).GetAwaiter().GetResult();
            if (!GetNamedPipeClientProcessId(pipe.SafePipeHandle, out var pid) || pid != parent) return 2;
            using var reader = new BinaryReader(pipe);
            using var writer = new BinaryWriter(pipe);
            while (true)
            {
                var size = reader.ReadInt32();
                if (size is < 1 or > 4096) return 3;
                var payload = reader.ReadBytes(size);
                if (payload.Length != size) return 3;
                object result;
                try
                {
                    using var req = JsonDocument.Parse(payload);
                    var data = req.RootElement;
                    var op = data.GetProperty("op").GetString();
                    result = op switch
                    {
                        "ping" => new { ok = true, version = 1, role = args[2] },
                        "scan" when args[2] == "view" => Perception.Scan(data),
                        "browser" when args[2] == "view" => Perception.Browser(data),
                        "field" when args[2] == "view" => Perception.Field(data),
                        "tab_close" when args[2] == "view" => Perception.TabClose(data),
                        "hit" when args[2] == "view" => Perception.Hit(data),
                        "revision" when args[2] == "view" => new { ok = true, revision = Perception.Revision },
                        "emit" when args[2] == "input" => Actuator.Dispatch(data),
                        _ => new { ok = false, code = "INVALID_OPERATION" }
                    };
                }
                catch (Exception e) { result = new { ok = false, code = e.GetType().Name }; }
                var response = JsonSerializer.SerializeToUtf8Bytes(result);
                writer.Write(response.Length);
                writer.Write(response);
                writer.Flush();
            }
        }
        catch (IOException) { return 0; }
        catch (OperationCanceledException) { return 4; }
    }
}
