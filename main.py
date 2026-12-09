import os
import logging
import requests
import pandas as pd
import numpy as np
import yfinance as yf
from telegram import Update, ReplyKeyboardMarkup, KeyboardButton
from telegram.ext import ApplicationBuilder, ContextTypes, CommandHandler, MessageHandler, filters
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

if GEMINI_API_KEY:
    genai.configure(api_key=GEMINI_API_KEY)
    ai_model = genai.GenerativeModel("gemini-2.5-flash")
else:
    ai_model = None
    logging.warning("GEMINI_API_KEY kiritilmagan, AI tahlil funksiyasi cheklangan holda ishlaydi.")

# Foydalanuvchi holatini saqlash
user_states = {}
user_data = {}

# Asosiy menyu tugmalari (Async bot uchun)
def get_main_menu():
    keyboard = [
        [KeyboardButton("📊 To'liq AI & Fundamental Tahlil"), KeyboardButton("📈 Texnik & Smart Money (D1)")],
        [KeyboardButton("🎯 Risk Menejment (TP / SL)"), KeyboardButton("⚡ Cheddar Flow & Oqimlar")],
        [KeyboardButton("ℹ️ Yordam")]
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

# FMP API dan ma'lumot olish funksiyasi
def get_fmp_data(ticker):
    if not FMP_API_KEY:
        return {}
    try:
        profile_url = f"https://financialmodelingprep.com/api/v3/profile/{ticker}?apikey={FMP_API_KEY}"
        ratios_url = f"https://financialmodelingprep.com/api/v3/ratios-ttm/{ticker}?apikey={FMP_API_KEY}"
        quote_url = f"https://financialmodelingprep.com/api/v3/quote/{ticker}?apikey={FMP_API_KEY}"
        
        prof_res = requests.get(profile_url, timeout=10).json()
        rat_res = requests.get(ratios_url, timeout=10).json()
        quote_res = requests.get(quote_url, timeout=10).json()
        
        profile = prof_res[0] if isinstance(prof_res, list) and prof_res else {}
        ratios = rat_res[0] if isinstance(rat_res, list) and rat_res else {}
        quote = quote_res[0] if isinstance(quote_res, list) and quote_res else {}
        
        return {
            "companyName": profile.get("companyName", ticker),
            "sector": profile.get("sector", "Noma'lum"),
            "industry": profile.get("industry", "Noma'lum"),
            "mktCap": profile.get("mktCap", 0),
            "pe": ratios.get("peRatioTTM", profile.get("pe", "N/A")),
            "roe": ratios.get("returnOnEquityTTM", "N/A"),
            "roa": ratios.get("returnOnAssetsTTM", "N/A"),
            "debtToEquity": ratios.get("debtEquityRatioTTM", "N/A"),
            "dividendYield": ratios.get("dividendYielPercentageTTM", "N/A"),
            "volume": quote.get("volume", 0),
            "avgVolume": quote.get("avgVolume", 0),
            "earningsAnnouncement": profile.get("earningsAnnouncement", "N/A")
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
        
    # Fibonacci Darajalari (Oxirgi 6 oylik High/Low asosida)
    sess_high = high.max()
    sess_low = low.min()
    fib_levels = {
        "0.0% (High)": round(sess_high, 2),
        "23.6%": round(sess_high - (sess_high - sess_low) * 0.236, 2),
        "38.2%": round(sess_high - (sess_high - sess_low) * 0.382, 2),
        "50.0%": round(sess_high - (sess_high - sess_low) * 0.5, 2),
        "61.8%": round(sess_high - (sess_high - sess_low) * 0.618, 2),
        "100.0% (Low)": round(sess_low, 2)
    }
        
    return {
        "price": round(current_price, 2),
        "ema20": round(ema20, 2),
        "ema50": round(ema50, 2),
        "rsi": round(rsi, 2),
        "atr": round(atr, 2),
        "swing_high": round(swing_high, 2),
        "swing_low": round(swing_low, 2),
        "trend": trend,
        "fib_levels": fib_levels
    }

# Bot buyruqlari handlerlari
async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    user_states[chat_id] = "MAIN_MENU"
    await update.message.reply_text(
        "Assalomu alaykum! Professional savdo va tahlil tizimi ishga tushdi.\n\n"
        "Quyidagi menyudan kerakli bo'limni tanlang:",
        reply_markup=get_main_menu()
    )

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    text = update.message.text.strip()
    state = user_states.get(chat_id, "MAIN_MENU")

    if text == "📊 To'liq AI & Fundamental Tahlil":
        user_states[chat_id] = "WAITING_TICKER_FULL"
        await update.message.reply_text("To'liq tahlil uchun aksiya tickerini yuboring (masalan: NVDA, AAPL):")
        return
    elif text == "📈 Texnik & Smart Money (D1)":
        user_states[chat_id] = "WAITING_TICKER_TECH"
        await update.message.reply_text("Texnik & SMC tahlili uchun tiker yuboring:")
        return
    elif text == "🎯 Risk Menejment (TP / SL)":
        user_states[chat_id] = "WAITING_RISK_PARAMS"
        await update.message.reply_text(
            "Risk hisoboti uchun ma'lumotlarni quyidagi formatda kiriting:\n"
            "`Tiker Kapital Tavakkal%`\nMasalan: `NVDA 10000 2` (10,000$ balans, 2% risk)"
        )
        return
    elif text == "⚡ Cheddar Flow & Oqimlar":
        user_states[chat_id] = "WAITING_TICKER_FLOW"
        await update.message.reply_text("Oqimlar va institutsional faollikni kuzatish uchun tiker yuboring:")
        return
    elif text == "ℹ️ Yordam":
        await update.message.reply_text(
            "Tizim bo'yicha qo'llanma:\n"
            "• Har bir modul FMP va yfinance ma'lumotlariga tayanadi.\n"
            "• Risk menejmenti Stop Loss va Take Profit darajalarini ATR ko'rsatkichi asosida aniqlaydi.\n"
            "• AI tahlili fundamental ko'rsatkichlar va texnik holatni umumlashtiradi."
        )
        return

    # Ticker yoki parametrlar kutish holatlari
    await process_data_input(update, context, text, state)

async def process_data_input(update: Update, context: ContextTypes.DEFAULT_TYPE, text: ModuleParameter, state: str):
    chat_id = update.effective_chat.id
    
    if state == "WAITING_RISK_PARAMS":
        parts = text.split()
        if len(parts) < 3:
            await update.message.reply_text("Noto'g'ri format! Masalan: `NVDA 10000 2` deb yozing.")
            return
        ticker = parts[0].upper()
        try:
            capital = float(parts[1])
            risk_pct = float(parts[2])
        except ValueError:
            await update.message.reply_text("Kapital va risk foizi raqam bo'lishi shart.")
            return
        
        status_msg = await update.message.reply_text(f"⏳ {ticker} uchun risk hisoblanmoqda...")
        try:
            stock = yf.Ticker(ticker)
            df = stock.history(period="3mo", interval="1d")
            if df.empty:
                await context.bot.edit_message_text("Ma'lumot topilmadi.", chat_id, status_msg.message_id)
                return
            tech = calculate_technical_smc(df)
            
            entry = tech["price"]
            risk_amount = capital * (risk_pct / 100.0)
            sl_price = round(entry - (1.5 * tech["atr"]), 2)
            tp1_price = round(entry + (3.0 * tech["atr"]), 2)
            tp2_price = round(entry + (5.0 * tech["atr"]), 2)
            
            position_size_shares = int(risk_amount // (1.5 * tech["atr"])) if tech["atr"] > 0 else 0
            
            result = (
                f"🎯 **{ticker} — Risk & Pozitsiya Menejmenti**\n\n"
                f"💰 Hisob balanti: `${capital:,.2f}` | Xavf: `{risk_pct}%` (`${risk_amount:,.2f}`)\n"
                f"🟢 Kirish narxi: `${entry}`\n"
                f"🛑 Stop Loss (SL): `${sl_price}`\n"
                f"🎯 Take Profit 1 (TP1): `${tp1_price}`\n"
                f"🚀 Take Profit 2 (TP2): `${tp2_price}`\n\n"
                f"📊 Tavsiya etilgan hajm: *{position_size_shares} dona aktsiya*\n"
                f"📏 ATR (Volatillik): `${tech['atr']}`"
            )
            await context.bot.edit_message_text(result, chat_id, status_msg.message_id, parse_mode='Markdown')
        except Exception as e:
            await context.bot.edit_message_text(f"Xatolik: {e}", chat_id, status_msg.message_id)
        user_states[chat_id] = "MAIN_MENU"
        return

    # Ticker asosidagi tahlillar
    ticker = text.split()[0].upper()
    status_msg = await update.message.reply_text(f"⏳ {ticker} tahlili boshlandi...")

    try:
        stock = yf.Ticker(ticker)
        df = stock.history(period="6mo", interval="1d")
        if df.empty:
            await context.bot.edit_message_text(f"❌ '{ticker}' topilmadi.", chat_id, status_msg.message_id)
            return

        tech = calculate_technical_smc(df)
        fmp = get_fmp_data(ticker)
        info = stock.info

        company_name = fmp.get("companyName") or info.get("shortName", ticker)
        sector = fmp.get("sector") or info.get("sector", "Noma'lum")
        pe = fmp.get("pe") or info.get("tailingPE", "N/A")
        roe = fmp.get("roe") or info.get("returnOnEquity", "N/A")
        roa = fmp.get("roa") or info.get("returnOnAssets", "N/A")
        d_to_e = fmp.get("debtToEquity") or info.get("debtToEquity", "N/A")
        vol = fmp.get("volume") or info.get("volume", 0)
        avg_vol = fmp.get("avgVolume") or info.get("averageVolume", 0)

        if state == "WAITING_TICKER_TECH":
            fib_str = "\n".join([f"• {k}: ${v}" for k, v in tech['fib_levels'].items()])
            result = (
                f"📈 **{company_name} ({ticker}) — Texnik & Smart Money (D1)**\n\n"
                f"💰 Joriy narx: **${tech['price']}**\n"
                f"📊 Struktura: **{tech['trend']}**\n"
                f"📉 EMA 20: `${tech['ema20']}` | EMA 50: `${tech['ema50']}`\n"
                f"⚡ RSI (14): `{tech['rsi']}`\n"
                f"💧 Likvidlik zonalari: High `${tech['swing_high']}` / Low `${tech['swing_low']}`\n\n"
                f"Fibonacci Darajalari:\n{fib_str}"
            )
            await context.bot.edit_message_text(result, chat_id, status_msg.message_id, parse_mode='Markdown')

        elif state == "WAITING_TICKER_FLOW":
            flow_analysis = "Yuqori" if vol > avg_vol and avg_vol > 0 else "Oddiy"
            result = (
                f"⚡ **{company_name} ({ticker}) — Cheddar Flow & Institutsional Oqimlar**\n\n"
                f"📊 Bugungi hajm (Volume): `{vol:,}`\n"
                f"📈 O'rtacha hajm (Avg Vol): `{avg_vol:,}`\n"
                f"🌊 Oqim intensivligi: *{flow_analysis}*\n"
                f"📌 Izoh: O'rtacha hajmdan yuqori bo'lishi yirik o'yinchilarning faolligini ko'rsatadi."
            )
            await context.bot.edit_message_text(result, chat_id, status_msg.message_id, parse_mode='Markdown')

        else: # FULL_ANALYSIS
            ai_summary = "AI tahlili vaqtincha mavjud emas."
            if ai_model:
                prompt = (
                    f"Sen professional fond bozori tahlilchisisisan. {company_name} ({ticker}) aksiyasi bo'yicha "
                    f"o'zbek tilida qisqa va aniq xulosa ber.\n"
                    f"Ma'lumotlar: Narx=${tech['price']}, Sektor={sector}, P/E={pe}, ROE={roe}, "
                    f"Volumening o'rtachaga nisbati={vol}/{avg_vol}, RSI={tech['rsi']}, Trend={tech['trend']}."
                )
                try:
                    response = ai_model.generate_content(prompt)
                    ai_summary = response.text.strip()
                except Exception as e:
                    logging.error(f"AI xatosi: {e}")

            result = (
                f"📊 **{company_name} ({ticker}) — To'liq Tahlil**\n\n"
                f"🏢 Sektor: {sector} | Narx: **${tech['price']}**\n\n"
                f"📑 **Fundamentallar:** P/E: `{pe}` | ROE: `{roe}` | D/E: `{d_to_e}`\n"
                f"📈 **Texnik holat:** Trend: `{tech['trend']}` | RSI: `{tech['rsi']}`\n"
                f"🤖 **Gemini AI Xulosasi:**\n{ai_summary}"
            )
            await context.bot.edit_message_text(result, chat_id, status_msg.message_id, parse_mode='Markdown')

    except Exception as e:
        await context.bot.edit_message_text(f"Xatolik: {e}", chat_id, status_msg.message_id)
    
    user_states[chat_id] = "MAIN_MENU"

if __name__ == "__main__":
    if not BOT_TOKEN:
        logging.error("BOT_TOKEN aniqlanmadi!")
        exit(1)
        
    application = ApplicationBuilder().token(BOT_TOKEN).build()
    
    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    
    logging.info("Bot ishga tushirilmoqda...")
    application.run_polling()
