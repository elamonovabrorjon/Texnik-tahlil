import os
import io
import re
import json
import html
import hashlib
import asyncio
import logging
import threading
import textwrap
import xml.etree.ElementTree as ET
from http.server import HTTPServer, BaseHTTPRequestHandler
from datetime import datetime
import pytz
import numpy as np
import pandas as pd
import yfinance as yf
import requests
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch

# ==================== LOGLASH ====================
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("bbloomberg_uz")

# ==================== SOZLAMALAR ====================
TELEGRAM_TOKEN = (os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_TOKEN") or "").strip()
CHANNEL_ID = (os.getenv("CHANNEL_ID") or "@bbloomberg_uz").strip()
GEMINI_API_KEY = (os.getenv("GEMINI_API_KEY") or "").strip()
FINNHUB_API_KEY = (os.getenv("FINNHUB_API_KEY") or "").strip()

BRAND_NAME = "bbloomberg_uz"
TASHKENT_TZ = pytz.timezone("Asia/Tashkent")

DEFAULT_RSS_FEEDS = [
    ("Bloomberg", "https://news.google.com/rss/search?q=stock+market+OR+economy+OR+fed+OR+earnings+OR+bitcoin+OR+crypto+OR+sec+OR+insider+site:bloomberg.com&hl=en-US&gl=US&ceid=US:en"),
    ("WSJ", "https://feeds.a.dj.com/rss/RSSMarketsMain.xml"),
    ("Yahoo Finance", "https://feeds.finance.yahoo.com/rss/2.0/headline?s=NVDA,AAPL,MSFT,TSM,AMD,AVGO,PLTR,SPY,QQQ,BTC-USD,ETH-USD,SOL-USD&region=US&lang=en-US"),
    ("CNBC", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664"),
    ("Reuters", "https://news.google.com/rss/search?q=business+OR+markets+OR+stocks+OR+crypto+site:reuters.com&hl=en-US&gl=US&ceid=US:en"),
]

# Kalit so'z -> aniq ticker (faqat matnda uchraganda ishlaydi)
ENTITY_TICKER_MAP = [
    (r"\bnvidia\b|\bnvda\b", "NVDA"),
    (r"\bapple\b|\baapl\b|\biphone\b", "AAPL"),
    (r"\bmicrosoft\b|\bmsft\b|\bcopilot\b", "MSFT"),
    (r"\btesla\b|\btsla\b", "TSLA"),
    (r"\bamazon\b|\bamzn\b|\baws\b", "AMZN"),
    (r"\bmeta\b|\binstagram\b|\bwhatsapp\b", "META"),
    (r"\bgoogle\b|\balphabet\b|\bgoogl\b", "GOOGL"),
    (r"\bamd\b|\bradeon\b", "AMD"),
    (r"\bbroadcom\b|\bavgo\b", "AVGO"),
    (r"\bpalantir\b|\bpltr\b", "PLTR"),
    (r"\btsmc\b|\btaiwan semiconductor\b", "TSM"),
    (r"\bcoinbase\b|\bcoin\b", "COIN"),
    (r"\bmicrostrategy\b|\bmstr\b", "MSTR"),
    (r"\bbitcoin\b|\bbtc\b", "BTC-USD"),
    (r"\bethereum\b|\beth\b", "ETH-USD"),
    (r"\bsolana\b|\bsol\b", "SOL-USD"),
    (r"\bgold\b|\bxau\b", "GLD"),
    (r"\boil\b|\bbrent\b|\bcrude\b|\bwti\b", "USO"),
    (r"\bnasdaq\b|\bqqq\b", "QQQ"),
    (r"\bs&p\s*500\b|\bspy\b", "SPY"),
]

SEEN_FILE = "seen_news.json"
MAX_SEEN = 3000

# ==================== TAKRORLANMASLIK ====================
def load_seen() -> set:
    if os.path.exists(SEEN_FILE):
        try:
            with open(SEEN_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    return set(data)
        except Exception as exc:
            logger.warning("seen_news.json o'qilmadi: %s", exc)
    return set()

def save_seen(seen_set: set):
    try:
        items = list(seen_set)[-MAX_SEEN:]
        with open(SEEN_FILE, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False)
    except Exception as exc:
        logger.warning("seen_news.json saqlanmadi: %s", exc)

SEEN_LINKS = load_seen()

def remember_key(key: str) -> bool:
    if not key or key in SEEN_LINKS:
        return False
    if len(SEEN_LINKS) >= MAX_SEEN:
        SEEN_LINKS.clear()
    SEEN_LINKS.add(key)
    save_seen(SEEN_LINKS)
    return True

# ==================== HEALTH SERVER ====================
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
    logger.info("Health server %s-portda ishga tushdi", port)
    server.serve_forever()

# ==================== YORDAMCHI FUNKSIYALAR ====================
def get_tashkent_time() -> str:
    return datetime.now(TASHKENT_TZ).strftime("%d.%m.%Y | %H:%M")

def clean_html(raw_text: str) -> str:
    if not raw_text:
        return ""
    text = re.sub(r"<[^>]+>", " ", raw_text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()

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

# ==================== ANIQ TICKER VA TEXNIK TAHLIL ====================
def detect_matched_ticker(text: str) -> str | None:
    """Faqat yangilik matnida aniq uchragan aktivni qaytaradi; bo'lmasa None."""
    low = (text or "").lower()
    for pattern, symbol in ENTITY_TICKER_MAP:
        if re.search(pattern, low):
            return symbol
    return None

def is_equity_symbol(symbol: str | None) -> bool:
    if not symbol:
        return False
    return not symbol.endswith("-USD") and symbol not in {"GLD", "USO", "QQQ", "SPY"}

def get_technical_series(ticker_symbol: str) -> dict | None:
    try:
        df = yf.Ticker(ticker_symbol).history(period="3mo", interval="1d")
        if df is None or len(df) < 25:
            return None

        close = df["Close"].dropna()
        ema20 = close.ewm(span=20, adjust=False).mean()
        ema50 = close.ewm(span=50, adjust=False).mean()

        delta = close.diff()
        gain = delta.clip(lower=0).rolling(window=14).mean()
        loss = (-delta.clip(upper=0)).rolling(window=14).mean()
        rs = gain / loss.replace(0, np.nan)
        rsi = 100 - (100 / (1 + rs))

        price = float(close.iloc[-1])
        e20 = float(ema20.iloc[-1])
        r14 = float(rsi.iloc[-1]) if not np.isnan(rsi.iloc[-1]) else 50.0
        trend = "BULLISH" if price >= e20 else "BEARISH"

        return {
            "symbol": ticker_symbol,
            "close": close.tail(45),
            "ema20": ema20.tail(45),
            "ema50": ema50.tail(45),
            "rsi": rsi.tail(45).fillna(50.0),
            "price": round(price, 2),
            "ema20_val": round(e20, 2),
            "rsi_val": round(r14, 1),
            "trend": trend,
        }
    except Exception as exc:
        logger.warning("yfinance xato [%s]: %s", ticker_symbol, exc)
        return None

def fetch_finnhub_insider_summary(symbol: str | None) -> str:
    if not FINNHUB_API_KEY or not is_equity_symbol(symbol):
        return ""
    try:
        resp = requests.get(
            "https://finnhub.io/api/v1/stock/insider-transactions",
            params={"symbol": symbol, "token": FINNHUB_API_KEY},
            timeout=8,
        )
        if resp.status_code != 200:
            return ""
        data = resp.json().get("data") or []
        if not data:
            return ""
        row = data[0]
        name = row.get("name") or "Insider"
        change = row.get("change") or 0
        code = row.get("transactionCode") or ""
        return f"{symbol} insider ({name}): code {code}, change {change}"
    except Exception:
        return ""

# ==================== MAVZUGA MOS VIZUAL ====================
def detect_topic_theme(title: str) -> dict:
    t = (title or "").lower()
    if any(k in t for k in ["bitcoin", "btc", "crypto", "ethereum", "eth", "solana", "sol", "coinbase", "xrp"]):
        return {"tag": "CRYPTO", "bg": "#140d24", "card": "#23163d", "accent": "#a855f7"}
    if any(k in t for k in ["tesla", "ev", "musk"]):
        return {"tag": "TESLA / EV", "bg": "#1c1308", "card": "#33220d", "accent": "#eab308"}
    if any(k in t for k in ["nvidia", "nvda", "chip", "semiconductor", "ai", "amd", "tsmc", "avgo"]):
        return {"tag": "CHIPS & AI", "bg": "#081224", "card": "#102342", "accent": "#00d4ff"}
    if any(k in t for k in ["apple", "aapl", "microsoft", "msft", "meta", "google", "amzn"]):
        return {"tag": "BIG TECH", "bg": "#0b1520", "card": "#152638", "accent": "#38bdf8"}
    if any(k in t for k in ["fed", "rate", "inflation", "powell", "cpi", "treasury", "bond"]):
        return {"tag": "FED & MACRO", "bg": "#1a140b", "card": "#2e2212", "accent": "#f59e0b"}
    if any(k in t for k in ["oil", "gas", "opec", "brent", "crude"]):
        return {"tag": "ENERGY", "bg": "#0b1d14", "card": "#143324", "accent": "#22c55e"}
    if any(k in t for k in ["gold", "silver", "xau", "commodity", "metal"]):
        return {"tag": "GOLD", "bg": "#1e1808", "card": "#362b0e", "accent": "#fbbf24"}
    return {"tag": "MARKETS", "bg": "#0d1117", "card": "#161d29", "accent": "#10b981"}

def generate_tech_chart_image(title: str, description: str, source: str) -> io.BytesIO | None:
    """Faqat matnda aniq topilgan aktiv uchun EMA/RSI chizadi; aks holda None qaytaradi."""
    symbol = detect_matched_ticker(f"{title} {description}")
    if not symbol:
        return None
    tech = get_technical_series(symbol)
    if tech is None:
        return None

    try:
        theme = detect_topic_theme(title)
        fig = plt.figure(figsize=(10, 6.0), facecolor=theme["bg"])
        gs = fig.add_gridspec(
            3, 1, height_ratios=[1.1, 2.8, 1.3],
            hspace=0.28, left=0.07, right=0.95, top=0.92, bottom=0.10
        )

        ax_top = fig.add_subplot(gs[0])
        ax_top.set_facecolor(theme["card"])
        ax_top.set_xlim(0, 10)
        ax_top.set_ylim(0, 2)
        ax_top.axis("off")
        ax_top.add_patch(
            FancyBboxPatch(
                (0.1, 0.25), 2.3, 1.4,
                boxstyle="round,pad=0.05,rounding_size=0.2",
                linewidth=0, facecolor=theme["accent"]
            )
        )
        ax_top.text(1.25, 0.95, f"{theme['tag']} | {symbol}", color="#080c10", fontsize=10, fontweight="bold", ha="center", va="center")
        wrapped = "\n".join(textwrap.wrap(title, width=54)[:2])
        ax_top.text(2.6, 0.95, wrapped, color="white", fontsize=11.5, fontweight="bold", ha="left", va="center")

        ax_p = fig.add_subplot(gs[1])
        ax_p.set_facecolor(theme["card"])
        ax_rsi = fig.add_subplot(gs[2], sharex=ax_p)
        ax_rsi.set_facecolor(theme["card"])

        idx = np.arange(len(tech["close"]))
        ax_p.plot(idx, tech["close"].values, color="white", lw=2.0, label=f"{symbol} Close (${tech['price']})")
        ax_p.plot(idx, tech["ema20"].values, color=theme["accent"], lw=1.6, linestyle="--", label=f"EMA20 (${tech['ema20_val']})")
        ax_p.plot(idx, tech["ema50"].values, color="#f97316", lw=1.4, label="EMA50")
        ax_p.legend(loc="upper left", frameon=False, labelcolor="white", fontsize=8.5, ncol=3)
        ax_p.tick_params(colors="#94a3b8", labelsize=8)
        ax_p.grid(alpha=0.15, color="#cbd5e1")

        ax_rsi.plot(idx, tech["rsi"].values, color="#c084fc", lw=1.8, label=f"RSI(14): {tech['rsi_val']} ({tech['trend']})")
        ax_rsi.axhline(70, color="#ef4444", lw=0.9, linestyle=":")
        ax_rsi.axhline(30, color="#22c55e", lw=0.9, linestyle=":")
        ax_rsi.set_ylim(15, 85)
        ax_rsi.legend(loc="upper left", frameon=False, labelcolor="white", fontsize=8.5)
        ax_rsi.tick_params(colors="#94a3b8", labelsize=8)
        ax_rsi.grid(alpha=0.15, color="#cbd5e1")

        fig.text(0.07, 0.03, f"Source: {source}  |  @{BRAND_NAME}", color=theme["accent"], fontsize=9.5, fontweight="bold")
        fig.text(0.95, 0.03, get_tashkent_time(), color="#94a3b8", fontsize=9, ha="right")

        buf = io.BytesIO()
        plt.savefig(buf, format="png", dpi=135, facecolor=theme["bg"])
        buf.seek(0)
        plt.close(fig)
        return buf
    except Exception as exc:
        logger.warning("Grafik yaratishda xato: %s", exc)
        return None

def generate_topic_card_image(title: str, source: str) -> io.BytesIO | None:
    """Konkret ticker bo'lmagan makro/geopolitik/umumiy xabarlar uchun mavzuga mos karta."""
    try:
        theme = detect_topic_theme(title)
        seed = int(hashlib.md5(title.encode("utf-8")).hexdigest()[:8], 16)
        rng = np.random.default_rng(seed)

        fig, ax = plt.subplots(figsize=(10, 5.2), facecolor=theme["bg"])
        ax.set_facecolor(theme["bg"])
        ax.set_xlim(0, 10)
        ax.set_ylim(0, 5.2)
        ax.axis("off")

        ax.add_patch(
            FancyBboxPatch(
                (0.35, 0.35), 9.3, 4.5,
                boxstyle="round,pad=0.06,rounding_size=0.22",
                linewidth=1.6, edgecolor=theme["accent"], facecolor=theme["card"]
            )
        )
        ax.add_patch(
            FancyBboxPatch(
                (0.75, 3.95), 2.5, 0.5,
                boxstyle="round,pad=0.04,rounding_size=0.12",
                linewidth=0, facecolor=theme["accent"]
            )
        )
        ax.text(2.0, 4.2, theme["tag"], color="#080c10", fontsize=11, fontweight="bold", ha="center", va="center")

        wrapped = "\n".join(textwrap.wrap(title, width=44)[:3])
        ax.text(0.75, 3.45, wrapped, color="white", fontsize=16, fontweight="bold", ha="left", va="top", linespacing=1.35)

        chart_ax = fig.add_axes([0.08, 0.14, 0.84, 0.25])
        chart_ax.set_facecolor("none")
        for spine in chart_ax.spines.values():
            spine.set_visible(False)
        chart_ax.tick_params(left=False, bottom=False, labelleft=False, labelbottom=False)
        x = np.arange(28)
        y = 100 + rng.normal(0.1, 0.6, size=28).cumsum()
        chart_ax.plot(x, y, color=theme["accent"], lw=2.4)
        chart_ax.fill_between(x, y, y.min() - 1.5, color=theme["accent"], alpha=0.18)

        ax.text(0.75, 0.55, f"Source: {source}", color=theme["accent"], fontsize=10.5, fontweight="bold", ha="left", va="center")
        ax.text(9.25, 0.55, f"@{BRAND_NAME}  |  {get_tashkent_time()}", color="#cbd5e1", fontsize=9.5, ha="right", va="center")

        buf = io.BytesIO()
        plt.savefig(buf, format="png", dpi=130, facecolor=theme["bg"])
        buf.seek(0)
        plt.close(fig)
        return buf
    except Exception as exc:
        logger.warning("Karta yaratishda xato: %s", exc)
        return None

# ==================== FILTR VA GEMINI ====================
def filter_financial_news(title: str) -> bool:
    ignore_words = ["war", "attack", "kill", "army", "military", "border", "refugee", "election", "scandal", "crime", "murder", "sport", "football"]
    t = title.lower()
    if any(w in t for w in ignore_words):
        return False
    finance_keywords = [
        "stock", "market", "economy", "fed", "rate", "inflation", "earnings", "profit",
        "revenue", "billion", "million", "invest", "analyst", "share", "dividend",
        "ipo", "tech", "ai", "apple", "microsoft", "nvidia", "gold", "oil", "crypto",
        "bitcoin", "ethereum", "solana", "bank", "sec", "insider", "tesla", "amazon", "meta", "treasury"
    ]
    return any(w in t for w in finance_keywords)

def fallback_uz_comment(source: str, title: str, description: str = "") -> str:
    if description:
        short = description[:260].rstrip()
        return short + ("..." if len(description) > 260 else "")
    return f"Qisqa tahlil: {title} ({source})."

def summarize_with_gemini(source: str, title: str, description: str = "") -> tuple[str, str]:
    symbol = detect_matched_ticker(f"{title} {description}")
    insider_note = fetch_finnhub_insider_summary(symbol)

    if not GEMINI_API_KEY:
        uz = fallback_uz_comment(source, title, description)
        if insider_note:
            uz = f"{uz} ({insider_note})"
        return title[:180], uz

    models = ["gemini-3.5-flash-lite", "gemini-2.5-flash-lite"]
    context_block = f"\nSummary: {description}" if description else ""
    insider_block = f"\nInsider context: {insider_note}" if insider_note else ""
    prompt = (
        "Return STRICT JSON with two keys:\n"
        '1. "en": 1-2 short English sentences summarizing what happened.\n'
        '2. "uz": 2-3 clear Uzbek (Latin) sentences explaining why it matters, key numbers, and market impact.\n'
        "No markdown fences, no extra text.\n"
        f"Source: {source}\nTitle: {title}{context_block}{insider_block}"
    )

    for model_name in models:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
            resp = requests.post(url, json={"contents": [{"parts": [{"text": prompt}]}]}, timeout=20)
            if resp.status_code != 200:
                continue
            data = resp.json()
            parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
            raw = " ".join(p.get("text", "").strip() for p in parts if p.get("text")).strip()
            raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw).strip()
            parsed = json.loads(raw)
            en_text = str(parsed.get("en") or title).strip()
            uz_text = str(parsed.get("uz") or fallback_uz_comment(source, title, description)).strip()
            return en_text, uz_text
        except Exception as exc:
            logger.warning("Gemini xato [%s]: %s", model_name, exc)

    return title[:180], fallback_uz_comment(source, title, description)

def build_caption(source_name: str, en_text: str, uz_text: str, link: str) -> str:
    safe_en = html.escape(en_text.strip())
    safe_uz = html.escape(uz_text.strip())
    safe_src = html.escape(source_name or "Source")
    safe_link = html.escape(link.strip(), quote=True) if link else ""

    footer = (
        f'\n\n🔗 <a href="{safe_link}"><b>Manba: {safe_src}</b></a>'
        if safe_link.startswith("http")
        else f"\n\n📌 <b>Manba: {safe_src}</b>"
    )
    caption = f"<b>{safe_en}</b>\n\n<b>Izoh:</b> {safe_uz}{footer}"
    if len(caption) > 1000:
        allowed_uz = max(120, 950 - len(safe_en) - len(footer))
        trimmed_uz = html.escape(uz_text.strip()[:allowed_uz]) + "..."
        caption = f"<b>{safe_en}</b>\n\n<b>Izoh:</b> {trimmed_uz}{footer}"
    return caption

# ==================== MA'LUMOT YIG'ISH ====================
def fetch_finnhub_news() -> list[dict]:
    items = []
    if not FINNHUB_API_KEY:
        return items
    try:
        resp = requests.get("https://finnhub.io/api/v1/news", params={"category": "general", "token": FINNHUB_API_KEY}, timeout=10)
        if resp.status_code == 200 and isinstance(resp.json(), list):
            for row in resp.json()[:15]:
                title = str(row.get("headline", "")).strip()
                desc = clean_html(str(row.get("summary", "")).strip())
                link = str(row.get("url", "")).strip()
                src = str(row.get("source", "Finnhub")).strip()
                img_url = str(row.get("image", "")).strip()
                key = str(row.get("id") or link or title)
                if title and filter_financial_news(title) and remember_key(key):
                    items.append({"source": src, "title": title, "description": desc, "link": link, "image": img_url})
    except Exception as exc:
        logger.warning("Finnhub xato: %s", exc)
    return items

def fetch_rss_news() -> list[dict]:
    items = []
    headers = {"User-Agent": "Mozilla/5.0"}
    for source_name, feed_url in DEFAULT_RSS_FEEDS:
        try:
            resp = requests.get(feed_url, headers=headers, timeout=10)
            if resp.status_code != 200:
                continue
            root = ET.fromstring(resp.content)
            for item in root.findall(".//item")[:5]:
                title = (item.findtext("title") or "").strip()
                desc = clean_html(item.findtext("description") or "")
                link = (item.findtext("link") or "").strip()
                if not title or not filter_financial_news(title):
                    continue
                img_url = extract_rss_image(item)
                key = link or f"{source_name}:{title}"
                if remember_key(key):
                    items.append({"source": source_name, "title": title, "description": desc, "link": link, "image": img_url})
        except Exception as exc:
            logger.warning("RSS xato (%s): %s", source_name, exc)
    return items

# ==================== BOT ASOSIY QISMI ====================
async def poll_news_job(context: ContextTypes.DEFAULT_TYPE):
    if not CHANNEL_ID:
        return
    fresh = fetch_finnhub_news() + fetch_rss_news()
    for entry in fresh[:8]:
        source_name = entry["source"]
        title = entry["title"]
        description = entry.get("description", "")
        link = entry["link"]
        img_url = entry.get("image", "")

        en_text, uz_text = await asyncio.to_thread(summarize_with_gemini, source_name, title, description)
        caption = build_caption(source_name, en_text, uz_text, link)

        # 1) Avval matnda aniq uchragan aktiv uchun EMA/RSI grafik
        photo_to_send = await asyncio.to_thread(generate_tech_chart_image, title, description, source_name)

        # 2) Bo'lmasa RSS/Finnhub real rasmi
        if not photo_to_send and img_url and img_url.startswith("http"):
            try:
                resp = requests.get(img_url, timeout=5, headers={"User-Agent": "Mozilla/5.0"})
                if resp.status_code == 200 and resp.headers.get("Content-Type", "").startswith("image"):
                    photo_to_send = io.BytesIO(resp.content)
            except Exception:
                photo_to_send = None

        # 3) Oxirida mavzuga mos karta (Apple/NVDA tiqilmaydi)
        if not photo_to_send:
            photo_to_send = await asyncio.to_thread(generate_topic_card_image, title, source_name)

        try:
            if photo_to_send:
                await context.bot.send_photo(chat_id=CHANNEL_ID, photo=photo_to_send, caption=caption, parse_mode="HTML")
            else:
                await context.bot.send_message(chat_id=CHANNEL_ID, text=caption, parse_mode="HTML", disable_web_page_preview=True)
        except Exception as exc:
            logger.warning("Kanalga yuborishda xato: %s", exc)

        await asyncio.sleep(1.0)

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message:
        await update.message.reply_text(f"✅ @{BRAND_NAME} ishga tushdi.", parse_mode="HTML")
    await poll_news_job(context)

def main():
    if not TELEGRAM_TOKEN:
        raise ValueError("TELEGRAM_BOT_TOKEN topilmadi!")

    threading.Thread(target=run_health_server, daemon=True).start()

    app = Application.builder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))

    if app.job_queue:
        app.job_queue.run_repeating(poll_news_job, interval=300, first=5)

    logger.info("Bot polling rejimida ishga tushmoqda...")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
