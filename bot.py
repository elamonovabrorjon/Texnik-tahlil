import os
import io
import time
import asyncio
import logging
import xml.etree.ElementTree as ET
import pytz
import requests
import numpy as np
import yfinance as yf
import matplotlib
matplotlib.use('Agg')  # Serverda (Render) grafika xatosiz ishlashi uchun
import matplotlib.pyplot as plt
from flask import Flask
from apscheduler.schedulers.background import BackgroundScheduler
from telegram.ext import ApplicationBuilder

# Loglarni sozlash
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)

# Render Environment Variables dan olinadigan kalitlar
BOT_TOKEN = os.getenv('TELEGRAM_BOT_TOKEN')
CHANNEL_ID = os.getenv('CHANNEL_ID')
PEXELS_API_KEY = os.getenv('PEXELS_API_KEY')  # Ixtiyoriy: bo'lmasa AI rasm chizadi
FINNHUB_API_KEY = os.getenv('FINNHUB_API_KEY')  # Aksiya yangiliklari uchun


def get_crypto_news_rss():
    url = "https://cointelegraph.com/rss"
    try:
        r = requests.get(url, timeout=10)
        root = ET.fromstring(r.text)
        items = []
        for item in root.findall('.//item'):
            title = item.find('title').text if item.find('title') is not None else ""
            pub_date = item.find('pubDate').text if item.find('pubDate') is not None else ""
            desc = item.find('description').text if item.find('description') is not None else ""
            link = item.find('link').text if item.find('link') is not None else ""
            items.append({
                'title': title,
                'pubDate': pub_date,
                'description': desc,
                'link': link,
                'source': 'CoinTelegraph',
                'category': 'crypto'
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
            summary = item.get('summary', '') or item.get('headline', '')
            articles.append({
                'title': item.get('headline', ''),
                'link': item.get('url', ''),
                'description': summary,
                'source': item.get('source', 'Finnhub'),
                'category': 'stocks'
            })
        return articles
    except Exception as e:
        logging.error(f"Finnhub error: {e}")
        return []


def filter_financial_news(articles):
    excluded_keywords = ['war', 'conflict', 'crime', 'accident', 'murder', 'death', 'rape', 'scandal']
    target_keywords = ['stock', 'market', 'crypto', 'bitcoin', 'fed', 'interest', 'inflation', 'economy', 'revenue', 'profit', 'tech']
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
    payload = {'prompt': prompt, 'model': 'llama', 'seed': 42, 'json': False}
    try:
        r = requests.post(url, json=payload, timeout=25)
        if r.status_code == 200 and r.text.strip():
            return r.text.strip()
    except Exception as e:
        logging.error(f"Pollinations AI error: {e}")
    return ""


def summarize_english_news(text):
    prompt = f"Summarize the following financial news in one clear, professional English sentence:\n\n{text[:1000]}"
    res = summarize_with_llama(prompt)
    return res if res else text[:150] + "..."


def translate_summary_to_uzbek(summary_text):
    prompt = f"Translate the following financial summary into clear, engaging Uzbek suitable for a business Telegram channel:\n\n{summary_text}"
    res = summarize_with_llama(prompt)
    return res if res else "Yangilik tahlil qilinmoqda..."


def self_fallback_image(query_str):
    url = "https://image.pollinations.ai/prompt/"
    seed = int(np.random.randint(0, 1000000))
    return f"{url}{requests.utils.quote(query_str)}?width=1280&height=720&nologo=true&seed={seed}"


def fetch_dynamic_image_from_query(query_str):
    if not PEXELS_API_KEY:
        return self_fallback_image(query_str)
    url = f"https://api.pexels.com/v1/search?query={requests.utils.quote(query_str)}&per_page=15&orientation=landscape"
    headers = {'Authorization': PEXELS_API_KEY}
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


async def send_daily_posts_async():
    if not BOT_TOKEN or not CHANNEL_ID:
        logging.error("BOT_TOKEN or CHANNEL_ID is missing in environment variables!")
        return

    logging.info("Starting scheduled news fetch and dispatch process...")
    crypto_items = get_crypto_news_rss()
    finnhub_items = get_finnhub_news()
    all_items = crypto_items + finnhub_items
    filtered_items = filter_financial_news(all_items)

    if not filtered_items:
        logging.info("No valid financial news items found matching criteria.")
        return

    crypto_list = [item for item in filtered_items if item['category'] == 'crypto']
    stock_list = [item for item in filtered_items if item['category'] == 'stocks']

    if len(crypto_list) >= 2 and len(stock_list) >= 2:
        selected_articles = crypto_list[:2] + stock_list[:2]
    else:
        selected_articles = filtered_items[:4]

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

    overview_img_bytes = generate_market_overview_image(stats)
    app = ApplicationBuilder().token(BOT_TOKEN).build()

    async with app:
        # 1. Bozor umumiy ko'rinishi (Market Overview)
        if overview_img_bytes:
            try:
                caption_market = (
                    "📊 *Daily Market Watch Dashboard Overview*\n\n"
                    "The financial market snapshot for today summarizing key tech and growth stock performance."
                )
                await app.bot.send_photo(
                    chat_id=CHANNEL_ID,
                    photo=overview_img_bytes,
                    caption=caption_market,
                    parse_mode='Markdown'
                )
            except Exception as e:
                logging.error(f"Error sending market overview: {e}")

        # 2. Yangiliklarni rasm bilan yuborish
        for art in selected_articles:
            try:
                eng_summary = summarize_english_news(art['title'] + " " + art['description'])
                uz_summary = translate_summary_to_uzbek(eng_summary)

                if art['category'] == 'crypto':
                    query_topic = "Bitcoin cryptocurrency digital blockchain chart"
                else:
                    query_topic = "Wall Street stock market finance trading screen"

                img_url = fetch_dynamic_image_from_query(query_topic)
                final_caption = (
                    f"{eng_summary}\n\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n\n"
                    f"{uz_summary}\n\n"
                    f"🔗 Manba: {art['source']}"
                )

                if img_url:
                    await app.bot.send_photo(
                        chat_id=CHANNEL_ID,
                        photo=img_url,
                        caption=final_caption
                    )
                else:
                    await app.bot.send_message(
                        chat_id=CHANNEL_ID,
                        text=final_caption
                    )
                await asyncio.sleep(3)
            except Exception as e:
                logging.error(f"Error processing article {art.get('link')}: {e}")


def process_and_send_posts():
    try:
        asyncio.run(send_daily_posts_async())
    except Exception as e:
        logging.error(f"Fatal error in process_and_send_posts: {e}")


def schedule_jobs():
    scheduler = BackgroundScheduler(timezone=pytz.timezone('Asia/Tashkent'))
    scheduler.add_job(process_and_send_posts, 'cron', hour=9, minute=0)
    scheduler.add_job(process_and_send_posts, 'cron', hour=14, minute=0)
    scheduler.add_job(process_and_send_posts, 'cron', hour=19, minute=0)
    scheduler.start()
    logging.info("Scheduler started (09:00, 14:00, 19:00 Asia/Tashkent).")


app_flask = Flask(__name__)


@app_flask.route('/')
def home():
    return "Bot is running perfectly!"


if __name__ == '__main__':
    logging.info("Initializing financial bot environment...")
    schedule_jobs()
    port = int(os.getenv('PORT', 5000))
    app_flask.run(host='0.0.0.0', port=port)
