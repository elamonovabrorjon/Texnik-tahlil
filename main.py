import os
import telebot
from telebot import types
import yfinance as yf
import pandas as pd
import numpy as np

BOT_TOKEN = os.getenv("BOT_TOKEN", "YOUR_TELEGRAM_BOT_TOKEN")
bot = telebot.TeleBot(BOT_TOKEN)

# Foydalanuvchi holatini saqlash uchun vaqtinchalik lug'at
user_state = {}


def main_menu():
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
    markup.row("Risk nazorati", "Backtest")
    return markup


def calc_rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def calc_position_size(ticker: str, capital: float, risk_pct: float, timeframe: str = "1d"):
    df = yf.download(ticker, period="3mo", interval=timeframe, auto_adjust=True, progress=False)
    if df.empty or len(df) < 20:
        return None, "Ma'lumot topilmadi yoki barlar yetarli emas."

    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    close = df["Close"].dropna()
    high = df["High"].dropna()
    low = df["Low"].dropna()

    tr = pd.concat([
        high - low,
        (high - close.shift(1)).abs(),
        (low - close.shift(1)).abs()
    ], axis=1).max(axis=1)
    atr = float(tr.rolling(14).mean().iloc[-1])
    price = float(close.iloc[-1])

    if pd.isna(atr) or atr <= 0:
        return None, "ATR hisoblab bo'lmadi."

    stop_distance = 1.5 * atr
    risk_amount = capital * (risk_pct / 100.0)
    shares = int(risk_amount // stop_distance)
    position_value = shares * price
    stop_loss = price - stop_distance

    return {
        "ticker": ticker.upper(),
        "price": price,
        "atr": atr,
        "stop_loss": stop_loss,
        "risk_amount": risk_amount,
        "shares": shares,
        "position_value": position_value,
    }, None


def run_backtest(ticker: str, strategy: str, timeframe: str = "1d", period: str = "1y"):
    df = yf.download(ticker, period=period, interval=timeframe, auto_adjust=True, progress=False)
    if df.empty:
        return None, "Tarixiy ma'lumot topilmadi."

    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    close = df["Close"].dropna()
    if len(close) < 210:
        return None, "Tarixiy barlar soni strategiya uchun kamlik qiladi."

    strategy_clean = strategy.strip().upper()
    signals = pd.Series(0, index=close.index)

    if "EMA" in strategy_clean:
        ema_fast = close.ewm(span=50, adjust=False).mean()
        ema_slow = close.ewm(span=200, adjust=False).mean()
        buy_cond = (ema_fast.shift(1) <= ema_slow.shift(1)) & (ema_fast > ema_slow)
        sell_cond = (ema_fast.shift(1) >= ema_slow.shift(1)) & (ema_fast < ema_slow)
        signals[buy_cond] = 1
        signals[sell_cond] = -1
        title = "EMA 50/200 Kesishuvi"
    else:
        rsi = calc_rsi(close, 14)
        buy_cond = (rsi.shift(1) >= 30) & (rsi < 30)
        sell_cond = (rsi.shift(1) <= 70) & (rsi > 70)
        signals[buy_cond] = 1
        signals[sell_cond] = -1
        title = "RSI 30 / 70"

    # Oddiy bitim simulyatsiyasi (uzoq pozitsiya: kirish signalida kirish, chiqish signalida chiqish)
    in_pos = False
    entry_price = 0.0
    trades = []

    for dt, sig in signals.items():
        px = float(close.loc[dt])
        if not in_pos and sig == 1:
            entry_price = px
            in_pos = True
        elif in_pos and sig == -1:
            ret_pct = ((px - entry_price) / entry_price) * 100.0
            trades.append(ret_pct)
            in_pos = False

    total_trades = len(trades)
    wins = sum(1 for r in trades if r > 0)
    win_rate = (wins / total_trades * 100.0) if total_trades > 0 else 0.0
    cum_return_pct = float(np.sum(trades)) if total_trades > 0 else 0.0

    return {
        "ticker": ticker.upper(),
        "strategy": title,
        "timeframe": timeframe,
        "period": period,
        "trades": total_trades,
        "win_rate": win_rate,
        "cum_return_pct": cum_return_pct,
    }, None


@bot.message_handler(commands=["start"])
def handle_start(message):
    bot.send_message(
        message.chat.id,
        "Tayyor! Pastdagi tugmalardan birini tanlang:\n"
        "• *Risk nazorati* — balans, tavakkal % va tikerga ko'ra pozitsiya hajmi.\n"
        "• *Backtest* — tarixiy ma'lumotda RSI yoki EMA strategiyasini tekshirish.",
        parse_mode="Markdown",
        reply_markup=main_menu(),
    )


@bot.message_handler(func=lambda m: m.text == "Risk nazorati")
def handle_risk_btn(message):
    user_state[message.chat.id] = {"mode": "risk"}
    bot.send_message(
        message.chat.id,
        "Tikerni, balansni va tavakkal foizini kiriting.\n"
        "Masalan: `AAPL 10000 1.5` (yoki 4-argument sifatida `1d`, `1wk`, `1mo`)",
        parse_mode="Markdown",
    )


@bot.message_handler(func=lambda m: m.text == "Backtest")
def handle_backtest_btn(message):
    user_state[message.chat.id] = {"mode": "backtest"}
    bot.send_message(
        message.chat.id,
        "Tiker, strategiya (`RSI` yoki `EMA`) va vaqt oralig'ini (`1d`, `1wk`, `1mo`) kiriting.\n"
        "Masalan: `AAPL RSI 1d` yoki `MSFT EMA 1wk`",
        parse_mode="Markdown",
    )


@bot.message_handler(func=lambda m: True)
def handle_input(message):
    chat_id = message.chat.id
    state = user_state.get(chat_id, {}).get("mode")
    parts = message.text.strip().split()

    if state == "risk":
        if len(parts) < 3:
            bot.send_message(chat_id, "Format noto'g'ri. Masalan: `AAPL 10000 1.5`", parse_mode="Markdown")
            return
        ticker = parts[0]
        try:
            capital = float(parts[1])
            risk_pct = float(parts[2])
        except ValueError:
            bot.send_message(chat_id, "Balans va tavakkal foizi son bo'lishi kerak.")
            return
        tf = parts[3].lower() if len(parts) >= 4 else "1d"

        res, err = calc_position_size(ticker, capital, risk_pct, tf)
        if err:
            bot.send_message(chat_id, f"Xatolik: {err}")
            return

        msg = (
            f"📊 *Risk nazorati: {res['ticker']}* ({tf})\n"
            f"• Joriy narx: `${res['price']:.2f}`\n"
            f"• ATR (14): `${res['atr']:.2f}`\n"
            f"• Tavakkal summasi: `${res['risk_amount']:.2f}`\n"
            f"• Taxminiy Stop-Loss (1.5x ATR): `${res['stop_loss']:.2f}`\n"
            f"• Tavsiya etilgan hajm: *{res['shares']} dona* (`~${res['position_value']:.2f}`)"
        )
        bot.send_message(chat_id, msg, parse_mode="Markdown", reply_markup=main_menu())
        user_state.pop(chat_id, None)

    elif state == "backtest":
        if len(parts) < 2:
            bot.send_message(chat_id, "Format noto'g'ri. Masalan: `AAPL RSI 1d`", parse_mode="Markdown")
            return
        ticker = parts[0]
        strategy = parts[1]
        tf = parts[2].lower() if len(parts) >= 3 else "1d"
        period = "2y" if tf in ("1wk", "1mo") else "1y"

        res, err = run_backtest(ticker, strategy, tf, period)
        if err:
            bot.send_message(chat_id, f"Xatolik: {err}")
            return

        msg = (
            f"📈 *Backtest natijasi: {res['ticker']}*\n"
            f"• Strategiya: *{res['strategy']}*\n"
            f"• Timeframe / Davr: `{res['timeframe']}` / `{res['period']}`\n"
            f"• Yakunlangan bitimlar soni: *{res['trades']}*\n"
            f"• Yutish foizi (Win Rate): *{res['win_rate']:.1f}%*\n"
            f"• Yig'indi natija (oddiy yig'indi): *{res['cum_return_pct']:+.2f}%*"
        )
        bot.send_message(chat_id, msg, parse_mode="Markdown", reply_markup=main_menu())
        user_state.pop(chat_id, None)
    else:
        bot.send_message(
            chat_id,
            "Iltimos, avval *Risk nazorati* yoki *Backtest* tugmasini bosing.",
            parse_mode="Markdown",
            reply_markup=main_menu(),
        )


if __name__ == "__main__":
    bot.infinity_polling(skip_pending=True)
