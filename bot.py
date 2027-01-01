import os
import re
import time
import html
import hashlib
import sqlite3
import logging
import threading
import datetime
import asyncio
import urllib.request
import xml.etree.ElementTree as ET
from flask import Flask, request
from telegram import (
    Bot,
    KeyboardButton,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.constants import ParseMode
from google import genai

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
logger = logging.getLogger("bbloomberg_uz_bot")

app = Flask(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()
ADMIN_ID_STR = os.getenv("ADMIN_ID", "").strip()
ADMIN_ID = int(ADMIN_ID_STR) if ADMIN_ID_STR.isdigit() else 0
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_TEXT_MODEL = os.getenv("GEMINI_TEXT_MODEL", "gemini-3.5-flash-lite").strip()
PORT = int(os.getenv("PORT", "10000"))
CHANNEL_FOOTER = "Kanal: @bbloomberg_uz"
DB_PATH = os.getenv("SEEN_DB_PATH", "/tmp/seen_news.db")

# Limit va tezlik sozlamalari (API limitni tejash uchun)
POLL_INTERVAL_SECONDS = int(os.getenv("POLL_INTERVAL_SECONDS", "300"))
MAX_GEMINI_POSTS_PER_HOUR = int(os.getenv("MAX_GEMINI_POSTS_PER_HOUR", "4"))
MAX_GEMINI_POSTS_PER_DAY = int(os.getenv("MAX_GEMINI_POSTS_PER_DAY", "25"))
MIN_ITEM_CHARS = 45

# Toshkent vaqti (UTC+5)
TASHKENT_TZ = datetime.timezone(datetime.timedelta(hours=5))

BTN_CHANNEL_POST = "📢 Kanalga yozish"
BTN_CANCEL = "❌ Bekor qilish"

USER_STATE = {}
DRAFT_POSTS = {}
STATE_LOCK = threading.Lock()
DB_LOCK = threading.Lock()
WORKER_LOCK = threading.Lock()

genai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

SKIP_PHRASES = [
    "my daughter", "my son", "forever home", "moneyist", "earns $",
    "lives rent-free", "401(k)", "retirement", "retired", "dear ",
    "vacation", "recipe", "diet", "exercise", "airfare", "horoscope",
    "wedding", "divorce", "celebrity", "movie", "netflix", "gift guide",
    "best credit cards", "best mattresses", "coupon", "promo code",
    "sponsored", "paid partnership", "advertorial", "press release",
    "subscribe", "newsletter", "podcast", "watch:", "video:",
    "memecoin", "meme coin", "shiba", "dogecoin", "pepe", "airdrop",
    "nft", "rug pull", "giveaway",
]

BLOCKED_REGEX = re.compile(
    r"\b("
    r"top \d+|best \d+|\d+ reasons why|\d+ things to know|what to know|"
    r"could surge|could plunge|here'?s why|should you buy|is it too late|"
    r"live updates|market wrap|morning brief|evening brief"
    r")\b",
    re.IGNORECASE,
)

BLOCKED_TITLE_PREFIXES = [
    "jobless claims fall to lowest level since mid-may",
    "bitcoin s government adoption came with a hefty price",
    "bitcoin’s government adoption came with a hefty price",
    "us crypto regulation the year in review",
    "eu s mica crypto register shows cracks",
    "lido operator launchnodes to exit ethereum validators",
    "don t worry too much about a broad stock market",
    "don’t worry too much about a broad stock-market",
]

FINANCE_REQUIRED_KEYWORDS = [
    "fed", "fomc", "powell", "interest rate", "rate cut", "rate hike",
    "inflation", "cpi", "ppi", "gdp", "treasury", "yield", "bond",
    "sec", "cftc", "antitrust", "regulation", "tariff", "sanction",
    "earnings", "revenue", "guidance", "ipo", "merger", "acquisition", "m&a",
    "buyback", "dividend", "layoffs", "bankruptcy",
    "s&p 500", "nasdaq", "dow", "wall street", "etf", "inflow", "outflow",
    "oil", "brent", "wti", "opec", "gold", "silver", "copper", "natural gas",
    "bitcoin", "btc", "ethereum", "eth", "crypto", "stablecoin",
    "nvidia", "nvda", "apple", "aapl", "microsoft", "msft", "tesla", "tsla",
    "amazon", "amzn", "meta", "google", "googl", "amd", "tsmc", "intel",
    "central bank", "ecb", "boj", "pboc", "imf", "world bank",
]


def is_active_posting_time() -> bool:
    """Toshkent vaqti bilan 00:00 dan 09:00 gacha True qaytaradi."""
    now_uz = datetime.datetime.now(TASHKENT_TZ)
    return 0 <= now_uz.hour < 9


def _init_db():
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH)
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS seen_news (news_key TEXT PRIMARY KEY, created_at TEXT)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS gemini_usage (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT)"
            )
            conn.commit()
        finally:
            conn.close()


def _can_call_gemini() -> bool:
    now = datetime.datetime.now(datetime.timezone.utc)
    one_hour_ago = (now - datetime.timedelta(hours=1)).isoformat()
    one_day_ago = (now - datetime.timedelta(days=1)).isoformat()
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH)
        try:
            cur_h = conn.execute(
                "SELECT COUNT(*) FROM gemini_usage WHERE created_at >= ?", (one_hour_ago,)
            )
            hour_count = cur_h.fetchone()[0]
            cur_d = conn.execute(
                "SELECT COUNT(*) FROM gemini_usage WHERE created_at >= ?", (one_day_ago,)
            )
            day_count = cur_d.fetchone()[0]
            return hour_count < MAX_GEMINI_POSTS_PER_HOUR and day_count < MAX_GEMINI_POSTS_PER_DAY
        finally:
            conn.close()


def _record_gemini_usage():
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH)
        try:
            conn.execute("INSERT INTO gemini_usage (created_at) VALUES (?)", (now,))
            conn.execute(
                "DELETE FROM gemini_usage WHERE created_at < ?",
                ((datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=3)).isoformat(),),
            )
            conn.commit()
        finally:
            conn.close()


def _is_seen(key: str) -> bool:
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH)
        try:
            cur = conn.execute("SELECT 1 FROM seen_news WHERE news_key = ?", (key,))
            return cur.fetchone() is not None
        finally:
            conn.close()


def _mark_seen(keys):
    if not keys:
        return
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH)
        try:
            conn.executemany(
                "INSERT OR IGNORE INTO seen_news (news_key, created_at) VALUES (?, ?)",
                [(k, now) for k in keys],
            )
            conn.execute(
                """
                DELETE FROM seen_news
                WHERE news_key NOT IN (
                    SELECT news_key FROM seen_news ORDER BY rowid DESC LIMIT 2000
                )
                """
            )
            conn.commit()
        finally:
            conn.close()


def _build_admin_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [[KeyboardButton(BTN_CHANNEL_POST)]],
        resize_keyboard=True,
    )


def _build_cancel_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [[KeyboardButton(BTN_CANCEL)]],
        resize_keyboard=True,
    )


def _run_async(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _send_channel_text_async(text, reply_markup=None):
    if not BOT_TOKEN or not CHANNEL_ID:
        raise RuntimeError("BOT_TOKEN yoki CHANNEL_ID sozlanmagan.")
    bot = Bot(token=BOT_TOKEN)
    async with bot:
        await bot.send_message(
            chat_id=CHANNEL_ID,
            text=text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
            reply_markup=reply_markup,
        )


async def _send_private_text_async(chat_id, text, reply_markup=None):
    if not BOT_TOKEN:
        return
    bot = Bot(token=BOT_TOKEN)
    async with bot:
        await bot.send_message(
            chat_id=chat_id,
            text=text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
            reply_markup=reply_markup,
        )


async def _answer_callback_async(callback_query_id, text=None, show_alert=False):
    if not BOT_TOKEN or not callback_query_id:
        return
    bot = Bot(token=BOT_TOKEN)
    async with bot:
        await bot.answer_callback_query(
            callback_query_id=callback_query_id,
            text=text,
            show_alert=show_alert,
        )


@app.route("/", methods=["GET", "POST"])
@app.route("/webhook", methods=["GET", "POST"])
def webhook():
    if request.method == "POST":
        data = request.get_json(silent=True) or {}

        if "callback_query" in data:
            cq = data["callback_query"]
            cq_id = cq.get("id")
            from_id = cq.get("from", {}).get("id")
            chat_id = cq.get("message", {}).get("chat", {}).get("id")
            cb_data = (cq.get("data") or "").strip()
            is_admin = bool(ADMIN_ID and from_id == ADMIN_ID)

            try:
                if not is_admin:
                    _run_async(_answer_callback_async(cq_id, "Ruxsat yo‘q", show_alert=True))
                    return "ok", 200

                if cb_data == "confirm_post" and chat_id:
                    with STATE_LOCK:
                        draft = DRAFT_POSTS.pop(chat_id, None)
                        USER_STATE.pop(chat_id, None)
                    if not draft:
                        _run_async(_answer_callback_async(cq_id, "Qoralama topilmadi"))
                        return "ok", 200
                    forward_text = (
                        f"<b>Admin xabari:</b>\n\n{html.escape(draft)}\n\n{CHANNEL_FOOTER}"
                    )
                    _run_async(_send_channel_text_async(forward_text))
                    _run_async(_answer_callback_async(cq_id, "Kanalga yuborildi!"))
                    _run_async(
                        _send_private_text_async(
                            chat_id,
                            "Xabar kanalga muvaffaqiyatli yuborildi.",
                            reply_markup=_build_admin_keyboard(),
                        )
                    )
                elif cb_data == "cancel_post" and chat_id:
                    with STATE_LOCK:
                        DRAFT_POSTS.pop(chat_id, None)
                        USER_STATE.pop(chat_id, None)
                    _run_async(_answer_callback_async(cq_id, "Bekor qilindi"))
                    _run_async(
                        _send_private_text_async(
                            chat_id,
                            "Yuborish bekor qilindi.",
                            reply_markup=_build_admin_keyboard(),
                        )
                    )
                else:
                    _run_async(_answer_callback_async(cq_id))
            except Exception as exc:
                logger.error("Callback javob xatosi: %s", exc)
            return "ok", 200

        if "message" in data:
            msg = data["message"]
            chat_id = msg.get("chat", {}).get("id")
            from_id = msg.get("from", {}).get("id", chat_id)
            text = (msg.get("text") or "").strip()

            if not chat_id:
                return "ok", 200

            is_admin = bool(ADMIN_ID and from_id == ADMIN_ID)
            if not is_admin:
                return "ok", 200

            try:
                if text == "/start":
                    with STATE_LOCK:
                        USER_STATE.pop(chat_id, None)
                        DRAFT_POSTS.pop(chat_id, None)
                    _run_async(
                        _send_private_text_async(
                            chat_id,
                            "Menyu yangilanmoqda...",
                            reply_markup=ReplyKeyboardRemove(),
                        )
                    )
                    _run_async(
                        _send_private_text_async(
                            chat_id,
                            "Salom! Bot avtomatik rejimda faqat <b>00:00 — 09:00</b> oralig‘ida kuchli filtrlangan yangilik yuboradi.",
                            reply_markup=_build_admin_keyboard(),
                        )
                    )
                    return "ok", 200

                if text == BTN_CANCEL:
                    with STATE_LOCK:
                        USER_STATE.pop(chat_id, None)
                        DRAFT_POSTS.pop(chat_id, None)
                    _run_async(
                        _send_private_text_async(
                            chat_id,
                            "Amal bekor qilindi.",
                            reply_markup=_build_admin_keyboard(),
                        )
                    )
                    return "ok", 200

                if text == BTN_CHANNEL_POST:
                    with STATE_LOCK:
                        USER_STATE[chat_id] = "WAITING_POST_TEXT"
                    _run_async(
                        _send_private_text_async(
                            chat_id,
                            "📢 Kanalga yuboriladigan xabar matnini yozing.\nBekor qilish uchun <b>❌ Bekor qilish</b> bosing.",
                            reply_markup=_build_cancel_keyboard(),
                        )
                    )
                    return "ok", 200

                with STATE_LOCK:
                    state = USER_STATE.get(chat_id)
                if state == "WAITING_POST_TEXT" and text:
                    with STATE_LOCK:
                        USER_STATE.pop(chat_id, None)
                        DRAFT_POSTS[chat_id] = text
                    confirm_kb = InlineKeyboardMarkup([
                        [
                            InlineKeyboardButton("✅ Kanalga yuborish", callback_data="confirm_post"),
                            InlineKeyboardButton("❌ Bekor qilish", callback_data="cancel_post"),
                        ]
                    ])
                    preview = f"<b>Tasdiqlang — kanalga yuborilsinmi?</b>\n\n{html.escape(text)}"
                    _run_async(_send_private_text_async(chat_id, preview, reply_markup=confirm_kb))
                    return "ok", 200

            except Exception as exc:
                logger.error("Message handler xatosi: %s", exc)

    return "Bot is running", 200


def _clean_html(raw_text):
    if not raw_text:
        return ""
    text = html.unescape(raw_text)
    text = re.sub(r"<[^>]+>", " ", text)
    return " ".join(text.split())


def _news_keys(title: str, link: str = ""):
    words = re.findall(r"[a-z0-9]+", (title or "").lower())
    prefix = " ".join(words[:6])
    full = " ".join(words)
    keys = [
        hashlib.sha1(full.encode("utf-8")).hexdigest(),
        hashlib.sha1(prefix.encode("utf-8")).hexdigest(),
    ]
    if link:
        keys.append(hashlib.sha1(link.strip().lower().encode("utf-8")).hexdigest())
    return keys


def _is_quality_news(title: str, desc: str) -> bool:
    norm_title = " ".join(re.findall(r"[a-z0-9]+", (title or "").lower()))
    if len(norm_title) < MIN_ITEM_CHARS:
        return False
    if any(norm_title.startswith(p) for p in BLOCKED_TITLE_PREFIXES):
        return False

    combined = f"{title} {desc}".lower()
    if any(p in combined for p in SKIP_PHRASES):
        return False
    if BLOCKED_REGEX.search(title):
        return False

    return any(kw in combined for kw in FINANCE_REQUIRED_KEYWORDS)


def _fetch_xml(url, timeout=15):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
            "Accept": "application/atom+xml,application/xml,text/xml,*/*",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.read()


def extract_source_name(url):
    u = url.lower()
    if "cnbc" in u:
        return "CNBC"
    if "marketwatch" in u:
        return "MarketWatch"
    if "cointelegraph" in u:
        return "CoinTelegraph"
    if "wsj" in u or "dowjones" in u:
        return "Wall Street Journal"
    if "yahoo" in u:
        return "Yahoo Finance"
    return "Moliyaviy yangiliklar"


def classify_topic(text):
    t = text.lower()
    if any(w in t for w in ["nvidia", "nvda", "ai ", "chip", "apple", "microsoft", "tesla", "earnings"]):
        return "Aksiya / Texnologiya"
    if any(w in t for w in ["etf", "blackrock", "vanguard", "inflow", "outflow"]):
        return "ETF"
    if any(w in t for w in ["bitcoin", "btc", "crypto", "ethereum", "eth", "solana"]):
        return "Kripto"
    if any(w in t for w in ["war", "sanction", "tariff", "oil", "iran", "china", "russia", "geopolit"]):
        return "Geosiyosat"
    if any(w in t for w in ["fed", "rate", "inflation", "powell", "cpi", "gdp", "treasury"]):
        return "Makroiqtisodiyot"
    return "Bozor"


def explain_news_with_gemini(title, desc, topic):
    fallback = {
        "title_uz": title,
        "summary": desc[:260] if desc else "Tafsilotlar manbada keltirilgan.",
        "ai_note": "Bozor ishtirokchilari ushbu xabarning narxlar, foyda kutilmalari va risklarga ta'sirini baholamoqda.",
    }
    if not genai_client or not _can_call_gemini():
        logger.info("Gemini chaqirilmadi (client yo'q yoki soatlik/kunlik limit to'lgan).")
        return None

    prompt = (
        "Sen moliyaviy muharrirsan. Quyidagi inglizcha xabarni o'zbek tilida (lotin alifbosida) "
        "to'liq va tabiiy tarjima qil hamda investorlar uchun qisqa, amaliy izoh yoz. "
        "Agar xabar ahamiyatsiz yoki reklama bo'lsa, SKIP deb yoz.\n"
        f"Kategoriya: {topic}\n"
        f"Sarlavha: {title}\n"
        f"Matn: {desc}\n\n"
        "FAQAT 3 qator qaytar:\n"
        "SARLAVHA: ...\n"
        "MAZMUNI: ...\n"
        "IZOH: ..."
    )
    try:
        _record_gemini_usage()
        resp = genai_client.models.generate_content(
            model=GEMINI_TEXT_MODEL,
            contents=prompt,
        )
        raw = (resp.text or "").strip()
        if raw.upper().startswith("SKIP"):
            return None

        out = {"title_uz": "", "summary": "", "ai_note": ""}
        for line in raw.splitlines():
            clean_line = line.strip().lstrip("-*• ").strip()
            up = clean_line.upper()
            if up.startswith(("SARLAVHA:", "TITLE:")):
                out["title_uz"] = clean_line.split(":", 1)[1].strip()
            elif up.startswith(("MAZMUH:", "MAZMUNI:", "QISQACHA:")):
                out["summary"] = clean_line.split(":", 1)[1].strip()
            elif up.startswith(("IZOH:", "TAHLIL:", "AI IZOH:")):
                out["ai_note"] = clean_line.split(":", 1)[1].strip()

        if out["title_uz"] and out["summary"]:
            out["ai_note"] = out["ai_note"] or fallback["ai_note"]
            return out
    except Exception as exc:
        logger.error("Gemini matn xatosi (%s): %s", GEMINI_TEXT_MODEL, exc)
    return None


def fetch_and_post_single_news():
    if not WORKER_LOCK.acquire(blocking=False):
        return
    try:
        if not _can_call_gemini():
            logger.info("Gemini soatlik/kunlik limiti yetdi, navbatdagi oynada davom etadi.")
            return

        rss_urls = [
            "https://feeds.finance.yahoo.com/rss/2.0/headline?s=^GSPC,^IXIC,BTC-USD&region=US&lang=en-US",
            "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrll0133&id=10000664",
            "https://feeds.content.dowjones.io/public/rss/mw_marketpulse",
            "https://www.marketwatch.com/rss/topstories",
            "https://cointelegraph.com/rss",
        ]

        found_item = None
        for url in rss_urls:
            try:
                xml_data = _fetch_xml(url)
                root = ET.fromstring(xml_data)
                for item in root.findall(".//channel/item"):
                    t_el = item.find("title")
                    d_el = item.find("description")
                    l_el = item.find("link")
                    if t_el is None or not t_el.text:
                        continue
                    title = t_el.text.strip()
                    link = (l_el.text or "").strip() if l_el is not None else ""
                    desc = _clean_html(d_el.text) if d_el is not None else ""

                    if not _is_quality_news(title, desc):
                        continue

                    keys = _news_keys(title, link)
                    if any(_is_seen(k) for k in keys):
                        continue

                    found_item = {
                        "keys": keys,
                        "title": title,
                        "desc": desc[:600],
                        "topic": classify_topic(title + " " + desc),
                        "source": extract_source_name(url),
                    }
                    break
            except Exception as exc:
                logger.error("RSS xatosi (%s): %s", url, exc)
            if found_item:
                break

        if not found_item:
            return

        item = found_item
        _mark_seen(item["keys"])
        analysis = explain_news_with_gemini(item["title"], item["desc"], item["topic"])
        if not analysis:
            return

        lines = [
            f"<b>EN: {html.escape(item['title'])}</b>\n",
            f"<b>UZ: {html.escape(analysis['title_uz'])}</b>\n",
            f"<b>[{html.escape(item['topic'])}] Qisqacha:</b> {html.escape(analysis['summary'])}",
            f"<b>Izoh:</b> {html.escape(analysis['ai_note'])}",
            f"\n<i>Manba: {html.escape(item['source'])}</i>\n",
            f"<b>{CHANNEL_FOOTER}</b>",
        ]
        formatted_message = "\n".join(lines).strip()[:4090]
        _run_async(_send_channel_text_async(formatted_message))
    finally:
        WORKER_LOCK.release()


def continuous_news_worker():
    while True:
        try:
            if BOT_TOKEN and CHANNEL_ID:
                if is_active_posting_time():
                    fetch_and_post_single_news()
                else:
                    logger.info("Faol vaqt emas (faqat 00:00-09:00 oralig'ida ishlaydi). Kutilmoqda...")
        except Exception as exc:
            logger.error("Worker xatosi: %s", exc)
        time.sleep(POLL_INTERVAL_SECONDS)


_init_db()

if __name__ == "__main__":
    logger.info("Bot v9 ishga tushmoqda, PORT=%s, ADMIN_ID=%s", PORT, ADMIN_ID)
    threading.Thread(target=continuous_news_worker, daemon=True).start()
    app.run(host="0.0.0.0", port=PORT)
