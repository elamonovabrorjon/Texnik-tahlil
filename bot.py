import asyncio
import logging
import os
from datetime import datetime, timedelta

import finnhub
import google.generativeai as genai
import pandas as pd
import yfinance as yf
from ta.momentum import RSIIndicator
from ta.trend import EMAIndicator
from telegram import Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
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
model = genai.GenerativeModel("gemini-2.5-flash")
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
        logger.error("Finnhub xatosi (%s): %s", ticker, e)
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
        return (resp.text or "").strip() or "AI izohi bo'sh qaytdi."
    except Exception as e:
        logger.error("Gemini xatosi: %s", e)
        return "AI izohini olishda xatolik yuz berdi."


def analyze_technical(ticker: str) -> str:
    df = yf.download(ticker, period="1y", interval="1d", progress=False, auto_adjust=True)
    if df is None or df.empty:
        return f"{ticker} bo'yicha narx ma'lumoti topilmadi."
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    close = df["Close"].dropna()
    if len(close) < 200:
        return f"{ticker} uchun EMA(200) tarixi yetarli emas."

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
        f"📊 {ticker} — D1 texnik holat\n"
        f"Narx: {price:.2f} | Trend: {trend}\n"
        f"RSI (14): {rsi:.1f}\n"
        f"EMA 20 / 50 / 200: {ema20:.2f} / {ema50:.2f} / {ema200:.2f}"
    )


async def post_report(bot) -> None:
    ticker = get_next_ticker()
    news = await asyncio.to_thread(get_latest_news_with_image, ticker)
    if not news:
        logger.info("%s uchun yangilik topilmadi.", ticker)
        return

    ai_comment = await asyncio.to_thread(
        get_ai_news_comment, ticker, news["headline"], news["summary"]
    )
    tech_text = await asyncio.to_thread(analyze_technical, ticker)
    now_str = datetime.now().strftime("%d.%m.%Y %H:%M")

    caption = (
        f"⏰ {now_str}\n\n{tech_text}\n\n"
        f"📰 {ticker} — Yangilik\n\n"
        f"{news['headline']}\n\n"
        f"🤖 AI izohi:\n{ai_comment}\n\n"
        f"🔗 Manba: {news['source']} — {news['url']}"
    )

    if news["image"] and len(caption) <= 1024:
        try:
            await bot.send_photo(chat_id=CHANNEL_ID, photo=news["image"], caption=caption)
            return
        except TelegramError as e:
            logger.warning("Rasm yuborilmadi, matn yuboriladi: %s", e)

    for i in range(0, len(caption), 4000):
        await bot.send_message(
            chat_id=CHANNEL_ID,
            text=caption[i : i + 4000],
            disable_web_page_preview=True,
        )


async def scheduler_loop(app) -> None:
    while True:
        try:
            await post_report(app.bot)
        except Exception as e:
            logger.error("Loop xatosi: %s", e)
        await asyncio.sleep(43200)


async def post_init(app) -> None:
    app.create_task(scheduler_loop(app))


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        await update.message.reply_text(
            "Bot ishlab turibdi va avtomatik xabar yuborishga sozlangan.",
            parse_mode=ParseMode.MARKDOWN,
        )


def main() -> None:
    if not all([BOT_TOKEN, GEMINI_API_KEY, FINNHUB_KEY, CHANNEL_ID]):
        raise RuntimeError("Barcha kerakli o'zgaruvchilar o'rnatilmagan!")

    app = ApplicationBuilder().token(BOT_TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
