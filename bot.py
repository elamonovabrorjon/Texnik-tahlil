import os
import io
import time
import asyncio
import logging
import threading
import xml.etree.ElementTree as ET
import requests
import numpy as np
import yfinance as yf
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from flask import Flask
from telegram.ext import ApplicationBuilder
from telegram.error import TelegramError

logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)

BOT_TOKEN = os.getenv('BOT_TOKEN', '').strip()
CHANNEL_ID = os.getenv('CHANNEL_ID', '').strip()
PEXELS_API_KEY = os.getenv('PEXELS_API_KEY', '').strip()
FINNHUB_API_KEY = os.getenv('FINNHUB_API_KEY', '').strip()

def parse_channel_id(raw_id: str):
    if not raw_id:
        return None
    raw_id = raw_id.strip()
    if raw_id.startswith('@'):
        return raw_id
    try:
        return int(raw_id)
    except ValueError:
        return raw_id

def get_crypto_news_rss():
    url = "https://cointelegraph.com/rss"
    headers = {'User-Agent': 'Mozilla/5.0'}
    try:
        r = requests.get(url, headers=headers, timeout=15)
        r.raise_for_status()
        root = ET.fromstring(r.content)
        items = []
        for item in root.findall('.//item'):
            title = (item.findtext('title') or '').strip()
            pub_date = (item.findtext('pubDate') or '').strip()
            desc = (item.findtext('description') or '').strip()
            link = (item.findtext('link') or '').strip()
            items.append({
                'title': title, 'pubDate': pub_date, 'description': desc, 'link': link,
                'source': 'CoinTelegraph', 'category': 'crypto'
            })
        return items
    except Exception as e:
        logging.error(f"Crypto RSS error: {e}")
        return []

def get_finnhub_news():
    if not FINNHUB_API_KEY:
        return []
    url = "https://finnhub.io/api/v1/news"
    params = {'category': 'general', 'token': FINNHUB_API_KEY}
    try:
        r = requests.get(url, params=params, timeout=15)
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, list):
            return []
        articles = []
        for item in data:
            if not isinstance(item, dict):
                continue
            summary = item.get('summary') or item.get('headline') or ''
            articles.append({
                'title': (item.get('headline') or '').strip(),
                'link': (item.get('url') or '').strip(),
                'description': str(summary).strip(),
                'source': item.get('source', 'Finnhub'),
                'category': 'stocks'
            })
        return articles
    except Exception as e:
        logging.error(f"Finnhub error: {e}")
        return []

def filter_financial_news(articles):
    excluded_keywords = ['war', 'conflict', 'crime', 'accident', 'murder', 'death', 'rape', 'scandal']
    target_keywords = [
        'stock', 'market', 'crypto', 'bitcoin', 'fed', 'interest', 'inflation',
        'economy', 'revenue', 'profit', 'tech', 'apple', 'nvidia', 'google',
        'microsoft', 'tesla', 'meta', 'amazon', 'roblox', 'earnings', 'ai'
    ]
    filtered = []
    seen_titles = set()
    for art in articles:
        title_clean = (art.get('title') or '').strip()
        if not title_clean or title_clean in seen_titles:
            continue
        text = (title_clean + " " + (art.get('description') or '')).lower()
        if any(kw in text for kw in excluded_keywords):
            continue
        if not any(kw in text for kw in target_keywords):
            continue
        seen_titles.add(title_clean)
        filtered.append(art)
    return filtered

def summarize_with_llama(prompt):
    url = "https://text.pollinations.ai/"
    payload = {'prompt': prompt, 'model': 'llama', 'seed': 42, 'json': False}
    try:
        r = requests.post(url, json=payload, timeout=35)
        if r.status_code == 200 and r.text and r.text.strip():
            return r.text.strip()
    except Exception as e:
        logging.error(f"Pollinations AI error: {e}")
    return ""

def generate_market_impact_analysis(article_text):
    prompt = (
        f"You are a professional stock market analyst. Analyze this financial news:\n'{article_text[:1200]}'\n\n"
        "Respond strictly in UZBEK language (Latin script) using this exact format:\n\n"
        "AI Tahlil (Bozor va Aksiyalarga Ta'siri):\n"
        "- Umumiy kayfiyat: [Ijobiy / Salbiy / Neytral]\n"
        "- Asosiy kompaniyaga ta'siri: [qisqa izoh]\n"
        "- Ijobiy ta'sir qilishi mumkin: [tickerlar va sababi]\n"
        "- Salbiy ta'sir qilishi mumkin: [tickerlar va sababi]\n"
        "- Qisqa xulosa: [bozor kutishi]"
    )
    res = summarize_with_llama(prompt)
    return res if res else "AI tahlil vaqtinchalik mavjud emas."

def summarize_english_news(text):
    prompt = f"Summarize the following financial news in one clear, professional English sentence:\n\n{text[:1000]}"
    res = summarize_with_llama(prompt)
    return res if res else text[:150] + "..."

def translate_summary_to_uzbek(summary_text):
    prompt = f"Translate the following financial summary into clear, engaging Uzbek (Latin script) suitable for a business Telegram channel:\n\n{summary_text}"
    res = summarize_with_llama(prompt)
    return res if res else "Yangilik tahlil qilinmoqda..."

def self_fallback_image(query_str):
    url = "https://image.pollinations.ai/prompt/"
    seed = int(np.random.randint(0, 1000000))
    return f"{url}{requests.utils.quote(query_str)}?width=1280&height=720&nologo=true&seed={seed}"

def fetch_dynamic_image_from_query(query_str):
    if not PEXELS_API_KEY:
        return self_fallback_image(query_str)
    url = "https://api.pexels.com/v1/search"
    params = {'query': query_str, 'per_page': 15, 'orientation': 'landscape'}
    headers = {'Authorization': PEXELS_API_KEY}
    try:
        r = requests.get(url, headers=headers, params=params, timeout=15)
        r.raise_for_status()
        photos = r.json().get('photos', [])
        if photos:
            selected = photos[int(np.random.randint(0, len(photos)))]
            return selected['src']['large2x']
    except Exception as e:
        logging.error(f"Pexels fetch error: {e}")
    return self_fallback_image(query_str)

def generate_market_overview_image(stats):
    ticker_list = list(stats.keys())
    if not ticker_list:
        return None
    prices = [stats[t]['price'] for t in ticker_list]
    changes = [stats[t]['change'] for t in ticker_list]
    fig, ax = plt.subplots(figsize=(10, 6), facecolor='#0F172A')
    ax.set_facecolor('#1E293B')
    bars = ax.barh(
        ticker_list,
        changes,
        color=['#10B981' if c >= 0 else '#EF4444' for c in changes],
        height=0.5
    )
    for bar, price, change in zip(bars, prices, changes):
        x_val = bar.get_width()
        offset = 0.2 if x_val >= 0 else -0.2
        ax.text(
            x_val + offset,
            bar.get_y() + bar.get_height() / 2,
            f'${price:.2f} ({change:+.2f}%)',
            va='center',
            ha='left' if x_val >= 0 else 'right',
            color='white',
            fontweight='bold',
            fontsize=10
        )
    ax.axvline(0, color='white', linewidth=1, linestyle='--')
    ax.spines['top'].set_visible(False)
    ax.spines['right'].set_visible(False)
    ax.spines['bottom'].set_color('#475569')
    ax.spines['left'].set_color('#475569')
    ax.tick_params(colors='white', which='both')
    ax.xaxis.grid(True, color='#334155', linestyle='-', alpha=0.5)
    plt.title('Daily Market Dashboard Overview', color='white', fontsize=14, fontweight='bold', pad=15)
    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=200, bbox_inches='tight', facecolor=fig.get_facecolor(), edgecolor='none')
    buf.seek(0)
    plt.close(fig)
    return buf.getvalue()

async def send_safe_photo(bot, chat_id, photo, caption):
    caption = caption[:1024]
    try:
        await bot.send_photo(chat_id=chat_id, photo=photo, caption=caption)
        return True
    except TelegramError as e:
        logging.error(f"Telegram send_photo failed: {e}")
        return False

async def send_safe_message(bot, chat_id, text):
    for i in range(0, len(text), 4000):
        chunk = text[i:i + 4000]
        try:
            await bot.send_message(chat_id=chat_id, text=chunk)
        except TelegramError as e:
            logging.error(f"Telegram send_message failed: {e}")
            return False
    return True

async def continuous_news_worker():
    chat_id = parse_channel_id(CHANNEL_ID)
    if not BOT_TOKEN or chat_id is None:
        logging.error("BOT_TOKEN or CHANNEL_ID missing/invalid in environment variables!")
        return

    logging.info("Initializing continuous news polling engine...")
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    processed_links = set()
    last_dashboard_update = 0.0
    dashboard_interval = 4 * 3600

    async with app:
        while True:
            try:
                current_time = time.time()
                if current_time - last_dashboard_update > dashboard_interval:
                    tickers_to_fetch = ['AAPL', 'MSFT', 'NVDA', 'GOOGL', 'AMZN', 'TSLA', 'META']
                    stats = {}
                    for ticker in tickers_to_fetch:
                        try:
                            hist = yf.Ticker(ticker).history(period="5d")
                            if len(hist) >= 2:
                                curr_price = float(hist['Close'].iloc[-1])
                                prev_price = float(hist['Close'].iloc[-2])
                                if prev_price != 0:
                                    change_pct = ((curr_price - prev_price) / prev_price) * 100
                                    stats[ticker] = {'price': curr_price, 'change': change_pct}
                        except Exception as e:
                            logging.error(f"Error fetching ticker {ticker}: {e}")

                    overview_bytes = generate_market_overview_image(stats)
                    if overview_bytes:
                        caption_market = (
                            "Daily Market Watch Dashboard Overview\n\n"
                            "Asosiy texnologiya va o'sish aksiyalarining bugungi holati."
                        )
                        if await send_safe_photo(app.bot, chat_id, overview_bytes, caption_market):
                            last_dashboard_update = current_time

                crypto_items = get_crypto_news_rss()
                finnhub_items = get_finnhub_news()
                filtered = filter_financial_news(crypto_items + finnhub_items)

                for art in filtered:
                    link = art.get('link')
                    if not link or link in processed_links:
                        continue

                    if len(processed_links) > 500:
                        processed_links.clear()

                    raw_text = f"{art['title']} {art['description']}".strip()
                    eng_summary = summarize_english_news(raw_text)
                    uz_summary = translate_summary_to_uzbek(eng_summary)
                    ai_analysis_text = generate_market_impact_analysis(raw_text)

                    if art['category'] == 'crypto':
                        query_topic = "Bitcoin cryptocurrency digital blockchain chart"
                    else:
                        query_topic = "Wall Street stock market finance trading screen"

                    img_url = fetch_dynamic_image_from_query(query_topic)
                    final_caption = (
                        f"{eng_summary}\n\n"
                        f"--------------------\n\n"
                        f"{uz_summary}\n\n"
                        f"{ai_analysis_text}\n\n"
                        f"Manba: {art['source']}"
                    )

                    sent = False
                    if img_url and len(final_caption) <= 1024:
                        sent = await send_safe_photo(app.bot, chat_id, img_url, final_caption)
                    if not sent:
                        sent = await send_safe_message(app.bot, chat_id, final_caption)

                    if sent:
                        processed_links.add(link)
                        await asyncio.sleep(5)

            except Exception as e:
                logging.error(f"Fatal error in continuous polling loop: {e}")

            await asyncio.sleep(60)

def run_async_worker():
    asyncio.run(continuous_news_worker())

app_flask = Flask(__name__)

@app_flask.route('/')
def home():
    return "Continuous Financial Bot is running actively!"

if __name__ == '__main__':
    logging.info("Starting active continuous monitoring environment...")
    threading.Thread(target=run_async_worker, daemon=True).start()
    port = int(os.getenv('PORT', 5000))
    app_flask.run(host='0.0.0.0', port=port)
