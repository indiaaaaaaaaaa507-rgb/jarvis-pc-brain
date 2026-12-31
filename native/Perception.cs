using System.Text.Json;
using System.Windows.Automation;
using System.Runtime.InteropServices;

internal static partial class Perception
{
    static long revision;
    static nint watching;
    public static long Revision => Interlocked.Read(ref revision);
    static void Changed(object sender, AutomationEventArgs args) => Interlocked.Increment(ref revision);
    [DllImport("user32")] static extern uint GetWindowThreadProcessId(nint hwnd, out uint pid);
    [DllImport("user32")] static extern bool IsWindowVisible(nint hwnd);
    [DllImport("user32")] static extern bool IsIconic(nint hwnd);
    [DllImport("user32")] static extern nint GetForegroundWindow();

    static void Watch(nint hwnd, AutomationElement root)
    {
        if (watching == hwnd) return;
        Automation.RemoveAllEventHandlers();
        watching = 0;
        Interlocked.Increment(ref revision);
        try
        {
            Automation.AddStructureChangedEventHandler(root, TreeScope.Subtree, Changed);
            Automation.AddAutomationPropertyChangedEventHandler(root, TreeScope.Subtree, Changed,
                AutomationElement.NameProperty, AutomationElement.BoundingRectangleProperty,
                AutomationElement.IsEnabledProperty, AutomationElement.IsOffscreenProperty,
                SelectionItemPattern.IsSelectedProperty, AutomationElement.IsPasswordProperty);
            watching = hwnd;
        }
        catch (Exception) { Automation.RemoveAllEventHandlers(); } // No caching without notifications.
    }

    static string Clip(string value, int size) => value.Length <= size ? value : value[..size];
    public static object Scan(JsonElement data)
    {
        var hwnd = (nint)data.GetProperty("hwnd").GetInt64();
        var expected = data.GetProperty("pid").GetUInt32();
        if (hwnd == 0 || !IsWindowVisible(hwnd) || IsIconic(hwnd) ||
            GetWindowThreadProcessId(hwnd, out var pid) == 0 || pid != expected)
            return new { ok = false, code = "TARGET_CHANGED" };
        var root = AutomationElement.FromHandle(hwnd);
        Watch(hwnd, root);
        var start = Revision;
        var request = new CacheRequest { TreeScope = TreeScope.Element, AutomationElementMode = AutomationElementMode.None };
        foreach (var prop in new[] { AutomationElement.NameProperty, AutomationElement.ControlTypeProperty,
            AutomationElement.BoundingRectangleProperty, AutomationElement.IsEnabledProperty,
            AutomationElement.IsPasswordProperty, AutomationElement.RuntimeIdProperty })
            request.Add(prop);

        var rows = new List<object>();
        var filter = new AndCondition(new PropertyCondition(AutomationElement.IsOffscreenProperty, false),
            new PropertyCondition(AutomationElement.IsPasswordProperty, false));
        using (request.Activate())
        {
            var items = root.FindAll(TreeScope.Descendants, filter);
            foreach (AutomationElement item in items)
            {
                if (rows.Count >= 800) break;
                var info = item.Cached;
                if (info.IsPassword || string.IsNullOrWhiteSpace(info.Name)) continue;
                var box = info.BoundingRectangle;
                if (box.IsEmpty || box.Width < 6 || box.Height < 6) continue;
                var role = info.ControlType.ProgrammaticName.Split('.').Last();
                var rid = item.GetCachedPropertyValue(AutomationElement.RuntimeIdProperty) as int[];
                rows.Add(new {
                    name = Clip(info.Name.Trim().Replace('\n', ' '), 240), role, enabled = info.IsEnabled,
                    rect = new[] { (int)box.X, (int)box.Y, (int)box.Width, (int)box.Height },
                    id = rid == null ? null : string.Join(".", rid)
                });
            }
        }
        return new { ok = true, rows, revision = watching == hwnd ? start : -1, truncated = rows.Count >= 800 };
    }
}
