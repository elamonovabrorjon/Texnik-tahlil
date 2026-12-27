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
SEC_USER_AGENT = os.getenv('SEC_USER_AGENT', 'BloombergUzbBot/1.0 (admin@bbloomberg-uz.example)')
AUTO_POST_ENABLED = os.getenv('AUTO_POST_ENABLED', 'false').lower() == 'true'
TASHKENT_TZ = pytz.timezone('Asia/Tashkent')

WATCH_TICKERS = ['AAPL', 'MSFT', 'NVDA', 'GOOGL', 'AMZN', 'TSLA', 'META', 'AMD', 'AVGO', 'INTC']

def get_tashkent_time():
    now = datetime.now(TASHKENT_TZ)
    return now.strftime("%d.%m.%Y | %H:%M (Asia/Tashkent)")

def clean_html(text):
    if not text:
        return ""
    text = html.unescape(str(text))
    text = re.sub(r'<.*?>', '', text)
    return re.sub(r'\s+', ' ', text).strip()

def escape_html(text):
    return html.escape(str(text or ""), quote=True)

def sanitize_url(url):
    if not url:
        return ""
    url = url.strip()
    if url.startswith(("http://", "https://")):
        return html.escape(url, quote=True)
    return ""

def get_sec_form4_filings(limit=10):
    """SEC EDGAR Form 4 (insider transactions) oxirgi arizalarini oladi."""
    url = "https://efts.sec.gov/LATEST/search-index"
    feed_url = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=4&company=&dateb=&owner=only&count=40&output=atom"
    headers = {"User-Agent": SEC_USER_AGENT, "Accept-Encoding": "gzip, deflate"}
    try:
        r = requests.get(feed_url, headers=headers, timeout=15)
        if r.status_code != 200:
            logging.warning(f"SEC EDGAR status: {r.status_code}")
            return []
        ns = {'atom': 'http://www.w3.org/2005/Atom'}
        root = ET.fromstring(r.text)
        filings = []
        for entry in root.findall('atom:entry', ns)[:limit]:
            title_el = entry.find('atom:title', ns)
            link_el = entry.find('atom:link', ns)
            summary_el = entry.find('atom:summary', ns)
            updated_el = entry.find('atom:updated', ns)

            title = clean_html(title_el.text if title_el is not None else "")
            link = link_el.attrib.get('href', '').strip() if link_el is not None else ""
            summary = clean_html(summary_el.text if summary_el is not None else "")
            updated = clean_html(updated_el.text if updated_el is not None else "")

            # Xarid yoki sotuv ehtimolini matndan aniqlash
            lower_blob = f"{title} {summary}".lower()
            if "p - purchase" in lower_blob or "buy" in lower_blob or "acquisition" in lower_blob:
                action = "Xarid (Buy / A)"
            elif "s - sale" in lower_blob or "sell" in lower_blob or "disposition" in lower_blob:
                action = "Sotuv (Sell / D)"
            else:
                action = "Form 4 Arizasi"

            if link:
                filings.append({
                    'title': title,
                    'link': link,
                    'summary': summary,
                    'updated': updated,
                    'action': action,
                })
        return filings
    except Exception as e:
        logging.error(f"SEC EDGAR error: {e}")
        return []

def analyze_volume_anomalies(tickers=WATCH_TICKERS):
    """Joriy savdo hajmini o'rtacha hajm (20 kunlik) bilan solishtiradi."""
    results = []
    for ticker in tickers:
        try:
            hist = yf.Ticker(ticker).history(period="1mo")
            if hist is None or len(hist) < 6:
                continue
            volumes = hist['Volume'].dropna()
            closes = hist['Close'].dropna()
            if len(volumes) < 6 or len(closes) < 2:
                continue

            today_vol = float(volumes.iloc[-1])
            avg_vol = float(volumes.iloc[:-1].tail(20).mean())
            if avg_vol <= 0:
                continue

            rvol = today_vol / avg_vol
            price_chg = ((float(closes.iloc[-1]) - float(closes.iloc[-2])) / float(closes.iloc[-2])) * 100

            if rvol >= 1.5:
                status = "Keskin oshgan"
                meaning = "Katta ishtirok / institusional kirish yoki yangilikka tezkor reaksiya"
            elif rvol <= 0.65:
                status = "Ancha past"
                meaning = "Ehtiyotkorlik / likvidlik kamligi, harakat ishonchsiz bo'lishi mumkin"
            else:
                status = "Me'yorda"
                meaning = "Odatiy bozor faolligi"

            results.append({
                'ticker': ticker,
                'rvol': rvol,
                'price_chg': price_chg,
                'status': status,
                'meaning': meaning,
            })
        except Exception as e:
            logging.warning(f"Volume check error for {ticker}: {e}")

    results.sort(key=lambda x: abs(x['rvol'] - 1.0), reverse=True)
    return results

def format_volume_report(anom_list):
    if not anom_list:
        return "Hajm ma'lumotlari vaqtincha mavjud emas."
    lines = []
    for item in anom_list[:6]:
        lines.append(
            f"• <b>{escape_html(item['ticker'])}</b>: RVOL <b>{item['rvol']:.2f}x</b> "
            f"({item['price_chg']:+.2f}%) — <i>{escape_html(item['status'])}</i>\n"
            f"  └ {escape_html(item['meaning'])}"
        )
    return "\n".join(lines)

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
    if not AUTO_POST_ENABLED:
        logging.info("AUTO_POST_ENABLED=false — kanalga avtomatik xabar yuborish o'chirilgan.")
        return

    if not BOT_TOKEN or not CHANNEL_ID:
        logging.error("BOT_TOKEN or CHANNEL_ID missing!")
        return

    app = ApplicationBuilder().token(BOT_TOKEN).build()
    seen_filings = set()
    last_report_ts = 0
    report_interval = 3600  # Har 1 soatda SEC + Hajm anomaliyasi hisoboti

    async with app:
        while True:
            try:
                now_ts = time.time()
                if now_ts - last_report_ts >= report_interval:
                    filings = get_sec_form4_filings(limit=5)
                    new_filings = [f for f in filings if f['link'] not in seen_filings]

                    vol_anom = analyze_volume_anomalies(WATCH_TICKERS)
                    vol_text = format_volume_report(vol_anom)

                    sec_lines = []
                    for f in new_filings[:5]:
                        seen_filings.add(f['link'])
                        safe_link = sanitize_url(f['link'])
                        title_esc = escape_html(f['title'])
                        action_esc = escape_html(f['action'])
                        if safe_link:
                            sec_lines.append(f"• <b>{action_esc}</b>: <a href=\"{safe_link}\">{title_esc}</a>")
                        else:
                            sec_lines.append(f"• <b>{action_esc}</b>: {title_esc}")

                    sec_block = "\n".join(sec_lines) if sec_lines else "Yangi Form 4 arizasi topilmadi."

                    msg = (
                        f"🕒 <b>{escape_html(get_tashkent_time())}</b>\n\n"
                        f"📊 <b>Hajm anomaliyasi (RVOL):</b>\n{vol_text}\n\n"
                        f"🏛 <b>SEC EDGAR Insayderlar (Form 4):</b>\n{sec_block}\n\n"
                        f"Kanal @bbloomberg_uz"
                    )
                    await app.bot.send_message(
                        chat_id=CHANNEL_ID,
                        text=msg[:4096],
                        parse_mode='HTML',
                        disable_web_page_preview=True
                    )
                    last_report_ts = now_ts
            except Exception as e:
                logging.error(f"Worker error: {e}")

            await asyncio.sleep(60)

def run_async_worker():
    asyncio.run(continuous_news_worker())

app_flask = Flask(__name__)

@app_flask.route('/')
def home():
    status = "ACTIVE (posting)" if AUTO_POST_ENABLED else "STANDBY (posting paused)"
    return f"SEC & Volume Bot status: {status}"

if __name__ == '__main__':
    threading.Thread(target=run_async_worker, daemon=True).start()
    port = int(os.getenv('PORT', 5000))
    app_flask.run(host='0.0.0.0', port=port)
