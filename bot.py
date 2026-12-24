import logging
import os
from datetime import datetime, timedelta, timezone
import finnhub
from google import genai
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

# Render Environment Variables kalitlari
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
FINNHUB_KEY = os.getenv("FINNHUB_API_KEY")
TELEGRAM_CHANNEL_ID = os.getenv("TELEGRAM_CHANNEL_ID")

genai_client = genai.Client(api_key=GEMINI_API_KEY)
finnhub_client = finnhub.Client(api_key=FINNHUB_KEY)

# Navbat bilan almashtiriladigan aksiyalar
TICKER_ROTATION = ["NVDA", "AAPL", "MSFT"]
rotation_index = 0


def get_next_ticker() -> str:
    global rotation_index
    ticker = TICKER_ROTATION[rotation_index]
    rotation_index = (rotation_index + 1) % len(TICKER_ROTATION)
    return ticker


def get_latest_news_with_image(ticker: str):
    today = datetime.now(timezone.utc)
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
        f"Format (3-4 qator, lo'nda bo'lsin):\n"
        f"1. Yangilikning asosiy mazmuni.\n"
        f"2. Investorlar uchun ta'siri."
    )
    try:
        resp = genai_client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
        )
        return (resp.text or "").strip() or "AI izohi bo'sh qaytdi."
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


async def send_report_to_target(context: ContextTypes.DEFAULT_TYPE, chat_id, ticker: str):
    news = get_latest_news_with_image(ticker)
    if not news:
        await context.bot.send_message(chat_id=chat_id, text=f"{ticker} bo'yicha yangilik topilmadi.")
        return

    ai_comment = get_ai_news_comment(ticker, news["headline"], news["summary"])
    tech_text = analyze_technical(ticker)

    caption = (
        f"{tech_text}\n\n"
        f"📰 *{ticker} — Yangilik*\n\n"
        f"*{news['headline']}*\n\n"
        f"🤖 *AI izohi:*\n{ai_comment}\n\n"
        f"🔗 Manba: [{news['source']}]({news['url']})"
    )

    if news["image"] and len(caption) <= 1024:
        try:
            await context.bot.send_photo(
                chat_id=chat_id,
                photo=news["image"],
                caption=caption,
                parse_mode="Markdown",
            )
            return
        except Exception as e:
            logger.error(f"Rasm yuborishda xato ({chat_id}): {e}")

    await context.bot.send_message(
        chat_id=chat_id,
        text=caption,
        parse_mode="Markdown",
        disable_web_page_preview=False,
    )


async def send_cyclic_report(context: ContextTypes.DEFAULT_TYPE):
    ticker = get_next_ticker()
    user_chat_id = context.job.chat_id

    await send_report_to_target(context, user_chat_id, ticker)

    if TELEGRAM_CHANNEL_ID:
        try:
            channel_id = int(TELEGRAM_CHANNEL_ID) if TELEGRAM_CHANNEL_ID.lstrip("-").isdigit() else TELEGRAM_CHANNEL_ID
            await send_report_to_target(context, channel_id, ticker)
        except Exception as e:
            logger.error(f"Kanalga yuborishda xato: {e}")


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    context.job_queue.run_once(send_cyclic_report, 1, chat_id=chat_id, name=str(chat_id))
    await update.message.reply_text("Navbatdagi aksiya tahlili bot va kanalga tayyorlanmoqda...")


def main() -> None:
    missing = [
        name
        for name, val in [
            ("TELEGRAM_BOT_TOKEN", BOT_TOKEN),
            ("GEMINI_API_KEY", GEMINI_API_KEY),
            ("FINNHUB_API_KEY", FINNHUB_KEY),
            ("TELEGRAM_CHANNEL_ID", TELEGRAM_CHANNEL_ID),
        ]
        if not val
    ]
    if missing:
        raise RuntimeError(f"Render Environment Variablesda yetishmayotgan kalitlar: {', '.join(missing)}")

    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.run_polling()


if __name__ == "__main__":
    main()
