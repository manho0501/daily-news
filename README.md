# Daily News

Collects new software development and AI articles once a day and publishes them as two RSS feeds:

- `feed.xml`: up to 40 articles a day
- `digest.xml`: one summary item a day, meant for notifications

GitHub Actions runs `build_feed.py` daily at 06:17 Vietnam time and publishes to GitHub Pages.
Sources and limits are in `feeds.json`. `sent.json` lists what was already published.

Run it locally with `python3 build_feed.py` and test it with `python3 -m unittest`. It needs only Python 3.9 or newer.

The requirements and design are in [docs/plan.md](docs/plan.md).
