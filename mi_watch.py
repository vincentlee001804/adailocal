# mi_watch.py — Watch Xiaomi's official "Discover" channels (mi.com) and push
# new articles/videos to Feishu/Lark via the existing Incoming Webhook.
#
# The Discover pages are JavaScript SPAs with no RSS, but they load from
# Xiaomi's own JSON API, which is callable with plain HTTP — no browser needed:
#
#   List:   https://go.buy.mi.com/<region>/page/discovery?from=pc&page_num=N&show_type=<channel>
#   Detail: https://go.buy.mi.com/<region>/discovery/land?from=pc&id=<item id>
#
# Channels follow the site's navigation: "news" (/discover/news), "events"
# (/discover/playwithmi — mostly product promo videos on the MY site), and
# "newsroom" (/discover/newsroom — global press releases). Both the Malaysia
# ("my") and Global ("global") regions are watched. The same story often
# appears in several places under different ids, so dedup is done on canonical
# URL *and* normalized title.
#
# Usage:
#   python mi_watch.py            # standalone one-shot scan
#   import mi_watch; mi_watch.scan_and_push()   # from adailocal.py loop
#
# Config (env / .env):
#   MI_SOURCES              default "my:news,my:recommended,my:events,global:news,global:newsroom"
#                           (comma-separated <region>:<channel> pairs; overrides MI_REGIONS)
#   MI_REGIONS              legacy: regions for the "news" channel only
#   MI_MAX_PUSH_PER_SCAN    default 3   (max cards pushed per scan)
#   MI_SCAN_PAGES           default 2   (listing pages to read per source)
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
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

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


def _parse_sources():
    raw = os.environ.get("MI_SOURCES", "").strip()
    if raw:
        out = []
        for part in raw.split(","):
            part = part.strip()
            if ":" in part:
                region, channel = part.split(":", 1)
                out.append((region.strip(), channel.strip()))
        if out:
            return out
    raw_regions = os.environ.get("MI_REGIONS", "").strip()
    if raw_regions:
        # Legacy: regions explicitly configured → news channel only
        return [(r.strip(), "news") for r in raw_regions.split(",") if r.strip()]
    # global "articles" and "recommended" return the same press-release items as
    # "newsroom" (identical ids), so newsroom alone covers them; title dedup
    # collapses any stragglers. global "news" is a DIFFERENT content set
    # (discover stories, 0 overlap with newsroom) and must stay. my "recommended"
    # is 100% promo videos; it is listed with a skip-videos filter per config,
    # which currently yields nothing but catches a future non-video post.
    return [("my", "news"), ("my", "recommended"), ("my", "events"),
            ("global", "news"), ("global", "newsroom")]


# Sources whose video cards should be skipped entirely (rather than pushed as
# raw 🎬 cards). Videos have no article text, so a card would be just a title.
SKIP_VIDEO_SOURCES = {("my", "recommended")}


MI_SOURCES = _parse_sources()
MI_MAX_PUSH = int(os.environ.get("MI_MAX_PUSH_PER_SCAN", "3"))
MI_SCAN_PAGES = int(os.environ.get("MI_SCAN_PAGES", "2"))
SENT_MI_ARTICLES_PATH = os.environ.get("SENT_MI_ARTICLES_PATH", "logs/sent_mi_articles.txt")
MI_LAST_SCAN_PATH = os.environ.get("MI_LAST_SCAN_PATH", "logs/mi_watch_last.txt")

MI_API_LIST = "https://go.buy.mi.com/{region}/page/discovery"
MI_API_DETAIL = "https://go.buy.mi.com/{region}/discovery/land"
MI_CHANNEL_PATH = {
    "news": "discover/news",
    "events": "discover/playwithmi",
    "newsroom": "discover/newsroom",
    "recommended": "discover",
}

DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

MYT = timezone(timedelta(hours=8))  # Malaysia Time

MAX_TRACKED_KEYS = 1000  # how many sent-article keys/title-keys we keep around

# --------------------------------------------------------------------------
# State persistence
# --------------------------------------------------------------------------

def load_sent_keys():
    """State file lines: sha1 of canonical URL, or 't:' + sha1 of normalized title."""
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


def _title_key(title):
    norm = " ".join((title or "").lower().split())
    return "t:" + hashlib.sha1(norm.encode("utf-8", "ignore")).hexdigest()

# --------------------------------------------------------------------------
# Xiaomi Discover API
# --------------------------------------------------------------------------

def _canonical_url(url):
    """Normalize a go_to_url into a shareable canonical link."""
    u = (url or "").replace("mobile.mi.com", "www.mi.com")
    parts = urlsplit(u)
    qs = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
          if not k.startswith("NativeType")]
    return urlunsplit(("https", parts.netloc, parts.path,
                       urlencode(qs), "")).rstrip("/")


def _api_get(url, params, referer):
    headers = {
        "User-Agent": DESKTOP_UA,
        "Accept": "application/json",
        "Referer": referer,
    }
    resp = requests.get(url, params=params, headers=headers, timeout=20)
    resp.raise_for_status()
    payload = resp.json()
    if payload.get("errno") != 0:
        raise RuntimeError(f"mi.com API error {payload.get('errno')}: {payload.get('errmsg')}")
    return payload.get("data") or {}


def scrape_articles(region="my", channel="news", pages=MI_SCAN_PAGES):
    """Read one region/channel listing API and return content cards."""
    cards = []
    seen = set()
    skip_videos = (region, channel) in SKIP_VIDEO_SOURCES
    referer = f"https://www.mi.com/{region}/{MI_CHANNEL_PATH.get(channel, 'discover/' + channel)}"
    for page_num in range(1, pages + 1):
        data = _api_get(
            MI_API_LIST.format(region=region),
            {"from": "pc", "page_num": page_num, "show_type": channel},
            referer,
        )
        assemblies = data.get("page_data") or []
        count = 0
        for asm in assemblies:
            for item in asm.get("assembly_info") or []:
                m = re.search(r"[?&]id=(\d+)", item.get("go_to_url") or "")
                title = (item.get("title") or "").strip()
                if not m or not title:
                    continue  # skip microsite links and empty-title slots
                if skip_videos and "/video/" in (item.get("go_to_url") or ""):
                    continue  # source configured to skip video cards
                item_id = m.group(1)
                if item_id in seen:
                    continue
                seen.add(item_id)
                cards.append({
                    "id": item_id,
                    "region": region,
                    "channel": channel,
                    "url": _canonical_url(item.get("go_to_url")),
                    "title": title,
                    "image": item.get("image_url") or "",
                })
                count += 1
        print(f"📙 Mi Discover [{region}/{channel}] page {page_num}: {count} item(s)")
        if count == 0:
            break
    print(f"📙 Mi Discover [{region}/{channel}]: {len(cards)} item(s) total")
    return cards


def fetch_article(article_id, region="my"):
    """Fetch one item's detail (title, desc, date, view count, body text)."""
    data = _api_get(
        MI_API_DETAIL.format(region=region),
        {"from": "pc", "id": article_id},
        f"https://www.mi.com/{region}/discover/news",
    )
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
        "video": bool(data.get("video_url")) and not text,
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
    link = f"[查看官方内容]({card['url']})"
    body = article.get("desc") or ""
    text = article.get("text", "")
    if text:
        excerpt = text[:250] + ("…" if len(text) > 250 else "")
        body = f"{body}\n{excerpt}".strip() if body else excerpt
    if not body:
        body = "(无描述)"
    kind = "🎬 视频　" if article.get("video") else ""
    meta = f"{kind}⏰ 发布于 {article.get('date') or '未知日期'}"
    if article.get("views"):
        meta += f"　👁 {article['views']}"
    return f"{body}\n\n{meta}\n🔗 {link}"


def _ai_title_and_content(card, article):
    """AI-generated Chinese title + summary via adailocal's MiMo→Gemini chain,
    so official cards look like the news cards. Returns (None, None) when the
    LLM flags the item to skip; falls back to raw official content when AI is
    unavailable, degraded, or the item has too little text to summarize
    (e.g. promo videos)."""
    body_text = article.get("text") or ""
    if len(body_text) < 100:
        # Too thin for AI (typical for promo videos) — push raw official text.
        raw_title = f"【小米官方】{article['title'] or card['title']}"
        return raw_title, _build_content(card, article)
    try:
        from adailocal import ai_summarize_content, _apply_chinese_name_map, _is_mostly_english
        cn_title, summary, _provider = ai_summarize_content(
            article.get("title") or card["title"], body_text[:5000])
        if (not summary or "skip" in summary.lower()
                or "skip" in (cn_title or "").lower()):
            print(f"📙 Mi watch: AI flagged item id={card['id']} as skip")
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
        kind = "🎬 视频　" if article.get("video") else ""
        meta = f"{kind}⏰ 发布于 {article.get('date') or '未知日期'}"
        if article.get("views"):
            meta += f"　👁 {article['views']}"
        content = f"{summary}\n\n{meta}\n🔗 [查看官方内容]({card['url']})"
        return title, content
    except Exception as e:
        print(f"⚠️  Mi watch: AI summary failed, falling back to raw content: {e}")
        raw_title = f"【小米官方】{article['title'] or card['title']}" \
            if (article['title'] or card['title']) else "【小米官方】Xiaomi Discover 新内容"
        return raw_title, _build_content(card, article)


def scan_and_push(webhook_urls=None, secret=None):
    """One scan cycle: scrape all sources → dedup (URL + title) → push new
    items. Returns count pushed."""
    if webhook_urls is None:
        webhook_urls, secret = _get_webhooks()
    if not webhook_urls:
        print("❌ Mi watch: no Feishu webhook configured, skipping push")
        return 0

    from adailocal import send_card_via_webhook  # reuse existing sender

    state_lines = load_sent_keys()
    sent_url_keys = {l for l in state_lines if not l.startswith("t:")}
    sent_titles = {l for l in state_lines if l.startswith("t:")}

    # Collect new cards across all sources; title dedup also applies within the
    # scan so the same story in two places only pushes once.
    new_cards = []
    for region, channel in MI_SOURCES:
        try:
            cards = scrape_articles(region, channel)
        except Exception as e:
            print(f"⚠️  Mi watch: [{region}/{channel}] listing failed: {e}")
            continue
        for c in cards:
            uk, tk = _article_key(c["url"]), _title_key(c["title"])
            if uk in sent_url_keys or tk in sent_titles:
                continue
            sent_titles.add(tk)  # tentatively; persisted only on push/skip
            new_cards.append(c)

    if not new_cards:
        print("📙 Mi watch: no new items (all sources, all seen before)")
        return 0

    print(f"📙 Mi watch: {len(new_cards)} new item(s) to push")
    pushed = 0
    for card in new_cards[:MI_MAX_PUSH]:
        try:
            article = fetch_article(card["id"], region=card["region"])
        except Exception as e:
            print(f"⚠️  Mi watch: detail fetch failed for id={card['id']}: {e}")
            continue
        uk, tk = _article_key(card["url"]), _title_key(card["title"])
        title, content = _ai_title_and_content(card, article)
        if title is None:
            # LLM flagged this item as skip — mark sent so we don't retry
            state_lines.extend([uk, tk])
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
            state_lines.extend([uk, tk])
            pushed += 1
            print(f"✅ Mi item pushed: {card['url']}")
        else:
            print(f"⚠️  Mi item NOT marked sent (push failed): {card['url']}")
            break  # don't burn through the backlog on failures

    save_sent_keys(state_lines)
    return pushed


# --------------------------------------------------------------------------

if __name__ == "__main__":
    _load_env_file()
    srcs = ", ".join(f"{r}/{c}" for r, c in MI_SOURCES)
    print(f"📙 Mi watch standalone scan: {srcs}")
    n = scan_and_push()
    set_last_scan_ts()
    print(f"📙 Done. {n} new item(s) pushed.")
    sys.exit(0)
