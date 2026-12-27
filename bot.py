import os
import io
import time
import asyncio
import logging
import threading
import re
import xml.etree.ElementTree as ET
from datetime import datetime
import pytz
import requests
import numpy as np
import yfinance as yf
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from flask import Flask
from telegram.ext import ApplicationBuilder

logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)

BOT_TOKEN = os.getenv('BOT_TOKEN')
CHANNEL_ID = os.getenv('CHANNEL_ID')
FINNHUB_API_KEY = os.getenv('FINNHUB_API_KEY')
TASHKENT_TZ = pytz.timezone('Asia/Tashkent')

def get_tashkent_time():
    """Toshkent vaqti va sanasini chiroyli formatda qaytaradi"""
    now = datetime.now(TASHKENT_TZ)
    return now.strftime("%d.%m.%Y | %H:%M (Toshkent vaqti)")

def clean_html(text):
    """HTML teglarini va ortiqcha bo'shliqlarni tozalaydi"""
    if not text:
        return ""
    clean = re.compile('<.*?>')
    text = re.sub(clean, '', text)
    return re.sub(r'\s+', ' ', text).strip()

def get_crypto_news_rss():
    url = "https://cointelegraph.com/rss"
    try:
        r = requests.get(url, timeout=10)
        root = ET.fromstring(r.text)
        items = []
        for item in root.findall('.//item'):
            title = clean_html(item.find('title').text) if item.find('title') is not None else ""
            desc = clean_html(item.find('description').text) if item.find('description') is not None else ""
            link = item.find('link').text if item.find('link') is not None else ""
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
        r = requests.get(url, timeout=10)
        data = r.json()
        articles = []
        for item in data:
            if not isinstance(item, dict):
                continue
            summary = clean_html(item.get('summary', '')) or clean_html(item.get('headline', ''))
            articles.append({
                'title': clean_html(item.get('headline', '')), 'link': item.get('url', ''),
                'description': summary, 'source': item.get('source', 'Finnhub'),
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
        text = (art['title'] + " " + art['description']).lower()
        if any(kw in text for kw in excluded_keywords):
            continue
        if not any(kw in text for kw in target_keywords):
            continue
        title_clean = art['title'].strip()
        if title_clean in seen_titles:
            continue
        seen_titles.add(title_clean)
        filtered.append(art)
    return filtered

def summarize_with_llama(prompt):
    url = "https://text.pollinations.ai/"
    payload = {'prompt': prompt, 'model': 'llama', 'seed': int(time.time()) % 10000, 'json': False}
    try:
        r = requests.post(url, json=payload, timeout=35)
        if r.status_code == 200 and r.text.strip():
            return clean_html(r.text.strip())
    except Exception as e:
        logging.error(f"Pollinations AI error: {e}")
    return ""

def summarize_english_news(text):
    prompt = (
        f"Summarize the following financial news in 1-2 clear, concise English sentences. "
        f"Do not include introductory phrases like 'Here is the summary':\n\n{text[:1000]}"
    )
    res = summarize_with_llama(prompt)
    if not res or len(res) < 15 or "<p" in res:
        return text[:200].strip() + "..."
    return res

def translate_summary_to_uzbek(eng_summary):
    prompt = (
        f"Translate the following English financial news summary accurately into natural Uzbek (Latin script). "
        f"Do NOT return the English text. Do NOT add notes, only the Uzbek translation:\n\n{eng_summary}"
    )
    res = summarize_with_llama(prompt)
    if not res or res.strip().lower() == eng_summary.strip().lower() or "<p" in res:
        return ""
    return res

def generate_market_impact_analysis(article_text):
    prompt = (
        f"You are a professional stock market analyst. Analyze this financial news:\n'{article_text[:1200]}'\n\n"
        "Respond strictly in UZBEK language (Latin script) using this exact format:\n"
        "🤖 *AI Tahlil (Bozor va Aksiyalarga Ta'siri):*\n"
        "• *Umumiy kayfiyat:* [Ijobiy / Salbiy / Neytral]\n"
        "• *Asosiy kompaniyaga ta'siri:* [Ta'siri va sababi]\n"
        "• *Ijobiy ta'sir qilishi mumkin (🟢):* [Bog'liq aksiyalar/tickerlar va sababi]\n"
        "• *Salbiy ta'sir qilishi mumkin (🔴):* [Raqobatchi aksiyalar/tickerlar va sababi]\n"
        "• *Qisqa xulosa:* [Bozor nimani kutishi mumkin]"
    )
    res = summarize_with_llama(prompt)
    if not res or "mavjud emas" in res.lower() or "tahlil qilinmoqda" in res.lower() or "<p" in res:
        return ""
    return res

def self_fallback_image(query_str):
    url = "https://image.pollinations.ai/prompt/"
    seed = int(np.random.randint(0, 1000000))
    return f"{url}{requests.utils.quote(query_str)}?width=1280&height=720&nologo=true&seed={seed}"

def fetch_dynamic_image_from_query(query_str):
    pexels_key = os.getenv('PEXELS_API_KEY', '')
    if pexels_key:
        url = f"https://api.pexels.com/v1/search?query={requests.utils.quote(query_str)}&per_page=15&orientation=landscape"
        headers = {'Authorization': pexels_key}
        try:
            r = requests.get(url, headers=headers, timeout=10)
            data = r.json()
            photos = data.get('photos', [])
            if photos:
                selected = np.random.choice(photos)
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
    bars = ax.barh(ticker_list, changes, color=['#10B981' if c >= 0 else '#EF4444' for c in changes], height=0.5)
    for bar, price, change in zip(bars, prices, changes):
        x_val = bar.get_width()
        offset = 0.2 if x_val >= 0 else -0.2
        ax.text(x_val + offset, bar.get_y() + bar.get_height()/2, f'${price:.2f} ({change:+.2f}%)',
                va='center', ha='left' if x_val >= 0 else 'right', color='white', fontweight='bold', fontsize=10)
    ax.axvline(0, color='white', linewidth=1, linestyle='--')
    ax.spines['top'].set_visible(False)
    ax.spines['right'].set_visible(False)
    ax.spines['bottom'].set_color('#475569')
    ax.spines['left'].set_color('#475569')
    ax.tick_params(colors='white', which='both')
    ax.xaxis.grid(True, color='#334155', linestyle='-', alpha=0.5)
    
    timestamp_str = get_tashkent_time()
    plt.title(f'Daily Market Dashboard Overview\n{timestamp_str}', color='white', fontsize=13, fontweight='bold', pad=15)
    
    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=200, bbox_inches='tight', facecolor=fig.get_facecolor(), edgecolor='none')
    buf.seek(0)
    plt.close(fig)
    return buf.getvalue()

async def continuous_news_worker():
    if not BOT_TOKEN or not CHANNEL_ID:
        logging.error("BOT_TOKEN or CHANNEL_ID missing!")
        return

    logging.info("Initializing continuous news polling engine...")
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    processed_links = set()
    last_dashboard_update = 0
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
                            t = yf.Ticker(ticker)
                            hist = t.history(period="5d")
                            if len(hist) >= 2:
                                curr_price = float(hist['Close'].iloc[-1])
                                prev_price = float(hist['Close'].iloc[-2])
                                change_pct = ((curr_price - prev_price) / prev_price) * 100
                                stats[ticker] = {'price': curr_price, 'change': change_pct}
                        except Exception as e:
                            logging.error(f"Error fetching ticker {ticker}: {e}")

                    overview_bytes = generate_market_overview_image(stats)
                    if overview_bytes:
                        try:
                            caption_market = (
                                f"🕒 *{get_tashkent_time()}*\n\n"
                                "📊 *Daily Market Watch Dashboard Overview*\n"
                                "Asosiy texnologiya va o'sish aksiyalarining bugungi holati."
                            )
                            await app.bot.send_photo(
                                chat_id=CHANNEL_ID, photo=overview_bytes, caption=caption_market, parse_mode='Markdown'
                            )
                            last_dashboard_update = current_time
                        except Exception as e:
                            logging.error(f"Error sending periodic dashboard: {e}")

                crypto_items = get_crypto_news_rss()
                finnhub_items = get_finnhub_news()
                all_items = crypto_items + finnhub_items
                filtered = filter_financial_news(all_items)

                for art in filtered:
                    link = art.get('link')
                    if not link or link in processed_links:
                        continue

                    if len(processed_links) > 500:
                        processed_links.clear()

                    raw_text = clean_html(art['title'] + " " + art['description'])
                    eng_summary = summarize_english_news(raw_text)
                    uz_summary = translate_summary_to_uzbek(eng_summary)
                    ai_analysis_text = generate_market_impact_analysis(raw_text)

                    if art['category'] == 'crypto':
                        query_topic = "Bitcoin cryptocurrency digital blockchain chart"
                    else:
                        query_topic = "Wall Street stock market finance trading screen"

                    img_url = fetch_dynamic_image_from_query(query_topic)
                    timestamp_header = f"🕒 *{get_tashkent_time()}*"

                    parts = [
                        timestamp_header,
                        f"🌐 *English:* {eng_summary}",
                    ]
                    if uz_summary:
                        parts.append(f"🇺🇿 *O'zbekcha:* {uz_summary}")
                    if ai_analysis_text:
                        parts.append(ai_analysis_text)
                    parts.append(f"🔗 Manba: {art['source']}")

                    final_caption = "\n\n".join(parts)

                    try:
                        if img_url and len(final_caption) <= 1024:
                            await app.bot.send_photo(
                                chat_id=CHANNEL_ID, photo=img_url, caption=final_caption, parse_mode='Markdown'
                            )
                        else:
                            await app.bot.send_message(
                                chat_id=CHANNEL_ID, text=final_caption, parse_mode='Markdown'
                            )
                        processed_links.add(link)
                        await asyncio.sleep(5)
                    except Exception as e:
                        logging.error(f"Telegram dispatch error: {e}")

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
