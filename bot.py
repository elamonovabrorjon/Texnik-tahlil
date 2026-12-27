import os
import io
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
import pytz
import yfinance as yf
from flask import Flask, request
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from google import genai
from google.genai import types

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
GEMINI_IMAGE_MODEL = os.getenv("GEMINI_IMAGE_MODEL", "gemini-3.5-flash-lite").strip()
ENABLE_IMAGE_GEN = os.getenv("ENABLE_IMAGE_GEN", "false").strip().lower() in ("1", "true", "yes")
POLL_INTERVAL_SEC = int(os.getenv("POLL_INTERVAL_SEC", "1800"))
PORT = int(os.getenv("PORT", "10000"))
CHANNEL_FOOTER = "Kanal: @bbloomberg_uz"
TZ = pytz.timezone("Asia/Tashkent")
DB_PATH = os.getenv("SEEN_DB_PATH", "/tmp/seen_news.db")

USER_STATE = {}
STATE_LOCK = threading.Lock()
DB_LOCK = threading.Lock()

genai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

SKIP_PHRASES = [
    "my daughter", "my son", "forever home", "moneyist", "earns $",
    "lives rent-free", "401(k)", "retirement", "retired", "dear ",
    "vacation", "recipe", "diet", "exercise", "airfare",
]

# Qayta-qayta chiqib jonga tekkan sarlavhalar (restart bo'lsa ham bloklanadi)
BLOCKED_TITLE_PREFIXES = [
    "jobless claims fall to lowest level since mid-may",
    "bitcoin s government adoption came with a hefty price",
    "bitcoin’s government adoption came with a hefty price",
    "us crypto regulation the year in review",
    "eu s mica crypto register shows cracks",
]


def _init_db():
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH)
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS seen_news (news_key TEXT PRIMARY KEY, created_at TEXT)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)"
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
                    SELECT news_key FROM seen_news ORDER BY rowid DESC LIMIT 800
                )
                """
            )
            conn.commit()
        finally:
            conn.close()


def _get_meta(key: str) -> str:
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH)
        try:
            cur = conn.execute("SELECT v FROM meta WHERE k = ?", (key,))
            row = cur.fetchone()
            return row[0] if row else ""
        finally:
            conn.close()


def _set_meta(key: str, val: str):
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH)
        try:
            conn.execute(
                "INSERT OR REPLACE INTO meta (k, v) VALUES (?, ?)",
                (key, val),
            )
            conn.commit()
        finally:
            conn.close()


def _run_async(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _send_channel_text_async(text, reply_markup=None):
    if not BOT_TOKEN or not CHANNEL_ID:
        return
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


async def _answer_callback_async(callback_query_id, text=None):
    if not BOT_TOKEN:
        return
    bot = Bot(token=BOT_TOKEN)
    async with bot:
        await bot.answer_callback_query(callback_query_id=callback_query_id, text=text)


async def _send_photo_async(photo_buf, caption):
    if not BOT_TOKEN or not CHANNEL_ID:
        return
    bot = Bot(token=BOT_TOKEN)
    async with bot:
        await bot.send_photo(
            chat_id=CHANNEL_ID,
            photo=photo_buf,
            caption=caption,
            parse_mode=ParseMode.HTML,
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
            cb_data = cq.get("data")

            try:
                _run_async(_answer_callback_async(cq_id))
            except Exception as exc:
                logger.error("Callback javob xatosi: %s", exc)

            if from_id == ADMIN_ID and cb_data == "admin_post" and chat_id:
                with STATE_LOCK:
                    USER_STATE[chat_id] = "WAITING_POST_TEXT"
                try:
                    _run_async(
                        _send_private_text_async(
                            chat_id,
                            "Kanalga yuboriladigan xabar matnini yozing.",
                        )
                    )
                except Exception as exc:
                    logger.error("Admin so'rov xatosi: %s", exc)
            return "ok", 200

        if "message" in data:
            msg = data["message"]
            chat_id = msg.get("chat", {}).get("id")
            from_id = msg.get("from", {}).get("id", chat_id)
            text = (msg.get("text") or "").strip()

            if not chat_id:
                return "ok", 200

            if text == "/start":
                with STATE_LOCK:
                    USER_STATE.pop(chat_id, None)
                if ADMIN_ID and from_id == ADMIN_ID:
                    keyboard = [
                        [
                            InlineKeyboardButton(
                                "Kanalga xabar yuborish",
                                callback_data="admin_post",
                            )
                        ]
                    ]
                    reply_markup = InlineKeyboardMarkup(keyboard)
                    greeting = "Salom, Admin! Bloomberg tahlil boti tayyor."
                else:
                    reply_markup = None
                    greeting = "Salom! Bloomberg tahlil boti ishga tushdi."

                try:
                    _run_async(
                        _send_private_text_async(chat_id, greeting, reply_markup=reply_markup)
                    )
                except Exception as exc:
                    logger.error("Start xabari xatosi: %s", exc)

            elif ADMIN_ID and from_id == ADMIN_ID:
                with STATE_LOCK:
                    state = USER_STATE.pop(chat_id, None)

                if state == "WAITING_POST_TEXT" and text:
                    forward_text = (
                        f"<b>Admin xabari:</b>\n\n{html.escape(text)}\n\n{CHANNEL_FOOTER}"
                    )
                    try:
                        _run_async(_send_channel_text_async(forward_text))
                        _run_async(
                            _send_private_text_async(
                                chat_id, "Xabar kanalga muvaffaqiyatli yuborildi."
                            )
                        )
                    except Exception as exc:
                        logger.error("Admin post yuborish xatosi: %s", exc)

    return "Bot is running", 200


def _clean_html(raw_text):
    if not raw_text:
        return ""
    text = html.unescape(raw_text)
    text = re.sub(r"<[^>]+>", " ", text)
    return " ".join(text.split())


def _news_keys(title: str):
    words = re.findall(r"[a-z0-9]+", (title or "").lower())
    prefix = " ".join(words[:7])
    full = " ".join(words)
    return (
        hashlib.sha1(full.encode("utf-8")).hexdigest(),
        hashlib.sha1(prefix.encode("utf-8")).hexdigest(),
    )


def _is_blocked_title(title: str) -> bool:
    norm = " ".join(re.findall(r"[a-z0-9]+", (title or "").lower()))
    return any(norm.startswith(p) for p in BLOCKED_TITLE_PREFIXES)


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
    return "Moliyaviy yangiliklar"


def classify_topic(text):
    t = text.lower()
    if any(w in t for w in ["nvidia", "nvda", "ai ", "chip", "apple", "microsoft", "tesla"]):
        return "Aksiya / Texnologiya"
    if any(w in t for w in ["etf", "blackrock", "vanguard", "inflow", "outflow"]):
        return "ETF"
    if any(w in t for w in ["bitcoin", "btc", "crypto", "ethereum", "eth", "mica", "solana"]):
        return "Kripto"
    if any(w in t for w in ["war", "sanction", "oil", "iran", "china", "russia", "geopolit"]):
        return "Geosiyosat"
    if any(w in t for w in ["fed", "rate", "inflation", "powell", "cpi", "gdp"]):
        return "Makroiqtisodiyot"
    return "Bozor"


def explain_news_with_gemini(title, desc, topic):
    fallback = {
        "summary": desc[:240] if desc else "Tafsilotlar manbada keltirilgan.",
        "purpose": "Investorlar uchun bozor kayfiyati va risklarni baholash.",
        "ai_note": "Gemini javobi vaqtincha olinmadi; manba matni ko'rsatildi.",
    }
    if not genai_client:
        return fallback

    prompt = (
        "Quyidagi moliyaviy yangilikni o'zbek tilida (lotin) tushuntir.\n"
        f"Sarlavha: {title}\nMatn: {desc}\nKategoriya: {topic}\n\n"
        "FAQAT 3 qator:\n"
        "MAZMUH: ...\n"
        "MAQSAD: ...\n"
        "TAHLIL: ..."
    )
    try:
        resp = genai_client.models.generate_content(
            model=GEMINI_TEXT_MODEL,
            contents=prompt,
        )
        raw = (resp.text or "").strip()
        out = {"summary": "", "purpose": "", "ai_note": ""}
        for line in raw.splitlines():
            up = line.upper().strip()
            if up.startswith(("MAZMUH:", "MAZMUNI:")):
                out["summary"] = line.split(":", 1)[1].strip()
            elif up.startswith(("MAQSAD:", "MAQSADI:")):
                out["purpose"] = line.split(":", 1)[1].strip()
            elif up.startswith(("TAHLIL:", "AI IZOH:")):
                out["ai_note"] = line.split(":", 1)[1].strip()
        if out["summary"]:
            out["purpose"] = out["purpose"] or fallback["purpose"]
            out["ai_note"] = out["ai_note"] or "Bozor reaksiyasi kuzatilmoqda."
            return out
    except Exception as exc:
        logger.error("Gemini matn xatosi (%s): %s", GEMINI_TEXT_MODEL, exc)
    return fallback


def generate_gemini_news_image(title, topic):
    if not ENABLE_IMAGE_GEN or not genai_client:
        return None
    prompt = (
        f"Editorial documentary photo for financial news: {title} ({topic}). "
        "No charts, no tickers, no text overlays, no logos."
    )
    try:
        resp = genai_client.models.generate_content(
            model=GEMINI_IMAGE_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(response_modalities=["IMAGE"]),
        )
        for cand in getattr(resp, "candidates", None) or []:
            parts = getattr(getattr(cand, "content", None), "parts", None) or []
            for part in parts:
                inline = getattr(part, "inline_data", None)
                if inline and getattr(inline, "data", None):
                    buf = io.BytesIO(inline.data)
                    buf.seek(0)
                    return buf
    except Exception as exc:
        logger.warning("Rasm o'tkazib yuborildi: %s", exc)
    return None


def get_global_news(limit=3):
    rss_urls = [
        "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrll0133&id=10000664",
        "https://feeds.content.dowjones.io/public/rss/mw_marketpulse",
        "https://www.marketwatch.com/rss/topstories",
        "https://cointelegraph.com/rss",
    ]
    buckets = []
    for url in rss_urls:
        items = []
        try:
            root = ET.fromstring(_fetch_xml(url))
            for item in root.findall(".//channel/item"):
                t_el = item.find("title")
                d_el = item.find("description")
                if t_el is None or not t_el.text:
                    continue
                title = t_el.text.strip()
                if _is_blocked_title(title):
                    continue
                desc = _clean_html(d_el.text) if d_el is not None else ""
                low = (title + " " + desc).lower()
                if any(p in low for p in SKIP_PHRASES):
                    continue
                full_key, prefix_key = _news_keys(title)
                if _is_seen(full_key) or _is_seen(prefix_key):
                    continue
                items.append(
                    {
                        "keys": [full_key, prefix_key],
                        "title": title,
                        "desc": desc[:600],
                        "topic": classify_topic(title + " " + desc),
                        "source": extract_source_name(url),
                    }
                )
        except Exception as exc:
            logger.error("RSS xatosi (%s): %s", url, exc)
        buckets.append(items)

    picked = []
    seen_prefixes = set()
    idx = 0
    while len(picked) < limit and any(idx < len(b) for b in buckets):
        for b in buckets:
            if idx < len(b):
                entry = b[idx]
                prefix_key = entry["keys"][1]
                if prefix_key not in seen_prefixes:
                    seen_prefixes.add(prefix_key)
                    picked.append(entry)
                    if len(picked) >= limit:
                        break
        idx += 1
    return picked


def get_market_movers():
    tickers = ["NVDA", "AAPL", "MSFT", "TSLA", "SPY", "QQQ", "BTC-USD", "ETH-USD"]
    movers = []
    try:
        data = yf.download(tickers, period="2d", group_by="ticker", progress=False, threads=False)
        for t in tickers:
            try:
                df = data[t] if t in data else None
                if df is None or df.empty:
                    continue
                close = df["Close"].dropna()
                if len(close) < 2:
                    continue
                price, prev = float(close.iloc[-1]), float(close.iloc[-2])
                if prev == 0:
                    continue
                chg = ((price - prev) / prev) * 100
                movers.append(
                    {
                        "ticker": t.replace("-USD", ""),
                        "price": round(price, 2),
                        "change": round(chg, 2),
                    }
                )
            except Exception:
                continue
    except Exception as exc:
        logger.error("yfinance xatosi: %s", exc)
    movers.sort(key=lambda x: abs(x["change"]), reverse=True)
    return movers[:6]


def continuous_news_worker():
    while True:
        try:
            if BOT_TOKEN and CHANNEL_ID:
                news = get_global_news(limit=3)
                if not news:
                    logger.info("Yangi (DB'da yo'q) yangilik topilmadi.")
                    time.sleep(POLL_INTERVAL_SEC)
                    continue

                movers = get_market_movers()
                movers_sig = "|".join(f"{m['ticker']}:{m['price']}:{m['change']}" for m in movers)
                last_movers = _get_meta("last_movers_sig")
                include_movers = bool(movers and movers_sig != last_movers)

                now_str = datetime.datetime.now(TZ).strftime("%d.%m.%Y %H:%M")
                lines = ["<b>GLOBAL MOLIYAVIY DAYJEST v3.2</b>", f"<i>{now_str} (Toshkent)</i>", ""]

                if include_movers:
                    lines.append("<b>Bozor harakati:</b>")
                    for m in movers:
                        icon = "🟢" if m["change"] >= 0 else "🔴"
                        lines.append(f"{icon} <b>{m['ticker']}</b>: ${m['price']} ({m['change']:+}%)")
                    lines.append("")

                analyzed = []
                lines.append("<b>Asosiy voqealar:</b>")
                for n in news:
                    header = " ".join(n["title"].split()[:8])
                    analysis = explain_news_with_gemini(n["title"], n["desc"], n["topic"])
                    analyzed.append((n, analysis))
                    lines.append(f"• <i>{html.escape(header)}</i>")
                    lines.append(f"  <b>[{html.escape(n['topic'])}] MAZMUH:</b> {html.escape(analysis['summary'])}")
                    lines.append(f"  <b>MAQSAD:</b> {html.escape(analysis['purpose'])}")
                    lines.append(f"  <b>TAHLIL:</b> {html.escape(analysis['ai_note'])}")
                    lines.append(f"  <i>Manba: {html.escape(n['source'])}</i>\n")

                lines.append(f"<b>{CHANNEL_FOOTER}</b>")
                message = "\n".join(lines).strip()[:4090]

                lead, lead_analysis = analyzed[0]
                img_buf = generate_gemini_news_image(lead["title"], lead["topic"])
                if img_buf:
                    try:
                        caption = (
                            f"<b>{html.escape(lead['title'][:180])}</b>\n"
                            f"<b>MAZMUH:</b> {html.escape(lead_analysis['summary'][:320])}\n"
                            f"<i>Manba: {html.escape(lead['source'])}</i>\n"
                            f"<b>{CHANNEL_FOOTER}</b>"
                        )[:1020]
                        _run_async(_send_photo_async(img_buf, caption))
                        time.sleep(2)
                    except Exception as exc:
                        logger.error("Rasm yuborish xatosi: %s", exc)

                _run_async(_send_channel_text_async(message))
                keys_to_save = []
                for n in news:
                    keys_to_save.extend(n["keys"])
                _mark_seen(keys_to_save)
                if include_movers:
                    _set_meta("last_movers_sig", movers_sig)
        except Exception as exc:
            logger.error("Worker xatosi: %s", exc)
        time.sleep(POLL_INTERVAL_SEC)


_init_db()

if __name__ == "__main__":
    logger.info(
        "Bot v3.2 ishga tushmoqda, PORT=%s, INTERVAL=%ss, TEXT_MODEL=%s, IMAGE_GEN=%s",
        PORT,
        POLL_INTERVAL_SEC,
        GEMINI_TEXT_MODEL,
        ENABLE_IMAGE_GEN,
    )
    threading.Thread(target=continuous_news_worker, daemon=True).start()
    app.run(host="0.0.0.0", port=PORT)
