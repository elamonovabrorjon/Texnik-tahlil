import os
import io
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
from datetime import datetime, time
import pytz
import requests
import pandas as pd
import yfinance as yf
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes


def clean_env(key: str, default: str | None = None) -> str | None:
    val = os.getenv(key)
    if val is None:
        return default
    cleaned = val.strip().strip('"').strip("'")
    return cleaned if cleaned else default


# ==================== ENV SOZLAMALARI ====================
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN")
CHANNEL_ID = os.getenv("CHANNEL_ID") or "@bbloomberg_uz"
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
FINNHUB_API_KEY = os.getenv("FINNHUB_API_KEY")


BRAND_NAME = "bbloomberg_uz"
TASHKENT_TZ = pytz.timezone("Asia/Tashkent")
WATCHLIST = ["NVDA", "AAPL", "TSM", "AVGO", "AMD", "MSFT", "PLTR"]


# ==================== RENDER PORT (HEALTH CHECK) ====================
class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, format, *args):
        pass


def run_health_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), HealthCheckHandler)
    server.serve_forever()


# ==================== YORDAMCHI FUNKSIYALAR ====================
def get_tashkent_time() -> str:
    return datetime.now(TASHKENT_TZ).strftime("%d.%m.%Y | %H:%M (Toshkent)")


def calculate_rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.where(delta > 0, 0.0).rolling(window=period).mean()
    loss = (-delta.where(delta < 0, 0.0)).rolling(window=period).mean()
    rs = gain / loss.replace(0, pd.NA)
    return 100 - (100 / (1 + rs))


def fetch_finnhub_news_line(ticker: str) -> str | None:
    if not FINNHUB_API_KEY:
        return None
    try:
        today = datetime.now(TASHKENT_TZ).strftime("%Y-%m-%d")
        resp = requests.get(
            "https://finnhub.io/api/v1/company-news",
            params={"symbol": ticker, "from": today, "to": today, "token": FINNHUB_API_KEY},
            timeout=10,
        )
        if resp.status_code != 200:
            return None
        items = resp.json()
        if isinstance(items, list) and items:
            headline = str(items[0].get("headline", "")).strip()
            source = str(items[0].get("source", "Finnhub")).strip()
            if headline:
                return f"📰 <b>Yangilik ({source}):</b> {headline[:160]}"
    except Exception:
        return None
    return None


def polish_caption_with_gemini(text: str) -> str:
    """Ixtiyoriy: GEMINI_API_KEY bor bo'lsa, matnni qisqa tahrirlaydi; bo'lmasa asl matnni qaytaradi."""
    if not GEMINI_API_KEY:
        return text
    try:
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"gemini-2.0-flash:generateContent?key={GEMINI_API_KEY}"
        )
        prompt = (
            "Quyidagi Telegram postni HTML teglarini (<b>, <i>) va raqam/manba/bbloomberg_uz "
            "brendingini o'zgartirmasdan, o'zbek tilida ixcham va ravon qil:\n\n" + text
        )
        resp = requests.post(
            url,
            json={"contents": [{"parts": [{"text": prompt}]}]},
            timeout=12,
        )
        if resp.status_code == 200:
            data = resp.json()
            candidates = data.get("candidates") or []
            parts = (candidates[0].get("content") or {}).get("parts") or []
            out = (parts[0].get("text") or "").strip()
            if out and BRAND_NAME in out:
                return out
    except Exception:
        pass
    return text


# ==================== 1. TEXNIK TAHLIL ====================
def generate_tech_analysis(ticker: str):
    df = yf.download(ticker, period="1y", interval="1d", progress=False)
    if df.empty or len(df) < 50:
        return None, None

    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    df["EMA20"] = df["Close"].ewm(span=20, adjust=False).mean()
    df["EMA50"] = df["Close"].ewm(span=50, adjust=False).mean()
    df["EMA200"] = df["Close"].ewm(span=200, adjust=False).mean()
    df["RSI"] = calculate_rsi(df["Close"], 14)

    last = df.iloc[-1]
    prev = df.iloc[-2]
    price = float(last["Close"])
    prev_close = float(prev["Close"])
    change_pct = ((price - prev_close) / prev_close) * 100 if prev_close else 0.0
    ema20 = float(last["EMA20"])
    ema50 = float(last["EMA50"])
    ema200 = float(last["EMA200"])
    rsi = float(last["RSI"]) if pd.notna(last["RSI"]) else 50.0

    if price > ema20 > ema50:
        trend = "KUCHLI O'SISH (Bullish)"
    elif price < ema20 < ema50:
        trend = "TUSHISH (Bearish)"
    else:
        trend = "KONSOLIDATSIYA"

    plot_df = df.tail(90)
    fig, (ax1, ax2) = plt.subplots(
        2, 1, figsize=(10, 6.5), gridspec_kw={"height_ratios": [3, 1]}, facecolor="#0e1117"
    )
    for ax in (ax1, ax2):
        ax.set_facecolor("#0e1117")
        ax.tick_params(colors="white")
        ax.grid(color="#2a2e39", linestyle="--", linewidth=0.5)
        for spine in ax.spines.values():
            spine.set_color("#2a2e39")

    ax1.plot(plot_df.index, plot_df["Close"], label="Narx", color="#00bfff", linewidth=2)
    ax1.plot(plot_df.index, plot_df["EMA20"], label="EMA 20", color="#00ff88", linewidth=1.2, linestyle="--")
    ax1.plot(plot_df.index, plot_df["EMA50"], label="EMA 50", color="#ffaa00", linewidth=1.2, linestyle="--")
    ax1.plot(plot_df.index, plot_df["EMA200"], label="EMA 200", color="#ff4d4d", linewidth=1.5)
    ax1.set_title(f"{ticker} (D1) | ${price:.2f} ({change_pct:+.2f}%)", color="white", fontsize=14, fontweight="bold")
    ax1.legend(loc="upper left", facecolor="#1a1f2c", labelcolor="white")

    ax2.plot(plot_df.index, plot_df["RSI"], color="#c586c0", linewidth=1.5)
    ax2.axhline(70, color="#ff4d4d", linestyle="--", linewidth=0.8)
    ax2.axhline(30, color="#00ff88", linestyle="--", linewidth=0.8)
    ax2.set_ylim(0, 100)
    ax2.set_ylabel("RSI (14)", color="white")

    now_str = get_tashkent_time()
    fig.text(0.98, 0.01, f"{BRAND_NAME} | {now_str}", color="#888888", fontsize=9, ha="right")
    plt.tight_layout()

    buf = io.BytesIO()
    plt.savefig(buf, format="png", dpi=150, facecolor=fig.get_facecolor())
    buf.seek(0)
    plt.close(fig)

    news_line = fetch_finnhub_news_line(ticker)
    news_block = f"\n{news_line}\n" if news_line else "\n"

    caption = (
        f"📊 <b>TEXNIK TAHLIL: #{ticker}</b>\n\n"
        f"💵 <b>Joriy narx:</b> ${price:.2f} ({change_pct:+.2f}%)\n"
        f"📈 <b>Trend:</b> {trend}\n"
        f"▫️ EMA 20: ${ema20:.2f} | EMA 50: ${ema50:.2f} | EMA 200: ${ema200:.2f}\n"
        f"⚡ <b>RSI (14):</b> {rsi:.1f}"
        f"{news_block}"
        f"🕒 {now_str}\n"
        f"📌 Manba: Yahoo Finance{' + Finnhub' if news_line else ''} | <b>{BRAND_NAME}</b>"
    )
    caption = polish_caption_with_gemini(caption)
    return buf, caption


# ==================== 2. INSAYDER VA FOND HARAKATI ====================
def generate_insider_report(ticker: str):
    stock = yf.Ticker(ticker)
    try:
        tx = stock.insider_transactions
        if tx is None or tx.empty:
            return None, None
        tx = tx.head(5)
    except Exception:
        return None, None

    now_str = get_tashkent_time()
    fig, ax = plt.subplots(figsize=(10, 4), facecolor="#0e1117")
    ax.axis("off")
    ax.set_title(f"INSAYDER VA FOND HARAKATI — {ticker}", color="white", fontsize=14, fontweight="bold", pad=15)

    rows = []
    text_lines = []
    for _, row in tx.iterrows():
        insider = str(row.get("Insider", "Noma'lum"))[:22]
        shares = int(row.get("Shares", 0)) if pd.notna(row.get("Shares")) else 0
        val = float(row.get("Value", 0)) if pd.notna(row.get("Value")) else 0.0
        txt = str(row.get("Text", "")).lower()
        is_buy = "purchase" in txt or "buy" in txt
        action = "🟢 OLISH" if is_buy else "🔴 SOTISH"
        date_str = str(row.get("Start Date", ""))[:10]

        rows.append([date_str, insider, "OLISH" if is_buy else "SOTISH", f"{shares:,}", f"${val:,.0f}"])
        text_lines.append(f"{action} | <b>{insider}</b> ({shares:,} dona, ~${val:,.0f}) | {date_str}")

    table = ax.table(
        cellText=rows,
        colLabels=["Sana", "Insayder / Fond", "Amal", "Miqdori", "Summa"],
        loc="center",
        cellLoc="center",
    )
    table.auto_set_font_size(False)
    table.set_fontsize(10)
    table.scale(1, 1.8)

    for (i, _), cell in table.get_celld().items():
        cell.set_edgecolor("#2a2e39")
        if i == 0:
            cell.set_facecolor("#1f2937")
            cell.set_text_props(color="#00bfff", fontweight="bold")
        else:
            cell.set_facecolor("#111827")
            cell.set_text_props(color="white")

    fig.text(0.98, 0.03, f"{BRAND_NAME} | {now_str}", color="#888888", fontsize=9, ha="right")
    plt.tight_layout()

    buf = io.BytesIO()
    plt.savefig(buf, format="png", dpi=150, facecolor=fig.get_facecolor())
    buf.seek(0)
    plt.close(fig)

    caption = (
        f"🏛 <b>INSAYDER VA FOND HARAKATI: #{ticker}</b>\n\n"
        + "\n".join(text_lines)
        + f"\n\n🕒 {now_str}\n"
        + f"📌 Manba: SEC EDGAR / Yahoo Finance | <b>{BRAND_NAME}</b>"
    )
    return buf, caption


# ==================== BUYRUQLAR VA JADVAL ====================
async def send_daily_briefing(context: ContextTypes.DEFAULT_TYPE):
    if not CHANNEL_ID:
        return
    for ticker in WATCHLIST[:3]:
        img, caption = generate_tech_analysis(ticker)
        if img and caption:
            await context.bot.send_photo(chat_id=CHANNEL_ID, photo=img, caption=caption, parse_mode="HTML")
        ins_img, ins_caption = generate_insider_report(ticker)
        if ins_img and ins_caption:
            await context.bot.send_photo(chat_id=CHANNEL_ID, photo=ins_img, caption=ins_caption, parse_mode="HTML")


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f"✅ <b>{BRAND_NAME}</b> ishga tushdi.\n"
        "• /tahlil NVDA\n"
        "• /insider NVDA",
        parse_mode="HTML",
    )


async def cmd_tahlil(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ticker = context.args[0].upper() if context.args else "NVDA"
    img, caption = generate_tech_analysis(ticker)
    if img:
        await update.message.reply_photo(photo=img, caption=caption, parse_mode="HTML")
    else:
        await update.message.reply_text(f"{ticker} uchun ma'lumot topilmadi.")


async def cmd_insider(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ticker = context.args[0].upper() if context.args else "NVDA"
    img, caption = generate_insider_report(ticker)
    if img:
        await update.message.reply_photo(photo=img, caption=caption, parse_mode="HTML")
    else:
        await update.message.reply_text(f"{ticker} uchun insayder bitimlari topilmadi.")


def main():
    if not TELEGRAM_TOKEN:
        raise ValueError("TELEGRAM_TOKEN topilmadi!")

    threading.Thread(target=run_health_server, daemon=True).start()

    app = Application.builder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("tahlil", cmd_tahlil))
    app.add_handler(CommandHandler("insider", cmd_insider))

    if app.job_queue:
        app.job_queue.run_daily(send_daily_briefing, time=time(hour=9, minute=0, tzinfo=TASHKENT_TZ))
        app.job_queue.run_daily(send_daily_briefing, time=time(hour=20, minute=0, tzinfo=TASHKENT_TZ))

    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
