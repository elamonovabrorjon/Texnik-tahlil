import os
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
import pandas as pd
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
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.read()

def get_market_movers():
    tickers = ["AAPL", "NVDA", "MSFT", "AMZN", "GOOGL", "META", "TSLA", "BRK-B", "JPM", "V"]
    try:
        data = yf.download(tickers, period="5d", group_by="ticker", progress=False, threads=False)
    except Exception as exc:
        logger.error("yfinance yuklash xatosi: %s", exc)
        return []
        
    movers = []
    for ticker in tickers:
        try:
            df = data[ticker] if hasattr(data, "__getitem__") and ticker in data else None
            if df is None or df.empty or len(df) < 2:
                continue
            close_series = df["Close"].dropna()
            if len(close_series) < 2:
                continue
            close_price = float(close_series.iloc[-1])
            prev_close = float(close_series.iloc[-2])
            if prev_close == 0:
                continue
            change_pct = ((close_price - prev_close) / prev_close) * 100
            movers.append({
                "ticker": ticker,
                "price": round(close_price, 2),
                "change": round(change_pct, 2)
            })
        except Exception as exc:
            logger.error("%s tahlilida xatolik: %s", ticker, exc)
            
    movers.sort(key=lambda x: abs(x["change"]), reverse=True)
    return movers[:5]

def get_sec_insider_trades(limit=4):
    feed_url = "https://www.sec.gov/Archives/edgar/usgafeeds/edgarpaths.xml"
    headers = {"User-Agent": SEC_USER_AGENT}
    trades = []
    try:
        xml_data = _fetch_xml(feed_url, headers=headers)
        root = ET.fromstring(xml_data)
        namespaces = {'ns': 'http://www.sec.gov/edgar/feed/?1.0'}
        entries = root.findall('.//ns:feed/ns:entry', namespaces)
        for entry in entries[:limit*3]:
            category = entry.find('ns:category', namespaces)
            if category is not None and category.attrib.get('term') == 'Form 4':
                title_elem = entry.find('ns:title', namespaces)
                summary_elem = entry.find('ns:summary', namespaces)
                title = title_elem.text if title_elem is not None else "Form 4 Arizasi"
                summary = summary_elem.text if summary_elem is not None else ""
                trades.append({"title": title, "summary": summary})
                if len(trades) >= limit:
                    break
    except Exception as exc:
        logger.error("SEC feed xatosi: %s", exc)
    return trades

def get_economic_news(limit=3):
    rss_urls = [
        "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrll0133&id=10000664",
        "https://finance.yahoo.com/news/rssindex"
    ]
    news = []
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    for url in rss_urls:
        if len(news) >= limit:
            break
        try:
            xml_data = _fetch_xml(url, headers=headers)
            root = ET.fromstring(xml_data)
            items = root.findall('.//channel/item')
            for item in items:
                title_elem = item.find('title')
                link_elem = item.find('link')
                if title_elem is not None and title_elem.text:
                    title = title_elem.text
                    link = link_elem.text if link_elem is not None else ""
                    if not any(n['title'] == title for n in news):
                        news.append({"title": title, "url": link})
                if len(news) >= limit:
                    break
        except Exception as exc:
            logger.error("RSS yangiliklar xatosi (%s): %s", url, exc)
    return news

def format_all_report(movers, trades, news):
    now_str = datetime.datetime.now(TZ).strftime("%d-dekabr %Y, %H:%M")
    lines = [
        "<b>📊 GLOBAL MOLIYA TAHLILI VA BOZOR XABARLARI</b>",
        f"<i>Sana: {now_str} (Tashkent)</i>",
        ""
    ]
    if movers:
        lines.append("<b>📈 BOZOR HARAKATI (Top Movers)</b>")
        for m in movers:
            icon = "🟢" if m["change"] >= 0 else "🔴"
            lines.append(f"{icon} <b>{m['ticker']}</b>: ${m['price']} ({m['change']:+}%)")
            lines.append("")
    if trades:
        lines.append("<b>SEC EDGAR Insayderlar</b>")
        for t in trades:
            title_safe = html.escape(t['title'])
            lines.append(f"• {title_safe}")
        lines.append("")
    if news:
        lines.append("<b>🌐 IQTISODIY YANGILIKLAR</b>")
        for n in news:
            title_safe = html.escape(n['title'])
            lines.append(f"• {title_safe}")
        lines.append("")
    lines.append(f"<b>{CHANNEL_FOOTER}</b>")
    return "\n".join(lines).strip()

async def _send_message_async(token, chat_id, text):
    bot = Bot(token=token)
    async with bot:
        await bot.send_message(
            chat_id=chat_id,
            text=text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True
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
            logger.warning("Hech qanday ma'lumot kelmadi.")
            return

        message = format_all_report(movers, trades, news)
        msg_hash = hashlib.md5(message.encode('utf-8')).hexdigest()
        if not force and msg_hash == LAST_POST_HASH:
            logger.info("Xabar mazmuni o'zgarmagan, takrorlanmaydi.")
            return

        asyncio.run(_send_message_async(BOT_TOKEN, CHANNEL_ID, message))
        LAST_POST_HASH = msg_hash
        logger.info("Kanalga tahliliy xabar muvaffaqiyatli yuborildi.")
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
