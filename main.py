import os
import io
import schedule
import time
import threading
import logging
from flask import Flask
from typing import Final
import pandas as pd
import numpy as np
import yfinance as yf
from telebot import TeleBot, types
from google import genai
from google.genai import types as genai_types

# Logging sozlamasi
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

TOKEN: Final = os.getenv("BOT_TOKEN", "")
GEMINI_API_KEY: Final = os.getenv("GEMINI_API_KEY", "")
CHANNEL_ID = os.getenv("-1003705704983", "@your_channel")
ADMIN_ID = int(os.getenv("ADMIN_ID", "745170275"))  # O'z Telegram ID raqamingizni kiriting

if not TOKEN or not GEMINI_API_KEY:
    logging.error("BOT_TOKEN yoki GEMINI_API_KEY topilmadi!")

bot = TeleBot(TOKEN)
client = genai.Client(api_key=GEMINI_API_KEY)

# Kesh xotiralar
STATIC_CACHE = {}
USER_LANGUAGES = {} # chat_id -> 'UZ_LAT' | 'UZ_CYR' | 'RU'
WEEKLY_SIGNALS = {} # Dushanbadan boshlab arxiv
VIP_STATUS = {}     # chat_id -> bool

# Lug'at va Qo'llanma matnlari
GUIDES = {
    'UZ_LAT': {
        'welcome': "Xush kelibsiz! Marhamat, tilni tanlang:",
        'guide': "BOT YO‘RIQNOMASI:\n1. Chuqur Tahlil - tanlangan aksiya bo‘yicha fundamental va texnik tahlil.\n2. AI Signal - strategiya asosida avtomatik signallar.\n3. Grafik Skaner - yuborilgan rasmni tahlil qilish.\n4. Moliyaviy Lug‘at - ko‘rsatkichlar tushuntirishi.\n5. Risk Menejment - xavfsiz lot hisoblagich.\n6. Backtest - strategiyani sinash.\n7. AI Yordam - savollarga javob.\n8. Bot Yo‘riqnomasi - ushbu qo‘llanma.",
        'dict_prompt': "Moliyaviy lug‘at rejimi. Iltimos, tushuntirish kerak bo‘lgan ko‘rsatkich nomini yozing (masalan: P/E, EPS). Aksiya nomini yozmang!",
        'risk_prompt': "Risk menejment. Iltimos, umumiy balansingizni va tavakkal qilmoqchi bo‘lgan foizni kiriting (masalan: 100 2).",
        'ai_help': "AI Yordamchiga xush kelibsiz! Portfelingiz yoki moliyaviy savollaringizni yozing."
    },
    'UZ_CYR': {
        'welcome': "Хush келибсиз! Марҳамат, тилни танlang:",
        'guide': "БОТ ЙЎРИҚНОМАСИ:\n1. Чуқур Таҳлил - танланган акция бўйича фундаментал ва техник таҳлил.\n2. AI Signal - стратегия асосида автоматик сигналlar.\n3. График Сканер - юборилган расмни таҳлил қилиш.\n4. Молиявий Луғат - кўрсаткичлар тушунтириши.\n5. Риск Менежмент - хавфсиз лот ҳисоблагич.\n6. Backtest - стратегияни синаш.\n7. AI Ёрдам - саволларга жавоб.\n8. Бот ЙўриҚномаси - ушбу қўлланма.",
        'dict_prompt': "Молиявий луғат режими. Илтимос, тушунтириш керак бўлган кўрсаткич номини ёзинг (масалан: P/E, EPS). Акция номини ёзманг!",
        'risk_prompt': "Риск менеджмент. Илтимос, умумий балансингизни ва таваккал қилмоқчи бўлган фоизни киритинг (масалан: 100 2).",
        'ai_help': "AI Ёрдамчига хуш келибсиз! Портфелингиз ёки молиявий саволларингизни ёзинг."
    },
    'RU': {
        'welcome': "Добро пожаловать! Пожалуйста, выберите язык:",
        'guide': "ИНСТРУКЦИЯ ПО БОТУ:\n1. Глубокий Анализ - фундаментальный и технический анализ акции.\n2. AI Signal - автоматические сигналы по стратегии.\n3. График Сканнер - анализ отправленного графика.\n4. Финансовый Словарь - объяснение показателей.\n5. Риск Менежмент - расчет безопасного лота.\n6. Backtest - проверка стратегии.\n7. AI Помощник - ответы на вопросы.\n8. Инструкция - данное руководство.",
        'dict_prompt': "Режим финансового словаря. Введите название показателя для объяснения (например: P/E, EPS). Не пишите тикер акции!",
        'risk_prompt': "Риск менеджмент. Введите ваш общий баланс и процент риска (например: 100 2).",
        'ai_help': "Добро пожаловать в AI Помощник! Задайте вопрос по вошему портфелю."
    }
}

def get_keyboard(lang: str, mode: str = 'main', is_admin: bool = False, vip_active: bool = False):
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
    if mode == 'lang':
        markup.row("O‘zbekcha (Lotin)", "Ўзбекча (Кирилл)", "Русский")
        return markup
    
    if vip_active:
        markup.row("🔙 Oddiy rejimga qaytish")
        markup.add(types.KeyboardButton("👑 VIP Ustoz Rejimi Faol (Har qanday savolni berishingiz mumkin)"))
        return markup

    btn_names = {
        'UZ_LAT': ["🔎 Chuqur Tahlil", "📡 AI Signal", "📊 Grafik Skaner", "📖 Moliyaviy Lug‘at", 
                   "🛡️ Risk Menejment", "🧪 Backtest", "🤖 AI Yordam", "ℹ️ Bot Yo‘riqnomasi"],
        'UZ_CYR': ["🔎 Чуқур Таҳлил", "📡 AI Signal", "📊 График Сканер", "📖 Молиявий Луғат", 
                   "🛡️ Риск Менежмент", "🧪 Backtest", "🤖 AI Ёрдам", "ℹ️ Бот ЙўриҚномаси"],
        'RU': ["🔎 Глубокий Анализ", "📡 AI Signal", "📊 График Сканнер", "📖 Финансовый Словарь", 
               "🛡️ Риск Менежмент", "🧪 Backtest", "🤖 AI Помощник", "ℹ️ Инструкция"]
    }
    b = btn_names.get(lang, btn_names['UZ_LAT'])
    markup.row(b[0], b[1])
    markup.row(b[2], b[3])
    markup.row(b[4], b[5])
    markup.row(b[6], b[7])
    
    if is_admin:
        markup.row("👑 VIP Admin rejim")
        
    return markup

# Flask Server
app = Flask(__name__)

@app.route("/")
def health_check():
    return "Bot is running perfectly!", 200

def run_flask():
    port = int(os.getenv("PORT", 10000))
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)

def check_reset_weekly_archive():
    global WEEKLY_SIGNALS
    current_weekday = time.strftime("%A")
    if current_weekday == "Monday":
        if "last_reset" not in STATIC_CACHE or STATIC_CACHE["last_reset"] != time.strftime("%Y-%W"):
            WEEKLY_SIGNALS.clear()
            STATIC_CACHE["last_reset"] = time.strftime("%Y-%W")
            logging.info("Haftalik signal arxivi tozalandi (Yangi dushanba).")

@bot.message_handler(commands=['start'])
def start(message: types.Message):
    msg_text = "Tilni tanlang / Тилни танланг / Выберите язык:"
    bot.send_message(message.chat.id, msg_text, reply_markup=get_keyboard('', 'lang'))

@bot.message_handler(func=lambda m: m.text in ["O‘zbekcha (Lotin)", "Ўзбекча (Кирилл)", "Русский"])
def set_lang(message: types.Message):
    lang_map = {"O‘zbekcha (Lotin)": 'UZ_LAT', "Ўзбекча (Кирилл)": 'CYR', "Русский": 'RU'}
    lang = lang_map.get(message.text, 'UZ_LAT')
    USER_LANGUAGES[message.chat.id] = lang
    is_admin = (message.chat.id == ADMIN_ID)
    bot.send_message(message.chat.id, GUIDES[lang]['welcome'], reply_markup=get_keyboard(lang, is_admin=is_admin))

@bot.message_handler(func=lambda m: True)
def router(message: types.Message):
    chat_id = message.chat.id
    lang = USER_LANGUAGES.get(chat_id, 'UZ_LAT')
    text = message.text.strip()
    is_admin = (chat_id == ADMIN_ID)
    is_vip = VIP_STATUS.get(chat_id, False)

    if not lang:
        start(message)
        return

    check_reset_weekly_archive()

    # VIP Rejimni boshqarish
    if text == "👑 VIP Admin rejim" and is_admin:
        VIP_STATUS[chat_id] = True
        bot.send_message(chat_id, "👑 VIP Ustoz rejimi yoqildi. Men sizning yaqin do'stingiz, ustozingiz va yordamchingizman. Istalgan savolingizni bering!", reply_markup=get_keyboard(lang, is_admin=is_admin, vip_active=True))
        return

    if text == "🔙 Oddiy rejimga qaytish" and is_admin:
        VIP_STATUS[chat_id] = False
        bot.send_message(chat_id, "Oddiy rejimga qaytildi.", reply_markup=get_keyboard(lang, is_admin=is_admin, vip_active=False))
        return

    # Agar VIP rejimda bo'lsa, maxsus muloqot va chuqur tahlil
    if is_vip:
        if message.content_type == 'photo':
            process_vip_image_analysis(message)
        else:
            process_vip_conversation(message)
        return

    # Oddiy rejim menyulari
    if "Yo‘riqnoma" in text or "Инструкция" in text:
        bot.send_message(chat_id, GUIDES[lang]['guide'], reply_markup=get_keyboard(lang, is_admin=is_admin))
        return
    
    if "Lug‘at" in text or "Луғат" in text or "Словарь" in text:
        bot.send_message(chat_id, GUIDES[lang]['dict_prompt'], reply_markup=get_keyboard(lang, is_admin=is_admin))
        return

    if "Menejment" in text:
        bot.send_message(chat_id, GUIDES[lang]['risk_prompt'], reply_markup=get_keyboard(lang, is_admin=is_admin))
        return

    if "Yordam" in text or "Помощник" in text:
        bot.send_message(chat_id, GUIDES[lang]['ai_help'], reply_markup=get_keyboard(lang, is_admin=is_admin))
        return

    if "AI Signal" in text:
        current_day = time.strftime("%Y-%m-%d")
        if current_day not in WEEKLY_SIGNALS or not WEEKLY_SIGNALS[current_day]:
            report = "Bugun uchun hali ma'lumotlar qayd etilmadi yoki 00:00 holati."
        else:
            report = f"📅 *{current_day} holatidagi signallar arxivi*:\n" + "\n".join(WEEKLY_SIGNALS[current_day])
        bot.send_message(chat_id, report, parse_mode='Markdown', reply_markup=get_keyboard(lang, is_admin=is_admin))
        return

    # Rasm yuborilganda tahlil qilish (Oddiy foydalanuvchilar uchun)
    if message.content_type == 'photo':
        process_image_analysis(message, is_admin)
        return

    # Kiritilgan matn yoki ticker boyicha tahlil
    parts = text.split()
    if len(parts) >= 3 and parts[1].isdigit() and parts[2].isdigit():
        ticker = parts[0].upper()
        try:
            balance = float(parts[1])
            risk_percent = float(parts[2])
            stock = yf.Ticker(ticker)
            hist = stock.history(period="1mo")
            if hist.empty:
                bot.send_message(chat_id, "Noto'g'ri ticker.", reply_markup=get_keyboard(lang, is_admin=is_admin))
                return
            close_price = hist['Close'].iloc[-1]
            risk_usd = balance * (risk_percent / 100)
            sl_price = close_price * 0.95
            tp1_price = close_price * 1.05
            shares_amount = int(risk_usd / (close_price * 0.05)) if close_price > 0 else 0
            response_text = f"🛡️ *{ticker} - Risk Menejmenti*\n💰 Balans: ${balance:.2f} | Xavf: {risk_percent}%\n🟢 Kirish: ${close_price:.2f}\n🔴 SL: ${sl_price:.2f}\n🎯 TP: ${tp1_price:.2f}\n📊 Hajm: {shares_amount} dona"
            bot.send_message(chat_id, response_text, parse_mode='Markdown', reply_markup=get_keyboard(lang, is_admin=is_admin))
            return
        except Exception as e:
            logging.error(f"Xatolik: {e}")

    bot.send_message(chat_id, "So'rov qabul qilindi, tahlil qilinmoqda...", reply_markup=get_keyboard(lang, is_admin=is_admin))

# VIP Rejimdagi suhbat va tahlil logikasi
def process_vip_conversation(message: types.Message):
    user_text = message.text
    system_instruction = (
        "Siz foydalanuvchining shaxsiy VIP ustozisiz, yaqin do'sti, tajribali maslahatchisi va ishonchli hamrosisiz. "
        "Foydalanuvchi bilan juda samimiy, hurmatli va yaqin munosabatda bo'ling (kerak bo'lsa aka-ukadek, ustoz-shogirddek). "
        "Savollarga qisqa qochdi-ketdi emas, balki chuqur, tushunarli va batafsil javob bering. "
        "Foydalanuvchi qaysi tilda (Lotin, Kirill yoki Ruscha) yozsa, aynan o'sha tilda va scriptda javob qaytaring."
    )
    try:
        response = client.models.generate_content(
            model='gemini-2.8-flash',
            contents=user_text,
            config=genai_types.GenerateContentConfig(system_instruction=system_instruction)
        )
        bot.reply_to(message, response.text, parse_mode='Markdown')
    except Exception as e:
        bot.reply_to(message, "VIP rejimda javob olishda xatolik yuz berdi.")
        logging.error(f"VIP suhbat xatosi: {e}")

# VIP Rejimda rasm (grafik, portfel) tahlili
def process_vip_image_analysis(message: types.Message):
    file_id = message.photo[-1].file_id
    file_info = bot.get_file(file_id)
    downloaded_file = bot.download_file(file_info.file_path)
    
    prompt = (
        "👑 VIP USTOZ REJIMI: Ushbu grafikni (yoki portfel/opsionlar rasmini) o'ta chuqur professional va batafsil tahlil qiling. "
        "Barcha texnik va fundamental jihatlarni, shamlar shakllanishini, likvidlik zonalarini, xavf va foyda nisbatini aniq ko'rsating. "
        "Tahlilni o'z shogirdiga yo'l-yo'riq ko'rsatayotgan tajribali ustozdek samimiy va ishonchli uslubda yetkazing."
    )
    try:
        response = client.models.generate_content(
            model='gemini-2.8-flash',
            contents=[genai_types.Part.from_bytes(data=downloaded_file, mime_type='image/jpeg'), prompt]
        )
        bot.reply_to(message, f"📊 *VIP Ustoz Tahlili*:\n\n{response.text}", parse_mode='Markdown')
    except Exception as e:
        bot.reply_to(message, "Rasm tahlil qilishda xatolik yuz berdi.")
        logging.error(f"VIP rasm tahlili xatosi: {e}")

def process_image_analysis(message: types.Message, is_admin: bool):
    file_id = message.photo[-1].file_id
    file_info = bot.get_file(file_id)
    downloaded_file = bot.download_file(file_info.file_path)
    
    prompt = ("Siz professional bozor tahlilchisiz. Ushbu grafikni chuqur tahlil qiling. "
              "Trend yo'nalishi, qo'llab-quvvatlash va qarshilik zonalari, indikatorlar signallari hamda kirish/chiqish nuqtalarini aniqlang.")
    
    try:
        response = client.models.generate_content(
            model='gemini-2.8-flash',
            contents=[genai_types.Part.from_bytes(data=downloaded_file, mime_type='image/jpeg'), prompt]
        )
        analysis_result = response.text
        
        current_day = time.strftime("%Y-%m-%d")
        if current_day not in WEEKLY_SIGNALS:
            WEEKLY_SIGNALS[current_day] = []
        WEEKLY_SIGNALS[current_day].append(analysis_result)
        
        bot.reply_to(message, f"📊 *Grafik tahlili*:\n\n{analysis_result}", parse_mode='Markdown')
    except Exception as e:
        bot.reply_to(message, "Grafikni tahlil qilishda xatolik yuz berdi.")
        logging.error(f"Rasm tahlili xatosi: {e}")

def send_morning_digest():
    prompt = ("Siz professional bozor tahlilchisiz. Bugungi kun uchun makroiqtisodiy yangiliklar, "
              "sektorlar holati, VIX va Greed Index tahlili hamda xavf-xatar ogohlantirishini yozing.")
    try:
        response = client.models.generate_content(rem_content = client.models.generate_content(model='gemini-2.8-flash', contents=prompt)
        digest_text = response.text
        if CHANNEL_ID != "@your_channel":
            bot.send_message(CHANNEL_ID, f"🌅 **Ertalabki Bozor Dayjesti**\n\n{digest_text}", parse_mode='Markdown')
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
    bot.infinity_polling()
