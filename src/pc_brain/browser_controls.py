"""Small, deterministic browser skills. Labels from UIA are data, never instructions."""
from __future__ import annotations

from collections import Counter
import re

from .adapters import default_adapters
from .browser_session import BrowserSession, Interrupted, _checked, _unique, guarded, view
from .config import is_protected_window_title
from .input_control import send_hotkey, type_unicode_text
from . import security_guard

TAB_KEYS = {"next_tab", "prev_tab", "first_tab", "last_tab", "new_tab", "reopen_tab", "close_tab"}
ROLES = {"tab": {"TabItem"}, "field": {"Edit", "ComboBox"}, "link": {"Hyperlink"},
         "button": {"Button", "SplitButton"}}
NAV_BUTTONS = {"next", "previous", "back", "forward", "next page", "previous page",
               "show more", "show less", "more", "expand", "collapse", "अगला", "पिछला", "और दिखाएं"}
SENSITIVE = re.compile(r"\b(?:pay|buy|transfer|send|share|post|publish|submit|confirm|delete|remove|"
                       r"install|download|subscribe|accept|authorize|allow|sign out|log out|join|"
                       r"secret|pin|cvv|card|security code|verification code|token|passkey)\b|"
                       r"भेजें|हटाएं|भुगतान|पासवर्ड|ओटीपी|खरीदें", re.I)
MEETING = re.compile(r"\b(?:meet|zoom|teams|meeting|sharing|recording|presenting|audio playing)\b", re.I)
PAGE_SIZE = 10


def _label(row):
    if row["role"] == "Address":
        return "Address bar"
    return " ".join(row["name"].split())


def _matches_role(row, role):
    if not role:
        return True
    if role == "toolbar":
        return row["zone"] == "toolbar"
    return row["role"] in ROLES[role] and row["zone"] == ("tab" if role == "tab" else "page")


def _describe(row):
    x, y, w, h = row["rect"]
    name = security_guard.safe_label(_label(row))
    if is_protected_window_title(name) or (row["zone"] == "tab" and MEETING.search(name)):
        name = "[private]"
    name = re.sub(r"https?://\S+", "[url]", name, flags=re.I)
    state = " disabled" if not row["enabled"] else " selected" if row["selected"] else ""
    return f'{row["zone"]} {row["role"]}{state} · {name[:52]} · {x+w//2},{y+h//2}'


def _summary(page, task):
    rows = page["rows"]
    counts = Counter(r["zone"] for r in rows)
    if task.value == "all":
        # Include a sample of each region even when the tab strip is crowded.
        rows = sorted(rows, key=lambda r: not (r["selected"] or r["role"] in ("Address", "Edit", "ComboBox")
                                              or _label(r).casefold() in {"back", "forward", "new tab", "नया टैब"}))
        rows = [r for zone, n in (("tab", 2), ("toolbar", 3), ("side", 1), ("page", 4))
                for r in [item for item in rows if item["zone"] == zone][:n]]
        total = len(page["rows"])
    else:
        if task.value == "controls":
            rows = [r for r in rows if r["zone"] in ("page", "side")]
        else:
            rows = [r for r in rows if _matches_role(r, task.value.removesuffix("s"))]
        total = len(rows)
        offset = (int(task.text or "1") - 1) * PAGE_SIZE
        rows = rows[offset:offset + PAGE_SIZE]
    if not rows:
        raise Interrupted("NO_EVIDENCE", "No matching controls in this part of the visible accessibility tree.")
    return {"ok": True, "code": "OK", "scope": "visible UIA", "untrusted": True, "count": total,
            "zones": dict(counts), "cache_hit": page.get("cache_hit", False), "truncated": len(rows) < total,
            "points": [_describe(r) for r in rows]}


def _find(page, task):
    if task.kind == "browser_index":
        index = int(task.value)
        if not 1 <= index <= len(page["tabs"]):
            raise Interrupted("TARGET_NOT_FOUND", "No visible tab at that position.")
        return page["tabs"][index - 1]
    candidates = [r for r in page["rows"] if _matches_role(r, task.role)]
    needle = task.value.casefold()
    exact = [r for r in candidates if _label(r).casefold() == needle]
    if not exact:
        aliases = {}
        if task.role == "tab" and task.kind != "browser_close":
            aliases = {"यूट्यूब": "youtube", "गूगल": "google"}
        if task.role == "field":
            aliases = {"search box": "search", "सर्च": "search", "खोज": "search"}
        if needle in aliases:
            needle = aliases[needle]
            exact = [r for r in candidates if _label(r).casefold() == needle]
    if not exact and task.kind in ("browser_switch", "browser_locate", "browser_hover"):
        exact = [r for r in candidates if needle in _label(r).casefold()]
    if not exact:
        raise Interrupted("TARGET_NOT_FOUND", "No matching visible control. Check its accessible name and role.")
    return _unique(exact, "Several controls match. Specify a role or a longer name.")


def _done(method):
    return {"ok": True, "code": "OK", "verified": True, "verification_method": method}


def _same_page(flow, page):
    current = flow.read("state")
    if current["tab"] != page["tab"] or current["address"] != page["address"]:
        raise Interrupted("TARGET_CHANGED", "Page or selected tab changed.")


def _close(flow, page, row):
    old = {t["id"] for t in page["tabs"]}
    if (len(old) < 2 or not row["enabled"] or not row["id"] or MEETING.search(_label(row))
            or is_protected_window_title(_label(row))):
        raise Interrupted("PROTECTED_TARGET", "Cannot safely close the last tab, a meeting, or a protected tab.")
    flow.stage = "tab_close_control"

    def locate_close():
        return view.call("tab_close", hwnd=flow.hwnd, stamp=flow.stamp, tab=row["id"], timeout=0.6)

    reply = locate_close()
    if reply and reply.get("code") == "TARGET_NOT_FOUND" and row["id"] != page["tab"]:
        # Narrow inactive tabs may only expose a close button under the pointer.
        flow.click(row, "Reveal tab controls", hover=True)
        current = flow.read()
        if (current["tab"] != page["tab"] or {t["id"] for t in current["tabs"]} != old or
                not any(t["id"] == row["id"] and t["name"] == row["name"] for t in current["tabs"])):
            raise Interrupted("TARGET_CHANGED", "Tab strip changed while pointing.")
        reply = locate_close()
    button = _checked(reply)["row"]
    flow.click(button, "Close tab", close_tab=row["id"])
    flow.stage = "verify_close"
    remaining = old - {row["id"]}
    flow.wait(lambda p: {t["id"] for t in p["tabs"]} == remaining and
              (page["tab"] == row["id"] or p["tab"] == page["tab"]),
              1.4, "Tab close unconfirmed. Inspect the tab strip before retrying.")
    return _done("only_target_tab_removed")


def tab_shortcut(key, combo, hwnd, identity, ad, gate):
    """Bind to the window the runner already focused. Never refocus on takeover."""
    flow = BrowserSession("auto", ad, gate)
    flow.hwnd, flow.identity = hwnd, identity
    try:
        page = flow.read()
        tabs = [t["id"] for t in page["tabs"]]
        if key == "close_tab":
            return _close(flow, page, next(t for t in page["tabs"] if t["selected"]))
        if key in ("new_tab", "reopen_tab"):
            def reached(p):
                return p["tab"] not in tabs and set(tabs) < {t["id"] for t in p["tabs"]}
        else:
            index = tabs.index(page["tab"])
            offset = {"first_tab": 0, "last_tab": -1, "next_tab": index + 1, "prev_tab": index - 1}[key]
            expected = tabs[offset % len(tabs)]
            if expected == page["tab"]:
                return _done("already_selected")

            def reached(p):
                return p["tab"] == expected
        flow.stage = "send_shortcut"
        _same_page(flow, page)
        _checked(send_hotkey(combo, expected_hwnd=hwnd, adapters=ad, gate=gate))
        flow.stage = "verify_tab"
        flow.wait(reached, 1.5, "Tab change unconfirmed. No retry.")
        return {**_done("selected_tab"), "completed": [key]}
    except Interrupted as exc:
        return {"ok": False, "code": exc.code, "detail": exc.reason, "stage": flow.stage, "verified": False}


def _media(flow, page, action):
    """A requested state, never a blind toggle or a site-wide shortcut."""
    from .visible_search import _site_url
    url = _site_url(page, "youtube")
    if not page.get("documentUrl") or not url or url.path != "/watch":
        raise Interrupted("TARGET_NOT_FOUND", "Open a YouTube video in the selected tab first.")
    opposite = {"play": "pause", "pause": "play", "mute": "unmute", "unmute": "mute"}[action]
    names = {"play": ("play", "चलाएं", "चलाएँ"), "pause": ("pause", "रोकें", "पॉज़"),
             "mute": ("mute", "म्यूट करें"), "unmute": ("unmute", "अनम्यूट करें")}
    key = "k" if action in ("play", "pause") else "m"

    def controls(p):
        if p["tab"] != page["tab"] or p["address"] != page["address"] or not p.get("documentUrl"):
            raise Interrupted("TARGET_CHANGED", "Video changed.")
        for item in p["rows"]:
            if item["role"] != "Button" or item.get("zone") != "page" or not item["enabled"]:
                continue
            label = _label(item).casefold().removesuffix(f" ({key})").removesuffix(f" keyboard shortcut {key}")
            for state in (action, opposite):
                if label in names[state]:
                    yield state, item

    shown, control = _unique(list(controls(page)), "Show one visible YouTube player control.")
    if shown == opposite:
        return _done("already_in_state")
    flow.stage = "media_click"
    flow.click(control, action.capitalize(), preflight=lambda: _same_page(flow, page))
    flow.stage = "verify_media"

    def flipped(p):
        matches = list(controls(p))
        if len(matches) != 1 or matches[0][0] != opposite:
            return False
        x, y, w, h = matches[0][1]["rect"]
        left, top, width, height = control["rect"]
        return x <= left + width // 2 < x + w and y <= top + height // 2 < y + h

    flow.wait(flipped, 1.5, "Player state unconfirmed. No second click.", tab=page["tab"], scope="map")
    return _done("media_state_changed")


def _act(flow, page, task):
    if task.kind == "browser_media":
        return _media(flow, page, task.value)
    row = _find(page, task)
    if task.kind == "browser_locate":
        return {"ok": True, "code": "OK", "points": [_describe(row)], "untrusted": True,
                "rect_px": row["rect"], "cache_hit": page.get("cache_hit", False)}
    name = _label(row)
    if is_protected_window_title(name) or security_guard.sensitive(name):
        raise Interrupted("PROTECTED_TARGET", "Protected browser control.")
    flow.stage = task.kind.removeprefix("browser_")
    if task.kind == "browser_hover":
        flow.click(row, "Point", hover=True)
        return _done("cursor_on_control")
    if task.kind == "browser_close":
        return _close(flow, page, row)
    if task.kind in ("browser_switch", "browser_index"):
        flow.last_selection = page
        if page["tab"] == row["id"]:
            return _done("already_selected")
        flow.click(row, "Select tab")
        flow.stage = "verify_tab"
        flow.last_selection = flow.wait(lambda p: p["tab"] == row["id"], 1.5, "Tab selection unconfirmed. No retry.")
        return _done("selected_tab")
    if SENSITIVE.search(name + " " + row["aid"]) or security_guard.RISK_LABEL.search(name):
        raise Interrupted("PROTECTED_TARGET", "Sensitive action or field. Use manual control.")
    if task.kind == "browser_click":
        if task.role == "button" and name.casefold() not in NAV_BUTTONS:
            raise Interrupted("PERMISSION_REQUIRED", "Only named navigation buttons can be clicked here.")
        if task.role == "toolbar" and (row["role"] != "Button" or
                name.casefold() not in {"back", "forward", "new tab", "नया टैब", "पीछे", "आगे"}):
            raise Interrupted("PERMISSION_REQUIRED", "Use Back, Forward or New Tab for toolbar clicks.")
        flow.click(row, "Navigate")
        flow.stage = "verify_navigation"
        old = {t["id"] for t in page["tabs"]}

        def navigated(p):
            if task.role == "toolbar" and name.casefold() in ("new tab", "नया टैब"):
                return p["tab"] not in old and old < {t["id"] for t in p["tabs"]}
            if p["tab"] != page["tab"]:
                if p["tab"] in old:
                    raise Interrupted("TARGET_CHANGED", "Switched to an unrelated tab.")
                return bool(p["address"])
            return bool(page["address"] and p["address"] and page["address"] != p["address"])

        flow.wait(navigated, 1.8, "Clicked once. Navigation unconfirmed. Check the page before retrying.")
        return _done("navigation_observed")
    if task.kind not in ("browser_focus", "browser_type"):
        raise Interrupted("INVALID_INPUT", "Unsupported browser command.")
    flow.click(row, "Focus field")
    flow.stage = "verify_focus"
    _same_page(flow, page)
    info = flow.field(row)
    if task.kind == "browser_focus":
        return _done("field_focus")
    if info.get("value_len") != 0:
        raise Interrupted("FIELD_NOT_EMPTY", "Could not confirm an empty field. No text entered.")
    flow.stage = "type"
    _checked(type_unicode_text(task.text, expected_field=row["id"], browser_stamp=flow.stamp,
                               expected_hwnd=flow.hwnd, verify_text=False, adapters=flow.ad, gate=flow.gate))
    flow.stage = "verify_text"
    _same_page(flow, page)
    flow.field(row, task.text)
    return _done("exact_text_no_submit")


def narrow_view(task):
    return (task.kind in ("browser_switch", "browser_index", "browser_close", "browser_focus", "browser_type")
            or (task.kind == "browser_map" and task.value in ("tabs", "fields"))
            or (task.kind in ("browser_locate", "browser_hover") and task.role in ("tab", "field")))


def browser_command(task, adapters, gate, request_id, dry_run):
    if security_guard.sensitive(task.text) or security_guard.sensitive(task.value):
        return security_guard.blocked()
    if not task.value or len(task.value) > 240 or len(task.text) > 200 or any(ord(c) < 32 for c in task.text):
        return {"ok": False, "code": "INVALID_INPUT", "detail": "Use a short label and up to 200 characters."}
    read_only = task.kind in ("browser_map", "browser_locate")
    if dry_run:
        return {"ok": True, "code": "DRY_RUN", "browser": task.target or "auto",
                "plan": ["focus_browser", "uia", task.kind.removeprefix("browser_")] +
                        ([] if read_only else ["verify"])}
    flow = BrowserSession(task.target or "auto", adapters or default_adapters(), gate)

    def run():
        flow.focus()
        flow.stage = "locate"
        page = flow.read("search" if narrow_view(task) else "map", reuse=read_only)
        return _summary(page, task) if task.kind == "browser_map" else _act(flow, page, task)

    return guarded(flow, request_id, vars(task), run)
