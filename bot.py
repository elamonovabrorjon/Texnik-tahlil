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
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# Render Environment Variables dan olinadigan kalitlar
BOT_TOKEN = "TELEGRAM_BOT_TOKEN"
GEMINI_API_KEY = "GEMINI_API_KEY"
FINNHUB_KEY = "FINNHUB_API_KEY"
CHANNEL_ID = "TELEGRAM_CHANNEL_ID"

genai.configure(api_key=GEMINI_API_KEY)
model = genai.GenerativeModel("gemini-1.5-flash")
finnhub_client = finnhub.Client(api_key=FINNHUB_KEY)


def get_latest_news_with_image(ticker: str):
    """Finnhub'dan oxirgi 7 kunlik yangilik va rasmni oladi."""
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

        # Avval rasmi bor yangilikni qidiramiz
        for item in news_list[:10]:
            if item.get("image"):
                return {
                    "headline": item.get("headline", ""),
                    "summary": item.get("summary", ""),
                    "image": item.get("image", ""),
                    "url": item.get("url", ""),
                    "source": item.get("source", ""),
                }

        # Agar birortasida rasm bo'lmasa, birinchisini qaytaramiz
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
    """Yangilikka Gemini AI orqali o'zbekcha izoh va tahlil yozadi."""
    prompt = (
        f"Quyidagi {ticker} aksiyasiga oid yangilikni o'zbek tilida qisqa va aniq tahlil qilib ber:\n"
        f"Sarlavha: {headline}\n"
        f"Qisqacha: {summary}\n\n"
        f"Format (3-4 qator, londa bo'lsin):\n"
        f"1. Yangilikning asosiy mazmuni.\n"
        f"2. Investorlar uchun ta'siri (Ijobiy / Salbiy / Neytral va nega)."
    )
    try:
        resp = model.generate_content(prompt)
        return resp.text.strip()
    except Exception as e:
        logger.error(f"Gemini xatosi: {e}")
        return "AI izohini olishda xatolik yuz berdi."


def analyze_technical(ticker: str) -> str:
    """D1 texnik ko'rsatkichlar (RSI va EMA)."""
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


async def send_news_post(chat_id, context: ContextTypes.DEFAULT_TYPE, ticker: str, include_tech: bool = False):
    news = get_latest_news_with_image(ticker)
    if not news:
        await context.bot.send_message(chat_id=chat_id, text=f"{ticker} bo'yicha yangilik topilmadi.")
        return

    ai_comment = get_ai_news_comment(ticker, news["headline"], news["summary"])

    caption = (
        f"📰 *{ticker} — Yangilik*\n\n"
        f"*{news['headline']}*\n\n"
        f"🤖 *AI izohi:*\n{ai_comment}\n\n"
        f"🔗 Manba: [{news['source']}]({news['url']})"
    )

    if include_tech:
        tech_text = analyze_technical(ticker)
        caption = f"{tech_text}\n\n{caption}"

    # Telegram rasm caption limiti 1024 belgi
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
            logger.error(f"Rasm yuborishda xato: {e}")

    await context.bot.send_message(
        chat_id=chat_id,
        text=caption,
        parse_mode="Markdown",
        disable_web_page_preview=False,
    )


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "Bot ishga tushdi!\n\n"
        "Buyruqlar:\n"
        "• `/news NVDA` — Rasm + yangilik + AI izohi\n"
        "• `/check NVDA` — Texnik tahlil + rasm + yangilik + AI izohi",
        parse_mode="Markdown",
    )


async def news_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.args:
        await update.message.reply_text("Ticker kiriting. Masalan: `/news AAPL`", parse_mode="Markdown")
        return
    ticker = context.args[0].strip().upper()
    await update.message.reply_text(f"`{ticker}` yangiligi va rasmi olinmoqda...", parse_mode="Markdown")
    await send_news_post(update.effective_chat.id, context, ticker, include_tech=False)


async def check_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.args:
        await update.message.reply_text("Ticker kiriting. Masalan: `/check NVDA`", parse_mode="Markdown")
        return
    ticker = context.args[0].strip().upper()
    await update.message.reply_text(f"`{ticker}` tahlil qilinmoqda...", parse_mode="Markdown")
    await send_news_post(update.effective_chat.id, context, ticker, include_tech=True)


def main() -> None:
    if not BOT_TOKEN or not GEMINI_API_KEY or not FINNHUB_KEY:
        raise RuntimeError("TELEGRAM_BOT_TOKEN, GEMINI_API_KEY yoki FINNHUB_API_KEY o'rnatilmagan!")

    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("news", news_cmd))
    app.add_handler(CommandHandler("check", check_cmd))
    app.run_polling()


if __name__ == "__main__":
    main()

