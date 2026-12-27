import os
import time
import hashlib
import logging
import threading
import datetime
import asyncio
import urllib.request
import xml.etree.ElementTree as ET
import pytz
import yfinance as yf
from flask import Flask
from telegram import Bot
from telegram.constants import ParseMode
from apscheduler.schedulers.background import BackgroundScheduler

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
logger = logging.getLogger("market_pulse_bot")

app = Flask(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()
PORT = int(os.getenv("PORT", "10000"))
CHANNEL_FOOTER = os.getenv("CHANNEL_FOOTER", "Bloomberg uz").strip()
TZ = pytz.timezone("Asia/Tashkent")

# SEC EDGAR talab qiladigan User-Agent (o'z emailingizni qo'ying)
SEC_USER_AGENT = os.getenv("SEC_USER_AGENT", "MarketPulseBot/1.0 (contact@example.com)").strip()

LAST_POST_HASH = ""
_JOB_LOCK = threading.Lock()

@app.route("/")
def health_check():
    return "Bot is running", 200

def _fetch_xml(url, headers=None, timeout=15):
    req_headers = {"User-Agent": headers.get("User-Agent") if headers else "Mozilla/5.0"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return ET.fromstring(resp.read())

def get_market_movers():
    tickers = ["AAPL", "NVDA", "MSFT", "AMZN", "GOOGL", "META", "TSLA", "BRK-B", "JPM", "V"]
    data = yf.download(tickers, period="5d", group_by="ticker", progress=False, threads=False)
    movers = []
    for ticker in tickers:
        try:
            df = data[ticker] if hasattr(data, "__getitem__") and ticker in data else None
            if df is None or df.empty or len(df) &lt; 2:
                continue
            close_series = df["Close"].dropna()
            if len(close_series) &lt; 2:
                continue
            close_price = float(close_series.iloc[-1])
            prev_close = float(close_series.iloc[-2])
            if prev_close == 0:
                continue
            change_pct = ((close_price - prev_close) / prev_close) * 100
            movers.append({
                "ticker": ticker,
                "price": round(close_price, 2),
                "change": round(change_pct, 2),
            })
        except Exception as exc:
            logger.error("%s tahlilida xatolik: %s", ticker, exc)
    movers.sort(key=lambda x: abs(x["change"]), reverse=True)
    return movers[:5]

def get_sec_insider_trades(limit=4):
    url = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&amp;type=4&amp;owner=only&amp;count=15&amp;output=atom"
    trades = []
    try:
        root = _fetch_xml(url, headers={"User-Agent": SEC_USER_AGENT})
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        for entry in root.findall("atom:entry", ns)[:limit]:
            title_el = entry.find("atom:title", ns)
            link_el = entry.find("atom:link", ns)
            updated_el = entry.find("atom:updated", ns)
            title = title_el.text.strip() if title_el is not None and title_el.text else ""
            link = link_el.attrib.get("href", "") if link_el is not None else ""
            updated = updated_el.text[:10] if updated_el is not None and updated_el.text else ""
            if title:
                trades.append({"title": title, "link": link, "date": updated})
    except Exception as exc:
        logger.error("SEC Form 4 olishda xatolik: %s", exc)
    return trades

def get_economic_news(limit=4):
    feeds = [
        ("CNBC", "https://www.cnbc.com/id/100003114/device/rss/rss.html"),
        ("Yahoo Finance", "https://finance.yahoo.com/news/rssindex"),
    ]
    news_items = []
    for source, url in feeds:
        try:
            root = _fetch_xml(url)
            for item in root.findall("./channel/item")[:2]:
                title_el = item.find("title")
                link_el = item.find("link")
                title = title_el.text.strip() if title_el is not None and title_el.text else ""
                link = link_el.text.strip() if link_el is not None and link_el.text else ""
                if title:
                    news_items.append({"source": source, "title": title, "link": link})
        except Exception as exc:
            logger.error("%s RSS xatolik: %s", source, exc)
    return news_items[:limit]

def format_report(movers, trades, news):
    now_str = datetime.datetime.now(TZ).strftime("%d.%m.%Y, %H:%M (Toshkent)")
    lines = [f"&lt;b&gt;📊 BOZOR VA IQTISODIYOT TAHLILI&lt;/b&gt;", f"&lt;i&gt;{now_str}&lt;/i&gt;", ""]

    if movers:
        lines.append("&lt;b&gt;🚀 Bozor harakati (Top Movers)&lt;/b&gt;")
        for m in movers:
            icon = "🟢" if m["change"] &gt;= 0 else "🔴"
            lines.append(f"{icon} &lt;b&gt;#{m['ticker'].replace('-', '')}&lt;/b&gt;: {m['price']} USD ({m['change']:+}%)")
        lines.append("")

    if trades:
        lines.append("&lt;b&gt;🕵️ SEC Insider Trades (Form 4)&lt;/b&gt;")
        for t in trades:
            title_safe = t["title"].replace("&lt;", "&lt;").replace("&gt;", "&gt;")
            lines.append(f"• &lt;a href=\"{t['link']}\"&gt;{title_safe}&lt;/a&gt; ({t['date']})")
        lines.append("")

    if news:
        lines.append("&lt;b&gt;🌍 Global iqtisodiy yangiliklar&lt;/b&gt;")
        for n in news:
            title_safe = n["title"].replace("&lt;", "&lt;").replace("&gt;", "&gt;")
            lines.append(f"• &lt;a href=\"{n['link']}\"&gt;{title_safe}&lt;/a&gt; — &lt;i&gt;{n['source']}&lt;/i&gt;")
        lines.append("")

    lines.append(f"&lt;i&gt;Manba: Yahoo Finance, SEC EDGAR, CNBC&lt;/i&gt;")
    lines.append(f"&lt;b&gt;{CHANNEL_FOOTER}&lt;/b&gt;")
    return "\n".join(lines)

async def _send_message_async(token, chat_id, text):
    bot = Bot(token=token)
    async with bot:
        await bot.send_message(
            chat_id=chat_id,
            text=text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )

def job_routine(force=False):
    global LAST_POST_HASH
    if not _JOB_LOCK.acquire(blocking=False):
        logger.info("Oldingi tekshiruv hali tugamagan, o'tkazib yuborildi.")
        return
    try:
        if not BOT_TOKEN or not CHANNEL_ID:
            logger.error("BOT_TOKEN yoki CHANNEL_ID sozlanmagan.")
            return

        movers = get_market_movers()
        trades = get_sec_insider_trades()
        news = get_economic_news()

        if not movers and not trades and not news:
            logger.warning("Hech qanday ma'lumot qaytmadi.")
            return

        message = format_report(movers, trades, news)
        msg_hash = hashlib.md5(message.encode("utf-8")).hexdigest()
        if not force and msg_hash == LAST_POST_HASH:
            logger.info("O'zgarish yo'q, kanalga qayta yuborilmadi.")
            return

        asyncio.run(_send_message_async(BOT_TOKEN, CHANNEL_ID, message))
        LAST_POST_HASH = msg_hash
        logger.info("Kanalga matnli tahlil muvaffaqiyatli yuborildi.")
    except Exception as exc:
        logger.error("job_routine xatosi: %s", exc)
    finally:
        _JOB_LOCK.release()

def _start_background_jobs():
    scheduler = BackgroundScheduler(timezone=TZ)
    scheduler.add_job(job_routine, "cron", hour=9, minute=0, id="morning_report", replace_existing=True)
    scheduler.add_job(job_routine, "cron", hour=18, minute=0, id="evening_report", replace_existing=True)
    scheduler.start()
    time.sleep(2)
    job_routine(force=True)

if __name__ == "__main__":
    logger.info("Server ishga tushmoqda, PORT=%s", PORT)
    threading.Thread(target=_start_background_jobs, daemon=True).start()
    app.run(host="0.0.0.0", port=PORT)

