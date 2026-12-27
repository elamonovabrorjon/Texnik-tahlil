import os
import io
import re
import time
import html
import hashlib
import logging
import threading
import datetime
import asyncio
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import pytz
import yfinance as yf
from PIL import Image, ImageDraw, ImageFont
from flask import Flask, request
from telegram import Bot
from telegram.constants import ParseMode
from google import genai
from google.genai import types

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)
logger = logging.getLogger("bbloomberg_uz_bot")

app = Flask(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_TEXT_MODEL = os.getenv("GEMINI_TEXT_MODEL", "gemini-3.5-flash-lite").strip()
GEMINI_IMAGE_MODEL = os.getenv("GEMINI_IMAGE_MODEL", "gemini-3.5-flash-lite").strip()
PORT = int(os.getenv("PORT", "10000"))
CHANNEL_FOOTER = "Kanal: @bbloomberg_uz"
TZ = pytz.timezone("Asia/Tashkent")

SEC_USER_AGENT = os.getenv(
    "SEC_USER_AGENT",
    "BbloombergUzBot/1.0 (contact@example.com)"
).strip()

MAJOR_FUNDS = (
    "blackrock", "vanguard", "berkshire hathaway", "fmr llc", "fidelity",
    "capital group", "state street", "jpmorgan", "morgan stanley",
    "goldman sachs", "citadel", "bridgewater", "pershing square",
)

LAST_NEWS_HASH = ""
LAST_SEC_HASH = ""
LAST_FUNDS_HASH = ""
_JOB_LOCK = threading.Lock()

genai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

async def _send_text_async(text):
    bot = Bot(token=BOT_TOKEN)
    async with bot:
        await bot.send_message(
            chat_id=CHANNEL_ID,
            text=text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )

@app.route("/", methods=["GET", "POST"])
def webhook():
    if request.method == "POST":
        data = request.get_json()
        if data and "message" in data:
            msg = data["message"]
            text = msg.get("text")
            if text and not text.startswith("/"):
                sender_name = msg.from_user.get("first_name", "Admin")
                forward_text = f"<b>{html.escape(sender_name)}:</b>\n\n{html.escape(text)}\n\n{CHANNEL_FOOTER}"
                try:
                    asyncio.run(_send_text_async(forward_text))
                except Exception as exc:
                    logger.error("Webhook xabar yuborish xatosi: %s", exc)
    return "Bot is running", 200

def _clean_html(raw_text):
    if not raw_text:
        return ""
    text = html.unescape(raw_text)
    text = re.sub(r"<[^>]+>", " ", text)
    return " ".join(text.split())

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
    if "cnbc" in u: return "CNBC"
    if "marketwatch" in u: return "MarketWatch"
    if "cointelegraph" in u: return "CoinTelegraph"
    if "wsj" in u or "dowjones" in u: return "Wall Street Journal"
    if "bloomberg" in u: return "Bloomberg"
    if "investing" in u: return "Investing.com"
    return "Moliyaviy yangiliklar"

def _has_word(text, word):
    return re.search(rf"\b{re.escape(word)}\b", text) is not None

def classify_topic(text):
    t = text.lower()
    if any(_has_word(t, w) for w in ["nvidia", "nvda", "ai", "chip", "semiconductor", "apple", "microsoft", "tesla"]):
        return "Aksiya / Texnologiya"
    if any(_has_word(t, w) for w in ["etf", "fund", "blackrock", "vanguard", "inflow", "outflow"]):
        return "ETF"
    if any(_has_word(t, w) for w in ["bitcoin", "btc", "crypto", "ethereum", "eth", "solana"]):
        return "Kripto"
    if any(_has_word(t, w) for w in ["war", "sanction", "oil", "iran", "china", "russia", "geopolit", "ceasefire"]):
        return "Geosiyosat"
    if any(_has_word(t, w) for w in ["fed", "rate", "inflation", "powell", "cpi", "ppi", "gdp"]):
        return "Makroiqtisodiyot"
    return "Bozor"

def generate_ai_note(text, context="news"):
    t = text.lower()
    if context == "insider":
        if any(w in t for w in ["sell", "sale", "sold", "disposition", "s-"]):
            return "Salbiy signal: insayder ulushini kamaytirmoqda."
        if any(w in t for w in ["buy", "purchase", "bought", "acquisition", "p-"]):
            return "Ijobiy signal: insayder ulushini oshirmoqda."
        return "Diqqat: yirik insayder harakati."

    if context == "funds":
        if "13d" in t: return "Faol ulush (13D): fond strategiyasiga ta'sir qilishi mumkin."
        if "13g" in t: return "Passiv institutsional ulush."
        return "Institutsional hisobot."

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
    if not genai_client: return None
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
        logger.error("Gemini rasm yaratish xatosi: %s", exc)
    return None

def create_card(header, title, summary, ai_note):
    width, height = 1080, 560
    img = Image.new("RGB", (width, height), color=(15, 23, 42))
    draw = ImageDraw.Draw(img)
    draw.rectangle([(24, 24), (width - 24, height - 24)], outline=(56, 189, 248), width=3)
    draw.line([(48, 106), (width - 48, 106)], fill=(51, 65, 85), width=2)
    draw.line([(48, height - 96), (width - 48, height - 96)], fill=(51, 65, 85), width=2)
    try:
        font_title = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 30)
        font_body = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 23)
        font_ai = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 21)
        font_foot = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 20)
    except Exception:
        font_title = font_body = font_ai = font_foot = ImageFont.load_default()
    draw.text((48, 48), header, font=font_title, fill=(56, 189, 248))
    y = 132
    for line in _wrap_text(title, 56)[:3]:
        draw.text((48, y), line, font=font_body, fill=(248, 250, 252)); y += 34
    if summary:
        y += 10
        for line in _wrap_text(summary, 62)[:3]:
            draw.text((48, y), line, font=font_body, fill=(203, 213, 225)); y += 32
    y = max(y + 16, 330)
    for line in _wrap_text("AI izoh: " + ai_note, 62)[:2]:
        draw.text((48, y), line, font=font_ai, fill=(250, 204, 21)); y += 28
    now_str = datetime.datetime.now(TZ).strftime("%d.%m.%Y %H:%M TZ")
    foot_y = height - 68
    draw.text((48, foot_y), CHANNEL_FOOTER, font=font_foot, fill=(148, 163, 184))
    bbox = draw.textbbox((0, 0), now_str, font=font_foot)
    draw.text((width - 48 - (bbox[2] - bbox[0]), foot_y), now_str, font=font_foot, fill=(148, 163, 184))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf

def _wrap_text(text, max_chars):
    words = text.split(); lines, line = [], ""
    for w in words:
        if len(line) + len(w) + 1 <= max_chars: line = (line + " " + w).strip()
        else: lines.append(line); line = w
    if line: lines.append(line)
    return lines

def get_global_news(limit=6):
    rss_urls = [
        "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrll0133&id=10000664",
        "https://cointelegraph.com/rss",
        "https://feeds.content.dowjones.io/public/rss/mw_marketpulse",
        "https://www.marketwatch.com/rss/topstories",
    ]
    skip_words = [
        "my daughter", "my son", "forever home", "moneyist", "i'm no warren buffett",
        "retired", "retirement", "live rent-free", "dear ", "flight", "airfare",
        "spring-break", "vacation", "travel", "recipe", "diet", "exercise"
    ]
    news = []
    for url in rss_urls:
        if len(news) >= limit: break
        try:
            xml_data = _fetch_xml(url)
            root = ET.fromstring(xml_data)
            for item in root.findall(".//channel/item"):
                title_elem = item.find("title")
                desc_elem = item.find("description")
                if title_elem is None or not title_elem.text: continue
                title = title_elem.text.strip()
                desc = _clean_html(desc_elem.text) if desc_elem is not None else ""
                t_low = (title + " " + desc).lower()
                if any(w in t_low for w in skip_words): continue
                source_name = extract_source_name(url)
                if not any(n["title"] == title for n in news):
                    news.append({
                        "title": title, "desc": desc[:600],
                        "topic": classify_topic(title + " " + desc), "source": source_name,
                    })
                if len(news) >= limit: break
        except Exception as exc: logger.error("RSS xatosi (%s): %s", url, exc)
    return news

def get_market_movers():
    tickers = ["NVDA", "AAPL", "MSFT", "TSLA", "SPY", "QQQ", "BTC-USD", "ETH-USD"]
    movers = []
    try:
        data = yf.download(tickers, period="2d", group_by="ticker", progress=False, threads=False)
        for t in tickers:
            try:
                df = data[t] if t in data else None
                if df is None or df.empty: continue
                close = df["Close"].dropna()
                if len(close) < 2: continue
                price, prev = float(close.iloc[-1]), float(close.iloc[-2])
                if prev == 0: continue
                chg = ((price - prev) / prev) * 100
                label = t.replace("-USD", "")
                movers.append({"ticker": label, "price": round(price, 2), "change": round(chg, 2)})
            except Exception: continue
    except Exception as exc: logger.error("yfinance xatosi: %s", exc)
    movers.sort(key=lambda x: abs(x["change"]), reverse=True)
    return movers[:6]

async def _send_photo_async(photo_buf, caption):
    bot = Bot(token=BOT_TOKEN)
    async with bot:
        await bot.send_photo(chat_id=CHANNEL_ID, photo=photo_buf, caption=caption, parse_mode=ParseMode.HTML)

def continuous_news_worker():
    global LAST_NEWS_HASH
    while True:
        try:
            if BOT_TOKEN and CHANNEL_ID:
                news = get_global_news(limit=3)
                movers = get_market_movers()
                if news or movers:
                    now_str = datetime.datetime.now(TZ).strftime("%d.%m.%Y %H:%M")
                    lines = ["<b>GLOBALMOLIYAVIY DAYJEST</b>", f"<i>{now_str} (Toshkent)</i>", ""]
                    if movers:
                        lines.append("<b>Bozor harakati:</b>")
                        for m in movers:
                            icon = "🟢" if m["change"] >= 0 else "🔴"
                            lines.append(f"{icon} <b>{m['ticker']}</b>: ${m['price']} ({m['change']:+}%)")
                        lines.append("")
                    analyzed_news = []
                    if news:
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
                    msg_hash = hashlib.md5(message.encode("utf-8")).hexdigest()
                    if msg_hash != LAST_NEWS_HASH:
                        if analyzed_news:
                            lead, lead_analysis = analyzed_news[0]
                            img_buf = generate_gemini_news_image(lead["title"], lead["topic"])
                            if img_buf:
                                short_caption = f"<b>{html.escape(lead['title'][:180])}</b>\n<b>Mazmuni:</b> {html.escape(lead_analysis['summary'][:320])}\n<b>AI izoh:</b> {html.escape(lead_analysis['ai_note'][:220])}\n<i>Manba: {html.escape(lead['source'])}</i>\n<b>{CHANNEL_FOOTER}</b>"[:1020]
                                asyncio.run(_send_photo_async(img_buf, short_caption))
                                time.sleep(2)
                        asyncio.run(_send_text_async(message))
                        LAST_NEWS_HASH = msg_hash
        except Exception as exc:
            logger.error("Continuous worker xatosi: %s", exc)
        time.sleep(300)

if __name__ == "__main__":
    logger.info("Bot ishga tushmoqda, PORT=%s", PORT)
    threading.Thread(target=continuous_news_worker, daemon=True).start()
    app.run(host="0.0.0.0", port=PORT)
