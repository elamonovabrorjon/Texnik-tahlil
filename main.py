import os
import logging
import requests
import pandas as pd
import numpy as np
import yfinance as yf
import telebot
from telebot import types
import google.generativeai as genai

# Logging sozlamalari
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)

# Render Environment Variables dan kalitlarni olish
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
FMP_API_KEY = os.getenv("FMP_API_KEY", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()

if not BOT_TOKEN:
    raise ValueError("XATOLIK: Render muhitida BOT_TOKEN topilmadi yoki bo'sh!")

# Bot va Gemini AI ni ishga tushirish
bot = telebot.TeleBot(BOT_TOKEN)

if GEMINI_API_KEY:
    genai.configure(api_key=GEMINI_API_KEY)
    ai_model = genai.GenerativeModel("gemini-2.5-flash")
else:
    ai_model = None
    logging.warning("GEMINI_API_KEY kiritilmagan, AI tahlil funksiyasi cheklangan holda ishlaydi.")

# Foydalanuvchi holatini saqlash
user_states = {}

# Asosiy menyu tugmalari
def get_main_menu():
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    btn1 = types.KeyboardButton("📊 To'liq AI & Fundamental Tahlil")
    btn2 = types.KeyboardButton("📈 Texnik & Smart Money (D1)")
    btn3 = types.KeyboardButton("🎯 Risk Menejment (TP / SL)")
    btn4 = types.KeyboardButton("ℹ️ Yordam")
    markup.add(btn1, btn2, btn3, btn4)
    return markup

# FMP API dan ma'lumot olish funksiyasi
def get_fmp_data(ticker):
    if not FMP_API_KEY:
        return {}
    try:
        profile_url = f"https://financialmodelingprep.com/api/v3/profile/{ticker}?apikey={FMP_API_KEY}"
        ratios_url = f"https://financialmodelingprep.com/api/v3/ratios-ttm/{ticker}?apikey={FMP_API_KEY}"
        
        prof_res = requests.get(profile_url, timeout=10).json()
        rat_res = requests.get(ratios_url, timeout=10).json()
        
        profile = prof_res[0] if isinstance(prof_res, list) and prof_res else {}
        ratios = rat_res[0] if isinstance(rat_res, list) and rat_res else {}
        
        return {
            "companyName": profile.get("companyName", ticker),
            "sector": profile.get("sector", "Noma'lum"),
            "industry": profile.get("industry", "Noma'lum"),
            "mktCap": profile.get("mktCap", 0),
            "pe": ratios.get("peRatioTTM", profile.get("pe", "N/A")),
            "roe": ratios.get("returnOnEquityTTM", "N/A"),
            "roa": ratios.get("returnOnAssetsTTM", "N/A"),
            "debtToEquity": ratios.get("debtEquityRatioTTM", "N/A"),
            "dividendYield": ratios.get("dividendYielPercentageTTM", "N/A")
        }
    except Exception as e:
        logging.error(f"FMP API xatoligi ({ticker}): {e}")
        return {}

# Texnik ko'rsatkichlar va Smart Money darajalarini hisoblash (D1)
def calculate_technical_smc(df):
    close = df['Close']
    high = df['High']
    low = df['Low']
    
    # EMA 20 va EMA 50
    ema20 = close.ewm(span=20, adjust=False).mean().iloc[-1]
    ema50 = close.ewm(span=50, adjust=False).mean().iloc[-1]
    
    # RSI (14)
    delta = close.diff()
    gain = (delta.where(delta > 0, 0)).rolling(window=14).mean()
    loss = (-delta.where(delta < 0, 0)).rolling(window=14).mean()
    rs = gain / loss
    rsi = (100 - (100 / (1 + rs))).iloc[-1]
    
    # ATR (14) - Risk menejment uchun
    tr1 = high - low
    tr2 = abs(high - close.shift())
    tr3 = abs(low - close.shift())
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    atr = tr.rolling(window=14).mean().iloc[-1]
    
    # Oxirgi 20 kunlik Swing High / Low (Likvidlik zonalari)
    swing_high = high.tail(20).max()
    swing_low = low.tail(20).min()
    
    # Trend aniqlash (BOS / Strukturaga ko'ra)
    current_price = close.iloc[-1]
    if current_price > ema20 > ema50:
        trend = "Bullish (O'suvchi struktura)"
    elif current_price < ema20 < ema50:
        trend = "Bearish (Pasayuvchi struktura)"
    else:
        trend = "Konsolidatsiya / Yonlama harakat"
        
    return {
        "price": round(current_price, 2),
        "ema20": round(ema20, 2),
        "ema50": round(ema50, 2),
        "rsi": round(rsi, 2),
        "atr": round(atr, 2),
        "swing_high": round(swing_high, 2),
        "swing_low": round(swing_low, 2),
        "trend": trend
    }

@bot.message_handler(commands=['start'])
def send_welcome(message):
    user_states[message.chat.id] = "FULL_ANALYSIS"
    bot.send_message(
        message.chat.id,
        "Assalomu alaykum! Sun'iy intellekt asosidagi aksiyalar tahlil tizimi ishga tushdi.\n\n"
        "Kerakli bo'limni tanlang yoki to'g'ridan-to'g'ri aksiya tickerini yuboring (masalan: AAPL, NVDA, KO, JNJ):",
        reply_markup=get_main_menu()
    )

@bot.message_handler(func=lambda message: message.text in [
    "📊 To'liq AI & Fundamental Tahlil",
    "📈 Texnik & Smart Money (D1)",
    "🎯 Risk Menejment (TP / SL)",
    "ℹ️ Yordam"
])
def handle_menu(message):
    chat_id = message.chat.id
    if message.text == "📊 To'liq AI & Fundamental Tahlil":
        user_states[chat_id] = "FULL_ANALYSIS"
        bot.send_message(chat_id, "Fundamental + AI tahlil uchun aksiya tickerini yuboring (masalan: ABT):")
    elif message.text == "📈 Texnik & Smart Money (D1)":
        user_states[chat_id] = "TECH_ANALYSIS"
        bot.send_message(chat_id, "D1 texnik va Smart Money tahlili uchun ticker yuboring (masalan: AVGO):")
    elif message.text == "🎯 Risk Menejment (TP / SL)":
        user_states[chat_id] = "RISK_ANALYSIS"
        bot.send_message(chat_id, "TP1, TP2 va Stop Loss hisoblash uchun ticker yuboring (masalan: HD):")
    elif message.text == "ℹ️ Yordam":
        bot.send_message(
            chat_id,
            "Qo'llanma:\n"
            "1. Bo'limlardan birini tanlang.\n"
            "2. AQSH fond bozoridagi istalgan kompaniya tickerini yozing (masalan: ZTS, MO, CL).\n"
            "3. Tizim yfinance va FMP bazalaridan jonli ma'lumotlarni olib, Gemini AI yordamida tahlil qilib beradi."
        )

@bot.message_handler(func=lambda message: True)
def process_ticker(message):
    chat_id = message.chat.id
    ticker = message.text.strip().upper()
    
    # Agar buyruq bo'lsa e'tiborsiz qoldirish
    if ticker.startswith("/"):
        return

    mode = user_states.get(chat_id, "FULL_ANALYSIS")
    wait_msg = bot.send_message(chat_id, f"⏳ {ticker} bo'yicha ma'lumotlar yuklanmoqda...")

    try:
        stock = yf.Ticker(ticker)
        df = stock.history(period="6mo", interval="1d")
        
        if df.empty:
            bot.edit_message_text(f"❌ '{ticker}' bo'yicha ma'lumot topilmadi. Ticker to'g'riligini tekshiring.", chat_id, wait_msg.message_id)
            return

        tech = calculate_technical_smc(df)
        fmp = get_fmp_data(ticker)
        info = stock.info

        # Ma'lumotlarni birlashtirish (FMP ustuvor, yo'q bo'lsa yfinance)
        company_name = fmp.get("companyName") or info.get("shortName", ticker)
        sector = fmp.get("sector") if fmp.get("sector") != "Noma'lum" else info.get("sector", "Noma'lum")
        pe = fmp.get("pe") if fmp.get("pe") != "N/A" else info.get("trailingPE", "N/A")
        roe = fmp.get("roe") if fmp.get("roe") != "N/A" else info.get("returnOnEquity", "N/A")
        roa = fmp.get("roa") if fmp.get("roa") != "N/A" else info.get("returnOnAssets", "N/A")
        d_to_e = fmp.get("debtToEquity") if fmp.get("debtToEquity") != "N/A" else info.get("debtToEquity", "N/A")

        # Formatlash
        pe_str = f"{round(float(pe), 2)}" if isinstance(pe, (int, float)) else str(pe)
        roe_str = f"{round(float(roe)*100, 2)}%" if isinstance(roe, (int, float)) and float(roe) < 5 else str(roe)
        roa_str = f"{round(float(roa)*100, 2)}%" if isinstance(roa, (int, float)) and float(roa) < 5 else str(roa)
        de_str = f"{round(float(d_to_e), 2)}" if isinstance(d_to_e, (int, float)) else str(d_to_e)

        # Risk menejment hisob-kitoblari (ATR asosida)
        entry = tech["price"]
        sl = round(entry - (1.5 * tech["atr"]), 2)
        tp1 = round(entry + (2.0 * tech["atr"]), 2)
        tp2 = round(entry + (3.5 * tech["atr"]), 2)

        if mode == "TECH_ANALYSIS":
            result_text = (
                f"📈 **{company_name} ({ticker}) — Texnik & SMC (D1)**\n\n"
                f"💰 Joriy narx: **${tech['price']}**\n"
                f"📊 Struktura: **{tech['trend']}**\n"
                f"📉 EMA 20: ${tech['ema20']} | EMA 50: ${tech['ema50']}\n"
                f"⚡ RSI (14): **{tech['rsi']}**\n"
                f"💧 Likvidlik (20 kunlik): High ${tech['swing_high']} / Low ${tech['swing_low']}\n"
            )
            bot.edit_message_text(result_text, chat_id, wait_msg.message_id, parse_mode="Markdown")

        elif mode == "RISK_ANALYSIS":
            result_text = (
                f"🎯 **{company_name} ({ticker}) — Risk Menejment (D1 ATR)**\n\n"
                f"🔹 Kirish (Joriy narx): **${entry}**\n"
                f"🛑 Stop Loss (SL): **${sl}** (Xavf: -${round(entry - sl, 2)})\n"
                f"✅ Take Profit 1 (TP1): **${tp1}** (Foyda: +${round(tp1 - entry, 2)})\n"
                f"🚀 Take Profit 2 (TP2): **${tp2}** (Foyda: +${round(tp2 - entry, 2)})\n"
                f"📏 Kunlik o'rtacha tebranish (ATR): ${tech['atr']}"
            )
            bot.edit_message_text(result_text, chat_id, wait_msg.message_id, parse_mode="Markdown")

        else:
            # To'liq Fundamental + Texnik + AI Xulosa
            ai_summary = ""
            if ai_model:
                prompt = (
                    f"Sen professional fond bozori tahlilchisisisan. {company_name} ({ticker}) aksiyasi bo'yicha "
                    f"o'zbek tilida qisqa, lo'nda va aniq xulosa ber (maksimum 5-6 gap).\n"
                    f"Ma'lumotlar: Narx=${entry}, Sektor={sector}, P/E={pe_str}, ROE={roe_str}, ROA={roa_str}, "
                    f"Debt/Equity={de_str}, RSI={tech['rsi']}, Trend={tech['trend']}. "
                    f"Kompaniyaning moliyaviy holati va joriy texnik vaziyatini bahola."
                )
                try:
                    ai_response = ai_model.generate_content(prompt)
                    ai_summary = f"\n🤖 **AI Xulosasi:**\n{ai_response.text.strip()}"
                except Exception as ai_err:
                    logging.error(f"Gemini xatosi: {ai_err}")
                    ai_summary = "\n🤖 **AI Xulosasi:** Vaqtincha mavjud emas."

            result_text = (
                f"📊 **{company_name} ({ticker})**\n"
                f"🏢 Sektor: {sector}\n"
                f"💰 Narx: **${entry}**\n\n"
                f"📑 **Fundamental ko'rsatkichlar (FMP & YF):**\n"
                f"• P/E: {pe_str}\n"
                f"• ROE: {roe_str} | ROA: {roa_str}\n"
                f"• Debt/Equity: {de_str}\n\n"
                f"📈 **Texnik holat (D1):**\n"
                f"• Trend: {tech['trend']}\n"
                f"• RSI (14): {tech['rsi']} | ATR: ${tech['atr']}\n"
                f"• TP1: ${tp1} | TP2: ${tp2} | SL: ${sl}\n"
                f"{ai_summary}"
            )
            bot.edit_message_text(result_text, chat_id, wait_msg.message_id, parse_mode="Markdown")

    except Exception as e:
        logging.error(f"Umumiy xatolik ({ticker}): {e}")
        bot.edit_message_text(f"⚠️ {ticker} tahlilida xatolik yuz berdi: {str(e)}", chat_id, wait_msg.message_id)

if __name__ == "__main__":
    import os
    import threading
    from http.server import HTTPServer, BaseHTTPRequestHandler

    class SimpleHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Bot ishlayapti!")

    def run_server():
        port = int(os.environ.get("PORT", 10000))
        server = HTTPServer(("0.0.0.0", port), SimpleHandler)
        server.serve_forever()

    threading.Thread(target=run_server, daemon=True).start()
    logging.info("Bot ishga tushmoqda...")
    bot.infinity_polling(timeout=60, long_polling_timeout=60)    
    
