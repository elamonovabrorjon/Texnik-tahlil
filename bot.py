import asyncio 
import os
import io
import time
import logging
import threading
import datetime
import pytz
import numpy as np
import pandas as pd
import yfinance as yf
import matplotlib.pyplot as plt
from flask import Flask
from telegram import Bot
from telegram.constants import ParseMode
from apscheduler.schedulers.background import BackgroundScheduler

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
logger = logging.getLogger("bloomberg_uz")

app = Flask(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()
PORT = int(os.getenv("PORT", "10000"))
TZ = pytz.timezone("Asia/Tashkent")

LAST_TICKERS = []
_JOB_LOCK = threading.Lock()

@app.route("/")
def health_check():
    return "Bot is running", 200

def get_market_movers():
    tickers = ["AAPL", "NVDA", "MSFT", "AMZN", "GOOGL", "META", "TSLA", "BRK-B", "JPM", "V"]
    data = yf.download(tickers, period="5d", group_by="ticker", progress=False, threads=False)
    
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

def generate_chart(movers):
    fig, ax = plt.subplots(figsize=(10, 5.625))
    fig.patch.set_facecolor('#0B0F19')
    ax.set_facecolor('#0B0F19')
    
    tickers = [m["ticker"] for m in movers]
    changes = [m["change"] for m in movers]
    colors = ['#00C853' if c >= 0 else '#FF3B30' for c in changes]
    
    bars = ax.barh(tickers, changes, color=colors, height=0.5)
    for bar, change in zip(bars, changes):
        width = bar.get_width()
        x_pos = width + 0.4 if width >= 0 else width - 0.4
        ax.text(x_pos, bar.get_y() + bar.get_height()/2, f'{change:+.1f}%',
                va='center', ha='left' if width >= 0 else 'right',
                color='white', fontsize=11, fontweight='bold', family='sans-serif')

    ax.axvline(0, color='white', linestyle='--', alpha=0.5)
    min_c = min(changes) if changes else -5
    max_c = max(changes) if changes else 5
    ax.set_xlim(min_c - 3.5, max_c + 3.5)
    ax.spines['top'].set_visible(False)
    ax.spines['right'].set_visible(False)
    ax.spines['left'].set_color('white')
    ax.spines['bottom'].set_color('white')
    ax.tick_params(colors='white', labelsize=11)
    
    now_str = datetime.datetime.now(TZ).strftime("%d-dekabr 2026, %H:%M (Tashkent)")
    plt.suptitle("BOZOR HARAKATI", color='white', fontsize=16, y=0.96, fontweight='bold', family='sans-serif')
    ax.set_title(f"Bloomberg uz • {now_str}", color='#A0A0A0', fontsize=10, pad=15, family='sans-serif')
    plt.tight_layout(rect=[0, 0.03, 1, 0.95])

    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=150, facecolor=fig.get_facecolor(), edgecolor='none')
    buf.seek(0)
    plt.close(fig)
    return buf

def format_text(movers):
    lines = ["<b>📉 BOZOR HARAKATI VA TAHLIL</b>", ""]
    for m in movers:
        icon = "🟢" if m["change"] >= 0 else "🔴"
        lines.append(f"{icon} <b>{m['ticker']}</b>: ${m['price']} ({m['change']:+}%)")
    return "\n".join(lines)

async def _send_photo_async(token, chat_id, photo_buf, caption):
    bot = Bot(token=token)
    async with bot:
        await bot.send_photo(
            chat_id=chat_id,
            photo=photo_buf,
            caption=caption,
            parse_mode=ParseMode.HTML
        )

def job_routine(force=False):
    global LAST_TICKERS
    if not _JOB_LOCK.acquire(blocking=False):
        logger.info("Oldingi tekshiruv hali tugamagan, o'tkazib yuborildi.")
        return

    try:
        if not BOT_TOKEN or not CHANNEL_ID:
            logger.error("BOT_TOKEN yoki CHANNEL_ID sozlanmagan.")
            return
            
        movers = get_market_movers()
        if not movers:
            logger.warning("Bozor ma'lumotlari qaytmadi.")
            return

        current_tickers = [f"{m['ticker']}:{m['change']}" for m in movers]
        if not force and current_tickers == LAST_TICKERS:
            logger.info("O'zgarish yo'q, kanalga qayta yuborilmadi.")
            return

        chart_buf = generate_chart(movers)
        caption = format_text(movers)
        
        asyncio.run(_send_photo_async(BOT_TOKEN, CHANNEL_ID, chart_buf, caption))
        LAST_TICKERS = current_tickers
        logger.info("Kanalga grafik va hisobot yuborildi.")
    except Exception as exc:
        logger.error("job_routine xatosi: %s", exc)
    finally:
        _JOB_LOCK.release()

def _start_background_jobs():
    scheduler = BackgroundScheduler(timezone=TZ)
    scheduler.add_job(job_routine, 'cron', hour=9, minute=0, id='morning_report', replace_existing=True)
    scheduler.add_job(job_routine, 'cron', hour=18, minute=0, id='evening_report', replace_existing=True)
    scheduler.start()
    
    time.sleep(2)
    job_routine(force=True)

if __name__ == "__main__":
    logger.info("Server ishga tushmoqda, PORT=%s", PORT)
    threading.Thread(target=_start_background_jobs, daemon=True).start()
    app.run(host="0.0.0.0", port=PORT)
