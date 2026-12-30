"""One visible browser search. Keep browser data local and never replay input."""
from __future__ import annotations

import hashlib
import re
from urllib.parse import parse_qs, urlsplit

from .adapters import default_adapters, get_focused_element_safe
from .config import is_protected_window_title
from .input_control import mouse_action, send_hotkey, type_unicode_text
from .overlay_bridge import show_input_activity
from .search_apps import window_action
from .windows_engine import view

BROWSERS = {"brave": "brave", "chrome": "chrome", "edge": "msedge"}
RESULT_PATHS = {"youtube": ("/results", "search_query"), "google": ("/search", "q")}
HOSTS = {"youtube": {"youtube.com", "www.youtube.com", "m.youtube.com"},
         "google": {"google.com", "www.google.com", "google.co.in", "www.google.co.in"}}
LABELS = {"search", "search youtube", "youtube search", "search google", "google search",
          "search query", "खोजें", "खोज", "सर्च करें", "खोजें या टाइप करें"}
PLAN = ["focus_browser", "select_tab_or_open_home", "click_field", "verify_focus",
        "type", "verify_text", "submit_once", "verify_results"]


class Interrupted(Exception):
    def __init__(self, code, reason):
        self.code, self.reason = code, reason


def _checked(result):
    if not result or not result.get("ok"):
        r = result or {}
        raise Interrupted(r.get("code", "VIEW_UNAVAILABLE"),
                          r.get("detail") or r.get("reason") or "Could not confirm the browser control.")
    return result


def _unique(items, message):
    if len(items) != 1:
        raise Interrupted("AMBIGUOUS" if items else "TARGET_NOT_FOUND", message)
    return items[0]


def _site_url(page, site):
    url = (page.get("address") or "").strip()
    try:
        parsed = urlsplit(url if "://" in url else "https://" + url)
    except ValueError:
        return None
    if parsed.scheme == "https" and parsed.netloc.casefold() in HOSTS[site]:
        return parsed
    return None


def plain_search_url(url):
    """Recognize just the old search shortcuts, preserving explicit filters and deep links."""
    for site, (path, key) in RESULT_PATHS.items():
        parsed = _site_url({"address": url}, site)
        if parsed and parsed.path == path and not parsed.fragment:
            params = parse_qs(parsed.query, keep_blank_values=True)
            if set(params) == {key} and len(params[key]) == 1:
                return site, params[key][0]
    return None


def _results(page, site, query):
    url = _site_url(page, site)
    path, key = RESULT_PATHS[site]
    if not url or url.path != path or parse_qs(url.query).get(key) != [query]:
        return False
    title = page["title"].casefold()
    return query.casefold() in title and site in title


def _tab_for_site(row, site):
    title = re.sub(r" - (?:Memory usage|Audio playing|Muted).*", "", row["name"], flags=re.I)
    pattern = (r"(?:^| - )YouTube(?: \(\d+\))?$" if site == "youtube"
               else r"(?:^Google$| - Google (?:Search|खोज)$)")
    return re.search(pattern, re.sub(r"^\(\d+\) ", "", title), re.I) is not None


def _browser(ad, requested):
    w = ad.win32
    hwnd = w.get_foreground_hwnd()
    def process(handle):
        pid, _ = w.get_window_pid_and_start(handle)
        return w.get_window_process_name(pid).casefold().removesuffix(".exe")
    active = process(hwnd)
    name = next((k for k, v in BROWSERS.items() if v == active), None)
    if name and requested in ("auto", name):
        return hwnd, name
    if requested == "auto":
        raise Interrupted("TARGET_NOT_FOUND", "Focus a browser or specify Brave, Chrome or Edge.")
    hwnd = w.find_hwnd_by_title(BROWSERS[requested])
    if not hwnd or process(hwnd) != BROWSERS[requested]:
        raise Interrupted("TARGET_NOT_FOUND", f"Focus the intended {requested} window and profile.")
    return hwnd, requested


class VisibleSearch:
    def __init__(self, site, query, browser, ad, gate):
        self.site, self.query, self.browser = site, query, browser
        self.ad, self.win, self.gate = ad, ad.win32, gate
        self.clock = ad.clock
        self.stage = "focus_browser"
        self.completed = []
        self.submitted = False
        self.deadline = self.clock.monotonic() + 12

    def check(self):
        if self.gate.get_effective_pause()[0]:
            raise Interrupted("PAUSED", "Search paused.")
        if self.clock.monotonic() >= self.deadline:
            raise Interrupted("TIMEOUT", "Search deadline reached.")
        if (self.win.get_foreground_hwnd() != self.hwnd or
                self.win.get_window_pid_and_start(self.hwnd) != self.identity or
                is_protected_window_title(self.win.get_window_title(self.hwnd))):
            raise Interrupted("TARGET_CHANGED", "Browser focus or window changed.")

    def read(self):
        self.check()
        page = _checked(view.call("browser", hwnd=self.hwnd, pid=self.identity[0], timeout=1.5))
        self.check()
        tabs = [r for r in page["rows"] if r["role"] == "TabItem"]
        current = _unique([t for t in tabs if t["selected"] and t["id"]], "Cannot identify the selected tab.")
        return {**page, "tabs": tabs, "tab": current["id"]}

    def wait(self, predicate, seconds, detail, *, tab=None):
        end = self.clock.monotonic() + seconds
        delay = 0.025
        while True:
            self.check()
            try:
                page = self.read()
                if tab and page["tab"] != tab:
                    raise Interrupted("TARGET_CHANGED", "Selected tab changed.")
                if predicate(page):
                    return page
            except Interrupted as exc:
                if exc.code != "PAGE_UNAVAILABLE":
                    raise
            if self.clock.monotonic() >= end:
                raise Interrupted("UNKNOWN_OUTCOME", detail)
            self.clock.sleep(delay)
            delay = min(0.18, delay * 1.7)

    def click(self, row, label):
        self.check()
        if not row["enabled"] or not row["id"]:
            raise Interrupted("TARGET_CHANGED", "Control unavailable.")
        left, top, width, height = row["rect"]
        x, y = left + width // 2, top + height // 2
        dpi = self.win.get_dpi_for_hwnd(self.hwnd)
        def still_under_cursor():
            self.check()
            if (self.win.window_from_point(x, y) != self.hwnd or
                    self.win.get_dpi_for_hwnd(self.hwnd) != dpi):
                return False
            return bool((view.call("hit", hwnd=self.hwnd, x=x, y=y, id=row["id"], timeout=0.4) or {}).get("ok"))
        _checked(mouse_action("click", x, y, mode="fast", expected_hwnd=self.hwnd, before_click=still_under_cursor,
                              marker_label=label, marker_bounds=tuple(row["rect"]), show_marker=True,
                              adapters=self.ad, gate=self.gate))
        self.completed.append(label)

    def field(self, row, value=None):
        deadline = self.clock.monotonic() + 0.35
        digest = hashlib.sha256(value.encode()).hexdigest()[:16] if value is not None else None
        while True:
            self.check()
            info = get_focused_element_safe(self.ad) or {}
            if info.get("is_password"):
                raise Interrupted("PROTECTED_TARGET", "Protected field.")
            if info.get("runtime_id") == row["id"] and info.get("control_type") in (50003, 50004):
                if digest is None or (info.get("value_hash") == digest and info.get("value_len") == len(value)):
                    return
            if self.clock.monotonic() >= deadline:
                raise Interrupted("FOCUS_UNCONFIRMED" if digest is None else "UNKNOWN_OUTCOME",
                                  "Could not verify the focused field or its text. No submit.")
            self.clock.sleep(0.02)

    def enter(self, row, value, page, home=False):
        def check_tab():
            # Chromium can reuse the same address control across different tabs.
            current = self.read()
            if current["tab"] != page["tab"] or (not home and not _site_url(current, self.site)):
                raise Interrupted("TARGET_CHANGED", "Tab or site changed. Input stopped.")

        self.stage = "homepage" if home else "click_field"
        self.click(row, "Address" if home else "Search box")
        self.stage = "verify_focus"
        check_tab()
        self.field(row)
        opts = dict(mode="fast", expected_hwnd=self.hwnd, expected_field=row["id"],
                    adapters=self.ad, gate=self.gate)
        self.stage = "type_home" if home else "type"
        _checked(send_hotkey("ctrl+a", **opts))
        _checked(type_unicode_text(value, chunk_size=1, **opts))
        self.stage = "verify_text"
        check_tab()
        self.field(row, value)
        self.completed.append("Text verified")
        self.stage = "open_home" if home else "submit_once"
        if not home:
            self.submitted = True
        _checked(send_hotkey("enter", **opts))
        self.completed.append("Open home" if home else "Search sent")

    def select_site(self, page):
        if _site_url(page, self.site):
            return page
        self.stage = "select_tab"
        matches = [r for r in page["tabs"] if _tab_for_site(r, self.site)]
        if matches:
            tab = _unique(matches, "Several matching tabs. Focus the intended one.")
            if page["tab"] == tab["id"]:
                raise Interrupted("SITE_UNCONFIRMED", "Cannot verify the website address.")
            self.click(tab, "Select tab")
            page = self.wait(lambda p: p["tab"] == tab["id"], 1, "Tab selection unconfirmed.")
        else:
            self.stage = "new_tab"
            button = _unique([r for r in page["rows"] if r["role"] == "Button" and
                              r["name"].casefold() == "new tab"], "Open the site in this browser first.")
            self.click(button, "New tab")
            old = {r["id"] for r in page["tabs"]}
            page = self.wait(lambda p: p["tab"] not in old and
                             p["title"].casefold() in ("new tab", "start page", "नया टैब"),
                             1.5, "New tab unconfirmed. No address entered.")
            addr = _unique([r for r in page["rows"] if r["role"] == "Address"], "No unique address bar.")
            self.enter(addr, f"https://www.{self.site}.com/", page, home=True)
        return self.wait(lambda p: _site_url(p, self.site), 3, "Site not confirmed.", tab=page["tab"])

    def run(self):
        self.hwnd, self.browser = _browser(self.ad, self.browser)
        self.identity = self.win.get_window_pid_and_start(self.hwnd)
        if self.gate.get_effective_pause()[0]:
            raise Interrupted("PAUSED", "Search paused.")
        if self.win.get_foreground_hwnd() != self.hwnd:
            _checked(window_action("focus", str(self.hwnd), adapters=self.ad, gate=self.gate))
        self.check()
        show_input_activity("Locate search")
        page = self.select_site(self.read())
        if _results(page, self.site, self.query):
            return "already_open"
        self.stage = "find_field"
        def fields(p):
            if not _site_url(p, self.site):
                raise Interrupted("TARGET_CHANGED", "Site changed.")
            return [r for r in p["rows"] if r["role"] in ("Edit", "ComboBox") and
                    (r["name"].strip().casefold() in LABELS or r["aid"] in ("search", "APjFqb"))]
        if not fields(page):
            page = self.wait(fields, 1.6, "Search field unavailable. Check for a dialog.", tab=page["tab"])
        row = _unique(fields(page), "Multiple search fields. No input sent.")
        self.enter(row, self.query, page)
        self.stage = "verify_results"
        self.wait(lambda p: _results(p, self.site, self.query), 4,
                  "Search sent once. Could not verify the results page.", tab=page["tab"])
        return "results_page"


def search(site, query, browser="auto", *, dry_run=False, request_id=None, adapters=None, gate=None):
    from .gate import get_gate
    browser = (browser or "auto").strip().casefold()
    q = (query or "").strip()
    if (site not in HOSTS or browser not in (*BROWSERS, "auto") or not q or len(q) > 200
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in query)):
        return {"ok": False, "code": "INVALID_INPUT", "detail": "Use a single-line search of 1–200 characters."}
    if dry_run:
        return {"ok": True, "code": "DRY_RUN", "site": site, "browser": browser, "plan": PLAN}
    g = gate or get_gate()
    decision = g.authorize("jarvis")
    if not decision.allowed:
        return {"ok": False, "blocked": True, "code": decision.code.value, "detail": decision.reason}
    payload = {"action": "visible_search", "browser": browser, "site": site, "query": q}
    with g.acquire_writer(timeout_s=0.5) as got:
        if not got:
            return {"ok": False, "code": "OWNER_BUSY", "blocked": True}
        state, _ = g.check_idempotency(request_id, payload=payload)
        if state:
            return {"ok": False, "code": "INVALID_INPUT" if state == "mismatch" else "UNKNOWN_OUTCOME",
                    "duplicate_blocked": True}
        g.record_idempotency(request_id, {"ok": False, "code": "UNKNOWN_OUTCOME"}, payload=payload)
        flow = VisibleSearch(site, q, browser, adapters or default_adapters(), g)
        try:
            method = flow.run()
            result = {"ok": True, "code": "OK", "verified": True, "search_verified": True,
                      "verification_method": method}
            show_input_activity("Search verified", 350)
        except Interrupted as exc:
            result = {"ok": False, "code": exc.code, "detail": exc.reason, "stage": flow.stage,
                      "verified": False, "search_verified": False, "submit_attempted": flow.submitted}
        result.update(site=site, browser=flow.browser, completed=flow.completed)
        g.record_idempotency(request_id, result, payload=payload)
        return result
