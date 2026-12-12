"""
customs.gov.az xəbərlərini yoxlayır və Naxçıvanla bağlı yeni xəbər
çıxanda Telegram vasitəsilə bildiriş göndərir.

Lazım olan gizli dəyərlər (GitHub > Settings > Secrets):
  TELEGRAM_TOKEN   - @BotFather-in verdiyi token
  TELEGRAM_CHAT_ID - @userinfobot-un göstərdiyi rəqəm
"""

import html
import json
import os
import re
import sys
import time

import requests
from bs4 import BeautifulSoup

BASE = "https://customs.gov.az"
LIST_URL = BASE + "/az/faydali/xeberler"
ARTICLE_URL = BASE + "/az/faydali/xeberler/{id}"
STATE_FILE = "state.json"

# Axtarılan sözlər (hərflər sadələşdirilmiş yazılır: ç->c, ş->s, ı->i, ə->e ...).
# İstəsəniz siyahıya söz əlavə edə və ya silə bilərsiniz.
KEYWORDS = [
    "naxcivan",   # Naxçıvan, NAXÇIVAN, Naxcivan
    "sahtaxti",   # Şahtaxtı gömrük-buraxılış məntəqəsi
    "sederek",    # Sədərək
    "culfa",      # Culfa
    "ordubad",    # Ordubad
    "serur",      # Şərur
    "sahbuz",     # Şahbuz
    "kengerli",   # Kəngərli
]

HEADERS = {"User-Agent": "Mozilla/5.0 (naxcivan-xeber-bildirisi)"}

TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

_TRANS = str.maketrans({
    "ç": "c", "Ç": "c", "ş": "s", "Ş": "s", "ı": "i", "I": "i", "İ": "i",
    "ə": "e", "Ə": "e", "ğ": "g", "Ğ": "g", "ö": "o", "Ö": "o", "ü": "u", "Ü": "u",
})


def normalize(text: str) -> str:
    return text.translate(_TRANS).lower()


def get(url: str) -> requests.Response:
    last_err = None
    for attempt in range(3):
        try:
            r = requests.get(url, headers=HEADERS, timeout=30)
            if r.status_code == 404:
                return r
            r.raise_for_status()
            return r
        except requests.RequestException as e:
            last_err = e
            time.sleep(5 * (attempt + 1))
    raise last_err


def latest_ids() -> list[int]:
    """Xəbərlər siyahısındakı bütün xəbər nömrələrini qaytarır."""
    page = get(LIST_URL).text
    ids = {int(x) for x in re.findall(r"/xeberler/(\d+)", page)}
    if not ids:
        raise RuntimeError("Xəbərlər siyahısında heç bir xəbər tapılmadı - sayt dəyişmiş ola bilər.")
    return sorted(ids)


def read_article(news_id: int):
    """(başlıq, mətn) qaytarır; xəbər yoxdursa None."""
    r = get(ARTICLE_URL.format(id=news_id))
    if r.status_code == 404:
        return None
    soup = BeautifulSoup(r.text, "html.parser")

    h1 = soup.find("h1")
    title = h1.get_text(" ", strip=True) if h1 else f"Xəbər #{news_id}"

    # Menyu, başlıq/alt hissə və linklər çıxarılır ki, saytın menyusundakı
    # "Naxçıvan Baş Gömrük İdarəsi" kimi yazılar səhv siqnal verməsin.
    for tag in soup(["script", "style", "noscript", "nav", "header", "footer", "a", "form"]):
        tag.decompose()
    body = soup.get_text(" ", strip=True)
    return title, body


def is_naxcivan(title: str, body: str) -> bool:
    text = normalize(title + " " + body)
    return any(k in text for k in KEYWORDS)


def send_telegram(message: str) -> None:
    if not TOKEN or not CHAT_ID:
        raise RuntimeError("TELEGRAM_TOKEN və ya TELEGRAM_CHAT_ID təyin edilməyib.")
    r = requests.post(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        data={"chat_id": CHAT_ID, "text": message, "parse_mode": "HTML",
              "disable_web_page_preview": "false"},
        timeout=30,
    )
    if not r.ok:
        raise RuntimeError(f"Telegram xətası: {r.status_code} {r.text}")


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def save_state(state) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
        f.write("\n")


def main() -> int:
    ids = latest_ids()
    newest = ids[-1]
    state = load_state()

    # İlk işə salınma: köhnə xəbərləri göndərmirik, sadəcə yadda saxlayırıq.
    if state is None:
        save_state({"last_id": newest})
        send_telegram(
            "✅ Bot işə düşdü.\n"
            "customs.gov.az saytında Naxçıvanla bağlı yeni xəbər çıxanda sizə yazacağam."
        )
        print(f"İlk işə salınma. Son xəbər: {newest}")
        return 0

    last_id = int(state["last_id"])
    new_ids = [i for i in ids if i > last_id]
    if not new_ids:
        print("Yeni xəbər yoxdur.")
        return 0

    for news_id in new_ids:
        article = read_article(news_id)
        if article is None:
            print(f"{news_id}: tapılmadı, keçilir.")
        else:
            title, body = article
            if is_naxcivan(title, body):
                url = ARTICLE_URL.format(id=news_id)
                send_telegram(f"📰 <b>{html.escape(title)}</b>\n{url}")
                print(f"{news_id}: GÖNDƏRİLDİ - {title}")
            else:
                print(f"{news_id}: Naxçıvanla bağlı deyil - {title}")
        # Hər xəbərdən sonra yadda saxlanılır ki, xəta olsa təkrar göndərilməsin.
        save_state({"last_id": news_id})

    return 0


if __name__ == "__main__":
    sys.exit(main())
