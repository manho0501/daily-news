# Daily software development and AI news on Mac, iPhone and iPad

**Recommendation:** a daily GitHub Actions cron job builds one curated RSS feed, and you read it in NetNewsWire (free), which syncs read status through iCloud. Online since 22 Dec 2026; the remaining step is setting up NetNewsWire.

## Requirements

### What it must do
1. Collect new software development and AI articles automatically, every day.
2. Include Anthropic's news and engineering posts.
3. Make the articles readable on the MacBook, iPhone and iPad.
4. Let you mark articles as read.
5. Keep read articles separate from unread ones.
6. Notify you when new articles arrive.
7. Send no more than 40 articles a day.

### How it should behave (added by me to support the above)
- Collect articles even when all your devices are asleep or off.
- Carry read status across all three devices.
- Never send the same article twice, or bring a read one back as unread.
- Keep working when a source fails, and tell you about it.
- Keep what you read private.
- Use free services only.

### Not in this version
- AI-written summaries, alerts at an exact time, and full article text without opening the original.

## High Level Design

```
  Sources             GitHub (runs daily)           Your devices
  -------             -------------------           ------------
  RSS feeds     --->  build_feed.py                 NetNewsWire on
  anthropic.com --->    collect, filter,            Mac, iPhone, iPad
  (sitemap)             remove duplicates              |        ^
                             |                         |        |
                             v                         v        |
                      GitHub Pages     <--- checks --- |     iCloud
                        feed.xml                       |   (read/unread
                        digest.xml     --- articles -> |      sync)
```

- **Collector:** `build_feed.py` with the source list in `feeds.json`. Decides which articles you get.
- **Scheduler:** GitHub Actions. Starts the collector each day.
- **Publisher:** GitHub Pages. Hosts the two feeds at fixed addresses.
- **Reader:** NetNewsWire. Shows articles, tracks what you've read and sends the alerts.
- **Sync:** iCloud. Carries read status between devices.

The collector knows nothing about your reading, and NetNewsWire knows nothing about the sources. The feed is the only link between them, so you can change either side without touching the other.

### What kind of cron
- **GitHub Actions schedule, daily at 06:17 Vietnam time** (`17 23 * * *` in UTC), plus a manual "run now" button.
- Not `cron` on the MacBook: it skips runs while the Mac sleeps.

### Sources (each one responded when I checked today)
- **Software development:** Hacker News (150+ points), Lobsters, InfoQ, GitHub Blog, Stack Overflow Blog, Martin Fowler, Pragmatic Engineer
- **Anthropic:** news, research and engineering posts from anthropic.com, plus the Claude blog
- **Other AI labs:** OpenAI, Google DeepMind, Hugging Face
- **AI news and analysis:** Simon Willison, Latent Space, Import AI, Ars Technica AI, MIT Technology Review AI
- **Left out:** arXiv cs.SE (140 papers in today's feed).

### Reading on all three devices
- NetNewsWire has Mac, iPhone and iPad apps; an article read on one is marked read on the others.
- Use "All Unread" with read articles hidden, so the two never mix. Star anything you want to keep.

## Detailed Design

### 1. How articles get from the job to your devices
The job never talks to NetNewsWire. It updates a file at a fixed web address, and NetNewsWire checks that address.

```
06:17  GitHub Actions runs build_feed.py
         -> reads the sources, removes duplicates, picks up to 40
         -> updates feed.xml (articles) and digest.xml (one daily summary)
         -> publishes both to GitHub Pages
later  NetNewsWire on each device refreshes and downloads both files
         -> new articles appear as unread
```

- Articles: `https://manho0501.github.io/daily-news/feed.xml`
- Daily summary: `https://manho0501.github.io/daily-news/digest.xml`

### 2. Setting up NetNewsWire (once)
1. Install it from netnewswire.com on the Mac, and from the App Store on the iPhone and iPad (needs iOS 26 or newer).
2. On all three, add an **iCloud** account in NetNewsWire's settings, using the same Apple Account. Don't use the "On My Mac/iPhone" account, which doesn't sync.
3. On the Mac, add the two addresses above to the iCloud account. They then appear on the iPhone and iPad.
4. Set the Mac to refresh every hour, and allow Background App Refresh on the iPhone and iPad.

### 3. Reading each day
1. Open "All Unread". It shows only what you haven't read, on any device.
2. Tap an article to see its title, source and short summary. This marks it read.
3. For the full text, open the original link or use Reader View. Paywalled articles, such as some Pragmatic Engineer posts, still need a subscription.
4. The read mark goes through iCloud to the other devices, usually after a short delay. Read articles stay in the feed's own list unless you hide them.

### 4. How you get notified
- **The job doesn't push anything.** NetNewsWire shows the notification when it refreshes and finds something new.
- It sends **one notification per article**, so turning it on for `feed.xml` could mean 40 alerts.
- So `digest.xml` gets one item a day, such as "Tue 22 Dec: 32 new articles", listing the top headlines. Turn on notifications for **this feed only**, on each device where you want them.
- **Timing isn't exact:** iOS decides when apps refresh in the background, so the alert may come well after 06:17. Opening the app refreshes it straight away.
- If you need an alert at a reliable time, the job could send a push through a service such as ntfy or Telegram. That is not in this version.

### 5. When something goes wrong
- **One source fails:** the other articles are still published, and the daily summary names the failed source.
- **Every source fails, or anthropic.com returns no pages:** the run is marked failed, and GitHub emails you if Actions failure emails are on in your GitHub settings. Any articles found are published first.
- **Publishing fails:** the list of sent articles is saved only after publishing succeeds, so the next run picks those articles up again.
- **An article returns as unread:** prevented by using its cleaned-up original link as a permanent ID, which never changes once sent.

### 6. Where state is stored
- **Read, unread and starred: NetNewsWire and iCloud.** Each device keeps a local copy, and small status records (article ID, read, starred) sync through your private iCloud storage. The job and GitHub never see them.
- **Already sent: `sent.json` in the GitHub repo.** It lists the ID and sent date of each published article, so the job doesn't send it twice. It is public, but shows only what was published.
- **Recent articles: `feed.xml` and `digest.xml`.** These hold the last 14 days and are public too.
- **The article ID links them.** The job writes it into the feed, and NetNewsWire uses it to remember the article's status.
- **How long things are kept:** `sent.json` remembers articles for 90 days. NetNewsWire deletes unstarred articles, read or not, once they arrived over 30 days ago and have left the feed.
- **If you replace a device:** add the iCloud account in NetNewsWire again, and your read status syncs back.
- **If `sent.json` is lost:** some recent articles may be published again, but with the same IDs, so ones you've read should stay read.

## Steps
1. Create `daily-news` as its own repo.
2. Add `feeds.json` (JSON because this Mac's Python 3.9 can't read TOML by itself) and `build_feed.py`, writing tests first.
3. Collect Anthropic in two ways:
   - The Claude blog has a working RSS feed (`claude.com/resources/articles/rss.xml`).
   - I found no feed on anthropic.com, so the script finds new `/news/` and `/research/` pages (engineering posts are there too) in its sitemap, then reads title, summary and publish date from each page.
   - Some posts, such as model launches, sit outside those two sections with no date on the page. The script finds them, with their dates, in the data behind the `/news` and `/engineering` pages.
   - Use the publish date, not the sitemap date, which can be later. Look back 7 days, since a post can appear days after its stated date.
4. For other sources, the script keeps items from the last 48 hours and drops links already sent, with at most 5 per source and 40 per day. Anthropic's site and the Claude blog count as two sources, and Anthropic posts go in first.
5. Each item is tagged "Dev" or "AI", with title, source, short summary and original link. IDs stay stable so read articles don't return as unread.
6. A broken feed is logged and skipped. The published feed keeps the last 14 days, so a few days offline loses nothing.
7. Do a local run for you to look over before anything goes online.
8. Create the GitHub repo, add the workflow, publish `feed.xml` and `digest.xml` to GitHub Pages, and trigger one run to confirm it works.
9. You install NetNewsWire on each device, add the iCloud account and subscribe once (Detailed Design, part 2). Then mark an article read on the iPhone and check the Mac and iPad.

## Good to know
- Free GitHub Pages needs a **public** repo, which you've approved: anyone could see the feed and source list, but not what you've read.
- The anthropic.com part reads web pages, so a site redesign could break it. If it finds no pages at all, the run is marked failed (Detailed Design, part 5).
- Scheduled runs can start late, sometimes by an hour or so.
- Simpler option: subscribe to the sources directly in NetNewsWire, with no cron, but also no daily cap or duplicate removal.

## Decisions made
- Public GitHub repo, up to 40 articles a day, and the sources listed above with no additions.
