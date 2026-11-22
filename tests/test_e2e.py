"""The browser check must judge the finder by its own rule, whatever the listings are.

It once read only the first card of a results list (a card holds a list of its own, and the reader
stopped at that list's end), and passed for as long as the brand it sampled had a word no other
brand shared. These tests pin the reader, the matching rule and, where Chrome is installed, the
whole check against sites whose sampled words match one listing, many, or all of them.
"""
import os
import re
import unittest
from urllib.parse import urlsplit

from directory import e2e
from directory.common import load_config, site_url
from tests import test_site

LABELS = {"categories": {"coffee": "Coffee", "candles-home": "Candles and home"}, "types": {"ambassador": "Ambassador program", "affiliate": "Affiliate program"}}


def listing(i, brand, host, cat="coffee", kinds=("ambassador",), region="", via="Form on the page"):
    return {"id": i, "b": brand, "h": host, "c": cat, "t": list(kinds), "r": region, "v": via}


PROGRAMS = [listing("ada", "Ada Roasters", "adaroasters.example"),
            listing("luna-candles", "Luna Candles", "lunacandles.example", cat="candles-home", region="Italy"),
            listing("luna-grace", "Luna Grace Candle Co", "lunagrace.example", cat="candles-home", kinds=("affiliate",)),
            listing("zed", "ZED", "zed.example", via="Shopify Collabs")]


def card(i):
    return (f'<li class="card" id="{i}"><h3>{i}</h3><ul class="chips"><li class="chip type">Ambassador program</li>'
            f'<li class="chip">Coffee</li></ul><p class="how">Form</p></li>')


def finder(ids, shown, total, more):
    count = str(shown) + (" program" if shown == 1 else " programs") + ("" if shown == total else f" of {total}")
    hidden = "" if more else ' hidden=""'
    items = "".join(card(i) for i in ids)
    return (f'<div class="meta"><span id="count" role="status" aria-live="polite">{count}</span></div>'
            f'<ul class="cards" id="results">{items}</ul>'
            f'<div class="more"><button type="button" id="more"{hidden}>Show more</button></div>'
            '<ul class="cards" id="other">' + card("not-a-result") + "</ul>")


class Reading(unittest.TestCase):
    def test_every_card_is_read_although_each_card_holds_a_list(self):
        html = finder(["a", "b", "c"], 3, 9, False)
        self.assertEqual(e2e.cards(html, "results"), ["a", "b", "c"])
        self.assertEqual(e2e.cards(html, "other"), ["not-a-result"])
        self.assertEqual(e2e.cards(html, "missing"), [])
        self.assertEqual(e2e.cards('<ul class="cards" id="results"></ul>', "results"), [])

    def test_the_count_line_and_the_more_button(self):
        self.assertEqual(e2e.count_line(finder([], 56, 730, True)), (56, 730))
        self.assertEqual(e2e.count_line(finder([], 730, 730, True)), (730, 730))
        self.assertEqual(e2e.count_line(finder([], 1, 730, False)), (1, 730))
        self.assertIsNone(e2e.count_line('<span id="count" role="status"></span>'), "an empty line means the page is not ready")
        self.assertTrue(e2e.more_offered(finder([], 56, 730, True)))
        self.assertFalse(e2e.more_offered(finder([], 3, 730, False)))
        self.assertIsNone(e2e.more_offered("<p>no button</p>"))


class Rule(unittest.TestCase):
    def test_a_search_matches_every_word_anywhere_in_the_listing_text(self):
        want = lambda q: e2e.expected(PROGRAMS, LABELS, q)      # noqa: E731
        self.assertEqual(want("candle"), ["luna-candles", "luna-grace"], "part of a word, any case, in data order")
        self.assertEqual(want("CANDLES"), ["luna-candles", "luna-grace"], "the category label is searched too")
        self.assertEqual(want("luna grace"), ["luna-grace"], "every word must match")
        self.assertEqual(want("  italy "), ["luna-candles"], "the region is searched")
        self.assertEqual(want("affiliate"), ["luna-grace"], "the kind of program is searched")
        self.assertEqual(want("collabs"), ["zed"], "how you apply is searched")
        self.assertEqual(want("lunacandles.example"), ["luna-candles"], "the site address is searched")
        self.assertEqual(want("nothing-like-this"), [])

    def test_sample_searches_come_from_the_data_and_always_match_something(self):
        for programs in (PROGRAMS, PROGRAMS[:1], PROGRAMS[1:3], [listing("x", "É", "e.example")]):
            queries = e2e.sample_queries(programs, LABELS)
            self.assertTrue(queries)
            self.assertEqual(len(queries), len({q.lower() for q in queries}), "no search is run twice")
            for q in queries:
                self.assertTrue(e2e.expected(programs, LABELS, q), q)

    def test_a_page_is_judged_by_count_cards_order_and_the_more_button(self):
        want = [f"id{i}" for i in range(60)]
        good = finder(want[:48], 60, 730, True)
        self.assertEqual(e2e.compare("search", good, want, 730, 48), [])
        only_first = finder(want[:1], 60, 730, True)
        self.assertIn("1 cards on the page, expected 48", " ".join(e2e.compare("search", only_first, want, 730, 48)))
        wrong_count = finder(want[:48], 59, 730, True)
        self.assertIn("count line", " ".join(e2e.compare("search", wrong_count, want, 730, 48)))
        reordered = finder(list(reversed(want[:48])), 60, 730, True)
        self.assertIn("another order", " ".join(e2e.compare("search", reordered, want, 730, 48)))
        stranger = finder(want[:47] + ["stranger"], 60, 730, True)
        self.assertIn("missing", " ".join(e2e.compare("search", stranger, want, 730, 48)))
        no_more = finder(want[:48], 60, 730, False)
        self.assertIn("Show more", " ".join(e2e.compare("search", no_more, want, 730, 48)))
        self.assertEqual(e2e.compare("search", finder(want[:3], 3, 730, False), want[:3], 730, 48), [])


@unittest.skipUnless(e2e.find_chrome(), "needs Chrome; GitHub's runners have it")
class InTheBrowser(unittest.TestCase):
    build = test_site.SiteTest.build      # the same synthetic directory the site tests build

    def check(self, env=None):
        out = self.build(env)
        base = urlsplit(site_url(load_config())).path.strip("/")
        return out, e2e.run(out, base, e2e.find_chrome())

    def test_the_check_passes_when_sampled_words_match_one_many_or_all_listings(self):
        out, (problems, searches) = self.check()
        self.assertEqual(problems, [])
        self.assertGreaterEqual(searches, 2)

    def test_the_check_passes_at_the_root_of_a_custom_domain(self):
        out, (problems, _) = self.check({"SITE_URL": "https://creators.example"})
        self.assertEqual(problems, [])

    def test_the_check_fails_when_the_search_is_broken(self):
        out = self.build()
        path = os.path.join(out, "static", "app.js")
        with open(path, encoding="utf-8") as f:
            script = f.read()
        broken, n = re.subn(r"p\._text\.indexOf\(w\) < 0", "p._text.indexOf(w) >= 0", script)
        self.assertEqual(n, 1, "the finder's matching line moved; update this test")
        with open(path, "w", encoding="utf-8") as f:
            f.write(broken)
        base = urlsplit(site_url(load_config())).path.strip("/")
        problems, _ = e2e.run(out, base, e2e.find_chrome())
        self.assertTrue(any("search for" in p for p in problems), problems)


if __name__ == "__main__":
    unittest.main()
