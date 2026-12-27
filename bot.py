import asyncio
import logging
import os
from typing import Any

import aiohttp
from dotenv import load_dotenv
from telegram import Bot

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
logger = logging.getLogger("auto_poster")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()
FEED_URL = os.getenv("FEED_URL", "").strip()  # JSON ko'rinishidagi manba URL
AUTO_POST_ENABLED = os.getenv("AUTO_POST_ENABLED", "false").strip().lower() == "true"
POLL_INTERVAL = int(os.getenv("POLL_INTERVAL", "30"))  # Soat kutmasdan tekshirish oralig'i (sekund)


async def fetch_items(session: aiohttp.ClientSession, url: str) -> list[dict[str, Any]]:
    async with session.get(url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
        resp.raise_for_status()
        data = await resp.json()
        if isinstance(data, list):
            return data
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            return data["items"]
        return []


def format_message(item: dict[str, Any]) -> str:
    title = item.get("title") or item.get("symbol") or "Yangi xabar"
    body = item.get("text") or item.get("summary") or ""
    link = item.get("url") or ""
    parts = [f"<b>{title}</b>"]
    if body:
        parts.append(body)
    if link:
        parts.append(f'<a href="{link}">Batafsil</a>')
    return "\n\n".join(parts)


async def run_poster() -> None:
    if not BOT_TOKEN or not CHANNEL_ID:
        raise RuntimeError("BOT_TOKEN va CHANNEL_ID environment o'zgaruvchilarini kiriting.")

    bot = Bot(token=BOT_TOKEN)
    seen_ids: set[str] = set()
    first_run = True

    logger.info("AUTO_POST_ENABLED=%s | POLL_INTERVAL=%ss", AUTO_POST_ENABLED, POLL_INTERVAL)

    async with aiohttp.ClientSession() as session:
        while True:
            try:
                if AUTO_POST_ENABLED and FEED_URL:
                    items = await fetch_items(session, FEED_URL)

                    # Birinchi ishga tushishda eski oqimni kanalga to'kmaslik uchun belgilab olish
                    if first_run:
                        for item in items:
                            item_id = str(item.get("id") or item.get("hash") or item.get("title") or "")
                            if item_id:
                                seen_ids.add(item_id)
                        first_run = False
                        logger.info("Boshlang'ich holat yuklandi: %d ta yozuv", len(seen_ids))
                    else:
                        for item in items:
                            item_id = str(item.get("id") or item.get("hash") or item.get("title") or "")
                            if not item_id or item_id in seen_ids:
                                continue
                            seen_ids.add(item_id)
                            msg = format_message(item)
                            await bot.send_message(
                                chat_id=CHANNEL_ID,
                                text=msg,
                                parse_mode="HTML",
                                disable_web_page_preview=True,
                            )
                            logger.info("Yangi xabar yuborildi: %s", item_id)
                elif not AUTO_POST_ENABLED:
                    logger.debug("AUTO_POST_ENABLED=false, kutilmoqda...")
            except Exception as exc:
                logger.error("Tekshirish/yuborishda xatolik: %s", exc)

            await asyncio.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    asyncio.run(run_poster())
