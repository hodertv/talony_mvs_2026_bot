import html
import json
import os
import re
import sys
import time

import requests

# ============================================================
# НАЛАШТУВАННЯ
# ============================================================

TOKEN = os.environ.get("TG_BOT_TOKEN", "").strip()

if not TOKEN:
    raise SystemExit(
        "Помилка: не задано TG_BOT_TOKEN. "
        "Введи токен через змінну середовища PowerShell."
    )

API = f"https://api.telegram.org/bot{TOKEN}"

ROUTES_URL = os.environ.get(
    "ROUTES_URL",
    "https://www.talonua.com/tsc/ivano-frankivsk/marshruty"
)

ROUTES_CATEGORY = os.environ.get("ROUTES_CATEGORY", "B").strip().upper()
ROUTES_CACHE_SECONDS = int(
    os.environ.get("ROUTES_CACHE_SECONDS", "10800")
)

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"

_cache = {"ts": 0, "data": None}


# ============================================================
# TELEGRAM API
# ============================================================

def tg_call(method, *, json_body=None, data=None, files=None, timeout=30):
    response = requests.post(
        f"{API}/{method}",
        json=json_body,
        data=data,
        files=files,
        timeout=timeout
    )

    try:
        result = response.json()
    except ValueError:
        response.raise_for_status()
        raise RuntimeError(f"Telegram повернув не JSON: {response.text[:500]}")

    if not response.ok or not result.get("ok"):
        raise RuntimeError(
            f"Telegram API {method}: "
            f"{result.get('description', response.text)}"
        )

    return result


def send_text(chat_id, text, markup=None):
    body = {
        "chat_id": chat_id,
        "text": text,
        "disable_web_page_preview": True,
        "reply_markup": markup if markup else main_keyboard()
    }

    tg_call("sendMessage", json_body=body)


def main_keyboard():
    return {
        "keyboard": [
            [{"text": "🗺 Маршрути"}],
            [{"text": "ℹ️ Допомога"}]
        ],
        "resize_keyboard": True,
        "is_persistent": True
    }


def set_bot_commands():
    tg_call(
        "setMyCommands",
        json_body={
            "commands": [
                {
                    "command": "start",
                    "description": "Запустити бота"
                },
                {
                    "command": "routes",
                    "description": "Переглянути маршрути"
                },
                {
                    "command": "help",
                    "description": "Допомога"
                }
            ]
        }
    )


# ============================================================
# ОТРИМАННЯ МАРШРУТІВ ІЗ TALONUA
# ============================================================

_CYR_TO_LAT = str.maketrans(
    "АВСЕКМНОРТХ",
    "ABCEKMHOPTX"
)


def parse_routes(page):
    page = html.unescape(page)
    page = page.replace("\\/", "/").replace("\\u002F", "/")

    routes = {}

    def get_route(number):
        return routes.setdefault(number, {"n": number})

    # Копії схем TalonUA
    pattern_copy = (
        r"https://img\.talonua\.com/schemes/"
        r"[\w-]+/\d+-(\d+)\.[0-9a-f]+\.webp"
    )

    for match in re.finditer(pattern_copy, page, re.I):
        get_route(int(match.group(1))).setdefault(
            "copy", match.group(0)
        )

    # Офіційні схеми ГСЦ МВС
    pattern_official = (
        r"https://hsc\.gov\.ua/wp-content/uploads/"
        r"[^\s<>()\\\"']*?marshrut-(\d+)"
        r"[^\s<>()\\\"']*?\.(?:jpe?g|png|webp)"
    )

    for match in re.finditer(pattern_official, page, re.I):
        get_route(int(match.group(1))).setdefault(
            "official", match.group(0)
        )

    # Відео маршрутів
    anchors = list(
        re.finditer(r"#marshrut-\d+-(\d+)", page)
    )

    for i, match in enumerate(anchors):
        number = int(match.group(1))

        end = (
            anchors[i + 1].start()
            if i + 1 < len(anchors)
            else min(len(page), match.end() + 2000)
        )

        section = page[match.end():end]

        video = re.search(
            r"https://(?:www\.)?youtube\.com/watch\?v=[\w-]+"
            r"|https://youtu\.be/[\w-]+",
            section
        )

        if video:
            get_route(number).setdefault("video", video.group(0))

    # Визначення категорій маршрутів
    plain = re.sub(
        r"(?is)<(script|style).*?</\1>",
        " ",
        page
    )
    plain = re.sub(r"<[^>]+>", " ", plain)
    plain = re.sub(r"\s+", " ", plain)

    headings = list(
        re.finditer(r"Маршрут\s*№\s*(\d+)", plain, re.I)
    )

    for i, match in enumerate(headings):
        number = int(match.group(1))

        end = (
            headings[i + 1].start()
            if i + 1 < len(headings)
            else min(len(plain), match.end() + 500)
        )

        section = plain[match.end():end]

        category_match = re.search(
            r"Категорії\s+(.{1,50}?)\s+Офіційна",
            section,
            re.I
        )

        if category_match:
            categories = [
                item.strip().upper().translate(_CYR_TO_LAT)
                for item in category_match.group(1).split(",")
            ]

            get_route(number)["categories"] = [
                item for item in categories if item
            ]

    checked = re.search(
        r"звірено\s+(\d{4}-\d{2}-\d{2})",
        plain,
        re.I
    )

    usable = {
        number: route
        for number, route in sorted(routes.items())
        if route.get("official")
        or route.get("copy")
        or route.get("video")
    }

    return {
        "routes": usable,
        "checked": checked.group(1) if checked else None
    }


def get_routes():
    fresh = (
        _cache["data"] is not None
        and time.time() - _cache["ts"] < ROUTES_CACHE_SECONDS
    )

    if fresh:
        return _cache["data"]

    try:
        response = requests.get(
            ROUTES_URL,
            headers={"User-Agent": USER_AGENT},
            timeout=30
        )

        response.raise_for_status()

        data = parse_routes(response.text)

        if not data["routes"]:
            raise RuntimeError(
                "На сторінці не знайдено маршрутів. "
                "Можливо, змінилася структура сайту."
            )

        _cache["ts"] = time.time()
        _cache["data"] = data

        return data

    except Exception as error:
        if _cache["data"] is not None:
            print(
                f"Не вдалося оновити маршрути. Використовую кеш: {error}",
                file=sys.stderr
            )
            return _cache["data"]

        raise


def route_matches_category(route):
    categories = route.get("categories")

    if not ROUTES_CATEGORY or not categories:
        return True

    return ROUTES_CATEGORY in categories


# ============================================================
# КНОПКИ МАРШРУТІВ
# ============================================================

def send_route_list(chat_id):
    data = get_routes()

    numbers = [
        number
        for number, route in data["routes"].items()
        if route_matches_category(route)
    ]

    if not numbers:
        send_text(
            chat_id,
            "Не знайшов маршрутів для категорії "
            + ROUTES_CATEGORY
            + "."
        )
        return

    buttons = [
        {
            "text": f"Маршрут №{number}",
            "callback_data": f"route:{number}"
        }
        for number in numbers
    ]

    rows = [
        buttons[i:i + 2]
        for i in range(0, len(buttons), 2)
    ]

    title = "🗺 Маршрути практичного іспиту"

    if ROUTES_CATEGORY:
        title += f"\nКатегорія: {ROUTES_CATEGORY}"

    if data.get("checked"):
        title += f"\nЗвірено: {data['checked']}"

    title += "\n\nОберіть маршрут:"

    send_text(
        chat_id,
        title,
        {"inline_keyboard": rows}
    )


# ============================================================
# ВІДПРАВЛЕННЯ ФОТО
# ============================================================

def send_photo(chat_id, url, caption, markup=None):
    form = {
        "chat_id": chat_id,
        "caption": caption
    }

    if markup:
        form["reply_markup"] = json.dumps(markup)

    # Спочатку пробуємо передати Telegram пряме посилання
    try:
        tg_call(
            "sendPhoto",
            data={**form, "photo": url}
        )
        return True

    except Exception as error:
        print(
            f"Не вдалося надіслати фото за URL: {error}",
            file=sys.stderr
        )

    # Якщо Telegram не зміг завантажити фото, завантажуємо самі
    try:
        image_response = requests.get(
            url,
            headers={"User-Agent": USER_AGENT},
            timeout=30
        )

        image_response.raise_for_status()

        content_type = image_response.headers.get(
            "Content-Type", ""
        )

        if not content_type.lower().startswith("image/"):
            raise RuntimeError(
                f"Посилання не повернуло зображення: {content_type}"
            )

        filename = url.split("/")[-1].split("?")[0] or "route.jpg"

        tg_call(
            "sendPhoto",
            data=form,
            files={
                "photo": (filename, image_response.content)
            },
            timeout=60
        )

        return True

    except Exception as error:
        print(
            f"Не вдалося завантажити або надіслати фото: {error}",
            file=sys.stderr
        )
        return False


# ============================================================
# ВІДКРИТТЯ КОНКРЕТНОГО МАРШРУТУ
# ============================================================

def send_route(chat_id, number):
    data = get_routes()
    route = data["routes"].get(number)

    if not route or not route_matches_category(route):
        send_text(
            chat_id,
            f"Маршрут №{number} не знайдено для категорії "
            f"{ROUTES_CATEGORY}."
        )
        return

    lines = [
        f"🗺 Маршрут №{number}",
        f"Категорія: {ROUTES_CATEGORY}"
    ]

    if route.get("categories"):
        lines[-1] = (
            "Категорії: "
            + ", ".join(route["categories"])
        )

    if data.get("checked"):
        lines.append(f"Звірено: {data['checked']}")

    lines.append("")
    lines.append("Схема маршруту для підготовки до іспиту.")

    if not route.get("video"):
        lines.append("Відео для цього маршруту не знайдено.")

    lines.append("")
    lines.append(f"Джерело: {ROUTES_URL}")

    caption = "\n".join(lines)

    markup = None

    if route.get("video"):
        markup = {
            "inline_keyboard": [
                [
                    {
                        "text": "▶️ Відео маршруту",
                        "url": route["video"]
                    }
                ],
                [
                    {
                        "text": "⬅️ До всіх маршрутів",
                        "callback_data": "routes"
                    }
                ]
            ]
        }
    else:
        markup = {
            "inline_keyboard": [
                [
                    {
                        "text": "⬅️ До всіх маршрутів",
                        "callback_data": "routes"
                    }
                ]
            ]
        }

    # Пріоритет: офіційна схема, потім копія TalonUA
    for url in (
        route.get("official"),
        route.get("copy")
    ):
        if url and send_photo(chat_id, url, caption, markup):
            return

    # Якщо фото не вдалося надіслати
    links = []

    if route.get("official"):
        links.append("Офіційна схема: " + route["official"])

    if route.get("copy"):
        links.append("Копія схеми: " + route["copy"])

    send_text(
        chat_id,
        caption
        + "\n\nНе вдалося надіслати фото.\n"
        + "\n".join(links),
        markup
    )


# ============================================================
# ОБРОБКА ПОВІДОМЛЕНЬ
# ============================================================

def handle_update(update):
    # Натискання inline-кнопок
    callback = update.get("callback_query")

    if callback:
        message = callback.get("message") or {}
        chat_id = (message.get("chat") or {}).get("id")

        tg_call(
            "answerCallbackQuery",
            json_body={
                "callback_query_id": callback["id"]
            }
        )

        if chat_id is None:
            return

        payload = callback.get("data", "")

        if payload == "routes":
            send_route_list(chat_id)

        elif payload.startswith("route:"):
            number = payload[6:]

            if number.isdigit():
                send_route(chat_id, int(number))

        return

    # Звичайні повідомлення
    message = update.get("message") or {}

    chat_id = (message.get("chat") or {}).get("id")

    if chat_id is None:
        return

    raw_text = (message.get("text") or "").strip()

    if not raw_text:
        return

    parts = raw_text.split()
    command = parts[0].split("@")[0].lower()

    if command in ("/start", "/help") or raw_text == "ℹ️ Допомога":
        send_text(
            chat_id,
            "Привіт! 👋\n\n"
            "Це бот маршрутів практичного іспиту "
            "з водіння в Івано-Франківську.\n\n"
            "Доступні команди:\n"
            "/routes — список маршрутів\n"
            "/routes 1 — відкрити маршрут №1\n"
            "/help — допомога\n\n"
            "Натисни кнопку «🗺 Маршрути» внизу чату."
        )
        return

    if command == "/routes" or raw_text == "🗺 Маршрути":
        if len(parts) > 1 and parts[1].isdigit():
            send_route(chat_id, int(parts[1]))
        else:
            send_route_list(chat_id)


# ============================================================
# ЗАПУСК БОТА
# ============================================================

def main():
    print("Підключення до Telegram...")

    # Перевіряємо токен
    me = tg_call("getMe")
    bot_name = me["result"].get("username", "невідомо")

    print(f"Бот підключений: @{bot_name}")

    # Видаляємо webhook, щоб працював getUpdates
    tg_call(
        "deleteWebhook",
        json_body={"drop_pending_updates": False}
    )

    set_bot_commands()

    print("Команди Telegram налаштовані.")
    print("Завантаження маршрутів...")

    try:
        data = get_routes()
        print(
            f"Знайдено маршрутів: {len(data['routes'])}"
        )
    except Exception as error:
        print(f"Поки не вдалося завантажити маршрути: {error}")
        print("Бот продовжить працювати та повторить спробу.")

    print("")
    print("Бот запущений.")
    print("Відкрий Telegram і натисни /start.")
    print("Для зупинки натисни Ctrl+C.")
    print("")

    offset = None

    while True:
        try:
            params = {
                "timeout": 30,
                "allowed_updates": json.dumps(
                    ["message", "callback_query"]
                )
            }

            if offset is not None:
                params["offset"] = offset

            response = requests.get(
                f"{API}/getUpdates",
                params=params,
                timeout=45
            )

            response.raise_for_status()
            result = response.json()

            if not result.get("ok"):
                raise RuntimeError(
                    result.get("description", "Помилка getUpdates")
                )

            for update in result.get("result", []):
                offset = update["update_id"] + 1

                try:
                    handle_update(update)

                except Exception as error:
                    print(
                        f"Помилка обробки повідомлення: {error}",
                        file=sys.stderr
                    )

                    chat_id = (
                        (update.get("message") or {})
                        .get("chat", {})
                        .get("id")
                    )

                    if not chat_id:
                        chat_id = (
                            (update.get("callback_query") or {})
                            .get("message", {})
                            .get("chat", {})
                            .get("id")
                        )

                    if chat_id:
                        try:
                            send_text(
                                chat_id,
                                "Не вдалося отримати маршрути. "
                                "Спробуй ще раз пізніше."
                            )
                        except Exception as send_error:
                            print(
                                f"Помилка відповіді Telegram: {send_error}",
                                file=sys.stderr
                            )

        except KeyboardInterrupt:
            print("\nБот зупинений.")
            break

        except Exception as error:
            print(
                f"Помилка з'єднання: {error}",
                file=sys.stderr
            )
            time.sleep(5)


if __name__ == "__main__":
    main()