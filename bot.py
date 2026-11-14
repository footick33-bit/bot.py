
import os
import re
import json
import html
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from threading import Thread, Lock

import telebot
from telebot import types
from flask import Flask

# ==================================================
# НАСТРОЙКИ
# ===================================================
TOKEN = os.getenv("9027176899:AAFENGMTAR1RJ2ACZ4CiwuGSc81vJB5mLu4", "9027176899:AAFENGMTAR1RJ2ACZ4CiwuGSc81vJB5mLu4")

OWNER_ID = 5267430956
OWNER_USERNAME = "bb_narattives"

ADMIN_CHAT_ID = -1003924225569
COMPLAINTS_TOPIC_ID = 214

FORCED_PLAYERS = {9026071816}

MOSCOW_TZ = ZoneInfo("Europe/Moscow")

DATA_DIR = os.path.abspath(
    os.getenv("BOT_DATA_DIR", os.path.dirname(__file__))
)
os.makedirs(DATA_DIR, exist_ok=True)

bot = telebot.TeleBot(TOKEN)
app = Flask(__name__)

data_lock = Lock()
log_lock = Lock()

# Защита от частых действий
PLAYER_COOLDOWN = 60
ADMIN_COOLDOWN = 2

last_player_submission = {}
last_admin_action = {}

# ==================================================
# ФАЙЛЫ
# ==================================================

def path(name):
    return os.path.join(DATA_DIR, name)


ROLES_FILE = path("roles.json")
ADMINS_FILE = path("admins.json")
CHIEFS_FILE = path("chiefs.json")
TECHS_FILE = path("techs.json")
USERS_FILE = path("users.json")
RESTRICTIONS_FILE = path("restrictions.json")
SETTINGS_FILE = path("settings.json")
LOGS_FILE = path("logs.jsonl")

# ==================================================
# ДАННЫЕ
# ==================================================

admins_list = set()
chiefs_list = set()
techs_list = set()

users = {}
restrictions = {}

waiting_for_admin_action = {}
waiting_for_player_action = {}
pending_restrictions = {}

maintenance_mode = False


def load_json(filename, default):
    try:
        with open(filename, "r", encoding="utf-8") as file:
            return json.load(file)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return default


def save_json(filename, data):
    with data_lock:
        temporary = filename + ".tmp"

        with open(temporary, "w", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, indent=4)

        os.replace(temporary, filename)


# ==================================================
# ВРЕМЯ
# ==================================================

def current_time():
    return datetime.now(MOSCOW_TZ).strftime("%d.%m.%Y %H:%M")


def message_time(message):
    return datetime.fromtimestamp(
        message.date, timezone.utc
    ).astimezone(MOSCOW_TZ).strftime("%d.%m.%Y %H:%M")


def format_time(timestamp):
    return datetime.fromtimestamp(
        timestamp, MOSCOW_TZ
    ).strftime("%d.%m.%Y %H:%M")


# ==================================================
# РОЛИ
# ==================================================

def save_roles():
    global admins_list, chiefs_list, techs_list

    # Основной владелец всегда остаётся владельцем.
    techs_list.add(OWNER_ID)

    # Закреплённые игроки не могут иметь роли.
    for uid in FORCED_PLAYERS:
        admins_list.discard(uid)
        chiefs_list.discard(uid)
        techs_list.discard(uid)

    # Старшие должности автоматически имеют права админа.
    admins_list.update(chiefs_list)
    admins_list.update(techs_list)

    admins_list.discard(OWNER_ID)
    chiefs_list.discard(OWNER_ID)

    save_json(ROLES_FILE, {
        "owner": OWNER_ID,
        "admins": sorted(admins_list),
        "chiefs": sorted(chiefs_list),
        "techs": sorted(techs_list)
    })

    save_json(ADMINS_FILE, sorted(admins_list))
    save_json(CHIEFS_FILE, sorted(chiefs_list))
    save_json(TECHS_FILE, sorted(techs_list))


def load_roles():
    global admins_list, chiefs_list, techs_list

    data = load_json(ROLES_FILE, None)

    if isinstance(data, dict):
        try:
            admins_list = set(map(int, data.get("admins", [])))
            chiefs_list = set(map(int, data.get("chiefs", [])))
            techs_list = set(map(int, data.get("techs", [])))
        except (ValueError, TypeError):
            data = None

    if data is None:
        admins_list = set(map(int, load_json(ADMINS_FILE, [])))
        chiefs_list = set(map(int, load_json(CHIEFS_FILE, [])))
        techs_list = set(map(int, load_json(TECHS_FILE, [])))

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
    # Только владелец управляет всеми ролями.
    return uid == OWNER_ID


def can_manage_maintenance(uid):
    return uid == OWNER_ID or is_chief(uid) or is_tech(uid)


def get_role(uid):
    if uid == OWNER_ID:
        return "👑 Владелец бота"

    if uid in FORCED_PLAYERS:
        return "👤 Игрок"

    if is_chief(uid):
        return "👑 Главный создатель"

    if is_tech(uid):
        return "🖥 Технический отдел"

    if uid in admins_list:
        return "🛡 Администратор"

    return "👤 Игрок"


# ==================================================
# ПОЛЬЗОВАТЕЛИ
# ==================================================

def user_info(user):
    return {
        "id": user.id,
        "name": user.first_name or "Без имени",
        "username": user.username or ""
    }


def register_user(user):
    users[str(user.id)] = user_info(user)
    save_json(USERS_FILE, users)


def get_name(uid):
    return users.get(str(uid), {}).get("name", "Неизвестно")


def get_username(uid):
    username = users.get(str(uid), {}).get("username", "")
    return "@" + username if username else "Не указан"


def find_user(username):
    username = username.strip().lstrip("@").lower()

    for uid, data in users.items():
        if data.get("username", "").lower() == username:
            return int(uid)

    return None


# ==================================================
# ЖУРНАЛЫ
# ==================================================

def write_log(category, actor=None, details=None):
    entry = {
        "category": category,
        "date": current_time(),
        "actor": actor or {},
        "details": details or {}
    }

    with log_lock:
        with open(LOGS_FILE, "a", encoding="utf-8") as file:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")


def log_admin_action(user, action, details=None):
    write_log(
        "admin_action",
        user_info(user),
        {"action": action, **(details or {})}
    )


def get_logs(category=None, limit=40, search_id=None):
    if not os.path.exists(LOGS_FILE):
        return []

    result = []

    with log_lock:
        with open(LOGS_FILE, "r", encoding="utf-8") as file:
            lines = file.readlines()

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
    logs = get_logs(category, 40, search_id)

    if not logs:
        bot.send_message(uid, "📭 Записей пока нет.")
        return

    for entry in logs:
        actor = entry.get("actor", {})
        details = entry.get("details", {})

        names = {
            "admin_action": "⚙️ ДЕЙСТВИЕ АДМИНИСТРАЦИИ",
            "complaint": "📝 ЖАЛОБА",
            "question": "❓ ВОПРОС",
            "idea": "💡 ИДЕЯ"
        }

        title = names.get(entry.get("category"), "📋 СОБЫТИЕ")

        description = (
            details.get("action")
            or details.get("message")
            or "Без текста"
        )

        bot.send_message(
            uid,
            f"<b>{title}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"👤 {html.escape(str(actor.get('name', 'Неизвестно')))}\n"
            f"🆔 <code>{actor.get('id', '?')}</code>\n"
            f"📌 {html.escape(str(description))[:1000]}\n"
            f"🕒 {html.escape(str(entry.get('date', '?')))} МСК",
            parse_mode="HTML"
        )


# ==================================================
# ПРАВИЛА
# ==================================================

PLAYER_RULES = (
    "━━━━━━━━━━━━━━━━━━━━━━\n"
    "📜 <b>ПРАВИЛА ДЛЯ ИГРОКОВ</b>\n"
    "━━━━━━━━━━━━━━━━━━━━━━\n\n"
    "1️⃣ Не отправляйте одинаковые обращения несколько раз.\n\n"
    "2️⃣ Запрещено отправлять ложные жалобы и "
    "заведомо недостоверную информацию.\n\n"
    "3️⃣ Запрещено использовать жалобы и вопросы для спама.\n\n"
    "4️⃣ Не допускаются оскорбления, провокации "
    "и бессмысленные сообщения.\n\n"
    "5️⃣ Предложения по улучшению бота должны быть "
    "понятными и конструктивными.\n\n"
    "6️⃣ Уважайте администрацию и других участников.\n\n"
    "━━━━━━━━━━━━━━━━━━━━━━\n"
    "⚠️ <b>ЗА НАРУШЕНИЕ ПРАВИЛ</b>\n"
    "━━━━━━━━━━━━━━━━━━━━━━\n"
    "Администрация может вынести предупреждение "
    "или временно ограничить отправку обращений."
)

ADMIN_RULES = (
    "━━━━━━━━━━━━━━━━━━━━━━\n"
    "🛡 <b>ПРАВИЛА ДЛЯ АДМИНИСТРАЦИИ</b>\n"
    "━━━━━━━━━━━━━━━━━━━━━━\n\n"
    "1️⃣ Запрещено злоупотреблять административными "
    "командами и полномочиями.\n\n"
    "2️⃣ Запрещено выдавать и снимать роли без "
    "обоснованной причины.\n\n"
    "3️⃣ Запрещено выдавать ограничения пользователям "
    "из личной неприязни.\n\n"
    "4️⃣ Запрещено злоупотреблять командами управления "
    "и многократно запускать одно действие.\n\n"
    "5️⃣ Запрещено раскрывать личную информацию "
    "пользователей и внутренние данные администрации.\n\n"
    "6️⃣ Запрещено игнорировать обращения без причины.\n\n"
    "7️⃣ Администратор обязан сохранять спокойствие "
    "и соблюдать субординацию.\n\n"
    "8️⃣ При обнаружении ошибки или злоупотребления "
    "необходимо сообщить владельцу бота.\n\n"
    "━━━━━━━━━━━━━━━━━━━━━━\n"
    "⚠️ <b>ОТВЕТСТВЕННОСТЬ</b>\n"
    "━━━━━━━━━━━━━━━━━━━━━━\n"
    "За злоупотребление полномочиями владелец может "
    "вынести предупреждение, ограничить доступ "
    "или снять административную роль."
)

# ==================================================
# ТЕХНИЧЕСКИЕ РАБОТЫ
# ==================================================

def save_settings():
    save_json(SETTINGS_FILE, {
        "maintenance": maintenance_mode
    })


def load_settings():
    global maintenance_mode
    settings = load_json(SETTINGS_FILE, {})
    maintenance_mode = settings.get("maintenance", False)


# ==================================================
# ОГРАНИЧЕНИЯ
# ==================================================

def load_restrictions():
    global restrictions
    restrictions = load_json(RESTRICTIONS_FILE, {})


def get_active_restriction(uid, category):
    data = restrictions.get(str(uid))

    if not data:
        return None

    item = data.get(category)

    if not item:
        return None

    if int(item.get("until", 0)) <= int(time.time()):
        data.pop(category, None)

        if not data:
            restrictions.pop(str(uid), None)

        save_json(RESTRICTIONS_FILE, restrictions)
        return None

    return item


def apply_restriction(target_id, scope, duration, reason, admin_id):
    categories = {
        "complaint": ["complaint"],
        "question": ["question"],
        "idea": ["idea"],
        "both": ["complaint", "question"],
        "all": ["complaint", "question", "idea"]
    }

    until = int(time.time()) + duration

    item = {
        "until": until,
        "reason": reason,
        "admin_id": admin_id
    }

    restrictions.setdefault(str(target_id), {})

    for category in categories[scope]:
        restrictions[str(target_id)][category] = item.copy()

    save_json(RESTRICTIONS_FILE, restrictions)

    return until


def remove_restrictions(target_id):
    if str(target_id) not in restrictions:
        return False

    restrictions.pop(str(target_id))
    save_json(RESTRICTIONS_FILE, restrictions)

    return True


def show_restrictions(uid):
    result = []

    for target, data in restrictions.items():
        active = []

        for category, title in [
            ("complaint", "Жалобы"),
            ("question", "Вопросы"),
            ("idea", "Идеи")
        ]:
            item = data.get(category)

            if item and int(item["until"]) > int(time.time()):
                active.append((title, item["until"]))

        if active:
            result.append(
                f"👤 {html.escape(get_name(int(target)))}\n"
                f"🆔 <code>{target}</code>\n"
                f"🚫 {', '.join(x[0] for x in active)}\n"
                f"⏳ До: {format_time(max(x[1] for x in active))} МСК"
            )

    if not result:
        bot.send_message(uid, "🟢 Активных ограничений нет.")
        return

    bot.send_message(
        uid,
        "<b>🔇 АКТИВНЫЕ ОГРАНИЧЕНИЯ</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n" + "\n\n".join(result[:30]),
        parse_mode="HTML"
    )


# ==================================================
# КЛАВИАТУРЫ
# ==================================================

def player_keyboard():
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
        ),
        types.InlineKeyboardButton(
            "📜 Правила",
            callback_data="player_rules"
        )
    )

    return markup


def admin_keyboard():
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
            "📜 Правила игроков",
            callback_data="player_rules_admin"
        ),
        types.InlineKeyboardButton(
            "🛡 Правила админов",
            callback_data="admin_rules"
        )
    )

    return markup


def staff_keyboard():
    markup = types.InlineKeyboardMarkup(row_width=2)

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
            "🖥 Выдать техотдел",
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
            "📋 Состав стаффа",
            callback_data="show_staff"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "⬅️ Назад",
            callback_data="admin_home"
        )
    )

    return markup


def logs_keyboard():
    markup = types.InlineKeyboardMarkup(row_width=2)

    markup.add(
        types.InlineKeyboardButton(
            "⚙️ Действия",
            callback_data="logs_actions"
        ),
        types.InlineKeyboardButton(
            "📨 Все обращения",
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
            "⬅️ Назад",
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
            "⬅️ Назад",
            callback_data="admin_home"
        )
    )

    return markup


def settings_keyboard():
    markup = types.InlineKeyboardMarkup()

    markup.add(
        types.InlineKeyboardButton(
            "🛠 Технические работы: "
            + ("ВКЛ" if maintenance_mode else "ВЫКЛ"),
            callback_data="maintenance_toggle"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "⬅️ Назад",
            callback_data="admin_home"
        )
    )

    return markup


# ==================================================
# СОСТАВ СТАФФА
# ==================================================

def staff_text():
    sections = [
        ("👑 ГЛАВНЫЕ СОЗДАТЕЛИ", chiefs_list),
        ("🖥 ТЕХНИЧЕСКИЙ ОТДЕЛ", techs_list),
        ("🛡 АДМИНИСТРАТОРЫ", admins_list - chiefs_list - techs_list)
    ]

    output = []

    for title, members in sections:
        members = members - FORCED_PLAYERS

        if not members:
            continue

        output.append(
            f"<b>{title}</b>\n━━━━━━━━━━━━━━━━━━━━"
        )

        for uid in sorted(members):
            output.append(
                f"👤 {html.escape(get_name(uid))}\n"
                f"🔗 {html.escape(get_username(uid))}\n"
                f"🆔 <code>{uid}</code>"
            )

    return "\n\n".join(output) or "Состав пока пуст."


def show_staff(uid, admin=False):
    bot.send_message(
        uid,
        "<b>👥 СОСТАВ СТАФФА</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
        + staff_text(),
        parse_mode="HTML",
        reply_markup=staff_keyboard() if admin else player_keyboard()
    )


# ==================================================
# МЕНЮ
# ==================================================

def player_menu(uid):
    bot.send_message(
        uid,
        "<b>✨ ПРИЁМНАЯ АДМИНИСТРАЦИИ</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "📝 Жалоба — сообщить о нарушении.\n"
        "❓ Вопрос — задать вопрос администрации.\n"
        "💡 Идея — предложить улучшение бота.\n"
        "👥 Весь стафф — список сотрудников.\n"
        "📜 Правила — правила использования.",
        parse_mode="HTML",
        reply_markup=player_keyboard()
    )


def admin_menu(uid):
    bot.send_message(
        uid,
        "<b>⚙️ ЦЕНТР УПРАВЛЕНИЯ</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 {html.escape(get_name(uid))}\n"
        f"🏷 Роль: <b>{get_role(uid)}</b>\n"
        f"🕒 {current_time()} МСК\n"
        f"🛠 Технические работы: "
        f"{'🔴 ВКЛЮЧЕНЫ' if maintenance_mode else '🟢 ВЫКЛЮЧЕНЫ'}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Выберите необходимый раздел.",
        parse_mode="HTML",
        reply_markup=admin_keyboard()
    )


# ==================================================
# FLASK
# ==================================================

@app.route("/")
def home():
    return "Bot is running."


def run_web():
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 8080))
    )


# ==================================================
# ЗАГРУЗКА ДАННЫХ
# ==================================================

users = load_json(USERS_FILE, {})
load_roles()
load_restrictions()
load_settings()

# ==================================================
# START
# ==================================================

@bot.message_handler(commands=["start"])
def start(message):
    if message.chat.type != "private":
        return

    uid = message.from_user.id
    register_user(message.from_user)

    waiting_for_admin_action.pop(uid, None)
    waiting_for_player_action.pop(uid, None)
    pending_restrictions.pop(uid, None)

    if not has_full_access(uid):
        if maintenance_mode:
            bot.send_message(
                uid,
                "🔧 <b>ВЕДУТСЯ ТЕХНИЧЕСКИЕ РАБОТЫ</b>\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "Бот временно недоступен. Попробуйте позже.",
                parse_mode="HTML"
            )
            return

        player_menu(uid)
        return

    admin_menu(uid)


@bot.message_handler(commands=["myrole"])
def myrole(message):
    register_user(message.from_user)

    bot.reply_to(
        message,
        f"🏷 Ваша роль: <b>{get_role(message.from_user.id)}</b>\n"
        f"🆔 <code>{message.from_user.id}</code>",
        parse_mode="HTML"
    )


# ==================================================
# CALLBACKS
# ==================================================

@bot.callback_query_handler(func=lambda call: True)
def callbacks(call):
    global maintenance_mode

    uid = call.from_user.id
    data = call.data

    register_user(call.from_user)

    # Игроки

    player_buttons = {
        "player_complaint": "ЖАЛОБА",
        "player_question": "ВОПРОС",
        "player_idea": "ИДЕЯ"
    }

    if data in player_buttons or data in (
        "player_staff", "player_rules"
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
                "🔧 Сейчас проводятся технические работы."
            )
            return

        if data == "player_staff":
            show_staff(uid)
            return

        if data == "player_rules":
            bot.send_message(
                uid,
                PLAYER_RULES,
                parse_mode="HTML",
                reply_markup=player_keyboard()
            )
            return

        category = player_buttons[data]
        waiting_for_player_action[uid] = category

        prompts = {
            "ЖАЛОБА": (
                "📝 <b>ПОДАЧА ЖАЛОБЫ</b>\n\n"
                "Опишите ситуацию, укажите участников "
                "и приложите доказательства, если они есть."
            ),
            "ВОПРОС": (
                "❓ <b>ВОПРОС АДМИНИСТРАЦИИ</b>\n\n"
                "Напишите свой вопрос. Администрация "
                "постарается предоставить ответ."
            ),
            "ИДЕЯ": (
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                "💡 <b>ПРЕДЛОЖЕНИЕ ИДЕИ</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n\n"
                "Мы открыты к новым идеям и предложениям!\n\n"
                "Расскажите, какие функции вы хотели бы "
                "добавить в бота или что, по вашему мнению, "
                "можно улучшить в его работе.\n\n"
                "📨 Ваше предложение будет передано "
                "администрации на рассмотрение.\n\n"
                "📝 Отправьте свою идею одним сообщением."
            )
        }

        bot.send_message(
            uid,
            prompts[category] +
            "\n\n✖️ Для отмены напишите: <b>отмена</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━",
            parse_mode="HTML"
        )
        return

    # Защита административных кнопок от частого нажатия.

    if not has_full_access(uid):
        bot.answer_callback_query(
            call.id,
            "⛔ Нет доступа.",
            show_alert=True
        )
        return

    now = time.time()
    previous = last_admin_action.get(uid, 0)

    if now - previous < ADMIN_COOLDOWN:
        bot.answer_callback_query(
            call.id,
            "⏳ Не нажимайте кнопки слишком часто."
        )
        return

    last_admin_action[uid] = now
    bot.answer_callback_query(call.id)

    # Главное меню

    if data == "admin_home":
        admin_menu(uid)
        return

    # Правила

    if data == "admin_rules":
        bot.send_message(
            uid,
            ADMIN_RULES,
            parse_mode="HTML"
        )
        return

    if data == "player_rules_admin":
        bot.send_message(
            uid,
            PLAYER_RULES,
            parse_mode="HTML"
        )
        return

    # Разделы

    if data == "section_staff":
        if not can_manage_staff(uid):
            bot.send_message(uid, "⛔ Управление ролями доступно владельцу.")
            return

        bot.send_message(
            uid,
            "<b>👥 УПРАВЛЕНИЕ ПЕРСОНАЛОМ</b>",
            parse_mode="HTML",
            reply_markup=staff_keyboard()
        )
        return

    if data == "section_logs":
        bot.send_message(
            uid,
            "<b>📨 ЖУРНАЛЫ ОБРАЩЕНИЙ</b>",
            parse_mode="HTML",
            reply_markup=logs_keyboard()
        )
        return

    if data == "section_restrictions":
        bot.send_message(
            uid,
            "<b>🔇 УПРАВЛЕНИЕ ОГРАНИЧЕНИЯМИ</b>",
            parse_mode="HTML",
            reply_markup=restrictions_keyboard()
        )
        return

    if data == "section_settings":
        bot.send_message(
            uid,
            "<b>🛠 НАСТРОЙКИ</b>",
            parse_mode="HTML",
            reply_markup=settings_keyboard()
        )
        return

    # Журналы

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
            "🔎 Отправьте Telegram ID для поиска.\n"
            "Для отмены напишите: отмена."
        )
        return

    # Роли

    role_actions = {
        "role_add": ("add", "Введите username нового администратора."),
        "role_del": ("del", "Введите username администратора."),
        "tech_add": ("tech_add", "Введите username сотрудника техотдела."),
        "tech_del": ("tech_del", "Введите username сотрудника техотдела."),
        "chief_add": ("chief_add", "Введите username главного создателя."),
        "chief_del": ("chief_del", "Введите username главного создателя.")
    }

    if data in role_actions:
        if not can_manage_staff(uid):
            bot.send_message(uid, "⛔ Только владелец может менять роли.")
            return

        action, prompt = role_actions[data]
        waiting_for_admin_action[uid] = action

        bot.send_message(
            uid,
            f"👤 {prompt}\n\n"
            "Для отмены напишите: отмена."
        )
        return

    # Ограничения

    if data == "restriction_add":
        waiting_for_admin_action[uid] = "restriction_target"

        bot.send_message(
            uid,
            "🔇 Отправьте ID пользователя.\n"
            "Для отмены напишите: отмена."
        )
        return

    if data == "restriction_remove":
        waiting_for_admin_action[uid] = "restriction_remove_target"

        bot.send_message(
            uid,
            "Отправьте ID пользователя для снятия ограничений.\n"
            "Для отмены напишите: отмена."
        )
        return

    if data == "restriction_list":
        show_restrictions(uid)
        return

    if data.startswith("rscope_"):
        pending = pending_restrictions.get(uid)

        if not pending:
            bot.send_message(uid, "Заявка не найдена.")
            return

        scope = data.replace("rscope_", "")

        if scope not in (
            "complaint", "question", "idea", "both", "all"
        ):
            return

        pending["scope"] = scope

        markup = types.InlineKeyboardMarkup(row_width=2)

        for title, seconds in [
            ("1 час", 3600),
            ("6 часов", 21600),
            ("12 часов", 43200),
            ("24 часа", 86400),
            ("3 дня", 259200),
            ("7 дней", 604800)
        ]:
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
            ),
            types.InlineKeyboardButton(
                "❌ Отмена",
                callback_data="restriction_cancel"
            )
        )

        bot.send_message(
            uid,
            "⏳ Выберите срок ограничения.",
            reply_markup=markup
        )
        return

    if data.startswith("rduration_"):
        pending = pending_restrictions.get(uid)

        if not pending:
            bot.send_message(uid, "Заявка не найдена.")
            return

        value = data.replace("rduration_", "")

        if value == "custom":
            waiting_for_admin_action[uid] = "restriction_custom"
            bot.send_message(
                uid,
                "Введите количество часов от 1 до 8760.\n"
                "Для отмены напишите: отмена."
            )
            return

        if not value.isdigit():
            return

        pending["duration"] = int(value)
        waiting_for_admin_action[uid] = "restriction_reason"

        bot.send_message(
            uid,
            "📌 Укажите причину ограничения.\n"
            "Для отмены напишите: отмена."
        )
        return

    if data == "restriction_cancel":
        pending_restrictions.pop(uid, None)
        waiting_for_admin_action.pop(uid, None)
        bot.send_message(uid, "❌ Действие отменено.")
        return

    # Технические работы

    if data == "maintenance_toggle":
        if not can_manage_maintenance(uid):
            bot.send_message(uid, "⛔ Нет доступа.")
            return

        maintenance_mode = not maintenance_mode
        save_settings()

        log_admin_action(
            call.from_user,
            "Изменил режим технических работ",
            {"enabled": maintenance_mode}
        )

        bot.send_message(
            uid,
            "🛠 Технические работы: "
            + ("🔴 ВКЛЮЧЕНЫ" if maintenance_mode else "🟢 ВЫКЛЮЧЕНЫ"),
            reply_markup=settings_keyboard()
        )
        return

    if data == "show_staff":
        show_staff(uid, admin=True)
        return


# ==================================================
# СООБЩЕНИЯ АДМИНИСТРАЦИИ
# ==================================================

@bot.message_handler(
    chat_types=["private"],
    func=lambda m: has_full_access(m.from_user.id),
    content_types=[
        "text", "photo", "video", "document",
        "audio", "voice", "sticker", "animation"
    ]
)
def admin_messages(message):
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

    # Поиск журналов

    if action == "search":
        waiting_for_admin_action.pop(uid, None)

        if not text.isdigit():
            bot.send_message(uid, "Введите цифровой ID.")
            return

        show_logs(uid, search_id=int(text))
        return

    # Цель ограничения

    if action == "restriction_target":
        if not text.isdigit():
            bot.send_message(uid, "ID должен состоять из цифр.")
            return

        target_id = int(text)

        if has_full_access(target_id):
            bot.send_message(uid, "Нельзя ограничивать сотрудников стаффа.")
            return

        pending_restrictions[uid] = {"target_id": target_id}
        waiting_for_admin_action.pop(uid, None)

        markup = types.InlineKeyboardMarkup(row_width=1)

        options = [
            ("📝 Жалобы", "complaint"),
            ("❓ Вопросы", "question"),
            ("💡 Идеи", "idea"),
            ("🔇 Жалобы и вопросы", "both"),
            ("🚫 Все обращения", "all")
        ]

        for title, scope in options:
            markup.add(
                types.InlineKeyboardButton(
                    title,
                    callback_data=f"rscope_{scope}"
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
            f"🆔 Пользователь: <code>{target_id}</code>\n"
            "Выберите тип ограничения.",
            parse_mode="HTML",
            reply_markup=markup
        )
        return

    # Снятие ограничений

    if action == "restriction_remove_target":
        waiting_for_admin_action.pop(uid, None)

        if not text.isdigit():
            bot.send_message(uid, "Введите цифровой ID.")
            return

        target_id = int(text)

        if remove_restrictions(target_id):
            log_admin_action(
                message.from_user,
                "Снял все ограничения",
                {"target_id": target_id}
            )

            bot.send_message(
                uid,
                f"✅ Ограничения пользователя {target_id} сняты."
            )
        else:
            bot.send_message(uid, "У пользователя нет ограничений.")

        return

    # Свой срок

    if action == "restriction_custom":
        if not text.isdigit() or not (1 <= int(text) <= 8760):
            bot.send_message(uid, "Введите число от 1 до 8760.")
            return

        pending = pending_restrictions.get(uid)

        if not pending:
            waiting_for_admin_action.pop(uid, None)
            return

        pending["duration"] = int(text) * 3600
        waiting_for_admin_action[uid] = "restriction_reason"

        bot.send_message(
            uid,
            "📌 Укажите причину ограничения.\n"
            "Для отмены напишите: отмена."
        )
        return

    # Причина ограничения

    if action == "restriction_reason":
        pending = pending_restrictions.get(uid)

        if not pending:
            waiting_for_admin_action.pop(uid, None)
            return

        target_id = pending["target_id"]
        scope = pending["scope"]
        duration = pending["duration"]

        until = apply_restriction(
            target_id,
            scope,
            duration,
            text,
            uid
        )

        pending_restrictions.pop(uid, None)
        waiting_for_admin_action.pop(uid, None)

        scope_names = {
            "complaint": "Жалобы",
            "question": "Вопросы",
            "idea": "Идеи",
            "both": "Жалобы и вопросы",
            "all": "Все обращения"
        }

        log_admin_action(
            message.from_user,
            "Выдал ограничение",
            {
                "target_id": target_id,
                "scope": scope,
                "reason": text
            }
        )

        bot.send_message(
            uid,
            "✅ <b>ОГРАНИЧЕНИЕ ВЫДАНО</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"🆔 <code>{target_id}</code>\n"
            f"🚫 {scope_names[scope]}\n"
            f"📌 {html.escape(text)}\n"
            f"⏳ До: {format_time(until)} МСК",
            parse_mode="HTML"
        )

        try:
            bot.send_message(
                target_id,
                "🔇 <b>ВАМ ВЫДАНО ОГРАНИЧЕНИЕ</b>\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                f"🚫 {scope_names[scope]}\n"
                f"📌 Причина: {html.escape(text)}\n"
                f"⏳ До: {format_time(until)} МСК",
                parse_mode="HTML"
            )
        except Exception:
            pass

        return

    # Управление ролями

    if not can_manage_staff(uid):
        waiting_for_admin_action.pop(uid, None)
        bot.send_message(uid, "⛔ Только владелец может управлять ролями.")
        return

    if not re.fullmatch(r"@?[A-Za-z0-9_]{5,32}", text):
        bot.send_message(uid, "Введите корректный username.")
        return

    target_id = find_user(text)

    if target_id is None:
        bot.send_message(
            uid,
            "❌ Пользователь не найден. Он должен запустить бота через /start."
        )
        return

    if target_id == OWNER_ID:
        bot.send_message(
            uid,
            "⛔ Нельзя снять роль с основного владельца."
        )
        waiting_for_admin_action.pop(uid, None)
        return

    if target_id in FORCED_PLAYERS:
        bot.send_message(
            uid,
            "⛔ Этот аккаунт закреплён как обычный игрок."
        )
        waiting_for_admin_action.pop(uid, None)
        return

    waiting_for_admin_action.pop(uid, None)

    if action == "add":
        admins_list.add(target_id)
        result = "Выдал роль администратора"

    elif action == "del":
        admins_list.discard(target_id)
        chiefs_list.discard(target_id)
        techs_list.discard(target_id)
        result = "Снял все административные роли"

    elif action == "tech_add":
        techs_list.add(target_id)
        admins_list.add(target_id)
        result = "Добавил в технический отдел"

    elif action == "tech_del":
        techs_list.discard(target_id)
        result = "Снял роль технического отдела"

    elif action == "chief_add":
        chiefs_list.add(target_id)
        admins_list.add(target_id)
        result = "Назначил главным создателем"

    elif action == "chief_del":
        chiefs_list.discard(target_id)
        result = "Снял роль главного создателя"

    else:
        return

    save_roles()

    log_admin_action(
        message.from_user,
        result,
        {"target_id": target_id}
    )

    bot.send_message(
        uid,
        f"✅ <b>{result}</b>\n"
        f"👤 {html.escape(get_name(target_id))}\n"
        f"🆔 <code>{target_id}</code>\n"
        f"🏷 Новая роль: <b>{get_role(target_id)}</b>",
        parse_mode="HTML",
        reply_markup=staff_keyboard()
    )

    try:
        bot.send_message(
            target_id,
            f"📢 Ваша роль была изменена администрацией.\n"
            f"Новая роль: <b>{get_role(target_id)}</b>",
            parse_mode="HTML"
        )
    except Exception:
        pass


# ==================================================
# ОБРАБОТКА ОБРАЩЕНИЙ ИГРОКОВ
# ==================================================

@bot.message_handler(
    chat_types=["private"],
    content_types=[
        "text", "photo", "video", "document",
        "audio", "voice", "sticker", "animation",
        "video_note", "contact", "location"
    ]
)
def player_messages(message):
    uid = message.from_user.id

    if has_full_access(uid):
        return

    register_user(message.from_user)

    text = (message.text or "").strip()

    # Отмена

    if text.lower() == "отмена":
        waiting_for_player_action.pop(uid, None)
        player_menu(uid)
        return

    if text.lower() == "/start":
        return

    if maintenance_mode:
        bot.send_message(
            uid,
            "🔧 Сейчас проводятся технические работы."
        )
        return

    category = waiting_for_player_action.get(uid)

    if not category:
        bot.send_message(
            uid,
            "Сначала выберите действие в меню.",
            reply_markup=player_keyboard()
        )
        return

    category_map = {
        "ЖАЛОБА": "complaint",
        "ВОПРОС": "question",
        "ИДЕЯ": "idea"
    }

    restriction_type = category_map.get(category)

    if not restriction_type:
        waiting_for_player_action.pop(uid, None)
        return

    restriction = get_active_restriction(uid, restriction_type)

    if restriction:
        bot.send_message(
            uid,
            "🔇 <b>ОТПРАВКА ОБРАЩЕНИЙ ОГРАНИЧЕНА</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"📌 Причина: "
            f"{html.escape(str(restriction.get('reason', 'Не указана')))}\n"
            f"⏳ До: {format_time(restriction['until'])} МСК",
            parse_mode="HTML",
            reply_markup=player_keyboard()
        )

        waiting_for_player_action.pop(uid, None)
        return

    # Антиспам: не чаще одного обращения за 60 секунд.

    now = time.time()
    previous = last_player_submission.get(uid, 0)
    remaining = int(PLAYER_COOLDOWN - (now - previous))

    if remaining > 0:
        bot.send_message(
            uid,
            f"⏳ Не отправляйте обращения слишком часто.\n"
            f"Попробуйте через {remaining} сек."
        )
        return

    content = (
        message.text
        or message.caption
        or f"[Вложение: {message.content_type}]"
    )

    if not content.strip() and message.content_type == "text":
        bot.send_message(uid, "⚠️ Сообщение не может быть пустым.")
        return

    icons = {
        "ЖАЛОБА": "📝",
        "ВОПРОС": "❓",
        "ИДЕЯ": "💡"
    }

    icon = icons[category]
    log_category = category_map[category]

    write_log(
        log_category,
        user_info(message.from_user),
        {
            "message": content[:2000],
            "content_type": message.content_type,
            "message_id": message.message_id
        }
    )

    sender = html.escape(message.from_user.first_name or "Игрок")
    username = html.escape(get_username(uid))

    footer = (
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 Отправитель: <b>{sender}</b>\n"
        f"🔗 Username: {username}\n"
        f"🆔 ID: <code>{uid}</code>\n"
        f"🕒 Время МСК: <b>{message_time(message)}</b>"
    )

    try:
        if message.content_type == "text":
            bot.send_message(
                ADMIN_CHAT_ID,
                f"{icon} <b>НОВОЕ ОБРАЩЕНИЕ: {category}</b>\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                f"{html.escape(message.text)}\n\n"
                f"{footer}",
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
            "⚠️ Не удалось передать обращение. Попробуйте позже."
        )
        return

    last_player_submission[uid] = now
    waiting_for_player_action.pop(uid, None)

    bot.send_message(
        uid,
        "━━━━━━━━━━━━━━━━━━━━\n"
        "✅ <b>ОБРАЩЕНИЕ ПЕРЕДАНО</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📌 Тип: {category}\n"
        "📨 Администрация получила ваше сообщение.\n\n"
        "Спасибо за обращение!",
        parse_mode="HTML",
        reply_markup=player_keyboard()
    )


# ==================================================
# ОТВЕТЫ АДМИНИСТРАЦИИ
# ==================================================

@bot.message_handler(
    func=lambda m: m.chat.id == ADMIN_CHAT_ID,
    content_types=[
        "text", "photo", "video", "document",
        "audio", "voice", "sticker", "animation"
    ]
)
def admin_group_reply(message):
    if not message.reply_to_message:
        return

    if not message.from_user or not has_full_access(message.from_user.id):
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

        bot.reply_to(message, "✉️ Ответ доставлен пользователю.")

    except Exception as error:
        print("Ошибка ответа игроку:", error)
        bot.reply_to(message, "❌ Не удалось отправить ответ.")


# ==================================================
# ЗАПУСК
# ==================================================

if __name__ == "__main__":

    if not TOKEN or TOKEN == "ВСТАВЬ_НОВЫЙ_ТОКЕН":
        raise RuntimeError(
            "Установите BOT_TOKEN в настройках хостинга."
        )

    print("================================")
    print("БОТ ЗАПУСКАЕТСЯ")
    print("Владелец:", OWNER_ID)
    print("Главные создатели:", chiefs_list)
    print("Технический отдел:", techs_list)
    print("Администраторы:", admins_list)
    print("Технические работы:", maintenance_mode)
    print("================================")

    Thread(target=run_web, daemon=True).start()

    bot.infinity_polling(
        timeout=10,
        long_polling_timeout=5,
        skip_pending=True
    )
