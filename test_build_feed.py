import gzip
import json
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import build_feed as bf

NOW = datetime(2026, 12, 21, 23, 17, tzinfo=timezone.utc)  # 06:17 on Tue 22 Dec in Vietnam


def rss(*items):
    body = "".join(
        "<item><title>{}</title><link>{}</link><pubDate>{}</pubDate>"
        "<description>{}</description></item>".format(t, l, d.strftime("%a, %d %b %Y %H:%M:%S +0000"), s)
        for t, l, d, s in items)
    return ('<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>'
            + body + "</channel></rss>").encode()


def posts(site, count, age_hours=1):
    return rss(*[("{} {}".format(site, n), "https://{}/{}".format(site, n),
                  NOW - timedelta(hours=age_hours, minutes=n), "text") for n in range(count)])


def article_page(title, date):
    return ('<html><head><meta property="og:type" content="article"/>'
            '<meta property="og:title" content="{}"/>'
            '<meta property="og:description" content="It&#x27;s about {}"/>'
            '<meta property="article:published_time" content="{}T00:00:00.000Z"/>'
            '</head></html>').format(title, title, date).encode()


class Parsing(unittest.TestCase):
    def test_rss_item_fields(self):
        data = b"""<?xml version="1.0"?><rss version="2.0"><channel><item>
          <title>Apple &amp;amp; Flash</title><link> https://a.com/x </link>
          <pubDate>Mon, 21 Dec 2026 18:26:47 -0600</pubDate>
          <comments>https://lobste.rs/s/1</comments>
          <description>&lt;p&gt;One &lt;b&gt;two&lt;/b&gt;&lt;/p&gt;&lt;p&gt;three&lt;/p&gt;</description>
          </item></channel></rss>"""
        self.assertEqual(bf.parse_feed(data), [{
            "title": "Apple & Flash", "link": "https://a.com/x",
            "published": datetime(2026, 12, 22, 0, 26, 47, tzinfo=timezone.utc),
            "summary": "One two three", "comments": "https://lobste.rs/s/1"}])

    def test_atom_uses_article_link_not_self_link(self):
        data = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title type="html">T</title>
          <link rel="self" href="https://a.com/self"/><link rel="alternate" href="https://a.com/post"/>
          <published>2026-12-21T10:00:00+00:00</published><updated>2026-12-21T12:00:00Z</updated>
          <summary type="html">&lt;i&gt;hi&lt;/i&gt;</summary></entry></feed>"""
        item, = bf.parse_feed(data)
        self.assertEqual((item["link"], item["summary"], item["published"]),
                         ("https://a.com/post", "hi", datetime(2026, 12, 21, 10, tzinfo=timezone.utc)))

    def test_undated_or_linkless_items_are_ignored(self):
        data = (b'<rss><channel><item><title>a</title><link>https://a.com</link></item>'
                b'<item><title>b</title><pubDate>Mon, 21 Dec 2026 18:26:47 GMT</pubDate></item></channel></rss>')
        self.assertEqual(bf.parse_feed(data), [])

    def test_html_error_page_is_an_error_not_an_empty_feed(self):
        with self.assertRaises(Exception):
            bf.parse_feed(b"<html><body>Blocked</body></html>")

    def test_long_summary_is_cut_at_a_word(self):
        text = bf.plain_text("word " * 200)
        self.assertLessEqual(len(text), 301)
        self.assertTrue(text.endswith("word\u2026"))


class Fetch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/moved":
                    self.send_response(308)
                    self.send_header("Location", "/plain")
                    self.end_headers()
                    return
                self.send_response(404 if self.path == "/missing" else 200)
                self.end_headers()
                self.wfile.write(gzip.compress(b"hello") if self.path == "/gzip" else b"hello")

            def log_message(self, *args):
                pass

        cls.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, args=(0.01,), daemon=True).start()
        cls.base = "http://127.0.0.1:{}".format(cls.server.server_port)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_permanent_redirect_is_followed(self):
        self.assertEqual(bf.fetch(self.base + "/moved"), b"hello")

    def test_unrequested_gzip_is_unpacked(self):
        self.assertEqual(bf.fetch(self.base + "/gzip"), b"hello")

    def test_missing_page_is_an_error(self):
        with self.assertRaises(OSError):
            bf.fetch(self.base + "/missing")


class ArticleId(unittest.TestCase):
    def test_same_article_with_different_link_decoration_has_one_id(self):
        want = "https://a.com/post"
        for url in ("https://a.com/post", "http://www.a.com/post/", "https://A.com/post#top",
                    "https://a.com/post?utm_source=rss&utm_medium=feed"):
            self.assertEqual(bf.article_id(url), want, url)

    def test_meaningful_query_and_path_case_are_kept(self):
        self.assertEqual(bf.article_id("https://news.ycombinator.com/item?id=5"),
                         "https://news.ycombinator.com/item?id=5")
        self.assertEqual(bf.article_id("https://a.com/AbC"), "https://a.com/AbC")


class JobCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def config(self, *sources, **overrides):
        config = {"site_url": "https://me.example/news", "utc_offset_hours": 7, "per_day": 40,
                  "per_source": 5, "window_hours": 48, "feed_days": 14, "remember_days": 90,
                  "sources": [dict({"tag": "Dev", "url": "https://{}/feed".format(s["name"])}, **s)
                              for s in sources]}
        config.update(overrides)
        return config

    def run_job(self, config, pages, now=NOW):
        def fetch(url):
            if url not in pages:
                raise OSError("HTTP 500")
            return pages[url]
        self.critical = bf.run(config, self.dir / "sent.json", self.dir / "public", now, fetch)
        return self.items("feed.xml")

    def items(self, name):
        return ET.parse(self.dir / "public" / name).findall("channel/item")

    def titles(self, items):
        return [i.findtext("title") for i in items]


class Run(JobCase):
    def test_article_is_published_with_tag_source_summary_and_link(self):
        item, = self.run_job(self.config({"name": "a.com"}), {
            "https://a.com/feed": rss(("Hello", "https://a.com/1?utm_source=x", NOW, "A &lt;b&gt;summary"))})
        self.assertEqual(item.findtext("title"), "[Dev] Hello")
        self.assertEqual(item.findtext("link"), "https://a.com/1")
        self.assertEqual(item.findtext("guid"), "https://a.com/1")
        self.assertEqual(item.find("guid").get("isPermaLink"), "false")
        self.assertIn("a.com", item.findtext("description"))
        self.assertIn("A summary", item.findtext("description"))

    def test_source_text_cannot_inject_html(self):
        item, = self.run_job(self.config({"name": "a.com"}), {
            "https://a.com/feed": rss(("t", "https://a.com/1", NOW, "&amp;lt;script&amp;gt;x"))})
        self.assertNotIn("<script", item.findtext("description"))

    def test_only_recent_articles_are_taken(self):
        items = self.run_job(self.config({"name": "a.com"}), {"https://a.com/feed": rss(
            ("in", "https://a.com/1", NOW - timedelta(hours=47), ""),
            ("old", "https://a.com/2", NOW - timedelta(hours=49), ""),
            ("future", "https://a.com/3", NOW + timedelta(days=3), ""))})
        self.assertEqual(self.titles(items), ["[Dev] in"])

    def test_second_day_keeps_article_with_same_id_and_does_not_resend(self):
        config = self.config({"name": "a.com"})
        pages = {"https://a.com/feed": posts("a.com", 1)}
        first = ET.tostring(self.run_job(config, pages)[0])
        items = self.run_job(config, pages, NOW + timedelta(days=1))
        self.assertEqual([ET.tostring(i) for i in items], [first])
        self.assertEqual(self.titles(self.items("digest.xml")), ["Tue 22 Dec: 1 new article"])

    def test_same_link_from_two_sources_is_sent_once_credited_to_the_first(self):
        items = self.run_job(self.config({"name": "a.com"}, {"name": "hn"}), {
            "https://a.com/feed": rss(("Original", "https://a.com/1", NOW, "")),
            "https://hn/feed": rss(("Repost", "https://www.a.com/1/", NOW, ""))})
        self.assertEqual(self.titles(items), ["[Dev] Original"])

    def test_limits_per_source_and_per_day_share_space_between_sources(self):
        names = ["s{}".format(n) for n in range(4)]
        items = self.run_job(self.config(*[{"name": n} for n in names], per_day=10), {
            "https://{}/feed".format(n): posts(n, 9) for n in names})
        counts = sorted(sum(t.startswith("[Dev] " + n) for t in self.titles(items)) for n in names)
        self.assertEqual(counts, [2, 2, 3, 3])
        one = self.run_job(self.config({"name": "z"}), {"https://z/feed": posts("z", 9)},
                           NOW + timedelta(hours=24))
        self.assertEqual(sum(t.startswith("[Dev] z") for t in self.titles(one)), 5)

    def test_first_sources_are_not_squeezed_out(self):
        items = self.run_job(self.config({"name": "x"}, {"name": "vip", "first": True}, per_day=6), {
            "https://x/feed": posts("x", 9), "https://vip/feed": posts("vip", 9)})
        self.assertEqual(sum("vip" in t for t in self.titles(items)), 5)

    def test_rerun_on_same_day_stays_within_daily_limit(self):
        config = self.config({"name": "x"}, {"name": "y"}, per_day=6)
        pages = {"https://x/feed": posts("x", 9), "https://y/feed": posts("y", 9)}
        self.run_job(config, pages)
        self.assertEqual(len(self.run_job(config, pages, NOW + timedelta(hours=1))), 6)

    def test_feed_drops_articles_after_14_days_but_still_remembers_them(self):
        config = self.config({"name": "a.com"})
        self.run_job(config, {"https://a.com/feed": posts("a.com", 1)})
        later = NOW + timedelta(days=15)
        redated = {"https://a.com/feed": rss(("again", "https://a.com/0", later, ""))}
        self.assertEqual(self.run_job(config, redated, later), [])

    def test_memory_of_sent_articles_is_dropped_after_90_days(self):
        config = self.config({"name": "a.com"})
        self.run_job(config, {"https://a.com/feed": posts("a.com", 1)})
        self.run_job(config, {"https://a.com/feed": rss()}, NOW + timedelta(days=91))
        self.assertEqual(json.loads((self.dir / "sent.json").read_text())["articles"], [])

    def test_failed_source_is_named_in_digest_and_others_still_publish(self):
        items = self.run_job(self.config({"name": "a.com"}, {"name": "broken"}),
                             {"https://a.com/feed": posts("a.com", 2)})
        self.assertEqual(len(items), 2)
        digest, = self.items("digest.xml")
        self.assertEqual(digest.findtext("title"), "Tue 22 Dec: 2 new articles")
        self.assertIn("broken", digest.findtext("description"))
        self.assertIn("a.com 0", digest.findtext("description"))
        self.assertEqual(self.critical, [])

    def test_every_source_failing_is_critical(self):
        self.run_job(self.config({"name": "a"}, {"name": "b"}), {})
        self.assertTrue(self.critical)

    def test_control_characters_do_not_break_the_feed(self):
        config = self.config({"name": "a.com"})
        items = self.run_job(config, {"https://a.com/feed": rss(("a&amp;#8;b", "https://a.com/1", NOW, ""))})
        self.assertEqual(self.titles(items), ["[Dev] ab"])

    def test_summary_can_be_replaced_by_discussion_link(self):
        page = rss(("t", "https://a.com/1", NOW, "boilerplate")).replace(
            b"<description>", b"<comments>https://hn/1</comments><description>")
        item, = self.run_job(self.config({"name": "hn", "summary": False}), {"https://hn/feed": page})
        self.assertNotIn("boilerplate", item.findtext("description"))
        self.assertIn('href="https://hn/1"', item.findtext("description"))


class Anthropic(JobCase):
    SITE = "https://www.anthropic.com"

    def anthropic(self, **pages):
        config = self.config({"name": "Anthropic", "type": "anthropic", "url": self.SITE, "window_hours": 168})
        base = {self.SITE + "/sitemap.xml": self.sitemap(("/news/old", "2026-01-01")),
                self.SITE + "/news": self.listing(("/old-launch", "2026-01-01")),
                self.SITE + "/engineering": self.listing(("/old-launch", "2026-01-01"))}
        base.update({self.SITE + k: v for k, v in pages.pop("pages", {}).items()})
        return self.run_job(config, base)

    def sitemap(self, *entries):
        return ('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + "".join(
            "<url><loc>{}{}</loc><lastmod>{}T01:00:00.000Z</lastmod></url>".format(self.SITE, p, d)
            for p, d in entries) + "</urlset>").encode()

    def listing(self, *entries):
        return "".join('{{\\"linkedUrl\\":\\"{}\\",\\"publishedOn\\":\\"{}\\",\\"topics\\":[]}}'.format(p, d)
                       for p, d in entries).encode()

    def test_new_news_and_research_pages_are_found_by_publish_date(self):
        items = self.anthropic(pages={
            "/sitemap.xml": self.sitemap(("/news/new", "2026-12-21"), ("/research/late", "2026-12-18"),
                                         ("/news/edited", "2026-12-21"), ("/legal/terms", "2026-12-21")),
            "/news/new": article_page("New", "2026-12-21"),
            "/research/late": article_page("Late", "2026-12-15"),
            "/news/edited": article_page("Edited", "2026-05-01")})
        self.assertEqual(sorted(self.titles(items)), ["[Dev] Late", "[Dev] New"])
        self.assertIn("It&#x27;s about New", items[0].findtext("description"))
        self.assertEqual(self.critical, [])

    def test_launch_page_outside_news_is_found_through_the_listing(self):
        launch = (b'<meta property="og:type" content="website"/>'
                  b'<meta property="og:title" content="Introducing X"/>')
        items = self.anthropic(pages={"/news": self.listing(("/claude-x", "2026-12-21")), "/claude-x": launch})
        self.assertEqual(self.titles(items), ["[Dev] Introducing X"])
        self.assertEqual(items[0].findtext("link"), self.SITE + "/claude-x")

    def test_category_pages_in_sitemap_are_not_articles(self):
        items = self.anthropic(pages={
            "/sitemap.xml": self.sitemap(("/news/announcements", "2026-12-21")),
            "/news/announcements": b'<meta property="og:type" content="website"/>'
                                   b'<meta property="og:title" content="Announcements"/>'})
        self.assertEqual(items, [])

    def test_no_article_pages_in_sitemap_is_critical(self):
        self.anthropic(pages={"/sitemap.xml": self.sitemap(("/legal/terms", "2026-12-21"))})
        self.assertTrue(self.critical)

    def test_one_unreadable_page_is_reported_and_the_rest_publish(self):
        items = self.anthropic(pages={
            "/sitemap.xml": self.sitemap(("/news/good", "2026-12-21"), ("/news/bad", "2026-12-21")),
            "/news/good": article_page("Good", "2026-12-21")})
        self.assertEqual(self.titles(items), ["[Dev] Good"])
        self.assertIn("/news/bad", self.items("digest.xml")[0].findtext("description"))


if __name__ == "__main__":
    unittest.main()
