import io
import os
import time
from datetime import datetime, timedelta

import matplotlib.pyplot as plt
import pytz
import requests
import yfinance as yf
from dotenv import load_dotenv
from google import genai

load_dotenv()


def clean_env(name: str, default: str = "") -> str:
    val = os.getenv(name, default)
    return (val or "").strip().strip('"').strip("'")


TELEGRAM_TOKEN = clean_env("TELEGRAM_TOKEN")
CHANNEL_ID = clean_env("CHANNEL_ID", "@bbloomberg_uz")
GEMINI_API_KEY = clean_env("GEMINI_API_KEY")
FINNHUB_API_KEY = clean_env("FINNHUB_API_KEY")

ai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None
TASHKENT_TZ = pytz.timezone("Asia/Tashkent")
SENT_TITLES: set[str] = set()


def get_tashkent_time() -> str:
    return datetime.now(TASHKENT_TZ).strftime("%d.%m.%Y %H:%M")


def validate_telegram_token() -> bool:
    if not TELEGRAM_TOKEN or ":" not in TELEGRAM_TOKEN:
        print("XATO: TELEGRAM_TOKEN noto'g'ri yoki bo'sh.")
        return False
    try:
        r = requests.get(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/getMe", timeout=15)
        data = r.json()
        if r.status_code == 200 and data.get("ok"):
            print("Telegram bot aniqlandi:", data["result"].get("username"))
            return True
        print("Telegram getMe xatosi:", r.status_code, data)
        return False
    except Exception as e:
        print("Telegram getMe ulanish xatosi:", e)
        return False


def generate_stock_chart(ticker: str) -> io.BytesIO | None:
    try:
        hist = yf.Ticker(ticker).history(period="1mo")
        if hist.empty or len(hist) < 2:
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
        plt.close(fig)
        buf.seek(0)
        return buf
    except Exception as e:
        print(f"Grafik chizishda xatolik ({ticker}): {e}")
        return None


def translate_and_analyze(title: str, summary: str, ticker: str) -> tuple[str, str]:
    fallback_comment = (
        f"Ushbu xabar {ticker} aksiyasi bo'yicha qisqa va o'rta muddatli "
        f"savdolarda investorlar e'tiborini kuchaytirishi mumkin."
    )
    if not ai_client:
        return title, fallback_comment

    prompt = (
        f"Siz professional moliya tahlilchisisiz. Quyidagi yangilikni o'zbek tiliga "
        f"tarjima qiling va {ticker} uchun 2-3 gaplik qisqa izoh bering.\n"
        f"Format:\nSARLAVHA: ...\nIZOH: ...\n\n"
        f"Sarlavha: {title}\nMazmun: {summary}"
    )
    try:
        response = ai_client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
        )
        text = (response.text or "").strip()
        if "SARLAVHA:" in text and "IZOH:" in text:
            head, comment = text.split("IZOH:", 1)
            uz_title = head.replace("SARLAVHA:", "").strip() or title
            return uz_title, (comment.strip() or fallback_comment)
        return title, (text or fallback_comment)
    except Exception as e:
        print(f"AI xatolik: {e}")
        return title, fallback_comment


def fetch_finnhub_news(ticker: str) -> dict | None:
    if not FINNHUB_API_KEY:
        return None
    try:
        now_tz = datetime.now(TASHKENT_TZ)
        params = {
            "symbol": ticker,
            "from": (now_tz - timedelta(days=2)).strftime("%Y-%m-%d"),
            "to": now_tz.strftime("%Y-%m-%d"),
            "token": FINNHUB_API_KEY,
        }
        resp = requests.get("https://finnhub.io/api/v1/company-news", params=params, timeout=15)
        resp.raise_for_status()
        items = resp.json()
        if not isinstance(items, list) or not items:
            return None
        first = items[0]
        title = (first.get("headline") or "").strip()
        if not title:
            return None
        return {
            "title": title,
            "summary": (first.get("summary") or "").strip(),
            "source": (first.get("source") or "Finnhub").strip(),
        }
    except Exception as e:
        print(f"Finnhub xatolik ({ticker}): {e}")
        return None


def fetch_yfinance_news(ticker: str) -> dict | None:
    try:
        news_list = yf.Ticker(ticker).news
        if not news_list:
            return None
        item = news_list[0]
        content = item.get("content", item)
        title = (content.get("title") or "").strip()
        if not title:
            return None
        provider = content.get("provider", {})
        source = (
            provider.get("displayName")
            if isinstance(provider, dict)
            else item.get("publisher")
        ) or "Yahoo Finance"
        return {
            "title": title,
            "summary": (content.get("summary") or content.get("description") or "").strip(),
            "source": str(source).strip(),
        }
    except Exception as e:
        print(f"Yahoo Finance xatolik ({ticker}): {e}")
        return None


def fetch_latest_news(ticker: str) -> dict | None:
    return fetch_finnhub_news(ticker) or fetch_yfinance_news(ticker)


def send_telegram_post(caption: str, image_buf: io.BytesIO | None) -> None:
    if not TELEGRAM_TOKEN or not CHANNEL_ID:
        print("TELEGRAM_TOKEN yoki CHANNEL_ID sozlanmagan.")
        return

    safe_caption = caption[:1020]
    try:
        if image_buf:
            image_buf.seek(0)
            resp = requests.post(
                f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendPhoto",
                data={"chat_id": CHANNEL_ID, "caption": safe_caption, "parse_mode": "HTML"},
                files={"photo": ("chart.png", image_buf, "image/png")},
                timeout=30,
            )
            if resp.status_code == 200 and resp.json().get("ok"):
                print("Telegramga rasm bilan yuborildi.")
                return
            print("sendPhoto xatosi, matnga o'tilmoqda:", resp.status_code, resp.text)

        resp = requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
            data={"chat_id": CHANNEL_ID, "text": caption[:4090], "parse_mode": "HTML"},
            timeout=30,
        )
        print("Telegram sendMessage javobi:", resp.status_code, resp.text)
    except Exception as e:
        print("Telegram yuborishda xatolik:", e)


def run_job() -> None:
    for ticker in ["AAPL", "TSLA", "NVDA", "MSFT"]:
        news = fetch_latest_news(ticker)
        if not news or news["title"] in SENT_TITLES:
            continue

        SENT_TITLES.add(news["title"])
        uz_title, ai_comment = translate_and_analyze(news["title"], news["summary"], ticker)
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
    token_ok = validate_telegram_token()
    while True:
        if token_ok:
            run_job()
        else:
            token_ok = validate_telegram_token()
        time.sleep(3600)
