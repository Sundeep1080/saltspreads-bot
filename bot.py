import os
import time
import hashlib
import logging
import requests
import feedparser
from datetime import datetime, timedelta
from telegram import Bot
from telegram.constants import ParseMode
from telegram.error import TelegramError

# ─────────────────────────────────────────────
#  CONFIGURATION — fill these in
# ─────────────────────────────────────────────
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "8141380202:AAGoQjshvfdz6AHkJSVPP1dVEECWCy7FOZg")
TELEGRAM_CHANNEL   = os.getenv("TELEGRAM_CHANNEL", "@YourChannelUsername")   # ← change this
NEWSAPI_KEY        = os.getenv("NEWSAPI_KEY", "6b46c9037adc41d481ae2b92fdd7fd34")

FETCH_INTERVAL_MINUTES = 20   # how often to check for news
MAX_ARTICLES_PER_RUN   = 10   # max posts per cycle

# ─────────────────────────────────────────────
#  NEWS SOURCES  (RSS feeds — no API key needed)
# ─────────────────────────────────────────────
RSS_FEEDS = [
    # ── Markets & Finance ──────────────────────────────────────────
    ("Reuters Business",        "https://feeds.reuters.com/reuters/businessNews"),
    ("Reuters Markets",         "https://feeds.reuters.com/reuters/companyNews"),
    ("CNBC Top News",           "https://www.cnbc.com/id/100003114/device/rss/rss.html"),
    ("CNBC Finance",            "https://www.cnbc.com/id/10000664/device/rss/rss.html"),
    ("CNBC Earnings",           "https://www.cnbc.com/id/15839135/device/rss/rss.html"),
    ("MarketWatch",             "https://feeds.marketwatch.com/marketwatch/topstories/"),
    ("MarketWatch Markets",     "https://feeds.marketwatch.com/marketwatch/marketpulse/"),
    ("Investing.com News",      "https://www.investing.com/rss/news.rss"),
    ("Investopedia",            "https://www.investopedia.com/feedbuilder/feed/getfeed/?feedName=rss_headline"),
    ("Yahoo Finance",           "https://finance.yahoo.com/news/rssindex"),
    ("Seeking Alpha",           "https://seekingalpha.com/feed.xml"),
    ("The Motley Fool",         "https://www.fool.com/feeds/index.aspx"),
    ("Barron's",                "https://www.barrons.com/xml/rss/3_7531.xml"),
    ("Bloomberg Markets",       "https://feeds.bloomberg.com/markets/news.rss"),
    ("Bloomberg Technology",    "https://feeds.bloomberg.com/technology/news.rss"),
    ("Financial Times",         "https://www.ft.com/?format=rss"),
    ("Wall Street Journal",     "https://feeds.a.dj.com/rss/RSSMarketsMain.xml"),
    ("Forbes Finance",          "https://www.forbes.com/money/feed/"),
    ("Business Insider",        "https://feeds.businessinsider.com/custom/all"),
    # ── SEC / Regulatory ───────────────────────────────────────────
    ("SEC Press Releases",      "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&dateb=&owner=include&count=40&search_text=&output=atom"),
    ("SEC Litigation",          "https://www.sec.gov/rss/litigation/litreleases.xml"),
    ("SEC Enforcement",         "https://www.sec.gov/rss/litigation/admin.xml"),
    # ── Earnings / Dividends ───────────────────────────────────────
    ("Zacks Earnings",          "https://www.zacks.com/rss/comhead_headline.php?output=xml"),
    ("Dividend.com",            "https://www.dividend.com/rss/"),
    # ── Tech / Companies ───────────────────────────────────────────
    ("TechCrunch",              "https://techcrunch.com/feed/"),
    ("The Verge Business",      "https://www.theverge.com/rss/business/index.xml"),
    ("Ars Technica Business",   "https://feeds.arstechnica.com/arstechnica/business"),
    # ── Global / Macro ─────────────────────────────────────────────
    ("CNBC World",              "https://www.cnbc.com/id/100727362/device/rss/rss.html"),
    ("Economic Times Markets",  "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms"),
    ("Mint Markets",            "https://www.livemint.com/rss/markets"),
]

# ─────────────────────────────────────────────
#  KEYWORDS that make a story "financial news"
# ─────────────────────────────────────────────
FINANCIAL_KEYWORDS = [
    "earnings", "revenue", "profit", "loss", "dividend", "stock", "share",
    "IPO", "merger", "acquisition", "contract", "deal", "partnership",
    "fine", "penalty", "lawsuit", "settlement", "SEC", "FDA", "FTC", "DOJ",
    "quarterly", "annual", "forecast", "guidance", "market", "trading",
    "investment", "fund", "bond", "yield", "rate", "inflation", "GDP",
    "layoff", "hire", "CEO", "CFO", "board", "shareholder", "buyback",
    "bankruptcy", "default", "debt", "credit", "downgrade", "upgrade",
    "analyst", "target price", "buy", "sell", "hold", "rating",
    "supply chain", "tariff", "regulation", "compliance",
]

# Category emoji tags
CATEGORY_MAP = {
    "earnings":    ("📊", "EARNINGS"),
    "dividend":    ("💰", "DIVIDENDS"),
    "fine":        ("⚖️",  "REGULATORY"),
    "penalty":     ("⚖️",  "REGULATORY"),
    "lawsuit":     ("⚖️",  "REGULATORY"),
    "settlement":  ("⚖️",  "REGULATORY"),
    "sec":         ("🏛️",  "SEC"),
    "merger":      ("🤝", "M&A"),
    "acquisition": ("🤝", "M&A"),
    "ipo":         ("🚀", "IPO"),
    "contract":    ("📝", "CONTRACT"),
    "deal":        ("🤝", "DEAL"),
    "layoff":      ("👥", "WORKFORCE"),
    "bankruptcy":  ("🔴", "BANKRUPTCY"),
    "dividend":    ("💰", "DIVIDENDS"),
    "forecast":    ("🔮", "OUTLOOK"),
    "guidance":    ("🔮", "OUTLOOK"),
    "upgrade":     ("📈", "ANALYST"),
    "downgrade":   ("📉", "ANALYST"),
    "market":      ("📈", "MARKETS"),
}

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(message)s",
    level=logging.INFO
)
log = logging.getLogger(__name__)

# In-memory seen set (persists for the process lifetime)
seen_hashes: set = set()


def hash_article(title: str) -> str:
    return hashlib.md5(title.lower().strip().encode()).hexdigest()


def is_financial(text: str) -> bool:
    text_lower = text.lower()
    return any(kw in text_lower for kw in FINANCIAL_KEYWORDS)


def categorise(text: str):
    text_lower = text.lower()
    for kw, (emoji, label) in CATEGORY_MAP.items():
        if kw in text_lower:
            return emoji, label
    return "📰", "MARKET NEWS"


def fetch_newsapi(query: str = "stock market earnings dividends") -> list[dict]:
    """Pull latest articles from NewsAPI."""
    url = "https://newsapi.org/v2/everything"
    yesterday = (datetime.utcnow() - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
    params = {
        "q": query,
        "from": yesterday,
        "sortBy": "publishedAt",
        "language": "en",
        "pageSize": 30,
        "apiKey": NEWSAPI_KEY,
    }
    try:
        r = requests.get(url, params=params, timeout=10)
        data = r.json()
        articles = data.get("articles", [])
        results = []
        for a in articles:
            results.append({
                "title":   a.get("title", ""),
                "summary": a.get("description", ""),
                "url":     a.get("url", ""),
                "source":  a.get("source", {}).get("name", "NewsAPI"),
                "time":    a.get("publishedAt", "")[:16].replace("T", " "),
            })
        return results
    except Exception as e:
        log.warning(f"NewsAPI error: {e}")
        return []


def fetch_rss_feeds() -> list[dict]:
    """Pull articles from all RSS feeds."""
    articles = []
    for name, url in RSS_FEEDS:
        try:
            feed = feedparser.parse(url)
            for entry in feed.entries[:5]:   # max 5 per feed
                title   = entry.get("title", "")
                summary = entry.get("summary", entry.get("description", ""))
                link    = entry.get("link", "")
                # Strip HTML tags from summary
                import re
                summary = re.sub(r"<[^>]+>", "", summary)[:300]
                published = entry.get("published", entry.get("updated", ""))[:16]

                if title:
                    articles.append({
                        "title":   title,
                        "summary": summary,
                        "url":     link,
                        "source":  name,
                        "time":    published,
                    })
        except Exception as e:
            log.warning(f"RSS error [{name}]: {e}")
    return articles


def format_message(article: dict) -> str:
    emoji, category = categorise(article["title"] + " " + article["summary"])
    title   = article["title"].strip()
    summary = article["summary"].strip()
    source  = article["source"]
    url     = article["url"]
    time_   = article["time"]

    # Truncate summary
    if len(summary) > 280:
        summary = summary[:277] + "..."

    lines = [
        f"{emoji} *{category}*",
        f"",
        f"*{title}*",
    ]
    if summary and summary.lower() != title.lower():
        lines.append(f"")
        lines.append(f"{summary}")
    lines += [
        f"",
        f"🔗 [Read more]({url})",
        f"📡 _{source}_  •  🕐 {time_} UTC",
        f"",
        f"━━━━━━━━━━━━━━━━━━━━",
        f"📲 @SALTSPREADSBOT",
    ]
    return "\n".join(lines)


def send_to_telegram(bot: Bot, message: str):
    bot.send_message(
        chat_id=TELEGRAM_CHANNEL,
        text=message,
        parse_mode=ParseMode.MARKDOWN,
        disable_web_page_preview=False,
    )


def run_cycle(bot: Bot):
    log.info("── Starting news fetch cycle ──")
    all_articles = []

    # 1. RSS feeds
    rss = fetch_rss_feeds()
    log.info(f"RSS: {len(rss)} articles fetched")
    all_articles.extend(rss)

    # 2. NewsAPI
    api = fetch_newsapi()
    log.info(f"NewsAPI: {len(api)} articles fetched")
    all_articles.extend(api)

    # Filter: financial relevance + dedup
    new_articles = []
    for a in all_articles:
        text = a["title"] + " " + a["summary"]
        if not is_financial(text):
            continue
        h = hash_article(a["title"])
        if h in seen_hashes:
            continue
        seen_hashes.add(h)
        new_articles.append(a)

    log.info(f"After filter: {len(new_articles)} new articles")

    posted = 0
    for article in new_articles[:MAX_ARTICLES_PER_RUN]:
        try:
            msg = format_message(article)
            send_to_telegram(bot, msg)
            log.info(f"✅ Posted: {article['title'][:60]}")
            posted += 1
            time.sleep(3)   # avoid Telegram rate limit
        except TelegramError as e:
            log.error(f"Telegram error: {e}")
        except Exception as e:
            log.error(f"Post error: {e}")

    log.info(f"── Cycle done. Posted {posted} articles ──")


def main():
    log.info("🚀 SaltSpreads Market Bot starting...")
    bot = Bot(token=TELEGRAM_BOT_TOKEN)

    # Confirm bot identity
    me = bot.get_me()
    log.info(f"Bot: @{me.username}")

    while True:
        try:
            run_cycle(bot)
        except Exception as e:
            log.error(f"Cycle error: {e}")

        log.info(f"💤 Sleeping {FETCH_INTERVAL_MINUTES} minutes...")
        time.sleep(FETCH_INTERVAL_MINUTES * 60)


if __name__ == "__main__":
    main()
