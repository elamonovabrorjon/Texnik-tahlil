import os
import sqlite3
from datetime import datetime, timedelta
import numpy as np
import pandas as pd
import yfinance as yf
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ==========================================
# SOZLAMALAR VA BAZA
# ==========================================
BOT_TOKEN = os.getenv("BOT_TOKEN", "YOUR_TELEGRAM_BOT_TOKEN")
DB_NAME = "comprehensive_signals.db"

DEFAULT_WATCHLIST = [
    "JNJ", "PG", "KO", "PEP", "WMT", "COST", "ABBV", "MRK", "LLY",
    "UNH", "CVX", "XOM", "CAT", "HD", "MCD", "LOW", "NEE", "DUK",
    "SO", "CL", "MDLZ", "GIS", "KMB", "ABT", "TMO", "PFE", "BMY", "JPM", "BAC"
]

SMART_MONEY_PORTFOLIOS = {
    "10-talik (Asosiy fondlar)": ["JNJ", "PG", "KO", "PEP", "WMT", "COST", "CVX", "XOM", "UNH", "HD"],
    "Keyingi 10-talik (Defensive/Div)": ["ABBV", "MRK", "MCD", "LOW", "NEE", "DUK", "SO", "CL", "MDLZ", "GIS"],
    "Kongress / Smart Money": ["JNJ", "CVX", "XOM", "UNH", "CAT", "JPM", "BAC", "PFE", "WMT", "COST"],
}


def init_db() -> None:
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS signals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ticker TEXT NOT NULL,
            tier INTEGER NOT NULL,
            strategy_name TEXT,
            entry_price REAL NOT NULL,
            signal_date TEXT NOT NULL,
            rsi REAL,
            pe_ratio REAL,
            eps REAL,
            dividend_yield REAL,
            beta REAL,
            market_cap REAL,
            volume INTEGER,
            sector TEXT,
            debt_to_equity REAL,
            status TEXT DEFAULT 'ACTIVE'
        )
    """)
    conn.commit()
    conn.close()


def save_signal(data: dict) -> int:
    init_db()
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO signals (
            ticker, tier, strategy_name, entry_price, signal_date,
            rsi, pe_ratio, eps, dividend_yield, beta,
            market_cap, volume, sector, debt_to_equity, status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        data["ticker"], data["tier"], data["strategy_name"], data["entry_price"],
        datetime.now().strftime("%Y-%m-%d %H:%M"), data["rsi"], data["pe"],
        data["eps"], data["div_yield"], data["beta"], data["market_cap"],
        data["volume"], data["sector"], data.get("debt_to_equity"), "ACTIVE"
    ))
    signal_id = cur.lastrowid
    conn.commit()
    conn.close()
    return signal_id


# ==========================================
# 2. BOZOR HOLATI VA MAKRO FILTR
# ==========================================
def get_market_regime() -> dict:
    try:
        sp = yf.Ticker("^GSPC").history(period="1y", interval="1d")["Close"]
        vix = yf.Ticker("^VIX").history(period="1mo", interval="1d")["Close"]
        sp_last = float(sp.iloc[-1])
        sp_sma200 = float(sp.rolling(200).mean().iloc[-1])
        vix_last = float(vix.iloc[-1])

        if vix_last >= 30:
            regime = "Yuqori volatillik (Ehtiyotkorlik / Defensive)"
        elif sp_last >= sp_sma200:
            regime = "Barqaror o'sish rejimi (Trend yuqori)"
        else:
            regime = "Korreksiya / Konsolidatsiya rejimi"

        return {
            "sp500": round(sp_last, 2),
            "sp500_sma200": round(sp_sma200, 2),
            "vix": round(vix_last, 2),
            "regime": regime
        }
    except Exception:
        return {"sp500": None, "sp500_sma200": None, "vix": None, "regime": "Ma'lumot vaqtincha olinmadi"}


# ==========================================
# 3. GRAFIK, SEKTOR VA FUNDAMENTAL TAHLIL
# ==========================================
def calculate_rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(com=period - 1, min_periods=period).mean()
    avg_loss = loss.ewm(com=period - 1, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def analyze_ticker(ticker: str) -> dict | None:
    try:
        stock = yf.Ticker(ticker)
        hist = stock.history(period="6mo", interval="1d")
        if hist.empty or len(hist) < 60:
            return None

        info = stock.info or {}
        sector = info.get("sector", "Unknown")

        if sector == "Technology":
            return None

        close = hist["Close"]
        volume_series = hist["Volume"]
        rsi_series = calculate_rsi(close)

        current_price = float(close.iloc[-1])
        current_rsi = float(rsi_series.iloc[-1])
        prev_rsi = float(rsi_series.iloc[-2])
        min_rsi_10d = float(rsi_series.iloc[-10:].min())
        avg_volume = int(volume_series.iloc[-20:].mean())

        sma20 = float(close.rolling(20).mean().iloc[-1])
        sma50 = float(close.rolling(50).mean().iloc[-1])
        is_uptrend = current_price > sma50 and sma20 > sma50

        market_cap = info.get("marketCap") or 0
        beta = info.get("beta")
        pe = info.get("trailingPE")
        eps = info.get("trailingEps")
        div_yield = info.get("dividendYield") or 0
        div_yield_pct = div_yield * 100 if div_yield < 1 else div_yield
        debt_to_equity = info.get("debtToEquity")

        all_smart = {t for group in SMART_MONEY_PORTFOLIOS.values() for t in group}
        smart_money_match = ticker in all_smart

        return {
            "ticker": ticker,
            "sector": sector,
            "entry_price": round(current_price, 2),
            "rsi": round(current_rsi, 2),
            "prev_rsi": round(prev_rsi, 2),
            "min_rsi_10d": round(min_rsi_10d, 2),
            "is_uptrend": is_uptrend,
            "sma20": round(sma20, 2),
            "sma50": round(sma50, 2),
            "market_cap": market_cap,
            "beta": round(float(beta), 2) if beta is not None else None,
            "volume": avg_volume,
            "pe": round(float(pe), 2) if pe is not None else None,
            "eps": round(float(eps), 2) if eps is not None else None,
            "div_yield": round(float(div_yield_pct), 2),
            "debt_to_equity": round(float(debt_to_equity), 2) if debt_to_equity is not None else None,
            "smart_money_match": smart_money_match,
        }
    except Exception:
        return None


def compare_sector_competitors(ticker_input: str) -> str:
    try:
        main_stock = yf.Ticker(ticker_input)
        main_sector = main_stock.info.get("sector")
        if not main_sector or main_sector == "Technology":
            return "Kiritilgan aksiya texnologiya sektoriga tegishli yoki sektori aniqlanmadi."

        sector_map = {
            "Consumer Defensive": ["WMT", "COST", "PG", "KO", "PEP"],
            "Healthcare": ["JNJ", "LLY", "UNH", "ABBV", "PFE"],
            "Energy": ["XOM", "CVX", "NEE"],
            "Financial Services": ["JPM", "BAC", "BRK.B"]
        }
        competitors = sector_map.get(main_sector, ["JNJ", "PG", "WMT", "XOM"])
        if ticker_input not in competitors:
            competitors.append(ticker_input)

        rows = []
        for t in competitors:
            d = analyze_ticker(t)
            if d:
                rows.append(d)

        rows.sort(key=lambda x: x["market_cap"], reverse=True)
        lines = [f"🏆 **{main_sector} Sektori va Raqobatbardoshlik Tahlili**\n"]
        for r in rows:
            highlight = "👑 (Lider/Asosiy)" if r["ticker"] == ticker_input else ""
            lines.append(
                f"• **{r['ticker']}** {highlight}: Narx: ${r['entry_price']} | "
                f"P/E: {r['pe']} | EPS: {r['eps']} | Div: {r['div_yield']}% | D/E: {r['debt_to_equity']}"
            )
        return "\n".join(lines)
    except Exception:
        return "Raqobat tahlilini o'tkazishda xatolik yuz berdi."


# ==========================================
# 4. 3 BOSQICHLI AI SIGNAL ENGINE
# ==========================================
def run_ai_signal_scan(watchlist: list[str] | None = None) -> dict | None:
    symbols = watchlist or DEFAULT_WATCHLIST
    tier1, tier2, tier3 = [], [], []

    for ticker in symbols:
        d = analyze_ticker(ticker)
        if not d:
            continue

        rsi = d["rsi"]
        prev_rsi = d["prev_rsi"]
        min_rsi_10d = d["min_rsi_10d"]

        if (prev_rsi < 40 <= rsi) or (prev_rsi < 50 <= rsi):
            tier1.append(d)

        beta_ok = d["beta"] is not None and d["beta"] <= 1.0
        if (
            d["is_uptrend"]
            and min_rsi_10d <= 35
            and rsi >= 40
            and d["market_cap"] >= 500_000_000_000
            and beta_ok
            and d["volume"] >= 5_000_000
        ):
            tier2.append(d)

        pe_ok = d["pe"] is not None and 0 < d["pe"] < 22
        eps_ok = d["eps"] is not None and d["eps"] >= 5.0
        div_ok = d["div_yield"] >= 2.0
        if pe_ok and eps_ok and div_ok and d["smart_money_match"]:
            tier3.append(d)

    selected = None
    tier = 0
    strategy_name = ""

    if tier1:
        selected = tier1[0]
        tier = 1
        strategy_name = "1-bosqich: RSI 40/50 kesishish"
    elif tier2:
        selected = tier2[0]
        tier = 2
        strategy_name = "2-bosqich: Uptrend + MCap >$500B + Beta <=1 + Vol >=5M"
    elif tier3:
        tier3.sort(key=lambda x: (-x["div_yield"], x["pe"] or 999))
        selected = tier3[0]
        tier = 3
        strategy_name = "3-bosqich: Past P/E + EPS >=5 + Div >=2% + Smart Money"

    if not selected:
        return None

    selected["tier"] = tier
    selected["strategy_name"] = strategy_name
    selected["id"] = save_signal(selected)
    return selected


# ==========================================
# 5. ID TARIXI VA HISOBOT
# ==========================================
def check_signal_by_id(signal_id: int) -> str:
    init_db()
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute("SELECT * FROM signals WHERE id = ?", (signal_id,))
    row = cur.fetchone()
    conn.close()

    if not row:
        return f"❌ ID #{signal_id} raqamli signal bazadan topilmadi."

    (
        s_id, ticker, tier, strategy, entry_price, sig_date,
        rsi, pe, eps, div_y, beta, mcap, vol, sector, dte, status
    ) = row

    try:
        current_price = float(yf.Ticker(ticker).history(period="5d")["Close"].iloc[-1])
        pct = ((current_price - entry_price) / entry_price) * 100
        result_text = "✅ ISHLADI (Foyda)" if pct > 0 else "🔻 HALI ISHLAMADI (Zarar)"
        price_line = f"Hozirgi narx: ${current_price:.2f} ({pct:+.2f}%)"
    except Exception:
        result_text = "ℹ️ Narx yangilanmadi"
        price_line = "Hozirgi narx: Noma'lum"

    return (
        f"📌 **SIGNAL #{s_id} — {ticker}** ({sector})\n"
        f"📅 Sana: {sig_date} | Bosqich: {tier} | Holat: {status}\n"
        f"🎯 Filtr: {strategy}\n"
        f"💵 Kirish narxi: ${entry_price:.2f}\n"
        f"📈 {price_line}\n"
        f"📊 Natija: {result_text}\n\n"
        f"• RSI: {rsi} | P/E: {pe} | EPS: {eps}\n"
        f"• Dividend: {div_y}% | Beta: {beta} | D/E: {dte}"
    )


def generate_report(days: int = 30) -> str:
    init_db()
    since_date = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")

    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute("SELECT id, ticker, entry_price FROM signals WHERE signal_date >= ? ORDER BY id ASC", (since_date,))
    rows = cur.fetchall()
    conn.close()

    label = "Haftalik" if days <= 7 else "Oylik"
    if not rows:
        return f"📊 **{label} hisobot:** Oxirgi {days} kunda signal qayd etilmagan."

    worked, failed = 0, 0
    lines = []
    for s_id, ticker, entry_price in rows:
        try:
            curr = float(yf.Ticker(ticker).history(period="5d")["Close"].iloc[-1])
            pct = ((curr - entry_price) / entry_price) * 100
            if pct > 0:
                worked += 1
                lines.append(f"✅ ID #{s_id} ({ticker}): {pct:+.2f}%")
            else:
                failed += 1
                lines.append(f"❌ ID #{s_id} ({ticker}): {pct:+.2f}%")
        except Exception:
            lines.append(f"⚪ ID #{s_id} ({ticker}): aniqlanmadi")

    total = worked + failed
    win_rate = (worked / total * 100) if total > 0 else 0

    return (
        f"📊 **{label} AI Signal Hisoboti** (oxirgi {days} kun)\n"
        f"• Jami: **{len(rows)} ta**\n"
        f"• Ishladi: **{worked} ta** ✅\n"
        f"• Ishlamadi: **{failed} ta** ❌\n"
        f"• Win Rate: **{win_rate:.1f}%**\n\n"
        + "\n".join(lines)
    )


# ==========================================
# 6. TELEGRAM TUGMALARI VA HANDLERLAR
# ==========================================
def main_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🚨 AI Signal", callback_data="cmd_signal"),
            InlineKeyboardButton("🌐 Bozor & Sektor", callback_data="cmd_market"),
        ],
        [
            InlineKeyboardButton("🏦 Smart Money / 13F", callback_data="cmd_smart"),
            InlineKeyboardButton("🏆 Raqobat", callback_data="cmd_compete"),
        ],
        [
            InlineKeyboardButton("📅 Haftalik hisobot", callback_data="cmd_rep_7"),
            InlineKeyboardButton("🗓 Oylik hisobot", callback_data="cmd_rep_30"),
        ],
    ])


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    init_db()
    text = (
        "Assalomu alaykum! AI Signal & Audit botiga xush kelibsiz.\n\n"
        "• Tugmalar orqali signal, bozor holati va hisobot oling.\n"
        "• Istalgan signal tarixini ko'rish uchun shunchaki raqam yuboring (masalan: `1`, `20`, `100`)."
    )
    await update.message.reply_text(text, reply_markup=main_menu_keyboard(), parse_mode="Markdown")


async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    data = query.data

    if data == "cmd_signal":
        await query.edit_message_text("🔍 3 bosqichli filtr bo'yicha tahlil qilinyapti...")
        sig = run_ai_signal_scan()
        if not sig:
            text = "Hozircha mos signal topilmadi."
        else:
            text = (
                f"🚨 **YANGI AI SIGNAL #{sig['id']}**\n"
                f"📈 **{sig['ticker']}** ({sig['sector']})\n"
                f"🎯 {sig['strategy_name']}\n"
                f"💵 Narx: ${sig['entry_price']} | RSI: {sig['rsi']}\n"
                f"P/E: {sig['pe']} | EPS: {sig['eps']} | Div: {sig['div_yield']}%\n\n"
                f"Keyin tekshirish uchun `{sig['id']}` yuboring."
            )
        await query.message.reply_text(text, reply_markup=main_menu_keyboard(), parse_mode="Markdown")

    elif data == "cmd_market":
        m = get_market_regime()
        text = (
            "🌐 **Bozor holati va siyosati**\n"
            f"• S&P 500: {m['sp500']} (SMA200: {m['sp500_sma200']})\n"
            f"• VIX: {m['vix']}\n"
            f"• Holat: **{m['regime']}**"
        )
        await query.message.reply_text(text, reply_markup=main_menu_keyboard(), parse_mode="Markdown")

    elif data == "cmd_smart":
        lines = ["🏦 **Smart Money / 13F va Kongress guruhlari**\n"]
        for name, tickers in SMART_MONEY_PORTFOLIOS.items():
            lines.append(f"• **{name}:** {', '.join(tickers)}")
        await query.message.reply_text("\n".join(lines), reply_markup=main_menu_keyboard(), parse_mode="Markdown")

    elif data == "cmd_compete":
        text = compare_sector_competitors("JNJ")
        await query.message.reply_text(text, reply_markup=main_menu_keyboard(), parse_mode="Markdown")

    elif data == "cmd_rep_7":
        await query.message.reply_text(generate_report(7), reply_markup=main_menu_keyboard(), parse_mode="Markdown")

    elif data == "cmd_rep_30":
        await query.message.reply_text(generate_report(30), reply_markup=main_menu_keyboard(), parse_mode="Markdown")


async def id_lookup_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    raw = (update.message.text or "").strip()
    if raw.isdigit():
        reply = check_signal_by_id(int(raw))
        await update.message.reply_text(reply, reply_markup=main_menu_keyboard(), parse_mode="Markdown")


def main() -> None:
    init_db()
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CallbackQueryHandler(button_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, id_lookup_handler))
    app.run_polling()


if __name__ == "__main__":
    main()
