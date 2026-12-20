import os
import logging
import asyncio
import yfinance as yf
from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup
from telegram.ext import (
    ApplicationBuilder, CommandHandler, MessageHandler,
    CallbackQueryHandler, ContextTypes, filters
)
from google import genai

# 1. Muhit o'zgaruvchilari va Loglash
load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()

# Faqat sizning Telegram ID'ingiz (vergul bilan ajratib bir nechta qo'yish mumkin)
ADMIN_IDS = {
    int(uid.strip())
    for uid in os.getenv("ADMIN_IDS", "").split(",")
    if uid.strip().isdigit()
}

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# Gemini AI mijozini xavfsiz ulash
ai_client = None
if GEMINI_API_KEY:
    try:
        ai_client = genai.Client(api_key=GEMINI_API_KEY)
    except Exception as e:
        logger.error(f"Gemini AI init xatosi: {e}")

def is_admin(update: Update) -> bool:
    user = update.effective_user
    return bool(user and user.id in ADMIN_IDS)

# 2. Ikki tilli lug'at (Faqat O'zbekcha Lotin va Kirill)
TEXTS = {
    "uz_lat": {
        "welcome": "Assalomu alaykum! Global moliya tahlili botiga xush kelibsiz. Bo'limni tanlang:",
        "btn_portfolio": "Investorlar portfeli",
        "btn_congress": "Kongress savdolari",
        "btn_market": "Bozor xulosasi",
        "btn_lang": "Til / Тил (Lotin/Kirill)",
        # Faqat Admin (VIP) tugmalari
        "btn_competition": "🛡 Raqobat tahlili",
        "btn_congress_members": "🏛 Kongress ishtirokchilari",
        "btn_vip_portfolios": "💼 Investorlar portfeli (VIP)",
        "btn_vip_mode": "🎓 VIP Ustoz rejimi",
        "lang_changed": "Til O'zbek (Lotin) yozuviga o'zgartirildi.",
        "ask_investor": "Tahlil qilmoqchi bo'lgan investor yoki fond nomini yozing (masalan: BlackRock, Vanguard, Bill Nygren):",
        "ask_competition": "Raqobat tahlili uchun kompaniya yoki sektorni yozing (masalan: NVDA vs AMD, XLK):",
        "analyzing": "⏳ Ma'lumotlar tahlil qilinmoqda, iltimos kuting...",
        "loading": "⏳ Yuklanmoqda...",
        "error_fetch": "Ma'lumot olishda xatolik yuz berdi. Iltimos, qaytadan urinib ko'ring.",
        "no_ai": "GEMINI_API_KEY sozlanmagan. AI tahlili ishlamayapti.",
        "vip_on": "VIP Ustoz rejimi yoqildi. Endi chuqur tahlil va mentorlik formatida javob beriladi.",
        "vip_off": "VIP Ustoz rejimi o'chirildi.",
        "admin_only": "Bu bo'lim faqat administrator uchun."
    },
    "uz_cyr": {
        "welcome": "Ассалому алайкум! Global молия таҳлили ботига хуш келибсиз. Бўлимни танланг:",
        "btn_portfolio": "Инвесторлар портфели",
        "btn_congress": "Конгресс савдолари",
        "btn_market": "Бозор хулосаси",
        "btn_lang": "Til / Тил (Lotin/Kirill)",
        # Faqat Admin (VIP) tugmalari
        "btn_competition": "🛡 Рақобат таҳлили",
        "btn_congress_members": "🏛 Конгресс иштирокчилари",
        "btn_vip_portfolios": "💼 Инвесторлар портфели (VIP)",
        "btn_vip_mode": "🎓 VIP Устоз режими",
        "lang_changed": "Тил Ўзбек (Кирилл) ёзувига ўзгартирилди.",
        "ask_investor": "Таҳлил қилмоқчи бўлган инвестор ёки фонд номини ёзинг (масалан: BlackRock, Vanguard, Bill Nygren):",
        "ask_competition": "Рақобат таҳлили учун компания ёки секторни ёзинг (масалан: NVDA vs AMD, XLK):",
        "analyzing": "⏳ Маълумотлар таҳлил қилинмоқда, илтимос кутинг...",
        "loading": "⏳ Юкланмоқда...",
        "error_fetch": "Маълумот олишда хатолик юз берди. Илтимос, қайтадан уриниб кўринг.",
        "no_ai": "GEMINI_API_KEY созланмаган. AI таҳлили ишламаяпти.",
        "vip_on": "VIP Устоз режими ёқилди. Энди чуқур таҳлил ва менторлик форматида жавоб берилади.",
        "vip_off": "VIP Устоз режими ўчирилди.",
        "admin_only": "Бу бўлим фақат администратор учун."
    }
}

def get_lang(context: ContextTypes.DEFAULT_TYPE) -> str:
    return context.user_data.get("lang", "uz_lat")

def t(context: ContextTypes.DEFAULT_TYPE, key: str) -> str:
    lang = get_lang(context)
    return TEXTS.get(lang, TEXTS["uz_lat"]).get(key, key)

def main_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> ReplyKeyboardMarkup:
    keyboard = [
        [t(context, "btn_portfolio"), t(context, "btn_congress")],
        [t(context, "btn_market"), t(context, "btn_lang")],
    ]
    # Faqat ADMIN_IDS ichidagi foydalanuvchiga ko'rinadigan 4 ta qo'shimcha tugma
    if is_admin(update):
        vip_label = t(context, "btn_vip_mode")
        if context.user_data.get("vip_mode"):
            vip_label = f"✅ {vip_label}"
        keyboard.append([t(context, "btn_competition"), t(context, "btn_congress_members")])
        keyboard.append([t(context, "btn_vip_portfolios"), vip_label])

    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

# 3. Investorlar bazasi (Eng katta AUM dan pastga qarab saralangan)
INVESTORS_DB = [
    {"rank": 1, "name": "BlackRock", "aum_b": 11500.0, "style": "Index / Institutional"},
    {"rank": 2, "name": "Vanguard Group", "aum_b": 10100.0, "style": "Passive / ETF"},
    {"rank": 3, "name": "Fidelity (FMR LLC)", "aum_b": 5800.0, "style": "Active / Growth"},
    {"rank": 4, "name": "State Street", "aum_b": 4700.0, "style": "ETF / Institutional"},
    {"rank": 5, "name": "Capital Group", "aum_b": 2700.0, "style": "Long-term Active"},
    {"rank": 6, "name": "Berkshire Hathaway", "aum_b": 1100.0, "style": "Value / Conglomerate"},
    {"rank": 7, "name": "J.P. Morgan Asset Mgmt", "aum_b": 3600.0, "style": "Multi-Asset"},
    {"rank": 8, "name": "PIMCO", "aum_b": 1950.0, "style": "Fixed Income / Macro"},
    {"rank": 9, "name": "Morgan Stanley IM", "aum_b": 1600.0, "style": "Global Equity"},
    {"rank": 10, "name": "Goldman Sachs AM", "aum_b": 2900.0, "style": "Institutional"},
    {"rank": 11, "name": "T. Rowe Price", "aum_b": 1550.0, "style": "Growth / Quality"},
    {"rank": 12, "name": "Wellington Mgmt", "aum_b": 1200.0, "style": "Sub-advisory"},
    {"rank": 13, "name": "Amundi", "aum_b": 2200.0, "style": "European Index"},
    {"rank": 14, "name": "UBS Asset Mgmt", "aum_b": 1700.0, "style": "Global Wealth"},
    {"rank": 15, "name": "Invesco", "aum_b": 1750.0, "style": "Factor / ETF"},
    {"rank": 16, "name": "Franklin Templeton", "aum_b": 1650.0, "style": "Global Value"},
    {"rank": 17, "name": "Northern Trust", "aum_b": 1450.0, "style": "Institutional"},
    {"rank": 18, "name": "Dimensional (DFA)", "aum_b": 750.0, "style": "Factor Investing"},
    {"rank": 19, "name": "Oakmark (Bill Nygren)", "aum_b": 120.0, "style": "Contrarian Value"},
    {"rank": 20, "name": "Sanders Capital", "aum_b": 65.0, "style": "Deep Value"},
]
INVESTORS_SORTED = sorted(INVESTORS_DB, key=lambda x: x["aum_b"], reverse=True)

def build_investors_page(page: int = 1, per_page: int = 10, lang: str = "uz_lat"):
    total = len(INVESTORS_SORTED)
    total_pages = max(1, (total + per_page - 1) // per_page)
    page = max(1, min(page, total_pages))

    start = (page - 1) * per_page
    end = min(start + per_page, total)
    is_lat = (lang == "uz_lat")

    title = "💼 Investorlar portfeli (AUM bo'yicha)" if is_lat else "💼 Инвесторлар портфели (AUM бўйича)"
    lines = [f"<b>{title} ({start + 1}–{end} / {total})</b>\n"]

    for idx, inv in enumerate(INVESTORS_SORTED[start:end], start=start + 1):
        aum_str = f"${inv['aum_b']/1000:.2f}T" if inv["aum_b"] >= 1000 else f"${inv['aum_b']:.0f}B"
        lines.append(f"{idx}. <b>{inv['name']}</b> — {aum_str} | <i>{inv['style']}</i>")

    nav = []
    if page > 1:
        nav.append(InlineKeyboardButton("⬅️ Oldingi" if is_lat else "⬅️ Олдинги", callback_data=f"inv:{page - 1}"))
    if page < total_pages:
        nav.append(InlineKeyboardButton("Keyingi ➡️" if is_lat else "Кейинги ➡️", callback_data=f"inv:{page + 1}"))

    markup = InlineKeyboardMarkup([nav]) if nav else None
    return "\n".join(lines), markup

# 4. Kongress savdolari va ishtirokchilari (Sahifalash bilan)
CONGRESS_TRADES_DB = [
    {
        "id": i,
        "politician": f"Kongressmen #{i}",
        "chamber": "Senate" if i % 2 == 0 else "House",
        "ticker": "NVDA" if i % 2 == 0 else ("AAPL" if i % 3 == 0 else "MSFT"),
        "transaction": "Buy" if i % 3 != 0 else "Sell",
        "amount": f"${15*i}k - ${50*i}k",
        "date": f"2026-12-{max(1, i%28):02d}",
    }
    for i in range(1, 35)
]

def build_congress_interface(page: int = 1, per_page: int = 10, lang: str = "uz_lat"):
    total = len(CONGRESS_TRADES_DB)
    total_pages = max(1, (total + per_page - 1) // per_page)
    page = max(1, min(page, total_pages))

    start = (page - 1) * per_page
    end = min(start + per_page, total)
    is_lat = (lang == "uz_lat")

    title = "📊 Kongress Savdolari" if is_lat else "📊 Конгресс Савдолари"
    lines = [f"<b>{title} ({start + 1}–{end} / {total}):</b>\n"]

    for item in CONGRESS_TRADES_DB[start:end]:
        tx = ("Harid (Buy)" if is_lat else "Харид (Buy)") if item["transaction"] == "Buy" else ("Sotish (Sell)" if is_lat else "Сотиш (Sell)")
        lines.append(
            f"<b>{item['id']}. {item['politician']}</b> — <code>{item['ticker']}</code> | {tx} | {item['amount']} ({item['date']})"
        )

    buttons = []
    if page > 1:
        buttons.append(InlineKeyboardButton("⬅️ Oldingi" if is_lat else "⬅️ Олдинги", callback_data=f"cong:{page - 1}"))
    if page < total_pages:
        buttons.append(InlineKeyboardButton("Keyingi ➡️" if is_lat else "Кейинги ➡️", callback_data=f"cong:{page + 1}"))

    markup = InlineKeyboardMarkup([buttons]) if buttons else None
    return "\n".join(lines), markup

def build_congress_members(lang: str = "uz_lat") -> str:
    is_lat = (lang == "uz_lat")
    title = "🏛 Kongress ishtirokchilari (faol ro'yxat)" if is_lat else "🏛 Конгресс иштирокчилари (фаол рўйхат)"
    grouped = {}
    for row in CONGRESS_TRADES_DB:
        p = row["politician"]
        grouped.setdefault(p, {"chamber": row["chamber"], "count": 0, "tickers": set()})
        grouped[p]["count"] += 1
        grouped[p]["tickers"].add(row["ticker"])

    lines = [f"<b>{title}</b>\n"]
    for idx, (name, info) in enumerate(list(grouped.items())[:15], start=1):
        tickers_str = ", ".join(sorted(info["tickers"]))
        lines.append(f"{idx}. <b>{name}</b> ({info['chamber']}) — {info['count']} ta bitim | <code>{tickers_str}</code>")
    return "\n".join(lines)

# 5. Gemini AI tahlili
async def get_ai_analysis(prompt_text: str, context: ContextTypes.DEFAULT_TYPE) -> str:
    if not ai_client:
        return t(context, "no_ai")
    vip_prefix = (
        "Sen VIP Ustoz/Mentor rejimidasan: tahlilni chuqur, raqamli va amaliy xulosalar bilan ber. "
        if context.user_data.get("vip_mode") else ""
    )
    try:
        response = await asyncio.to_thread(
            ai_client.models.generate_content,
            model="gemini-2.5-flash",
            contents=vip_prefix + prompt_text
        )
        return response.text if response.text else t(context, "error_fetch")
    except Exception as e:
        logger.error(f"Gemini API xatosi: {e}")
        return t(context, "error_fetch")

# 6. Bozor xulosasi (yfinance)
def get_market_summary_sync() -> str:
    tickers_map = {
        "S&P 500": "^GSPC",
        "Nasdaq Composite": "^IXIC",
        "Dow Jones": "^DJI",
        "VIX Index": "^VIX",
        "Gold Futures": "GC=F",
        "Bitcoin": "BTC-USD"
    }
    lines = ["<b>📈 Bozor Xulosasi (Real vaqt rejimi):</b>\n"]
    for name, sym in tickers_map.items():
        try:
            hist = yf.Ticker(sym).history(period="5d")
            if len(hist) >= 2:
                curr = hist["Close"].iloc[-1]
                prev = hist["Close"].iloc[-2]
                pct = ((curr - prev) / prev) * 100
                emoji = "🟢" if pct >= 0 else "🔴"
                lines.append(f"{emoji} <b>{name}:</b> {curr:,.2f} ({pct:+.2f}%)")
            elif len(hist) == 1:
                lines.append(f"• <b>{name}:</b> {hist['Close'].iloc[-1]:,.2f}")
            else:
                lines.append(f"• <b>{name}:</b> Ma'lumot yetarli emas")
        except Exception as e:
            logger.warning(f"{sym} yfinance xatosi: {e}")
            lines.append(f"• <b>{name}:</b> Ulanishda xatolik")
    return "\n".join(lines)

# 7. Handlerlar
async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["lang"] = context.user_data.get("lang", "uz_lat")
    await update.message.reply_text(
        t(context, "welcome"),
        reply_markup=main_menu(update, context),
        parse_mode="HTML"
    )

async def handle_message_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (update.message.text or "").strip()
    current_lang = get_lang(context)
    lang_label = "O'zbek (Lotin)" if current_lang == "uz_lat" else "O'zbek (Kirill)"

    # Tilni almashtirish
    if text in [TEXTS["uz_lat"]["btn_lang"], TEXTS["uz_cyr"]["btn_lang"]]:
        new_lang = "uz_cyr" if current_lang == "uz_lat" else "uz_lat"
        context.user_data["lang"] = new_lang
        await update.message.reply_text(
            t(context, "lang_changed"),
            reply_markup=main_menu(update, context),
            parse_mode="HTML"
        )
        return

    # Bozor xulosasi
    if text in [TEXTS["uz_lat"]["btn_market"], TEXTS["uz_cyr"]["btn_market"]]:
        wait_msg = await update.message.reply_text(t(context, "loading"))
        try:
            market_data = await asyncio.to_thread(get_market_summary_sync)
            await wait_msg.edit_text(market_data, parse_mode="HTML")
        except Exception as e:
            logger.error(f"Bozor xulosasi xatosi: {e}")
            await wait_msg.edit_text(t(context, "error_fetch"))
        return

    # Investorlar portfeli (umumiy sahifalangan ro'yxat: 1-10, 11-20...)
    if text in [TEXTS["uz_lat"]["btn_portfolio"], TEXTS["uz_cyr"]["btn_portfolio"]]:
        msg, markup = build_investors_page(page=1, lang=current_lang)
        await update.message.reply_text(msg, reply_markup=markup, parse_mode="HTML")
        return

    # Kongress savdolari
    if text in [TEXTS["uz_lat"]["btn_congress"], TEXTS["uz_cyr"]["btn_congress"]]:
        msg, markup = build_congress_interface(page=1, lang=current_lang)
        await update.message.reply_text(msg, reply_markup=markup, parse_mode="HTML")
        return

    # --- FAQAT ADMIN (VIP) TUGMALARI ---
    vip_btn_lat = TEXTS["uz_lat"]["btn_vip_mode"]
    vip_btn_cyr = TEXTS["uz_cyr"]["btn_vip_mode"]
    if text in [vip_btn_lat, vip_btn_cyr, f"✅ {vip_btn_lat}", f"✅ {vip_btn_cyr}"]:
        if not is_admin(update):
            await update.message.reply_text(t(context, "admin_only"))
            return
        context.user_data["vip_mode"] = not context.user_data.get("vip_mode", False)
        msg = t(context, "vip_on") if context.user_data["vip_mode"] else t(context, "vip_off")
        await update.message.reply_text(msg, reply_markup=main_menu(update, context))
        return

    if text in [TEXTS["uz_lat"]["btn_congress_members"], TEXTS["uz_cyr"]["btn_congress_members"]]:
        if not is_admin(update):
            await update.message.reply_text(t(context, "admin_only"))
            return
        await update.message.reply_text(build_congress_members(current_lang), parse_mode="HTML")
        return

    if text in [TEXTS["uz_lat"]["btn_vip_portfolios"], TEXTS["uz_cyr"]["btn_vip_portfolios"]]:
        if not is_admin(update):
            await update.message.reply_text(t(context, "admin_only"))
            return
        context.user_data["awaiting_investor"] = True
        await update.message.reply_text(t(context, "ask_investor"))
        return

    if text in [TEXTS["uz_lat"]["btn_competition"], TEXTS["uz_cyr"]["btn_competition"]]:
        if not is_admin(update):
            await update.message.reply_text(t(context, "admin_only"))
            return
        context.user_data["awaiting_competition"] = True
        await update.message.reply_text(t(context, "ask_competition"))
        return

    # Input kutish holatlari
    if context.user_data.get("awaiting_investor"):
        context.user_data["awaiting_investor"] = False
        wait_msg = await update.message.reply_text(t(context, "analyzing"))
        prompt = (
            f"'{text}' fondi yoki investori bo'yicha 13F portfel, eng yirik pozitsiyalar va strategiyani "
            f"qisqa, aniq va faqat {lang_label} yozuvida tahlil qilib ber."
        )
        ans = await get_ai_analysis(prompt, context)
        await wait_msg.edit_text(ans)
        return

    if context.user_data.get("awaiting_competition"):
        context.user_data["awaiting_competition"] = False
        wait_msg = await update.message.reply_text(t(context, "analyzing"))
        prompt = (
            f"'{text}' bo'yicha raqobat tahlili (bozor ulushi, marjalar, ustunliklar va risklar) "
            f"qilib ber. Javob faqat {lang_label} yozuvida bo'lsin."
        )
        ans = await get_ai_analysis(prompt, context)
        await wait_msg.edit_text(ans)
        return

    await update.message.reply_text(t(context, "welcome"), reply_markup=main_menu(update, context))

async def handle_callback_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data or ""
    lang = get_lang(context)

    try:
        if data.startswith("cong:"):
            page = int(data.split(":")[1])
            msg, markup = build_congress_interface(page=page, lang=lang)
            await query.edit_message_text(msg, reply_markup=markup, parse_mode="HTML")
        elif data.startswith("inv:"):
            page = int(data.split(":")[1])
            msg, markup = build_investors_page(page=page, lang=lang)
            await query.edit_message_text(msg, reply_markup=markup, parse_mode="HTML")
    except Exception as e:
        logger.error(f"Callback xatosi: {e}")
        await query.edit_message_text(t(context, "error_fetch"))

async def global_error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.error("Global xatolik:", exc_info=context.error)

def main():
    if not BOT_TOKEN:
        raise ValueError("BOT_TOKEN topilmadi! .env faylini tekshiring.")
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message_router))
    app.add_handler(CallbackQueryHandler(handle_callback_router))
    app.add_error_handler(global_error_handler)
    logger.info("Bot ishga tushdi...")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
