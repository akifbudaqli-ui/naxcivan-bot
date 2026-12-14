"""
customs.gov.az xəbərlərini yoxlayır və Naxçıvanla bağlı yeni xəbər
çıxanda Telegram vasitəsilə bildiriş göndərir.
Günorta və axşam qısa hesabat göndərir, problem olanda xəbərdarlıq edir.
Naxçıvanla bağlı olmayan yeni xəbərlər səssiz bildirişlə gəlir.
Bota /status yazanda (10 dəqiqə ərzində) vəziyyəti bildirir.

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

REPORT_HOURS = [12, 21]  # hesabat saatları (Bakı vaxtı)
FAILS_BEFORE_ALERT = 3  # ardıcıl neçə uğursuz yoxlamadan sonra xəbərdarlıq gəlsin
MAX_AGE_DAYS = 3        # bundan köhnə xəbərlər göndərilmir
SEEN_LIMIT = 500

BAKU = datetime.timezone(datetime.timedelta(hours=4))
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


def now_baku() -> datetime.datetime:
    return datetime.datetime.now(BAKU)


def fmt_date(iso: str) -> str:
    return datetime.date.fromisoformat(iso).strftime("%d.%m.%Y")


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
    """Mətndəki ən son tarixi (məs. "12 Dekabr 2026") qaytarır, tapılmasa None.
    Mətndə köhnə tarixlər keçsə də, dərc tarixi adətən ən sonuncu olur."""
    dates = []
    for m in DATE_RE.finditer(text):
        month = AYLAR.get(normalize(m.group(2)))
        if month:
            try:
                dates.append(datetime.date(int(m.group(3)), month, int(m.group(1))))
            except ValueError:
                continue
    return max(dates) if dates else None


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


def send_telegram(message: str, preview: bool = False, silent: bool = False) -> None:
    if not TOKEN or not CHAT_ID:
        raise RuntimeError("TELEGRAM_TOKEN və ya TELEGRAM_CHAT_ID təyin edilməyib.")
    data = {"chat_id": CHAT_ID, "text": message, "parse_mode": "HTML",
            "disable_web_page_preview": "false" if preview else "true",
            "disable_notification": "true" if silent else "false"}
    for attempt in range(3):  # qısa şəbəkə kəsintilərinə görə 3 cəhd
        try:
            r = requests.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                              data=data, timeout=30)
            break
        except requests.RequestException:
            if attempt == 2:
                raise
            time.sleep(5)
    if not r.ok:
        raise RuntimeError(f"Telegram xətası: {r.status_code}")


def load_state() -> dict:
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def save_state(state: dict) -> None:
    state["seen"] = state.get("seen", [])[-SEEN_LIMIT:]
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
        f.write("\n")


def nax_info(news_id, title, date) -> dict:
    return {"id": news_id, "title": title,
            "date": (date or now_baku().date()).isoformat()}


def find_latest_nax(ids) -> dict | None:
    """Səhifədəki xəbərlər arasında Naxçıvanla bağlı ən yenisini tapır (bir dəfəlik)."""
    best = None
    for news_id in ids:
        article = read_article(news_id)
        if article is None:
            continue
        title, body, date = article
        if date and is_naxcivan(title, body):
            if best is None or (date, news_id) > (best[2], best[0]):
                best = (news_id, title, date)
    return nax_info(*best) if best else None


def check_news(state: dict) -> None:
    ids = listed_ids()

    # İlk işə salınma: indiki xəbərlər yadda saxlanılır, köhnələr göndərilmir.
    if "seen" not in state:
        first_time = not state
        state["seen"] = list(ids)
        if first_time:
            send_telegram(
                "✅ Bot işə düşdü.\n"
                "customs.gov.az saytında Naxçıvanla bağlı yeni xəbər çıxanda sizə yazacağam."
            )
        print(f"Başlanğıc: {len(ids)} xəbər yadda saxlanıldı.")

    if "last_nax" not in state:
        state["last_nax"] = find_latest_nax(ids)
        print(f"Naxçıvanla bağlı son xəbər: {state['last_nax']}")

    seen = state["seen"]
    new_ids = [i for i in ids if i not in seen]
    if not new_ids:
        print("Yeni xəbər yoxdur.")
        return

    today = now_baku().date()
    for news_id in new_ids:
        article = read_article(news_id)
        if article is None:
            print(f"{news_id}: tapılmadı, keçilir.")
        else:
            title, body, date = article
            if date and (today - date).days > MAX_AGE_DAYS:
                print(f"{news_id}: köhnə xəbərdir ({date}), keçilir - {title}")
            else:
                state["day_new"] = state.get("day_new", 0) + 1
                if is_naxcivan(title, body):
                    url = ARTICLE_URL.format(id=news_id)
                    send_telegram(f"📰 <b>{html.escape(title)}</b>\n{url}", preview=True)
                    state["day_nax"] = state.get("day_nax", 0) + 1
                    state["last_nax"] = nax_info(news_id, title, date)
                    print(f"{news_id}: GÖNDƏRİLDİ - {title}")
                else:
                    url = ARTICLE_URL.format(id=news_id)
                    send_telegram(f"🔹 Yeni xəbər (Naxçıvanla bağlı deyil):\n"
                                  f"{html.escape(title)}\n{url}", silent=True)
                    print(f"{news_id}: Naxçıvanla bağlı deyil (səssiz göndərildi) - {title}")
        seen.append(news_id)


def handle_failure(state: dict, error: Exception) -> None:
    state["fails"] = state.get("fails", 0) + 1
    text = str(error).replace(TOKEN, "***") if TOKEN else str(error)
    print(f"XƏTA ({state['fails']}): {text}")
    if state["fails"] == FAILS_BEFORE_ALERT:
        send_telegram(
            "⚠️ <b>Bot problemlə üzləşib</b>\n"
            f"Son {FAILS_BEFORE_ALERT} yoxlama alınmadı.\n"
            f"Səbəb: {html.escape(text[:300])}\n"
            "Problem aradan qalxanda sizə yazacağam."
        )


def handle_success(state: dict) -> None:
    if state.get("fails", 0) >= FAILS_BEFORE_ALERT:
        send_telegram("✅ Problem aradan qalxdı, bot yenidən normal işləyir.")
    state["fails"] = 0


def due_report_slot(now: datetime.datetime):
    """İndiyə qədər çatmış ən son hesabat vaxtı: (tarix, saat)."""
    passed = [h for h in REPORT_HOURS if now.hour >= h]
    if passed:
        return now.date(), passed[-1]
    return now.date() - datetime.timedelta(days=1), REPORT_HOURS[-1]


def maybe_report(state: dict) -> None:
    now = now_baku()
    day, hour = due_report_slot(now)
    key = f"{day.isoformat()} {hour:02d}"
    last = state.get("last_report", "")
    if len(last) == 10:  # köhnə format: yalnız tarix = həmin günün axşam hesabatı
        last = f"{last} {REPORT_HOURS[-1]:02d}"
    if last >= key:
        return

    if state.get("fails", 0) >= FAILS_BEFORE_ALERT:
        status = "⚠️ Bot hazırda problemlə üzləşib, saytı yoxlaya bilmir."
    else:
        status = "✅ Bot normal işləyir."

    name = "Günorta hesabatı" if hour < 17 else "Axşam hesabatı"
    new, nax = state.get("day_new", 0), state.get("day_nax", 0)
    lines = [
        f"📊 <b>{name} ({day.strftime('%d.%m.%Y')})</b>",
        status,
        f"Son hesabatdan bəri saytda {new} yeni xəbər çıxıb, {nax}-i Naxçıvanla bağlıdır.",
        "",
    ]
    last_nax = state.get("last_nax")
    if last_nax:
        lines += [
            f"📰 Naxçıvanla bağlı ən son xəbər ({fmt_date(last_nax['date'])}):",
            f"<b>{html.escape(last_nax['title'])}</b>",
            ARTICLE_URL.format(id=last_nax["id"]),
        ]
    else:
        lines.append("📰 Naxçıvanla bağlı xəbər hələ qeydə alınmayıb.")

    send_telegram("\n".join(lines))
    state["last_report"] = key
    state["day_new"] = 0
    state["day_nax"] = 0


def fmt_report_key(key: str) -> str:
    if not key:
        return "hələ olmayıb"
    day = datetime.date.fromisoformat(key[:10]).strftime("%d.%m.%Y")
    hour = key[11:13] or f"{REPORT_HOURS[-1]:02d}"
    return f"{day} {hour}:00"


def handle_commands(state: dict) -> None:
    """Bota yazılan /status əmrlərinə cavab verir."""
    r = requests.get(
        f"https://api.telegram.org/bot{TOKEN}/getUpdates",
        params={"offset": state.get("tg_offset", 0), "timeout": 0,
                "allowed_updates": json.dumps(["message"])},
        timeout=30,
    )
    if not r.ok:
        raise RuntimeError(f"Telegram getUpdates xətası: {r.status_code}")
    wants_status = False
    for upd in r.json().get("result", []):
        state["tg_offset"] = upd["update_id"] + 1
        msg = upd.get("message") or {}
        text = (msg.get("text") or "").strip().lower()
        if str(msg.get("chat", {}).get("id")) == CHAT_ID and text.startswith("/status"):
            wants_status = True
    if not wants_status:
        return

    if state.get("fails", 0) >= FAILS_BEFORE_ALERT:
        status = "⚠️ Bot işləyir, amma saytı yoxlaya bilmir."
    else:
        status = "✅ Bot işləyir."
    lines = [
        f"{status} Son yoxlama: indi ({now_baku().strftime('%H:%M')})",
        f"Son hesabat: {fmt_report_key(state.get('last_report', ''))}",
        f"Son hesabatdan bəri {state.get('day_new', 0)} yeni xəbər, "
        f"{state.get('day_nax', 0)}-i Naxçıvanla bağlı.",
    ]
    last_nax = state.get("last_nax")
    if last_nax:
        lines += [
            "",
            f"📰 Naxçıvanla bağlı ən son xəbər ({fmt_date(last_nax['date'])}):",
            f"<b>{html.escape(last_nax['title'])}</b>",
            ARTICLE_URL.format(id=last_nax["id"]),
        ]
    send_telegram("\n".join(lines))
    print("/status cavablandırıldı.")


def main() -> int:
    state = load_state()
    exit_code = 0
    try:
        try:
            check_news(state)
        except Exception as e:  # noqa: BLE001
            handle_failure(state, e)
        else:
            handle_success(state)
        maybe_report(state)
        try:
            handle_commands(state)
        except Exception as e:  # /status vacib deyil - növbəti yoxlamada yenə baxılacaq
            print(f"/status yoxlanıla bilmədi: {e}")
    except Exception as e:  # Telegram özü işləmirsə - GitHub e-poçtla xəbər verəcək
        print(f"Telegrama göndərmək alınmadı: {e}")
        exit_code = 1
    finally:
        save_state(state)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
