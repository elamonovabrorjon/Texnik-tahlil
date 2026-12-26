import os
import io
import json
import html
import asyncio
import threading
import textwrap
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
from matplotlib.patches import FancyBboxPatch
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

# Bir nechta manbalar (Reuters bilan cheklanmaydi)
DEFAULT_RSS_FEEDS = [
    ("Bloomberg", "https://news.google.com/rss/search?q=site:bloomberg.com&hl=en-US&gl=US&ceid=US:en"),
    ("WSJ", "https://feeds.a.dj.com/rss/RSSMarketsMain.xml"),
    ("Yahoo Finance", "https://feeds.finance.yahoo.com/rss/2.0/headline?s=NVDA,AAPL,MSFT,TSM,AMD,AVGO,PLTR&region=US&lang=en-US"),
    ("CNBC", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664"),
    ("MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_realtimeheadlines"),
    ("Reuters", "https://news.google.com/rss/search?q=site:reuters.com/markets&hl=en-US&gl=US&ceid=US:en"),
]

EXTRA_FEEDS = [u.strip() for u in os.getenv("NEWS_RSS_URLS", "").split(",") if u.strip()]
RSS_FEEDS = DEFAULT_RSS_FEEDS + [(f"News{i+1}", u) for i, u in enumerate(EXTRA_FEEDS)]

POLL_INTERVAL_SEC = int(os.getenv("POLL_INTERVAL_SEC", "120"))
SEEN_FILE = "seen_news.json"
MAX_SEEN = 3000

# ==================== TAKRORLANMASLIK (FAYLGA SAQLASH) ====================
def load_seen() -> set:
    if os.path.exists(SEEN_FILE):
        try:
            with open(SEEN_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    return set(data)
        except Exception:
            pass
    return set()

def save_seen(seen_set: set):
    try:
        items = list(seen_set)[-MAX_SEEN:]
        with open(SEEN_FILE, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False)
    except Exception:
        pass

SEEN_LINKS = load_seen()

def remember_key(key: str) -> bool:
    if not key or key in SEEN_LINKS:
        return False
    if len(SEEN_LINKS) >= MAX_SEEN:
        # Eng eski yarmidan tozalash
        SEEN_LINKS.clear()
    SEEN_LINKS.add(key)
    save_seen(SEEN_LINKS)
    return True

# ==================== HEALTH CHECK (RENDER) ====================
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

def detect_topic_theme(title: str) -> tuple[str, str, str, str]:
    """Sarlavha mavzusiga qarab rang va kategoriya tanlaydi."""
    t = title.lower()
    if any(k in t for k in ["ai", "nvidia", "chip", "semiconductor", "apple", "microsoft", "tech", "tsmc", "amd"]):
        return "TECH & AI", "#0b132b", "#00d4ff", "#1c2541"
    if any(k in t for k in ["fed", "rate", "inflation", "powell", "cpi", "gdp", "treasury", "bond", "ecb"]):
        return "MAKROIQTISODIYOT", "#1b1a2e", "#f59e0b", "#2a2845"
    if any(k in t for k in ["oil", "gas", "energy", "opec", "brent", "crude"]):
        return "ENERGETIKA", "#14211a", "#22c55e", "#1f3529"
    if any(k in t for k in ["gold", "silver", "xau", "commodity", "metal"]):
        return "OLTIN & XOMASHYO", "#1f1a0d", "#fbbf24", "#332a14"
    if any(k in t for k in ["bitcoin", "crypto", "ethereum", "btc", "eth"]):
        return "KRIPTOVALYUTA", "#1a1026", "#a855f7", "#2b1940"
    if any(k in t for k in ["bank", "earnings", "profit", "revenue", "ipo", "dividend", "merger"]):
        return "KORPORATIV", "#0f172a", "#38bdf8", "#1e293b"
    return "MOLIYA & BOZOR", "#0e1117", "#10b981", "#1a2230"

def generate_themed_image(title: str, source: str) -> io.BytesIO | None:
    """Asl rasm bo'lmaganda, mavzuga mos dizayn bilan kartochka yaratadi."""
    try:
        category, bg_color, accent_color, card_color = detect_topic_theme(title)

        fig, ax = plt.subplots(figsize=(10, 5.2), facecolor=bg_color)
        ax.set_facecolor(bg_color)
        ax.set_xlim(0, 10)
        ax.set_ylim(0, 5.2)
        ax.axis("off")

        # Asosiy fon kartochka
        card = FancyBboxPatch(
            (0.4, 0.4), 9.2, 4.4,
            boxstyle="round,pad=0.1,rounding_size=0.25",
            linewidth=2, edgecolor=accent_color, facecolor=card_color
        )
        ax.add_patch(card)

        # Yuqori chap kategoriya yorlig'i
        badge = FancyBboxPatch(
            (0.8, 3.85), 3.4, 0.55,
            boxstyle="round,pad=0.05,rounding_size=0.12",
            linewidth=0, facecolor=accent_color
        )
        ax.add_patch(badge)
        ax.text(2.5, 4.12, category, color="#0b0f19", fontsize=11, fontweight="bold", ha="center", va="center")

        # Sarlavhani chiroyli o'rash
        wrapped = "\n".join(textwrap.wrap(title, width=42)[:4])
        ax.text(0.8, 2.35, wrapped, color="white", fontsize=17, fontweight="bold", ha="left", va="center", linespacing=1.45)

        # Pastki qism: Manba va vaqt
        ax.text(0.8, 0.85, f"Manba: {source}", color=accent_color, fontsize=12, fontweight="bold", ha="left", va="center")
        ax.text(9.2, 0.85, f"@{BRAND_NAME}  |  {get_tashkent_time()}", color="#cbd5e1", fontsize=10, ha="right", va="center")

        plt.tight_layout(pad=0.2)
        buf = io.BytesIO()
        plt.savefig(buf, format="png", dpi=130, facecolor=bg_color)
        buf.seek(0)
        plt.close(fig)
        return buf
    except Exception:
        return None

def summarize_with_gemini(source: str, title: str) -> str:
    if not GEMINI_API_KEY:
        return f"🔹 {title}"
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_API_KEY}"
        prompt = (
            "Quyidagi moliyaviy yangilikni o'zbek tilida (lotin yozuvida) 1-2 ta qisqa, aniq va tushunarli jumlada yoz. "
            "Ortiqcha kirish so'zlarisiz faqat mohiyatini ber.\n"
            f"Manba: {source}\n"
            f"Sarlavha: {title}"
        )
        resp = requests.post(url, json={"contents": [{"parts": [{"text": prompt}]}]}, timeout=12)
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
                return text
    except Exception:
        pass
    return f"🔹 {title}"

# ==================== MA'LUMOT YIG'ISH ====================
def fetch_finnhub_news() -> list[dict]:
    items = []
    if not FINNHUB_API_KEY:
        return items
    try:
        resp = requests.get(
            "https://finnhub.io/api/v1/news",
            params={"category": "general", "token": FINNHUB_API_KEY},
            timeout=10,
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
            resp = requests.get(feed_url, headers=headers, timeout=10)
            if resp.status_code != 200:
                continue
            root = ET.fromstring(resp.content)
            for item in root.findall(".//item")[:6]:
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                img_url = extract_rss_image(item)
                key = link or f"{source_name}:{title}"
                if title and remember_key(key):
                    items.append({"source": source_name, "title": title, "link": link, "image": img_url})
        except Exception:
            continue
    return items

# ==================== TEXNIK TAHLIL (/chart) ====================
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

    caption = f"📊 <b>#{html.escape(ticker)}</b> | Narx: <b>${price:.2f}</b> | RSI(14): <b>{rsi:.1f}</b>\n🕒 {get_tashkent_time()}"
    return buf, caption

# ==================== XAVFSIZ CAPTION YASASH ====================
def build_safe_caption(summary_text: str, source_name: str, link: str) -> str:
    safe_src = html.escape(source_name or "Manba")
    safe_link = html.escape(link.strip(), quote=True) if link else ""
    footer = f'\n\n🔗 <a href="{safe_link}"><b>Manba: {safe_src}</b></a>' if safe_link.startswith("http") else f"\n\n📌 <b>Manba: {safe_src}</b>"

    max_summary_len = 1000 - len(footer)
    safe_summary = html.escape(summary_text.strip())
    if len(safe_summary) > max_summary_len:
        safe_summary = safe_summary[: max_summary_len - 3].rstrip() + "..."
    return f"{safe_summary}{footer}"

# ==================== BOT LOGIKASI ====================
async def poll_news_job(context: ContextTypes.DEFAULT_TYPE):
    if not CHANNEL_ID:
        return
    fresh = fetch_finnhub_news() + fetch_rss_news()
    for entry in fresh[:10]:
        source_name = entry["source"]
        title = entry["title"]
        link = entry["link"]
        img_url = entry.get("image", "")

        summary_text = summarize_with_gemini(source_name, title)
        caption = build_safe_caption(summary_text, source_name, link)

        photo_to_send = None
        if img_url and img_url.startswith("http"):
            try:
                resp = requests.get(img_url, timeout=6, headers={"User-Agent": "Mozilla/5.0"})
                if resp.status_code == 200 and resp.headers.get("Content-Type", "").startswith("image"):
                    photo_to_send = io.BytesIO(resp.content)
            except Exception:
                photo_to_send = None

        if not photo_to_send:
            photo_to_send = generate_themed_image(title, source_name)

        try:
            if photo_to_send:
                await context.bot.send_photo(
                    chat_id=CHANNEL_ID,
                    photo=photo_to_send,
                    caption=caption,
                    parse_mode="HTML",
                )
            else:
                await context.bot.send_message(
                    chat_id=CHANNEL_ID,
                    text=caption,
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
        except Exception as e:
            print(f"Yuborishda xato: {e}")

        await asyncio.sleep(1.0)

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f"✅ <b>@{BRAND_NAME}</b> ishga tushdi. Yangiliklar avtomatik yuboriladi.",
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
