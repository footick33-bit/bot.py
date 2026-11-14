
import os
import json
import html
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from threading import Thread, Lock

from flask import Flask
import telebot
from telebot import types

# =================================
# НАСТРОЙКИ
# =================================

TOKEN = os.getenv("BOT_TOKEN", "9027176899:AAFENGMTAR1RJ2ACZ4CiwuGSc81vJB5mLu4")

OWNER_ID = 5267430956
OWNER_USERNAME = "bb_narattives"

ADMIN_CHAT_ID = -1003924225569
COMPLAINTS_TOPIC_ID = 214

MOSCOW_TZ = ZoneInfo("Europe/Moscow")

ADMINS_FILE = "admins.json"
CHIEFS_FILE = "chiefs.json"
TECHS_FILE = "techs.json"
USERS_FILE = "users.json"
LOGS_FILE = "logs.jsonl"

bot = telebot.TeleBot(TOKEN)
app = Flask(__name__)

maintenance_mode = False

admins_list = set()
chiefs_list = set()
techs_list = set()
users = {}

waiting_for_admin_action = {}
waiting_for_player_action = {}

log_lock = Lock()


# =================================
# ВРЕМЯ
# =================================

def current_time():
    return datetime.now(MOSCOW_TZ).strftime("%d.%m.%Y %H:%M")


def message_time(message):
    return datetime.fromtimestamp(
        message.date, timezone.utc
    ).astimezone(MOSCOW_TZ).strftime("%d.%m.%Y %H:%M")


# =================================
# ПОЛЬЗОВАТЕЛИ
# =================================

def user_info(user):
    return {
        "id": user.id,
        "name": user.first_name or "Без имени",
        "username": user.username or ""
    }


def save_users():
    with open(USERS_FILE, "w", encoding="utf-8") as f:
        json.dump(users, f, ensure_ascii=False, indent=4)


def register_user(user):
    uid = str(user.id)

    users[uid] = user_info(user)

    save_users()


def find_user(username):
    username = username.strip().lstrip("@").lower()

    for uid, data in users.items():
        if data.get("username", "").lower() == username:
            return int(uid)

    return None


def get_username(uid):
    data = users.get(str(uid), {})
    username = data.get("username")

    return f"@{username}" if username else "Не указан"


def get_name(uid):
    return users.get(str(uid), {}).get("name", "Неизвестно")


# =================================
# РОЛИ
# =================================

def load_json(filename):
    try:
        with open(filename, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def save_roles():
    admins_list.update(chiefs_list)
    admins_list.update(techs_list)

    for filename, data in [
        (ADMINS_FILE, admins_list),
        (CHIEFS_FILE, chiefs_list),
        (TECHS_FILE, techs_list)
    ]:
        with open(filename, "w", encoding="utf-8") as f:
            json.dump(sorted(data), f, ensure_ascii=False, indent=4)


def load_roles():
    global admins_list, chiefs_list, techs_list

    admins_list = set(map(int, load_json(ADMINS_FILE)))
    chiefs_list = set(map(int, load_json(CHIEFS_FILE)))
    techs_list = set(map(int, load_json(TECHS_FILE)))

    # Первоначальный владелец становится техническим отделом.
    # Его нельзя автоматически возвращать в главные создатели.
    chiefs_list.discard(OWNER_ID)
    admins_list.discard(OWNER_ID)

    techs_list.add(OWNER_ID)
    admins_list.update(techs_list)
    admins_list.update(chiefs_list)

    save_roles()


def load_users():
    global users
    try:
        with open(USERS_FILE, "r", encoding="utf-8") as f:
            users = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        users = {}

    # Добавляем известный аккаунт технического отдела.
    users[str(OWNER_ID)] = {
        "id": OWNER_ID,
        "name": "Технический отдел",
        "username": OWNER_USERNAME
    }
    save_users()


load_users()
load_roles()


def is_chief(uid):
    return uid in chiefs_list


def is_tech(uid):
    return uid in techs_list


def has_full_access(uid):
    return uid in admins_list or uid in chiefs_list or uid in techs_list


def can_manage_staff(uid):
    return is_chief(uid) or is_tech(uid)


def get_role(uid):
    if is_chief(uid):
        return "👑 Главный создатель"
    if is_tech(uid):
        return "🖥 Технический отдел"
    if uid in admins_list:
        return "🛡 Администратор"
    return "👤 Игрок"


# =================================
# ЛОГИ
# =================================

def write_log(category, actor=None, details=None, event_time=None):
    entry = {
        "category": category,
        "date": event_time or current_time(),
        "actor": actor or {},
        "details": details or {}
    }

    with log_lock:
        with open(LOGS_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def log_admin_action(message, action, details=None):
    write_log(
        "admin_action",
        actor=user_info(message.from_user),
        details={"action": action, **(details or {})}
    )


def get_logs(category=None, limit=30, search_id=None):
    if not os.path.exists(LOGS_FILE):
        return []

    result = []

    with log_lock:
        with open(LOGS_FILE, "r", encoding="utf-8") as f:
            lines = f.readlines()

    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue

        if category and entry.get("category") != category:
            continue

        if search_id is not None:
            actor_id = entry.get("actor", {}).get("id")
            target_id = entry.get("details", {}).get("target_id")

            if actor_id != search_id and target_id != search_id:
                continue

        result.append(entry)

        if len(result) >= limit:
            break

    return result


def show_logs(uid, category=None, search_id=None):
    logs = get_logs(category, 30, search_id)

    if not logs:
        bot.send_message(uid, "📭 Записей пока нет.")
        return

    bot.send_message(
        uid,
        f"<b>📋 ЖУРНАЛ АДМИНИСТРАЦИИ</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Записей: {len(logs)}",
        parse_mode="HTML"
    )

    for entry in logs:
        actor = entry.get("actor", {})
        details = entry.get("details", {})

        category_name = entry.get("category")

        if category_name == "admin_action":
            heading = "⚙️ ДЕЙСТВИЕ АДМИНИСТРАЦИИ"
            description = details.get("action", "Действие")
        elif category_name == "complaint":
            heading = "📝 НОВАЯ ЖАЛОБА"
            description = details.get("message", "Вложение")
        elif category_name == "question":
            heading = "❓ НОВЫЙ ВОПРОС"
            description = details.get("message", "Вложение")
        else:
            continue

        output = (
            f"<b>{heading}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"👤 {html.escape(str(actor.get('name', 'Неизвестно')))}\n"
            f"🆔 <code>{actor.get('id', '?')}</code>\n"
            f"🔗 @{html.escape(str(actor.get('username') or 'нет'))}\n"
            f"📌 {html.escape(str(description))[:1000]}\n"
            f"🕒 {html.escape(str(entry.get('date', '?')))} МСК"
        )

        bot.send_message(uid, output, parse_mode="HTML")


# =================================
# ВЕСЬ СТАФФ
# =================================

def get_staff_text():
    if not admins_list:
        return "Сотрудников пока нет."

    sections = [
        ("👑 ГЛАВНЫЙ СОЗДАТЕЛЬ", chiefs_list),
        ("🖥 ТЕХНИЧЕСКИЙ ОТДЕЛ", techs_list),
        ("🛡 АДМИНИСТРАЦИЯ", admins_list - chiefs_list - techs_list)
    ]

    result = []

    for title, members in sections:
        if not members:
            continue

        result.append(f"<b>{title}</b>\n━━━━━━━━━━━━━━━━━━━━")

        for uid in sorted(members):
            name = html.escape(str(get_name(uid)))
            username = html.escape(str(get_username(uid)))

            result.append(
                f"👤 <b>{name}</b>\n"
                f"🔗 {username}\n"
                f"🆔 <code>{uid}</code>"
            )

    return "\n\n".join(result)


def show_staff(uid, admin=False):
    bot.send_message(
        uid,
        f"<b>👥 СОСТАВ СТАФФА</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n\n"
        f"{get_staff_text()}\n\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"👥 Всего сотрудников: {len(admins_list)}",
        parse_mode="HTML",
        reply_markup=get_admin_keyboard(uid) if admin
        else get_player_keyboard()
    )


# =================================
# FLASK
# =================================

@app.route("/")
def home():
    return "Система администрирования работает штатно."


def run_web():
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 8080))
    )


# =================================
# КЛАВИАТУРЫ
# =================================

def get_admin_keyboard(uid):
    markup = types.ReplyKeyboardMarkup(
        resize_keyboard=True,
        row_width=2
    )

    markup.add(
        types.KeyboardButton(
            "🟢 Выключить тех. работы"
            if maintenance_mode
            else "🔴 Включить тех. работы"
        )
    )

    markup.add(
        types.KeyboardButton("📋 Логи действий"),
        types.KeyboardButton("📨 Логи обращений")
    )

    markup.add(
        types.KeyboardButton("🔎 Поиск по ID"),
        types.KeyboardButton("👥 Весь стафф")
    )

    if can_manage_staff(uid):
        markup.add(
            types.KeyboardButton("➕ Выдать админку"),
            types.KeyboardButton("➖ Снять админку")
        )
        markup.add(
            types.KeyboardButton("🖥 Добавить тех. отдел"),
            types.KeyboardButton("🖥 Снять тех. отдел")
        )
        markup.add(
            types.KeyboardButton("👑 Выдать главного"),
            types.KeyboardButton("👑 Снять главного")
        )

    return markup


def get_player_keyboard():
    markup = types.ReplyKeyboardMarkup(
        resize_keyboard=True,
        row_width=2
    )

    markup.add(
        types.KeyboardButton("📝 Подать жалобу"),
        types.KeyboardButton("❓ Задать вопрос")
    )
    markup.add(types.KeyboardButton("👥 Весь стафф"))

    return markup


def player_menu(uid):
    bot.send_message(
        uid,
        "<b>✨ ПРИЁМНАЯ АДМИНИСТРАЦИИ</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "📝 Подать жалобу — сообщить о нарушении.\n"
        "❓ Задать вопрос — связаться с администрацией.\n"
        "👥 Весь стафф — посмотреть сотрудников.",
        parse_mode="HTML",
        reply_markup=get_player_keyboard()
    )


# =================================
# START
# =================================

@bot.message_handler(commands=["start"])
def handle_start(message):
    if message.chat.type != "private":
        return

    uid = message.from_user.id

    register_user(message.from_user)

    waiting_for_admin_action.pop(uid, None)
    waiting_for_player_action.pop(uid, None)

    if has_full_access(uid):
        bot.send_message(
            uid,
            "<b>⚙️ ЦЕНТР УПРАВЛЕНИЯ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"👤 {html.escape(message.from_user.first_name or 'Сотрудник')}\n"
            f"🏷 Должность: <b>{get_role(uid)}</b>\n"
            f"🕒 {current_time()} МСК\n"
            f"🛠 Технические работы: "
            f"{'🔴 ВКЛЮЧЕНЫ' if maintenance_mode else '🟢 ВЫКЛЮЧЕНЫ'}\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Выберите необходимый раздел.",
            parse_mode="HTML",
            reply_markup=get_admin_keyboard(uid)
        )

        log_admin_action(message, "Открыл панель управления")
        return

    if maintenance_mode:
        bot.send_message(uid, "🛠 Приём обращений временно приостановлен.")
        return

    player_menu(uid)


# =================================
# АДМИНСКАЯ ПАНЕЛЬ
# =================================

@bot.message_handler(
    chat_types=["private"],
    func=lambda m: has_full_access(m.from_user.id),
    content_types=[
        "text", "photo", "voice", "sticker", "video",
        "document", "audio", "animation", "video_note",
        "contact", "location"
    ]
)
def handle_admin_pm(message):
    global maintenance_mode

    uid = message.from_user.id
    register_user(message.from_user)

    text = (message.text or "").strip()

    # ОЖИДАНИЕ ДЕЙСТВИЯ

    if uid in waiting_for_admin_action:
        action = waiting_for_admin_action[uid]

        if text.lower() == "отмена":
            waiting_for_admin_action.pop(uid, None)
            bot.send_message(
                uid,
                "❌ Действие отменено.",
                reply_markup=get_admin_keyboard(uid)
            )
            return

        if message.content_type != "text":
            bot.send_message(uid, "⚠️ Отправьте текстовый username.")
            return

        if action == "search":
            if not text.isdigit():
                bot.send_message(uid, "Отправьте цифровой ID.")
                return

            waiting_for_admin_action.pop(uid, None)
            show_logs(uid, search_id=int(text))
            return

        if not can_manage_staff(uid):
            waiting_for_admin_action.pop(uid, None)
            return

        if not re.fullmatch(r"@?[A-Za-z0-9_]{5,32}", text):
            bot.send_message(
                uid,
                "⚠️ Неверный username.\n"
                "Пример: @username\n"
                "Для отмены: отмена"
            )
            return

        target_id = find_user(text)

        if target_id is None:
            bot.send_message(
                uid,
                "❌ Пользователь не найден в базе.\n\n"
                "Он должен хотя бы один раз запустить бота "
                "через /start.\n"
                "После этого повторите действие."
            )
            return

        waiting_for_admin_action.pop(uid, None)

        if action == "add":
            if target_id in admins_list:
                bot.send_message(uid, "ℹ️ У пользователя уже есть права.")
                return

            admins_list.add(target_id)
            save_roles()
            result = "Выдал права администратора"

        elif action == "del":
            if target_id in chiefs_list or target_id in techs_list:
                bot.send_message(
                    uid,
                    "⚠️ Нельзя снять админку у главного создателя "
                    "или технического отдела этим способом."
                )
                return

            if target_id not in admins_list:
                bot.send_message(uid, "Пользователь не является администратором.")
                return

            admins_list.remove(target_id)
            save_roles()
            result = "Снял права администратора"

        elif action == "tech_add":
            if target_id in techs_list:
                bot.send_message(uid, "ℹ️ Уже входит в технический отдел.")
                return

            techs_list.add(target_id)
            admins_list.add(target_id)
            save_roles()
            result = "Добавил в технический отдел"

        elif action == "tech_del":
            if target_id == OWNER_ID:
                bot.send_message(uid, "⚠️ Нельзя снять первоначальный технический аккаунт.")
                return

            if target_id not in techs_list:
                bot.send_message(uid, "Пользователь не в техническом отделе.")
                return

            techs_list.remove(target_id)
            admins_list.discard(target_id)
            save_roles()
            result = "Удалил из технического отдела"

        elif action == "chief_add":
            if target_id in chiefs_list:
                bot.send_message(uid, "ℹ️ Уже является главным создателем.")
                return

            chiefs_list.add(target_id)
            admins_list.add(target_id)
            save_roles()
            result = "Передал роль главного создателя"

        elif action == "chief_del":
            if target_id not in chiefs_list:
                bot.send_message(uid, "Пользователь не является главным создателем.")
                return

            if len(chiefs_list) <= 1:
                bot.send_message(uid, "⚠️ Нельзя удалить последнего главного создателя.")
                return

            chiefs_list.remove(target_id)
            admins_list.add(target_id)
            save_roles()
            result = "Снял роль главного создателя"

        else:
            return

        log_admin_action(
            message,
            result,
            {"target_id": target_id, "target_username": get_username(target_id)}
        )

        bot.send_message(
            uid,
            f"✅ <b>{result}</b>\n"
            f"👤 {html.escape(get_name(target_id))}\n"
            f"🔗 {html.escape(get_username(target_id))}\n"
            f"🆔 <code>{target_id}</code>",
            parse_mode="HTML",
            reply_markup=get_admin_keyboard(uid)
        )

        try:
            bot.send_message(
                target_id,
                f"📢 Изменение должности!\n"
                f"Ваша новая роль: <b>{get_role(target_id)}</b>\n"
                f"Отправьте /start.",
                parse_mode="HTML"
            )
        except Exception:
            pass

        return

    # ТЕХНИЧЕСКИЕ РАБОТЫ

    if text == "🔴 Включить тех. работы":
        maintenance_mode = True
        log_admin_action(message, "Включил технические работы")
        bot.send_message(uid, "🔴 Технические работы включены.",
                         reply_markup=get_admin_keyboard(uid))
        return

    if text == "🟢 Выключить тех. работы":
        maintenance_mode = False
        log_admin_action(message, "Выключил технические работы")
        bot.send_message(uid, "🟢 Технические работы выключены.",
                         reply_markup=get_admin_keyboard(uid))
        return

    # ЛОГИ

    if text == "📋 Логи действий":
        show_logs(uid, "admin_action")
        return

    if text == "📨 Логи обращений":
        show_logs(uid)
        return

    # СТАФФ

    if text == "👥 Весь стафф":
        show_staff(uid, admin=True)
        return

    # ПОИСК

    if text == "🔎 Поиск по ID":
        waiting_for_admin_action[uid] = "search"
        bot.send_message(uid, "🔎 Отправьте Telegram ID для поиска.\nОтмена — «отмена».")
        return

    # УПРАВЛЕНИЕ РОЛЯМИ

    role_actions = {
        "➕ Выдать админку": ("add", "Введите @username нового администратора."),
        "➖ Снять админку": ("del", "Введите @username администратора."),
        "🖥 Добавить тех. отдел": ("tech_add", "Введите @username сотрудника технического отдела."),
        "🖥 Снять тех. отдел": ("tech_del", "Введите @username сотрудника технического отдела."),
        "👑 Выдать главного": ("chief_add", "Введите @username нового главного создателя."),
        "👑 Снять главного": ("chief_del", "Введите @username главного создателя.")
    }

    if text in role_actions and can_manage_staff(uid):
        action, prompt = role_actions[text]
        waiting_for_admin_action[uid] = action

        bot.send_message(
            uid,
            f"<b>УПРАВЛЕНИЕ СОТРУДНИКАМИ</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{prompt}\n\n"
            f"Пример: @username\n"
            f"Для отмены напишите: отмена",
            parse_mode="HTML"
        )
        return


# =================================
# ОБРАЩЕНИЯ ИГРОКОВ
# =================================

@bot.message_handler(
    chat_types=["private"],
    content_types=[
        "text", "photo", "voice", "sticker", "video",
        "document", "audio", "animation", "video_note",
        "contact", "location"
    ]
)
def handle_player_pm(message):
    uid = message.from_user.id

    if has_full_access(uid):
        return

    register_user(message.from_user)

    if maintenance_mode:
        bot.send_message(uid, "🛠 Приём обращений временно приостановлен.")
        return

    text = (message.text or "").strip()

    if text == "👥 Весь стафф":
        show_staff(uid)
        return

    if text == "📝 Подать жалобу":
        waiting_for_player_action[uid] = "ЖАЛОБА"
        bot.send_message(
            uid,
            "📝 <b>ПОДАЧА ЖАЛОБЫ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Опишите ситуацию и отправьте сообщение.\n"
            "Можно прикрепить фото, видео или документ.\n"
            "Отмена — /cancel.",
            parse_mode="HTML"
        )
        return

    if text == "❓ Задать вопрос":
        waiting_for_player_action[uid] = "ВОПРОС"
        bot.send_message(
            uid,
            "❓ <b>ВОПРОС АДМИНИСТРАЦИИ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Отправьте свой вопрос.\n"
            "Отмена — /cancel.",
            parse_mode="HTML"
        )
        return

    if text == "/cancel":
        waiting_for_player_action.pop(uid, None)
        player_menu(uid)
        return

    category = waiting_for_player_action.get(uid)

    if not category:
        bot.send_message(
            uid,
            "Сначала выберите действие в меню.",
            reply_markup=get_player_keyboard()
        )
        return

    waiting_for_player_action.pop(uid, None)

    sender = html.escape(message.from_user.first_name or "Игрок")
    username = get_username(uid)

    icon = "📝" if category == "ЖАЛОБА" else "❓"
    log_category = "complaint" if category == "ЖАЛОБА" else "question"

    content = message.text or message.caption or f"[Вложение: {message.content_type}]"

    write_log(
        log_category,
        actor=user_info(message.from_user),
        details={
            "message": content[:2000],
            "content_type": message.content_type,
            "message_id": message.message_id
        },
        event_time=message_time(message)
    )

    footer = (
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 Отправитель: <b>{sender}</b>\n"
        f"🔗 Username: {html.escape(username)}\n"
        f"🆔 ID: <code>{uid}</code>\n"
        f"🕒 Время МСК: <b>{message_time(message)}</b>"
    )

    if message.content_type == "text":
        bot.send_message(
            ADMIN_CHAT_ID,
            f"{icon} <b>НОВОЕ ОБРАЩЕНИЕ: {category}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{html.escape(message.text)}\n\n{footer}",
            parse_mode="HTML",
            message_thread_id=COMPLAINTS_TOPIC_ID
        )
    else:
        bot.forward_message(
            ADMIN_CHAT_ID,
            message.chat.id,
            message.message_id,
            message_thread_id=COMPLAINTS_TOPIC_ID
        )

        bot.send_message(
            ADMIN_CHAT_ID,
            f"{icon} <b>НОВОЕ ОБРАЩЕНИЕ: {category}</b>\n{footer}",
            parse_mode="HTML",
            message_thread_id=COMPLAINTS_TOPIC_ID
        )

    bot.send_message(
        uid,
        "✅ <b>Обращение зарегистрировано!</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Тип: {category}\n"
        "Сообщение передано администрации.",
        parse_mode="HTML",
        reply_markup=get_player_keyboard()
    )


# =================================
# ОТВЕТЫ АДМИНИСТРАЦИИ
# =================================

@bot.message_handler(
    func=lambda m: m.chat.id == ADMIN_CHAT_ID,
    content_types=[
        "text", "photo", "voice", "sticker",
        "video", "document", "audio", "animation"
    ]
)
def handle_admin_group(message):
    if not message.reply_to_message or not message.from_user:
        return

    if not has_full_access(message.from_user.id):
        return

    original = (
        message.reply_to_message.text
        or message.reply_to_message.caption
        or ""
    )

    match = re.search(r"ID:\s*(?:<code>)?(\d+)", original)

    if not match:
        return

    target_id = int(match.group(1))

    try:
        bot.copy_message(
            target_id,
            message.chat.id,
            message.message_id
        )

        bot.reply_to(message, "✉️ Ответ успешно доставлен игроку.")

    except Exception as error:
        bot.reply_to(
            message,
            f"❌ Ошибка доставки: {html.escape(str(error))}",
            parse_mode="HTML"
        )


# =================================
# ЗАПУСК
# =================================

if __name__ == "__main__":
    if not TOKEN or TOKEN == "ВСТАВЬ_НОВЫЙ_ТОКЕН":
        raise RuntimeError("Укажите новый токен бота в BOT_TOKEN.")

    Thread(target=run_web, daemon=True).start()

    print("Бот запущен.")
    print("Время: Москва (UTC+3)")
    print("Главные создатели:", chiefs_list)
    print("Технический отдел:", techs_list)
    print("Администраторы:", admins_list)

    bot.infinity_polling(
        timeout=10,
        long_polling_timeout=5
    )
