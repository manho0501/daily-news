"""Collect new articles from the sources in feeds.json into public/feed.xml and public/digest.xml."""
import gzip
import html
import io
import json
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime, parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent
MAX_BYTES = 20_000_000
MAX_SUMMARY = 300
TRACKING = re.compile(r"^(utm_.*|fbclid|gclid|mc_cid|mc_eid)$")
CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff\ud800-\udfff]")
ATOM = "{http://www.w3.org/2005/Atom}"
CONTENT = "{http://purl.org/rss/1.0/modules/content/}encoded"
DC = "http://purl.org/dc/elements/1.1/"


# --- Reading sources ---

class _Redirects(urllib.request.HTTPRedirectHandler):
    # Python before 3.11 does not follow 308.
    def http_error_308(self, req, fp, code, msg, headers):
        return self.http_error_301(req, fp, 301, msg, headers)


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; daily-news-feed)"})
    with urllib.request.build_opener(_Redirects).open(request, timeout=30) as response:
        data = response.read(MAX_BYTES + 1)
    if data[:2] == b"\x1f\x8b":  # some servers compress without being asked
        data = gzip.GzipFile(fileobj=io.BytesIO(data)).read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("response is too large")
    return data


def plain_text(text, limit=MAX_SUMMARY):
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", text or "")
    text = html.unescape(re.sub(r"</?[a-zA-Z!][^>]*>", _tag_space, text))
    text = " ".join(CONTROL.sub("", text).split())
    if limit and len(text) > limit:
        text = text[:limit + 1].rsplit(" ", 1)[0][:limit] + "\u2026"
    return text


def _tag_space(match):
    # Inline tags sit inside a sentence; every other tag separates words.
    return "" if re.match(r"</?(a|b|i|em|strong|code|span)\b", match.group(), re.I) else " "


def parse_date(text):
    text = (text or "").strip()
    try:
        date = datetime.fromisoformat(re.sub(r"\.\d+", "", text).replace("Z", "+00:00"))
    except ValueError:
        try:
            date = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            return None
    return date.replace(tzinfo=timezone.utc) if date.tzinfo is None else date.astimezone(timezone.utc)


def parse_feed(data):
    root = ET.fromstring(data)
    if root.tag == ATOM + "feed":
        found = [_atom_item(entry) for entry in root.iter(ATOM + "entry")]
    elif root.tag == "rss":
        found = [_rss_item(item) for item in root.iter("item")]
    else:
        raise ValueError("not an RSS or Atom feed")
    return [item for item in found if item["link"].startswith(("http://", "https://")) and item["published"]]


def _rss_item(item):
    return {"title": plain_text(item.findtext("title"), None),
            "link": (item.findtext("link") or "").strip(),
            "published": parse_date(item.findtext("pubDate")),
            "summary": plain_text(item.findtext("description") or item.findtext(CONTENT)),
            "comments": (item.findtext("comments") or "").strip()}


def _atom_item(entry):
    links = [l.get("href", "") for l in entry.findall(ATOM + "link") if l.get("rel", "alternate") == "alternate"]
    body = entry.find(ATOM + "summary")
    if body is None:
        body = entry.find(ATOM + "content")
    title = entry.find(ATOM + "title")
    return {"title": plain_text("".join(title.itertext()) if title is not None else "", None),
            "link": links[0].strip() if links else "",
            "published": parse_date(entry.findtext(ATOM + "published") or entry.findtext(ATOM + "updated")),
            "summary": plain_text("".join(body.itertext()) if body is not None else ""),
            "comments": ""}


class _MetaParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.meta = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta":
            self.meta.setdefault(attrs.get("property") or attrs.get("name"), attrs.get("content") or "")


def collect_anthropic(source, since, known, fetch):
    """anthropic.com has no feed, so find pages in its sitemap and in the data behind its listing pages.

    Listing pages are needed for launches such as /claude-opus-5-6-and-sonnet-5-6, which are outside
    /news/ and /research/ and carry no date of their own.
    Returns (items, problems, whether the site still looks the way this code expects).
    """
    site, problems, pages = source["url"], [], {}
    healthy = False
    try:
        for entry in ET.fromstring(fetch(site + "/sitemap.xml")):
            fields = {child.tag.rsplit("}", 1)[-1]: (child.text or "").strip() for child in entry}
            url = fields.get("loc", "")
            if re.match(re.escape(site) + r"/(news|research)/[^/]+$", url):
                healthy = True
                changed = parse_date(fields.get("lastmod"))
                if changed is None or changed >= since:
                    pages[url] = None
    except Exception as error:
        problems.append("Anthropic sitemap ({})".format(error))
    for listing in ("/news", "/engineering"):
        try:
            text = fetch(site + listing).decode("utf-8", "replace").replace("\\", "")
            if '"publishedOn":"' not in text:
                raise ValueError("no dated posts found")
            for path, date in re.findall(r'"linkedUrl":"(/[^"]+)","publishedOn":"(\d{4}-\d\d-\d\d)"', text):
                if parse_date(date) >= since:
                    pages[urljoin(site, path)] = parse_date(date)
        except Exception as error:
            problems.append("Anthropic {} ({})".format(listing, error))

    def read(url):
        parser = _MetaParser()
        parser.feed(fetch(url).decode("utf-8", "replace"))
        meta = parser.meta
        published = pages[url] or parse_date(meta.get("article:published_time"))
        if published is None and meta.get("og:type") == "article":
            raise ValueError("no publish date")
        if published is None:
            return None  # a category page, not an article
        if not meta.get("og:title"):
            raise ValueError("no title")
        return {"title": plain_text(meta["og:title"], None), "link": url, "published": published,
                "summary": plain_text(meta.get("og:description")), "comments": ""}

    def attempt(url):
        try:
            return read(url), None
        except Exception as error:
            return None, "{} ({})".format(url, error)

    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(attempt, [url for url in pages if article_id(url) not in known]))
    items = [item for item, _ in results if item]
    problems += [problem for _, problem in results if problem]
    return items, problems, healthy


# --- Choosing articles ---

def article_id(url):
    """A permanent ID: NetNewsWire uses it to remember what was read, so changing it re-sends articles."""
    parts = urlsplit(clean_link(url))
    host = parts.netloc.lower()
    host = host[4:] if host.startswith("www.") else host
    return urlunsplit(("https", host, parts.path.rstrip("/"), parts.query, ""))


def clean_link(url):
    parts = urlsplit(url.strip())
    query = parts.query
    pairs = parse_qsl(query, keep_blank_values=True)
    if any(TRACKING.match(key) for key, _ in pairs):
        query = urlencode([(k, v) for k, v in pairs if not TRACKING.match(k)])
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))


def choose(config, collected, sent, now):
    """Pick today's articles: 'first' sources in full, then one from each other source in turn."""
    today = local_day(config, now)
    sent_today = [a for a in sent if local_day(config, parse_date(a["sent"])) == today]
    room = config["per_day"] - len(sent_today)
    taken = {a["id"] for a in sent}
    queues = []
    for source, items in collected:
        since = now - timedelta(hours=window(config, source))
        left = config["per_source"] - sum(a.get("source") == source["name"] for a in sent_today)
        queue = []
        for item in sorted(items, key=lambda i: i["published"], reverse=True):
            identity = article_id(item["link"])
            if len(queue) >= left:
                break
            if identity in taken or not since <= item["published"] <= now + timedelta(days=1):
                continue
            taken.add(identity)
            queue.append({"id": identity, "sent": now.isoformat(), "source": source["name"], "tag": source["tag"],
                          "title": item["title"] or item["link"], "link": clean_link(item["link"]),
                          "published": item["published"].isoformat(), "comments": item["comments"],
                          "summary": item["summary"] if source.get("summary", True) else ""})
        queues.append((source, queue))
    chosen = [a for source, queue in queues if source.get("first") for a in queue]
    others = [queue for source, queue in queues if not source.get("first")]
    for turn in range(config["per_source"]):
        chosen += [queue[turn] for queue in others if len(queue) > turn]
    return chosen[:max(room, 0)]


def window(config, source):
    return source.get("window_hours", config["window_hours"])


def local_day(config, moment):
    return (moment + timedelta(hours=config["utc_offset_hours"])).date().isoformat()


# --- Writing feeds ---

def write_feed(path, title, url, home, items):
    ET.register_namespace("dc", DC)
    ET.register_namespace("atom", ATOM[1:-1])
    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")
    for tag, text in (("title", title), ("link", home), ("description", title)):
        ET.SubElement(channel, tag).text = text
    ET.SubElement(channel, ATOM + "link", rel="self", type="application/rss+xml", href=url)
    for item in items:
        node = ET.SubElement(channel, "item")
        for tag, text in item.items():
            if text:
                child = ET.SubElement(node, tag)
                child.text = CONTROL.sub("", text)
                if tag == "guid":
                    child.set("isPermaLink", "false")
    ET.ElementTree(rss).write(path, encoding="utf-8", xml_declaration=True)


def article_item(article):
    published = parse_date(article["published"])
    body = "<p><b>{}</b> \u00b7 {}</p>".format(html.escape(article["source"]), published.strftime("%d %b %Y"))
    if article["summary"]:
        body += "<p>{}</p>".format(html.escape(article["summary"]))
    body += '<p><a href="{}">Read the original</a>'.format(html.escape(article["link"]))
    if article["comments"].startswith(("http://", "https://")):
        body += ' \u00b7 <a href="{}">Discussion</a>'.format(html.escape(article["comments"]))
    return {"title": "[{}] {}".format(article["tag"], article["title"]), "link": article["link"],
            "guid": article["id"], "pubDate": format_datetime(published),
            "{%s}creator" % DC: article["source"], "description": body + "</p>"}


def digest_item(day, info, articles):
    count = len(articles)
    title = "{}: {} new article{}".format(datetime.fromisoformat(day).strftime("%a %d %b"), count,
                                          "" if count == 1 else "s")
    body = "<ul>{}</ul>".format("".join(
        "<li>[{}] {} ({})</li>".format(*(html.escape(a[k]) for k in ("tag", "title", "source")))
        for a in articles[:10]))
    if count > 10:
        body += "<p>And {} more in the articles feed.</p>".format(count - 10)
    if info["problems"]:
        body += "<p><b>Could not read:</b></p><ul>{}</ul>".format(
            "".join("<li>{}</li>".format(html.escape(p)) for p in info["problems"]))
    return {"title": title, "guid": "digest-" + day, "pubDate": format_datetime(parse_date(info["at"])),
            "description": body}


# --- The daily job ---

def collect(config, sent, now, fetch):
    known = {a["id"] for a in sent}

    def one(source):
        try:
            if source.get("type") == "anthropic":
                since = now - timedelta(hours=window(config, source))
                items, problems, healthy = collect_anthropic(source, since, known, fetch)
                return source, items, problems, healthy
            return source, parse_feed(fetch(source["url"])), [], True
        except Exception as error:
            return source, [], ["{} ({})".format(source["name"], error)], False

    with ThreadPoolExecutor(8) as pool:
        return list(pool.map(one, config["sources"]))


def run(config, state_path, out_dir, now, fetch=fetch):
    """Do one day's run. Returns the problems serious enough to mark the run as failed."""
    state = json.loads(state_path.read_text("utf-8")) if state_path.exists() else {"articles": [], "days": {}}
    results = collect(config, state["articles"], now, fetch)
    problems = [p for _, _, found, _ in results for p in found]
    chosen = choose(config, [(source, items) for source, items, _, _ in results], state["articles"], now)

    feed_start = now - timedelta(days=config["feed_days"])
    memory_start = now - timedelta(days=config["remember_days"])
    articles = []
    for article in chosen + state["articles"]:
        sent = parse_date(article["sent"])
        if sent >= feed_start:
            articles.append(article)
        elif sent >= memory_start:
            articles.append({"id": article["id"], "sent": article["sent"]})
    current = [a for a in articles if "title" in a]

    today = local_day(config, now)
    days = {day: info for day, info in state["days"].items() if parse_date(info["at"]) >= feed_start}
    if chosen or problems:
        days[today] = {"at": days.get(today, {}).get("at", now.isoformat()), "problems": problems}
    by_day = {day: [a for a in current if local_day(config, parse_date(a["sent"])) == day] for day in days}

    out_dir.mkdir(parents=True, exist_ok=True)
    site = config["site_url"]
    write_feed(out_dir / "feed.xml", "Daily News", site + "/feed.xml", site, [article_item(a) for a in current])
    write_feed(out_dir / "digest.xml", "Daily News Summary", site + "/digest.xml", site,
               [digest_item(day, days[day], by_day[day]) for day in sorted(days, reverse=True)])
    state_path.write_text(json.dumps({"articles": articles, "days": days}, ensure_ascii=False, indent=1) + "\n",
                          "utf-8")

    print("{} new articles, {} in the feed".format(len(chosen), len(current)))
    for problem in problems:
        print("Problem: " + problem)
    if not any(healthy for _, _, _, healthy in results):
        return ["Every source failed"]
    return ["No article pages found on " + source["url"] for source, _, _, healthy in results
            if source.get("type") == "anthropic" and not healthy]


def main():
    config = json.loads((ROOT / "feeds.json").read_text("utf-8"))
    critical = run(config, ROOT / "sent.json", ROOT / "public", datetime.now(timezone.utc))
    # The workflow publishes first and fails afterwards, so this only leaves a note for its last step.
    (ROOT / "critical.txt").write_text("".join(c + "\n" for c in critical), "utf-8")


if __name__ == "__main__":
    sys.exit(main())
