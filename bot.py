import os
import io
import schedule
import time
import threading
import logging
from typing import Final
import pandas as pd
import numpy as np
import yfinance as yf
import matplotlib.pyplot as plt
from telebot import TeleBot, types
from google import genai
from google.genai import types as genai_types

# Logging sozlamasi
logging.basicConfig(level=logging.INFO)

TOKEN: Final = os.getenv("TELEBOT_TOKEN", "YOUR_BOT_TOKEN")
GEMINI_API_KEY: Final = os.getenv("GEMINI_API_KEY", "YOUR_GEMINI_API_KEY")
CHANNEL_ID = os.getenv("CHANNEL_ID", "@your_channel")

bot = TeleBot(TOKEN)
client = genai.Client(api_key=GEMINI_API_KEY)

# Kesh xotiralar
STATIC_CACHE = {}
USER_LANGUAGES = {} # chat_id -> 'UZ_LAT' | 'UZ_CYR' | 'RU'

# Lug'at va Qo'llanma matnlari (Soddalashtirilgan ko'rinish)
GUIDES = {
    'UZ_LAT': {
        'welcome': "Xush kelibsiz! Marhamat, tilni tanlang:",
        'guide': "BOT YO‘RIQNOMASI:\n1. Chuqur Tahlil - tanlangan aksiya bo‘yicha fundamental va texnik tahlil.\n2. AI Signal - strategiya asosida avtomatik signallar.\n3. Grafik Skaner - yuborilgan rasmni tahlil qilish.\n4. Moliyaviy Lug‘at - ko‘rsatkichlar tushuntirishi.\n5. Risk Menejment - xavfsiz lot hisoblagich.\n6. Backtest - strategiyani sinash.",
        'dict_prompt': "Moliyaviy lug‘at rejimi. Iltimos, tushuntirish kerak bo‘lgan ko‘rsatkich nomini yozing (masalan: P/E, EPS). Aksiya nomini yozmang!",
        'risk_prompt': "Risk menejment. Iltimos, umumiy balansingizni va tavakkal qilmoqchi bo‘lgan foizni kiriting (masalan: 100 2).",
        'ai_help': "AI Yordamchiga xush kelibsiz! Portfelingiz yoki moliyaviy savollaringizni yozing."
    },
    'UZ_CYR': {
        'welcome': "Хush келибсиз! Марҳамат, тилни танlang:",
        'guide': "БОТ ЙЎРИҚНОМАСИ:\n1. Чуқур Таҳлил - танланган акция бўйича фундаментал ва техник таҳлил.\n2. AI Signal - стратегия асосида автоматик сигналлар.\n3. График Сканер - юборилган расмни таҳлил қилиш.\n4. Молиявий Луғат - кўрсаткичлар тушунтириши.\n5. Риск Менежмент - хавфсиз лот ҳисоблагич.\n6. Backtest - стратегияни синаш.",
        'dict_prompt': "Молиявий луғат режими. Илтимос, тушунтириш керак бўлган кўрсаткич номини ёзинг (масалан: P/E, EPS). Акция номини ёзманг!",
        'risk_prompt': "Риск менеджмент. Илтимос, умумий балансингизни ва таваккал қилмоқчи бўлган фоизни киритинг (масалан: 100 2).",
        'ai_help': "AI Ёрдамчига хуш келибсиз! Портфелингиз ёки молиявий саволларингизни ёзинг."
    },
    'RU': {
        'welcome': "Добро пожаловать! Пожалуйста, выберите язык:",
        'guide': "ИНСТРУКЦИЯ ПО БОТУ:\n1. Глубокий Анализ - фундаментальный и технический анализ акции.\n2. AI Signal - автоматические сигналы по стратегии.\n3. График Сканнер - анализ отправленного графика.\n4. Финансовый Словарь - объяснение показателей.\n5. Риск Менеджмент - расчет безопасного лота.\n6. Backtest - проверка стратегии.",
        'dict_prompt': "Режим финансового словаря. Введите название показателя для объяснения (например: P/E, EPS). Не пишите тикер акции!",
        'risk_prompt': "Риск менеджмент. Введите ваш общий баланс и процент риска (например: 100 2).",
        'ai_help': "Добро пожаловать в AI Помощник! Задайте вопрос по вашему портфелю."
    }
}

def get_keyboard(lang: str, mode: str = 'main'):
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
    if mode == 'lang':
        markup.row("O‘zbekcha (Lotin)", "Ўзбекча (Кирилл)", "Русский")
        return markup
    
    btn_names = {
        'UZ_LAT': ["🔎 Chuqur Tahlil", "📡 AI Signal", "📊 Grafik Skaner", "📖 Moliyaviy Lug‘at", 
                   "🛡️ Risk Menejment", "🧪 Backtest", "🤖 AI Yordam", "ℹ️ Bot Yo‘riqnomasi"],
        'UZ_CYR': ["🔎 Чуқур Таҳлил", "📡 AI Signal", "📊 График Сканер", "📖 Молиявий Луғат", 
                   "🛡️ Риск Менежмент", "🧪 Backtest", "🤖 AI Ёрдам", "ℹ️ Бот Йўриқномаси"],
        'RU': ["🔎 Глубокий Анализ", "📡 AI Signal", "📊 График Сканнер", "📖 Финансовый Словарь", 
               "🛡️ Риск Менеджмент", "🧪 Backtest", "🤖 AI Помощник", "ℹ️ Инструкция"]
    }
    b = btn_names.get(lang, btn_names['UZ_LAT'])
    markup.row(b[0], b[1])
    markup.row(b[2], b[3])
    markup.row(b[4], b[5])
    markup.row(b[6], b[7])
    return markup

@bot.message_handler(commands=['start'])
def start(message: types.Message):
    msg = message.text.strip().lower()
    if msg in ['/start', 'tilni o‘zgartirish', 'изменить язык', 'сменить язык']:
        msg_text = "Tilni tanlang / Тилни танланг / Выберите язык:"
        bot.send_message(message.chat.id, msg_text, reply_markup=get_keyboard('', 'lang'))

@bot.message_handler(func=lambda m: m.text in ["O‘zbekcha (Lotin)", "Ўзбекча (Кирилл)", "Русский"])
def set_lang(message: types.Message):
    lang_map = {"O‘zbekcha (Lotin)": 'UZ_LAT', "Ўзбекча (Кирилл)": 'UZ_CYR', "Русский": 'RU'}
    lang = lang_map.get(message.text, 'UZ_LAT')
    USER_LANGUAGES[message.chat.id] = lang
    bot.send_message(message.chat.id, GUIDES[lang]['welcome'], reply_markup=get_keyboard(lang))

@bot.message_handler(func=lambda m: USER_LANGUAGES.get(m.chat.id) is None)
def force_lang(message: types.Message):
    start(message)

# Asosiy Router
@bot.message_handler(func=lambda m: True)
def router(message: types.Message):
    chat_id = message.chat.id
    lang = USER_LANGUAGES.get(chat_id, 'UZ_LAT')
    text = message.text.strip()
    
    # Til tugmalari tekshiruvi
    if text in ["O‘zbekcha (Lotin)", "Ўзбекча (Кирилл)", "Русский"]:
        return

    first_btn = get_keyboard(lang).keyboard[0][0].text
    if first_btn in text:
        # Bu yerda tegishli rejimni faollashtirish logikasi bo'ladi
        bot.send_message(chat_id, f"Rejim faollashtirildi: {text}")
        return

    # Keshdagi statik modullar
    if "Yo‘riqnoma" in text or "Инструкция" in text:
        bot.send_message(chat_id, GUIDES[lang]['guide'], reply_markup=get_keyboard(lang))
        return
    
    if "Lug‘at" in text or "Луғат" in text or "Словарь" in text:
        bot.send_message(chat_id, GUIDES[lang]['dict_prompt'], reply_markup=get_keyboard(lang))
        return

    if "Menejment" in text:
        bot.send_message(chat_id, GUIDES[lang]['risk_prompt'], reply_markup=get_keyboard(lang))
        return

    if "Yordam" in text or "Помощник" in text:
        bot.send_message(chat_id, GUIDES[lang]['ai_help'], reply_markup=get_keyboard(lang))
        return

    # Qolgan dinamik so'rovlar uchun shartli javob
    bot.send_message(chat_id, "So'rov qabul qilindi, tahlil qilinmoqda...", reply_markup=get_keyboard(lang))

# Avtomatlashtirilganertalabki dayjest funksiyasi
def send_morning_digest():
    prompt = "Siz professional bozor tahlilchisiz. Bugungi kun uchun qisqacha bozor dayjestini tayyorlang: asosiy makroiqtisodiy yangiliklar, sektorlar holati, VIX va Greed Index tahlili, hamda umumiy ogohlantirish."
    try:
        response = client.models.generate_content(model='gemini-2.8-flash', contents=prompt)
        digest_text = response.text
        if CHANNEL_ID != "@your_channel":
            bot.send_message(CHANNEL_ID, f"🌅 **Ertalabki Bozor Dayjesti**\n\n{digest_text}")
        logging.info("Dayjest muvaffaqiyatli yuborildi.")
    except Exception as e:
        logging.error(f"Dayjest yuborishda xatolik: {e}")

# Scheduler ishga tushirish
def run_scheduler():
    schedule.every().day.at("09:00").do(send_morning_digest)
    while True:
        schedule.run_pending()
        time.sleep(60)

if __name__ == '__main__':
    threading.Thread(target=run_scheduler, daemon=True).start()
    bot.infinity_polling()

