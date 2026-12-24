import os
import io
import time
import requests
import yfinance as yf
import matplotlib.pyplot as plt
import pytz
from datetime import datetime
from dotenv import load_dotenv
from google import genai

load_dotenv()

# Sozlamalar (.env yoki Render Environment Variables dan olinadi)
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()

# Gemini AI ni sozlash
ai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

# Toshkent vaqt mintaqasi
TASHKENT_TZ = pytz.timezone("Asia/Tashkent")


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
    if not ai_client:
        return (
            title,
            f"{ticker} aksiyasi atrofidagi bu yangilik bozordagi investorlar kayfiyatiga ta'sir ko'rsatishi mumkin."
        )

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
        text = response.text.strip()
        uz_title = title
        ai_comment = ""

        if "SARLAVHA:" in text and "IZOH:" in text:
            parts = text.split("IZOH:")
            uz_title = parts[0].replace("SARLAVHA:", "").strip()
            ai_comment = parts[1].strip()
        else:
            ai_comment = text

        return uz_title, ai_comment
    except Exception as e:
        print(f"AI xatolik: {e}")
        # Xatolik yuz bersa ham kanalga inglizcha yoki xunuk xato matni chiqmaydi
        return (
            title,
            f"Ushbu xabar {ticker} bo‘yicha qisqa va o‘rta muddatli savdolarda faollikni oshirishi kutilmoqda."
        )


def fetch_latest_news(ticker: str) -> dict | None:
    """Yahoo Finance dan eng so'nggi yangilik va uning haqiqiy manbasini oladi."""
    try:
        stock = yf.Ticker(ticker)
        news_list = stock.news
        if not news_list:
            return None

        item = news_list[0]
        # yfinance yangi va eski formatlarini qo'llab-quvvatlash
        content = item.get("content", item)
        title = content.get("title", "")
        summary = content.get("summary", "") or content.get("description", "")

        # Haqiqiy manbani aniqlash
        provider = content.get("provider", {})
        if isinstance(provider, dict):
            source = provider.get("displayName", "")
        else:
            source = item.get("publisher", "")

        if not source:
            source = "Yahoo Finance"

        if not title:
            return None

        return {"title": title, "summary": summary, "source": source}
    except Exception as e:
        print(f"Yangilik olishda xatolik ({ticker}): {e}")
        return None


def send_telegram_post(caption: str, image_buf: io.BytesIO | None):
    """Xabarni grafik rasm bilan (yoki rasmsiz) Telegram kanalga yuboradi."""
    if image_buf:
        url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendPhoto"
        files = {"photo": ("chart.png", image_buf, "image/png")}
        data = {
            "chat_id": CHANNEL_ID,
            "caption": caption,
            "parse_mode": "HTML"
        }
        resp = requests.post(url, data=data, files=files, timeout=30)
    else:
        url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
        data = {
            "chat_id": CHANNEL_ID,
            "text": caption,
            "parse_mode": "HTML"
        }
        resp = requests.post(url, data=data, timeout=30)

    print("Telegram javobi:", resp.status_code, resp.text)


def run_job():
    # Kuzatiladigan aksiyalar ro'yxati
    tickers = ["AAPL", "TSLA", "NVDA", "MSFT"]
    sent_titles = set()

    for ticker in tickers:
        news = fetch_latest_news(ticker)
        if not news or news["title"] in sent_titles:
            continue

        sent_titles.add(news["title"])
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
        # Har 1 soatda (3600 soniya) bir marta yangiliklarni tekshiradi
        time.sleep(3600)
