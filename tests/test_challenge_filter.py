"""Local verification for the bot-challenge page filter.

Run from the repo root:  python tests/test_challenge_filter.py

Guards against pushing summaries of anti-bot interstitials
(PerimeterX "Client Challenge", Cloudflare, etc.) to Lark.
"""
import os
import sys

# The module configures a RotatingFileHandler at import time.
os.makedirs("logs", exist_ok=True)
os.environ.setdefault("SENT_STORIES_PATH", os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "fixtures", "sent_stories.jsonl"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from unittest import mock

# The module pulls in optional prod deps (sumy, etc.) at import time; the
# functions under test don't use them, so stub whatever is missing.
for _attempt in range(30):
    try:
        import adailocal as ad
        break
    except ModuleNotFoundError as e:
        sys.modules[e.name] = mock.MagicMock()
else:  # pragma: no cover
    raise RuntimeError("could not import adailocal even with stubs")

PASS, FAIL = "PASS", "FAIL"
results = []


def check(name, cond, detail=""):
    results.append((name, cond))
    print(f"[{PASS if cond else FAIL}] {name}" + (f"  ({detail})" if detail else ""))


PERIMETER_X = (
    "Client Challenge\n\nThis page requires you to complete a Client Challenge. "
    "Please enable JavaScript and cookies to continue, or press & hold "
    "to confirm you are a human."
)
CLOUDFLARE = (
    "Just a moment... Checking your browser before accessing the site. "
    "This process is automatic. Your browser will redirect you shortly. "
    "Cloudflare Ray ID: 8f3a1b2c4d5e6f78"
)
LOW_CONF_PAIR = "Request blocked: our bot detection system flagged unusual behavior."
REAL_ARTICLE = (
    "Xiaomi has unveiled the 15 Ultra in Malaysia. The new flagship features "
    "a Leica co-engineered quad camera system, a Snapdragon 8 Elite chipset, "
    "and a 6,000mAh silicon-carbon battery that supports 90W wired charging."
)
ARTICLE_WITH_GENERIC_HIT = (
    "Analysts say the new export rules could challenge local assembly plans, "
    "but manufacturers remain confident that demand will keep growing "
    "throughout the second half of the year."
)

# --- is_challenge_page_text ---
check("PerimeterX page detected", ad.is_challenge_page_text(PERIMETER_X) is True)
check("Cloudflare page detected", ad.is_challenge_page_text(CLOUDFLARE) is True)
check("Two low-confidence hits detected", ad.is_challenge_page_text(LOW_CONF_PAIR) is True)
check("Real article not flagged", ad.is_challenge_page_text(REAL_ARTICLE) is False)
check("Generic single hit not flagged", ad.is_challenge_page_text(ARTICLE_WITH_GENERIC_HIT) is False)
check("Empty text not flagged", ad.is_challenge_page_text("") is False)
check("None not flagged", ad.is_challenge_page_text(None) is False)

# --- read_article_content wrapper ---
with mock.patch.object(ad, "_read_article_content_raw", return_value=PERIMETER_X):
    check("Wrapper drops challenge content", ad.read_article_content("https://example.com/a") == "")
with mock.patch.object(ad, "_read_article_content_raw", return_value=REAL_ARTICLE):
    check("Wrapper keeps article content",
          ad.read_article_content("https://example.com/b") == REAL_ARTICLE)
with mock.patch.object(ad, "_read_article_content_raw", return_value=""):
    check("Wrapper passes through empty content", ad.read_article_content("https://example.com/c") == "")

failed = [name for name, ok in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} passed")
sys.exit(1 if failed else 0)
