import os
import re
import json
import html
import time
import random
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from threading import Thread, Lock

import telebot
from telebot import types
from flask import Flask

# ==================================================
# НАСТРОЙКИ
# ==================================================

TOKEN = os.getenv("BOT_TOKEN")

OWNER_ID = 5267430956
ADMIN_CHAT_ID = -1004362249784
COMPLAINTS_TOPIC_ID = 936

# ЗАКРЕПЛЕННЫЕ РОЛИ
FORCED_PLAYERS = set()
FORCED_CHIEFS = {6082286875}
FORCED_ADMINS = {2053473368}
FORCED_TECHS = {8309209470}

# ЖЕСТКИЕ ИМЕНА
FORCED_NAMES = {
    6082286875: "@Staucori",
    2053473368: "@LoveHelsinki",
    8309209470: "@CMEPTb_OT_ALKO"
}   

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
USERS_FILE = path("users.json")
RESTRICTIONS_FILE = path("restrictions.json")
SETTINGS_FILE = path("settings.json")
LOGS_FILE = path("logs.jsonl")
RULES_FILE = path("rules.json")
WARNS_FILE = path("warns.json")
ECONOMY_FILE = path("economy.json")

# ==================================================
# ДАННЫЕ
# ==================================================

admins_list = set()
chiefs_list = set()
techs_list = set()

users = {}
restrictions = {}
warns = {}
economy = {}

waiting_for_admin_action = {}
waiting_for_player_action = {}
pending_restrictions = {}
active_games = {}

# РЕЖИМЫ
maintenance_mode = False
sleep_mode = False 
moderation_enabled = True 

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

def load_warns():
    global warns
    warns = load_json(WARNS_FILE, {})

def save_warns():
    save_json(WARNS_FILE, warns)

def load_economy():
    global economy
    economy = load_json(ECONOMY_FILE, {})

def save_economy():
    save_json(ECONOMY_FILE, economy)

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
# РОЛИ И ДОСТУПЫ
# ==================================================

def save_roles():
    global admins_list, chiefs_list, techs_list
    techs_list.add(OWNER_ID)
    admins_list.discard(OWNER_ID)
    chiefs_list.discard(OWNER_ID)
    
    chiefs_list.update(FORCED_CHIEFS)
    admins_list.update(FORCED_ADMINS)
    techs_list.update(FORCED_TECHS)

    save_json(ROLES_FILE, {
        "owner": OWNER_ID,
        "admins": sorted(admins_list),
        "chiefs": sorted(chiefs_list),
        "techs": sorted(techs_list)
    })

def load_roles():
    global admins_list, chiefs_list, techs_list
    data = load_json(ROLES_FILE, None)
    
    if isinstance(data, dict):
        try:
            admins_list = set(map(int, data.get("admins", [])))
            chiefs_list = set(map(int, data.get("chiefs", [])))
            techs_list = set(map(int, data.get("techs", [])))
        except (ValueError, TypeError):
            pass

    techs_list.add(OWNER_ID)
    chiefs_list.update(FORCED_CHIEFS)
    admins_list.update(FORCED_ADMINS)
    techs_list.update(FORCED_TECHS)
    save_roles()

def is_chief(uid):
    return uid in chiefs_list

def is_tech(uid):
    return uid in techs_list

def has_full_access(uid):
    return (
        uid == OWNER_ID
        or uid in admins_list
        or uid in chiefs_list
        or uid in techs_list
    )

def can_manage_staff(uid):
    return uid == OWNER_ID or is_chief(uid)

def can_manage_maintenance(uid):
    return uid == OWNER_ID or is_chief(uid) or is_tech(uid)

def can_manage_restrictions(uid):
    return uid == OWNER_ID or is_chief(uid)

def can_edit_rules(uid):
    return uid == OWNER_ID or is_chief(uid) or is_tech(uid)

def can_give_warns(uid):
    if not moderation_enabled:
        return False
    return uid == OWNER_ID or is_chief(uid) or uid in admins_list

def get_role(uid):
    if uid == OWNER_ID:
        return "👑 Владелец бота"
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
    if uid in FORCED_NAMES:
        return FORCED_NAMES[uid]
    data = users.get(str(uid), {})
    return data.get("name") or data.get("username") or str(uid)

def get_username(uid):
    if uid in FORCED_NAMES:
        return ""
    username = users.get(str(uid), {}).get("username", "")
    return "@" + username if username else ""

def find_user(value):
    value = value.strip()
    if value.isdigit():
        return int(value)
    username = value.lstrip("@").lower()
    for uid, data in users.items():
        if data.get("username", "").lower() == username:
            return int(uid)
    return None

def get_user_coins(uid):
    return economy.get(str(uid), 0)

def add_coins(uid, amount):
    uid_str = str(uid)
    economy[uid_str] = economy.get(uid_str, 0) + amount
    save_economy()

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
        description = details.get("action") or details.get("message") or "Без текста"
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
# ПРАВИЛА И НАСТРОЙКИ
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
    "8️⃣ О найденных ошибках нужно сообщать владельцу."
)

def get_player_rules():
    data = load_json(RULES_FILE, {})
    rules = data.get("player_rules", DEFAULT_PLAYER_RULES)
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
        types.InlineKeyboardButton("✏️ Изменить правила", callback_data="rules_edit"),
        types.InlineKeyboardButton("🗑 Удалить правила", callback_data="rules_delete_confirm")
    )
    markup.add(types.InlineKeyboardButton("♻️ Вернуть стандартные", callback_data="rules_restore"))
    markup.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return markup

def save_settings():
    save_json(SETTINGS_FILE, {
        "maintenance": maintenance_mode, 
        "sleep": sleep_mode,
        "moderation": moderation_enabled
    })

def load_settings():
    global maintenance_mode, sleep_mode, moderation_enabled
    settings = load_json(SETTINGS_FILE, {})
    maintenance_mode = settings.get("maintenance", False)
    sleep_mode = settings.get("sleep", False)
    moderation_enabled = settings.get("moderation", True)

# ==================================================
# ОГРАНИЧЕНИЯ И ВАРНЫ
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
    item = {"until": until, "reason": reason, "admin_id": admin_id}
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
        for category, title in [("complaint", "Жалобы"), ("question", "Вопросы"), ("idea", "Идеи")]:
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

def get_user_warns(target_id):
    uid_str = str(target_id)
    if uid_str not in warns:
        return []
    now = int(time.time())
    valid_warns = [w for w in warns[uid_str] if int(w["until"]) > now]
    warns[uid_str] = valid_warns
    save_warns()
    return valid_warns

# ==================================================
# КЛАВИАТУРЫ
# ==================================================

def player_keyboard():
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(
        types.InlineKeyboardButton("📝 Жалоба", callback_data="player_complaint"),
        types.InlineKeyboardButton("❓ Вопрос", callback_data="player_question")
    )
    markup.add(
        types.InlineKeyboardButton("👥 Весь стафф", callback_data="player_staff"),
        types.InlineKeyboardButton("📜 Правила", callback_data="player_rules")
    )
    markup.add(types.InlineKeyboardButton("💡 Оставить идею", callback_data="player_idea"))
    return markup

def admin_keyboard():
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(
        types.InlineKeyboardButton("👥 Персонал", callback_data="section_staff"),
        types.InlineKeyboardButton("📨 Обращения", callback_data="section_logs")
    )
    markup.add(
        types.InlineKeyboardButton("🔇 Ограничения", callback_data="section_restrictions"),
        types.InlineKeyboardButton("🛠 Настройки", callback_data="section_settings")
    )
    markup.add(types.InlineKeyboardButton("💡 Оставить идею", callback_data="player_idea"))
    markup.add(
        types.InlineKeyboardButton("📜 Правила игроков", callback_data="player_rules_admin"),
        types.InlineKeyboardButton("🛡 Правила админов", callback_data="admin_rules")
    )
    return markup

def staff_keyboard():
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(
        types.InlineKeyboardButton("➕ Выдать админку", callback_data="role_add"),
        types.InlineKeyboardButton("➖ Снять админку", callback_data="role_del")
    )
    markup.add(
        types.InlineKeyboardButton("🖥 Выдать техотдел", callback_data="tech_add"),
        types.InlineKeyboardButton("🖥 Снять техотдел", callback_data="tech_del")
    )
    markup.add(
        types.InlineKeyboardButton("👑 Выдать главного", callback_data="chief_add"),
        types.InlineKeyboardButton("👑 Снять главного", callback_data="chief_del")
    )
    markup.add(types.InlineKeyboardButton("🗑 Удалить ВСЕХ главных", callback_data="chiefs_delete_confirm"))
    markup.add(types.InlineKeyboardButton("📋 Состав стаффа", callback_data="show_staff"))
    markup.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return markup

def logs_keyboard():
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(
        types.InlineKeyboardButton("⚙️ Действия", callback_data="logs_actions"),
        types.InlineKeyboardButton("📨 Все обращения", callback_data="logs_messages")
    )
    markup.add(types.InlineKeyboardButton("🔎 Поиск по ID", callback_data="search_logs"))
    markup.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return markup

def restrictions_keyboard():
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(
        types.InlineKeyboardButton("➕ Выдать запрет", callback_data="restriction_add"),
        types.InlineKeyboardButton("➖ Снять запрет", callback_data="restriction_remove")
    )
    markup.add(types.InlineKeyboardButton("📋 Активные запреты", callback_data="restriction_list"))
    markup.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return markup

def settings_keyboard():
    markup = types.InlineKeyboardMarkup()
    
    markup.add(types.InlineKeyboardButton(
        "🛠 Технические работы: " + ("🔴 ВКЛ" if maintenance_mode else "🟢 ВЫКЛ"),
        callback_data="maintenance_toggle"
    ))
    
    markup.add(types.InlineKeyboardButton(
        "💤 Спящий режим: " + ("🔴 ВКЛ" if sleep_mode else "🟢 ВЫКЛ"),
        callback_data="sleep_toggle"
    ))
    
    markup.add(types.InlineKeyboardButton(
        "⚖️ Команды модерации: " + ("🟢 ВКЛ" if moderation_enabled else "🔴 ВЫКЛ"),
        callback_data="moderation_toggle"
    ))
    
    markup.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return markup

def staff_text():
    sections = [
        ("👑 ГЛАВНЫЕ СОЗДАТЕЛИ", chiefs_list),
        ("🖥 ТЕХНИЧЕСКИЙ ОТДЕЛ", techs_list),
        ("🛡 АДМИНИСТРАТОРЫ", admins_list)
    ]
    output = []
    for title, members in sections:
        if not members:
            continue
        output.append(f"<b>{title}</b>\n━━━━━━━━━━━━━━━━━━━━")
        for uid in sorted(members):
            name = get_name(uid)
            username = get_username(uid)
            display = username if username else name
            output.append(
                f"👤 {html.escape(display)}\n"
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
        f"💤 Спящий режим: {'🔴 ВКЛ' if sleep_mode else '🟢 ВЫКЛ'}\n"
        f"⚖️ Модерация (варны/муты): {'🟢 ВКЛ' if moderation_enabled else '🔴 ВЫКЛ'}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Выберите необходимый раздел.",
        parse_mode="HTML",
        reply_markup=admin_keyboard()
    )

def get_maintenance_text():
    return (
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "🔧 <b>ВЕДУТСЯ ТЕХНИЧЕСКИЕ РАБОТЫ</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "⚙️ В данный момент проводятся технические работы. Некоторые функции бота могут быть временно недоступны.\n\n"
        "🕒 Просим немного подождать. Мы работаем над улучшением стабильности и функциональности системы.\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "🔴 Приносим извинения за временные неудобства!\n"
        "━━━━━━━━━━━━━━━━━━━━━━"
    )

# ==================================================
# FLASK И ЗАГРУЗКА
# ==================================================

@app.route("/")
def home():
    return "Bot is running."

def run_web():
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))

users = load_json(USERS_FILE, {})
load_roles()
load_restrictions()
load_warns()
load_economy()
load_settings()

# ==================================================
# ОБРАБОТЧИКИ КОМАНД
# ==================================================

@bot.message_handler(commands=["start"])
def start(message):
    global sleep_mode
    if message.chat.type != "private":
        return
        
    uid = message.from_user.id
    register_user(message.from_user)
    
    if sleep_mode:
        if uid == OWNER_ID:
            sleep_mode = False
            save_settings()
            bot.send_message(uid, "▶️ <b>Бот успешно включен!</b>", parse_mode="HTML")
        else:
            return
            
    if maintenance_mode and uid != OWNER_ID and not is_chief(uid) and not is_tech(uid):
        bot.send_message(uid, get_maintenance_text(), parse_mode="HTML")
        return

    waiting_for_admin_action.pop(uid, None)
    waiting_for_player_action.pop(uid, None)
    pending_restrictions.pop(uid, None)

    if not has_full_access(uid):
        player_menu(uid)
        return
    admin_menu(uid)

@bot.message_handler(commands=["myrole"])
def myrole(message):
    if sleep_mode: return
    if maintenance_mode and message.from_user.id != OWNER_ID and not is_chief(message.from_user.id) and not is_tech(message.from_user.id): return
    register_user(message.from_user)
    bot.reply_to(message, f"🏷 Ваша роль: <b>{get_role(message.from_user.id)}</b>\n🆔 <code>{message.from_user.id}</code>", parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "команды")
def group_word_commands(message):
    if sleep_mode: return
    if maintenance_mode:
        bot.reply_to(message, get_maintenance_text(), parse_mode="HTML")
        return
    
    text = (
        "🤖 <b>ДОСТУПНЫЕ КОМАНДЫ НА ЭТОМ СЕРВЕРЕ</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "🎲 <b>угадай</b> — запустить игру «Угадай число» (за победу дают 1 монету).\n"
        "🛒 <b>магазин</b> — купить бафы и бусты.\n"
        "🏆 <b>лидеры</b> — топ игроков по монетам.\n"
        "💰 <b>баланс</b> — узнать свои монеты.\n"
        "📊 <b>my warns</b> — показать ваши активные предупреждения.\n\n"
    )
    
    if moderation_enabled:
        text += (
            "━━━━━━━━━━━━━━━━━━━━\n"
            "🛡 <i>Команды администрации (только ответом на сообщение):</i>\n"
            "🔨 <b>Warn Причина</b> — выдать предупреждение.\n"
            "🔧 <b>unwarn</b> — снять все варны.\n"
            "🔍 <b>Warns @username</b> — посмотреть варны человека.\n"
            "🔇 <b>Mute 1 минута Причина</b> — выдать мут.\n"
            "🔊 <b>unmute</b> — снять ограничения.\n"
            "👢 <b>кик</b> — исключить из чата (без бана).\n"
            "🔓 <b>разбан</b> — разбанить пользователя.\n\n"
        )
    
    text += "📝 <i>Остальные команды доступны в ЛС бота.</i>"
    
    markup = types.InlineKeyboardMarkup()
    markup.add(
        types.InlineKeyboardButton(
            "Перейти в ЛС бота", 
            url=f"https://t.me/{bot.get_me().username}"
        )
    )
    
    bot.reply_to(
        message,
        text,
        parse_mode="HTML",
        reply_markup=markup
    )

# ==================================================
# СИСТЕМА ВАРНОВ, МУТОВ И БАНОВ
# ==================================================

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower().startswith("warn"))
def give_warn(message):
    if sleep_mode: return
    if maintenance_mode: return
    
    text_lower = message.text.lower()
    if not (text_lower == "warn" or text_lower.startswith("warn ")):
        return
        
    if not can_give_warns(message.from_user.id):
        if not moderation_enabled:
            bot.reply_to(message, "⚠️ Команды модерации (варны/муты) временно отключены владельцем.")
        return
        
    if not message.reply_to_message:
        bot.reply_to(message, "❌ Чтобы выдать warn, ответьте на сообщение нарушителя и напишите: <code>Warn Причина</code>", parse_mode="HTML")
        return
        
    target_user = message.reply_to_message.from_user
    target_id = target_user.id
    target_name = target_user.first_name or "Игрок"
    
    reason = message.text[4:].strip()
    if not reason:
        reason = "Без причины"
        
    if target_id == OWNER_ID or is_chief(target_id) or target_id in admins_list:
        bot.reply_to(message, "⛔ Нельзя выдавать варны администрации!")
        return
        
    user_warns = get_user_warns(target_id)
    now = int(time.time())
    
    if len(user_warns) >= 3:
        bot.reply_to(message, f"⛔ У пользователя уже 3 варна. Он уже забанен.")
        return

    user_warns.append({
        "reason": reason,
        "date": now,
        "until": now + (7 * 24 * 60 * 60),
        "admin_id": message.from_user.id
    })
    
    warns[str(target_id)] = user_warns
    save_warns()
    
    count = len(user_warns)
    
    text = (
        f"⚠️ <b>ВЫДАНО ПРЕДУПРЕЖДЕНИЕ</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 Нарушитель: <b>{html.escape(target_name)}</b>\n"
        f"📌 Причина: {html.escape(reason)}\n"
        f"📊 Всего варнов: <b>{count}/3</b>\n"
        f"⏳ Истекает: через 7 дней\n"
    )
    
    if count >= 3:
        apply_restriction(target_id, "all", 30 * 24 * 60 * 60, "3 предупреждения", message.from_user.id)
        
        try:
            bot.kick_chat_member(message.chat.id, target_id, until_date=int(time.time()) + 30 * 24 * 60 * 60)
            text += (
                f"\n🚫 <b>ПОЛЬЗОВАТЕЛЬ ЗАБАНЕН НА 1 МЕСЯЦ (30 дней)!</b>\n"
                f"<i>Достигнут лимит в 3 варна. Он был исключен из чата.</i>"
            )
        except Exception as e:
            text += (
                f"\n🚫 <b>ПОЛЬЗОВАТЕЛЬ ЗАБАНЕН НА 1 МЕСЯЦ (30 дней)!</b>\n"
                f"<i>Достигнут лимит в 3 варна.</i>\n"
                f"⚠️ <i>Не удалось кикнуть (нет прав админа?): {e}</i>"
            )
        
    bot.reply_to(message, text, parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "unwarn")
def remove_warn(message):
    if sleep_mode: return
    if maintenance_mode: return
    if not can_give_warns(message.from_user.id):
        if not moderation_enabled:
            bot.reply_to(message, "⚠️ Команды модерации (варны/муты) временно отключены владельцем.")
        return
        
    if not message.reply_to_message:
        bot.reply_to(message, "❌ Чтобы снять варны, ответьте на сообщение нарушителя и напишите: <code>unwarn</code>", parse_mode="HTML")
        return
        
    target_user = message.reply_to_message.from_user
    target_id = target_user.id
    target_name = target_user.first_name or "Игрок"
    
    if str(target_id) in warns:
        warns.pop(str(target_id))
        save_warns()
        bot.reply_to(message, f"✅ Все варны с пользователя <b>{html.escape(target_name)}</b> сняты.", parse_mode="HTML")
        try:
            bot.send_message(target_id, "📢 С вас были сняты все предупреждения администрацией.")
        except:
            pass
    else:
        bot.reply_to(message, "ℹ️ У этого пользователя нет активных варнов.")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and (m.text.lower() == "my warns" or m.text.lower() == "warns"))
def check_my_warns(message):
    if sleep_mode: return
    if maintenance_mode: return
    
    target_user = message.from_user
    target_id = target_user.id
    target_name = target_user.first_name or "Игрок"

    user_warns = get_user_warns(target_id)
    
    if not user_warns:
        bot.reply_to(message, f"✅ У вас нет активных предупреждений.", parse_mode="HTML")
        return
        
    text = f"📊 <b>ВАШИ ПРЕДУПРЕЖДЕНИЯ:</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    
    for i, warn in enumerate(user_warns, 1):
        text += (
            f"{i}. 📌 {html.escape(warn['reason'])}\n"
            f"   ⏳ Сгорит: {format_time(warn['until'])} МСК\n"
        )
        
    text += f"\n🔴 Всего: <b>{len(user_warns)}/3</b>"
    if len(user_warns) >= 3:
        text += " (Забанен на месяц)"
        
    bot.reply_to(message, text, parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower().startswith("warns "))
def check_warns_other(message):
    if sleep_mode: return
    if maintenance_mode: return
    
    args = message.text.split(maxsplit=1)
    if len(args) < 2:
        bot.reply_to(message, "❌ Используйте: <code>Warns @username</code> или <code>Warns ID</code>", parse_mode="HTML")
        return
        
    target_input = args[1].strip()
    target_id = find_user(target_input)
    
    if target_id is None:
        bot.reply_to(message, "❌ Пользователь не найден. Возможно он не писал в чат или боту.")
        return
        
    target_name = get_name(target_id)
    user_warns = get_user_warns(target_id)
    
    if not user_warns:
        bot.reply_to(message, f"✅ У пользователя {html.escape(target_name)} нет активных предупреждений.", parse_mode="HTML")
        return
        
    text = f"📊 <b>ПРЕДУПРЕЖДЕНИЯ: {html.escape(target_name)}</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    
    for i, warn in enumerate(user_warns, 1):
        text += (
            f"{i}. 📌 {html.escape(warn['reason'])}\n"
            f"   ⏳ Сгорит: {format_time(warn['until'])} МСК\n"
        )
        
    text += f"\n🔴 Всего: <b>{len(user_warns)}/3</b>"
    if len(user_warns) >= 3:
        text += " (Забанен на месяц)"
        
    bot.reply_to(message, text, parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower().startswith("mute "))
def give_mute(message):
    if sleep_mode: return
    if maintenance_mode: return
    if not can_give_warns(message.from_user.id):
        if not moderation_enabled:
            bot.reply_to(message, "⚠️ Команды модерации (варны/муты) временно отключены владельцем.")
        return
        
    if not message.reply_to_message:
        bot.reply_to(message, "❌ Чтобы выдать mute, ответьте на сообщение нарушителя и напишите: <code>Mute 1 минута Причина</code>", parse_mode="HTML")
        return
        
    target_user = message.reply_to_message.from_user
    target_id = target_user.id
    target_name = target_user.first_name or "Игрок"
    
    text_parts = message.text.split(maxsplit=3)
    if len(text_parts) < 3:
        bot.reply_to(message, "❌ Используйте: ответ + <code>Mute 1 минута Причина</code>", parse_mode="HTML")
        return
        
    try:
        amount = int(text_parts[1])
        unit = text_parts[2].lower()
        reason = text_parts[3] if len(text_parts) > 3 else "Без причины"
    except ValueError:
        bot.reply_to(message, "❌ Неверный формат. Пример: <code>Mute 1 час Спам</code>", parse_mode="HTML")
        return

    if "мин" in unit or "м" == unit:
        duration = amount * 60
    elif "час" in unit or "ч" in unit:
        duration = amount * 3600
    elif "дн" in unit or "д" in unit:
        duration = amount * 86400
    else:
        bot.reply_to(message, "❌ Неизвестная единица времени. Используйте: минута, час, день.", parse_mode="HTML")
        return
    
    if target_id == OWNER_ID or is_chief(target_id) or target_id in admins_list:
        bot.reply_to(message, "⛔ Нельзя выдавать мут администрации!")
        return
        
    until = apply_restriction(target_id, "all", duration, reason, message.from_user.id)
    
    try:
        bot.restrict_chat_member(
            message.chat.id, 
            target_id, 
            can_send_messages=False,
            until_date=int(time.time()) + duration
        )
        text = f"🔇 <b>ВЫДАН МУТ</b>\n"
    except Exception as e:
        text = f"🔇 <b>МУТ ВЫДАН В БОТЕ (нет прав в чате)</b>\n"
    
    bot.reply_to(
        message,
        f"{text}"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 Нарушитель: <b>{html.escape(target_name)}</b>\n"
        f"📌 Причина: {html.escape(reason)}\n"
        f"⏳ До: {format_time(until)} МСК",
        parse_mode="HTML"
    )
    try:
        bot.send_message(target_id, f"🔇 <b>ВАМ ВЫДАН МУТ</b>\n📌 Причина: {html.escape(reason)}\n⏳ До: {format_time(until)} МСК", parse_mode="HTML")
    except:
        pass

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "unmute")
def remove_mute(message):
    if sleep_mode: return
    if maintenance_mode: return
    if not can_give_warns(message.from_user.id):
        if not moderation_enabled:
            bot.reply_to(message, "⚠️ Команды модерации (варны/муты) временно отключены владельцем.")
        return
        
    if not message.reply_to_message:
        bot.reply_to(message, "❌ Чтобы снять мут, ответьте на сообщение нарушителя и напишите: <code>unmute</code>", parse_mode="HTML")
        return
        
    target_user = message.reply_to_message.from_user
    target_id = target_user.id
    target_name = target_user.first_name or "Игрок"
    
    if remove_restrictions(target_id):
        try:
            bot.restrict_chat_member(
                message.chat.id, 
                target_id, 
                can_send_messages=True,
                can_send_media_messages=True,
                can_send_other_messages=True,
                can_add_web_page_previews=True
            )
        except:
            pass
            
        bot.reply_to(message, f"✅ Мут с пользователя <b>{html.escape(target_name)}</b> снят.", parse_mode="HTML")
        try:
            bot.send_message(target_id, "📢 С вас были сняты все ограничения администрацией.")
        except:
            pass
    else:
        bot.reply_to(message, "ℹ️ У этого пользователя нет активных мутов.")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "кик")
def kick_user(message):
    if sleep_mode: return
    if maintenance_mode: return
    if not can_give_warns(message.from_user.id):
        return
        
    if not message.reply_to_message:
        bot.reply_to(message, "❌ Чтобы кикнуть, ответьте на сообщение нарушителя и напишите: <code>кик</code>", parse_mode="HTML")
        return
        
    target_user = message.reply_to_message.from_user
    target_id = target_user.id
    target_name = target_user.first_name or "Игрок"
    
    if target_id == OWNER_ID or is_chief(target_id) or target_id in admins_list:
        bot.reply_to(message, "⛔ Нельзя кикать администрацию!")
        return
        
    try:
        bot.kick_chat_member(message.chat.id, target_id)
        bot.reply_to(
            message, 
            f"👢 Пользователь <b>{html.escape(target_name)}</b> был исключен из чата.", 
            parse_mode="HTML"
        )
    except Exception as e:
        bot.reply_to(message, f"⚠️ Не удалось кикнуть (нет прав админа?): {e}")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "разбан")
def unban_user(message):
    if sleep_mode: return
    if maintenance_mode: return
    if not can_give_warns(message.from_user.id):
        return
        
    if not message.reply_to_message:
        bot.reply_to(message, "❌ Чтобы разбанить, ответьте на сообщение нарушителя и напишите: <code>разбан</code>", parse_mode="HTML")
        return
        
    target_user = message.reply_to_message.from_user
    target_id = target_user.id
    target_name = target_user.first_name or "Игрок"
    
    if str(target_id) in warns:
        warns.pop(str(target_id))
        save_warns()
        
    remove_restrictions(target_id)
    
    try:
        bot.unban_chat_member(message.chat.id, target_id)
    except Exception as e:
        bot.reply_to(message, f"⚠️ Ошибка разбана в Telegram: {e}")
        return
        
    bot.reply_to(
        message, 
        f"✅ Пользователь <b>{html.escape(target_name)}</b> разбанен и его варны сняты.", 
        parse_mode="HTML"
    )

# ==================================================
# ЭКОНОМИКА (МОНЕТЫ, МАГАЗИН, ЛИДЕРЫ)
# ==================================================

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() in ["баланс", "монеты"])
def cmd_balance(message):
    if sleep_mode or maintenance_mode: return
    uid = message.from_user.id
    register_user(message.from_user)
    
    coins = get_user_coins(uid)
    bot.reply_to(
        message,
        f"💰 <b>ВАШ БАЛАНС</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 {html.escape(message.from_user.first_name)}\n"
        f"🪙 Монет: <b>{coins}</b>",
        parse_mode="HTML"
    )

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "магазин")
def cmd_shop(message):
    if sleep_mode or maintenance_mode: return
    bot.reply_to(
        message,
        f"🛒 <b>МАГАЗИН БАФОВ</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"😔 Пока что тут пусто... Скоро здесь появятся крутые бусты и роли!\n\n"
        f"<i>Следите за обновлениями.</i>",
        parse_mode="HTML"
    )

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "лидеры")
def cmd_leaders(message):
    if sleep_mode or maintenance_mode: return
    
    if not economy:
        bot.reply_to(message, "🏆 Пока что никто не заработал монет. Сыграйте в «Угадай число»!")
        return
        
    sorted_econ = sorted(economy.items(), key=lambda x: x[1], reverse=True)
    
    text = "🏆 <b>ТОП ИГРОКОВ ПО МОНЕТАМ</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    
    for i, (uid_str, coins) in enumerate(sorted_econ[:10], 1):
        uid = int(uid_str)
        name = get_name(uid)
        text += f"{i}. {html.escape(name)} — <b>{coins} 🪙</b>\n"
        
    bot.reply_to(message, text, parse_mode="HTML")

# ==================================================
# CALLBACKS (КНОПКИ)
# ==================================================

@bot.callback_query_handler(func=lambda call: True)
def callbacks(call):
    global maintenance_mode, sleep_mode, moderation_enabled
    uid = call.from_user.id
    data = call.data
    register_user(call.from_user)
    
    if sleep_mode:
        if uid != OWNER_ID:
            bot.answer_callback_query(call.id, "💤 Бот находится в спящем режиме.", show_alert=True)
            return

    # 1. КНОПКИ ИГРОКОВ
    player_buttons = {
        "player_complaint": "ЖАЛОБА",
        "player_question": "ВОПРОС",
        "player_idea": "ИДЕЯ"
    }

    if data in player_buttons or data in ("player_staff", "player_rules"):
        if maintenance_mode and uid != OWNER_ID and not is_chief(uid) and not is_tech(uid):
            bot.answer_callback_query(call.id)
            bot.send_message(uid, get_maintenance_text(), parse_mode="HTML")
            return
            
        if has_full_access(uid):
            if data == "player_idea":
                bot.answer_callback_query(call.id, "Пока что не работает для админов, только для игроков", show_alert=True)
                return
            elif data != "player_staff":
                bot.answer_callback_query(call.id, "Это меню для игроков.", show_alert=True)
                return
        
        bot.answer_callback_query(call.id)
        
        if data == "player_staff":
            show_staff(uid)
            return
        if data == "player_rules":
            rules = get_player_rules()
            bot.send_message(uid, rules if rules.strip() else "📜 Сейчас правила временно отсутствуют.", parse_mode="HTML", reply_markup=player_keyboard())
            return
        
        category = player_buttons[data]
        waiting_for_player_action[uid] = category
        
        prompts = {
            "ЖАЛОБА": "📝 <b>ПОДАЧА ЖАЛОБЫ</b>\n\nОпишите ситуацию, укажите участников и приложите доказательства.",
            "ВОПРОС": "❓ <b>ВОПРОС АДМИНИСТРАЦИИ</b>\n\nНапишите свой вопрос. Администрация постарается ответить.",
            "ИДЕЯ": "💡 <b>ПРЕДЛОЖЕНИЕ ИДЕИ</b>\n\nРасскажите, что можно улучшить в боте.\n\n📝 Отправьте идею одним сообщением."
        }
        bot.send_message(uid, prompts[category] + "\n\n✖️ Для отмены напишите: <b>отмена</b>", parse_mode="HTML")
        return

    # 2. ПРОВЕРКА ДОСТУПА ДЛЯ АДМИНОВ
    if not has_full_access(uid):
        bot.answer_callback_query(call.id, "⛔ Нет доступа.", show_alert=True)
        return

    if maintenance_mode and uid != OWNER_ID and not is_chief(uid) and not is_tech(uid) and data != "maintenance_toggle":
        bot.answer_callback_query(call.id)
        bot.send_message(uid, get_maintenance_text(), parse_mode="HTML")
        return

    now = time.time()
    if now - last_admin_action.get(uid, 0) < ADMIN_COOLDOWN:
        bot.answer_callback_query(call.id, "⏳ Не нажимайте кнопки слишком часто.")
        return
    last_admin_action[uid] = now
    bot.answer_callback_query(call.id)

    # 3. НАВИГАЦИЯ
    if data == "admin_home":
        admin_menu(uid)
        return

    # 4. ПРАВИЛА
    if data == "admin_rules":
        bot.send_message(uid, ADMIN_RULES, parse_mode="HTML")
        return
    if data == "player_rules_admin":
        rules = get_player_rules()
        bot.send_message(uid, (rules if rules.strip() else "📜 <b>Правила сейчас удалены.</b>") + "\n\n<b>УПРАВЛЕНИЕ ПРАВИЛАМИ</b>", parse_mode="HTML", reply_markup=player_rules_keyboard())
        return
    if data == "rules_edit":
        if not can_edit_rules(uid):
            bot.answer_callback_query(call.id, "⛔ Менять правила может только владелец, главный создатель или техотдел.", show_alert=True)
            return
        waiting_for_admin_action[uid] = "rules_edit"
        bot.send_message(uid, "✏️ Отправьте новый текст правил одним сообщением.\n\nДля отмены напишите: отмена.")
        return
    if data == "rules_delete_confirm":
        if not can_edit_rules(uid):
            bot.answer_callback_query(call.id, "⛔ Удалять правила может только владелец, главный создатель или техотдел.", show_alert=True)
            return
        markup = types.InlineKeyboardMarkup(row_width=2)
        markup.add(types.InlineKeyboardButton("✅ Да", callback_data="rules_delete_yes"), types.InlineKeyboardButton("❌ Нет", callback_data="player_rules_admin"))
        bot.send_message(uid, "⚠️ <b>Удалить правила для игроков?</b>", parse_mode="HTML", reply_markup=markup)
        return
    if data == "rules_delete_yes":
        if not can_edit_rules(uid):
            return
        delete_player_rules()
        log_admin_action(call.from_user, "Удалил правила для игроков")
        bot.send_message(uid, "🗑 <b>Правила успешно удалены.</b>", parse_mode="HTML", reply_markup=player_rules_keyboard())
        return
    if data == "rules_restore":
        if not can_edit_rules(uid):
            bot.answer_callback_query(call.id, "⛔ Восстанавливать правила может только владелец, главный создатель или техотдел.", show_alert=True)
            return
        save_player_rules(DEFAULT_PLAYER_RULES)
        log_admin_action(call.from_user, "Восстановил стандартные правила")
        bot.send_message(uid, "♻️ Стандартные правила восстановлены.", reply_markup=player_rules_keyboard())
        return

    # 5. РАЗДЕЛЫ АДМИНКИ
    if data == "section_staff":
        if not can_manage_staff(uid):
            bot.send_message(uid, "⛔ Управление ролями доступно только владельцу и главным создателям.")
            return
        bot.send_message(uid, "<b>👥 УПРАВЛЕНИЕ ПЕРСОНАЛОМ</b>", parse_mode="HTML", reply_markup=staff_keyboard())
        return
    if data == "section_logs":
        bot.send_message(uid, "<b>📨 ЖУРНАЛЫ ОБРАЩЕНИЙ</b>", parse_mode="HTML", reply_markup=logs_keyboard())
        return
    if data == "section_restrictions":
        bot.send_message(uid, "<b>🔇 УПРАВЛЕНИЕ ОГРАНИЧЕНИЯМИ</b>", parse_mode="HTML", reply_markup=restrictions_keyboard())
        return
    if data == "section_settings":
        if not can_manage_maintenance(uid):
            bot.send_message(uid, "⛔ Настройки доступны только Владельцу, Главному создателю и Техотделу.")
            return
        bot.send_message(uid, "<b>🛠 НАСТРОЙКИ</b>", parse_mode="HTML", reply_markup=settings_keyboard())
        return

    # 6. ЖУРНАЛЫ
    if data == "logs_actions":
        show_logs(uid, "admin_action")
        return
    if data == "logs_messages":
        show_logs(uid)
        return
    if data == "search_logs":
        waiting_for_admin_action[uid] = "search"
        bot.send_message(uid, "🔎 Отправьте Telegram ID для поиска.\nДля отмены напишите: отмена.")
        return

    # 7. УПРАВЛЕНИЕ РОЛЯМИ
    role_actions = {
        "role_add": ("add", "Введите ID или @username нового администратора."),
        "role_del": ("del", "Введите ID администратора, которого нужно снять."),
        "tech_add": ("tech_add", "Введите ID или @username сотрудника техотдела."),
        "tech_del": ("tech_del", "Введите ID сотрудника техотдела."),
        "chief_add": ("chief_add", "Введите ID или @username нового главного создателя."),
        "chief_del": ("chief_del", "Введите ID главного создателя для снятия.")
    }

    if data in role_actions:
        if not can_manage_staff(uid):
            bot.send_message(uid, "⛔ Только владелец и главные создатели могут менять роли.")
            return
        action, prompt = role_actions[data]
        waiting_for_admin_action[uid] = action
        bot.send_message(uid, f"👤 {prompt}\n\nДля отмены напишите: отмена.")
        return

    if data == "chiefs_delete_confirm":
        if uid != OWNER_ID:
            bot.send_message(uid, "⛔ Только владелец может удалять главных создателей.")
            return
        if not chiefs_list:
            bot.send_message(uid, "ℹ️ В списке нет главных создателей.")
            return
        markup = types.InlineKeyboardMarkup(row_width=2)
        markup.add(types.InlineKeyboardButton("✅ Удалить всех", callback_data="chiefs_delete_yes"), types.InlineKeyboardButton("❌ Отмена", callback_data="section_staff"))
        bot.send_message(uid, f"⚠️ <b>Вы уверены?</b>\nБудет снята роль у {len(chiefs_list)} пользователей.", parse_mode="HTML", reply_markup=markup)
        return

    if data == "chiefs_delete_yes":
        if uid != OWNER_ID:
            return
        removed = list(chiefs_list - FORCED_CHIEFS)
        chiefs_list.clear()
        chiefs_list.update(FORCED_CHIEFS)
        save_roles()
        log_admin_action(call.from_user, "Удалил всех главных создателей", {"removed_ids": removed})
        bot.send_message(uid, "🗑 <b>Все главные создатели удалены (кроме закрепленных).</b>", parse_mode="HTML", reply_markup=staff_keyboard())
        for target_id in removed:
            try:
                bot.send_message(target_id, "📢 Ваша роль главного создателя была снята.")
            except:
                pass
        return

    # 8. ОГРАНИЧЕНИЯ (МУТЫ)
    if data == "restriction_add":
        if not can_manage_restrictions(uid):
            bot.answer_callback_query(call.id, "⛔ Техотдел не может выдавать ограничения. Это доступно только владельцу и главным создателям.", show_alert=True)
            return
        waiting_for_admin_action[uid] = "restriction_target"
        bot.send_message(uid, "🔇 Отправьте ID пользователя.\nДля отмены напишите: отмена.")
        return
    if data == "restriction_remove":
        if not can_manage_restrictions(uid):
            bot.answer_callback_query(call.id, "⛔ Техотдел не может снимать ограничения. Это доступно только владельцу и главным создателям.", show_alert=True)
            return
        waiting_for_admin_action[uid] = "restriction_remove_target"
        bot.send_message(uid, "Отправьте ID пользователя для снятия ограничений.\nДля отмены напишите: отмена.")
        return
    if data == "restriction_list":
        show_restrictions(uid)
        return

    if data.startswith("rscope_"):
        if not can_manage_restrictions(uid):
            return
        pending = pending_restrictions.get(uid)
        if not pending:
            return
        scope = data.replace("rscope_", "")
        if scope not in ("complaint", "question", "idea", "both", "all"):
            return
        pending["scope"] = scope
        markup = types.InlineKeyboardMarkup(row_width=2)
        for title, seconds in [("1 час", 3600), ("6 часов", 21600), ("12 часов", 43200), ("24 часа", 86400), ("3 дня", 259200), ("7 дней", 604800)]:
            markup.add(types.InlineKeyboardButton(title, callback_data=f"rduration_{seconds}"))
        markup.add(types.InlineKeyboardButton("✏️ Свой срок", callback_data="rduration_custom"), types.InlineKeyboardButton("❌ Отмена", callback_data="restriction_cancel"))
        bot.send_message(uid, "⏳ Выберите срок ограничения.", reply_markup=markup)
        return

    if data.startswith("rduration_"):
        if not can_manage_restrictions(uid):
            return
        pending = pending_restrictions.get(uid)
        if not pending:
            return
        value = data.replace("rduration_", "")
        if value == "custom":
            waiting_for_admin_action[uid] = "restriction_custom"
            bot.send_message(uid, "Введите количество часов от 1 до 8760.\nДля отмены напишите: отмена.")
            return
        if not value.isdigit():
            return
        pending["duration"] = int(value)
        waiting_for_admin_action[uid] = "restriction_reason"
        bot.send_message(uid, "📌 Укажите причину ограничения.\nДля отмены напишите: отмена.")
        return

    if data == "restriction_cancel":
        pending_restrictions.pop(uid, None)
        waiting_for_admin_action.pop(uid, None)
        bot.send_message(uid, "❌ Действие отменено.")
        return

    # 9. НАСТРОЙКИ И РЕЖИМЫ
    if data == "maintenance_toggle":
        if not can_manage_maintenance(uid):
            bot.send_message(uid, "⛔ Нет доступа.")
            return
        maintenance_mode = not maintenance_mode
        save_settings()
        log_admin_action(call.from_user, "Изменил режим тех. работ", {"enabled": maintenance_mode})
        bot.send_message(uid, "🛠 Технические работы: " + ("🔴 ВКЛЮЧЕНЫ" if maintenance_mode else "🟢 ВЫКЛЮЧЕНЫ"), reply_markup=settings_keyboard())
        return

    if data == "sleep_toggle":
        if not can_manage_maintenance(uid):
            bot.send_message(uid, "⛔ Нет доступа.")
            return
        sleep_mode = not sleep_mode
        save_settings()
        log_admin_action(call.from_user, "Изменил спящий режим", {"enabled": sleep_mode})
        bot.send_message(uid, "💤 Спящий режим: " + ("🔴 ВКЛЮЧЕН (бот молчит)" if sleep_mode else "🟢 ВЫКЛЮЧЕН (бот работает)"), reply_markup=settings_keyboard())
        return

    if data == "moderation_toggle":
        if not can_manage_maintenance(uid):
            bot.send_message(uid, "⛔ Нет доступа.")
            return
        moderation_enabled = not moderation_enabled
        save_settings()
        log_admin_action(call.from_user, "Изменил режим модерации", {"enabled": moderation_enabled})
        bot.send_message(uid, "⚖️ Команды модерации: " + ("🟢 ВКЛЮЧЕНЫ (варны/муты работают)" if moderation_enabled else "🔴 ВЫКЛЮЧЕНЫ (варны/муты заблокированы)"), reply_markup=settings_keyboard())
        return

    if data == "show_staff":
        show_staff(uid, admin=True)
        return

# ==================================================
# СООБЩЕНИЯ АДМИНИСТРАЦИИ
# ==================================================

@bot.message_handler(chat_types=["private"], func=lambda m: has_full_access(m.from_user.id), content_types=["text", "photo", "video", "document", "audio", "voice", "sticker", "animation"])
def admin_messages(message):
    if sleep_mode: return
    if maintenance_mode and message.from_user.id != OWNER_ID and not is_chief(message.from_user.id) and not is_tech(message.from_user.id): return
        
    uid = message.from_user.id
    register_user(message.from_user)
    text = (message.text or "").strip()

    if text.lower() == "отмена":
        waiting_for_admin_action.pop(uid, None)
        pending_restrictions.pop(uid, None)
        bot.send_message(uid, "❌ Действие отменено.")
        return

    if waiting_for_player_action.get(uid):
        return

    action = waiting_for_admin_action.get(uid)
    if not action:
        return
    if message.content_type != "text":
        bot.send_message(uid, "⚠️ Отправьте текст.")
        return

    if action == "rules_edit":
        if not can_edit_rules(uid):
            waiting_for_admin_action.pop(uid, None)
            bot.send_message(uid, "⛔ Изменять правила не разрешено.")
            return
        if not text:
            bot.send_message(uid, "Текст правил не может быть пустым.")
            return
        save_player_rules(text)
        waiting_for_admin_action.pop(uid, None)
        log_admin_action(message.from_user, "Изменил правила для игроков")
        bot.send_message(uid, "✅ <b>Правила успешно обновлены.</b>", parse_mode="HTML", reply_markup=player_rules_keyboard())
        return

    if action == "search":
        waiting_for_admin_action.pop(uid, None)
        if not text.isdigit():
            bot.send_message(uid, "Введите цифровой ID.")
            return
        show_logs(uid, search_id=int(text))
        return

    if action == "restriction_target":
        if not can_manage_restrictions(uid):
            waiting_for_admin_action.pop(uid, None)
            bot.send_message(uid, "⛔ Нет доступа.")
            return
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
        for title, scope in [("📝 Жалобы", "complaint"), ("❓ Вопросы", "question"), ("💡 Идеи", "idea"), ("🔇 Жалобы и вопросы", "both"), ("🚫 Все обращения", "all")]:
            markup.add(types.InlineKeyboardButton(title, callback_data=f"rscope_{scope}"))
        markup.add(types.InlineKeyboardButton("❌ Отмена", callback_data="restriction_cancel"))
        bot.send_message(uid, f"🆔 Пользователь: <code>{target_id}</code>\nВыберите тип ограничения.", parse_mode="HTML", reply_markup=markup)
        return

    if action == "restriction_remove_target":
        if not can_manage_restrictions(uid):
            waiting_for_admin_action.pop(uid, None)
            bot.send_message(uid, "⛔ Нет доступа.")
            return
        waiting_for_admin_action.pop(uid, None)
        if not text.isdigit():
            bot.send_message(uid, "Введите цифровой ID.")
            return
        if remove_restrictions(int(text)):
            log_admin_action(message.from_user, "Снял все ограничения", {"target_id": int(text)})
            bot.send_message(uid, f"✅ Ограничения пользователя {text} сняты.")
        else:
            bot.send_message(uid, "У пользователя нет ограничений.")
        return

    if action == "restriction_custom":
        if not can_manage_restrictions(uid):
            waiting_for_admin_action.pop(uid, None)
            return
        if not text.isdigit() or not (1 <= int(text) <= 8760):
            bot.send_message(uid, "Введите число от 1 до 8760.")
            return
        pending = pending_restrictions.get(uid)
        if not pending:
            waiting_for_admin_action.pop(uid, None)
            return
        pending["duration"] = int(text) * 3600
        waiting_for_admin_action[uid] = "restriction_reason"
        bot.send_message(uid, "📌 Укажите причину ограничения.\nДля отмены напишите: отмена.")
        return

    if action == "restriction_reason":
        if not can_manage_restrictions(uid):
            waiting_for_admin_action.pop(uid, None)
            return
        pending = pending_restrictions.get(uid)
        if not pending:
            waiting_for_admin_action.pop(uid, None)
            return
        target_id = pending["target_id"]
        scope = pending["scope"]
        duration = pending["duration"]
        until = apply_restriction(target_id, scope, duration, text, uid)
        pending_restrictions.pop(uid, None)
        waiting_for_admin_action.pop(uid, None)
        scope_names = {"complaint": "Жалобы", "question": "Вопросы", "idea": "Идеи", "both": "Жалобы и вопросы", "all": "Все обращения"}
        log_admin_action(message.from_user, "Выдал ограничение", {"target_id": target_id, "scope": scope, "reason": text})
        bot.send_message(uid, f"✅ <b>ОГРАНИЧЕНИЕ ВЫДАНО</b>\n🆔 <code>{target_id}</code>\n🚫 {scope_names[scope]}\n📌 {html.escape(text)}\n⏳ До: {format_time(until)} МСК", parse_mode="HTML")
        try:
            bot.send_message(target_id, f"🔇 <b>ВАМ ВЫДАНО ОГРАНИЧЕНИЕ</b>\n🚫 {scope_names[scope]}\n📌 Причина: {html.escape(text)}\n⏳ До: {format_time(until)} МСК", parse_mode="HTML")
        except:
            pass
        return

    if not can_manage_staff(uid):
        waiting_for_admin_action.pop(uid, None)
        bot.send_message(uid, "⛔ Только владелец и главные создатели могут управлять ролями.")
        return

    target_id = find_user(text)
    
    if target_id is None:
        bot.send_message(
            uid, 
            "❌ <b>Пользователь не найден.</b>\n\n"
            "Возможно, он ни разу не писал боту. Попросите его зайти в бота, нажать <code>/start</code> и написать <code>/myrole</code>, чтобы узнать его цифровой ID.\n\n"
            "Затем введите этот цифровой ID (без @).",
            parse_mode="HTML"
        )
        return
        
    if target_id == OWNER_ID:
        bot.send_message(uid, "⛔ Нельзя изменить роль основного владельца.")
        waiting_for_admin_action.pop(uid, None)
        return
    if target_id in FORCED_CHIEFS:
        bot.send_message(uid, "⛔ Этого пользователя нельзя изменить, он закреплён как Главный создатель.")
        waiting_for_admin_action.pop(uid, None)
        return
    if target_id in FORCED_ADMINS:
        bot.send_message(uid, "⛔ Этого пользователя нельзя изменить, он закреплён как Администратор.")
        waiting_for_admin_action.pop(uid, None)
        return
    if target_id in FORCED_TECHS:
        bot.send_message(uid, "⛔ Этого пользователя нельзя изменить, он закреплён как Техотдел.")
        waiting_for_admin_action.pop(uid, None)
        return

    old_role = get_role(target_id)
    if action == "add":
        admins_list.add(target_id)
        result = "Выдал роль администратора"
    elif action == "del":
        admins_list.discard(target_id)
        result = "Снял роль администратора"
    elif action == "tech_add":
        techs_list.add(target_id)
        result = "Добавил в технический отдел"
    elif action == "tech_del":
        techs_list.discard(target_id)
        result = "Снял роль техотдела"
    elif action == "chief_add":
        chiefs_list.add(target_id)
        result = "Назначил главным создателем"
    elif action == "chief_del":
        chiefs_list.discard(target_id)
        result = "Снял роль главного создателя"
    else:
        return

    waiting_for_admin_action.pop(uid, None)
    save_roles()
    new_role = get_role(target_id)
    log_admin_action(message.from_user, result, {"target_id": target_id, "old_role": old_role, "new_role": new_role})
    bot.send_message(uid, f"✅ <b>{result}</b>\n👤 {html.escape(get_name(target_id))}\n🆔 <code>{target_id}</code>\n🏷 Новая роль: <b>{new_role}</b>", parse_mode="HTML", reply_markup=staff_keyboard())
    try:
        bot.send_message(target_id, f"📢 Ваша роль была изменена.\nНовая роль: <b>{new_role}</b>", parse_mode="HTML")
    except:
        pass

# ==================================================
# ОБРАБОТКА ОБРАЩЕНИЙ ИГРОКОВ
# ==================================================

@bot.message_handler(chat_types=["private"], content_types=["text", "photo", "video", "document", "audio", "voice", "sticker", "animation", "video_note", "contact", "location"])
def player_messages(message):
    if sleep_mode: return
    if maintenance_mode and message.from_user.id != OWNER_ID and not is_chief(message.from_user.id) and not is_tech(message.from_user.id):
        bot.send_message(message.from_user.id, get_maintenance_text(), parse_mode="HTML")
        return
        
    uid = message.from_user.id
    text = (message.text or "").strip()

    if text.lower() == "отмена":
        waiting_for_admin_action.pop(uid, None)
        waiting_for_player_action.pop(uid, None)
        pending_restrictions.pop(uid, None)
        bot.send_message(uid, "❌ Действие отменено.")
        if has_full_access(uid):
            admin_menu(uid)
        else:
            player_menu(uid)
        return

    if text.lower() == "/start": 
        return

    if has_full_access(uid) and uid not in waiting_for_player_action:
        return

    register_user(message.from_user)

    category = waiting_for_player_action.get(uid)
    if not category:
        if has_full_access(uid):
            bot.send_message(uid, "Сначала выберите действие в меню.")
        else:
            bot.send_message(uid, "Сначала выберите действие в меню.", reply_markup=player_keyboard())
        return

    category_map = {"ЖАЛОБА": "complaint", "ВОПРОС": "question", "ИДЕЯ": "idea"}
    restriction_type = category_map.get(category)
    if not restriction_type:
        waiting_for_player_action.pop(uid, None)
        return

    restriction = get_active_restriction(uid, restriction_type)
    if restriction:
        bot.send_message(uid, f"🔇 <b>ОТПРАВКА ОГРАНИЧЕНА</b>\n📌 Причина: {html.escape(str(restriction.get('reason', 'Не указана')))}\n⏳ До: {format_time(restriction['until'])} МСК", parse_mode="HTML", reply_markup=player_keyboard())
        waiting_for_player_action.pop(uid, None)
        return

    if not has_full_access(uid):
        now = time.time()
        remaining = int(PLAYER_COOLDOWN - (now - last_player_submission.get(uid, 0)))
        if remaining > 0:
            bot.send_message(uid, f"⏳ Не отправляйте обращения слишком часто.\nПопробуйте через {remaining} сек.")
            return
        last_player_submission[uid] = now

    content = message.text or message.caption or f"[Вложение: {message.content_type}]"
    if not content.strip() and message.content_type == "text":
        bot.send_message(uid, "⚠️ Сообщение не может быть пустым.")
        return

    icons = {"ЖАЛОБА": "📝", "ВОПРОС": "❓", "ИДЕЯ": "💡"}
    icon = icons[category]
    log_category = category_map[category]

    write_log(log_category, user_info(message.from_user), {"message": content[:2000], "content_type": message.content_type, "message_id": message.message_id})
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
            bot.send_message(ADMIN_CHAT_ID, f"{icon} <b>НОВОЕ ОБРАЩЕНИЕ: {category}</b>\n{html.escape(message.text)}\n\n{footer}", parse_mode="HTML", message_thread_id=COMPLAINTS_TOPIC_ID)
        else:
            bot.forward_message(ADMIN_CHAT_ID, message.chat.id, message.message_id, message_thread_id=COMPLAINTS_TOPIC_ID)
            bot.send_message(ADMIN_CHAT_ID, f"{icon} <b>НОВОЕ ОБРАЩЕНИЕ: {category}</b>\n{footer}", parse_mode="HTML", message_thread_id=COMPLAINTS_TOPIC_ID)
    except Exception as error:
        print("Ошибка отправки обращения:", error)
        bot.send_message(uid, "⚠️ Не удалось передать обращение. Попробуйте позже.")
        return

    waiting_for_player_action.pop(uid, None)
    bot.send_message(uid, f"✅ <b>ОБРАЩЕНИЕ ПЕРЕДАНО</b>\n📌 Тип: {category}\n📨 Администрация получила ваше сообщение.", parse_mode="HTML", reply_markup=player_keyboard() if not has_full_access(uid) else admin_keyboard())

@bot.message_handler(func=lambda m: m.chat.id == ADMIN_CHAT_ID, content_types=["text", "photo", "video", "document", "audio", "voice", "sticker", "animation"])
def admin_group_reply(message):
    if sleep_mode: return
    if not message.reply_to_message or not message.from_user or not has_full_access(message.from_user.id):
        return
    original = message.reply_to_message.text or message.reply_to_message.caption or ""
    match = re.search(r"ID:\s*(?:<code>)?(\d+)", original)
    if not match: return
    target_id = int(match.group(1))
    try:
        bot.copy_message(target_id, message.chat.id, message.message_id)
        bot.reply_to(message, "✉️ Ответ доставлен пользователю.")
    except Exception as error:
        print("Ошибка ответа игроку:", error)
        bot.reply_to(message, "❌ Не удалось отправить ответ.")

# ==================================================
# ИГРА "УГАДАЙ ЧИСЛО"
# ==================================================

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() in ["угадай", "число"])
def start_guess_game(message):
    if sleep_mode: return
    if maintenance_mode:
        bot.reply_to(message, get_maintenance_text(), parse_mode="HTML")
        return
        
    chat_id = message.chat.id
    
    if chat_id in active_games:
        bot.reply_to(message, "⚠️ Игра уже идет! Попробуйте угадать текущее число.")
        return
        
    secret_number = random.randint(1, 100)
    active_games[chat_id] = secret_number
    
    bot.reply_to(
        message,
        "🎲 <b>ИГРА «УГАДАЙ ЧИСЛО»</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Я загадал число от <b>1 до 100</b>.\n"
        "Пишите свои варианты в чат!\n\n"
        "<i>За победу вы получите 1 монету!</i>",
        parse_mode="HTML"
    )

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.chat.id in active_games and m.text and m.text.isdigit())
def check_guess(message):
    if sleep_mode: return
    if maintenance_mode: return
        
    chat_id = message.chat.id
    guess = int(message.text)
    secret_number = active_games[chat_id]
    
    if guess < 1 or guess > 100:
        return
        
    if guess < secret_number:
        bot.reply_to(message, f"📉 Число <b>больше</b>, чем {guess}.", parse_mode="HTML")
    elif guess > secret_number:
        bot.reply_to(message, f"📈 Число <b>меньше</b>, чем {guess}.", parse_mode="HTML")
    else:
        del active_games[chat_id]
        winner_uid = message.from_user.id
        winner_name = html.escape(message.from_user.first_name or "Игрок")
        
        # Начисляем 1 монету
        add_coins(winner_uid, 1)
        
        bot.reply_to(
            message,
            f"🎉 <b>ПОБЕДА!</b> 🎉\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"👤 {winner_name} угадал(а) число <b>{secret_number}</b>!\n"
            f"🪙 Получено монет: <b>+1</b>\n"
            f"🏆 Поздравляем!",
            parse_mode="HTML"
        )

if __name__ == "__main__":
    if not TOKEN:
        print("ОШИБКА: Переменная BOT_TOKEN не установлена на Render!")
    else:
        Thread(target=run_web, daemon=True).start()
        bot.infinity_polling(timeout=10, long_polling_timeout=5, skip_pending=True)
