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
# ==================================================

TOKEN = os.getenv("9027176899:AAFENGMTAR1RJ2ACZ4CiwuGSc81vJB5mLu4", "ВСТАВЬ_НОВЫЙ_ТОКЕН")

OWNER_ID = 5267430956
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
RULES_FILE = path("rules.json")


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
        with open(filename, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return default


def save_json(filename, data):
    with data_lock:
        temporary = filename + ".tmp"
        with open(temporary, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=4)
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

    techs_list.add(OWNER_ID)

    for uid in FORCED_PLAYERS:
        admins_list.discard(uid)
        chiefs_list.discard(uid)
        techs_list.discard(uid)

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

        admins_list -= chiefs_list
        admins_list -= techs_list

    admins_list.discard(OWNER_ID)
    chiefs_list.discard(OWNER_ID)
    techs_list.add(OWNER_ID)

    for uid in FORCED_PLAYERS:
        admins_list.discard(uid)
        chiefs_list.discard(uid)
        techs_list.discard(uid)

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


def find_user(value):
    value = value.strip()

    if value.isdigit():
        return int(value)

    username = value.lstrip("@").lower()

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
        with open(LOGS_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")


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
# ПРАВИЛА — СОХРАНЕНИЕ И УДАЛЕНИЕ
# ==================================================

DEFAULT_PLAYER_RULES = (
    "━━━━━━━━━━━━━━━━━━━━━━\n"
    "📜 <b>ПРАВИЛА ДЛЯ ИГРОКОВ</b>\n"
    "━━━━━━━━━━━━━━━━━━━━━━\n\n"
    "1️⃣ Не отправляйте одинаковые обращения несколько раз.\n\n"
    "2️⃣ Запрещено отправлять ложные жалобы.\n\n"
    "3️⃣ Запрещено использовать жалобы и вопросы для спама.\n\n"
    "4️⃣ Не допускаются оскорбления и провокации.\n\n"
    "5️⃣ Идеи должны быть понятными и конструктивными.\n\n"
    "6️⃣ Уважайте администрацию и других участников.\n\n"
    "━━━━━━━━━━━━━━━━━━━━━━\n"
    "⚠️ <b>ОТВЕТСТВЕННОСТЬ</b>\n"
    "За нарушения администрация может вынести "
    "предупреждение или временно ограничить отправку обращений."
)

ADMIN_RULES = (
    "━━━━━━━━━━━━━━━━━━━━━━\n"
    "🛡 <b>ПРАВИЛА ДЛЯ АДМИНИСТРАЦИИ</b>\n"
    "━━━━━━━━━━━━━━━━━━━━━━\n\n"
    "1️⃣ Запрещено злоупотреблять командами и полномочиями.\n\n"
    "2️⃣ Запрещено выдавать и снимать роли без причины.\n\n"
    "3️⃣ Запрещено выдавать ограничения из личной неприязни.\n\n"
    "4️⃣ Запрещено многократно запускать одно действие.\n\n"
    "5️⃣ Запрещено раскрывать личные данные пользователей.\n\n"
    "6️⃣ Запрещено игнорировать обращения без причины.\n\n"
    "7️⃣ Администратор обязан соблюдать спокойствие.\n\n"
    "8️⃣ О найденных ошибках нужно сообщать владельцу.\n\n"
    "━━━━━━━━━━━━━━━━━━━━━━\n"
    "⚠️ <b>ОТВЕТСТВЕННОСТЬ</b>\n"
    "Владелец может вынести предупреждение, ограничить доступ "
    "или снять административную роль."
)


def get_player_rules():
    data = load_json(RULES_FILE, {})
    rules = data.get("player_rules", DEFAULT_PLAYER_RULES)
    
    # Если правила удалены (пустая строка), возвращаем стандартные, чтобы кнопка работала
    if not rules or not rules.strip():
        return DEFAULT_PLAYER_RULES
        
    return rules


def save_player_rules(value):
    save_json(RULES_FILE, {"player_rules": value})


def delete_player_rules():
    save_player_rules("")


def player_rules_keyboard():
    markup = types.InlineKeyboardMarkup(row_width=2)

    markup.add(
        types.InlineKeyboardButton(
            "✏️ Изменить правила",
            callback_data="rules_edit"
        ),
        types.InlineKeyboardButton(
            "🗑 Удалить правила",
            callback_data="rules_delete_confirm"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "♻️ Вернуть стандартные",
            callback_data="rules_restore"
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
# ТЕХНИЧЕСКИЕ РАБОТЫ
# ==================================================

def save_settings():
    save_json(SETTINGS_FILE, {"maintenance": maintenance_mode})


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
            "📝 Жалоба", callback_data="player_complaint"
        ),
        types.InlineKeyboardButton(
            "❓ Вопрос", callback_data="player_question"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "💡 Предложить идею", callback_data="player_idea"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "👥 Весь стафф", callback_data="player_staff"
        ),
        types.InlineKeyboardButton(
            "📜 Правила", callback_data="player_rules"
        )
    )

    return markup


def admin_keyboard():
    markup = types.InlineKeyboardMarkup(row_width=2)

    markup.add(
        types.InlineKeyboardButton(
            "👥 Персонал", callback_data="section_staff"
        ),
        types.InlineKeyboardButton(
            "📨 Обращения", callback_data="section_logs"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "🔇 Ограничения", callback_data="section_restrictions"
        ),
        types.InlineKeyboardButton(
            "🛠 Настройки", callback_data="section_settings"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "📜 Правила игроков", callback_data="player_rules_admin"
        ),
        types.InlineKeyboardButton(
            "🛡 Правила админов", callback_data="admin_rules"
        )
    )

    return markup


def staff_keyboard():
    markup = types.InlineKeyboardMarkup(row_width=2)

    markup.add(
        types.InlineKeyboardButton(
            "➕ Выдать админку", callback_data="role_add"
        ),
        types.InlineKeyboardButton(
            "➖ Снять админку", callback_data="role_del"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "🖥 Выдать техотдел", callback_data="tech_add"
        ),
        types.InlineKeyboardButton(
            "🖥 Снять техотдел", callback_data="tech_del"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "👑 Выдать главного", callback_data="chief_add"
        ),
        types.InlineKeyboardButton(
            "👑 Снять главного", callback_data="chief_del"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "🗑 Удалить ВСЕХ главных", callback_data="chiefs_delete_confirm"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "📋 Состав стаффа", callback_data="show_staff"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "⬅️ Назад", callback_data="admin_home"
        )
    )

    return markup


def logs_keyboard():
    markup = types.InlineKeyboardMarkup(row_width=2)

    markup.add(
        types.InlineKeyboardButton(
            "⚙️ Действия", callback_data="logs_actions"
        ),
        types.InlineKeyboardButton(
            "📨 Все обращения", callback_data="logs_messages"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "🔎 Поиск по ID", callback_data="search_logs"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "⬅️ Назад", callback_data="admin_home"
        )
    )

    return markup


def restrictions_keyboard():
    markup = types.InlineKeyboardMarkup(row_width=2)

    markup.add(
        types.InlineKeyboardButton(
            "➕ Выдать запрет", callback_data="restriction_add"
        ),
        types.InlineKeyboardButton(
            "➖ Снять запрет", callback_data="restriction_remove"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "📋 Активные запреты", callback_data="restriction_list"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "⬅️ Назад", callback_data="admin_home"
        )
    )

    return markup


def settings_keyboard():
    markup = types.InlineKeyboardMarkup()

    markup.add(
        types.InlineKeyboardButton(
            "🛠 Технические работы: " +
            ("ВКЛ" if maintenance_mode else "ВЫКЛ"),
            callback_data="maintenance_toggle"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "⬅️ Назад", callback_data="admin_home"
        )
    )

    return markup


# ==================================================
# СОСТАВ СТАФФА
# ==================================================

def staff_text():
    sections = [
        ("👑 ГЛАВНЫЕ СОЗДАТЕЛИ", chiefs_list),
        ("🖥 ТЕХНИЧЕСКИЙ ОТДЕЛ", techs_list - {OWNER_ID}),
        ("🛡 АДМИНИСТРАТОРЫ", admins_list)
    ]

    output = []

    for title, members in sections:
        members = members - FORCED_PLAYERS

        if not members:
            continue

        output.append(f"<b>{title}</b>\n━━━━━━━━━━━━━━━━━━━━")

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
        "━━━━━━━━━━━━━━━━━━━━\n\n" + staff_text(),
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

    # --------------------------------------------------
    # КНОПКИ ИГРОКОВ
    # --------------------------------------------------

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
            rules = get_player_rules()

            if not rules.strip():
                bot.send_message(
                    uid,
                    "📜 Сейчас правила временно отсутствуют.",
                    reply_markup=player_keyboard()
                )
            else:
                bot.send_message(
                    uid,
                    rules,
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
                "Расскажите, какие функции вы хотели бы "
                "добавить в бота или что можно улучшить.\n\n"
                "📨 Ваше предложение будет передано администрации.\n\n"
                "📝 Отправьте идею одним сообщением."
            )
        }

        bot.send_message(
            uid,
            prompts[category] +
            "\n\n✖️ Для отмены напишите: <b>отмена</b>",
            parse_mode="HTML"
        )
        return

    # --------------------------------------------------
    # ПРОВЕРКА ДОСТУПА
    # --------------------------------------------------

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

    if data == "admin_home":
        admin_menu(uid)
        return

    # --------------------------------------------------
    # УПРАВЛЕНИЕ ПРАВИЛАМИ
    # --------------------------------------------------

    if data == "admin_rules":
        bot.send_message(
            uid,
            ADMIN_RULES,
            parse_mode="HTML"
        )
        return

    if data == "player_rules_admin":
        rules = get_player_rules()

        if rules.strip():
            text = rules
        else:
            text = "📜 <b>Правила сейчас удалены.</b>"

        bot.send_message(
            uid,
            text + "\n\n<b>УПРАВЛЕНИЕ ПРАВИЛАМИ</b>",
            parse_mode="HTML",
            reply_markup=player_rules_keyboard()
        )
        return

    if data == "rules_edit":
        waiting_for_admin_action[uid] = "rules_edit"

        bot.send_message(
            uid,
            "✏️ Отправьте новый текст правил одним сообщением.\n\n"
            "HTML-разметка Telegram поддерживается.\n"
            "Для отмены напишите: отмена."
        )
        return

    if data == "rules_delete_confirm":
        markup = types.InlineKeyboardMarkup(row_width=2)

        markup.add(
            types.InlineKeyboardButton(
                "✅ Да, удалить",
                callback_data="rules_delete_yes"
            ),
            types.InlineKeyboardButton(
                "❌ Нет",
                callback_data="player_rules_admin"
            )
        )

        bot.send_message(
            uid,
            "⚠️ <b>Удалить правила для игроков?</b>\n"
            "После удаления игроки увидят сообщение, "
            "что правила временно отсутствуют.",
            parse_mode="HTML",
            reply_markup=markup
        )
        return

    if data == "rules_delete_yes":
        if uid != OWNER_ID:
            bot.send_message(
                uid,
                "⛔ Удалять правила может только владелец."
            )
            return

        delete_player_rules()

        log_admin_action(
            call.from_user,
            "Удалил правила для игроков"
        )

        bot.send_message(
            uid,
            "🗑 <b>Правила успешно удалены.</b>",
            parse_mode="HTML",
            reply_markup=player_rules_keyboard()
        )
        return

    if data == "rules_restore":
        if uid != OWNER_ID:
            bot.send_message(
                uid,
                "⛔ Восстанавливать правила может только владелец."
            )
            return

        save_player_rules(DEFAULT_PLAYER_RULES)

        log_admin_action(
            call.from_user,
            "Восстановил стандартные правила"
        )

        bot.send_message(
            uid,
            "♻️ Стандартные правила восстановлены.",
            reply_markup=player_rules_keyboard()
        )
        return

    # --------------------------------------------------
    # РАЗДЕЛЫ
    # --------------------------------------------------

    if data == "section_staff":
        if not can_manage_staff(uid):
            bot.send_message(
                uid,
                "⛔ Управление ролями доступно владельцу."
            )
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

    # --------------------------------------------------
    # ЖУРНАЛЫ
    # --------------------------------------------------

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

    # --------------------------------------------------
    # УПРАВЛЕНИЕ РОЛЯМИ
    # --------------------------------------------------

    role_actions = {
        "role_add": (
            "add",
            "Введите ID или username нового администратора."
        ),
        "role_del": (
            "del",
            "Введите ID администратора, которого нужно снять."
        ),
        "tech_add": (
            "tech_add",
            "Введите ID или username сотрудника техотдела."
        ),
        "tech_del": (
            "tech_del",
            "Введите ID сотрудника техотдела."
        ),
        "chief_add": (
            "chief_add",
            "Введите ID или username нового главного создателя."
        ),
        "
