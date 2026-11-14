
import os
import json
import html
import re
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from threading import Thread, Lock

from flask import Flask
import telebot
from telebot import types

# ==========================================
# НАСТРОЙКИ
# ==========================================

TOKEN = os.getenv("9027176899:AAFENGMTAR1RJ2ACZ4CiwuGSc81vJB5mLu4", "ВСТАВЬ_НОВЫЙ_ТОКЕН")

OWNER_ID = 5267430956
OWNER_USERNAME = "bb_narattives"

ADMIN_CHAT_ID = -1003924225569
COMPLAINTS_TOPIC_ID = 214

MOSCOW_TZ = ZoneInfo("Europe/Moscow")

DATA_DIR = os.path.abspath(
    os.getenv("BOT_DATA_DIR", os.path.dirname(__file__))
)
os.makedirs(DATA_DIR, exist_ok=True)


def data_path(filename):
    return os.path.join(DATA_DIR, filename)


ADMINS_FILE = data_path("admins.json")
CHIEFS_FILE = data_path("chiefs.json")
TECHS_FILE = data_path("techs.json")
ROLES_FILE = data_path("roles.json")

USERS_FILE = data_path("users.json")
RESTRICTIONS_FILE = data_path("restrictions.json")
LOGS_FILE = data_path("logs.jsonl")
SETTINGS_FILE = data_path("settings.json")

FORCED_PLAYERS = {9026071816}

bot = telebot.TeleBot(TOKEN)
app = Flask(__name__)

maintenance_mode = False

admins_list = set()
chiefs_list = set()
techs_list = set()

users = {}
restrictions = {}

waiting_for_admin_action = {}
waiting_for_player_action = {}
pending_restrictions = {}

data_lock = Lock()
log_lock = Lock()


# ==========================================
# ТЕКСТЫ
# ==========================================

MAINTENANCE_TEXT = (
    "━━━━━━━━━━━━━━━━━━━━━━\n"
    "🔧 <b>ВЕДУТСЯ ТЕХНИЧЕСКИЕ РАБОТЫ</b>\n"
    "━━━━━━━━━━━━━━━━━━━━━━\n\n"
    "⚙️ В данный момент проводятся технические работы. "
    "Некоторые функции бота могут быть временно недоступны.\n\n"
    "🕒 Просим немного подождать. Мы работаем над "
    "улучшением стабильности и функциональности системы.\n\n"
    "━━━━━━━━━━━━━━━━━━━━━━\n"
    "🔴 <b>Приносим извинения за временные неудобства!</b>\n"
    "━━━━━━━━━━━━━━━━━━━━━━"
)

RULES_TEXT = (
    "━━━━━━━━━━━━━━━━━━━━━━\n"
    "📜 <b>ПРАВИЛА ИСПОЛЬЗОВАНИЯ ОБРАЩЕНИЙ</b>\n"
    "━━━━━━━━━━━━━━━━━━━━━━\n\n"
    "1️⃣ Запрещено злоупотреблять жалобами и вопросами.\n\n"
    "2️⃣ Запрещено отправлять ложные жалобы и "
    "предоставлять заведомо недостоверную информацию.\n\n"
    "3️⃣ Запрещено отправлять спам и многократно "
    "дублировать одно и то же обращение.\n\n"
    "4️⃣ Запрещено использовать обращения для провокаций "
    "и оскорбления администрации.\n\n"
    "5️⃣ Предложения по улучшению должны быть "
    "адекватными и конструктивными.\n\n"
    "6️⃣ Необходимо соблюдать уважительное общение "
    "с администрацией.\n\n"
    "━━━━━━━━━━━━━━━━━━━━━━\n"
    "⚠️ <b>НАРУШЕНИЕ ПРАВИЛ</b>\n"
    "━━━━━━━━━━━━━━━━━━━━━━\n\n"
    "При нарушении правил администрация вправе вынести "
    "предупреждение или временно ограничить возможность "
    "отправки обращений.\n\n"
    "━━━━━━━━━━━━━━━━━━━━━━"
)


# ==========================================
# ВРЕМЯ
# ==========================================

def current_time():
    return datetime.now(MOSCOW_TZ).strftime("%d.%m.%Y %H:%M")


def message_time(message):
    return datetime.fromtimestamp(
        message.date, timezone.utc
    ).astimezone(MOSCOW_TZ).strftime("%d.%m.%Y %H:%M")


def format_timestamp(timestamp):
    return datetime.fromtimestamp(
        timestamp, MOSCOW_TZ
    ).strftime("%d.%m.%Y %H:%M")


# ==========================================
# JSON
# ==========================================

def load_json(filename, default):
    try:
        with open(filename, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return default


def save_json(filename, data):
    with data_lock:
        temp_file = filename + ".tmp"

        with open(temp_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=4)

        os.replace(temp_file, filename)


# ==========================================
# ПОЛЬЗОВАТЕЛИ
# ==========================================

def user_info(user):
    return {
        "id": user.id,
        "name": user.first_name or "Без имени",
        "username": user.username or ""
    }


def save_users():
    save_json(USERS_FILE, users)


def register_user(user):
    users[str(user.id)] = user_info(user)
    save_users()


def find_user(username):
    username = username.strip().lstrip("@").lower()

    for uid, data in users.items():
        if data.get("username", "").lower() == username:
            return int(uid)

    return None


def get_username(uid):
    username = users.get(str(uid), {}).get("username")
    return f"@{username}" if username else "Не указан"


def get_name(uid):
    return users.get(str(uid), {}).get("name", "Неизвестно")


# ==========================================
# СИСТЕМА РОЛЕЙ
# ==========================================

def save_roles():
    global admins_list, chiefs_list, techs_list

    for uid in FORCED_PLAYERS:
        admins_list.discard(uid)
        chiefs_list.discard(uid)
        techs_list.discard(uid)

    techs_list.add(OWNER_ID)

    chiefs_list.discard(OWNER_ID)
    admins_list.discard(OWNER_ID)

    admins_list.update(chiefs_list)
    admins_list.update(techs_list)

    roles_data = {
        "owner": OWNER_ID,
        "admins": sorted(admins_list),
        "chiefs": sorted(chiefs_list),
        "techs": sorted(techs_list)
    }

    save_json(ROLES_FILE, roles_data)
    save_json(ADMINS_FILE, sorted(admins_list))
    save_json(CHIEFS_FILE, sorted(chiefs_list))
    save_json(TECHS_FILE, sorted(techs_list))


def load_roles():
    global admins_list, chiefs_list, techs_list

    roles_data = load_json(ROLES_FILE, None)

    if isinstance(roles_data, dict):
        try:
            admins_list = set(
                int(x) for x in roles_data.get("admins", [])
            )
            chiefs_list = set(
                int(x) for x in roles_data.get("chiefs", [])
            )
            techs_list = set(
                int(x) for x in roles_data.get("techs", [])
            )
        except (ValueError, TypeError):
            roles_data = None

    if roles_data is None:
        admins_list = set(
            int(x) for x in load_json(ADMINS_FILE, [])
        )
        chiefs_list = set(
            int(x) for x in load_json(CHIEFS_FILE, [])
        )
        techs_list = set(
            int(x) for x in load_json(TECHS_FILE, [])
        )

    admins_list.discard(OWNER_ID)
    chiefs_list.discard(OWNER_ID)
    techs_list.add(OWNER_ID)

    for uid in FORCED_PLAYERS:
        admins_list.discard(uid)
        chiefs_list.discard(uid)
        techs_list.discard(uid)

    admins_list.update(chiefs_list)
    admins_list.update(techs_list)

    save_roles()

    print("================================")
    print("ПОСТОЯННАЯ СИСТЕМА РОЛЕЙ")
    print("Главные создатели:", chiefs_list)
    print("Технический отдел:", techs_list)
    print("Администраторы:", admins_list)
    print("================================")


def is_chief(uid):
    return uid in chiefs_list and uid not in FORCED_PLAYERS


def is_tech(uid):
    return uid in techs_list and uid not in FORCED_PLAYERS


def has_full_access(uid):
    if uid in FORCED_PLAYERS:
        return False

    return (
        uid == OWNER_ID
        or uid in admins_list
        or uid in chiefs_list
        or uid in techs_list
    )


def can_manage_staff(uid):
    return (
        uid == OWNER_ID
        or is_chief(uid)
        or is_tech(uid)
    )


def can_manage_maintenance(uid):
    return (
        uid == OWNER_ID
        or is_chief(uid)
        or is_tech(uid)
    )


def get_role(uid):
    if uid in FORCED_PLAYERS:
        return "👤 Игрок"

    if uid == OWNER_ID:
        return "👑 Владелец / Технический отдел"

    if is_chief(uid):
        return "👑 Главный создатель"

    if is_tech(uid):
        return "🖥 Технический отдел"

    if uid in admins_list:
        return "🛡 Администратор"

    return "👤 Игрок"


# ==========================================
# ЗАГРУЗКА ДАННЫХ
# ==========================================

def load_users():
    global users

    users = load_json(USERS_FILE, {})

    users[str(OWNER_ID)] = {
        "id": OWNER_ID,
        "name": "Технический отдел",
        "username": OWNER_USERNAME
    }

    save_users()


def load_restrictions():
    global restrictions
    restrictions = load_json(RESTRICTIONS_FILE, {})


def load_settings():
    global maintenance_mode

    settings = load_json(SETTINGS_FILE, {})
    maintenance_mode = settings.get("maintenance", False)


def save_settings():
    save_json(SETTINGS_FILE, {
        "maintenance": maintenance_mode
    })


load_users()
load_roles()
load_restrictions()
load_settings()


# ==========================================
# ЖУРНАЛЫ
# ==========================================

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
        details={
            "action": action,
            **(details or {})
        }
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

        elif category_name == "idea":
            heading = "💡 НОВАЯ ИДЕЯ"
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


# ==========================================
# СОСТАВ СТАФФА
# ==========================================

def get_staff_text():
    sections = [
        ("👑 ГЛАВНЫЙ СОЗДАТЕЛЬ", chiefs_list),
        ("🖥 ТЕХНИЧЕСКИЙ ОТДЕЛ", techs_list),
        ("🛡 АДМИНИСТРАЦИЯ", admins_list - chiefs_list - techs_list)
    ]

    result = []

    for title, members in sections:
        members = members - FORCED_PLAYERS

        if not members:
            continue

        result.append(
            f"<b>{title}</b>\n━━━━━━━━━━━━━━━━━━━━"
        )

        for uid in sorted(members):
            result.append(
                f"👤 <b>{html.escape(str(get_name(uid)))}</b>\n"
                f"🔗 {html.escape(str(get_username(uid)))}\n"
                f"🆔 <code>{uid}</code>"
            )

    return "\n\n".join(result) or "Сотрудников пока нет."


def show_staff(uid, admin=False):
    bot.send_message(
        uid,
        f"<b>👥 СОСТАВ СТАФФА</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n\n"
        f"{get_staff_text()}\n\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"👥 Всего сотрудников: {len(admins_list - FORCED_PLAYERS)}",
        parse_mode="HTML",
        reply_markup=staff_keyboard(uid) if admin else get_player_keyboard()
    )


# ==========================================
# ОГРАНИЧЕНИЯ
# ==========================================

def get_active_restriction(uid, category):
    uid = str(uid)
    data = restrictions.get(uid)

    if not data:
        return None

    item = data.get(category)

    if not item:
        return None

    if int(item["until"]) <= int(time.time()):
        data.pop(category, None)

        if not data:
            restrictions.pop(uid, None)

        save_json(RESTRICTIONS_FILE, restrictions)
        return None

    return data


def apply_restriction(target_id, scope, duration, reason, admin_id):
    uid = str(target_id)

    if uid not in restrictions:
        restrictions[uid] = {}

    until = int(time.time()) + duration

    item = {
        "until": until,
        "reason": reason,
        "admin_id": admin_id,
        "created": int(time.time())
    }

    categories = {
        "complaint": ["complaint"],
        "question": ["question"],
        "idea": ["idea"],
        "both": ["complaint", "question"],
        "all": ["complaint", "question", "idea"]
    }

    for category in categories.get(scope, []):
        restrictions[uid][category] = item.copy()

    save_json(RESTRICTIONS_FILE, restrictions)

    return until


def remove_restrictions(target_id):
    uid = str(target_id)

    if uid not in restrictions:
        return False

    restrictions.pop(uid, None)
    save_json(RESTRICTIONS_FILE, restrictions)

    return True


def show_restrictions(uid):
    result = []

    for target, data in restrictions.items():
        active = []
        active_until = []

        for category, title in [
            ("complaint", "Жалобы"),
            ("question", "Вопросы"),
            ("idea", "Идеи")
        ]:
            item = data.get(category)

            if item and int(item["until"]) > int(time.time()):
                active.append(title)
                active_until.append(int(item["until"]))

        if active:
            result.append(
                f"👤 {html.escape(get_name(int(target)))}\n"
                f"🆔 <code>{target}</code>\n"
                f"🚫 {', '.join(active)}\n"
                f"⏳ До: {format_timestamp(max(active_until))} МСК"
            )

    if not result:
        bot.send_message(uid, "🟢 Активных ограничений нет.")
        return

    bot.send_message(
        uid,
        "<b>🔇 АКТИВНЫЕ ОГРАНИЧЕНИЯ</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
        + "\n\n".join(result[:30]),
        parse_mode="HTML"
    )


# ==========================================
# КЛАВИАТУРЫ
# ==========================================

def get_admin_keyboard(uid):
    markup = types.InlineKeyboardMarkup(row_width=2)

    markup.add(
        types.InlineKeyboardButton(
            "👥 Персонал",
            callback_data="section_staff"
        ),
        types.InlineKeyboardButton(
            "📨 Обращения",
            callback_data="section_logs"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "🔇 Ограничения",
            callback_data="section_restrictions"
        ),
        types.InlineKeyboardButton(
            "🛠 Настройки",
            callback_data="section_settings"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "📜 Правила обращений",
            callback_data="admin_rules"
        )
    )

    return markup


def staff_keyboard(uid):
    markup = types.InlineKeyboardMarkup(row_width=2)

    if can_manage_staff(uid):
        markup.add(
            types.InlineKeyboardButton(
                "➕ Выдать админку",
                callback_data="role_add"
            ),
            types.InlineKeyboardButton(
                "➖ Снять админку",
                callback_data="role_del"
            )
        )

        markup.add(
            types.InlineKeyboardButton(
                "🖥 Добавить техотдел",
                callback_data="tech_add"
            ),
            types.InlineKeyboardButton(
                "🖥 Снять техотдел",
                callback_data="tech_del"
            )
        )

        markup.add(
            types.InlineKeyboardButton(
                "👑 Выдать главного",
                callback_data="chief_add"
            ),
            types.InlineKeyboardButton(
                "👑 Снять главного",
                callback_data="chief_del"
            )
        )

    markup.add(
        types.InlineKeyboardButton(
            "📋 Показать состав",
            callback_data="show_staff"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "⬅️ Главное меню",
            callback_data="admin_home"
        )
    )

    return markup


def logs_keyboard():
    markup = types.InlineKeyboardMarkup(row_width=2)

    markup.add(
        types.InlineKeyboardButton(
            "📋 Логи действий",
            callback_data="logs_actions"
        ),
        types.InlineKeyboardButton(
            "📨 Логи обращений",
            callback_data="logs_messages"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "🔎 Поиск по ID",
            callback_data="search_logs"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "⬅️ Главное меню",
            callback_data="admin_home"
        )
    )

    return markup


def restrictions_keyboard():
    markup = types.InlineKeyboardMarkup(row_width=2)

    markup.add(
        types.InlineKeyboardButton(
            "➕ Выдать запрет",
            callback_data="restriction_add"
        ),
        types.InlineKeyboardButton(
            "➖ Снять запрет",
            callback_data="restriction_remove"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "📋 Активные запреты",
            callback_data="restriction_list"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "⬅️ Главное меню",
            callback_data="admin_home"
        )
    )

    return markup


def settings_keyboard(uid):
    markup = types.InlineKeyboardMarkup(row_width=1)

    if can_manage_maintenance(uid):
        markup.add(
            types.InlineKeyboardButton(
                "🛠 Технические работы: "
                + ("ВКЛ" if maintenance_mode else "ВЫКЛ"),
                callback_data="maintenance_toggle"
            )
        )

    markup.add(
        types.InlineKeyboardButton(
            "⬅️ Главное меню",
            callback_data="admin_home"
        )
    )

    return markup


def get_player_keyboard():
    markup = types.InlineKeyboardMarkup(row_width=2)

    markup.add(
        types.InlineKeyboardButton(
            "📝 Жалоба",
            callback_data="player_complaint"
        ),
        types.InlineKeyboardButton(
            "❓ Вопрос",
            callback_data="player_question"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "💡 Идея",
            callback_data="player_idea"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "👥 Весь стафф",
            callback_data="player_staff"
        )
    )

    return markup


def player_menu(uid):
    bot.send_message(
        uid,
        "<b>✨ ПРИЁМНАЯ АДМИНИСТРАЦИИ</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "📝 Жалоба — сообщить о нарушении.\n"
        "❓ Вопрос — связаться с администрацией.\n"
        "💡 Идея — предложить улучшение бота.\n"
        "👥 Весь стафф — посмотреть сотрудников.",
        parse_mode="HTML",
        reply_markup=get_player_keyboard()
    )


# ==========================================
# FLASK
# ==========================================

@app.route("/")
def home():
    return "Система администрирования работает штатно."


def run_web():
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 8080))
    )


# ==========================================
# START И КОМАНДЫ
# ==========================================

@bot.message_handler(commands=["start"])
def handle_start(message):
    if message.chat.type != "private":
        return

    uid = message.from_user.id

    register_user(message.from_user)

    waiting_for_admin_action.pop(uid, None)
    waiting_for_player_action.pop(uid, None)
    pending_restrictions.pop(uid, None)

    bot.send_message(
        uid,
        "Меню обновлено.",
        reply_markup=types.ReplyKeyboardRemove()
    )

    if uid in FORCED_PLAYERS or not has_full_access(uid):
        if maintenance_mode:
            bot.send_message(
                uid,
                MAINTENANCE_TEXT,
                parse_mode="HTML"
            )
            return

        player_menu(uid)
        return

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

    write_log(
        "admin_action",
        actor=user_info(message.from_user),
        details={"action": "Открыл панель управления"}
    )


@bot.message_handler(commands=["myrole"])
def my_role_command(message):
    uid = message.from_user.id

    register_user(message.from_user)

    bot.reply_to(
        message,
        f"👤 Ваша роль: <b>{get_role(uid)}</b>\n"
        f"🆔 ID: <code>{uid}</code>",
        parse_mode="HTML"
    )


@bot.message_handler(commands=["checkrole"])
def check_role_command(message):
    if message.from_user.id != OWNER_ID:
        return

    args = message.text.split()

    if len(args) != 2 or not args[1].isdigit():
        bot.reply_to(message, "Использование: /checkrole ID")
        return

    target_id = int(args[1])

    result = (
        f"🔎 <b>ПРОВЕРКА РОЛИ</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🆔 ID: <code>{target_id}</code>\n\n"
        f"🛡 Администратор: {'Да' if target_id in admins_list else 'Нет'}\n"
        f"👑 Главный создатель: {'Да' if target_id in chiefs_list else 'Нет'}\n"
        f"🖥 Техотдел: {'Да' if target_id in techs_list else 'Нет'}\n\n"
        f"🏷 Текущая роль: <b>{get_role(target_id)}</b>\n"
        f"🔐 Полный доступ: {'Да' if has_full_access(target_id) else 'Нет'}"
    )

    bot.reply_to(message, result, parse_mode="HTML")


# ==========================================
# CALLBACKS
# ==========================================

@bot.callback_query_handler(func=lambda c: True)
def handle_callbacks(call):
    global maintenance_mode

    uid = call.from_user.id
    data = call.data

    register_user(call.from_user)

    # КНОПКИ ИГРОКОВ

    if data in (
        "player_complaint",
        "player_question",
        "player_idea",
        "player_staff"
    ):
        if has_full_access(uid):
            bot.answer_callback_query(
                call.id,
                "Это меню для игроков.",
                show_alert=True
            )
            return

        bot.answer_callback_query(call.id)

        if maintenance_mode:
            bot.send_message(
                uid,
                MAINTENANCE_TEXT,
                parse_mode="HTML"
            )
            return

        if data == "player_staff":
            show_staff(uid)
            return

        player_categories = {
            "player_complaint": "ЖАЛОБА",
            "player_question": "ВОПРОС",
            "player_idea": "ИДЕЯ"
        }

        category = player_categories[data]
        waiting_for_player_action[uid] = category

        if category == "ЖАЛОБА":
            bot.send_message(
                uid,
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                "📝 <b>ПОДАЧА ЖАЛОБЫ</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n\n"
                "Опишите ситуацию, укажите участников "
                "и приложите доказательства, если они есть.\n\n"
                "📎 Можно отправить текст, фото, видео или документ.\n\n"
                "✖️ Для отмены напишите: <b>отмена</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━",
                parse_mode="HTML"
            )

        elif category == "ВОПРОС":
            bot.send_message(
                uid,
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                "❓ <b>ВОПРОС АДМИНИСТРАЦИИ</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n\n"
                "Напишите свой вопрос. Администрация "
                "постарается предоставить вам ответ.\n\n"
                "✖️ Для отмены напишите: <b>отмена</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━",
                parse_mode="HTML"
            )

        elif category == "ИДЕЯ":
            bot.send_message(
                uid,
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                "💡 <b>ПРЕДЛОЖЕНИЕ ИДЕИ</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n\n"
                "Мы открыты к новым идеям и предложениям!\n\n"
                "Расскажите, какие функции вы хотели бы "
                "добавить в бота или что, по вашему мнению, "
                "можно улучшить в его работе.\n\n"
                "📨 Ваше предложение будет передано "
                "администрации на рассмотрение.\n\n"
                "📝 Отправьте свою идею одним сообщением.\n\n"
                "✖️ Для отмены напишите: <b>отмена</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━",
                parse_mode="HTML"
            )

        return

    # ПРОВЕРКА ДОСТУПА

    if not has_full_access(uid):
        bot.answer_callback_query(
            call.id,
            "⛔ Нет доступа.",
            show_alert=True
        )
        return

    bot.answer_callback_query(call.id)

    # ГЛАВНОЕ МЕНЮ

    if data == "admin_home":
        bot.send_message(
            uid,
            "<b>⚙️ ЦЕНТР УПРАВЛЕНИЯ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"👤 {html.escape(call.from_user.first_name or 'Сотрудник')}\n"
            f"🏷 Должность: <b>{get_role(uid)}</b>\n"
            f"🕒 {current_time()} МСК\n"
            "Выберите раздел.",
            parse_mode="HTML",
            reply_markup=get_admin_keyboard(uid)
        )
        return

    # ПРАВИЛА

    if data == "admin_rules":
        bot.send_message(
            uid,
            RULES_TEXT,
            parse_mode="HTML"
        )
        return

    # ПЕРСОНАЛ

    if data == "section_staff":
        bot.send_message(
            uid,
            "<b>👥 УПРАВЛЕНИЕ ПЕРСОНАЛОМ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Управление сотрудниками и должностями.",
            parse_mode="HTML",
            reply_markup=staff_keyboard(uid)
        )
        return

    # ОБРАЩЕНИЯ

    if data == "section_logs":
        bot.send_message(
            uid,
            "<b>📨 ОБРАЩЕНИЯ И ЖУРНАЛЫ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Выберите необходимый журнал.",
            parse_mode="HTML",
            reply_markup=logs_keyboard()
        )
        return

    # ОГРАНИЧЕНИЯ

    if data == "section_restrictions":
        bot.send_message(
            uid,
            "<b>🔇 СИСТЕМА ОГРАНИЧЕНИЙ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Управление ограничениями пользователей.",
            parse_mode="HTML",
            reply_markup=restrictions_keyboard()
        )
        return

    # НАСТРОЙКИ

    if data == "section_settings":
        bot.send_message(
            uid,
            "<b>🛠 НАСТРОЙКИ СИСТЕМЫ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"Технические работы: "
            f"{'🔴 ВКЛЮЧЕНЫ' if maintenance_mode else '🟢 ВЫКЛЮЧЕНЫ'}",
            parse_mode="HTML",
            reply_markup=settings_keyboard(uid)
        )
        return

    # ТЕХНИЧЕСКИЕ РАБОТЫ

    if data == "maintenance_toggle":
        if not can_manage_maintenance(uid):
            bot.send_message(uid, "⛔ Недостаточно прав.")
            return

        maintenance_mode = not maintenance_mode
        save_settings()

        log_admin_action(
            call.message,
            "Включил технические работы"
            if maintenance_mode else "Выключил технические работы"
        )

        bot.send_message(
            uid,
            "<b>🛠 НАСТРОЙКИ СИСТЕМЫ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"Технические работы: "
            f"{'🔴 ВКЛЮЧЕНЫ' if maintenance_mode else '🟢 ВЫКЛЮЧЕНЫ'}",
            parse_mode="HTML",
            reply_markup=settings_keyboard(uid)
        )
        return

    # СОСТАВ СТАФФА

    if data == "show_staff":
        show_staff(uid, admin=True)
        return

    # ЛОГИ

    if data == "logs_actions":
        show_logs(uid, "admin_action")
        return

    if data == "logs_messages":
        show_logs(uid)
        return

    if data == "search_logs":
        waiting_for_admin_action[uid] = "search"

        bot.send_message(
            uid,
            "🔎 Отправьте Telegram ID для поиска в журналах.\n"
            "Для отмены напишите: отмена."
        )
        return

    # УПРАВЛЕНИЕ РОЛЯМИ

    role_actions = {
        "role_add": ("add", "Введите @username нового администратора."),
        "role_del": ("del", "Введите @username администратора."),
        "tech_add": ("tech_add", "Введите @username сотрудника техотдела."),
        "tech_del": ("tech_del", "Введите @username сотрудника техотдела."),
        "chief_add": ("chief_add", "Введите @username нового главного создателя."),
        "chief_del": ("chief_del", "Введите @username главного создателя.")
    }

    if data in role_actions:
        if not can_manage_staff(uid):
            bot.send_message(uid, "⛔ Недостаточно прав.")
            return

        action, prompt = role_actions[data]
        waiting_for_admin_action[uid] = action

        bot.send_message(
            uid,
            "<b>УПРАВЛЕНИЕ СОТРУДНИКАМИ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"{prompt}\n\n"
            "Для отмены напишите: отмена",
            parse_mode="HTML"
        )
        return

    # ВЫДАЧА ОГРАНИЧЕНИЯ

    if data == "restriction_add":
        waiting_for_admin_action[uid] = "restriction_target"

        bot.send_message(
            uid,
            "<b>🔇 ВЫДАЧА ОГРАНИЧЕНИЯ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Отправьте Telegram ID пользователя.\n"
            "Для отмены напишите: отмена",
            parse_mode="HTML"
        )
        return

    if data == "restriction_remove":
        waiting_for_admin_action[uid] = "restriction_remove_target"

        bot.send_message(
            uid,
            "➖ Отправьте Telegram ID пользователя, "
            "у которого нужно снять ограничения.\n"
            "Для отмены напишите: отмена"
        )
        return

    if data == "restriction_list":
        show_restrictions(uid)
        return

    # ВЫБОР ТИПА ОГРАНИЧЕНИЯ

    if data.startswith("rscope_"):
        pending = pending_restrictions.get(uid)

        if not pending:
            bot.send_message(uid, "Заявка на ограничение не найдена.")
            return

        scope = data.replace("rscope_", "")

        if scope not in (
            "complaint", "question", "idea", "both", "all"
        ):
            return

        pending["scope"] = scope

        markup = types.InlineKeyboardMarkup(row_width=2)

        durations = [
            ("1 час", 3600),
            ("6 часов", 21600),
            ("12 часов", 43200),
            ("24 часа", 86400),
            ("3 дня", 259200),
            ("7 дней", 604800)
        ]

        for title, seconds in durations:
            markup.add(
                types.InlineKeyboardButton(
                    title,
                    callback_data=f"rduration_{seconds}"
                )
            )

        markup.add(
            types.InlineKeyboardButton(
                "✏️ Свой срок",
                callback_data="rduration_custom"
            )
        )

        markup.add(
            types.InlineKeyboardButton(
                "❌ Отмена",
                callback_data="restriction_cancel"
            )
        )

        bot.send_message(
            uid,
            "⏳ <b>ВЫБЕРИТЕ СРОК ОГРАНИЧЕНИЯ</b>",
            parse_mode="HTML",
            reply_markup=markup
        )
        return

    # ВЫБОР СРОКА

    if data.startswith("rduration_"):
        pending = pending_restrictions.get(uid)

        if not pending:
            bot.send_message(uid, "Заявка на ограничение не найдена.")
            return

        value = data.replace("rduration_", "")

        if value == "custom":
            waiting_for_admin_action[uid] = "restriction_custom_hours"

            bot.send_message(
                uid,
                "✏️ Введите количество часов ограничения.\n"
                "Например: 48\n"
                "Для отмены напишите: отмена"
            )
            return

        if not value.isdigit():
            return

        pending["duration"] = int(value)
        waiting_for_admin_action[uid] = "restriction_reason"

        bot.send_message(
            uid,
            "📌 Теперь отправьте причину ограничения.\n"
            "Для отмены напишите: отмена"
        )
        return

    # ОТМЕНА ОГРАНИЧЕНИЯ

    if data == "restriction_cancel":
        pending_restrictions.pop(uid, None)
        waiting_for_admin_action.pop(uid, None)

        bot.send_message(uid, "❌ Выдача ограничения отменена.")
        return


# ==========================================
# ОБРАБОТКА СООБЩЕНИЙ АДМИНИСТРАЦИИ
# ==========================================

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
    uid = message.from_user.id

    register_user(message.from_user)

    text = (message.text or "").strip()

    if text.lower() == "отмена":
        waiting_for_admin_action.pop(uid, None)
        pending_restrictions.pop(uid, None)

        bot.send_message(uid, "❌ Действие отменено.")
        return

    action = waiting_for_admin_action.get(uid)

    if not action:
        return

    if message.content_type != "text":
        bot.send_message(uid, "⚠️ Отправьте текст.")
        return

    # ПОИСК ЛОГОВ

    if action == "search":
        if not text.isdigit():
            bot.send_message(uid, "Отправьте цифровой ID.")
            return

        waiting_for_admin_action.pop(uid, None)
        show_logs(uid, search_id=int(text))
        return

    # ВЫДАЧА ОГРАНИЧЕНИЯ

    if action == "restriction_target":
        if not text.isdigit():
            bot.send_message(uid, "⚠️ ID должен состоять из цифр.")
            return

        target_id = int(text)

        if has_full_access(target_id):
            bot.send_message(
                uid,
                "⛔ Нельзя выдавать ограничения сотрудникам стаффа."
            )
            return

        pending_restrictions[uid] = {
            "target_id": target_id
        }

        waiting_for_admin_action.pop(uid, None)

        markup = types.InlineKeyboardMarkup(row_width=1)

        markup.add(
            types.InlineKeyboardButton(
                "📝 Только жалобы",
                callback_data="rscope_complaint"
            ),
            types.InlineKeyboardButton(
                "❓ Только вопросы",
                callback_data="rscope_question"
            ),
            types.InlineKeyboardButton(
                "💡 Только идеи",
                callback_data="rscope_idea"
            ),
            types.InlineKeyboardButton(
                "🔇 Жалобы и вопросы",
                callback_data="rscope_both"
            ),
            types.InlineKeyboardButton(
                "🚫 Все обращения",
                callback_data="rscope_all"
            ),
            types.InlineKeyboardButton(
                "❌ Отмена",
                callback_data="restriction_cancel"
            )
        )

        bot.send_message(
            uid,
            f"<b>ПОЛЬЗОВАТЕЛЬ:</b> <code>{target_id}</code>\n"
            "Выберите тип ограничения.",
            parse_mode="HTML",
            reply_markup=markup
        )
        return

    # СНЯТИЕ ОГРАНИЧЕНИЯ

    if action == "restriction_remove_target":
        if not text.isdigit():
            bot.send_message(uid, "⚠️ Введите цифровой ID.")
            return

        target_id = int(text)
        waiting_for_admin_action.pop(uid, None)

        if remove_restrictions(target_id):
            log_admin_action(
                message,
                "Снял все ограничения",
                {"target_id": target_id}
            )

            bot.send_message(
                uid,
                f"✅ Ограничения пользователя {target_id} сняты."
            )

            try:
                bot.send_message(
                    target_id,
                    "🟢 Все ограничения на отправку жалоб, "
                    "вопросов и идей сняты."
                )
            except Exception:
                pass
        else:
            bot.send_message(uid, "ℹ️ У пользователя нет ограничений.")

        return

    # СВОЙ СРОК

    if action == "restriction_custom_hours":
        if not text.isdigit() or not (1 <= int(text) <= 8760):
            bot.send_message(
                uid,
                "⚠️ Укажите срок от 1 до 8760 часов."
            )
            return

        pending = pending_restrictions.get(uid)

        if not pending:
            waiting_for_admin_action.pop(uid, None)
            return

        pending["duration"] = int(text) * 3600
        waiting_for_admin_action[uid] = "restriction_reason"

        bot.send_message(
            uid,
            "📌 Отправьте причину ограничения.\n"
            "Для отмены напишите: отмена"
        )
        return

    # ПРИЧИНА ОГРАНИЧЕНИЯ

    if action == "restriction_reason":
        pending = pending_restrictions.get(uid)

        if not pending:
            waiting_for_admin_action.pop(uid, None)
            return

        target_id = pending["target_id"]
        scope = pending["scope"]
        duration = pending["duration"]
        reason = text[:500]

        until = apply_restriction(
            target_id,
            scope,
            duration,
            reason,
            uid
        )

        pending_restrictions.pop(uid, None)
        waiting_for_admin_action.pop(uid, None)

        log_admin_action(
            message,
            "Выдал ограничение",
            {
                "target_id": target_id,
                "scope": scope,
                "duration": duration,
                "reason": reason,
                "until": until
            }
        )

        scope_names = {
            "complaint": "Только жалобы",
            "question": "Только вопросы",
            "idea": "Только идеи",
            "both": "Жалобы и вопросы",
            "all": "Все обращения"
        }

        bot.send_message(
            uid,
            "✅ <b>ОГРАНИЧЕНИЕ ВЫДАНО</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"🆔 ID: <code>{target_id}</code>\n"
            f"🚫 Тип: {scope_names[scope]}\n"
            f"📌 Причина: {html.escape(reason)}\n"
            f"⏳ До: {format_timestamp(until)} МСК",
            parse_mode="HTML"
        )

        try:
            bot.send_message(
                target_id,
                "🔇 <b>ВАМ ВЫДАНО ОГРАНИЧЕНИЕ</b>\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                f"🚫 Тип: {scope_names[scope]}\n"
                f"📌 Причина: {html.escape(reason)}\n"
                f"⏳ До: {format_timestamp(until)} МСК\n\n"
                "После окончания срока возможность отправки "
                "соответствующих обращений восстановится автоматически.",
                parse_mode="HTML"
            )
        except Exception:
            pass

        return

    # УПРАВЛЕНИЕ РОЛЯМИ

    if not can_manage_staff(uid):
        waiting_for_admin_action.pop(uid, None)
        bot.send_message(uid, "⛔ Недостаточно прав.")
        return

    if not re.fullmatch(r"@?[A-Za-z0-9_]{5,32}", text):
        bot.send_message(
            uid,
            "⚠️ Неверный username.\n"
            "Пример: @username"
        )
        return

    target_id = find_user(text)

    if target_id is None:
        bot.send_message(
            uid,
            "❌ Пользователь не найден.\n"
            "Он должен хотя бы один раз запустить бота через /start."
        )
        return

    if target_id in FORCED_PLAYERS:
        bot.send_message(
            uid,
            "⛔ Этот пользователь закреплён как обычный игрок."
        )
        waiting_for_admin_action.pop(uid, None)
        return

    waiting_for_admin_action.pop(uid, None)

    if action == "add":
        if target_id in admins_list:
            bot.send_message(uid, "У пользователя уже есть права.")
            return

        admins_list.add(target_id)
        save_roles()
        result = "Выдал права администратора"

    elif action == "del":
        if target_id in chiefs_list or target_id in techs_list:
            bot.send_message(uid, "⚠️ Нельзя снять права этим способом.")
            return

        if target_id not in admins_list:
            bot.send_message(uid, "Пользователь не администратор.")
            return

        admins_list.remove(target_id)
        save_roles()
        result = "Снял права администратора"

    elif action == "tech_add":
        techs_list.add(target_id)
        admins_list.add(target_id)
        save_roles()
        result = "Добавил в технический отдел"

    elif action == "tech_del":
        if target_id == OWNER_ID:
            bot.send_message(
                uid,
                "⛔ Нельзя удалить первоначальный технический аккаунт."
            )
            return

        if target_id not in techs_list:
            bot.send_message(uid, "Пользователь не в техотделе.")
            return

        techs_list.remove(target_id)

        if target_id not in chiefs_list:
            admins_list.discard(target_id)

        save_roles()
        result = "Удалил из технического отдела"

    elif action == "chief_add":
        chiefs_list.add(target_id)
        admins_list.add(target_id)
        save_roles()
        result = "Назначил главным создателем"

    elif action == "chief_del":
        if target_id not in chiefs_list:
            bot.send_message(uid, "Пользователь не главный создатель.")
            return

        if len(chiefs_list) <= 1:
            bot.send_message(
                uid,
                "⚠️ Нельзя удалить последнего главного создателя."
            )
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
        {"target_id": target_id}
    )

    bot.send_message(
        uid,
        f"✅ <b>{result}</b>\n"
        f"👤 {html.escape(get_name(target_id))}\n"
        f"🆔 <code>{target_id}</code>",
        parse_mode="HTML",
        reply_markup=staff_keyboard(uid)
    )

    try:
        bot.send_message(
            target_id,
            f"📢 Изменение должности!\n"
            f"Ваша новая роль: <b>{get_role(target_id)}</b>\n"
            "Отправьте /start.",
            parse_mode="HTML"
        )
    except Exception:
        pass


# ==========================================
# ОБРАЩЕНИЯ ИГРОКОВ
# ==========================================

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

    text = (message.text or "").strip()

    # ОТМЕНА

    if text.lower() == "отмена":
        waiting_for_player_action.pop(uid, None)
        player_menu(uid)
        return

    if text.lower() in ("/start", "/myrole", "/checkrole"):
        return

    if maintenance_mode:
        bot.send_message(
            uid,
            MAINTENANCE_TEXT,
            parse_mode="HTML"
        )
        return

    category = waiting_for_player_action.get(uid)

    if not category:
        bot.send_message(
            uid,
            "Сначала выберите действие в меню.",
            reply_markup=get_player_keyboard()
        )
        return

    restriction_types = {
        "ЖАЛОБА": "complaint",
        "ВОПРОС": "question",
        "ИДЕЯ": "idea"
    }

    restriction_type = restriction_types.get(category)

    if not restriction_type:
        waiting_for_player_action.pop(uid, None)
        return

    restriction = get_active_restriction(uid, restriction_type)

    if restriction:
        item = restriction[restriction_type]

        bot.send_message(
            uid,
            "🔇 <b>ОТПРАВКА ОБРАЩЕНИЙ ОГРАНИЧЕНА</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"📌 Причина: {html.escape(str(item.get('reason', 'Не указана')))}\n"
            f"⏳ Ограничение действует до: "
            f"{format_timestamp(item['until'])} МСК",
            parse_mode="HTML",
            reply_markup=get_player_keyboard()
        )

        waiting_for_player_action.pop(uid, None)
        return

    waiting_for_player_action.pop(uid, None)

    sender = html.escape(message.from_user.first_name or "Игрок")
    username = get_username(uid)

    categories = {
        "ЖАЛОБА": ("📝", "complaint"),
        "ВОПРОС": ("❓", "question"),
        "ИДЕЯ": ("💡", "idea")
    }

    icon, log_category = categories[category]

    content = (
        message.text
        or message.caption
        or f"[Вложение: {message.content_type}]"
    )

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

    try:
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
                f"{icon} <b>НОВОЕ ОБРАЩЕНИЕ: {category}</b>\n"
                f"{footer}",
                parse_mode="HTML",
                message_thread_id=COMPLAINTS_TOPIC_ID
            )

    except Exception as error:
        print("Ошибка отправки обращения:", error)

        bot.send_message(
            uid,
            "⚠️ Не удалось передать обращение администрации. "
            "Попробуйте немного позже.",
            reply_markup=get_player_keyboard()
        )
        return

    bot.send_message(
        uid,
        "━━━━━━━━━━━━━━━━━━━━\n"
        "✅ <b>ОБРАЩЕНИЕ ЗАРЕГИСТРИРОВАНО</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📌 Тип: {category}\n"
        "📨 Ваше сообщение передано администрации.\n\n"
        "Спасибо за обращение!",
        parse_mode="HTML",
        reply_markup=get_player_keyboard()
    )


# ==========================================
# ОТВЕТЫ АДМИНИСТРАЦИИ
# ==========================================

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

        bot.reply_to(
            message,
            "✉️ Ответ успешно доставлен игроку."
        )

    except Exception as error:
        bot.reply_to(
            message,
            f"❌ Ошибка доставки: {html.escape(str(error))}",
            parse_mode="HTML"
        )


# ==========================================
# ЗАПУСК
# ==========================================

if __name__ == "__main__":

    if not TOKEN or TOKEN == "ВСТАВЬ_НОВЫЙ_ТОКЕН":
        raise RuntimeError(
            "Укажите новый токен бота в переменной BOT_TOKEN."
        )

    Thread(target=run_web, daemon=True).start()

    print("================================")
    print("БОТ УСПЕШНО ЗАПУСКАЕТСЯ")
    print("Время: Москва (UTC+3)")
    print("Папка данных:", DATA_DIR)
    print("Главные создатели:", chiefs_list)
    print("Технический отдел:", techs_list)
    print("Администраторы:", admins_list)
    print("Принудительные игроки:", FORCED_PLAYERS)
    print("Технические работы:", maintenance_mode)
    print("================================")

    bot.infinity_polling(
        timeout=10,
        long_polling_timeout=5,
        skip_pending=True
    )
