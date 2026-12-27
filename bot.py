import os
import io
import time
import html
import hashlib
import logging
import threading
import datetime
import asyncio
import urllib.request
import xml.etree.ElementTree as ET
import pytz
import yfinance as yf
from PIL import Image, ImageDraw, ImageFont
from flask import Flask
from telegram import Bot
from telegram.constants import ParseMode
from apscheduler.schedulers.background import BackgroundScheduler

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)
logger = logging.getLogger("bbloomberg_uz_bot")

app = Flask(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()
PORT = int(os.getenv("PORT", "10000"))
CHANNEL_FOOTER = "kanal: @bbloomberg_uz"
TZ = pytz.timezone("Asia/Tashkent")

SEC_USER_AGENT = os.getenv(
    "SEC_USER_AGENT",
    "BbloombergUzBot/1.0 (contact@example.com)"
).strip()

LAST_NEWS_HASH = ""
LAST_SEC_HASH = ""
_JOB_LOCK = threading.Lock()


@app.route("/")
def health_check():
    return "Bot is running", 200


def _fetch_xml(url, headers=None, timeout=15):
    req_headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.read()


def generate_ai_note(text, context="news"):
    """Matn mazmuniga qarab bozorga ta'siri bo'yicha qisqa AI izoh qaytaradi."""
    t = text.lower()
    if context == "insider":
        if any(w in t for w in ["sell", "sale", "sold", "sotuv", "disposition"]):
            return "Salbiy signal: insayder ulushini qisqartirmoqda, qisqa muddatda aksiyaga bosim bo'lishi mumkin."
        if any(w in t for w in ["buy", "purchase", "bought", "xarid", "acquisition"]):
            return "Ijobiy signal: insayder kompaniya kelajagiga ishonch bildirib, ulushini oshirmoqda."
        return "Neytral signal: rejalashtirilgan operatsiya yoki opsion ijrosi bo'lishi mumkin."

    if any(w in t for w in ["nvidia", "nvda", "ai", "chip", "semiconductor"]):
        return "AI va yarimo'tkazgichlar sektorida o'sish kutilmalari kuchaymoqda, texnologik aksiyalarga ta'siri yuqori."
    if any(w in t for w in ["bitcoin", "btc", "crypto", "ethereum", "eth"]):
        return "Kriptovalyuta bozorida volatillik ortmoqda, xavfli aktivlarga qiziqish o'zgarishi mumkin."
    if any(w in t for w in ["fed", "rate", "inflation", "powell", "cpi", "tariff"]):
        return "Makroiqtisodiy omil: foiz stavkalari va dollar indeksiga bevosita ta'sir ko'rsatadi."
    if any(w in t for w in ["war", "sanction", "oil", "iran", "china", "russia", "geopolit"]):
        return "Geosiyosiy xavf: energiya narxlari va himoya aktivlari (oltin, dollar) harakatini kuzatish lozim."
    if any(w in t for w in ["surge", "jump", "rally", "gain", "beat", "record"]):
        return "Ijobiy fon: investorlar kayfiyatini ko'taruvchi xabar, xaridorlar faolligi oshishi mumkin."
    if any(w in t for w in ["drop", "fall", "plunge", "miss", "cut", "loss", "crash"]):
        return "Salbiy fon: bozorda ehtiyotkorlik kuchayishi va sotuvlar bosimi yuzaga kelishi mumkin."
    return "Neytral fon: bozor ishtirokchilari qo'shimcha tasdiqlovchi ma'lumotlarni kutmoqda."


def create_insider_card(title, summary, ai_note):
    """Faqat insayder savdolari uchun vizual rasm (PNG) yaratadi."""
    width, height = 1000, 520
    img = Image.new("RGB", (width, height), color=(15, 23, 42))
    draw = ImageDraw.Draw(img)

    # Chegara va chiziqlar
    draw.rectangle([(24, 24), (width - 24, height - 24)], outline=(56, 189, 248), width=3)
    draw.line([(50, 110), (width - 50, 110)], fill=(51, 65, 85), width=2)
    draw.line([(50, height - 95), (width - 50, height - 95)], fill=(51, 65, 85), width=2)

    try:
        font_title = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 34)
        font_body = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 24)
        font_small = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 22)
    except Exception:
        font_title = ImageFont.load_default()
        font_body = ImageFont.load_default()
        font_small = ImageFont.load_default()

    draw.text((50, 50), "SEC EDGAR: INSAYDER SAVDOSI", font=font_title, fill=(56, 189, 248))

    # Matnni qatorlarga bo'lish
    def wrap_text(text, max_chars=58):
        words = text.split()
        lines, line = [], ""
        for w in words:
            if len(line) + len(w) + 1 <= max_chars:
                line = (line + " " + w).strip()
            else:
                lines.append(line)
                line = w
        if line:
            lines.append(line)
        return lines

    y = 140
    for line in wrap_text(title, 54)[:3]:
        draw.text((50, y), line, font=font_body, fill=(248, 250, 252))
        y += 34

    if summary:
        y += 12
        for line in wrap_text(summary, 58)[:3]:
            draw.text((50, y), line, font=font_body, fill=(203, 213, 225))
            y += 32

    y = max(y + 18, 320)
    for line in wrap_text("AI izoh: " + ai_note, 58)[:2]:
        draw.text((50, y), line, font=font_small, fill=(250, 204, 21))
        y += 30

    now_str = datetime.datetime.now(TZ).strftime("%Y-%m-%d %H:%M (Toshkent)")
    draw.text((50, height - 70), CHANNEL_FOOTER, font=font_small, fill=(148, 163, 184))
    draw.text((width - 360, height - 70), now_str, font=font_small, fill=(148, 163, 184))

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


def get_sec_insider_trades(limit=2):
    feed_url = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=4&company=&dateb=&owner=only&start=0&count=10&output=atom"
    headers = {"User-Agent": SEC_USER_AGENT}
    trades = []
    try:
        xml_data = _fetch_xml(feed_url, headers=headers)
        root = ET.fromstring(xml_data)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        entries = root.findall("atom:entry", ns)
        for entry in entries:
            title_elem = entry.find("atom:title", ns)
            summary_elem = entry.find("atom:summary", ns)
            if title_elem is None or not title_elem.text:
                continue
            title = title_elem.text.strip()
            summary = html.unescape(summary_elem.text.strip()) if summary_elem is not None and summary_elem.text else ""
            # HTML teglarini tozalash
            summary = " ".join(summary.replace("<br/>", " ").replace("<b>", "").replace("</b>", "").split())
            trades.append({"title": title, "summary": summary[:180]})
            if len(trades) >= limit:
                break
    except Exception as exc:
        logger.error("SEC feed xatosi: %s", exc)
    return trades


def get_global_news(limit=3):
    rss_urls = [
        "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrll0133&id=10000664",
        "https://finance.yahoo.com/news/rssindex",
    ]
    news = []
    for url in rss_urls:
        if len(news) >= limit:
            break
        try:
            xml_data = _fetch_xml(url)
            root = ET.fromstring(xml_data)
            items = root.findall(".//channel/item")
            for item in items:
                title_elem = item.find("title")
                if title_elem is not None and title_elem.text:
                    title = title_elem.text.strip()
                    if not any(n["title"] == title for n in news):
                        news.append({"title": title})
                if len(news) >= limit:
                    break
        except Exception as exc:
            logger.error("RSS xatosi (%s): %s", url, exc)
    return news


def get_market_movers():
    tickers = ["NVDA", "AAPL", "MSFT", "TSLA", "AMZN", "META", "GOOGL"]
    movers = []
    try:
        data = yf.download(tickers, period="5d", group_by="ticker", progress=False, threads=False)
        for t in tickers:
            try:
                df = data[t] if t in data else None
                if df is None or df.empty:
                    continue
                close = df["Close"].dropna()
                if len(close) < 2:
                    continue
                price = float(close.iloc[-1])
                prev = float(close.iloc[-2])
                if prev == 0:
                    continue
                chg = ((price - prev) / prev) * 100
                movers.append({"ticker": t, "price": round(price, 2), "change": round(chg, 2)})
            except Exception:
                continue
    except Exception as exc:
        logger.error("yfinance xatosi: %s", exc)
    movers.sort(key=lambda x: abs(x["change"]), reverse=True)
    return movers[:4]


async def _send_text(text):
    bot = Bot(token=BOT_TOKEN)
    async with bot:
        await bot.send_message(
            chat_id=CHANNEL_ID,
            text=text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )


async def _send_photo(photo_buf, caption):
    bot = Bot(token=BOT_TOKEN)
    async with bot:
        await bot.send_photo(
            chat_id=CHANNEL_ID,
            photo=photo_buf,
            caption=caption,
            parse_mode=ParseMode.HTML,
        )


def job_news_and_movers(force=False):
    global LAST_NEWS_HASH
    if not _JOB_LOCK.acquire(blocking=False):
        return
    try:
        if not BOT_TOKEN or not CHANNEL_ID:
            logger.error("BOT_TOKEN yoki CHANNEL_ID sozlanmagan.")
            return

        news = get_global_news(limit=3)
        movers = get_market_movers()
        if not news and not movers:
            return

        now_str = datetime.datetime.now(TZ).strftime("%d.%m.%Y %H:%M")
        lines = [
            "<b>🌍 GLOBAL BOZOR VA YANGILIKLAR</b>",
            f"<i>{now_str} (Toshkent)</i>",
            ""
        ]

        if movers:
            lines.append("<b>📈 Asosiy aksiyalar harakati:</b>")
            for m in movers:
                icon = "🟢" if m["change"] >= 0 else "🔴"
                lines.append(f"{icon} <b>{m['ticker']}</b>: ${m['price']} ({m['change']:+}%)")
            lines.append("")

        if news:
            lines.append("<b>📰 Muhim xabarlar:</b>")
            for n in news:
                safe_title = html.escape(n["title"])
                ai_note = generate_ai_note(n["title"], context="news")
                lines.append(f"• {safe_title}")
                lines.append(f"  <i>AI izoh: {html.escape(ai_note)}</i>")
                lines.append("")

        lines.append(f"<b>{CHANNEL_FOOTER}</b>")
        message = "\n".join(lines).strip()

        msg_hash = hashlib.md5(message.encode("utf-8")).hexdigest()
        if not force and msg_hash == LAST_NEWS_HASH:
            return

        asyncio.run(_send_text(message))
        LAST_NEWS_HASH = msg_hash
        logger.info("Matnli yangiliklar kanalga yuborildi.")
    except Exception as exc:
        logger.error("job_news_and_movers xatosi: %s", exc)
    finally:
        _JOB_LOCK.release()


def job_insider_trades(force=False):
    global LAST_SEC_HASH
    if not _JOB_LOCK.acquire(blocking=False):
        return
    try:
        if not BOT_TOKEN or not CHANNEL_ID:
            return

        trades = get_sec_insider_trades(limit=1)
        if not trades:
            return

        t = trades[0]
        raw_hash = hashlib.md5(t["title"].encode("utf-8")).hexdigest()
        if not force and raw_hash == LAST_SEC_HASH:
            return

        ai_note = generate_ai_note(t["title"] + " " + t["summary"], context="insider")
        card = create_insider_card(t["title"], t["summary"], ai_note)

        caption = (
            f"<b>🧾 SEC Form 4 Insayder Operatsiyasi</b>\n"
            f"• {html.escape(t['title'])}\n\n"
            f"<b>AI izoh:</b> {html.escape(ai_note)}\n\n"
            f"<b>{CHANNEL_FOOTER}</b>"
        )

        asyncio.run(_send_photo(card, caption))
        LAST_SEC_HASH = raw_hash
        logger.info("Insayder rasmli xabari kanalga yuborildi.")
    except Exception as exc:
        logger.error("job_insider_trades xatosi: %s", exc)
    finally:
        _JOB_LOCK.release()


def _start_background_jobs():
    scheduler = BackgroundScheduler(timezone=TZ)
    scheduler.add_job(job_news_and_movers, "interval", hours=2, id="news_job", replace_existing=True)
    scheduler.add_job(job_insider_trades, "interval", minutes=30, id="sec_job", replace_existing=True)
    scheduler.start()

    time.sleep(3)
    job_news_and_movers(force=True)
    time.sleep(2)
    job_insider_trades(force=True)


if __name__ == "__main__":
    logger.info("Bot ishga tushmoqda, PORT=%s", PORT)
    threading.Thread(target=_start_background_jobs, daemon=True).start()
    app.run(host="0.0.0.0", port=PORT)
