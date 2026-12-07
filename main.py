from threading import Thread
from http.server import HTTPServer, BaseHTTPRequestHandler
import os
import telebot
from telebot import types
import yfinance as yf
import pandas as pd
import numpy as np
import ta
from google import genai
import requests
import openpyxl 
import matplotlib.pyplot as plt
# ==========================================
# 1. API KALITLARNI SHU YERGA KIRITING
# ==========================================
bot = telebot.TeleBot(os.environ.get('TELEGRAM_BOT_TOKEN'))
client = genai.Client(api_key=os.environ.get('GEMINI_API_KEY'))

import psycopg2


def get_db_connection():
    return psycopg2.connect(
        host=os.environ.get("DB_HOST"),
        database=os.environ.get("DB_NAME"),
        user=os.environ.get("DB_USER"),
        password=os.environ.get("DB_PASSWORD")
    )
# Foydalanuvchi holatini saqlash
user_states = {}
def fetch_and_store_13f(cik_list):
    api_key = os.environ.get("FMP_API_KEY")
    conn = get_db_connection()
    cur = conn.cursor()
    for cik in cik_list:
        url = f"https://financialmodelingprep.com/api/v3/form-thirteen/{cik}?apikey={api_key}"
        response = requests.get(url)
        if response.status_code == 200:
            data = response.json()
            for record in data:
                shares = record.get("shares")
                value = record.get("value")
                ticker = record.get("ticker")
                
                if ticker and shares is not None:
                    clean_ticker = ticker.strip().upper()
                    cur.execute(
                        """INSERT INTO portfolio (cik, ticker, shares, value)
                           VALUES (%s, %s, %s, %s)
                           ON CONFLICT (cik, ticker) DO UPDATE SET shares = EXCLUDED.shares, value = EXCLUDED.value""",
                        (cik, clean_ticker, shares, value)
                    )
    conn.commit()
    cur.close()
    conn.close()
# ==========================================
# 2. TIKERNI AVTOMATIK ANIQLASH VA MA'LUMOT OLISH
# ==========================================

def resolve_ticker_and_fetch(raw_ticker: str):
    t = raw_ticker.strip().upper().replace("/", "").replace("-", "")
    
    # Mashhur kripto va tovarlar uchun moslashtirish
    crypto_map = {"BITCOIN": "BTC-USD", "BTC": "BTC-USD", "ETHEREUM": "ETH-USD", "ETH": "ETH-USD", "SOL": "SOL-USD", "TON": "TON11419-USD"}
    commodity_forex_map = {
        "GOLD": "GC=F", "XAUUSD": "GC=F", "TILLA": "GC=F", "TILLO": "GC=F",
        "SILVER": "SI=F", "XAGUSD": "SI=F",
        "EURUSD": "EURUSD=X", "GBPUSD": "GBPUSD=X", "USDJPY": "USDJPY=X", "USDCHF": "USDCHF=X"
    }

    candidates = []
    if t in crypto_map:
        candidates.append((crypto_map[t], "Kriptovalyuta"))
    elif t in commodity_forex_map:
        candidates.append((commodity_forex_map[t], "Forex / Tovar"))
    else:
        # Avval aksiya sifatida tekshiramiz, keyin kripto va forex
        candidates.append((t, "Aksiya"))
        candidates.append((f"{t}-USD", "Kriptovalyuta"))
        candidates.append((f"{t}=X", "Forex"))

    for symbol, asset_type in candidates:
        try:
            ticker_obj = yf.Ticker(symbol)
            df = ticker_obj.history(period="1y", interval="1d")
            if not df.empty and len(df) >= 50:
                info = ticker_obj.info if asset_type == "Aksiya" else {}
                # Agar yfinance quoteType qaytarsa, aniqlashtiramiz
                q_type = info.get("quoteType", "")
                if q_type == "CRYPTOCURRENCY":
                    asset_type = "Kriptovalyuta"
                elif q_type in ["CURRENCY", "FUTURE"]:
                    asset_type = "Forex / Tovar"
                return symbol, asset_type, df, info
        except Exception:
            continue

    return None, None, None, None

# ==========================================
# 3. CHUQUR TEXNIK VA SMC/ICT HISOB-KITOBLAR
# ==========================================
def calculate_technical_indicators(df: pd.DataFrame) -> dict:
    close = df['Close']
    high = df['High']
    low = df['Low']
    open_p = df['Open']

    current_price = close.iloc[-1]

    # 1. Moving Averages (Trend)
    sma20 = ta.trend.sma_indicator(close, window=20).iloc[-1]
    sma50 = ta.trend.sma_indicator(close, window=50).iloc[-1]
    ema200 = ta.trend.ema_indicator(close, window=200).iloc[-1] if len(df) >= 200 else ta.trend.ema_indicator(close, window=100).iloc[-1]

    if current_price > sma20 > sma50 > ema200:
        trend = "Kuchli Uptrend (Buqa trendi)"
    elif current_price < sma20 < sma50 < ema200:
        trend = "Kuchli Downtrend (Ayiq trendi)"
    else:
        trend = "Konsolidatsiya / O'zgaruvchan trend"

    # 2. RSI, MACD, Stochastic, Bollinger Bands, ATR
    rsi = ta.momentum.rsi(close, window=14).iloc[-1]
    macd = ta.trend.macd_diff(close).iloc[-1]
    stoch_k = ta.momentum.stoch(high, low, close).iloc[-1]
    bb = ta.volatility.BollingerBands(close)
    bb_high = bb.bollinger_hband().iloc[-1]
    bb_low = bb.bollinger_lband().iloc[-1]
    atr = ta.volatility.average_true_range(high, low, close).iloc[-1]

    # 3. Fibonacci Retracement (Oxirgi 60 kunlik Swing High/Low)
    recent_df = df.tail(60)
    swing_high = recent_df['High'].max()
    swing_low = recent_df['Low'].min()
    diff = swing_high - swing_low
    fibo = {
        "0.0% (High)": round(swing_high, 4),
        "23.6%": round(swing_high - 0.236 * diff, 4),
        "38.2%": round(swing_high - 0.382 * diff, 4),
        "50.0% (Equilibrium)": round(swing_high - 0.5 * diff, 4),
        "61.8% (Golden Pocket)": round(swing_high - 0.618 * diff, 4),
        "78.6%": round(swing_high - 0.786 * diff, 4),
        "100.0% (Low)": round(swing_low, 4),
    }

    # 4. SMC / ICT Elementlari (FVG, Liquidity Sweep, BOS/CHoCH)
    fvg_status = "Aniqlanmadi"
    for i in range(len(df) - 1, len(df) - 6, -1):
        if low.iloc[i] > high.iloc[i - 2]:
            fvg_status = f"Bullish FVG ({round(high.iloc[i-2], 4)} - {round(low.iloc[i], 4)})"
            break
        elif high.iloc[i] < low.iloc[i - 2]:
            fvg_status = f"Bearish FVG ({round(high.iloc[i], 4)} - {round(low.iloc[i-2], 4)})"
            break

    prev_20_high = high.iloc[-21:-1].max()
    prev_20_low = low.iloc[-21:-1].min()
    if high.iloc[-1] > prev_20_high and close.iloc[-1] < prev_20_high:
        liquidity = "Buy-Side Liquidity Sweep (Yuqori likvidlik yechildi - Bearish belgi)"
    elif low.iloc[-1] < prev_20_low and close.iloc[-1] > prev_20_low:
        liquidity = "Sell-Side Liquidity Sweep (Pastki likvidlik yechildi - Bullish belgi)"
    elif close.iloc[-1] > prev_20_high:
        liquidity = "Bullish BOS (Break of Structure yuqoriga)"
    elif close.iloc[-1] < prev_20_low:
        liquidity = "Bearish BOS (Break of Structure pastga)"
    else:
        liquidity = "Ichki struktura (Internal Range)"

    # 5. Shamchalar (Candlestick Patterns)
    o, h, l, c = open_p.iloc[-1], high.iloc[-1], low.iloc[-1], close.iloc[-1]
    body = abs(c - o)
    upper_wick = h - max(o, c)
    lower_wick = min(o, c) - l
    total_range = h - l if (h - l) > 0 else 0.0001

    candle_pattern = "Oddiy shamcha"
    if body / total_range < 0.1:
        candle_pattern = "Doji (Bozorda ikkilanish / Burilish ehtimoli)"
    elif lower_wick > 2 * body and upper_wick < body:
        candle_pattern = "Hammer / Pin-bar (Pastdan kuchli xaridor bosimi)"
    elif upper_wick > 2 * body and lower_wick < body:
        candle_pattern = "Shooting Star (Yuqoridan kuchli sotuvchi bosimi)"

    return {
        "Joriy narx": round(current_price, 4),
        "Trend": trend,
        "SMA20": round(sma20, 4),
        "SMA50": round(sma50, 4),
        "EMA200": round(ema200, 4),
        "RSI (14)": round(rsi, 2),
        "MACD Hist": round(macd, 4),
        "Stochastic %K": round(stoch_k, 2),
        "Bollinger Yuqori/Pastki": f"{round(bb_high, 4)} / {round(bb_low, 4)}",
        "ATR (Volatillik)": round(atr, 4),
        "Fibonacci": fibo,
        "SMC / ICT": f"{liquidity} | {fvg_status}",
        "Shamcha shakli": candle_pattern,
        "Support / Resistance": f"Support: {round(prev_20_low, 4)} | Resistance: {round(prev_20_high, 4)}"
    }

# ==========================================
# 4. FUNDAMENTAL KO'RSATKICHLAR (AKSIYA UCHUN)
# ==========================================
def extract_fundamentals(info: dict) -> str:
    if not info:
        return ""
    fields = {
        "Kompaniya": info.get("shortName", "N/A"),
        "Sektor": info.get("sector", "N/A"),
        "Bozor kapitallashuvi": info.get("marketCap", "N/A"),
        "P/E (Trailing)": info.get("trailingPE", "N/A"),
        "Forward P/E": info.get("forwardPE", "N/A"),
        "PEG Ratio": info.get("pegRatio", "N/A"),
        "P/B Ratio": info.get("priceToBook", "N/A"),
        "ROE": f"{round(info['returnOnEquity']*100, 2)}%" if info.get("returnOnEquity") else "N/A",
        "ROA": f"{round(info['returnOnAssets']*100, 2)}%" if info.get("returnOnAssets") else "N/A",
        "Debt/Equity": info.get("debtToEquity", "N/A"),
        "Free Cash Flow": info.get("freeCashflow", "N/A"),
        "Dividend Yield": f"{round(info['dividendYield']*100, 2)}%" if info.get("dividendYield") else "Yo'q"
    }
    return "\n".join([f"- {k}: {v}" for k, v in fields.items()])

# ==========================================
# 5. GEMINI AI ORQALI CHUQUR TAHLIL GENERATSIYASI
# ==========================================
def generate_ai_analysis(symbol: str, asset_type: str, tech_data: dict, fund_text: str) -> str:
    prompt = f"""
Sen professional institutsional treyder va moliyaviy tahlilchisan. Quyidagi real bozor ma'lumotlari asosida {symbol} ({asset_type}) uchun o'zbek tilida chuqur, tizimli va aniq tahlil tayyorla.

TEXNIK MA'LUMOTLAR (D1 Taymfreym):
{tech_data}

{"FUNDAMENTAL MA'LUMOTLAR:" + chr(10) + fund_text if asset_type == "Aksiya" else ""}

Tahlilda quyidagilarni albatta yoritib ber:
1. **Umumiy Bozor Holati va Trend** (SMA20, SMA50, EMA200 va bozor strukturasi).
2. **SMC va ICT Tahlili** (Order Block, Fair Value Gap, Likvidlik yechilishi, Premium/Discount zonalar).
3. **Elliott To'lqinlari va Fibonacci Darajalari** (Hozirgi narx qaysi to'lqinda va qaysi Fibo darajasida turibdi).
4. **Indikatorlar va Shamchalar Signali** (RSI, MACD, Stochastic, Bollinger Bands, S&R/S&D va oxirgi shamcha shakli).
{"5. **Fundamental Baholash** (Kompaniyaning moliyaviy sog'lomligi, P/E, ROE, qarz yuki va adolatli qiymati)." if asset_type == "Aksiya" else ""}
6. **Savdo Rejasi (Signal)**:
   - Ehtimoliy yo'nalish (Long / Short / Kutish)
   - Kirish zonasi (Entry Zone)
   - Stop-Loss (SL)
   - Take-Profit (TP1 va TP2)

Javobni Telegram uchun qulay, aniq va lo'nda formatda yoz.
"""
    response = client.models.generate_content(
    model="gemini-3.5-flash-lite",
    contents=prompt
    )
    return response.text

# ==========================================
# 6. TELEGRAM BOT HANDLERLARI
# ==========================================
def main_menu():
    def main_menu():
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    btn1 = types.KeyboardButton("📊 AI tahlil")
    btn2 = types.KeyboardButton("🤖 AI yordam")
    btn3 = types.KeyboardButton("📈 Narx signali")
    btn4 = types.KeyboardButton("💼 Mening portfelim")
    btn5 = types.KeyboardButton("👥 Investorlar portfeli")
    markup.add(btn1, btn2, btn3, btn4, btn5)
    return markup
    return markup

@bot.message_handler(commands=['start'])
def send_welcome(message):
    user_states[message.chat.id] = "IDLE"
    bot.send_message(
        message.chat.id,
        "Assalomu alaykum! Kerakli bo'limni tanlang:",
        reply_markup=main_menu()
    )

@bot.message_handler(func=lambda msg: msg.text == "📊 AI tahlil")
def ask_ticker(message):
    user_states[message.chat.id] = "WAITING_TICKER"
    bot.send_message(
        message.chat.id,
        "Tahlil qilish uchun istalgan tiker yozing (masalan: `AAPL`, `NVDA`, `BTC`, `EURUSD`, `XAUUSD`):",
        parse_mode= None
    )

@bot.message_handler(func=lambda msg: msg.text == "🤖 AI yordam")
def ask_ai_help(message):
    user_states[message.chat.id] = "WAITING_AI_QUESTION"
    bot.send_message(
        message.chat.id,
        "Savolingizni yozing. Moliya, treyding, strategiyalar yoki bozor bo'yicha istalgan savolingizga javob beraman:"
    )

@bot.message_handler(func=lambda msg: True)
def handle_all_messages(message):
    chat_id = message.chat.id
    state = user_states.get(chat_id, "WAITING_TICKER")
    text = message.text.strip()

    if state == "WAITING_AI_QUESTION":
        wait_msg = bot.send_message(chat_id, "⏳ AI javob tayyorlamoqda...")
        try:
            response = client.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=f"Sen professional moliyaviy maslahatchi va treydersan. O'zbek tilida aniq javob ber:\n\n{text}"
            )
            bot.edit_message_text(response.text, chat_id, wait_msg.message_id)
        except Exception as e:
            bot.edit_message_text(f"❌ Xatolik yuz berdi: {e}", chat_id, wait_msg.message_id)
        return

    # Tiker tahlili jarayoni
    wait_msg = bot.send_message(chat_id, f"🔍 `{text.upper()}` bo'yicha ma'lumotlar yig'ilmoqda va chuqur tahlil qilinmoqda...", parse_mode="Markdown")

    symbol, asset_type, df, info = resolve_ticker_and_fetch(text)
    if df is None:
        bot.edit_message_text(
            f"❌ `{text}` tikeri bo'yicha ma'lumot topilmadi. To'g'ri tiker kiriting (masalan: `TSLA`, `BTC`, `XAUUSD`, `EURUSD`).",
            chat_id,
            wait_msg.message_id,
            parse_mode="Markdown"
        )
        return

    try:
        tech_data = calculate_technical_indicators(df)
        fund_text = extract_fundamentals(info) if asset_type == "Aksiya" else ""
        ai_report = generate_ai_analysis(symbol, asset_type, tech_data, fund_text)

        header = f"📌 **Aktiv:** `{symbol}` ({asset_type})\n💰 **Joriy narx:** `{tech_data['Joriy narx']}`\n\n"
        full_text = header + ai_report

        # Telegram 4096 belgilik cheklovi uchun bo'lib yuborish
        if len(full_text) <= 4000:
            bot.edit_message_text(full_text, chat_id, wait_msg.message_id, parse_mode="Markdown")
        else:
            bot.delete_message(chat_id, wait_msg.message_id)
            for i in range(0, len(full_text), 4000):
                bot.send_message(chat_id, full_text[i:i+4000])
    except Exception as e:
        bot.edit_message_text(f"❌ Tahlil jarayonida xatolik yuz berdi: {e}", chat_id, wait_msg.message_id)

class SimpleHandler(BaseHTTPRequestHandler):
    def do_HEAD(self): 
        self.send_response(200) 
        self.end_headers()
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot ishlayapti!")

def run_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), SimpleHandler)
    server.serve_forever()

Thread(target=run_server, daemon=True).start()
@bot.message_handler(commands=['portfolio_report'])
@bot.message_handler(commands=['portfolio_report'])
def send_portfolio_report(message):
    try:
        wait_msg = bot.send_message(message.chat.id, "Hisobot tayyorlanmoqda...")
        excel_path, analysis_text = generate_portfolio_report()
        
        with open(excel_path, 'rb') as excel_file:
            bot.send_document(message.chat.id, excel_file)
            
        bot.delete_message(message.chat.id, wait_msg.message_id)
        bot.send_message(message.chat.id, analysis_text)
    except Exception as e:
        bot.send_message(message.chat.id, f"Tahlil jarayonida xatolik yuz berdi: {e}")
        bot.send_message(message.chat.id, f"Xatolik yuz berdi: {e}")
if __name__ == "__main__":
    print("Bot ishga tushdi...")
    bot.infinity_polling()
