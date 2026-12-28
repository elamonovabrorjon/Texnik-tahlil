import hashlib
import json
import os
import requests

BOT_TOKEN = os.environ["BOT_TOKEN"]
CHANNEL_ID = os.environ["CHANNEL_ID"]
STATE_FILE = "sent_hashes.json"


def load_seen() -> set[str]:
    if not os.path.exists(STATE_FILE):
        return set()
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return set(json.load(f))
    except Exception:
        return set()


def save_seen(seen: set[str]) -> None:
    trimmed = list(seen)[-500:]
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(trimmed, f)


def make_fingerprint(category: str, key: str) -> str:
    raw = f"{category}:{key}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def send_telegram(text: str) -> None:
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    resp = requests.post(
        url,
        json={
            "chat_id": CHANNEL_ID,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
        timeout=20,
    )
    resp.raise_for_status()


def publish_important_alerts(alerts: list[dict]) -> int:
    seen = load_seen()
    sent_count = 0

    for item in alerts:
        if not item.get("important"):
            continue

        fp = make_fingerprint(item["category"], item["key"])
        if fp in seen:
            continue

        try:
            send_telegram(item["text"])
            seen.add(fp)
            sent_count += 1
        except Exception as e:
            print(f"Xatolik yuz berdi: {e}")

    if sent_count:
        save_seen(seen)
    return sent_count


# Sinov uchun yoki real ma'lumotlar bilan ishlatish qismi
if __name__ == "__main__":
    # Bu yerga tekshiriladigan xabarlar ro'yxati keladi
    sample_alerts = [
        {
            "category": "market",
            "key": "2026-12-28-sp500",
            "important": True,
            "text": "<b>🚨 Bozor xabari:</b> S&P 500 indeksi keskin o'zgarish ko'rsatmoqda.",
        }
    ]
    count = publish_important_alerts(sample_alerts)
    print(f"Yuborildi: {count} ta yangi xabar.")
