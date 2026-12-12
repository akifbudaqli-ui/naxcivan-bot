"""
customs.gov.az xəbərlərini yoxlayır və Naxçıvanla bağlı yeni xəbər
çıxanda Telegram vasitəsilə bildiriş göndərir.

Lazım olan gizli dəyərlər (GitHub > Settings > Secrets):
  TELEGRAM_TOKEN   - @BotFather-in verdiyi token
  TELEGRAM_CHAT_ID - @userinfobot-un göstərdiyi rəqəm
"""

import datetime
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

# Axtarılan ifadələr. Böyük/kiçik hərf fərq etmir
# (Naxçıvan, NAXÇIVAN, naxçıvan - hamısı tapılır).
KEYWORDS = [
    "Naxçıvan",
    "Naxçıvan Baş Gömrük İdarəsi",
]

# Bundan köhnə xəbərlər göndərilmir (saytın "ən çox baxılanlar"
# bölməsindəki köhnə xəbərlər səhvən gəlməsin deyə).
MAX_AGE_DAYS = 3
SEEN_LIMIT = 500

HEADERS = {"User-Agent": "Mozilla/5.0 (naxcivan-xeber-bildirisi)"}

TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

_TRANS = str.maketrans({
    "ç": "c", "Ç": "c", "ş": "s", "Ş": "s", "ı": "i", "I": "i", "İ": "i",
    "ə": "e", "Ə": "e", "ğ": "g", "Ğ": "g", "ö": "o", "Ö": "o", "ü": "u", "Ü": "u",
})

AYLAR = {"yanvar": 1, "fevral": 2, "mart": 3, "aprel": 4, "may": 5, "iyun": 6,
         "iyul": 7, "avqust": 8, "sentyabr": 9, "oktyabr": 10, "noyabr": 11, "dekabr": 12}
DATE_RE = re.compile(r"(\d{1,2})\s+(\w+)\s+(\d{4})")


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


def listed_ids() -> list[int]:
    """Xəbərlər səhifəsindəki bütün xəbər nömrələrini qaytarır."""
    page = get(LIST_URL).text
    ids = {int(x) for x in re.findall(r"/xeberler/(\d+)", page)}
    if not ids:
        raise RuntimeError("Xəbərlər səhifəsində heç bir xəbər tapılmadı - sayt dəyişmiş ola bilər.")
    return sorted(ids)


def article_date(text: str):
    """Mətndəki ilk tarixi (məs. "12 Dekabr 2026") qaytarır, tapılmasa None."""
    for m in DATE_RE.finditer(text):
        month = AYLAR.get(normalize(m.group(2)))
        if month:
            try:
                return datetime.date(int(m.group(3)), month, int(m.group(1)))
            except ValueError:
                continue
    return None


def read_article(news_id: int):
    """(başlıq, mətn, tarix) qaytarır; xəbər yoxdursa None."""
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
    return title, body, article_date(body)


def is_naxcivan(title: str, body: str) -> bool:
    text = normalize(" ".join((title + " " + body).split()))
    return any(normalize(k) in text for k in KEYWORDS)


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


def save_state(seen: list) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"seen": seen[-SEEN_LIMIT:]}, f)
        f.write("\n")


def main() -> int:
    ids = listed_ids()
    state = load_state()

    # İlk işə salınma: indiki xəbərlər yadda saxlanılır, köhnələr göndərilmir.
    if state is None or "seen" not in state:
        save_state(list(ids))
        if state is None:
            send_telegram(
                "✅ Bot işə düşdü.\n"
                "customs.gov.az saytında Naxçıvanla bağlı yeni xəbər çıxanda sizə yazacağam."
            )
        print(f"Başlanğıc: {len(ids)} xəbər yadda saxlanıldı.")
        return 0

    seen = list(state["seen"])
    new_ids = [i for i in ids if i not in seen]
    if not new_ids:
        print("Yeni xəbər yoxdur.")
        return 0

    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=4))).date()
    for news_id in new_ids:
        article = read_article(news_id)
        if article is None:
            print(f"{news_id}: tapılmadı, keçilir.")
        else:
            title, body, date = article
            if date and (today - date).days > MAX_AGE_DAYS:
                print(f"{news_id}: köhnə xəbərdir ({date}), keçilir - {title}")
            elif is_naxcivan(title, body):
                url = ARTICLE_URL.format(id=news_id)
                send_telegram(f"📰 <b>{html.escape(title)}</b>\n{url}")
                print(f"{news_id}: GÖNDƏRİLDİ - {title}")
            else:
                print(f"{news_id}: Naxçıvanla bağlı deyil - {title}")
        # Hər xəbərdən sonra yadda saxlanılır ki, xəta olsa təkrar göndərilməsin.
        seen.append(news_id)
        save_state(seen)

    return 0


if __name__ == "__main__":
    sys.exit(main())
