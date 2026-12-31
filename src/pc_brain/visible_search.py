"""One visible browser search. Keep browser data local and never replay input."""
from __future__ import annotations

import os
import re
import threading
from urllib.parse import parse_qs, urlsplit

from .adapters import RealWin32Adapter, default_adapters
from .browser_session import BROWSERS, BrowserSession, Interrupted, _checked, _unique, guarded, view
from .config import APP_REGISTRY
from .input_control import send_hotkey, type_unicode_text
from .overlay_bridge import show_input_activity
from .search_apps import open_target
from .windows_engine import actuator
from . import security_guard

RESULT_PATHS = {"youtube": ("/results", "search_query"), "google": ("/search", "q")}
HOSTS = {"youtube": {"youtube.com", "www.youtube.com", "m.youtube.com"},
         "google": {"google.com", "www.google.com", "google.co.in", "www.google.co.in"}}
LABELS = {"search", "search youtube", "youtube search", "search google", "google search",
          "search query", "खोजें", "खोज", "सर्च करें", "खोजें या टाइप करें"}
PLAN = ["focus_browser", "select_tab_or_open_home", "click_field", "verify_focus",
        "type", "verify_text", "submit_once", "verify_results"]
BLANK_TITLES = {"new tab", "start page", "नया टैब"}


def _site_url(page, site):
    # A pending address in Brave can already say YouTube while the old
    # document still contains the new-tab search field.
    if page.get("documentUrl") is False and site not in page.get("title", "").casefold():
        return None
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


def _find_search_button(rows, row):
    """Find the single enabled YouTube Search button adjacent to the active search box."""
    x, y, w, h = row["rect"]
    choices = [r for r in rows if r.get("zone") == "page" and r["role"] == "Button"
               and r["name"].strip().casefold() in ("search", "search youtube", "खोजें", "सर्च करें")
               and x + w - h <= r["rect"][0] <= x + w + 3 * h
               and y <= r["rect"][1] + r["rect"][3] // 2 <= y + h]
    if len(choices) == 1 and choices[0]["enabled"] and choices[0]["id"]:
        return choices[0]
    return None


def _tab_for_site(row, site):
    title = re.sub(r" - (?:Memory usage|Audio playing|Muted).*", "", row["name"], flags=re.I)
    pattern = (r"(?:^| - )YouTube(?: \(\d+\))?$" if site == "youtube"
               else r"(?:^Google$| - Google (?:Search|खोज)$)")
    return re.search(pattern, re.sub(r"^\(\d+\) ", "", title), re.I) is not None


class VisibleSearch(BrowserSession):
    def __init__(self, site, query, browser, ad, gate):
        super().__init__(browser, ad, gate)
        self.site, self.query = site, query
        self.submitted = False
        self.timing = {}
        self.last_mark = self.clock.monotonic()

    def mark(self, name):
        now = self.clock.monotonic()
        self.timing[name] = round((now - self.last_mark) * 1000, 1)
        self.last_mark = now

    def start_browser(self):
        try:
            self.focus()
            return
        except Interrupted as exc:
            running = getattr(self.win, "app_running", None)
            if (exc.code != "TARGET_NOT_FOUND" or self.browser not in BROWSERS
                    or self.browser not in APP_REGISTRY or not running
                    or running(BROWSERS[self.browser] + ".exe")):
                raise
        # Explicit named browser only. Use the normal gated app launcher with
        # no URL or flags, and bind only to the window of the returned PID.
        self.stage = "open_browser"
        try:
            launched = _checked(open_target(self.browser, adapters=self.ad, gate=self.gate))
        except OSError:
            raise Interrupted("TARGET_NOT_FOUND", "Could not start the requested browser.") from None
        end = self.clock.monotonic() + 4
        while self.clock.monotonic() < end:
            if self.gate.get_effective_pause()[0]:
                raise Interrupted("PAUSED", "Browser start interrupted.")
            hwnd = self.win.get_foreground_hwnd()
            if (hwnd and self.win.get_window_pid_and_start(hwnd)[0] == launched["pid"] and
                    self.win.find_hwnd_by_title(BROWSERS[self.browser]) == hwnd):
                self.focus()
                if self.hwnd != hwnd or self.identity[0] != launched["pid"]:
                    raise Interrupted("TARGET_CHANGED", "Browser changed during startup.")
                self.completed.append("Open browser")
                return
            self.clock.sleep(.08)
        raise Interrupted("TARGET_NOT_FOUND", "Select the requested browser window and profile first.")

    def enter(self, row, value, page, home=False):
        def check_tab():
            # Chromium can reuse the same address control across different tabs.
            current = self.read("state")
            if current["tab"] != page["tab"] or (not home and not _site_url(current, self.site)):
                raise Interrupted("TARGET_CHANGED", "Tab or site changed. Input stopped.")

        self.stage = "homepage" if home else "click_field"
        if not home:
            self.mark("locate")
        def refresh_field(px, py):
            fresh = self.read()
            if (fresh["tab"] != page["tab"] or fresh["address"] != page["address"]
                    or not _site_url(fresh, self.site)):
                return False
            fields = self._fields(fresh)
            if len(fields) != 1 or not fields[0]["enabled"] or any(
                    fields[0][key] != row[key] for key in ("id", "role", "name")):
                return False
            left, top, width, height = fields[0]["rect"]
            return left + 3 <= px < left + width - 3 and top + 3 <= py < top + height - 3

        self.click(row, "Address" if home else "Search box",
                   refresh_field=refresh_field if not home and page.get("documentUrl") else None)
        self.stage = "verify_focus"
        check_tab()
        self.field(row)
        if not home:
            self.mark("click_focus")
        opts = dict(mode="fast", expected_hwnd=self.hwnd, expected_field=row["id"], browser_stamp=self.stamp,
                    adapters=self.ad, gate=self.gate)
        self.stage = "type_home" if home else "type"
        _checked(send_hotkey("ctrl+a", **opts))
        _checked(type_unicode_text(value, chunk_size=1, verify_text=False, **opts))
        self.stage = "verify_text"
        check_tab()
        self.field(row, value)
        self.completed.append("Text verified")
        self.stage = "open_home" if home else "submit_once"
        # On YouTube an open suggestions popup can consume Enter. Choose one
        # submission method up front. Never press Enter after a button click.
        # Updated native workers include page Search buttons in the initial
        # narrow scan, avoiding a slow post-typing full-tree map scan.
        button = None
        if not home and self.site == "youtube" and page.get("documentUrl"):
            if page.get("searchButtons"):
                button = _find_search_button(page["rows"], row)
                if button is None:
                    live = self.read("search")
                    if live["tab"] != page["tab"] or not _site_url(live, self.site):
                        raise Interrupted("TARGET_CHANGED", "Search tab changed. No submit.")
                    opts["browser_stamp"] = self.stamp
                    current = _unique(self._fields(live), "Search field changed. No submit.")
                    if current["id"] != row["id"] or not current["enabled"]:
                        raise Interrupted("TARGET_CHANGED", "Search field changed. No submit.")
                    button = _find_search_button(live["rows"], current)
            else:
                try:
                    live = self.read("map")
                except Interrupted as exc:
                    if exc.code != "VIEW_TOO_LARGE":
                        raise
                    live = self.read()
                if live["tab"] != page["tab"] or not _site_url(live, self.site):
                    raise Interrupted("TARGET_CHANGED", "Search tab changed. No submit.")
                opts["browser_stamp"] = self.stamp
                self.field(row, value)
                current = _unique([r for r in live["rows"] if r["id"] == row["id"] and r["enabled"]
                                   and r["role"] in ("Edit", "ComboBox") and r.get("zone") == "page"],
                                  "Search field changed. No submit.")
                button = _find_search_button(live["rows"], current)
        if button:
            def refresh_button(px, py):
                fresh = self.read("search" if page.get("searchButtons") else "map")
                if (fresh["tab"] != page["tab"] or fresh["address"] != page["address"]
                        or not _site_url(fresh, self.site)):
                    return False
                fields = self._fields(fresh)
                if len(fields) != 1 or fields[0]["id"] != row["id"] or not fields[0]["enabled"]:
                    return False
                refreshed = _find_search_button(fresh["rows"], fields[0])
                if (not refreshed or not refreshed["enabled"] or any(
                        refreshed[key] != button[key] for key in ("id", "role", "name"))):
                    return False
                left, top, width, height = refreshed["rect"]
                return left + 3 <= px < left + width - 3 and top + 3 <= py < top + height - 3

            def verify_submit():
                check_tab()
                self.field(row, value)
                self.submitted = True

            self.click(button, "Search button", preflight=verify_submit, refresh_field=refresh_button)
        else:
            if not home:
                self.submitted = True
            _checked(send_hotkey("enter", **opts))
        if not home:
            self.mark("type_submit")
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
            if not (page.get("blank") and page["title"].casefold() in BLANK_TITLES):
                self.stage = "new_tab"
                button = _unique([r for r in page["rows"] if r["role"] == "Button" and
                                  r["name"].casefold() in ("new tab", "नया टैब")], "Open the site in this browser first.")
                self.click(button, "New tab")
                old = {r["id"] for r in page["tabs"]}
                page = self.wait(lambda p: p["tab"] not in old and
                                 p["title"].casefold() in BLANK_TITLES,
                                 1.5, "New tab unconfirmed. No address entered.")
            addr = _unique([r for r in page["rows"] if r["role"] == "Address"], "No unique address bar.")
            self.enter(addr, f"https://www.{self.site}.com/", page, home=True)
        return self.wait(lambda p: _site_url(p, self.site), 6, "Site not confirmed.", tab=page["tab"])

    def _fields(self, page):
        if not _site_url(page, self.site):
            raise Interrupted("TARGET_CHANGED", "Site changed.")
        return [r for r in page["rows"] if r["role"] in ("Edit", "ComboBox") and
                (r["name"].strip().casefold() in LABELS or r["aid"] in ("search", "APjFqb"))]

    def run(self):
        self.start_browser()
        # Overlap the cold input-worker handshake with UIA startup. Only ping
        # here. Every real input still passes through the guarded adapter.
        if isinstance(self.win, RealWin32Adapter) and self.ad.input_backend is None and actuator.stream is None:
            threading.Thread(target=actuator.ready, name="jarvis-input-warmup", daemon=True).start()
        show_input_activity("Locate search")
        self.stage = "inspect_browser"
        page = self.wait(lambda p: True, 1.5, "Browser view unavailable. No input sent.", reuse_first=True)
        if page.get("cache_hit"):
            # The worker checks the tab and reads the live document URL and title
            # even on a cache hit. A miss must never lead to input on cached rows.
            if page.get("documentUrl") and _results(page, self.site, self.query):
                self.results_page = page
                return "already_open"
            fresh = self.read()
            if page["tab"] != fresh["tab"] or page["address"] != fresh["address"]:
                raise Interrupted("TARGET_CHANGED", "Page changed before search. No input sent.")
            page = fresh
        page = self.select_site(page)
        if _results(page, self.site, self.query):
            self.results_page = page
            return "already_open"
        self.stage = "find_field"
        if not self._fields(page):
            page = self.wait(self._fields, 3.5, "Search field unavailable. Check for a dialog.", tab=page["tab"])
        row = _unique(self._fields(page), "Multiple search fields. No input sent.")
        self.enter(row, self.query, page)
        self.stage = "verify_results"
        self.results_page = self.wait(lambda p: _results(p, self.site, self.query), 6,
                                      "Search sent once. Could not verify the results page.",
                                      tab=page["tab"], state_first=True)
        self.mark("results")
        return "results_page"


def search(site, query, browser="auto", *, dry_run=False, request_id=None, adapters=None, gate=None):
    from .gate import get_gate
    browser = (browser or "auto").strip().casefold()
    q = (query or "").strip()
    if security_guard.sensitive(q):
        return security_guard.blocked()
    if (site not in HOSTS or browser not in (*BROWSERS, "auto") or not q or len(q) > 200
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in query)):
        return {"ok": False, "code": "INVALID_INPUT", "detail": "Use a single-line search of 1–200 characters."}
    if dry_run:
        plan = (["open_if_closed"] if browser != "auto" else []) + PLAN
        return {"ok": True, "code": "DRY_RUN", "site": site, "browser": browser, "plan": plan}
    g = gate or get_gate()
    payload = {"action": "visible_search", "browser": browser, "site": site, "query": q}
    flow = VisibleSearch(site, q, browser, adapters or default_adapters(), g)

    def run():
        method = flow.run()
        show_input_activity("Search verified", 350)
        return {"ok": True, "code": "OK", "verified": True, "search_verified": True,
                "verification_method": method, "site": site, "completed": flow.completed}

    result = guarded(flow, request_id, payload, run)
    if os.environ.get("JARVIS_SEARCH_TIMING") == "1" and flow.timing:
        result["timings_ms"] = flow.timing
    if result.get("stage"):
        result.update(site=site, completed=flow.completed, search_verified=False, submit_attempted=flow.submitted)
    return result
