import os
import io
import html
import time
import asyncio
import logging
import threading
import re
import textwrap
import xml.etree.ElementTree as ET
from datetime import datetime
import pytz
import requests
import numpy as np
import yfinance as yf
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from PIL import Image, ImageDraw, ImageFont
from flask import Flask
from telegram.ext import ApplicationBuilder

logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)

BOT_TOKEN = os.getenv('BOT_TOKEN')
CHANNEL_ID = os.getenv('CHANNEL_ID')
FINNHUB_API_KEY = os.getenv('FINNHUB_API_KEY')
PIXABAY_API_KEY = os.getenv('PIXABAY_API_KEY', '')
TASHKENT_TZ = pytz.timezone('Asia/Tashkent')

def get_tashkent_time():
    now = datetime.now(TASHKENT_TZ)
    return now.strftime("%d.%m.%Y | %H:%M (Asia/Tashkent)")

def clean_html(text):
    if not text:
        return ""
    text = html.unescape(str(text))
    text = re.sub(r'<.*?>', '', text)
    return re.sub(r'\s+', ' ', text).strip()

def escape_md(text):
    if not text:
        return ""
    return re.sub(r'([_*`\[])', r'\\\1', text)

def sanitize_url(url):
    if not url:
        return ""
    url = url.strip()
    if url.startswith(("http://", "https://")):
        return url.replace(")", "%29")
    return ""

def get_crypto_news_rss():
    url = "https://cointelegraph.com/rss"
    try:
        r = requests.get(url, timeout=12)
        root = ET.fromstring(r.text)
        items = []
        for item in root.findall('.//item'):
            title = clean_html(item.find('title').text) if item.find('title') is not None else ""
            desc = clean_html(item.find('description').text) if item.find('description') is not None else ""
            link = item.find('link').text.strip() if (item.find('link') is not None and item.find('link').text) else ""
            items.append({
                'title': title, 'description': desc, 'link': link,
                'source': 'CoinTelegraph', 'category': 'crypto'
            })
        return items
    except Exception as e:
        logging.error(f"Crypto RSS error: {e}")
        return []

def get_finnhub_news():
    if not FINNHUB_API_KEY:
        return []
    url = f"https://finnhub.io/api/v1/news?category=general&token={FINNHUB_API_KEY}"
    try:
        r = requests.get(url, timeout=12)
        data = r.json()
        if not isinstance(data, list):
            return []
        articles = []
        for item in data:
            if not isinstance(item, dict):
                continue
            summary = clean_html(item.get('summary', '')) or clean_html(item.get('headline', ''))
            articles.append({
                'title': clean_html(item.get('headline', '')),
                'link': (item.get('url') or '').strip(),
                'description': summary,
                'source': item.get('source', 'Finnhub'),
                'category': 'stocks'
            })
        return articles
    except Exception as e:
        logging.error(f"Finnhub error: {e}")
        return []

def filter_financial_news(articles):
    excluded_keywords = [
        'war', 'conflict', 'drills', 'military', 'missile', 'condemns',
        'crime', 'accident', 'murder', 'death', 'rape', 'scandal', 'election'
    ]
    target_keywords = [
        'stock', 'market', 'crypto', 'bitcoin', 'ethereum', 'fed', 'interest',
        'inflation', 'economy', 'revenue', 'profit', 'tech', 'apple', 'nvidia',
        'google', 'microsoft', 'tesla', 'meta', 'amazon', 'roblox', 'earnings', 'ai'
    ]
    filtered = []
    seen_titles = set()
    for art in articles:
        text = (art['title'] + " " + art['description']).lower()
        if any(kw in text for kw in excluded_keywords):
            continue
        if not any(kw in text for kw in target_keywords):
            continue
        title_clean = art['title'].strip()
        if not title_clean or title_clean in seen_titles:
            continue
        seen_titles.add(title_clean)
        filtered.append(art)
    return filtered

def call_llm(prompt, retries=2):
    url = "https://text.pollinations.ai/"
    for attempt in range(retries + 1):
        try:
            payload = {
                'messages': [{'role': 'user', 'content': prompt}],
                'model': 'openai',
                'seed': int(time.time() * 1000) % 100000
            }
            r = requests.post(url, json=payload, timeout=35)
            if r.status_code == 200 and r.text.strip():
                txt = clean_html(r.text.strip())
                if "pollinations" not in txt.lower() and len(txt) > 5:
                    return txt
        except Exception as e:
            logging.warning(f"LLM attempt {attempt+1} failed: {e}")
        time.sleep(2)
    return ""

def translate_my_memory(text, source="en", target="uz"):
    try:
        r = requests.get(
            "https://api.mymemory.translated.net/get",
            params={"q": text[:500], "langpair": f"{source}|{target}"},
            timeout=12,
        )
        data = r.json()
        translated = clean_html(data.get("responseData", {}).get("translatedText", ""))
        if translated and "MYMEMORY WARNING" not in translated.upper():
            return translated
    except Exception as e:
        logging.warning(f"MyMemory error: {e}")
    return ""

def summarize_english_news(title, desc):
    raw = f"{title}. {desc}".strip()
    prompt = (
        "Summarize this financial news in 1-2 crisp, professional English sentences. "
        "No intro text, no markdown.\n\n" + raw[:1000]
    )
    res = call_llm(prompt)
    return res if res else raw[:260]

def translate_summary_to_uzbek(eng_text):
    prompt = (
        "Translate this financial news summary into natural, accurate Uzbek (Latin script) "
        "for a Telegram finance channel. Return ONLY the Uzbek translation.\n\n" + eng_text[:1000]
    )
    res = call_llm(prompt)
    if res and res.strip().lower() != eng_text.strip().lower():
        return res
    return translate_my_memory(eng_text, "en", "uz")

def generate_market_impact_analysis(title, desc):
    raw = f"{title}. {desc}".strip()
    prompt = (
        "You are a senior equity & crypto market analyst. Analyze this news strictly in UZBEK (Latin script).\n"
        "Use this exact structure (concise, no fluff):\n"
        "Kayfiyat: Ijobiy / Salbiy / Neytral\n"
        "Asosiy ta'sir: [qaysi aktiv/kompaniyaga va nima uchun]\n"
        "Foyda ko'rishi mumkin: [tickerlar va sabab]\n"
        "Bosim ostida qolishi mumkin: [tickerlar va sabab]\n"
        "Xulosa: [1 gap]\n\n"
        "News:\n" + raw[:1100]
    )
    res = call_llm(prompt)
    bad_markers = ["mavjud emas", "tahlil qilinmoqda", "not available", "cannot analyze"]
    if not res or any(m in res.lower() for m in bad_markers):
        return ""
    return res

def _bytes_to_jpeg(raw_bytes):
    img = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
    img = img.resize((1280, 720), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=92)
    return out.getvalue()

def add_timestamp_to_image(raw_bytes, timestamp_str):
    img = Image.open(io.BytesIO(raw_bytes)).convert("RGBA")
    img = img.resize((1280, 720), Image.Resampling.LANCZOS)

    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    font = None
    for font_path in [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "DejaVuSans-Bold.ttf",
        "arialbd.ttf",
    ]:
        try:
            font = ImageFont.truetype(font_path, 26)
            break
        except Exception:
            continue
    if font is None:
        font = ImageFont.load_default()

    text = f" {timestamp_str} "
    bbox = draw.textbbox((0, 0), text, font=font)
    text_w = bbox[2] - bbox[0]
    text_h = bbox[3] - bbox[1]

    margin = 24
    pad_x, pad_y = 14, 10
    x1 = img.width - margin - text_w - pad_x * 2
    y1 = margin
    x2 = img.width - margin
    y2 = margin + text_h + pad_y * 2

    draw.rounded_rectangle(
        [x1, y1, x2, y2],
        radius=12,
        fill=(15, 23, 42, 215),
        outline=(56, 189, 248, 255),
        width=2
    )
    draw.text((x1 + pad_x, y1 + pad_y - bbox[1]), text, font=font, fill=(255, 255, 255, 255))

    combined = Image.alpha_composite(img, overlay).convert("RGB")
    out = io.BytesIO()
    combined.save(out, format="JPEG", quality=92)
    return out.getvalue()

def fetch_pixabay_photo_bytes(query_str):
    if not PIXABAY_API_KEY:
        return None
    try:
        r = requests.get(
            "https://pixabay.com/api/",
            params={
                'key': PIXABAY_API_KEY,
                'q': query_str,
                'image_type': 'photo',
                'orientation': 'horizontal',
                'safesearch': 'true',
                'per_page': 10,
            },
            timeout=12,
        )
        hits = r.json().get('hits', [])
        if not hits:
            return None
        img_url = np.random.choice(hits).get('largeImageURL')
        if not img_url:
            return None
        img_resp = requests.get(img_url, timeout=15)
        if img_resp.status_code == 200:
            return _bytes_to_jpeg(img_resp.content)
    except Exception as e:
        logging.warning(f"Pixabay image error: {e}")
    return None

def fetch_wikimedia_photo_bytes(query_str):
    try:
        r = requests.get(
            "https://commons.wikimedia.org/w/api.php",
            params={
                "action": "query",
                "generator": "search",
                "gsrsearch": f"filetype:bitmap {query_str}",
                "gsrnamespace": "6",
                "gsrlimit": "8",
                "prop": "imageinfo",
                "iiprop": "url",
                "format": "json",
            },
            headers={"User-Agent": "BloombergUzbBot/1.0 (contact@example.com)"},
            timeout=12,
        )
        pages = r.json().get("query", {}).get("pages", {})
        urls = []
        for p in pages.values():
            info = p.get("imageinfo", [])
            if info and info[0].get("url"):
                u = info[0]["url"]
                if u.lower().endswith((".jpg", ".jpeg", ".png")):
                    urls.append(u)
        if not urls:
            return None
        img_resp = requests.get(
            np.random.choice(urls),
            headers={"User-Agent": "BloombergUzbBot/1.0 (contact@example.com)"},
            timeout=15,
        )
        if img_resp.status_code == 200:
            return _bytes_to_jpeg(img_resp.content)
    except Exception as e:
        logging.warning(f"Wikimedia image error: {e}")
    return None

def fetch_openverse_photo_bytes(query_str):
    try:
        r = requests.get(
            "https://api.openverse.org/v1/images/",
            params={
                'q': query_str,
                'aspect_ratio': 'wide',
                'page_size': 10,
            },
            headers={'User-Agent': 'TelegramFinanceBot/1.0'},
            timeout=12,
        )
        results = r.json().get('results', [])
        if not results:
            return None
        candidates = [item.get('url') for item in results if item.get('url')]
        if not candidates:
            return None
        img_url = np.random.choice(candidates)
        img_resp = requests.get(img_url, headers={'User-Agent': 'TelegramFinanceBot/1.0'}, timeout=15)
        if img_resp.status_code == 200:
            return _bytes_to_jpeg(img_resp.content)
    except Exception as e:
        logging.warning(f"Openverse image error: {e}")
    return None

def generate_clean_news_card(title, source, category, timestamp_str):
    fig, ax = plt.subplots(figsize=(12.8, 7.2), facecolor='#0B1120')
    ax.set_facecolor('#0B1120')
    ax.axis('off')

    accent = '#F59E0B' if category == 'crypto' else '#38BDF8'
    badge = 'CRYPTO WIRE' if category == 'crypto' else 'MARKET WIRE'

    rect = plt.Rectangle((0.04, 0.08), 0.92, 0.84, transform=ax.transAxes,
                         facecolor='#111827', edgecolor='#1F2937', linewidth=2)
    ax.add_patch(rect)
    ax.plot([0.04, 0.96], [0.92, 0.92], color=accent, linewidth=6, transform=ax.transAxes)

    ax.text(0.08, 0.82, badge, transform=ax.transAxes, color=accent,
            fontsize=15, fontweight='bold', family='DejaVu Sans')
    ax.text(0.92, 0.82, timestamp_str, transform=ax.transAxes, color='#9CA3AF',
            fontsize=13, ha='right', family='DejaVu Sans')

    wrapped_title = "\n".join(textwrap.wrap(title, width=48)[:4])
    ax.text(0.08, 0.50, wrapped_title, transform=ax.transAxes, color='#F9FAFB',
            fontsize=28, fontweight='bold', va='center', family='DejaVu Sans')

    ax.text(0.08, 0.16, f"Source: {source}", transform=ax.transAxes, color='#CBD5E1',
            fontsize=15, family='DejaVu Sans')

    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=220, bbox_inches='tight',
                facecolor=fig.get_facecolor(), edgecolor='none')
    buf.seek(0)
    plt.close(fig)
    return buf.getvalue()

def fetch_photo_bytes(query_str, title, source, category, timestamp_str):
    photo = fetch_pixabay_photo_bytes(query_str)
    if photo:
        logging.info("Photo source: Pixabay")
        return add_timestamp_to_image(photo, timestamp_str)

    photo = fetch_wikimedia_photo_bytes(query_str)
    if photo:
        logging.info("Photo source: Wikimedia")
        return add_timestamp_to_image(photo, timestamp_str)

    photo = fetch_openverse_photo_bytes(query_str)
    if photo:
        logging.info("Photo source: Openverse")
        return add_timestamp_to_image(photo, timestamp_str)

    logging.info("Photo source: matplotlib clean card fallback")
    return generate_clean_news_card(title, source, category, timestamp_str)

def generate_market_overview_image(stats):
    ticker_list = list(stats.keys())
    if not ticker_list:
        return None
    prices = [stats[t]['price'] for t in ticker_list]
    changes = [stats[t]['change'] for t in ticker_list]

    fig, ax = plt.subplots(figsize=(11, 6.5), facecolor='#0F172A')
    ax.set_facecolor('#1E293B')
    bars = ax.barh(
        ticker_list, changes,
        color=['#10B981' if c >= 0 else '#EF4444' for c in changes],
        height=0.55
    )
    for bar, price, change in zip(bars, prices, changes):
        x_val = bar.get_width()
        offset = 0.25 if x_val >= 0 else -0.25
        ax.text(
            x_val + offset, bar.get_y() + bar.get_height() / 2,
            f'${price:.2f} ({change:+.2f}%)',
            va='center', ha='left' if x_val >= 0 else 'right',
            color='white', fontweight='bold', fontsize=11
        )
    ax.axvline(0, color='white', linewidth=1, linestyle='--')
    ax.spines['top'].set_visible(False)
    ax.spines['right'].set_visible(False)
    ax.spines['bottom'].set_color('#475569')
    ax.spines['left'].set_color('#475569')
    ax.tick_params(colors='white', which='both', labelsize=11)
    ax.xaxis.grid(True, color='#334155', linestyle='-', alpha=0.5)
    plt.title(f'Market Dashboard | {get_tashkent_time()}', color='white', fontsize=13, fontweight='bold', pad=14)

    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=220, bbox_inches='tight',
                facecolor=fig.get_facecolor(), edgecolor='none')
    buf.seek(0)
    plt.close(fig)
    return buf.getvalue()

async def continuous_news_worker():
    if not BOT_TOKEN or not CHANNEL_ID:
        logging.error("BOT_TOKEN or CHANNEL_ID missing!")
        return

    app = ApplicationBuilder().token(BOT_TOKEN).build()
    processed_links = set()
    last_dashboard_update = 0
    dashboard_interval = 4 * 3600

    async with app:
        while True:
            try:
                now_ts = time.time()
                if now_ts - last_dashboard_update > dashboard_interval:
                    tickers = ['AAPL', 'MSFT', 'NVDA', 'GOOGL', 'AMZN', 'TSLA', 'META']
                    stats = {}
                    for ticker in tickers:
                        try:
                            hist = yf.Ticker(ticker).history(period="5d")
                            if len(hist) >= 2:
                                curr = float(hist['Close'].iloc[-1])
                                prev = float(hist['Close'].iloc[-2])
                                stats[ticker] = {'price': curr, 'change': ((curr - prev) / prev) * 100}
                        except Exception as e:
                            logging.error(f"Ticker {ticker} error: {e}")

                    img_bytes = generate_market_overview_image(stats)
                    if img_bytes:
                        await app.bot.send_photo(
                            chat_id=CHANNEL_ID,
                            photo=img_bytes,
                            caption="📊 *Daily Market Dashboard*\n\nKanal @bbloomberg_uz",
                            parse_mode='Markdown'
                        )
                        last_dashboard_update = now_ts

                all_items = get_crypto_news_rss() + get_finnhub_news()
                filtered = filter_financial_news(all_items)

                for art in filtered:
                    link = art.get('link')
                    if not link or link in processed_links:
                        continue
                    if len(processed_links) > 500:
                        processed_links.clear()

                    ts_str = get_tashkent_time()
                    eng_summary = summarize_english_news(art['title'], art['description'])
                    uz_summary = translate_summary_to_uzbek(eng_summary)
                    ai_analysis = generate_market_impact_analysis(art['title'], art['description'])

                    query = "bitcoin trading chart" if art['category'] == 'crypto' else "wall street stock market"
                    photo_bytes = fetch_photo_bytes(query, art['title'], art['source'], art['category'], ts_str)

                    eng_part = f"🇬🇧 *English:*\n{escape_md(eng_summary)}"
                    uz_source = uz_summary if uz_summary else eng_summary
                    uz_part = f"🇺🇿 *O'zbekcha:*\n{escape_md(uz_source)}"
                    ai_part = f"🤖 *AI Tahlil:*\n{escape_md(ai_analysis)}" if ai_analysis else "🤖 *AI Tahlil:*\nMa'lumot tahlil qilindi."

                    safe_source = escape_md(art['source'])
                    safe_link = sanitize_url(link)
                    if safe_link:
                        source_part = f"🔗 *Manba:* [{safe_source}]({safe_link})"
                    else:
                        source_part = f"🔗 *Manba:* {safe_source}"

                    channel_footer = "\n\nKanal @bbloomberg_uz"

                    caption = (
                        f"{eng_part}\n\n━━━━━━━━━━━━━━━━━━━━\n\n"
                        f"{uz_part}\n\n━━━━━━━━━━━━━━━━━━━━\n\n"
                        f"{ai_part}\n\n━━━━━━━━━━━━━━━━━━━━\n\n"
                        f"{source_part}{channel_footer}"
                    )

                    try:
                        if len(caption) <= 1024:
                            await app.bot.send_photo(
                                chat_id=CHANNEL_ID, photo=photo_bytes,
                                caption=caption, parse_mode='Markdown'
                            )
                        else:
                            await app.bot.send_photo(
                                chat_id=CHANNEL_ID, photo=photo_bytes,
                                caption=source_part + channel_footer,
                                parse_mode='Markdown'
                            )
                            await app.bot.send_message(
                                chat_id=CHANNEL_ID, text=caption[:4096],
                                parse_mode='Markdown', disable_web_page_preview=True
                            )
                        processed_links.add(link)
                        await asyncio.sleep(5)
                    except Exception as e:
                        logging.error(f"Telegram send error: {e}")

            except Exception as e:
                logging.error(f"Loop error: {e}")

            await asyncio.sleep(60)

def run_async_worker():
    asyncio.run(continuous_news_worker())

app_flask = Flask(__name__)

@app_flask.route('/')
def home():
    return "Continuous Financial Bot is running actively!"

if __name__ == '__main__':
    threading.Thread(target=run_async_worker, daemon=True).start()
    port = int(os.getenv('PORT', 5000))
    app_flask.run(host='0.0.0.0', port=port)
