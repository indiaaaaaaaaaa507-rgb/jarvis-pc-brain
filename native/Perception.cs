using System.Text.Json;
using System.Windows.Automation;
using System.Runtime.InteropServices;

internal static class Perception
{
    static long revision;
    static nint watching;
    public static long Revision => Interlocked.Read(ref revision);
    static void Changed(object sender, AutomationEventArgs args) => Interlocked.Increment(ref revision);
    [DllImport("user32")] static extern uint GetWindowThreadProcessId(nint hwnd, out uint pid);
    [DllImport("user32")] static extern bool IsWindowVisible(nint hwnd);
    [DllImport("user32")] static extern bool IsIconic(nint hwnd);
    [DllImport("user32")] static extern nint GetForegroundWindow();

    // Revalidate the exact control after the glide. A tab's close/mute button is
    // a separate control, even when its bounds overlap those of the tab.
    public static object Hit(JsonElement data)
    {
        var hwnd = (nint)data.GetProperty("hwnd").GetInt64();
        var id = data.GetProperty("id").GetString();
        var point = new System.Windows.Point(data.GetProperty("x").GetInt32(), data.GetProperty("y").GetInt32());
        var item = AutomationElement.FromPoint(point);
        for (var depth = 0; item != null && depth < 4; depth++)
        {
            if (item.Current.IsPassword || !item.Current.IsEnabled) break;
            if (string.Join(".", item.GetRuntimeId()) == id)
                return new { ok = GetForegroundWindow() == hwnd };
            var type = item.Current.ControlType;
            if (type != ControlType.Text && type != ControlType.Image && type != ControlType.Pane) break;
            item = TreeWalker.ControlViewWalker.GetParent(item);
        }
        return new { ok = false };
    }

    // Internal browser probe. Keep edit values (including the query) out of the
    // response. Only inspect the document URL and the address bar above it.
    public static object Browser(JsonElement data)
    {
        var hwnd = (nint)data.GetProperty("hwnd").GetInt64();
        if (hwnd == 0 || GetForegroundWindow() != hwnd || IsIconic(hwnd) ||
            GetWindowThreadProcessId(hwnd, out var pid) == 0 || pid != data.GetProperty("pid").GetUInt32())
            return new { ok = false, code = "TARGET_CHANGED" };
        var root = AutomationElement.FromHandle(hwnd);
        var request = new CacheRequest { TreeScope = TreeScope.Element };
        foreach (var prop in new[] { AutomationElement.NameProperty, AutomationElement.ControlTypeProperty,
            AutomationElement.BoundingRectangleProperty, AutomationElement.IsEnabledProperty,
            AutomationElement.AutomationIdProperty, AutomationElement.RuntimeIdProperty,
            SelectionItemPattern.IsSelectedProperty })
            request.Add(prop);
        var roles = new[] { ControlType.Edit, ControlType.ComboBox, ControlType.TabItem, ControlType.Document };
        var filter = new AndCondition(new PropertyCondition(AutomationElement.IsOffscreenProperty, false),
            new PropertyCondition(AutomationElement.IsPasswordProperty, false),
            new OrCondition(new OrCondition(roles.Select(t => new PropertyCondition(AutomationElement.ControlTypeProperty, t)).ToArray()),
                new AndCondition(new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Button),
                    new OrCondition(new PropertyCondition(AutomationElement.NameProperty, "New tab"),
                                    new PropertyCondition(AutomationElement.NameProperty, "New Tab")))));
        AutomationElementCollection items;
        using (request.Activate()) items = root.FindAll(TreeScope.Descendants, filter);
        if (items.Count > 512) return new { ok = false, code = "AMBIGUOUS" };
        var document = items.Cast<AutomationElement>().Where(e => e.Cached.ControlType == ControlType.Document
            && !e.Cached.BoundingRectangle.IsEmpty).MaxBy(e => e.Cached.BoundingRectangle.Width * e.Cached.BoundingRectangle.Height);
        if (document == null) return new { ok = false, code = "PAGE_UNAVAILABLE" };
        var page = document.Cached.BoundingRectangle;
        string ReadAddress(AutomationElement element) =>
            element.GetCurrentPropertyValue(ValuePattern.ValueProperty, true) as string ?? "";
        var address = ReadAddress(document);
        if (!Uri.TryCreate(address, UriKind.Absolute, out var uri) ||
            uri.Scheme is not ("https" or "http")) address = "";
        var rows = new List<object>();
        foreach (AutomationElement item in items)
        {
            var info = item.Cached;
            var box = info.BoundingRectangle;
            if (info.ControlType == ControlType.Document || box.IsEmpty || box.Width < 6 || box.Height < 6) continue;
            var role = info.ControlType.ProgrammaticName.Split('.').Last();
            var name = info.Name.Trim();
            if (info.ControlType == ControlType.TabItem || info.ControlType == ControlType.Button)
            {
                if (box.Bottom > page.Top + 2) continue;
            }
            else if (box.Bottom <= page.Top + 2)
            {
                if (name is not ("Address and search bar" or "Search or enter web address")) continue;
                if (address.Length == 0) address = ReadAddress(item);
                role = "Address";
            }
            else if (!page.Contains(box.X + box.Width / 2, box.Y + box.Height / 2)) continue;
            var rid = item.GetCachedPropertyValue(AutomationElement.RuntimeIdProperty) as int[];
            rows.Add(new {
                role, name = Clip(name, 300), aid = Clip(info.AutomationId, 80), enabled = info.IsEnabled,
                selected = item.GetCachedPropertyValue(SelectionItemPattern.IsSelectedProperty, true) is true,
                rect = new[] { (int)box.X, (int)box.Y, (int)box.Width, (int)box.Height },
                id = rid == null ? null : string.Join(".", rid)
            });
        }
        if (GetForegroundWindow() != hwnd) return new { ok = false, code = "TARGET_CHANGED" };
        return new { ok = true, rows, address = Clip(address, 4096), title = Clip(document.Cached.Name, 300) };
    }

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
                AutomationElement.IsEnabledProperty, AutomationElement.IsOffscreenProperty);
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
