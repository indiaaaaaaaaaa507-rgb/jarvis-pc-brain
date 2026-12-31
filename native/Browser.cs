using System.Text.Json;
using System.Text;
using System.Security.Cryptography;
using System.Windows;
using System.Windows.Automation;

internal static partial class Perception
{
    // One private view worker, one last browser. Live references are used to *check*
    // the current page between input steps, never to invoke controls or set values.
    sealed record Row(string role, string zone, string name, string aid, bool enabled,
                      bool selected, int[] rect, string id);
    sealed record BrowserView(nint Window, uint Pid, string Context, long Stamp, long Revision,
                              long Created, AutomationElement Document, AutomationElement? Address,
                              Dictionary<string, AutomationElement> Tabs, string Selected,
                              List<Row> Rows, bool Detailed);
    static BrowserView? last;
    static readonly Timer Expire = new(_ =>
    {
        var saved = Volatile.Read(ref last);
        if (saved != null && Environment.TickCount64 - saved.Created >= 15000)
            Interlocked.CompareExchange(ref last, null, saved);
    });
    // Never allow a freshly started worker to accept a prior worker's view token.
    static long serial = Random.Shared.NextInt64(1L << 48);

    static bool Valid(nint hwnd, uint expected) =>
        hwnd != 0 && GetForegroundWindow() == hwnd && !IsIconic(hwnd) &&
        GetWindowThreadProcessId(hwnd, out var pid) != 0 && pid == expected;

    static string RuntimeId(AutomationElement e) => string.Join(".", e.GetRuntimeId());
    static string CachedId(AutomationElement e) =>
        e.GetCachedPropertyValue(AutomationElement.RuntimeIdProperty) is int[] id ? string.Join(".", id) : "";

    static bool Selected(BrowserView snapshot)
    {
        if (!Valid(snapshot.Window, snapshot.Pid) ||
            !snapshot.Tabs.TryGetValue(snapshot.Selected, out var tab)) return false;
        return tab.GetCurrentPropertyValue(SelectionItemPattern.IsSelectedProperty, true) is true
            && !tab.Current.IsOffscreen && !snapshot.Document.Current.IsOffscreen;
    }

    static BrowserView? Current(JsonElement data)
    {
        var saved = last;
        if (saved == null || saved.Window != (nint)data.GetProperty("hwnd").GetInt64() ||
            saved.Stamp != data.GetProperty("stamp").GetInt64() ||
            Environment.TickCount64 - saved.Created > 15000 || !Selected(saved)) return null;
        return saved;
    }

    static string ReadAddress(BrowserView saved, out bool blank, out bool documentUrl)
    {
        blank = false;
        documentUrl = false;
        string Value(AutomationElement item) =>
            item.GetCurrentPropertyValue(ValuePattern.ValueProperty, true) as string ?? "";
        var address = Value(saved.Document);
        if (Uri.TryCreate(address, UriKind.Absolute, out var uri) && uri.Scheme is "https" or "http")
        {
            documentUrl = true;
            return Clip(address, 4096);
        }
        if (saved.Address is not { } bar || bar.Current.IsPassword) return "";
        var text = bar.GetCurrentPropertyValue(ValuePattern.ValueProperty, true) as string;
        blank = text == "" && address.TrimEnd('/') is "brave://newtab" or "chrome://newtab" or "edge://newtab"
            or "chrome://new-tab-page" or "about:blank";
        // An edited omnibox can contain arbitrary text. Never treat a pending
        // navigation as evidence of the page that is currently loaded.
        return bar.Current.HasKeyboardFocus ? "" : Clip(text ?? "", 4096);
    }

    static object Reply(BrowserView saved, bool reused, bool stateOnly = false)
    {
        var address = ReadAddress(saved, out var blank, out var documentUrl);
        var title = Clip(saved.Document.Current.Name, 300);
        if (!Valid(saved.Window, saved.Pid)) return new { ok = false, code = "TARGET_CHANGED" };
        return new { ok = true, rows = stateOnly ? null : saved.Rows, address, title, blank, documentUrl,
                     tab = saved.Selected, stamp = saved.Stamp, cache_hit = reused,
                     searchButtons = !stateOnly };
    }

    static bool SearchButtonLabel(string name) =>
        name.Trim() is "Search" or "Search YouTube" or "खोजें" or "सर्च करें";

    static CacheRequest Properties()
    {
        var request = new CacheRequest { TreeScope = TreeScope.Element };
        foreach (var prop in new[] { AutomationElement.NameProperty, AutomationElement.ControlTypeProperty,
            AutomationElement.BoundingRectangleProperty, AutomationElement.IsEnabledProperty,
            AutomationElement.AutomationIdProperty, AutomationElement.RuntimeIdProperty,
            SelectionItemPattern.IsSelectedProperty })
            request.Add(prop);
        return request;
    }

    static int[] Bounds(Rect box) => [(int)box.X, (int)box.Y, (int)box.Width, (int)box.Height];

    public static object Browser(JsonElement data)
    {
        var hwnd = (nint)data.GetProperty("hwnd").GetInt64();
        var pid = data.GetProperty("pid").GetUInt32();
        if (!Valid(hwnd, pid)) return new { ok = false, code = "TARGET_CHANGED" };
        var scope = data.GetProperty("scope").GetString();
        if (scope == "state")
            return Current(data) is { } saved ? Reply(saved, false, true)
                                             : new { ok = false, code = "TARGET_CHANGED" };
        var detailed = scope == "map";
        var context = data.GetProperty("context").GetString() ?? "";
        // Reuse only for observation. Mutations and verification after input always
        // get a new tree. Revisions are unusable when the provider lacks events.
        if (data.GetProperty("reuse").GetBoolean() && last is { } prior &&
            prior.Window == hwnd && prior.Pid == pid && prior.Context == context &&
            (prior.Detailed || !detailed) && prior.Revision >= 0 && prior.Revision == Revision &&
            Environment.TickCount64 - prior.Created < 1250)
        {
            try
            {
                if (Selected(prior) && prior.Revision == Revision) return Reply(prior, true);
            }
            catch (ElementNotAvailableException) { }
        }
        last = null;
        var root = AutomationElement.FromHandle(hwnd);
        Watch(hwnd, root);
        var start = Revision;
        var roles = new List<ControlType> { ControlType.Edit, ControlType.ComboBox,
                                           ControlType.TabItem, ControlType.Document };
        if (detailed) roles.AddRange([ControlType.Button, ControlType.Hyperlink, ControlType.CheckBox,
            ControlType.RadioButton, ControlType.MenuItem, ControlType.ListItem, ControlType.Slider,
            ControlType.ScrollBar, ControlType.TreeItem, ControlType.SplitButton]);
        var controls = new OrCondition(roles.Select(t =>
            new PropertyCondition(AutomationElement.ControlTypeProperty, t)).ToArray());
        var newTab = new AndCondition(new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Button),
            new OrCondition(new PropertyCondition(AutomationElement.NameProperty, "New tab"),
                            new PropertyCondition(AutomationElement.NameProperty, "New Tab"),
                            new PropertyCondition(AutomationElement.NameProperty, "नया टैब"),
                            new PropertyCondition(AutomationElement.NameProperty, "Search"),
                            new PropertyCondition(AutomationElement.NameProperty, "Search YouTube"),
                            new PropertyCondition(AutomationElement.NameProperty, "खोजें"),
                            new PropertyCondition(AutomationElement.NameProperty, "सर्च करें")));
        var filter = new AndCondition(new PropertyCondition(AutomationElement.IsOffscreenProperty, false),
            new PropertyCondition(AutomationElement.IsPasswordProperty, false),
            detailed ? controls : new OrCondition(controls, newTab));
        AutomationElementCollection items;
        using (Properties().Activate()) items = root.FindAll(TreeScope.Descendants, filter);
        // Never assert a unique match on a truncated tree.
        if (items.Count > (detailed ? 1000 : 512)) return new { ok = false, code = "VIEW_TOO_LARGE" };
        var document = items.Cast<AutomationElement>().Where(e => e.Cached.ControlType == ControlType.Document
            && !e.Cached.BoundingRectangle.IsEmpty).MaxBy(e => e.Cached.BoundingRectangle.Width * e.Cached.BoundingRectangle.Height);
        if (document == null) return new { ok = false, code = "PAGE_UNAVAILABLE" };
        var page = document.Cached.BoundingRectangle;
        var rows = new List<Row>();
        var tabs = new Dictionary<string, AutomationElement>();
        AutomationElement? address = null;
        foreach (AutomationElement item in items)
        {
            var info = item.Cached;
            var box = info.BoundingRectangle;
            if (info.ControlType == ControlType.Document || box.IsEmpty || box.Width < 6 || box.Height < 6) continue;
            var role = info.ControlType.ProgrammaticName.Split('.').Last();
            var name = info.Name.Trim();
            var id = CachedId(item);
            var zone = box.Bottom <= page.Top + 2 ? "toolbar" :
                page.Contains(box.X + box.Width / 2, box.Y + box.Height / 2) ? "page" : "side";
            if (info.ControlType == ControlType.TabItem && zone != "page")
            {
                if (id == "" || !tabs.TryAdd(id, item)) return new { ok = false, code = "AMBIGUOUS" };
                zone = "tab";
            }
            else if (zone == "toolbar" && role is "Edit" or "ComboBox" &&
                     name is "Address and search bar" or "Search or enter web address" or "पता और खोज बार")
            {
                if (address != null) return new { ok = false, code = "AMBIGUOUS" };
                address = item;
                role = "Address";
            }
            else if (!detailed && !(zone == "toolbar" && role == "Button" && name is "New tab" or "New Tab" or "नया टैब") &&
                     !(zone == "page" && role == "Button" && SearchButtonLabel(name)) &&
                     !(zone == "page" && role is "Edit" or "ComboBox")) continue;
            rows.Add(new Row(role, zone, Clip(name, 300), Clip(info.AutomationId, 80), info.IsEnabled,
                item.GetCachedPropertyValue(SelectionItemPattern.IsSelectedProperty, true) is true, Bounds(box), id));
        }
        var active = rows.Where(r => r.zone == "tab" && r.selected).ToArray();
        if (active.Length == 0) return new { ok = false, code = "PAGE_UNAVAILABLE" };
        if (active.Length > 1) return new { ok = false, code = "AMBIGUOUS" };
        var snapshot = new BrowserView(hwnd, pid, context, ++serial, watching == hwnd ? start : -1,
            Environment.TickCount64, document, address, tabs, active[0].id, rows, detailed);
        if (!Selected(snapshot)) return new { ok = false, code = "TARGET_CHANGED" };
        last = snapshot;
        Expire.Change(15500, Timeout.Infinite);
        return Reply(snapshot, false);
    }

    static bool CloseLabel(string name) => name.Trim() is "Close" or "Close tab" or "Close Tab" or "टैब बंद करें";

    static bool OtherTabVisible(BrowserView saved, string target) =>
        saved.Tabs.Any(pair => pair.Key != target && pair.Value.Current.IsEnabled &&
            !pair.Value.Current.IsOffscreen && pair.Value.Current.ControlType == ControlType.TabItem);

    // The match must be a descendant of the requested tab. Never look for a
    // generic Close button on the window or use a guessed offset near its edge.
    public static object TabClose(JsonElement data)
    {
        var saved = Current(data);
        var id = data.GetProperty("tab").GetString()!;
        if (saved == null || !OtherTabVisible(saved, id) || !saved.Tabs.TryGetValue(id, out var tab) ||
            tab.Current.Name != tab.Cached.Name || tab.Current.IsOffscreen)
            return new { ok = false, code = "TARGET_CHANGED" };
        var buttons = tab.FindAll(TreeScope.Descendants,
            new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Button))
            .Cast<AutomationElement>().Where(e => CloseLabel(e.Current.Name) && e.Current.IsEnabled &&
                !e.Current.IsOffscreen && !e.Current.IsPassword).ToArray();
        if (buttons.Length != 1) return new { ok = false, code = "TARGET_NOT_FOUND" };
        var box = buttons[0].Current.BoundingRectangle;
        if (box.IsEmpty || !tab.Current.BoundingRectangle.Contains(box) || box.Width < 4 || box.Height < 4)
            return new { ok = false, code = "TARGET_CHANGED" };
        return new { ok = true, row = new Row("Button", "tab_close", "", "", true, false,
                                             Bounds(box), RuntimeId(buttons[0])) };
    }

    public static object Hit(JsonElement data)
    {
        var id = data.GetProperty("id").GetString();
        var saved = Current(data);
        if (saved == null || string.IsNullOrEmpty(id)) return new { ok = false };
        var point = new Point(data.GetProperty("x").GetInt32(), data.GetProperty("y").GetInt32());
        var item = AutomationElement.FromPoint(point);
        for (var depth = 0; item != null && depth < 4; depth++)
        {
            var info = item.Current;
            if (info.IsPassword || !info.IsEnabled || info.IsOffscreen) break;
            if (RuntimeId(item) == id)
            {
                if (data.TryGetProperty("closeTab", out var close))
                {
                    var parent = TreeWalker.ControlViewWalker.GetParent(item);
                    return new { ok = parent != null && RuntimeId(parent) == close.GetString() &&
                        info.ControlType == ControlType.Button && CloseLabel(info.Name) &&
                        parent.Current.BoundingRectangle.Contains(info.BoundingRectangle) &&
                        saved.Tabs.TryGetValue(close.GetString()!, out var tab) && tab.Current.Name == tab.Cached.Name &&
                        OtherTabVisible(saved, close.GetString()!) && Selected(saved) };
                }
                var row = saved.Rows.SingleOrDefault(r => r.id == id);
                var role = info.ControlType.ProgrammaticName.Split('.').Last();
                return new { ok = row != null && (row.role == role || row.role == "Address" && role is "Edit" or "ComboBox") &&
                    row.name == Clip(info.Name.Trim(), 300) &&
                    row.rect.SequenceEqual(Bounds(info.BoundingRectangle)) && Selected(saved) };
            }
            var type = info.ControlType;
            if (type != ControlType.Text && type != ControlType.Image && type != ControlType.Pane) break;
            item = TreeWalker.ControlViewWalker.GetParent(item);
        }
        // Chromium may return the previous hit for one frame after the pointer
        // moves. The caller can recheck this point before any button is pressed.
        return new { ok = false, code = "HIT_PENDING" };
    }

    // A single focused-element request per character, without fetching the field's value.
    public static object Field(JsonElement data)
    {
        var saved = Current(data);
        if (saved == null) return new { ok = false };
        bool readback = data.TryGetProperty("readback", out var flag) && flag.GetBoolean();
        var request = new CacheRequest { TreeScope = TreeScope.Element,
            AutomationElementMode = readback ? AutomationElementMode.Full : AutomationElementMode.None };
        request.Add(AutomationElement.RuntimeIdProperty);
        request.Add(AutomationElement.ControlTypeProperty);
        request.Add(AutomationElement.IsEnabledProperty);
        request.Add(AutomationElement.IsPasswordProperty);
        AutomationElement item;
        using (request.Activate()) item = AutomationElement.FocusedElement;
        if (item == null || item.Cached.IsPassword || !item.Cached.IsEnabled ||
            (item.Cached.ControlType != ControlType.Edit && item.Cached.ControlType != ControlType.ComboBox) ||
            CachedId(item) != data.GetProperty("id").GetString() || !Valid(saved.Window, saved.Pid))
            return new { ok = false };
        if (!readback) return new { ok = true };
        // Only compare the final value or verify an empty draft. No raw text crosses the pipe.
        if (item.Current.IsPassword || !item.Current.HasKeyboardFocus) return new { ok = false };
        var value = item.GetCurrentPropertyValue(ValuePattern.ValueProperty, true) as string;
        var hash = value == null ? null : Convert.ToHexStringLower(SHA256.HashData(Encoding.UTF8.GetBytes(value)))[..16];
        return new { ok = Valid(saved.Window, saved.Pid), runtime_id = CachedId(item),
                     control_type = item.Cached.ControlType.Id, value_len = value?.EnumerateRunes().Count(),
                     value_hash = hash };
    }
}
