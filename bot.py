import os
import io
import re
import time
import html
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
GEMINI_TEXT_MODEL = os.getenv("GEMINI_TEXT_MODEL", "gemini-2.5-flash").strip()
GEMINI_IMAGE_MODEL = os.getenv("GEMINI_IMAGE_MODEL", "gemini-2.5-flash-image").strip()
PORT = int(os.getenv("PORT", "10000"))
CHANNEL_FOOTER = "Kanal: @bbloomberg_uz"
TZ = pytz.timezone("Asia/Tashkent")

# Har bir yangilikni alohida eslab qolish (takrorlanmasligi uchun)
SEEN_NEWS_KEYS = []
MAX_SEEN_NEWS = 300
LAST_MOVERS_SIG = ""
USER_STATE = {}
STATE_LOCK = threading.Lock()
DATA_LOCK = threading.Lock()

genai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None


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

        # Inline tugma bosilganda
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

        # Oddiy xabarlar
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
                    state = USER_STATE.get(chat_id)
                    if state == "WAITING_POST_TEXT":
                        USER_STATE.pop(chat_id, None)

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


def _normalize_title(title):
    t = re.sub(r"[^a-z0-9\s]", " ", (title or "").lower())
    return " ".join(t.split())


def _fetch_xml(url, headers=None, timeout=15):
    req_headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
        "Accept": "application/atom+xml,application/xml,text/xml,*/*",
    }
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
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
    if "bloomberg" in u:
        return "Bloomberg"
    if "investing" in u:
        return "Investing.com"
    return "Moliyaviy yangiliklar"


def _has_word(text, word):
    return re.search(rf"\b{re.escape(word)}\b", text) is not None


def classify_topic(text):
    t = text.lower()
    if any(
        _has_word(t, w)
        for w in ["nvidia", "nvda", "ai", "chip", "semiconductor", "apple", "microsoft", "tesla"]
    ):
        return "Aksiya / Texnologiya"
    if any(_has_word(t, w) for w in ["etf", "fund", "blackrock", "vanguard", "inflow", "outflow"]):
        return "ETF"
    if any(_has_word(t, w) for w in ["bitcoin", "btc", "crypto", "ethereum", "eth", "solana"]):
        return "Kripto"
    if any(
        _has_word(t, w)
        for w in ["war", "sanction", "oil", "iran", "china", "russia", "geopolit", "ceasefire"]
    ):
        return "Geosiyosat"
    if any(_has_word(t, w) for w in ["fed", "rate", "inflation", "powell", "cpi", "ppi", "gdp"]):
        return "Makroiqtisodiyot"
    return "Bozor"


def generate_ai_note(text, context="news"):
    return "Bozor dinamikasiga ta'siri monitoring qilinmoqda."


def generate_news_purpose(text):
    return "Global bozordagi muhim o'zgarishlar va investorlar e'tibor qaratishi kerak bo'lgan nuqtalar."


def explain_news_with_gemini(title, desc, topic):
    fallback_summary = desc[:260] if desc else "Tafsilotlar manbada keltirilgan."
    if not genai_client:
        return {
            "summary": fallback_summary,
            "purpose": generate_news_purpose(title),
            "ai_note": generate_ai_note(title, context="news"),
        }

    prompt = (
        "Quyidagi moliyaviy yangilikni o'zbek tilida (lotin yozuvida) oddiy va tushunarli qilib tushuntirib ber.\n"
        f"Sarlavha: {title}\nQisqa matn: {desc}\nKategoriya: {topic}\n\n"
        "Javobni FAQAT quyidagi 3 qator formatda qaytar:\n"
        "MAZMUH: [Yangilik aynan nima haqida? 2-3 gap]\n"
        "MAQSAD: [Investor uchun nima uchun muhim? 1 gap]\n"
        "TAHLIL: [Bozorga ta'siri qanday? 1-2 gap]"
    )

    try:
        resp = genai_client.models.generate_content(
            model=GEMINI_TEXT_MODEL,
            contents=prompt,
        )
        raw = (resp.text or "").strip()
        summary, purpose, ai_note = "", "", ""
        for line in raw.splitlines():
            clean = line.strip()
            upper = clean.upper()
            if upper.startswith("MAZMUH:") or upper.startswith("MAZMUNI:"):
                summary = clean.split(":", 1)[1].strip()
            elif upper.startswith("MAQSAD:") or upper.startswith("MAQSADI:"):
                purpose = clean.split(":", 1)[1].strip()
            elif upper.startswith("TAHLIL:") or upper.startswith("AI IZOH:"):
                ai_note = clean.split(":", 1)[1].strip()

        if summary:
            return {
                "summary": summary,
                "purpose": purpose or generate_news_purpose(title),
                "ai_note": ai_note or generate_ai_note(title, context="news"),
            }
    except Exception as exc:
        logger.error("Gemini matn tahlili xatosi: %s", exc)

    return {
        "summary": fallback_summary,
        "purpose": generate_news_purpose(title),
        "ai_note": generate_ai_note(title, context="news"),
    }


def generate_gemini_news_image(title, topic):
    if not genai_client:
        return None
    prompt = (
        f"Editorial documentary photograph for a financial news story about: {title}. "
        f"Category: {topic}. Realistic lighting, authentic real-world scene. "
        "NO charts, NO graphs, NO tickers, NO text overlays, NO logos."
    )
    try:
        resp = genai_client.models.generate_content(
            model=GEMINI_IMAGE_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(response_modalities=["IMAGE"]),
        )
        candidates = getattr(resp, "candidates", None) or []
        for cand in candidates:
            parts = getattr(getattr(cand, "content", None), "parts", None) or []
            for part in parts:
                inline = getattr(part, "inline_data", None)
                if inline and getattr(inline, "data", None):
                    buf = io.BytesIO(inline.data)
                    buf.seek(0)
                    return buf
    except Exception as exc:
        logger.warning("Rasm yaratish o'tkazib yuborildi: %s", exc)
    return None


def get_global_news(limit=3):
    rss_urls = [
        "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrll0133&id=10000664",
        "https://cointelegraph.com/rss",
        "https://feeds.content.dowjones.io/public/rss/mw_marketpulse",
        "https://www.marketwatch.com/rss/topstories",
    ]
    skip_words = [
        "my daughter", "my son", "forever home", "moneyist", "i'm no warren buffett",
        "retired", "retirement", "live rent-free", "dear ", "flight", "airfare",
        "spring-break", "vacation", "travel", "recipe", "diet", "exercise",
    ]
    fresh_news = []

    with DATA_LOCK:
        seen_set = set(SEEN_NEWS_KEYS)

    for url in rss_urls:
        if len(fresh_news) >= limit:
            break
        try:
            xml_data = _fetch_xml(url)
            root = ET.fromstring(xml_data)
            for item in root.findall(".//channel/item"):
                title_elem = item.find("title")
                desc_elem = item.find("description")
                if title_elem is None or not title_elem.text:
                    continue
                title = title_elem.text.strip()
                norm_key = _normalize_title(title)
                if not norm_key or norm_key in seen_set:
                    continue

                desc = _clean_html(desc_elem.text) if desc_elem is not None else ""
                t_low = (title + " " + desc).lower()
                if any(w in t_low for w in skip_words):
                    continue

                source_name = extract_source_name(url)
                if not any(_normalize_title(n["title"]) == norm_key for n in fresh_news):
                    fresh_news.append(
                        {
                            "key": norm_key,
                            "title": title,
                            "desc": desc[:600],
                            "topic": classify_topic(title + " " + desc),
                            "source": source_name,
                        }
                    )
                if len(fresh_news) >= limit:
                    break
        except Exception as exc:
            logger.error("RSS xatosi (%s): %s", url, exc)

    return fresh_news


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
                label = t.replace("-USD", "")
                movers.append({"ticker": label, "price": round(price, 2), "change": round(chg, 2)})
            except Exception:
                continue
    except Exception as exc:
        logger.error("yfinance xatosi: %s", exc)
    movers.sort(key=lambda x: abs(x["change"]), reverse=True)
    return movers[:6]


def continuous_news_worker():
    global LAST_MOVERS_SIG
    while True:
        try:
            if BOT_TOKEN and CHANNEL_ID:
                news = get_global_news(limit=3)
                if not news:
                    logger.info("Yangi (avval chiqmagan) yangilik topilmadi.")
                    time.sleep(300)
                    continue

                movers = get_market_movers()
                movers_sig = "|".join(f"{m['ticker']}:{m['price']}:{m['change']}" for m in movers)
                include_movers = movers and movers_sig != LAST_MOVERS_SIG

                now_str = datetime.datetime.now(TZ).strftime("%d.%m.%Y %H:%M")
                lines = ["<b>GLOBAL MOLIYAVIY DAYJEST</b>", f"<i>{now_str} (Toshkent)</i>", ""]

                if include_movers:
                    lines.append("<b>Bozor harakati:</b>")
                    for m in movers:
                        icon = "🟢" if m["change"] >= 0 else "🔴"
                        lines.append(f"{icon} <b>{m['ticker']}</b>: ${m['price']} ({m['change']:+}%)")
                    lines.append("")

                analyzed_news = []
                lines.append("<b>Asosiy voqealar:</b>")
                for n in news:
                    title_words = n["title"].split()
                    eng_header = " ".join(title_words[:8]) + ("..." if len(title_words) > 8 else "")
                    analysis = explain_news_with_gemini(n["title"], n.get("desc", ""), n["topic"])
                    analyzed_news.append((n, analysis))
                    lines.append(f"• <i>{html.escape(eng_header)}</i>")
                    lines.append(f"  <b>[{html.escape(n['topic'])}] Mazmuni:</b> {html.escape(analysis['summary'])}")
                    lines.append(f"  <b>Maqsadi:</b> {html.escape(analysis['purpose'])}")
                    lines.append(f"  <b>AI izoh:</b> {html.escape(analysis['ai_note'])}")
                    lines.append(f"  <i>Manba: {html.escape(n['source'])}</i>\n")

                lines.append(f"<b>{CHANNEL_FOOTER}</b>")
                message = "\n".join(lines).strip()[:4090]

                lead, lead_analysis = analyzed_news[0]
                try:
                    img_buf = generate_gemini_news_image(lead["title"], lead["topic"])
                    if img_buf:
                        short_caption = (
                            f"<b>{html.escape(lead['title'][:180])}</b>\n"
                            f"<b>Mazmuni:</b> {html.escape(lead_analysis['summary'][:320])}\n"
                            f"<b>AI izoh:</b> {html.escape(lead_analysis['ai_note'][:220])}\n"
                            f"<i>Manba: {html.escape(lead['source'])}</i>\n"
                            f"<b>{CHANNEL_FOOTER}</b>"
                        )[:1020]
                        _run_async(_send_photo_async(img_buf, short_caption))
                        time.sleep(2)
                except Exception as img_exc:
                    logger.error("Rasm yuborishda xatolik, matn davom etadi: %s", img_exc)

                _run_async(_send_channel_text_async(message))

                with DATA_LOCK:
                    for n in news:
                        if n["key"] not in SEEN_NEWS_KEYS:
                            SEEN_NEWS_KEYS.append(n["key"])
                    if len(SEEN_NEWS_KEYS) > MAX_SEEN_NEWS:
                        del SEEN_NEWS_KEYS[:-MAX_SEEN_NEWS]
                    if include_movers:
                        LAST_MOVERS_SIG = movers_sig
        except Exception as exc:
            logger.error("Continuous worker xatosi: %s", exc)
        time.sleep(300)


if __name__ == "__main__":
    logger.info("Bot ishga tushmoqda, PORT=%s, ADMIN_ID=%s", PORT, ADMIN_ID)
    threading.Thread(target=continuous_news_worker, daemon=True).start()
    app.run(host="0.0.0.0", port=PORT)
