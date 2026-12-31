"""Small, bounded Jarvis skills. Only the original user command enters the parser."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .adapters import default_adapters, get_focused_element_safe
from .input_control import send_hotkey, smart_scroll, type_unicode_text
from .research import rank_lines, research
from .screen_vision import find_on_screen, inspect_screen_map
from .search_apps import window_action
from .smart_actions import SHORTCUT_PRESETS
from .security_guard import blocked, safe_label, sensitive

BROWSERS = {"chrome": "chrome", "edge": "msedge", "brave": "brave", "firefox": "firefox"}
BROWSER_KEYS = set("""new_tab close_tab reopen_tab next_tab prev_tab address_bar back forward history
downloads tab_search last_tab first_tab reload_no_cache""".split())
APPS = {"क्रोम": "chrome", "गूगल क्रोम": "chrome", "ब्रेव": "brave", "नोटपैड": "notepad", "टेलीग्राम": "telegram",
        "पेंट": "paint", "कैलकुलेटर": "calc", "पावरपॉइंट": "powerpoint", "एज": "edge",
        "google chrome": "chrome", "microsoft edge": "edge", "file explorer": "explorer"}
ALIASES = {"previous tab": "prev_tab", "restore tab": "reopen_tab", "refresh page": "refresh",
           "reload": "refresh", "reload page": "refresh", "next window": "switch_window",
           "naya tab": "new_tab", "नया टैब": "new_tab", "अगला टैब": "next_tab", "पिछला टैब": "prev_tab",
           "कॉपी": "copy", "पेस्ट": "paste", "सेलेक्ट ऑल": "select_all", "zoom reset": "zoom_reset",
           "select all and copy": "copy_all", "sab copy": "copy_all", "पूरा कॉपी": "copy_all"}
EXPLAIN = r"(?:and (?:explain|summari[zs]e)(?: it)?|aur (?:samjhao|batao)|और (?:समझाओ|बताओ))"
DO = r"(?:karo|kar do|करो|कर दो|khol do|kholo|खोलो|खोल दो)"


@dataclass(frozen=True)
class Intent:
    kind: str
    value: str = ""
    target: str = ""
    role: str = ""
    text: str = ""


def app(s):
    return APPS.get(s.casefold(), s)


def _browser_task(text):
    # Only strip an explicit browser at the edge. "in" inside a label stays intact.
    browser = r"(google chrome|microsoft edge|chrome|brave|edge|ब्रेव|क्रोम|एज)"
    target = ""
    if m := re.fullmatch(browser + r" (?:mein|me|में|pe|par|पर|पे|on) (.+)", text, re.I):
        target, text = app(m[1]).casefold(), m[2]
    elif m := re.fullmatch(r"(.+) (?:in|on) " + browser, text, re.I):
        text, target = m[1], app(m[2]).casefold()
    text = re.sub(r" (?:karo|kar do|करो|कर दो)$", "", text, flags=re.I)
    name = text.casefold()
    if name in ("browser map", "map browser", "browser dikhao", "ब्राउज़र दिखाओ"):
        return Intent("browser_map", "all", target)
    if name in ("tabs dikhao", "tab dikhao", "टैब दिखाओ"):
        return Intent("browser_map", "tabs", target)
    media = {"play": "play", "pause": "pause", "mute": "mute", "unmute": "unmute",
             "chalao": "play", "roko": "pause", "चलाओ": "play", "रोको": "pause",
             "म्यूट": "mute", "अनम्यूट": "unmute", "पॉज़": "pause"}
    if m := re.fullmatch(r"(?:(?:youtube|यूट्यूब) )?(?:(?:video|वीडियो) (.+)|(.+) (?:video|वीडियो))", name):
        action = media.get(m[1] or m[2])
        if action:
            return Intent("browser_media", action, target, "button")
    if m := re.fullmatch(r"(?:(?:switch to|go to|select|focus) )?(?:tab|टैब) (?:number |नंबर |#)?([1-9१-९]\d?)(?: (?:pe jao|par jao|पर जाओ|kholo|खोलो))?", name):
        return Intent("browser_index", str(int(m[1])), target, "tab")
    if m := re.fullmatch(r"(?:list|show) (tabs|links|buttons|fields|toolbar|controls)(?: page ([1-9]\d?))?", name):
        return Intent("browser_map", m[1], target, text=m[2] or "1")
    if m := re.fullmatch(r"(?:locate|where is|hover(?: over)?|ढूंढो) (?:(tab|link|button|field|toolbar) )?(.+)", text, re.I):
        return Intent("browser_hover" if name.startswith("hover") else "browser_locate",
                      m[2], target, (m[1] or "").casefold())
    if m := re.fullmatch(r"(?:switch to|select|focus) tab (.+)", text, re.I):
        return Intent("browser_switch", m[1], target, "tab")
    if m := re.fullmatch(r"(?:switch to (.+) tab|(.+?) (?:tab (?:pe|par) jao|टैब पर जाओ))", text, re.I):
        return Intent("browser_switch", m[1] or m[2], target, "tab")
    if m := re.fullmatch(r"(?:close tab (.+)|close (.+) tab|(.+?) (?:tab band|टैब बंद))", text, re.I):
        return Intent("browser_close", m[1] or m[2] or m[3], target, "tab")
    if m := re.fullmatch(r"click (link|button|toolbar) (.+)", text, re.I):
        return Intent("browser_click", m[2], target, m[1].casefold())
    if m := re.fullmatch(r"(?:focus|click) field (.+)", text, re.I):
        return Intent("browser_focus", m[1], target, "field")
    if m := re.fullmatch(r"(.+?) (field|box|button|link|फ़ील्ड|बॉक्स|बटन|लिंक) (?:pe|par|पर) (click|क्लिक|hover)", text, re.I):
        role = {"button": "button", "बटन": "button", "link": "link", "लिंक": "link"}.get(m[2].casefold(), "field")
        action = "hover" if m[3].casefold() == "hover" else "focus" if role == "field" else "click"
        return Intent("browser_" + action, m[1], target, role)
    if m := re.fullmatch(r"(.+?) (?:field|box|फ़ील्ड|बॉक्स) (?:me|mein|में) (.+) (?:type|likho|टाइप|लिखो)", text, re.I):
        return Intent("browser_type", m[1], target, "field", m[2])
    if m := re.fullmatch(r"type (.+?) into field (.+)", text, re.I):
        return Intent("browser_type", m[2], target, "field", m[1])
    return None


def _search(text):
    browser = r"(google chrome|chrome|brave|edge|ब्रेव|क्रोम|एज)"
    target = ""
    if m := re.fullmatch(browser + r" (?:mein|me|में|pe|par|पर|पे|on) (.+)", text, re.I):
        target, text = app(m[1]).casefold(), m[2]
    elif m := re.fullmatch(r"(.+) (?:in|on) " + browser, text, re.I):
        text, target = m[1], app(m[2]).casefold()
    service = r"(youtube|यूट्यूब|google|गूगल)"
    if m := re.fullmatch(r"(?:search|सर्च) (.+?) (?:on|in) " + service, text, re.I):
        site, q = m[2], m[1]
    elif m := re.fullmatch(r"(?:(?:search|सर्च) )?" + service +
                           r"(?: (?:pe|par|पर|पे|mein|में))? (?:search |सर्च )?(?:for )?(.+)", text, re.I):
        site, q = m[1], m[2]
    elif m := re.fullmatch(r"(?:search for|web search) (.+)", text, re.I):
        site, q = "google", m[1]
    else:
        return None
    kind = "youtube" if site.casefold() in ("youtube", "यूट्यूब") else "google"
    if kind == "google" and re.search(r" " + EXPLAIN + "$", q, re.I):
        q = re.sub(r" " + EXPLAIN + "$", "", q, flags=re.I)
        kind = "google_research" if not target else "google"
    q = re.sub(r" (?:search |सर्च )?" + DO + "$", "", q, flags=re.I)
    return Intent(kind, q, target)


def parse(text: str) -> Intent | None:
    text = re.sub(r"^(?:hey jarvis|jarvis|जार्विस|please)[, ]+", "", text, flags=re.I)
    if m := re.fullmatch(r"(?:research karo|research|explain|समझाओ|रिसर्च करो) (.+)", text, re.I):
        return Intent("research", m[1])
    if browser_task := _browser_task(text):
        return browser_task
    if search := _search(text):
        return search
    if m := re.fullmatch(r"(.+?) (?:khol do|kholo|खोलो|खोल दो|open karo|ओपन करो)", text, re.I):
        if not re.search(r" (?:mein|me|में) ", text, re.I):
            return Intent("open", app(m[1]).casefold())
    if m := re.fullmatch(r"(?:open|खोलो) (.+)", text, re.I):
        return Intent("open", app(m[1]).casefold())

    target = ""
    if not text.lower().startswith("show me ") and (m := re.fullmatch(r"(.+?) (?:mein|me|में) (.+)", text, re.I)):
        target, text = app(m[1]), m[2]
    elif m := re.fullmatch(r"(.+) in (.+)", text, re.I):
        text, target = m[1], app(m[2])
    text = re.sub(r" " + DO + "$", "", text, flags=re.I)
    if m := re.fullmatch(r"(?:mark|highlight|show me|मार्क) (.+)", text, re.I):
        return Intent("mark", m[1], target)
    if m := re.fullmatch(r"(.+?)(?: ko| को)? (?:mark|highlight|मार्क)", text, re.I):
        return Intent("mark", m[1], target)
    if m := re.fullmatch(r"(?:read page|read screen|summarize page|पेज पढ़ो)(?: (?:about )?(.+))?", text, re.I):
        return Intent("read", m[1] or "", target)
    if m := re.fullmatch(r"(?:scan page for|scroll to find|ढूँढो) (.+)", text, re.I):
        return Intent("scan", m[1], target)
    if m := re.fullmatch(r"(?:find on page|find text|पेज पर खोजो) (.+)", text, re.I):
        return Intent("find", m[1], target)
    if m := re.fullmatch(r"(?:scroll (down|up)|(नीचे|ऊपर) स्क्रॉल|(?:neeche|niche) scroll|upar scroll)", text, re.I):
        up = m[1] and m[1].lower() == "up" or m[2] == "ऊपर" or text.lower().startswith("upar")
        return Intent("scroll", "up" if up else "down", target)
    name = re.sub(r"^(?:shortcut |press )", "", text.casefold())
    key = ALIASES.get(name, name.replace(" ", "_"))
    if key not in SHORTCUT_PRESETS and key != "copy_all":
        key = next((k for k, v in SHORTCUT_PRESETS.items() if v == name.replace("control", "ctrl")), None)
    return Intent("shortcut", key, target) if key else None


def _fail(code, detail, **more):
    return {"ok": False, "code": code, "detail": detail, **more}


def _observe(task, ad, gate, hwnd, browser=False):
    window = str(hwnd) if task.target else None
    if task.kind == "mark":
        result = find_on_screen(task.value, window_title=window, method="uia" if browser else "auto",
                                show_marker=True, max_results=3,
                                adapters=ad, gate=gate)
        if result.get("ambiguous"):
            return _fail("AMBIGUOUS", "Several matches. Give a more specific name.")
        if not result.get("overlay_marked"):
            return {**result, "ok": False, "code": "MARKER_UNAVAILABLE" if result.get("count") else result.get("code")}
        return {"ok": True, "code": "OK", "overlay_marked": True, "untrusted": True,
                "match": safe_label(result["matches"][0]["name"])[:80]}
    result = inspect_screen_map(window_title=window, compact=False, max_elements=400, adapters=ad, gate=gate)
    if not result["ok"]:
        return result
    lines = [e["name"] for e in result["elements"] if e["type"] in ("Text", "Hyperlink", "ListItem", "Document", "Heading")]
    points = rank_lines(task.value, lines, limit=5)
    if not points:
        return _fail("NO_EVIDENCE", "No matching readable text. Try a narrower phrase or the next page.",
                     truncated=result["truncated"])
    return {"ok": True, "code": "OK", "points": points, "scope": "visible UI text", "untrusted": True,
            "truncated": result["truncated"], "engine": result.get("engine"), "cache_hit": result.get("cache_hit")}


def _scan(task, ad, gate, hwnd, identity):
    """At most three scrolls. Re-read even the last viewport. Never infer whole-document coverage."""
    deadline = ad.clock.monotonic() + 9
    previous = None
    last_view = False
    reason = "view_limit"
    views = 0
    for _ in range(4):
        if ad.clock.monotonic() > deadline:
            reason = "deadline"
            break
        if gate.get_effective_pause()[0]:
            return _fail("PAUSED", "Scan stopped.", blocked=True)
        if ad.win32.get_foreground_hwnd() != hwnd or ad.win32.get_window_pid_and_start(hwnd) != identity:
            return _fail("TARGET_CHANGED", "Scan stopped after window change.")
        data = inspect_screen_map(compact=False, max_elements=400, timeout_s=1.4, fresh=True, adapters=ad, gate=gate)
        if not data.get("ok"):
            return data
        views += 1
        lines = [e["name"] for e in data["elements"] if e["type"] in ("Text", "Hyperlink", "ListItem", "Document", "Heading")]
        matches = [safe_label(line) for line in lines if task.value.casefold() in line.casefold()]
        if matches:
            return {"ok": True, "code": "OK", "points": list(dict.fromkeys(matches))[:4],
                    "verified": True, "untrusted": True, "scope": "visible match", "views": views}
        if not lines or lines == previous or last_view:
            reason = "no_text" if not lines else "end" if last_view else "unchanged"
            break
        if views == 4:
            break
        previous = lines
        moved = smart_scroll(direction="down", amount=3, window_title=str(hwnd), mode="fast",
                             allow_visual_fallback=False, show_marker=True, adapters=ad, gate=gate)
        if not moved.get("ok"):
            return moved
        if moved.get("at_end") and moved.get("steps_executed") == 0:
            reason = "end"
            break
        last_view = moved.get("at_end", False)
        ad.clock.sleep(0.1)
    return _fail("NO_EVIDENCE", "No match in the inspected views.", views=views, stop=reason, partial=True)


def execute(task, *, dry_run, request_id, gate, adapters):
    """Bounded skills with per-step checks and no automatic retry of mutations."""
    if sensitive(task.target) or (task.kind in ("find", "mark", "scan", "read", "research", "google_research")
                                  and sensitive(task.value)):
        return blocked()
    if task.kind in ("google", "youtube"):
        from .visible_search import search
        return search(task.kind, task.value, task.target, dry_run=dry_run, request_id=request_id,
                      gate=gate, adapters=adapters)
    if task.kind in ("research", "google_research"):
        if len(task.value) > 300:
            return _fail("INVALID_INPUT", "Use at most 300 characters for research.")
        if dry_run:
            return {"ok": True, "code": "DRY_RUN", "plan": [task.kind, "rank", "extract", "cite"]}
        return research(task.value, gate=gate, google_only=task.kind == "google_research")
    if task.kind == "find" and len(task.value) > 150:
        return _fail("INVALID_INPUT", "Find text must be at most 150 characters.")
    from .browser_controls import TAB_KEYS, browser_command
    if task.kind.startswith("browser_"):
        return browser_command(task, adapters, gate, request_id, dry_run)
    shortcuts = []
    if task.kind == "find":
        shortcuts = ["find"]
    if task.kind == "shortcut":
        shortcuts = ["select_all", "copy"] if task.value == "copy_all" else [task.value]
    if dry_run:
        if task.kind == "shortcut" and task.value == "close_tab" and task.target.casefold() != "firefox":
            return {"ok": True, "code": "DRY_RUN", "target": task.target or "foreground",
                    "plan": ["focus_browser", "selected_tab", "tab_close_control", "verify_close"], "keys": []}
        return {"ok": True, "code": "DRY_RUN", "target": task.target or "foreground",
                "plan": (["focus"] if task.target else []) + [task.kind],
                "keys": [SHORTCUT_PRESETS[k] for k in shortcuts]}
    ad = adapters or default_adapters()
    dec = gate.authorize("jarvis")
    if not dec.allowed:
        return _fail(dec.code.value, dec.reason, blocked=True)
    with gate.acquire_writer(timeout_s=0.5) as got:
        if not got:
            return _fail("OWNER_BUSY", "Another task is using the desktop.", blocked=True)
        payload = vars(task)
        if request_id:
            state, prev = gate.check_idempotency(request_id, payload=payload)
            if state:
                return _fail("INVALID_INPUT" if state == "mismatch" else "UNKNOWN_OUTCOME",
                             "Request already processed.", duplicate_blocked=True, previous=prev)
        target = BROWSERS.get(task.target.lower(), task.target)
        hwnd = ad.win32.find_hwnd_by_title(target) if target else ad.win32.get_foreground_hwnd()
        if not hwnd:
            return _fail("TARGET_NOT_FOUND", "No unique window. Use its exact title or handle.")
        pid, start = ad.win32.get_window_pid_and_start(hwnd)
        exe = ad.win32.get_window_process_name(pid).casefold().removesuffix(".exe")
        if ((task.kind == "shortcut" and task.value in BROWSER_KEYS) or task.kind == "find") and exe not in BROWSERS.values():
            return _fail("WRONG_APP", "Focus a supported browser or specify e.g. new tab in Chrome.")
        if target in BROWSERS.values() and target != exe:
            return _fail("WRONG_APP", "The window belongs to a different application.")
        if request_id:
            gate.record_idempotency(request_id, {"ok": False, "code": "UNKNOWN_OUTCOME"}, payload=payload)
        gate.record_emitted_cursor(*ad.win32.get_cursor_pos())
        if target and hwnd != ad.win32.get_foreground_hwnd():
            focused = window_action("focus", str(hwnd), adapters=ad, gate=gate)
            if not focused["ok"]:
                return focused
        if (ad.win32.get_foreground_hwnd() != hwnd or ad.win32.get_window_pid_and_start(hwnd) != (pid, start)):
            return _fail("TARGET_CHANGED", "Window changed.")
        browser = exe in BROWSERS.values()
        if task.kind in ("read", "mark"):
            result = _observe(task, ad, gate, hwnd, browser)
        elif task.kind == "scan":
            result = _scan(task, ad, gate, hwnd, (pid, start))
        elif task.kind == "scroll":
            result = smart_scroll(direction=task.value, window_title=str(hwnd) if target else None,
                                  allow_visual_fallback=not browser,
                                  adapters=ad, gate=gate)
        elif task.kind == "shortcut" and task.value in TAB_KEYS and exe in ("chrome", "brave", "msedge"):
            from .browser_controls import tab_shortcut
            result = tab_shortcut(task.value, SHORTCUT_PRESETS[task.value], hwnd, (pid, start), ad, gate)
        else:
            result = _shortcuts(task, shortcuts, ad, gate, hwnd)
        gate.record_idempotency(request_id, result, payload=payload)
        return result


def _shortcuts(task, shortcuts, ad, gate, hwnd):
    done = []
    sequence = getattr(ad.win32, "clipboard_sequence", lambda: None)
    for key in shortcuts:
        if key == "copy":
            before = sequence()
        result = send_hotkey(SHORTCUT_PRESETS[key], expected_hwnd=hwnd, adapters=ad, gate=gate)
        if not result["ok"]:
            return {**result, "completed": done}
        done.append(key)
    if task.kind == "find":
        # Never type into the website if Ctrl+F failed to move focus to the search box.
        for _ in range(10):
            if gate.get_effective_pause()[0] or ad.win32.get_foreground_hwnd() != hwnd:
                return _fail("TARGET_CHANGED", "Search interrupted.", completed=done)
            info = get_focused_element_safe(ad) or {}
            label = str(info.get("name", "")) + " " + str(info.get("automation_id", ""))
            if (info.get("runtime_id") and not info.get("is_password")
                    and (info.get("control_type") == 50004 or info.get("role", "").lower() in ("edit", "text box", "संपादन"))
                    and re.search(r"(?i)find|खोज", label)):
                return type_unicode_text(task.value, expected_hwnd=hwnd, adapters=ad, gate=gate,
                                         chunk_size=4, mode="fast", expected_field=info.get("runtime_id"))
            ad.clock.sleep(0.03)
        return _fail("FOCUS_UNCONFIRMED", "Find box not identified. No text entered.", completed=done)
    if done[-1] == "copy" and before is not None:
        for _ in range(10):
            if gate.get_effective_pause()[0] or ad.win32.get_foreground_hwnd() != hwnd:
                break
            current = sequence()
            if current and current != before:
                return {"ok": True, "code": "OK", "completed": done, "verified": True,
                        "verification": "clipboard sequence changed, content unread"}
            ad.clock.sleep(0.025)
        return _fail("UNKNOWN_OUTCOME", "Clipboard change not observed. No retry.", completed=done)
    return {"ok": True, "code": "OK", "completed": done, "verified": False, "status": "keys_sent"}
