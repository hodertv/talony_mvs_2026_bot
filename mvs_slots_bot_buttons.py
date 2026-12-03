import html
import json
import os
import random
import re
import sys
import threading
import time

import requests


def load_env_file(path: str = ".env") -> None:
    try:
        with open(path, "r", encoding="utf-8") as env_file:
            for raw_line in env_file:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip("\"'"))
    except FileNotFoundError:
        pass


load_env_file()

TOKEN = os.environ.get("BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("CHAT_ID", "").strip()
POLL_SECONDS = int(os.environ.get("POLL_SECONDS", "300"))

# --- Маршрути іспиту ---------------------------------------------------------
ROUTES_URL = os.environ.get(
    "ROUTES_URL", "https://www.talonua.com/tsc/ivano-frankivsk/marshruty"
)
# Показувати лише маршрути цієї категорії (порожнє значення = без фільтра).
ROUTES_CATEGORY = os.environ.get("ROUTES_CATEGORY", "B").strip().upper()
ROUTES_CACHE_SECONDS = int(os.environ.get("ROUTES_CACHE_SECONDS", "10800"))  # 3 год
USER_AGENT = "Mozilla/5.0 (compatible; mvs-slots-bot/1.0)"

API = f"https://api.telegram.org/bot{TOKEN}"


def send_telegram(text: str) -> None:
    r = requests.post(
        f"{API}/sendMessage",
        json={"chat_id": CHAT_ID, "text": text, "disable_web_page_preview": True},
        timeout=15,
    )
    r.raise_for_status()


def get_chat_id() -> None:
    r = requests.get(f"{API}/getUpdates", timeout=15)
    r.raise_for_status()
    seen = set()
    for upd in r.json().get("result", []):
        msg = upd.get("message") or upd.get("channel_post") or {}
        chat = msg.get("chat", {})
        if chat.get("id") is not None and chat["id"] not in seen:
            seen.add(chat["id"])
            name = chat.get("title") or chat.get("username") or chat.get("first_name")
            print(f"chat_id = {chat['id']}  ({name})")
    if not seen:
        print("Оновлень немає: спершу напиши боту повідомлення в Telegram.")


def check_slots() -> list[str]:
    raise NotImplementedError("check_slots() ще не підключено до Е-запису")


# =============================================================================
# Команда /routes: схеми й відео маршрутів зі сторінки сайту
# =============================================================================

_CYR_TO_LAT = str.maketrans("АВСЕКМНОРТХ", "ABCEKMHOPTX")  # на випадок кирилиці в "В", "С"
_cache: dict = {"ts": 0.0, "data": None}


def tg_call(method, *, json_body=None, data=None, files=None, timeout=20):
    r = requests.post(
        f"{API}/{method}", json=json_body, data=data, files=files, timeout=timeout
    )
    r.raise_for_status()
    return r.json()


def set_bot_commands() -> None:
    """Додає команди в меню Telegram біля поля введення."""
    tg_call(
        "setMyCommands",
        json_body={
            "commands": [
                {"command": "routes", "description": "Переглянути маршрути іспиту"},
                {"command": "help", "description": "Показати доступні команди"},
            ]
        },
    )


def main_keyboard() -> dict:
    """Постійна кнопка для швидкого відкриття маршрутів."""
    return {
        "keyboard": [[{"text": "🗺 Маршрути"}]],
        "resize_keyboard": True,
        "is_persistent": True,
    }


def send_text(chat_id, text: str, markup: dict | None = None) -> None:
    body = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    # Якщо передано inline-клавіатуру (наприклад, номери маршрутів),
    # використовуємо її. Постійна клавіатура вже показується в чаті.
    body["reply_markup"] = markup if markup else main_keyboard()
    tg_call("sendMessage", json_body=body)


def parse_routes(page: str) -> dict:
    """Дістає зі сторінки схеми, відео та категорії. Не залежить від тегів:
    шукає адреси за їхнім виглядом, тому переживе дрібні зміни верстки."""
    text = html.unescape(page).replace("\\/", "/").replace("\\u002F", "/")
    routes: dict[int, dict] = {}

    def route(n: int) -> dict:
        return routes.setdefault(n, {"n": n})

    # Копія схеми на сайті: .../schemes/<місто>/2641-<номер>.<хеш>.webp
    for m in re.finditer(
        r"https://img\.talonua\.com/schemes/[\w-]+/\d+-(\d+)\.[0-9a-f]+\.webp", text
    ):
        route(int(m.group(1))).setdefault("copy", m.group(0))

    # Офіційна схема ГСЦ МВС: .../uploads/2026/12/marshrut-<номер>_....jpg
    for m in re.finditer(
        r'''https://hsc\.gov\.ua/wp-content/uploads/[^\s<>()\\"']+?marshrut-(\d+)[^\s<>()\\"']*?\.(?:jpe?g|png)''',
        text,
        re.I,
    ):
        route(int(m.group(1))).setdefault("official", m.group(0))

    # Відео: у порівняльному списку після якоря #marshrut-<ТСЦ>-<номер> іде YouTube.
    anchors = list(re.finditer(r"#marshrut-\d+-(\d+)", text))
    for i, m in enumerate(anchors):
        n = int(m.group(1))
        end = anchors[i + 1].start() if i + 1 < len(anchors) else m.end() + 1500
        y = re.search(
            r"https://(?:www\.)?youtube\.com/watch\?v=[\w-]+|https://youtu\.be/[\w-]+",
            text[m.end():end],
        )
        if y and "video" not in routes.get(n, {}):
            route(n)["video"] = y.group(0)

    # Звичайний текст сторінки: категорії та дата звіряння.
    plain = re.sub(r"(?s)<(script|style).*?</\1>", " ", text)
    plain = re.sub(r"<[^>]+>", " ", plain)
    plain = re.sub(r"\s+", " ", plain)

    headings = list(re.finditer(r"Маршрут № (\d+)", plain))
    for i, m in enumerate(headings):
        # Лише власна секція маршруту: до наступного заголовка.
        end = headings[i + 1].start() if i + 1 < len(headings) else m.end() + 300
        c = re.search(r"Категорії\s+(.{1,40}?)\s+Офіційна", plain[m.end():end][:150])
        if c:
            cats = [t.strip().upper().translate(_CYR_TO_LAT) for t in c.group(1).split(",")]
            route(int(m.group(1))).setdefault("categories", [t for t in cats if t])

    d = re.search(r"звірено\s+(\d{4}-\d{2}-\d{2})", plain, re.I)

    usable = {
        n: rt
        for n, rt in sorted(routes.items())
        if rt.get("official") or rt.get("copy") or rt.get("video")
    }
    return {"routes": usable, "checked": d.group(1) if d else None}


def get_routes() -> dict:
    fresh = _cache["data"] and time.time() - _cache["ts"] < ROUTES_CACHE_SECONDS
    if fresh:
        return _cache["data"]
    try:
        r = requests.get(ROUTES_URL, headers={"User-Agent": USER_AGENT}, timeout=20)
        r.raise_for_status()
        data = parse_routes(r.text)
        if not data["routes"]:
            raise ValueError("на сторінці не знайдено маршрутів (могла змінитись верстка)")
        _cache.update(ts=time.time(), data=data)
    except Exception as exc:
        if _cache["data"] is None:
            raise
        print(f"Не вдалося оновити маршрути, беру кеш: {exc}", file=sys.stderr)
    return _cache["data"]


def for_category(rt: dict) -> bool:
    cats = rt.get("categories")
    return not ROUTES_CATEGORY or not cats or ROUTES_CATEGORY in cats


def send_route_list(chat_id) -> None:
    data = get_routes()
    nums = [n for n, rt in data["routes"].items() if for_category(rt)]
    if not nums:
        send_text(chat_id, "Не знайшов маршрутів для цієї категорії.")
        return
    buttons = [{"text": f"№{n}", "callback_data": f"route:{n}"} for n in nums]
    rows = [buttons[i:i + 4] for i in range(0, len(buttons), 4)]
    head = "Маршрути практичного іспиту"
    if ROUTES_CATEGORY:
        head += f", категорія {ROUTES_CATEGORY}"
    if data.get("checked"):
        head += f"\nЗвірено на сайті: {data['checked']}"
    send_text(chat_id, head + "\nОберіть номер:", {"inline_keyboard": rows})


def send_photo(chat_id, src: str, caption: str, markup: dict | None) -> bool:
    form = {"chat_id": chat_id, "caption": caption}
    if markup:
        form["reply_markup"] = json.dumps(markup)
    # 1) Telegram сам завантажує фото за адресою.
    try:
        tg_call("sendPhoto", data={**form, "photo": src})
        return True
    except requests.RequestException as exc:
        print(f"sendPhoto за URL не вдався ({src}): {exc}", file=sys.stderr)
    # 2) Завантажуємо самі й надсилаємо файлом.
    try:
        img = requests.get(src, headers={"User-Agent": USER_AGENT}, timeout=30)
        img.raise_for_status()
        tg_call(
            "sendPhoto",
            data=form,
            files={"photo": (src.rsplit("/", 1)[-1], img.content)},
            timeout=60,
        )
        return True
    except requests.RequestException as exc:
        print(f"sendPhoto файлом не вдався ({src}): {exc}", file=sys.stderr)
        return False


def send_route(chat_id, n: int) -> None:
    data = get_routes()
    rt = data["routes"].get(n)
    if not rt:
        send_text(chat_id, f"Маршруту №{n} на сторінці немає.")
        return

    lines = [f"Маршрут № {n}"]
    if rt.get("categories"):
        lines.append("Категорії: " + ", ".join(rt["categories"]))
    if data.get("checked"):
        lines.append(f"Звірено на сайті: {data['checked']}")
    lines.append("Схема: офіційна публікація ГСЦ МВС. Перед іспитом звіряйтеся з чинною.")
    if not rt.get("video"):
        lines.append("Відео для цього маршруту немає.")
    lines.append(f"Джерело: {ROUTES_URL.split('?')[0]}")
    caption = "\n".join(lines)

    markup = None
    if rt.get("video"):
        markup = {"inline_keyboard": [[{"text": "▶️ Відео заїзду", "url": rt["video"]}]]}

    for src in (rt.get("official"), rt.get("copy")):
        if src and send_photo(chat_id, src, caption, markup):
            return
    # Фото не вдалося: хоча б текст із посиланнями.
    extra = [f"Схема: {src}" for src in (rt.get("official"), rt.get("copy")) if src]
    send_text(chat_id, caption + "\n\n" + "\n".join(extra), markup)


def handle_update(upd: dict) -> None:
    cb = upd.get("callback_query")
    if cb:
        chat_id = (cb.get("message") or {}).get("chat", {}).get("id")
        if str(chat_id) != CHAT_ID:
            return
        tg_call("answerCallbackQuery", json_body={"callback_query_id": cb["id"]})
        payload = cb.get("data", "")
        if payload.startswith("route:") and payload[6:].isdigit():
            send_route(chat_id, int(payload[6:]))
        return

    msg = upd.get("message") or {}
    chat_id = msg.get("chat", {}).get("id")
    if str(chat_id) != CHAT_ID:  # відповідаємо лише у "своєму" чаті
        return
    raw_text = (msg.get("text") or "").strip()
    parts = raw_text.split()
    if not parts:
        return

    command = parts[0].split("@")[0].lower()
    if command in ("/help", "/start") or raw_text == "ℹ️ Допомога":
        send_text(
            chat_id,
            "Доступні команди:\\n"
            "/routes — список маршрутів іспиту\\n"
            "/routes 1 — відкрити маршрут №1\\n"
            "/help — показати цю довідку\\n\\n"
            "Також натисніть кнопку «🗺 Маршрути» внизу чату.",
        )
        return

    if command == "/routes" or raw_text == "🗺 Маршрути":
        if len(parts) > 1 and parts[1].isdigit():
            send_route(chat_id, int(parts[1]))
        else:
            send_route_list(chat_id)


def command_loop() -> None:
    offset = None
    while True:
        try:
            params = {
                "timeout": 30,
                "allowed_updates": json.dumps(["message", "callback_query"]),
            }
            if offset is not None:
                params["offset"] = offset
            r = requests.get(f"{API}/getUpdates", params=params, timeout=45)
            r.raise_for_status()
            for upd in r.json().get("result", []):
                offset = upd["update_id"] + 1
                try:
                    handle_update(upd)
                except Exception as exc:
                    print(f"Помилка команди: {exc}", file=sys.stderr)
                    try:
                        send_text(CHAT_ID, "Не вдалося отримати маршрути, спробуйте пізніше.")
                    except Exception:
                        pass
        except Exception as exc:
            print(f"Помилка читання команд: {exc}", file=sys.stderr)
            time.sleep(5)


# =============================================================================


def main() -> None:
    if "--get-chat-id" in sys.argv:
        get_chat_id()
        return
    if "--test" in sys.argv:
        send_telegram("Тест: бот сповіщень про талони МВС працює.")
        print("Надіслано.")
        return
    if "--parse-routes" in sys.argv:
        # Перевірка парсера без Telegram: що саме знайшлося на сторінці.
        print(json.dumps(get_routes(), ensure_ascii=False, indent=2))
        return
    if "--commands-only" in sys.argv:
        # Лише команди (/routes), без перевірки талонів.
        set_bot_commands()
        send_text(
            CHAT_ID,
            "Бот маршрутів запущений. Натисніть «🗺 Маршрути» або скористайтеся меню команд Telegram.",
        )
        print("Слухаю команди (/routes, /help). Зупинити: Ctrl+C.")
        command_loop()
        return

    set_bot_commands()
    send_text(
        CHAT_ID,
        "Бот запущений. Маршрути доступні кнопкою «🗺 Маршрути» або командою /routes.",
    )
    threading.Thread(target=command_loop, daemon=True).start()

    already_sent: set[str] = set()
    send_telegram("Бот запущено, стежу за талонами.")

    while True:
        try:
            slots = check_slots()
            new = [s for s in slots if s not in already_sent]
            if new:
                send_telegram("Є вільні талони:\n" + "\n".join(new))
                already_sent.update(new)
            already_sent.intersection_update(slots)
        except NotImplementedError:
            raise
        except Exception as exc:
            print(f"Помилка перевірки: {exc}", file=sys.stderr)
        time.sleep(POLL_SECONDS + random.randint(0, 30))


if __name__ == "__main__":
    main()