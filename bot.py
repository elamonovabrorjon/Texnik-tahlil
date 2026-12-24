import logging
import os
import asyncio
from datetime import datetime, timedelta
import finnhub
import google.generativeai as genai
import pandas as pd
import yfinance as yf
from ta.momentum import RSIIndicator
from ta.trend import EMAIndicator
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
FINNHUB_KEY = os.getenv("FINNHUB_API_KEY")
CHANNEL_ID = os.getenv("TELEGRAM_CHANNEL_ID")

genai.configure(api_key=GEMINI_API_KEY)
model = genai.GenerativeModel("gemini-1.5-flash")
finnhub_client = finnhub.Client(api_key=FINNHUB_KEY)

TICKER_ROTATION = ["NVDA", "AAPL", "MSFT"]
rotation_index = 0

def get_next_ticker() -> str:
    global rotation_index
    ticker = TICKER_ROTATION[rotation_index]
    rotation_index = (rotation_index + 1) % len(TICKER_ROTATION)
    return ticker

def get_latest_news_with_image(ticker: str):
    today = datetime.utcnow()
    week_ago = today - timedelta(days=7)
    try:
        news_list = finnhub_client.company_news(
            ticker,
            _from=week_ago.strftime("%Y-%m-%d"),
            to=today.strftime("%Y-%m-%d"),
        )
        if not news_list:
            return None
        for item in news_list[:10]:
            if item.get("image"):
                return {
                    "headline": item.get("headline", ""),
                    "summary": item.get("summary", ""),
                    "image": item.get("image", ""),
                    "url": item.get("url", ""),
                    "source": item.get("source", ""),
                }
        first = news_list[0]
        return {
            "headline": first.get("headline", ""),
            "summary": first.get("summary", ""),
            "image": "",
            "url": first.get("url", ""),
            "source": first.get("source", ""),
        }
    except Exception as e:
        logger.error(f"Finnhub xatosi ({ticker}): {e}")
        return None

def get_ai_news_comment(ticker: str, headline: str, summary: str) -> str:
    prompt = (
        f"Quyidagi {ticker} aksiyasiga oid yangilikni o'zbek tilida qisqa va aniq tahlil qilib ber:\n"
        f"Sarlavha: {headline}\n"
        f"Qisqacha: {summary}\n\n"
        f"Format:\n1. Asosiy mazmun.\n2. Investorlar uchun ta'siri."
    )
    try:
        resp = model.generate_content(prompt)
        return resp.text.strip()
    except Exception as e:
        logger.error(f"Gemini xatosi: {e}")
        return "AI izohini olishda xatolik yuz berdi."

def analyze_technical(ticker: str) -> str:
    df = yf.download(ticker, period="1y", interval="1d", progress=False, auto_adjust=True)
    if df is None or df.empty:
        return f"`{ticker}` bo'yicha narx ma'lumoti topilmadi."
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    close = df["Close"].dropna()
    if len(close) < 200:
        return f"`{ticker}` uchun EMA(200) tarixi yetarli emas."

    rsi = RSIIndicator(close=close, window=14).rsi().iloc[-1]
    ema20 = EMAIndicator(close=close, window=20).ema_indicator().iloc[-1]
    ema50 = EMAIndicator(close=close, window=50).ema_indicator().iloc[-1]
    ema200 = EMAIndicator(close=close, window=200).ema_indicator().iloc[-1]
    price = float(close.iloc[-1])

    if price > ema200 and ema20 > ema50:
        trend = "YUQORI (Bullish)"
    elif price < ema200 and ema20 < ema50:
        trend = "PAST (Bearish)"
    else:
        trend = "ARALASH / NEYTRAL"

    return (
        f"📊 *{ticker} — D1 texnik holat*\n"
        f"Narx: `{price:.2f}` | Trend: *{trend}*\n"
        f"RSI (14): `{rsi:.1f}`\n"
        f"EMA 20 / 50 / 200: `{ema20:.2f}` / `{ema50:.2f}` / `{ema200:.2f}`"
    )

async def post_report(bot):
    ticker = get_next_ticker()
    news = get_latest_news_with_image(ticker)
    if not news:
        return

    ai_comment = get_ai_news_comment(ticker, news["headline"], news["summary"])
    tech_text = analyze_technical(ticker)
    now_str = datetime.now().strftime("%d.%m.%Y %H:%M")
    
    caption = (
        f"⏰ `{now_str}`\n\n{tech_text}\n\n"
        f"📰 *{ticker} — Yangilik*\n\n"
        f"*{news['headline']}*\n\n"
        f"🤖 *AI izohi:*\n{ai_comment}\n\n"
        f"🔗 Manba: [{news['source']}]({news['url']})"
    )

    if news["image"] and len(caption) <= 1024:
        try:
            await bot.send_photo(chat_id=CHANNEL_ID, photo=news["image"], caption=caption, parse_mode="Markdown")
            return
        except Exception as e:
            logger.error(f"Rasm yuborishda xato: {e}")

    await bot.send_message(chat_id=CHANNEL_ID, text=caption, parse_mode="Markdown")

async def scheduler_loop(application):
    await application.initialize()
    await application.start()
    while True:
        try:
            await post_report(application.bot)
        except Exception as e:
            logger.error(f"Loop xatosi: {e}")
        await asyncio.sleep(43200)

async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text("Bot ishlab turibdi va avtomatik xabar yuborishga sozlangan.", parse_mode="Markdown")

def main() -> None:
    if not BOT_TOKEN or not GEMINI_API_KEY or not FINNHUB_KEY or not CHANNEL_ID:
        raise RuntimeError("Barcha kerakli o'zgaruvchilar o'rnatilmagan!")

    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start_cmd))
    
    loop = asyncio.get_event_loop()
    loop.create_task(scheduler_loop(app))
    app.run_polling()

if __name__ == "__main__":
    main()
