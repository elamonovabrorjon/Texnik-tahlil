import os
import io
import asyncio
import threading
import xml.etree.ElementTree as ET
from http.server import HTTPServer, BaseHTTPRequestHandler
from datetime import datetime
import pytz
import requests
import pandas as pd
import yfinance as yf
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

# ==================== SOZLAMALAR ====================
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN")
CHANNEL_ID = os.getenv("CHANNEL_ID") or "@bbloomberg_uz"
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
FINNHUB_API_KEY = os.getenv("FINNHUB_API_KEY")

BRAND_NAME = "bbloomberg_uz"
TASHKENT_TZ = pytz.timezone("Asia/Tashkent")
WATCHLIST = ["NVDA", "AAPL", "TSM", "AVGO", "AMD", "MSFT", "PLTR"]

DEFAULT_RSS_FEEDS = [
    ("Yahoo Finance", "https://feeds.finance.yahoo.com/rss/2.0/headline?s=NVDA,AAPL,MSFT,TSM,AMD,AVGO,PLTR&region=US&lang=en-US"),
    ("CNBC Markets", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664"),
    ("MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_realtimeheadlines"),
]

EXTRA_FEEDS = [u.strip() for u in os.getenv("NEWS_RSS_URLS", "").split(",") if u.strip()]
RSS_FEEDS = DEFAULT_RSS_FEEDS + [(f"Feed{i+1}", u) for i, u in enumerate(EXTRA_FEEDS)]

POLL_INTERVAL_SEC = int(os.getenv("POLL_INTERVAL_SEC", "120"))

SEEN_LINKS = set()
MAX_SEEN = 2000

# ==================== HEALTH CHECK (RENDER UCHUN) ====================
class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, format, *args):
        pass

def run_health_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), HealthCheckHandler)
    server.serve_forever()

# ==================== YORDAMCHI FUNKSIYALAR ====================
def get_tashkent_time() -> str:
    return datetime.now(TASHKENT_TZ).strftime("%d.%m.%Y | %H:%M (Toshkent)")

def remember_key(key: str) -> bool:
    if key in SEEN_LINKS:
        return False
    if len(SEEN_LINKS) >= MAX_SEEN:
        SEEN_LINKS.clear()
    SEEN_LINKS.add(key)
    return True

def extract_rss_image(item: ET.Element) -> str:
    enclosure = item.find("enclosure")
    if enclosure is not None:
        url = (enclosure.attrib.get("url") or "").strip()
        if url.startswith("http"):
            return url

    for elem in item.iter():
        if elem.tag.endswith("content") or elem.tag.endswith("thumbnail"):
            url = (elem.attrib.get("url") or "").strip()
            if url.startswith("http"):
                return url
    return ""

def summarize_with_gemini(source: str, title: str, link: str) -> str:
    if not GEMINI_API_KEY:
        return f"📰 <b>{source}:</b> {title}\n🔗 {link}"
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_API_KEY}"
        prompt = (
            "Quyidagi moliyaviy yangilikni o'zbek tilida 1-2 qisqa, aniq jumlada "
            "Telegram kanal uchun yoz. Bo'rttirma, faqat fakt.\n"
            f"Manba: {source}\nSarlavha: {title}"
        )
        resp = requests.post(
            url,
            json={"contents": [{"parts": [{"text": prompt}]}]},
            timeout=10,
        )
        if resp.status_code == 200:
            data = resp.json()
            text = (
                data.get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "")
                .strip()
            )
            if text:
                return f"📰 <b>{source}:</b> {text}\n🔗 {link}"
    except Exception:
        pass
    return f"📰 <b>{source}:</b> {title}\n🔗 {link}"

# ==================== YANGILIKLARNI YIG'ISH ====================
def fetch_finnhub_news() -> list[dict]:
    items = []
    if not FINNHUB_API_KEY:
        return items
    try:
        resp = requests.get(
            "https://finnhub.io/api/v1/news",
            params={"category": "general", "token": FINNHUB_API_KEY},
            timeout=8,
        )
        if resp.status_code == 200 and isinstance(resp.json(), list):
            for row in resp.json()[:15]:
                title = str(row.get("headline", "")).strip()
                link = str(row.get("url", "")).strip()
                src = str(row.get("source", "Finnhub")).strip()
                img_url = str(row.get("image", "")).strip()
                key = str(row.get("id") or link or title)
                if title and remember_key(key):
                    items.append({"source": src, "title": title, "link": link, "image": img_url})
    except Exception:
        pass
    return items

def fetch_rss_news() -> list[dict]:
    items = []
    headers = {"User-Agent": "Mozilla/5.0"}
    for source_name, feed_url in RSS_FEEDS:
        try:
            resp = requests.get(feed_url, headers=headers, timeout=8)
            if resp.status_code != 200:
                continue
            root = ET.fromstring(resp.content)
            for item in root.findall(".//item")[:8]:
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                img_url = extract_rss_image(item)
                key = link or f"{source_name}:{title}"
                if title and remember_key(key):
                    items.append({"source": source_name, "title": title, "link": link, "image": img_url})
        except Exception:
            continue
    return items

# ==================== TEXNIK TAHLIL (BUYRUQ UCHUN) ====================
def calculate_rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.where(delta > 0, 0.0).rolling(window=period).mean()
    loss = (-delta.where(delta < 0, 0.0)).rolling(window=period).mean()
    rs = gain / loss.replace(0, pd.NA)
    return 100 - (100 / (1 + rs))

def generate_tech_chart(ticker: str):
    df = yf.download(ticker, period="6mo", interval="1d", progress=False)
    if df.empty or len(df) < 50:
        return None, None
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    df["EMA20"] = df["Close"].ewm(span=20, adjust=False).mean()
    df["EMA50"] = df["Close"].ewm(span=50, adjust=False).mean()
    df["RSI"] = calculate_rsi(df["Close"], 14)

    last = df.iloc[-1]
    price = float(last["Close"])
    rsi = float(last["RSI"]) if pd.notna(last["RSI"]) else 50.0

    plot_df = df.tail(90)
    fig, ax = plt.subplots(figsize=(9, 4.5), facecolor="#0e1117")
    ax.set_facecolor("#0e1117")
    ax.plot(plot_df.index, plot_df["Close"], color="#00bfff", label="Close")
    ax.plot(plot_df.index, plot_df["EMA20"], color="#00ff88", linestyle="--", label="EMA20")
    ax.plot(plot_df.index, plot_df["EMA50"], color="#ffaa00", linestyle="--", label="EMA50")
    ax.legend(facecolor="#1a1f2c", labelcolor="white")
    ax.tick_params(colors="white")
    plt.tight_layout()

    buf = io.BytesIO()
    plt.savefig(buf, format="png", dpi=130, facecolor=fig.get_facecolor())
    buf.seek(0)
    plt.close(fig)

    caption = f"📊 <b>#{ticker}</b> | Narx: <b>${price:.2f}</b> | RSI(14): <b>{rsi:.1f}</b>\n🕒 {get_tashkent_time()}"
    return buf, caption

# ==================== BOT HANDLERLARI VA LOOP ====================
async def poll_news_job(context: ContextTypes.DEFAULT_TYPE):
    if not CHANNEL_ID:
        return
    fresh = fetch_finnhub_news() + fetch_rss_news()
    for entry in fresh[:10]:
        msg = summarize_with_gemini(entry["source"], entry["title"], entry["link"])
        footer = f"\n🕒 {get_tashkent_time()} | <b>{BRAND_NAME}</b>"
        caption = msg + footer
        img_url = entry.get("image", "")

        sent = False
        if img_url and img_url.startswith("http"):
            try:
                await context.bot.send_photo(
                    chat_id=CHANNEL_ID,
                    photo=img_url,
                    caption=caption[:1024],
                    parse_mode="HTML",
                )
                sent = True
            except Exception:
                sent = False

        if not sent:
            try:
                await context.bot.send_message(
                    chat_id=CHANNEL_ID,
                    text=caption,
                    parse_mode="HTML",
                    disable_web_page_preview=False,
                )
            except Exception:
                pass

        await asyncio.sleep(0.5)

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f"✅ <b>{BRAND_NAME}</b> ishga tushdi.\n"
        f"Manbalar: Finnhub + RSS ({len(RSS_FEEDS)} ta)\n"
        f"Gemini: {'yoqilgan' if GEMINI_API_KEY else 'o‘chiq'}\n"
        f"Interval: {POLL_INTERVAL_SEC}s",
        parse_mode="HTML",
    )
    await poll_news_job(context)

async def cmd_chart(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ticker = (context.args[0].upper() if context.args else "NVDA")
    buf, caption = generate_tech_chart(ticker)
    if buf:
        await update.message.reply_photo(photo=buf, caption=caption, parse_mode="HTML")
    else:
        await update.message.reply_text(f"{ticker} bo‘yicha ma’lumot topilmadi.")

def main():
    if not TELEGRAM_TOKEN:
        raise ValueError("TELEGRAM_TOKEN topilmadi!")

    threading.Thread(target=run_health_server, daemon=True).start()

    app = Application.builder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("chart", cmd_chart))

    if app.job_queue:
        app.job_queue.run_repeating(poll_news_job, interval=POLL_INTERVAL_SEC, first=5)

    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
