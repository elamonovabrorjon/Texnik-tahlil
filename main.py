import os
import time
import threading
import logging
from flask import Flask
from typing import Final
import schedule
import yfinance as yf
from telebot import TeleBot, types
from google import genai
from google.genai import types as genai_types

btn_names = {
    'UZ_LAT': [
        "🔍 Chuqur Tahlil", "📈 AI Signal",
        "📊 Grafik Skaner", "📖 Moliyaviy Lug‘at",
        "🛡️ Risk Menejment", "📝 Backtest",
        "🤖 AI Yordam", "📋 Bot Yo‘riqnomasi",
        "🌐 SEC Rasmiy", "🔥 Top Signallar",
        "💼 Investorlar Portfeli", "⚡ Bozor Xulosasi"
    ],
    'UZ_CYR': [
        "🔍 Чуқур Таҳлил", "📈 AI Сигнал",
        "📊 График Сканер", "📖 Молиявий Луғат",
        "🛡️ Риск Менежмент", "📝 Бэктест",
        "🤖 AI Ёрдам", "📋 Бот Йўриқномаси",
        "🌐 SEC Расмий", "🔥 Топ Сигналлар",
        "💼 Инвесторлар Портфели", "⚡ Бозор Хулосаси"
    ],
    'RU': [
        "🔍 Глубокий Анализ", "📈 ИИ Сигналы",
        "📊 График Сканнер", "📖 Финансовый Словарь",
        "🛡️ Риск Менежмент", "📝 Бэктест",
        "🤖 ИИ Помощник", "📋 Инструкция по боту",
        "🌐 Официальный SEC", "🔥 Топ Сигналов",
        "💼 Портфель Инвесторов", "⚡ Обзор Рынка"
    ]
}




logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

TOKEN: Final = os.getenv("BOT_TOKEN", "")
GEMINI_API_KEY: Final = os.getenv("GEMINI_API_KEY", "")
CHANNEL_ID = os.getenv("CHANNEL_ID", "-1003705704983")
ADMIN_ID = int(os.getenv("ADMIN_ID", "745170275"))

if not TOKEN or not GEMINI_API_KEY:
    logging.error("BOT_TOKEN yoki GEMINI_API_KEY topilmadi!")

bot = TeleBot(TOKEN)
client = genai.Client(api_key=GEMINI_API_KEY)

# Model nomi (agar akkauntingizda boshqa model faol bo'lsa, shu yerdan o'zgartiring)
MODEL_NAME = os.getenv("GEMINI_MODEL", "gemini-3.5-flash")

# Xotira va foydalanuvchi holatlari
STATIC_CACHE = {}
USER_LANGUAGES = {}   # chat_id -> 'UZ_LAT' | 'UZ_CYR' | 'RU'
USER_STATES = {}      # chat_id -> 'DEEP_ANALYSIS' | 'DICT' | 'RISK' | 'BACKTEST' | 'AI_HELP' | None
WEEKLY_SIGNALS = {}   # 'YYYY-MM-DD' -> list[str]
VIP_STATUS = {}       # chat_id -> bool

GUIDES = {
    'UZ_LAT': {
        'welcome': "Xush kelibsiz! Kerakli bo‘limni tanlang:",
        'guide': (
            "BOT YO‘RIQNOMASI:\n"
            "1. Chuqur Tahlil - aksiya nomini yozing (masalan: NVDA, AAPL).\n"
            "2. AI Signal - bugungi grafik tahlillar arxivi.\n"
            "3. Grafik Skaner - grafik skrinshotini rasm qilib yuboring.\n"
            "4. Moliyaviy Lug‘at - atama yozing (masalan: P/E, RSI, ROE).\n"
            "5. Risk Menejment - 'TICKER BALANS FOIZ' yozing (masalan: NVDA 1000 2).\n"
            "6. Backtest - shart va muddat yozing (masalan: NVDA RSI 30 dan yuqoriga buzish, oxirgi 1 yil).\n"
            "7. AI Yordam - erkin savol bering."
        ),
        'deep_prompt': "🔎 Chuqur Tahlil: Tahlil qilmoqchi bo‘lgan aksiya tickerini yozing (masalan: NVDA, AAPL, TSLA).",
        'dict_prompt': "📖 Moliyaviy lug‘at: Tushuntirish kerak bo‘lgan ko‘rsatkich nomini yozing (masalan: P/E, EPS, RSI).",
        'risk_prompt': "🛡️ Risk menejment: 'TICKER BALANS FOIZ' ko‘rinishida yozing (masalan: NVDA 100 2).",
        'backtest_prompt': (
            "🧪 Backtest so‘rovi:\n"
            "Aniq strukturada yozing: [Aksiya] + [Shart/Indikator] + [Vaqt oralig‘i]\n"
            "Masalan: NVDA aksiyasi RSI 30 zonasini yuqoriga buzgan holatlari, oxirgi 1 yil."
        ),
        'ai_help': "🤖 AI Yordamchi: Portfel, bozor yoki savolingizni yozing."
    },
    'UZ_CYR': {
        'welcome': "Хуш келибсиз! Керакли бўлимни танланг:",
        'guide': (
            "БОТ ЙЎРИҚНОМАСИ:\n"
            "1. Чуқур Таҳлил - акция тикерини ёзинг (масалан: NVDA, AAPL).\n"
            "2. AI Signal - бугунги график таҳлиллар архиви.\n"
            "3. График Сканер - график расмини юборинг.\n"
            "4. Молиявий Луғат - атама ёзинг (масалан: P/E, RSI, ROE).\n"
            "5. Риск Менежмент - 'TICKER БАЛАНС ФОИЗ' ёзинг (масалан: NVDA 1000 2).\n"
            "6. Backtest - шарт ва муддат ёзинг (масалан: NVDA RSI 30 дан юқорига бузиш, охирги 1 йил).\n"
            "7. AI Ёрдам - эркин савол беринг."
        ),
        'deep_prompt': "🔎 Чуқур Таҳлил: Акция тикерини ёзинг (масалан: NVDA, AAPL, TSLA).",
        'dict_prompt': "📖 Молиявий луғат: Кўрсаткич номини ёзинг (масалан: P/E, EPS, RSI).",
        'risk_prompt': "🛡️ Риск менеджмент: 'TICKER БАЛАНС ФОИЗ' кўринишида ёзинг (масалан: NVDA 100 2).",
        'backtest_prompt': (
            "🧪 Backtest сўрови:\n"
            "Аниқ структурада ёзинг: [Акция] + [Шарт/Индикатор] + [Вақт оралиғи]\n"
            "Масалан: NVDA акцияси RSI 30 зонасини юқорига бузган ҳолатлари, охирги 1 йил."
        ),
        'ai_help': "🤖 AI Ёрдамчи: Портфел ёки саволингизни ёзинг."
    },
    'RU': {
        'welcome': "Добро пожаловать! Выберите раздел:",
        'guide': (
            "ИНСТРУКЦИЯ ПО БОТУ:\n"
            "1. Глубокий Анализ - введите тикер акции (например: NVDA, AAPL).\n"
            "2. AI Signal - архив сегодняшних анализов графиков.\n"
            "3. График Сканнер - отправьте скриншот графика.\n"
            "4. Финансовый Словарь - введите термин (например: P/E, RSI, ROE).\n"
            "5. Риск Менежмент - введите 'TICKER БАЛАНС ПРОЦЕНТ' (например: NVDA 1000 2).\n"
            "6. Backtest - укажите условие и период (например: NVDA пробой RSI 30 вверх за последний год).\n"
            "7. AI Помощник - задайте вопрос."
        ),
        'deep_prompt': "🔎 Глубокий Анализ: Введите тикер акции (например: NVDA, AAPL, TSLA).",
        'dict_prompt': "📖 Финансовый словарь: Введите название показателя (например: P/E, EPS, RSI).",
        'risk_prompt': "🛡️ Риск менеджмент: Введите 'TICKER БАЛАНС ПРОЦЕНТ' (например: NVDA 100 2).",
        'backtest_prompt': (
            "🧪 Запрос Backtest:\n"
            "Напишите по структуре: [Акция] + [Условие/Индикатор] + [Период]\n"
            "Например: пробой RSI 30 вверх по NVDA за последний год."
        ),
        'ai_help': "🤖 AI Помощник: Напишите ваш вопрос по портфелю или рынку."
    }
}

def send_safe(chat_id: int, text: str, reply_markup=None, reply_to: types.Message = None):
    """Markdown xatosi chiqsa, oddiy matn sifatida yuboradi."""
    try:
        if reply_to:
            return bot.reply_to(reply_to, text, parse_mode='Markdown', reply_markup=reply_markup)
        return bot.send_message(chat_id, text, parse_mode='Markdown', reply_markup=reply_markup)
    except Exception:
        if reply_to:
            return bot.reply_to(reply_to, text, reply_markup=reply_markup)
        return bot.send_message(chat_id, text, reply_markup=reply_markup)

def ask_gemini(prompt: str, system_instruction: str = None) -> str:
    config = genai_types.GenerateContentConfig(system_instruction=system_instruction) if system_instruction else None
    response = client.models.generate_content(
        model=MODEL_NAME,
        contents=prompt,
        config=config
    )
    return response.text or "Javob qaytarilmadi."

def get_keyboard(lang: str, mode: str = 'main', is_admin: bool = False, vip_active: bool = False):
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
    if mode == 'lang':
        markup.row("O‘zbekcha (Lotin)", "Ўзбекча (Кирилл)", "Русский")
        return markup

    if vip_active:
        markup.row("🔙 Oddiy rejimga qaytish")
        markup.row("💡 So‘rov yozish qoidasi")
        return markup

    
   
   
    'UZ_LAT': [
        "🔍 Chuqur Tahlil", "📈 AI Signal",
        "📊 Grafik Skaner", "📖 Moliyaviy Lug‘at",
        "🛡️ Risk Menejment", "📝 Backtest",
        "🤖 AI Yordam", "📋 Bot Yo‘riqnomasi",
        "🌐 SEC Rasmiy", "🔥 Top Signallar",
        "💼 Investorlar Portfeli", "⚡ Bozor Xulosasi"
    ],

    'UZ_CYR': [
        "🔍 Чуқур Таҳлил", "📈 AI Сигнал",
        "📊 График Сканер", "📖 Молиявий Луғат",
        "🛡️ Риск Менежмент", "📝 Бэктест",
        "🤖 AI Ёрдам", "📋 Бот Йўриқномаси",
        "🌐 SEC Расмий", "🔥 Топ Сигналлар",
        "💼 Инвесторлар Портфели", "⚡ Бозор Хулосаси"
    ],
    'RU': [
        "🔍 Глубокий Анализ", "📈 ИИ Сигналы",
        "📊 График Сканнер", "📖 Финансовый Словарь",
        "🛡️ Риск Менежмент", "📝 Бэктест",
        "🤖 ИИ Помощник", "📋 Инструкция по боту",
        "🌐 Официальный SEC", "🔥 Топ Сигналов",
        "💼 Портфель Инвесторов", "⚡ Обзор Рынка"
    ] }
    


   # Klaviaturada barcha 12 tugmani to'g'ri joylashtirish

markup.row(b[0], b[1], b[2])
markup.row(b[3], b[4], b[5])
markup.row(b[6], b[7], b[8])
markup.row(b[9], b[10], b[11])

# Yangi tugmalar uchun handler'lar (namuna)
@bot.message_handler(func=lambda message: message.text in [name for sublist in btn_names.values() for name in sublist if "SEC" in name or "Rasmiy" in name])
def sec_handler(message):
    bot.reply_to(message, "SEC rasmiy ma'lumotlari va so'nggi hisobotlar tizimi yuklanmoqda...")

@bot.message_handler(func=lambda message: message.text in [name for sublist in btn_names.values() for name in sublist if "Top" in name or "Сигнал" in name])
def top_signals_handler(message):
    bot.reply_to(message, "AI tomonidan tahlil qilingan eng yuqori daromadli signallar ro'yxati shakllantirilmoqda...")

@bot.message_handler(func=lambda message: message.text in [name for sublist in btn_names.values() for name in sublist if "Portfel" in name])
def portfolio_handler(message):
    bot.reply_to(message, "Investorlar portfeli monitoringi va aktivlar tahlili bo'limiga xush kelibsiz.")

@bot.message_handler(func=lambda message: message.text in [name for sublist in btn_names.values() for name in sublist if "Bozor" in name or "Обзор" in name])
def market_review_handler(message):
    bot.reply_to(message, "Bozorning umumiy ahvoli va global iqtisodiy xulosalar tayyorlanmoqda...")


    if is_admin:
        markup.row("👑 VIP Admin rejim")

    return markup

# Flask Server (Render health check uchun)
app = Flask(__name__)

@app.route("/")
def health_check():
    return "Bot is running perfectly!", 200

def run_flask():
    port = int(os.getenv("PORT", 10000))
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)

def check_reset_weekly_archive():
    current_weekday = time.strftime("%A")
    current_week = time.strftime("%Y-%W")
    if current_weekday == "Monday" and STATIC_CACHE.get("last_reset") != current_week:
        WEEKLY_SIGNALS.clear()
        STATIC_CACHE["last_reset"] = current_week
        logging.info("Haftalik signal arxivi tozalandi.")

def get_price_snapshot(ticker: str) -> str:
    try:
        hist = yf.Ticker(ticker).history(period="1mo")
        if hist.empty:
            return f"{ticker} bo‘yicha yfinance'da narx topilmadi."
        last_close = hist['Close'].iloc[-1]
        prev_close = hist['Close'].iloc[-2] if len(hist) > 1 else last_close
        change_pct = ((last_close - prev_close) / prev_close * 100) if prev_close else 0.0
        high_1m = hist['High'].max()
        low_1m = hist['Low'].min()
        return (
            f"Ticker: {ticker} | Oxirgi yopilish: ${last_close:.2f} ({change_pct:+.2f}%) | "
            f"1 oylik min: ${low_1m:.2f}, max: ${high_1m:.2f}"
        )
    except Exception as e:
        logging.warning(f"yfinance xatosi ({ticker}): {e}")
        return f"{ticker} bo‘yicha jonli narx olinmadi."

def run_risk_calc(chat_id: int, lang: str, is_admin: bool, parts: list):
    ticker = parts[0].upper()
    balance = float(parts[1])
    risk_percent = float(parts[2])
    hist = yf.Ticker(ticker).history(period="1mo")
    if hist.empty:
        send_safe(chat_id, f"❌ `{ticker}` uchun narx topilmadi.", get_keyboard(lang, is_admin=is_admin))
        return
    close_price = float(hist['Close'].iloc[-1])
    risk_usd = balance * (risk_percent / 100.0)
    sl_price = close_price * 0.95
    tp1_price = close_price * 1.05
    shares_amount = int(risk_usd / (close_price * 0.05)) if close_price > 0 else 0
    response_text = (
        f"🛡️ *{ticker} - Risk Menejmenti*\n"
        f"💰 Balans: ${balance:.2f} | Xavf: {risk_percent}% (${risk_usd:.2f})\n"
        f"🟢 Kirish: ${close_price:.2f}\n"
        f"🔴 SL (-5%): ${sl_price:.2f}\n"
        f"🎯 TP (+5%): ${tp1_price:.2f}\n"
        f"📊 Hajm: {shares_amount} dona"
    )
    send_safe(chat_id, response_text, get_keyboard(lang, is_admin=is_admin))

@bot.message_handler(commands=['start'])
def start(message: types.Message):
    USER_STATES[message.chat.id] = None
    bot.send_message(
        message.chat.id,
        "Tilni tanlang / Тилни танланг / Выберите язык:",
        reply_markup=get_keyboard('', 'lang')
    )

@bot.message_handler(func=lambda m: m.text in ["O‘zbekcha (Lotin)", "Ўзбекча (Кирилл)", "Русский"])
def set_lang(message: types.Message):
    lang_map = {"O‘zbekcha (Lotin)": 'UZ_LAT', "Ўзбекча (Кирилл)": 'UZ_CYR', "Русский": 'RU'}
    lang = lang_map.get(message.text, 'UZ_LAT')
    USER_LANGUAGES[message.chat.id] = lang
    USER_STATES[message.chat.id] = None
    is_admin = (message.chat.id == ADMIN_ID)
    bot.send_message(message.chat.id, GUIDES[lang]['welcome'], reply_markup=get_keyboard(lang, is_admin=is_admin))

@bot.message_handler(content_types=['photo'])
def handle_photo(message: types.Message):
    chat_id = message.chat.id
    lang = USER_LANGUAGES.get(chat_id, 'UZ_LAT')
    is_admin = (chat_id == ADMIN_ID)
    is_vip = VIP_STATUS.get(chat_id, False)

    file_id = message.photo[-1].file_id
    file_info = bot.get_file(file_id)
    downloaded_file = bot.download_file(file_info.file_path)

    wait_msg = bot.send_message(chat_id, "📊 Grafik tahlil qilinmoqda...")

    if is_vip:
        prompt = (
            "👑 VIP USTOZ REJIMI: Ushbu grafikni (yoki portfel/opsionlar rasmini) chuqur va aniq tahlil qiling. "
            "Trend, qo‘llab-quvvatlash/qarshilik zonalari, likvidlik, xavf va foyda nisbatini ko‘rsating."
        )
        prefix = "📊 *VIP Ustoz Tahlili*:\n\n"
    else:
        prompt = (
            "Siz professional bozor tahlilchisiz. Ushbu grafikni tahlil qiling: "
            "trend yo‘nalishi, qo‘llab-quvvatlash va qarshilik zonalari, indikator/sham signallari hamda kirish/chiqish darajalari."
        )
        prefix = "📊 *Grafik tahlili*:\n\n"

    try:
        response = client.models.generate_content(
            model=MODEL_NAME,
            contents=[genai_types.Part.from_bytes(data=downloaded_file, mime_type='image/jpeg'), prompt]
        )
        analysis_result = response.text or "Tahlil matni qaytarilmadi."
        current_day = time.strftime("%Y-%m-%d")
        WEEKLY_SIGNALS.setdefault(current_day, []).append(analysis_result[:600])
        try:
            bot.delete_message(chat_id, wait_msg.message_id)
        except Exception:
            pass
        send_safe(chat_id, prefix + analysis_result, get_keyboard(lang, is_admin=is_admin, vip_active=is_vip), reply_to=message)
    except Exception as e:
        logging.error(f"Rasm tahlili xatosi: {e}")
        send_safe(chat_id, "❌ Rasmni tahlil qilishda xatolik yuz berdi.", get_keyboard(lang, is_admin=is_admin, vip_active=is_vip))

@bot.message_handler(func=lambda m: True)
def router(message: types.Message):
    chat_id = message.chat.id
    lang = USER_LANGUAGES.get(chat_id, 'UZ_LAT')
    text = (message.text or "").strip()
    is_admin = (chat_id == ADMIN_ID)
    is_vip = VIP_STATUS.get(chat_id, False)

    check_reset_weekly_archive()

    if not text:
        return

    # VIP rejimni yoqish / o'chirish
    if text == "👑 VIP Admin rejim" and is_admin:
        VIP_STATUS[chat_id] = True
        USER_STATES[chat_id] = None
        send_safe(
            chat_id,
            "👑 VIP Ustoz rejimi yoqildi. Savol bering yoki grafik rasmini yuboring.",
            get_keyboard(lang, is_admin=is_admin, vip_active=True)
        )
        return

    if text == "🔙 Oddiy rejimga qaytish" and is_admin:
        VIP_STATUS[chat_id] = False
        USER_STATES[chat_id] = None
        send_safe(chat_id, "Oddiy rejimga qaytildi.", get_keyboard(lang, is_admin=is_admin, vip_active=False))
        return

    if text == "💡 So‘rov yozish qoidasi":
        send_safe(
            chat_id,
            "📌 *Aniq so‘rov formulasi:*\n"
            "`[Aksiya/Ticker]` + `[Shart yoki ko‘rsatkich]` + `[Vaqt oralig‘i]`\n\n"
            "Masalan:\n"
            "• `NVDA aksiyasi RSI 30 zonasini yuqoriga buzgan holatlari foizini tahlil qil, oxirgi 1 yil.`\n"
            "• `AAPL fundamental ko‘rsatkichlari va texnik holatini bahola.`",
            get_keyboard(lang, is_admin=is_admin, vip_active=is_vip)
        )
        return

    # VIP rejimda matnli suhbat
    if is_vip:
        wait_msg = bot.send_message(chat_id, "⏳ VIP Ustoz javob tayyorlamoqda...")
        system_instruction = (
            "Siz foydalanuvchining shaxsiy VIP ustozisiz. Javoblarni aniq, tushunarli va amaliy bering. "
            "Foydalanuvchi qaysi tilda (Lotin, Kirill yoki Ruscha) yozsa, o‘sha tilda javob qaytaring."
        )
        try:
            ans = ask_gemini(text, system_instruction=system_instruction)
            try:
                bot.delete_message(chat_id, wait_msg.message_id)
            except Exception:
                pass
            send_safe(chat_id, ans, get_keyboard(lang, is_admin=is_admin, vip_active=True), reply_to=message)
        except Exception as e:
            logging.error(f"VIP suhbat xatosi: {e}")
            send_safe(chat_id, "❌ VIP rejimda javob olishda xatolik yuz berdi.", get_keyboard(lang, is_admin=is_admin, vip_active=True))
        return

    # Menyu tugmalari
    if "Chuqur Tahlil" in text or "Чуқур Таҳлил" in text or "Глубокий Анализ" in text:
        USER_STATES[chat_id] = 'DEEP_ANALYSIS'
        send_safe(chat_id, GUIDES[lang]['deep_prompt'], get_keyboard(lang, is_admin=is_admin))
        return

    if "Grafik Skaner" in text or "График Сканер" in text or "График Сканнер" in text:
        USER_STATES[chat_id] = 'CHART_SCAN'
        send_safe(chat_id, "📊 Iltimos, tahlil qilinadigan aksiya grafigi rasmini (skrinshot) yuboring.", get_keyboard(lang, is_admin=is_admin))
        return

    if "Yo‘riqnoma" in text or "Йўриқнома" in text or "Инструкция" in text:
        USER_STATES[chat_id] = None
        send_safe(chat_id, GUIDES[lang]['guide'], get_keyboard(lang, is_admin=is_admin))
        return

    if "Lug‘at" in text or "Луғат" in text or "Словарь" in text:
        USER_STATES[chat_id] = 'DICT'
        send_safe(chat_id, GUIDES[lang]['dict_prompt'], get_keyboard(lang, is_admin=is_admin))
        return

    if "Menejment" in text or "Менежмент" in text:
        USER_STATES[chat_id] = 'RISK'
        send_safe(chat_id, GUIDES[lang]['risk_prompt'], get_keyboard(lang, is_admin=is_admin))
        return

    if "Backtest" in text:
        USER_STATES[chat_id] = 'BACKTEST'
        send_safe(chat_id, GUIDES[lang]['backtest_prompt'], get_keyboard(lang, is_admin=is_admin))
        return

    if "Yordam" in text or "Ёрдам" in text or "Помощник" in text:
        USER_STATES[chat_id] = 'AI_HELP'
        send_safe(chat_id, GUIDES[lang]['ai_help'], get_keyboard(lang, is_admin=is_admin))
        return

    if "AI Signal" in text:
        current_day = time.strftime("%Y-%m-%d")
        signals = WEEKLY_SIGNALS.get(current_day, [])
        if not signals:
            report = "📡 Bugun uchun hali grafik signallari qayd etilmadi. Rasm yuboring yoki tahlil qiling."
        else:
            report = f"📡 *{current_day} signallar arxivi*:\n\n" + "\n\n---\n\n".join(signals[-3:])
        send_safe(chat_id, report, get_keyboard(lang, is_admin=is_admin))
        return

    # Risk menejment formati: "NVDA 100 2"
    parts = text.split()
    if len(parts) >= 3 and parts[1].replace('.', '', 1).isdigit() and parts[2].replace('.', '', 1).isdigit():
        try:
            run_risk_calc(chat_id, lang, is_admin, parts)
            USER_STATES[chat_id] = None
            return
        except Exception as e:
            logging.error(f"Risk hisoblash xatosi: {e}")

    # Holat bo'yicha ishlov berish
    state = USER_STATES.get(chat_id)
    wait_msg = bot.send_message(chat_id, "⏳ Tahlil qilinmoqda...")

    try:
        if state == 'DICT':
            prompt = f"Moliyaviy atamani oddiy va aniq tushuntirib bering, formula va amaliy misol keltiring: {text}"
            ans = ask_gemini(prompt)
        elif state == 'BACKTEST':
            prompt = (
                f"Quyidagi backtest so‘rovini tahlil qiling: '{text}'. "
                "Shart qanday tekshirilishini, ehtimoliy ijobiy/salbiy ssenariylarni va qanday ma'lumotlar kerakligini aniq yozing. "
                "(Eslatma: real tarixiy tik ma'lumotlari bo‘lmaganda taxminiy baho berilayotganini eslating.)"
            )
            ans = ask_gemini(prompt)
        elif state == 'DEEP_ANALYSIS' or (len(text) <= 8 and text.isalpha()):
            ticker = text.upper()
            snap = get_price_snapshot(ticker)
            prompt = (
                f"{snap}\nShu aksiya bo‘yicha qisqa va aniq fundamental + texnik tahlil yozing "
                "(asosiy kuchli tomonlar, xavflar, kuzatish darajalari)."
            )
            ans = ask_gemini(prompt)
        else:
            ans = ask_gemini(text)

        USER_STATES[chat_id] = None
        try:
            bot.delete_message(chat_id, wait_msg.message_id)
        except Exception:
            pass
        send_safe(chat_id, ans, get_keyboard(lang, is_admin=is_admin), reply_to=message)
    except Exception as e:
        logging.error(f"Router Gemini xatosi: {e}")
        send_safe(chat_id, "❌ So‘rovni bajarishda xatolik yuz berdi. API kalit yoki model nomini tekshiring.", get_keyboard(lang, is_admin=is_admin))

def send_morning_digest():
    prompt = (
        "Bugungi kun uchun makroiqtisodiy holat, bozor kayfiyati (VIX, Fear & Greed), "
        "asosiy sektorlar va risk ogohlantirishini qisqa va aniq yozing."
    )
    try:
        digest_text = ask_gemini(prompt)
        if CHANNEL_ID and CHANNEL_ID != "@your_channel":
            bot.send_message(CHANNEL_ID, f"🌅 *Ertalabki Bozor Dayjesti*\n\n{digest_text}", parse_mode='Markdown')
        logging.info("Dayjest yuborildi.")
    except Exception as e:
        logging.error(f"Dayjest xatosi: {e}")

def run_scheduler():
    schedule.every().day.at("09:00").do(send_morning_digest)
    while True:
        schedule.run_pending()
        time.sleep(60)

if __name__ == '__main__':
    threading.Thread(target=run_flask, daemon=True).start()
    threading.Thread(target=run_scheduler, daemon=True).start()
    bot.infinity_polling(skip_pending=True, timeout=30, long_polling_timeout=20)
