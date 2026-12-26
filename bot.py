import os
import io
import time
import requests
import yfinance as yf
import matplotlib.pyplot as plt
import pytz
from datetime import datetime, timedelta
from dotenv import load_dotenv
from google import genai

load_dotenv()

# Sozlamalar (.env yoki Render Environment Variables dan olinadi)
TELEGRAM_TOKEN = os.getenv("8535679705:AAGlvH6Ue8krz38EwwfGyR0RGjPOgsiJKCU", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
FINNHUB_API_KEY = os.getenv("FINNHUB_API_KEY", "").strip()

# Gemini AI ni sozlash
ai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

# Toshkent vaqt mintaqasi
TASHKENT_TZ = pytz.timezone("Asia/Tashkent")

# Yuborilgan yangiliklar takrorlanmasligi uchun xotira
SENT_TITLES: set[str] = set()


def get_tashkent_time() -> str:
    """Joriy Toshkent vaqtini DD.MM.YYYY HH:MM formatida qaytaradi."""
    now = datetime.now(TASHKENT_TZ)
    return now.strftime("%d.%m.%Y %H:%M")


def generate_stock_chart(ticker: str) -> io.BytesIO | None:
    """Aksiya uchun oxirgi 1 oylik grafik chizib, xotiraga (BytesIO) saqlaydi."""
    try:
        stock = yf.Ticker(ticker)
        hist = stock.history(period="1mo")
        if hist.empty:
            return None

        plt.style.use("dark_background")
        fig, ax = plt.subplots(figsize=(10, 5))

        color = "#00C853" if hist["Close"].iloc[-1] >= hist["Close"].iloc[0] else "#FF3D00"
        ax.plot(hist.index, hist["Close"], color=color, linewidth=2.5)
        ax.fill_between(hist.index, hist["Close"], color=color, alpha=0.15)

        ax.set_title(f"{ticker} — Oxirgi 1 oylik dinamika", fontsize=14, color="white", pad=12)
        ax.set_ylabel("Narx (USD)", fontsize=11, color="white")
        ax.grid(True, linestyle="--", alpha=0.25)
        fig.autofmt_xdate()
        plt.tight_layout()

        buf = io.BytesIO()
        plt.savefig(buf, format="png", dpi=150)
        buf.seek(0)
        plt.close(fig)
        return buf
    except Exception as e:
        print(f"Grafik chizishda xatolik ({ticker}): {e}")
        return None


def translate_and_analyze(title: str, summary: str, ticker: str) -> tuple[str, str]:
    """Yangilikni to'liq o'zbekchaga tarjima qiladi va oxiriga AI izoh yozadi."""
    fallback_comment = (
        f"Ushbu xabar {ticker} aksiyasi bo‘yicha qisqa va o‘rta muddatli "
        f"savdolarda investorlar e’tiborini kuchaytirishi mumkin."
    )
    if not ai_client:
        return title, fallback_comment

    prompt = f"""
Siz professional moliya tahlilchisisiz. Quyidagi yangilikni to'liq, ravon o'zbek tiliga tarjima qiling va {ticker} aksiyasi uchun qisqa tahliliy izoh bering.
Javobda inglizcha gaplar qolmasin (faqat aksiya tikerlari va brend nomlari qolishi mumkin).

Sarlavha: {title}
Qisqacha mazmun: {summary}

Javobni aynan quyidagi formatda bering:
SARLAVHA: (o'zbekcha sarlavha)
IZOH: (2-3 gapdan iborat o'zbekcha AI tahliliy izohi)
"""
    try:
        response = ai_client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
        )
        text = (response.text or "").strip()
        uz_title = title
        ai_comment = fallback_comment

        if "SARLAVHA:" in text and "IZOH:" in text:
            parts = text.split("IZOH:", 1)
            uz_title = parts[0].replace("SARLAVHA:", "").strip() or title
            ai_comment = parts[1].strip() or fallback_comment
        elif text:
            ai_comment = text

        return uz_title, ai_comment
    except Exception as e:
        print(f"AI xatolik: {e}")
        return title, fallback_comment


def fetch_finnhub_news(ticker: str) -> dict | None:
    """Finnhub API orqali oxirgi 2 kunlik yangilik va uning haqiqiy manbasini oladi."""
    if not FINNHUB_API_KEY:
        return None
    try:
        now_tz = datetime.now(TASHKENT_TZ)
        to_date = now_tz.strftime("%Y-%m-%d")
        from_date = (now_tz - timedelta(days=2)).strftime("%Y-%m-%d")

        url = "https://finnhub.io/api/v1/company-news"
        params = {
            "symbol": ticker,
            "from": from_date,
            "to": to_date,
            "token": FINNHUB_API_KEY,
        }
        resp = requests.get(url, params=params, timeout=15)
        resp.raise_for_status()
        items = resp.json()
        if not isinstance(items, list) or not items:
            return None

        first = items[0]
        title = (first.get("headline") or "").strip()
        summary = (first.get("summary") or "").strip()
        source = (first.get("source") or "Finnhub").strip()
        if not title:
            return None
        return {"title": title, "summary": summary, "source": source}
    except Exception as e:
        print(f"Finnhub xatolik ({ticker}): {e}")
        return None


def fetch_yfinance_news(ticker: str) -> dict | None:
    """Zaxira sifatida Yahoo Finance dan eng so'nggi yangilikni oladi."""
    try:
        stock = yf.Ticker(ticker)
        news_list = stock.news
        if not news_list:
            return None

        item = news_list[0]
        content = item.get("content", item)
        title = (content.get("title") or "").strip()
        summary = (content.get("summary") or content.get("description") or "").strip()

        provider = content.get("provider", {})
        if isinstance(provider, dict):
            source = (provider.get("displayName") or "").strip()
        else:
            source = (item.get("publisher") or "").strip()

        if not source:
            source = "Yahoo Finance"
        if not title:
            return None

        return {"title": title, "summary": summary, "source": source}
    except Exception as e:
        print(f"Yahoo Finance xatolik ({ticker}): {e}")
        return None


def fetch_latest_news(ticker: str) -> dict | None:
    """Avval Finnhub, bo'lmasa Yahoo Finance dan yangilik oladi."""
    return fetch_finnhub_news(ticker) or fetch_yfinance_news(ticker)


def send_telegram_post(caption: str, image_buf: io.BytesIO | None):
    """Xabarni grafik rasm bilan (yoki rasmsiz) Telegram kanalga yuboradi."""
    if not TELEGRAM_TOKEN or not CHANNEL_ID:
        print("TELEGRAM_TOKEN yoki CHANNEL_ID sozlanmagan.")
        return

    if image_buf:
        url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendPhoto"
        files = {"photo": ("chart.png", image_buf, "image/png")}
        data = {
            "chat_id": CHANNEL_ID,
            "caption": caption,
            "parse_mode": "HTML",
        }
        resp = requests.post(url, data=data, files=files, timeout=30)
    else:
        url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
        data = {
            "chat_id": CHANNEL_ID,
            "text": caption,
            "parse_mode": "HTML",
        }
        resp = requests.post(url, data=data, timeout=30)

    print("Telegram javobi:", resp.status_code, resp.text)


def run_job():
    tickers = ["AAPL", "TSLA", "NVDA", "MSFT"]

    for ticker in tickers:
        news = fetch_latest_news(ticker)
        if not news or news["title"] in SENT_TITLES:
            continue

        SENT_TITLES.add(news["title"])
        uz_title, ai_comment = translate_and_analyze(
            news["title"], news["summary"], ticker
        )
        chart_buf = generate_stock_chart(ticker)
        current_time = get_tashkent_time()

        caption = (
            f"📊 <b>{uz_title}</b>\n\n"
            f"🕒 Vaqt: {current_time}\n"
            f"📰 Manba: {news['source']}\n\n"
            f"🤖 <b>AI izohi:</b>\n{ai_comment}\n\n"
            f"Kanal @bbloomberg_uz"
        )

        send_telegram_post(caption, chart_buf)
        time.sleep(5)


if __name__ == "__main__":
    print(f"Bot ishga tushdi ({get_tashkent_time()} Toshkent vaqti)...")
    while True:
        run_job()
        time.sleep(3600)
