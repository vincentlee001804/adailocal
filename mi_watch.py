# mi_watch.py — Watch Xiaomi's official "Discover" news pages (mi.com) and push
# new articles to Feishu/Lark via the existing Incoming Webhook.
#
# The Discover pages (e.g. /my/discover/news) are JavaScript SPAs with no RSS,
# but they load from Xiaomi's own JSON API, which is callable with plain HTTP:
#
#   List:   https://go.buy.mi.com/my/page/discovery?from=pc&page_num=1&show_type=news
#   Detail: https://go.buy.mi.com/my/discovery/land?from=pc&id=<article id>
#
# No browser required — much lighter and more robust than scraping the SPA.
#
# Usage:
#   python mi_watch.py            # standalone one-shot scan
#   import mi_watch; mi_watch.scan_and_push()   # from adailocal.py loop
#
# Config (env / .env):
#   MI_PAGE_URL             default https://www.mi.com/my/discover/news
#                           (canonical link base shown on cards)
#   MI_MAX_PUSH_PER_SCAN    default 3   (max cards pushed per scan)
#   MI_SCAN_PAGES           default 2   (listing pages to read per scan)
#   MI_WATCH_INTERVAL_SEC   default 10800 (3h; used by adailocal.py gate)
#   MI_WATCH_ENABLED        default 1   (set 0 to disable the gate)
#   SENT_MI_ARTICLES_PATH   default logs/sent_mi_articles.txt
#   MI_LAST_SCAN_PATH       default logs/mi_watch_last.txt

import os
import re
import sys
import time
import hashlib
from datetime import datetime, timezone, timedelta

import requests

# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

def _load_env_file():
    """Load .env the same way adailocal.py does (manual fallback)."""
    try:
        from dotenv import load_dotenv
        load_dotenv()
        return
    except ImportError:
        pass
    try:
        with open('.env', 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    key, value = line.split('=', 1)
                    os.environ.setdefault(key.strip(), value.strip())
    except FileNotFoundError:
        pass


MI_PAGE_URL = os.environ.get("MI_PAGE_URL", "https://www.mi.com/my/discover/news").strip()
MI_MAX_PUSH = int(os.environ.get("MI_MAX_PUSH_PER_SCAN", "3"))
MI_SCAN_PAGES = int(os.environ.get("MI_SCAN_PAGES", "2"))
SENT_MI_ARTICLES_PATH = os.environ.get("SENT_MI_ARTICLES_PATH", "logs/sent_mi_articles.txt")
MI_LAST_SCAN_PATH = os.environ.get("MI_LAST_SCAN_PATH", "logs/mi_watch_last.txt")

MI_API_LIST = "https://go.buy.mi.com/my/page/discovery"
MI_API_DETAIL = "https://go.buy.mi.com/my/discovery/land"
MI_CANONICAL_BASE = "https://www.mi.com/my/discover/article?id="

REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Referer": MI_PAGE_URL,
}

MYT = timezone(timedelta(hours=8))  # Malaysia Time

MAX_TRACKED_KEYS = 500  # how many sent-article keys we keep around

# --------------------------------------------------------------------------
# State persistence
# --------------------------------------------------------------------------

def load_sent_keys():
    try:
        with open(SENT_MI_ARTICLES_PATH, "r", encoding="utf-8") as f:
            return [ln.strip() for ln in f if ln.strip()]
    except FileNotFoundError:
        return []


def save_sent_keys(keys):
    os.makedirs(os.path.dirname(SENT_MI_ARTICLES_PATH) or ".", exist_ok=True)
    with open(SENT_MI_ARTICLES_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(keys[-MAX_TRACKED_KEYS:]) + "\n")


def get_last_scan_ts():
    try:
        with open(MI_LAST_SCAN_PATH, "r") as f:
            return int(f.read().strip() or "0")
    except Exception:
        return 0


def set_last_scan_ts(ts=None):
    os.makedirs(os.path.dirname(MI_LAST_SCAN_PATH) or ".", exist_ok=True)
    with open(MI_LAST_SCAN_PATH, "w") as f:
        f.write(str(int(ts or time.time())))


def _article_key(url):
    return hashlib.sha1(url.encode("utf-8", "ignore")).hexdigest()

# --------------------------------------------------------------------------
# Xiaomi Discover API
# --------------------------------------------------------------------------

def _api_get(url, params):
    resp = requests.get(url, params=params, headers=REQUEST_HEADERS, timeout=20)
    resp.raise_for_status()
    payload = resp.json()
    if payload.get("errno") != 0:
        raise RuntimeError(f"mi.com API error {payload.get('errno')}: {payload.get('errmsg')}")
    return payload.get("data") or {}


def scrape_articles(pages=MI_SCAN_PAGES):
    """Read the Discover news listing API and return article cards."""
    cards = []
    seen = set()
    for page_num in range(1, pages + 1):
        data = _api_get(MI_API_LIST, {"from": "pc", "page_num": page_num, "show_type": "news"})
        assemblies = data.get("page_data") or []
        count = 0
        for asm in assemblies:
            for item in asm.get("assembly_info") or []:
                m = re.search(r"[?&]id=(\d+)", item.get("go_to_url") or "")
                if not m:
                    continue
                article_id = m.group(1)
                if article_id in seen:
                    continue
                seen.add(article_id)
                cards.append({
                    "id": article_id,
                    "url": MI_CANONICAL_BASE + article_id,
                    "title": (item.get("title") or "").strip(),
                    "image": item.get("image_url") or "",
                })
                count += 1
        print(f"📙 Mi Discover page {page_num}: {count} article(s)")
        if count == 0:
            break
    print(f"📙 Mi Discover: {len(cards)} article(s) total")
    return cards


def fetch_article(article_id):
    """Fetch one article's detail (title, desc, date, view count, body text)."""
    data = _api_get(MI_API_DETAIL, {"from": "pc", "id": article_id})
    add_time = data.get("add_time") or ""
    date_str = ""
    try:
        date_str = datetime.fromtimestamp(int(add_time), tz=MYT).strftime("%Y-%m-%d")
    except (ValueError, TypeError, OSError):
        date_str = ""
    text = re.sub(r"<[^>]+>", " ", data.get("content") or "")
    text = " ".join(text.split())
    return {
        "title": (data.get("title") or "").strip(),
        "desc": (data.get("desc") or "").strip(),
        "date": date_str,
        "views": str(data.get("view_cnt") or ""),
        "text": text,
    }

# --------------------------------------------------------------------------
# Push
# --------------------------------------------------------------------------

def _get_webhooks():
    urls, secret = [], os.environ.get("FEISHU_WEBHOOK_SECRET", "").strip()
    for k in ("FEISHU_WEBHOOK_URL", "FEISHU_WEBHOOK_URL_2", "FEISHU_WEBHOOK_URL_3"):
        u = os.environ.get(k, "").strip()
        if u:
            urls.append(u)
    return urls, secret


def _build_content(card, article):
    link = f"[查看官方文章]({card['url']})"
    body = article.get("desc") or ""
    text = article.get("text", "")
    if text:
        excerpt = text[:250] + ("…" if len(text) > 250 else "")
        body = f"{body}\n{excerpt}".strip() if body else excerpt
    if not body:
        body = "(无描述)"
    meta = f"⏰ 发布于 {article.get('date') or '未知日期'}"
    if article.get("views"):
        meta += f"　👁 {article['views']}"
    return f"{body}\n\n{meta}\n🔗 {link}"


def _ai_title_and_content(card, article):
    """AI-generated Chinese title + summary via adailocal's MiMo→Gemini chain,
    so official-article cards look like the news cards. Returns (None, None) when
    the LLM flags the article to skip; falls back to raw official content when
    AI is unavailable."""
    body_text = article.get("text") or article.get("desc") or article.get("title") or ""
    try:
        from adailocal import ai_summarize_content, _apply_chinese_name_map, _is_mostly_english
        cn_title, summary, _provider = ai_summarize_content(
            article.get("title") or card["title"], body_text[:5000])
        if (not summary or "skip" in summary.lower()
                or "skip" in (cn_title or "").lower()):
            print(f"📙 Mi watch: AI flagged article id={card['id']} as skip")
            return None, None
        if _is_mostly_english(summary):
            # LLM chain degraded to English passthrough (API failure fallback):
            # treat as failure so we fall back to raw official content below.
            raise ValueError("AI summary came back English (degraded fallback)")
        title = _apply_chinese_name_map((cn_title or "").strip()) \
            or f"【小米官方】{article['title'] or card['title']}"
        if not title.startswith("【"):
            title = f"【小米官方】{title}"
        summary = _apply_chinese_name_map(summary.strip())
        meta = f"⏰ 发布于 {article.get('date') or '未知日期'}"
        if article.get("views"):
            meta += f"　👁 {article['views']}"
        content = f"{summary}\n\n{meta}\n🔗 [查看官方文章]({card['url']})"
        return title, content
    except Exception as e:
        print(f"⚠️  Mi watch: AI summary failed, falling back to raw content: {e}")
        raw_title = f"【小米官方】{article['title'] or card['title']}" \
            if (article['title'] or card['title']) else "【小米官方】Xiaomi Discover 新文章"
        return raw_title, _build_content(card, article)


def scan_and_push(webhook_urls=None, secret=None, page_url=MI_PAGE_URL):
    """One scan cycle: scrape → dedup → push new articles. Returns count pushed."""
    if webhook_urls is None:
        webhook_urls, secret = _get_webhooks()
    if not webhook_urls:
        print("❌ Mi watch: no Feishu webhook configured, skipping push")
        return 0

    from adailocal import send_card_via_webhook  # reuse existing sender

    sent_keys = load_sent_keys()
    sent_set = set(sent_keys)

    cards = scrape_articles()
    if not cards:
        print("📙 Mi watch: no articles found (API change or block?)")
        return 0

    new_cards = [c for c in cards if _article_key(c["url"]) not in sent_set]
    if not new_cards:
        print(f"📙 Mi watch: no new articles ({len(cards)} listed, all seen before)")
        return 0

    print(f"📙 Mi watch: {len(new_cards)} new article(s) to push")
    pushed = 0
    for card in new_cards[:MI_MAX_PUSH]:
        try:
            article = fetch_article(card["id"])
        except Exception as e:
            print(f"⚠️  Mi watch: detail fetch failed for id={card['id']}: {e}")
            continue
        title, content = _ai_title_and_content(card, article)
        if title is None:
            # LLM flagged this article as skip — mark sent so we don't retry
            sent_keys.append(_article_key(card["url"]))
            continue
        ok_any = False
        for wh in webhook_urls:
            try:
                # Returns None on success, raises on failure
                send_card_via_webhook(wh, title, content, secret=secret,
                                      attribution="Xiaomi 官方 Discover")
                ok_any = True
            except Exception as e:
                print(f"⚠️  Mi watch: send failed for webhook: {e}")
        if ok_any:
            sent_keys.append(_article_key(card["url"]))
            pushed += 1
            print(f"✅ Mi article pushed: {card['url']}")
        else:
            print(f"⚠️  Mi article NOT marked sent (push failed): {card['url']}")
            break  # don't burn through the backlog on failures

    save_sent_keys(sent_keys)
    return pushed


# --------------------------------------------------------------------------

if __name__ == "__main__":
    _load_env_file()
    print(f"📙 Mi watch standalone scan: {MI_PAGE_URL}")
    n = scan_and_push()
    set_last_scan_ts()
    print(f"📙 Done. {n} new article(s) pushed.")
    sys.exit(0)
