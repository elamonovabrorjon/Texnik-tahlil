import os
import io
import re
import json
import html
import asyncio
import logging
import threading
import textwrap
import xml.etree.ElementTree as ET
from http.server import HTTPServer, BaseHTTPRequestHandler
from datetime import datetime
import pytz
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
    ("Bloomberg", "https://news.google.com/rss/search?q=stock+market+OR+economy+OR+fed+OR+earnings+site:bloomberg.com&hl=en-US&gl=US&ceid=US:en"),
    ("WSJ", "https://feeds.a.dj.com/rss/RSSMarketsMain.xml"),
    ("Yahoo Finance", "https://feeds.finance.yahoo.com/rss/2.0/headline?s=NVDA,AAPL,MSFT,TSM,AMD,AVGO,PLTR,SPY,QQQ&region=US&lang=en-US"),
    ("CNBC", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664"),
    ("MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_realtimeheadlines"),
    ("Reuters", "https://news.google.com/rss/search?q=business+OR+markets+OR+stocks+site:reuters.com&hl=en-US&gl=US&ceid=US:en"),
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

def detect_topic_theme(title: str) -> tuple[str, str, str, str]:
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
    try:
        category, bg_color, accent_color, card_color = detect_topic_theme(title)

        fig, ax = plt.subplots(figsize=(10, 5.2), facecolor=bg_color)
        ax.set_facecolor(bg_color)
        ax.set_xlim(0, 10)
        ax.set_ylim(0, 5.2)
        ax.axis("off")

        card = FancyBboxPatch(
            (0.4, 0.4), 9.2, 4.4,
            boxstyle="round,pad=0.1,rounding_size=0.25",
            linewidth=2, edgecolor=accent_color, facecolor=card_color
        )
        ax.add_patch(card)

        badge = FancyBboxPatch(
            (0.8, 3.85), 3.4, 0.55,
            boxstyle="round,pad=0.05,rounding_size=0.12",
            linewidth=0, facecolor=accent_color
        )
        ax.add_patch(badge)
        ax.text(2.5, 4.12, category, color="#0b0f19", fontsize=11, fontweight="bold", ha="center", va="center")

        wrapped = "\n".join(textwrap.wrap(title, width=42)[:4])
        ax.text(0.8, 2.35, wrapped, color="white", fontsize=17, fontweight="bold", ha="left", va="center", linespacing=1.45)

        ax.text(0.8, 0.85, f"Manba: {source}", color=accent_color, fontsize=12, fontweight="bold", ha="left", va="center")
        ax.text(9.2, 0.85, f"@{BRAND_NAME}  |  {get_tashkent_time()}", color="#cbd5e1", fontsize=10, ha="right", va="center")

        plt.tight_layout(pad=0.2)
        buf = io.BytesIO()
        plt.savefig(buf, format="png", dpi=130, facecolor=bg_color)
        buf.seek(0)
        plt.close(fig)
        return buf
    except Exception as exc:
        logger.warning("Rasm yaratishda xato: %s", exc)
        return None

def filter_financial_news(title: str) -> bool:
    ignore_words = [
        "war", "attack", "kill", "army", "military", "border", "refugee",
        "election", "politics", "president", "scandal", "crime", "murder",
        "sport", "football", "movie", "concert", "weather"
    ]
    t = title.lower()
    if any(w in t for w in ignore_words):
        return False

    finance_keywords = [
        "stock", "market", "economy", "fed", "rate", "inflation", "earnings",
        "profit", "revenue", "billion", "million", "invest", "analyst",
        "wall street", "share", "dividend", "ipo", "tech", "ai", "apple",
        "microsoft", "nvidia", "gold", "oil", "crypto", "bitcoin", "bank",
        "futures", "nasdaq", "s&p", "dow", "treasury", "bond"
    ]
    return any(w in t for w in finance_keywords)

def fallback_uz_comment(source: str, title: str, description: str = "") -> str:
    if description:
        short = description[:260].rstrip()
        if len(description) > 260:
            short += "..."
        return short
    return f"Sarlavha bo'yicha tahlil: {title} ({source})."

def summarize_with_gemini(source: str, title: str, description: str = "") -> str:
    if not GEMINI_API_KEY:
        logger.warning("GEMINI_API_KEY topilmadi, zaxira matn ishlatilmoqda")
        return fallback_uz_comment(source, title, description)

    models = ["gemini-3.5-flash-lite", "gemini-2.5-flash-lite"]
    context_block = f"\nQisqacha matn: {description}" if description else ""
    prompt = (
        "Quyidagi moliyaviy yangilikning ichidagi asosiy mazmunni o'zbek tilida (lotin yozuvida) "
        "2-3 ta qisqa, aniq va investorlar uchun tushunarli gap bilan tushuntirib ber. "
        "Kategoriya nomini takrorlama. Nima bo'lgani, sabab/raqamlar va bozorga ta'sirini yoz. "
        "Kirish so'zlari yozma.\n"
        f"Manba: {source}\n"
        f"Sarlavha: {title}{context_block}"
    )

    for model_name in models:
        try:
            url = (
                "https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model_name}:generateContent?key={GEMINI_API_KEY}"
            )
            resp = requests.post(
                url,
                json={"contents": [{"parts": [{"text": prompt}]}]},
                timeout=20,
            )
            if resp.status_code == 404:
                logger.warning("Gemini model topilmadi (%s), keyingisiga o'tilmoqda", model_name)
                continue
            if resp.status_code != 200:
                logger.warning("Gemini API xato (%s) [%s]: %s", resp.status_code, model_name, resp.text[:250])
                continue

            data = resp.json()
            parts = (
                data.get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [])
            )
            text = " ".join(p.get("text", "").strip() for p in parts if p.get("text")).strip()
            if text:
                return text
        except Exception as exc:
            logger.warning("Gemini so'rovida istisno [%s]: %s", model_name, exc)

    return fallback_uz_comment(source, title, description)

def build_caption(source_name: str, title: str, summary_text: str, link: str) -> str:
    safe_title = html.escape(title.strip())
    safe_src = html.escape(source_name or "Manba")
    safe_link = html.escape(link.strip(), quote=True) if link else ""
    safe_summary = html.escape(summary_text.strip()) if summary_text else ""

    summary_part = f"\n\n<b>Izoh:</b> {safe_summary}" if safe_summary else ""
    footer = (
        f'\n\n🔗 <a href="{safe_link}"><b>Manba: {safe_src}</b></a>'
        if safe_link.startswith("http")
        else f"\n\n📌 <b>Manba: {safe_src}</b>"
    )

    caption = f"<b>{safe_title}</b>{summary_part}{footer}"
    if len(caption) > 1000:
        allowed_summary = max(120, 950 - len(safe_title) - len(footer))
        trimmed = html.escape(summary_text.strip()[:allowed_summary]) + "..."
        caption = f"<b>{safe_title}</b>\n\n<b>Izoh:</b> {trimmed}{footer}"
    return caption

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
                desc = clean_html(str(row.get("summary", "")).strip())
                link = str(row.get("url", "")).strip()
                src = str(row.get("source", "Finnhub")).strip()
                img_url = str(row.get("image", "")).strip()
                key = str(row.get("id") or link or title)
                if title and filter_financial_news(title) and remember_key(key):
                    items.append({
                        "source": src,
                        "title": title,
                        "description": desc,
                        "link": link,
                        "image": img_url,
                    })
    except Exception as exc:
        logger.warning("Finnhub xato: %s", exc)
    return items

def fetch_rss_news() -> list[dict]:
    items = []
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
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
                    items.append({
                        "source": source_name,
                        "title": title,
                        "description": desc,
                        "link": link,
                        "image": img_url,
                    })
        except Exception as exc:
            logger.warning("RSS xato (%s): %s", source_name, exc)
            continue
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

        summary_text = await asyncio.to_thread(summarize_with_gemini, source_name, title, description)
        caption = build_caption(source_name, title, summary_text, link)

        photo_to_send = None
        if img_url and img_url.startswith("http"):
            try:
                resp = requests.get(img_url, timeout=5, headers={"User-Agent": "Mozilla/5.0"})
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
        except Exception as exc:
            logger.warning("Kanalga yuborishda xato: %s", exc)

        await asyncio.sleep(1.0)

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message:
        await update.message.reply_text(f"✅ @{BRAND_NAME} ishga tushdi.", parse_mode="HTML")
    await poll_news_job(context)

def main():
    if not TELEGRAM_TOKEN:
        raise ValueError("TELEGRAM_BOT_TOKEN topilmadi! Render Environment Variables-ga kiriting.")

    threading.Thread(target=run_health_server, daemon=True).start()

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    app = Application.builder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))

    if app.job_queue:
        app.job_queue.run_repeating(poll_news_job, interval=300, first=5)
    else:
        logger.warning("JobQueue faol emas! python-telegram-bot[job-queue] o'rnatilganini tekshiring.")

    logger.info("Bot polling rejimida ishga tushmoqda...")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
