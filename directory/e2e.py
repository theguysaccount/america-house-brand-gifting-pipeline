"""Load the built site in headless Chrome and check that the search actually works.

  python3 -m directory.e2e [_site]

Serves the build at the same path it has on the web, then compares what the browser rendered with
what the finder's own rule says it must render for whatever listings the build holds: the
unfiltered list, several searches (one word and several words, taken from listings spread through
the data, plus a category word that matches many), a category filter, and the embeddable widget.
Each comparison is exact: the count line, the ids of every card on the first page, in order, and
whether "Show more" is offered. Nothing here depends on which brands are listed this week.

Skips (exit 0, with a warning) when no Chrome is installed, so it never blocks a machine that
cannot run it; GitHub's runners have Chrome.
"""
import concurrent.futures
import functools
import http.server
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from html.parser import HTMLParser
from urllib.parse import quote, urlsplit

from .common import ROOT, load_config, site_url
from .og import find_chrome


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class _CardIds(HTMLParser):
    """The ids of the cards that are direct items of one list. A card holds a list of its own (its
    chips), so the end of the cards is the list's matching </ul>, not the first one."""

    def __init__(self, container):
        super().__init__(convert_charrefs=True)
        self.container, self.depth, self.ids = container, 0, []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if self.depth:
            if tag == "ul":
                self.depth += 1
            elif tag == "li" and self.depth == 1 and "card" in (a.get("class") or "").split():
                self.ids.append(a.get("id") or "")
        elif tag == "ul" and a.get("id") == self.container:
            self.depth = 1

    def handle_endtag(self, tag):
        if self.depth and tag == "ul":
            self.depth -= 1


def cards(html, container):
    parser = _CardIds(container)
    parser.feed(html)
    return parser.ids


def count_line(html):
    """(programs shown by the filter, total) from the finder's count line, or None while it is empty."""
    m = re.search(r'id="count"[^>]*>\s*(\d+) programs?(?: of (\d+))?', html)
    return (int(m.group(1)), int(m.group(2) or m.group(1))) if m else None


def more_offered(html):
    m = re.search(r'<button[^>]*\bid="more"[^>]*>', html)
    return None if not m else "hidden" not in m.group(0)


def haystack(p, labels):
    """The text the finder searches for one listing: the same fields, in the same order, as static/app.js."""
    kinds = " ".join(labels["types"].get(t, "") for t in p["t"])
    return " ".join([p["b"], p["h"], labels["categories"].get(p["c"], ""), p.get("r") or "", kinds, p["v"]]).lower()


def expected(programs, labels, query):
    """Ids the finder must list for a search, in data order: every word of the query appears in the listing's text."""
    words = query.strip().lower().split()
    return [p["id"] for p in programs if all(w in haystack(p, labels) for w in words)]


def sample_queries(programs, labels):
    """Searches that exercise one word and several, few matches and many, whatever the listings are."""
    out = []
    n = len(programs)
    for pick in [programs[n // 4], programs[n // 2], programs[(3 * n) // 4]]:
        words = re.findall(r"[A-Za-z0-9]+", pick["b"])
        out.append(max(words, key=len) if words else pick["h"])
    mid = programs[n // 2]
    words = re.findall(r"[A-Za-z0-9]+", mid["b"])
    if len(words) > 1:
        out.append(" ".join(words))                                     # every word must match
    label = re.findall(r"[A-Za-z]+", labels["categories"].get(mid["c"], ""))
    if label:
        out.append(label[0])                                            # a category word: usually more than one page
    seen, unique = set(), []
    for q in out:
        if q.lower() not in seen:
            seen.add(q.lower())
            unique.append(q)
    return unique


def compare(name, html, want, total, page_size):
    """Problems with one rendered finder page, given the ids it must list."""
    problems = []
    line = count_line(html)
    if line != (len(want), total):
        problems.append(f"{name}: the count line reads {line}, expected {(len(want), total)}")
    got = cards(html, "results")
    first = want[:page_size]
    if got != first:
        extra, missing = [i for i in got if i not in first], [i for i in first if i not in got]
        detail = (f"{len(missing)} missing (first: {missing[0]})" if missing else
                  f"{len(extra)} unexpected (first: {extra[0]})" if extra else "same cards in another order")
        problems.append(f"{name}: {len(got)} cards on the page, expected {len(first)}; {detail}")
    if more_offered(html) != (len(want) > page_size):
        problems.append(f"{name}: 'Show more' is {'offered' if more_offered(html) else 'not offered'} for {len(want)} matches")
    return problems


def dump(chrome, url, profile, ready):
    """The page as the browser left it after its scripts ran. On a busy machine Chrome sometimes prints
    nothing, so a page that does not show what `ready` looks for is loaded again, twice at most."""
    html = ""
    for attempt in range(3):
        cmd = [chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--mute-audio", f"--user-data-dir={profile}-{attempt}",
               "--virtual-time-budget=9000", "--dump-dom", url]
        try:
            html = subprocess.run(cmd, capture_output=True, text=True, timeout=120).stdout
        except subprocess.TimeoutExpired:
            html = ""
        if ready(html):
            break
    return html


def run(site_dir, base, chrome):
    """Every problem found by opening the built site in the browser."""
    with open(os.path.join(site_dir, "assets", "programs.json"), encoding="utf-8") as f:
        data = json.load(f)
    programs, labels = data["programs"], data["labels"]
    with open(os.path.join(site_dir, "static", "app.js"), encoding="utf-8") as f:
        page_size = int(re.search(r"\bPAGE\s*=\s*(\d+)", f.read()).group(1))
    everything = [p["id"] for p in programs]
    queries = sample_queries(programs, labels)
    cat = programs[len(programs) // 2]["c"]
    in_cat = [p["id"] for p in programs if p["c"] == cat]
    finder_ready = lambda html: count_line(html) is not None                                   # noqa: E731
    embed_ready = lambda html: '<li class="card"' in html or '<li class="empty"' in html       # noqa: E731
    jobs = [("home", "", finder_ready)] + [(f"search for {q!r}", "?q=" + quote(q), finder_ready) for q in queries]
    jobs += [(f"category filter {cat!r}", "?cat=" + quote(cat), finder_ready), ("embed", f"embed/widget/?category={quote(cat)}&n=5", embed_ready)]
    problems = []
    with tempfile.TemporaryDirectory() as tmp:
        web = os.path.join(tmp, "web")
        os.makedirs(os.path.dirname(os.path.join(web, base)) if base else web, exist_ok=True)
        if base:
            os.symlink(site_dir, os.path.join(web, base))
        else:
            os.rmdir(web)
            os.symlink(site_dir, web)
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Quiet, directory=web))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        root = f"http://127.0.0.1:{srv.server_address[1]}/{base + '/' if base else ''}"
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                pages = list(pool.map(lambda j: dump(chrome, root + j[1][1], os.path.join(tmp, f"profile{j[0]}"), j[1][2]), enumerate(jobs)))
        finally:
            srv.shutdown()
    html = dict(zip([j[0] for j in jobs], pages))
    if 'id="finder" hidden' in html["home"]:
        problems.append("home: the finder stayed hidden")
    problems += compare("home", html["home"], everything, len(programs), page_size)
    narrowed = False
    for q in queries:
        want = expected(programs, labels, q)
        narrowed = narrowed or len(want) < len(programs)
        if not want:
            problems.append(f"search for {q!r}: the word came from a listing, yet no listing is expected to match")
        problems += compare(f"search for {q!r}", html[f"search for {q!r}"], want, len(programs), page_size)
    if not narrowed and len(programs) > 60:
        problems.append("no sample search narrowed the list")
    problems += compare(f"category filter {cat!r}", html[f"category filter {cat!r}"], in_cat, len(programs), page_size)
    widget = cards(html["embed"], "embed-list")
    if len(widget) != min(5, len(in_cat)) or not set(widget) <= set(in_cat):
        problems.append(f"embed widget: expected {min(5, len(in_cat))} {cat} cards, got {len(widget)}")
    return problems, len(queries)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    site_dir = os.path.abspath(argv[0] if argv else os.path.join(ROOT, "_site"))
    chrome = find_chrome()
    if not chrome:
        print("::warning::e2e skipped: no Chrome found")
        return 0
    base = urlsplit(site_url(load_config())).path.strip("/")
    problems, searches = run(site_dir, base, chrome)
    for p in problems:
        print("E2E", p)
    print(f"e2e: home, {searches} searches, category filter and embed checked in Chrome; {len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
