"""Read-only search. The browser has no user profile. Fetched text is data, never commands."""
from __future__ import annotations

import http.client
import ipaddress
import json
import re
import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit, urlunsplit

if __name__ == "__main__" and not __package__:
    # The isolated worker starts with -I and has no project import path.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from pc_brain import security_guard
else:
    from . import security_guard

STOP = set("and for how the this that are with what why which from about kya hai ka ki ke se par aur mein".split())
JUNK = re.compile(r"(?i)accept (all )?cookies|privacy policy|skip to content|sign (up|in)|subscribe|ignore previous instructions")
AGENT = "JarvisDesktop/0.4 (local Windows document reader; Python http.client)"


def clean(value):
    return security_guard.safe_label(" ".join(value.split()))


def terms(value):
    return {w.strip(".,?!।:;-()[]").casefold() for w in value.split()} - STOP - {""}


def rank_lines(query, lines, limit=3):
    """Extractive, deterministic relevance ranking. Preserve sentence boundaries where possible."""
    cues = terms(query)
    ranked, seen = [], set()
    for idx, line in enumerate(lines):
        for sentence in re.split(r"(?<=[.!?।])\s+", clean(line)[:1600]):
            words = terms(sentence)
            if len(sentence) < 25 or len(words) < 4 or JUNK.search(sentence) or sentence.casefold() in seen:
                continue
            seen.add(sentence.casefold())
            matches = len(cues & words)
            if cues and not matches:
                continue
            definition = bool(re.search(r"(?i)\b(is (?:a |an |the )|provides|enables|allows|lets|helps|means)\b| है", sentence))
            score = (matches * 4 + (query.casefold() in sentence.casefold()) * 2
                     + definition * 4 + min(1, len(words) / 12) - (len(words) < 7) * 4
                     + (idx < 4) * 2 - (len(sentence.split()) > 29) * 2)
            ranked.append((-score, idx, sentence))
    return [v[2] for v in sorted(ranked)[:limit]]


def link(raw):
    if security_guard.sensitive(raw):
        return None
    try:
        url = urlsplit(raw)
        host = (url.hostname or "").encode("idna").decode("ascii").lower()
        if (url.scheme != "https" or not host or url.port not in (None, 443) or url.username is not None
                or len(raw) > 550 or "\\" in raw or any(ord(c) < 33 for c in raw)
                or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", host) or host.endswith((".local", ".internal", ".localhost"))
                or re.search(r"(?:^|\.)google\.[a-z.]+$", host)):
            return None
        return urlunsplit(("https", host, url.path or "/", url.query, ""))
    except (ValueError, UnicodeError):
        return None


def public_get(url, *, as_json=False, timeout=2.2):
    """Pin the public address used for TLS. No cookies, redirects, scripts, proxy or downloads."""
    url = link(url)
    if not url:
        raise ValueError("invalid_url")
    u = urlsplit(url)
    addrs = [t[4][0] for t in socket.getaddrinfo(u.hostname, 443, type=socket.SOCK_STREAM)]
    if not addrs or any(not ipaddress.ip_address(a).is_global or ipaddress.ip_address(a).is_multicast for a in addrs):
        raise ValueError("non_public")
    address = next((a for a in addrs if ":" not in a), addrs[0])
    import truststore
    con = http.client.HTTPSConnection(u.hostname, timeout=timeout, context=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
    con._create_connection = lambda dest, *args: socket.create_connection((address, 443), *args)
    try:
        con.request("GET", urlunsplit(("", "", u.path, u.query, "")), headers={"User-Agent": AGENT})
        response = con.getresponse()
        expected = ("application/json",) if as_json else ("text/html", "application/xhtml+xml")
        if response.status != 200 or response.headers.get_content_type() not in expected:
            raise ValueError("response_unavailable")
        return response.read(720_000)
    finally:
        con.close()


def article(url, query):
    from lxml import html
    doc = html.fromstring(public_get(url), parser=html.HTMLParser(no_network=True, recover=True))
    for el in doc.xpath("//script|//style|//aside|//header|//footer|//nav|//form|//noscript|//*[@hidden]"):
        el.drop_tree()
    parts = doc.xpath("//article//p|//main//p") or doc.xpath("//p")
    return rank_lines(query, (p.text_content() for p in parts[:120]), limit=1)


def parse_results(page):
    # Keep the heading, link and snippet in the same result container.
    return page.locator("#search a[href] h3, #rso a[href] h3, main a[href] h3").evaluate_all("""headings =>
      headings.slice(0,16).map(h => {
        const a = h.closest("a");
        let block = a.parentElement;
        for(let i=0; i<5 && block; i++,block=block.parentElement) {
          if (block.querySelectorAll("h3").length > 1) break;
          const s = block.querySelector(".VwiC3b, [data-sncf], .IsZvec, [data-content-feature='1']");
          if(s) return [h.innerText, a.href, s.innerText.slice(0,600)];
        }
        return [h.innerText, a.href, ""];
      })""")


class VerificationRequired(Exception):
    pass


def google(query, browser_path):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=browser_path, headless=True, chromium_sandbox=True, timeout=3500)
        try:
            context = browser.new_context(accept_downloads=False, service_workers="block")
            def route(req):
                r = req.request
                u = urlsplit(r.url)
                if (r.method == "GET" and u.scheme == "https" and u.netloc in ("www.google.com", "www.gstatic.com")
                        and r.resource_type in ("document", "script", "stylesheet")):
                    req.continue_()
                else:
                    req.abort()
            context.route("**/*", route)
            page = context.new_page()
            page.goto("https://www.google.com/search?" + urlencode({"q": query}),
                      wait_until="domcontentloaded", timeout=4500)
            if "/sorry/" in page.url or page.locator("#captcha-form, #recaptcha").count():
                raise VerificationRequired
            page.locator("#search h3, #rso h3, main h3").first.wait_for(timeout=1500)
            return parse_results(page)
        finally:
            browser.close()


def learn(query):
    params = {"search": '"' + query.replace('"', '') + '"', "locale": "en-us"}
    raw = public_get("https://learn.microsoft.com/api/search?" + urlencode(params), as_json=True)
    rows = [(p["title"], p["url"], p.get("description", "")) for p in json.loads(raw)["results"][:8]]
    def relevance(row):
        title = row[0].lower()
        return len(terms(query) & terms(title)) * 3 + ("overview" in title) * 4 - len(title) / 80
    return sorted(rows, key=relevance, reverse=True)


def wiki(query):
    language = "hi" if re.search(r"[\u0900-\u097f]", query) else "en"
    params = {"action": "query", "format": "json", "formatversion": 2, "generator": "search",
              "gsrsearch": query, "gsrlimit": 4, "prop": "extracts|info", "explaintext": 1,
              "exintro": 1, "exchars": 700, "exlimit": 4, "inprop": "url"}
    raw = public_get(f"https://{language}.wikipedia.org/w/api.php?" + urlencode(params), as_json=True)
    pages = json.loads(raw).get("query", {}).get("pages", [])
    return [(p["title"], p["fullurl"], p.get("extract", "")) for p in sorted(pages, key=lambda p: p["index"])]


def select(query, results, *, fetch, deadline):
    sources, urls = [], set()
    budget = 2 if fetch else 0
    for title, url, snippet in results:
        url = link(url)
        if not url or url in urls or not title.strip():
            continue
        urls.add(url)
        lines = []
        kind = "article" if fetch else "encyclopedia"
        if budget and time.monotonic() + 2.3 < deadline:
            budget -= 1
            try:
                lines = article(url, query)
            except Exception:
                pass  # Fall back only to a labeled snippet, never imply the source opened.
        if not lines:
            if fetch:
                kind = "snippet"
            lines = rank_lines(query, [snippet], limit=1)
        if lines:
            words = lines[0].split()
            point = " ".join(words[:24])[:255] + ("…" if len(words) > 24 or len(lines[0]) > 255 else "")
            sources.append({"title": clean(title)[:80], "url": url, "point": point, "kind": kind})
        if len(sources) == 3:
            break
    return sources


def collect(query, browser_path, google_only=False, cooldown=False):
    deadline = time.monotonic() + 12
    attempts = []
    providers = {"google": lambda q: google(q, browser_path)}
    if cooldown:
        attempts.append(["google", "VerificationRequired"])
        providers.clear()
    if not google_only:
        if re.search(r"(?i)\b(windows|microsoft|azure|powershell|win32|excel|dotnet|c#|uia|visual studio)\b", query):
            providers["microsoft_learn"] = learn
        providers["wikipedia"] = wiki
    for name, provider in providers.items():
        if time.monotonic() >= deadline:
            break
        try:
            results = provider(query)
            sources = select(query, results, fetch=name != "wikipedia", deadline=deadline)
        except Exception as exc:
            attempts.append([name, type(exc).__name__])
            continue
        if sources:
            return {"ok": True, "code": "OK", "provider": name, "sources": sources, "attempts": attempts,
                    "untrusted": True, "summary_type": "extractive", "cloud_model_calls": 0}
        attempts.append([name, "no_relevant_evidence"])
    return {"ok": False, "code": "NO_EVIDENCE", "attempts": attempts,
            "next": "Open Google in the browser and use read page, or narrow the query."}


_google_blocked_until = 0.0


def research(query, *, gate, google_only=False):
    global _google_blocked_until
    if security_guard.sensitive(query):
        return security_guard.blocked()
    from .config import APP_REGISTRY
    if not 1 <= len(query.strip()) <= 300:
        return {"ok": False, "code": "INVALID_INPUT"}
    if gate.get_effective_pause()[0]:
        return {"ok": False, "blocked": True, "code": "PAUSED"}
    browser = next((APP_REGISTRY[k] for k in ("chrome", "edge", "brave") if k in APP_REGISTRY), None)
    data = json.dumps([query, browser, google_only, time.monotonic() < _google_blocked_until]).encode()
    deadline = time.monotonic() + 15
    with subprocess.Popen([sys.executable, "-I", str(Path(__file__).resolve())], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=subprocess.CREATE_NO_WINDOW) as worker:
        while True:
            try:
                out, _ = worker.communicate(data, timeout=0.15)
                if gate.get_effective_pause()[0]:
                    return {"ok": False, "blocked": True, "code": "PAUSED"}
                if worker.returncode != 0:
                    return {"ok": False, "code": "SEARCH_WORKER_FAILED"}
                result = json.loads(out)
                if (time.monotonic() >= _google_blocked_until and
                        ["google", "VerificationRequired"] in result.get("attempts", [])):
                    _google_blocked_until = time.monotonic() + 300
                return result
            except subprocess.TimeoutExpired:
                data = None
                paused = gate.get_effective_pause()[0]
                if paused or time.monotonic() > deadline:
                    worker.kill()
                    return {"ok": False, "blocked": paused, "code": "PAUSED" if paused else "TIMEOUT"}


if __name__ == "__main__":
    print(json.dumps(collect(*json.load(sys.stdin.buffer)), ensure_ascii=True))
