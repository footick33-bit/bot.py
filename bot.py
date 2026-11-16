import os
import re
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

FORCED_CHIEFS = {6082286875}
FORCED_ADMINS = {2053473368}
FORCED_TECHS = {8309209470}

FORCED_NAMES = {
    6082286875: "@Staucori",
    2053473368: "@LoveHelsinki",
    8309209470: "@CMEPTb_OT_ALKO"
}

MOSCOW_TZ = ZoneInfo("Europe/Moscow")

bot = telebot.TeleBot(TOKEN)
app = Flask(__name__)

data_lock = Lock()
log_lock = Lock()

PLAYER_COOLDOWN = 60
CASINO_COOLDOWN = 10

last_player_submission = {}
last_casino_action = {}

# ==================================================
# ДАННЫЕ (В ПАМЯТИ)
# ==================================================

admins_list = set()
chiefs_list = set()
techs_list = set()

users = {}
restrictions = {}
warns = {}
economy = {}

casino_boost_lvl = {}
vip_until = {}
free_bets = {}
active_casino_games = {}
active_mines = {}

waiting_for_admin_action = {}
waiting_for_player_action = {}
pending_restrictions = {}
active_games = {}

action_logs = []
message_logs = []

server_status = ""

maintenance_mode = False
sleep_mode = False 
moderation_enabled = True 
games_enabled = True

techs_list.add(OWNER_ID)
chiefs_list.update(FORCED_CHIEFS)
admins_list.update(FORCED_ADMINS)
techs_list.update(FORCED_TECHS)

# ==================================================
# ВРЕМЯ И УТИЛИТЫ
# ==================================================

def current_time():
    return datetime.now(MOSCOW_TZ).strftime("%d.%m.%Y %H:%M")

def message_time(message):
    return datetime.fromtimestamp(message.date, timezone.utc).astimezone(MOSCOW_TZ).strftime("%d.%m.%Y %H:%M")

def format_time(timestamp):
    return datetime.fromtimestamp(timestamp, MOSCOW_TZ).strftime("%d.%m.%Y %H:%M")

def is_chief(uid): return uid in chiefs_list
def is_tech(uid): return uid in techs_list
def has_full_access(uid): return (uid == OWNER_ID or uid in admins_list or uid in chiefs_list or uid in techs_list)
def can_manage_staff(uid): return uid == OWNER_ID or is_chief(uid)
def can_manage_maintenance(uid): return uid == OWNER_ID or is_chief(uid) or is_tech(uid)
def can_manage_restrictions(uid): return uid == OWNER_ID or is_chief(uid)
def can_edit_rules(uid): return uid == OWNER_ID or is_chief(uid) or is_tech(uid)
def can_manage_economy(uid): return uid == OWNER_ID or is_chief(uid)
def can_edit_status(uid): return uid == OWNER_ID or is_chief(uid) or is_tech(uid)
def can_give_warns(uid):
    if not moderation_enabled: return False
    return uid == OWNER_ID or is_chief(uid) or uid in admins_list

def get_role(uid):
    if uid == OWNER_ID: return "👑 Владелец бота"
    if is_chief(uid): return "👑 Главный создатель"
    if is_tech(uid): return "🖥 Технический отдел"
    if uid in admins_list: return "🛡 Администратор"
    return "👤 Игрок"

# ==================================================
# ПОЛЬЗОВАТЕЛИ
# ==================================================

def user_info(user):
    return {"id": user.id, "name": user.first_name or "Без имени", "username": user.username or ""}

def register_user(user):
    users[str(user.id)] = user_info(user)

def get_name(uid):
    if uid in FORCED_NAMES: return FORCED_NAMES[uid]
    data = users.get(str(uid), {})
    return data.get("name") or data.get("username") or "Игрок"

def get_username(uid):
    if uid in FORCED_NAMES: return ""
    username = users.get(str(uid), {}).get("username", "")
    return "@" + username if username else ""

def get_display_name(uid):
    username = get_username(uid)
    if username: return username
    return get_name(uid)

def find_user(value):
    value = value.strip()
    if value.isdigit(): return int(value)
    username = value.lstrip("@").lower()
    for uid, data in users.items():
        if data.get("username", "").lower() == username: return int(uid)
    return None

def get_user_coins(uid): return economy.get(str(uid), 0)

def add_coins(uid, amount):
    uid_str = str(uid)
    economy[uid_str] = max(0, economy.get(uid_str, 0) + amount)

# ==================================================
# ЛОГИ
# ==================================================

def add_log(category, text, admin_id=None):
    try:
        with log_lock:
            action_logs.append({"time": int(time.time()), "category": str(category), "text": str(text), "admin_id": admin_id})
            if len(action_logs) > 500: del action_logs[:-500]
    except Exception as e: print("Лог:", e)

def add_message_log(text):
    try:
        with log_lock:
            message_logs.append({"time": int(time.time()), "text": str(text)})
            if len(message_logs) > 500: del message_logs[:-500]
    except Exception as e: print("Лог обр:", e)

def show_logs(uid, category=None, search_id=None):
    try:
        with log_lock:
            source = message_logs if category == "messages" else action_logs
            if search_id is not None:
                items = [x for x in source if str(search_id) in str(x.get("text", ""))][-30:]
            else:
                items = list(source[-30:])
        if not items:
            bot.send_message(uid, "📭 Записей нет."); return
        title = "📨 ВСЕ ОБРАЩЕНИЯ" if category == "messages" else "⚙️ ЖУРНАЛ ДЕЙСТВИЙ"
        out = f"<b>{title}</b>\n━━━━━━━━━━━━━━━━━━━━\n"
        for x in reversed(items):
            out += f"🕒 {format_time(x['time'])} МСК\n{html.escape(str(x.get('text','')))}\n\n"
        bot.send_message(uid, out[:4000], parse_mode="HTML")
    except Exception as e:
        bot.send_message(uid, f"⚠️ Ошибка при показе логов: {html.escape(str(e))}")

# ==================================================
# ОГРАНИЧЕНИЯ И ВАРНЫ
# ==================================================

def get_active_restriction(uid, category):
    data = restrictions.get(str(uid))
    if not data: return None
    item = data.get(category)
    if not item: return None
    if int(item.get("until", 0)) <= int(time.time()):
        data.pop(category, None)
        if not data: restrictions.pop(str(uid), None)
        return None
    return item

def apply_restriction(target_id, scope, duration, reason, admin_id):
    categories = {"complaint": ["complaint"], "question": ["question"], "idea": ["idea"], "both": ["complaint", "question"], "all": ["complaint", "question", "idea"]}
    until = int(time.time()) + duration
    item = {"until": until, "reason": reason, "admin_id": admin_id}
    restrictions.setdefault(str(target_id), {})
    for category in categories[scope]:
        restrictions[str(target_id)][category] = item.copy()
    return until

def remove_restrictions(target_id):
    if str(target_id) not in restrictions: return False
    restrictions.pop(str(target_id))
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
            result.append(f"👤 {html.escape(get_display_name(int(target)))}\n🆔 <code>{target}</code>\n🚫 {', '.join(x[0] for x in active)}\n⏳ До: {format_time(max(x[1] for x in active))} МСК")
    if not result:
        bot.send_message(uid, "🟢 Активных ограничений нет."); return
    bot.send_message(uid, "<b>🔇 АКТИВНЫЕ ОГРАНИЧЕНИЯ</b>\n" + "\n\n".join(result[:30]), parse_mode="HTML")

def get_user_warns(target_id):
    uid_str = str(target_id)
    if uid_str not in warns: return []
    now = int(time.time())
    valid_warns = [w for w in warns[uid_str] if int(w["until"]) > now]
    warns[uid_str] = valid_warns
    return valid_warns

# ==================================================
# ПРАВИЛА
# ==================================================

DEFAULT_PLAYER_RULES = (
    "━━━━━━━━━━━━━━━━━━━━━━\n"
    "📜 <b>ПРАВИЛА ДЛЯ ИГРОКОВ</b>\n"
    "━━━━━━━━━━━━━━━━━━━━━━\n\n"
    "1️⃣ Не отправляйте одинаковые обращения.\n\n"
    "2️⃣ Запрещено отправлять ложные жалобы.\n\n"
    "3️⃣ Запрещено использовать жалобы для спама.\n\n"
    "4️⃣ Не допускаются оскорбления и провокации.\n\n"
    "5️⃣ Идеи должны быть конструктивными.\n\n"
    "6️⃣ Уважайте администрацию.\n\n"
    "━━━━━━━━━━━━━━━━━━━━━━\n"
    "⚠️ <b>ОТВЕТСТВЕННОСТЬ</b>\n"
    "За нарушения администрация может вынести предупреждение или ограничить отправку обращений."
)

ADMIN_RULES = (
    "━━━━━━━━━━━━━━━━━━━━━━\n"
    "🛡 <b>ПРАВИЛА ДЛЯ АДМИНИСТРАЦИИ</b>\n"
    "━━━━━━━━━━━━━━━━━━━━━━\n\n"
    "1️⃣ Запрещено злоупотреблять полномочиями.\n\n"
    "2️⃣ Запрещено выдавать роли без причины.\n\n"
    "3️⃣ Запрещено ограничивать из личной неприязни.\n\n"
    "4️⃣ Запрещено раскрывать личные данные.\n\n"
    "5️⃣ Администратор обязан соблюдать спокойствие.\n\n"
    "6️⃣ О найденных ошибках сообщать владельцу."
)

rules_data = {"player_rules": DEFAULT_PLAYER_RULES}

def get_player_rules(): return rules_data.get("player_rules", DEFAULT_PLAYER_RULES)
def save_player_rules(value): rules_data["player_rules"] = value

def player_rules_keyboard():
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(types.InlineKeyboardButton("✏️ Изменить", callback_data="rules_edit"), types.InlineKeyboardButton("🗑 Удалить", callback_data="rules_delete_confirm"))
    markup.add(types.InlineKeyboardButton("♻️ Стандартные", callback_data="rules_restore"))
    markup.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return markup

# ==================================================
# КЛАВИАТУРЫ
# ==================================================

def player_keyboard():
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(types.InlineKeyboardButton("📝 Жалоба", callback_data="player_complaint"), types.InlineKeyboardButton("❓ Вопрос", callback_data="player_question"))
    markup.add(types.InlineKeyboardButton("👥 Весь стафф", callback_data="player_staff"), types.InlineKeyboardButton("📜 Правила", callback_data="player_rules"))
    markup.add(types.InlineKeyboardButton("💡 Оставить идею", callback_data="player_idea"))
    return markup

def admin_keyboard():
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(types.InlineKeyboardButton("👥 Персонал", callback_data="section_staff"), types.InlineKeyboardButton("📨 Обращения", callback_data="section_logs"))
    markup.add(types.InlineKeyboardButton("🔇 Ограничения", callback_data="section_restrictions"), types.InlineKeyboardButton("🛠 Настройки", callback_data="section_settings"))
    markup.add(types.InlineKeyboardButton("🎮 Игровой режим", callback_data="games_toggle"))
    markup.add(types.InlineKeyboardButton("📜 Правила игроков", callback_data="player_rules_admin"), types.InlineKeyboardButton("🛡 Правила админов", callback_data="admin_rules"))
    markup.add(types.InlineKeyboardButton("📊 Статус сервера", callback_data="status_edit"))
    return markup

def staff_keyboard():
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(types.InlineKeyboardButton("➕ Админка", callback_data="role_add"), types.InlineKeyboardButton("➖ Админка", callback_data="role_del"))
    markup.add(types.InlineKeyboardButton("🖥 Техотдел", callback_data="tech_add"), types.InlineKeyboardButton("🖥 Техотдел", callback_data="tech_del"))
    markup.add(types.InlineKeyboardButton("👑 Главный", callback_data="chief_add"), types.InlineKeyboardButton("👑 Главный", callback_data="chief_del"))
    markup.add(types.InlineKeyboardButton("🗑 Удалить ВСЕХ главных", callback_data="chiefs_delete_confirm"))
    markup.add(types.InlineKeyboardButton("📋 Состав стаффа", callback_data="show_staff"))
    markup.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return markup

def logs_keyboard():
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(types.InlineKeyboardButton("⚙️ Действия", callback_data="logs_actions"), types.InlineKeyboardButton("📨 Обращения", callback_data="logs_messages"))
    markup.add(types.InlineKeyboardButton("🔎 Поиск по ID", callback_data="search_logs"))
    markup.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return markup

def restrictions_keyboard():
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(types.InlineKeyboardButton("➕ Запрет", callback_data="restriction_add"), types.InlineKeyboardButton("➖ Снять", callback_data="restriction_remove"))
    markup.add(types.InlineKeyboardButton("📋 Активные запреты", callback_data="restriction_list"))
    markup.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return markup

def settings_keyboard():
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton("🛠 Тех.работы: " + ("🔴 ВКЛ" if maintenance_mode else "🟢 ВЫКЛ"), callback_data="maintenance_toggle"))
    markup.add(types.InlineKeyboardButton("💤 Сон: " + ("🔴 ВКЛ" if sleep_mode else "🟢 ВЫКЛ"), callback_data="sleep_toggle"))
    markup.add(types.InlineKeyboardButton("⚖️ Модерация: " + ("🟢 ВКЛ" if moderation_enabled else "🔴 ВЫКЛ"), callback_data="moderation_toggle"))
    markup.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return markup

def games_keyboard():
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton("🎲 Угадай число: " + ("🟢 ВКЛ" if games_enabled else "🔴 ВЫКЛ"), callback_data="games_enable_toggle"))
    markup.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return markup

def casino_games_keyboard():
    m = types.InlineKeyboardMarkup(row_width=2)
    m.add(types.InlineKeyboardButton("🪙 Монетка", callback_data="cas_coin"), types.InlineKeyboardButton("🎲 Кубики", callback_data="cas_dice"))
    m.add(types.InlineKeyboardButton("🔢 Угадай число", callback_data="cas_num"), types.InlineKeyboardButton("💣 Минное поле", callback_data="cas_mines"))
    return m

def shop_keyboard():
    m = types.InlineKeyboardMarkup(row_width=1)
    m.add(types.InlineKeyboardButton("🎰 Буст казино (+шанс)", callback_data="shop_boost"))
    m.add(types.InlineKeyboardButton("💰 Множитель монет (1ч)", callback_data="shop_mult"))
    m.add(types.InlineKeyboardButton("🎁 Сундук удачи", callback_data="shop_chest"))
    m.add(types.InlineKeyboardButton("⭐ VIP статус (7 дней)", callback_data="shop_vip"))
    m.add(types.InlineKeyboardButton("🎟 Бесплатная ставка", callback_data="shop_freebet"))
    m.add(types.InlineKeyboardButton("👑 Бронирование сверхдержавы", callback_data="shop_empire"))
    return m

def staff_text():
    sections = [("👑 ГЛАВНЫЕ СОЗДАТЕЛИ", chiefs_list), ("🖥 ТЕХНИЧЕСКИЙ ОТДЕЛ", techs_list), ("🛡 АДМИНИСТРАТОРЫ", admins_list)]
    output = []
    for title, members in sections:
        if not members: continue
        output.append(f"<b>{title}</b>\n━━━━━━━━━━━━━━━━━━━━")
        for uid in sorted(members):
            output.append(f"👤 {html.escape(get_display_name(uid))}\n🆔 <code>{uid}</code>")
    return "\n\n".join(output) or "Состав пока пуст."

def show_staff(uid, admin=False):
    bot.send_message(uid, "<b>👥 СОСТАВ СТАФФА</b>\n" + staff_text(), parse_mode="HTML", reply_markup=staff_keyboard() if admin else player_keyboard())

def player_menu(uid):
    bot.send_message(uid, "<b>✨ ПРИЁМНАЯ АДМИНИСТРАЦИИ</b>\n📝 Жалоба — сообщить о нарушении.\n❓ Вопрос — задать вопрос.\n💡 Идея — предложить улучшение.\n👥 Весь стафф — список сотрудников.\n📜 Правила — правила использования.", parse_mode="HTML", reply_markup=player_keyboard())

def admin_menu(uid):
    bot.send_message(uid, f"<b>⚙️ ЦЕНТР УПРАВЛЕНИЯ</b>\n👤 {html.escape(get_display_name(uid))}\n🏷 Роль: <b>{get_role(uid)}</b>\n🕒 {current_time()} МСК\n📊 Статус: {html.escape(get_status_text())}", parse_mode="HTML", reply_markup=admin_keyboard())

def get_maintenance_text(): return "━━━━━━━━━━━━━━━━━━━━━━\n🔧 <b>ТЕХНИЧЕСКИЕ РАБОТЫ</b>\n━━━━━━━━━━━━━━━━━━━━━━\n\n⚙️ Бот временно недоступен. Попробуйте позже.\n\n━━━━━━━━━━━━━━━━━━━━━━"

# ==================================================
# СТАТУС
# ==================================================

def get_status_text():
    if server_status: return server_status
    if maintenance_mode: return "🔧 Ведутся технические работы"
    if sleep_mode: return "💤 Спящий режим"
    if not moderation_enabled: return "⚖️ Модерация отключена"
    if not games_enabled: return "🎮 Игры отключены"
    return "🟢 Сервер работает нормально"

def get_full_status():
    lines = [f"📊 <b>СТАТУС СЕРВЕРА</b>\n━━━━━━━━━━━━━━━━━━━━\n{html.escape(get_status_text())}"]
    lines.append(f"\n🛠 Тех. работы: {'🔴 ВКЛ' if maintenance_mode else '🟢 ВЫКЛ'}")
    lines.append(f"💤 Спящий режим: {'🔴 ВКЛ' if sleep_mode else '🟢 ВЫКЛ'}")
    lines.append(f"⚖️ Модерация: {'🟢 ВКЛ' if moderation_enabled else '🔴 ВЫКЛ'}")
    lines.append(f"🎮 Игры: {'🟢 ВКЛ' if games_enabled else '🔴 ВЫКЛ'}")
    lines.append(f"🕒 {current_time()} МСК")
    return "\n".join(lines)

# ==================================================
# FLASK
# ==================================================

@app.route("/")
def home(): return "Bot is running."

def run_web(): app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))

# ==================================================
# СТАРТ
# ==================================================

@bot.message_handler(commands=["start"])
def start(message):
    if message.chat.type != "private": return
    uid = message.from_user.id
    register_user(message.from_user)
    if sleep_mode and not (uid == OWNER_ID or is_chief(uid) or is_tech(uid)): return
    if maintenance_mode and not (uid == OWNER_ID or is_chief(uid) or is_tech(uid)):
        bot.send_message(uid, get_maintenance_text(), parse_mode="HTML"); return
    waiting_for_player_action.pop(uid, None)
    waiting_for_admin_action.pop(uid, None)
    if not has_full_access(uid): player_menu(uid)
    else: admin_menu(uid)

@bot.message_handler(commands=["myrole"])
def myrole(message):
    if sleep_mode: return
    if maintenance_mode and message.from_user.id != OWNER_ID and not is_chief(message.from_user.id) and not is_tech(message.from_user.id): return
    register_user(message.from_user)
    bot.reply_to(message, f"🏷 Ваша роль: <b>{get_role(message.from_user.id)}</b>\n🆔 <code>{message.from_user.id}</code>", parse_mode="HTML")

# ==================================================
# ЧАТ КОМАНДЫ
# ==================================================

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "команды")
def group_word_commands(message):
    if sleep_mode: return
    if maintenance_mode:
        bot.reply_to(message, "🔧 <b>ДОСТУПНЫЕ КОМАНДЫ</b>\n📊 <b>статус</b> — статус сервера.", parse_mode="HTML"); return
    text = (
        "🤖 <b>ДОСТУПНЫЕ КОМАНДЫ НА ЭТОМ СЕРВЕРЕ</b>\n"
        "🎲 <b>угадай</b> — запустить игру «Угадай число».\n"
        "🛒 <b>магазин</b> — купить бафы и бусты.\n"
        "🏆 <b>лидеры</b> — топ игроков по монетам.\n"
        "💰 <b>баланс</b> — узнать свои монеты.\n"
        "📊 <b>my warns</b> — показать предупреждения.\n"
        "📊 <b>статус</b> — статус сервера.\n"
        "🎰 <b>казино [сумма]</b> — сыграть в казино.\n\n"
    )
    text += (
        "💰 <b>выдать 10</b> — выдать монеты (ответом).\n"
        "💸 <b>отобрать 10</b> — отобрать монеты (ответом).\n\n"
    )
    if moderation_enabled:
        text += (
            "🛡 <i>Команды администрации:</i>\n"
            "🔨 <b>Warn Причина</b>\n"
            "🔧 <b>unwarn</b>\n"
            "🔍 <b>Warns @username</b>\n"
            "🔇 <b>Mute 1 минута Причина</b>\n"
            "🔊 <b>unmute</b>\n"
            "👢 <b>кик</b>\n"
            "🚫 <b>бан</b> / <b>бан 7 дней Причина</b>\n"
            "🔓 <b>разбан</b>\n\n"
        )
    text += "📝 <i>Остальные команды в ЛС бота.</i>"
    markup = types.InlineKeyboardMarkup()
    try: markup.add(types.InlineKeyboardButton("Перейти в ЛС", url=f"https://t.me/{bot.get_me().username}"))
    except: pass
    bot.reply_to(message, text, parse_mode="HTML", reply_markup=markup)

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "статус")
def cmd_status_chat(message):
    bot.reply_to(message, get_full_status(), parse_mode="HTML")

# ==================================================
# МОДЕРАЦИЯ В ЧАТЕ
# ==================================================

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and (m.text.lower() == "warn" or m.text.lower().startswith("warn ")))
def give_warn(message):
    if sleep_mode or maintenance_mode: return
    if not can_give_warns(message.from_user.id):
        if not moderation_enabled: bot.reply_to(message, "⚠️ Модерация отключена.")
        return
    if not message.reply_to_message:
        bot.reply_to(message, "❌ Ответьте на сообщение: <code>Warn Причина</code>", parse_mode="HTML"); return
    target_user = message.reply_to_message.from_user
    target_id = target_user.id
    target_name = target_user.first_name or "Игрок"
    register_user(target_user)
    reason = message.text[4:].strip() or "Без причины"
    if target_id == OWNER_ID or is_chief(target_id) or target_id in admins_list:
        bot.reply_to(message, "⛔ Нельзя выдавать варны администрации!"); return
    user_warns = get_user_warns(target_id)
    now = int(time.time())
    if len(user_warns) >= 3:
        bot.reply_to(message, "⛔ Уже 3 варна. Забанен."); return
    user_warns.append({"reason": reason, "date": now, "until": now + 7*24*60*60, "admin_id": message.from_user.id})
    warns[str(target_id)] = user_warns
    count = len(user_warns)
    add_log("warn", f"Варн {target_id} ({target_name}): {reason}. Всего {count}/3", message.from_user.id)
    text = f"⚠️ <b>ПРЕДУПРЕЖДЕНИЕ</b>\n👤 <b>{html.escape(target_name)}</b>\n📌 {html.escape(reason)}\n📊 {count}/3\n⏳ 7 дней\n"
    if count >= 3:
        apply_restriction(target_id, "all", 30*24*60*60, "3 предупреждения", message.from_user.id)
        try:
            bot.kick_chat_member(message.chat.id, target_id, until_date=int(time.time()) + 30*24*60*60)
            text += "\n🚫 <b>ЗАБАНЕН НА 30 ДНЕЙ!</b>"
        except Exception as e:
            text += f"\n🚫 <b>ЗАБАНЕН (в боте).</b>"
    bot.reply_to(message, text, parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "unwarn")
def remove_warn(message):
    if sleep_mode or maintenance_mode: return
    if not can_give_warns(message.from_user.id): return
    if not message.reply_to_message:
        bot.reply_to(message, "❌ Ответьте на сообщение: <code>unwarn</code>", parse_mode="HTML"); return
    target_id = message.reply_to_message.from_user.id
    if str(target_id) in warns:
        warns.pop(str(target_id))
        add_log("warn", f"Сняты варны с {target_id}", message.from_user.id)
        bot.reply_to(message, "✅ Варны сняты.")
    else: bot.reply_to(message, "ℹ️ Нет варнов.")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and (m.text.lower() == "my warns" or m.text.lower() == "warns"))
def check_my_warns(message):
    if sleep_mode or maintenance_mode: return
    uid = message.from_user.id
    register_user(message.from_user)
    user_warns = get_user_warns(uid)
    if not user_warns: bot.reply_to(message, "✅ Нет предупреждений."); return
    text = "📊 <b>ВАШИ ПРЕДУПРЕЖДЕНИЯ:</b>\n"
    for i, w in enumerate(user_warns, 1): text += f"{i}. {html.escape(w['reason'])}\n⏳ {format_time(w['until'])}\n"
    bot.reply_to(message, text, parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower().startswith("warns "))
def check_warns_other(message):
    if sleep_mode or maintenance_mode: return
    args = message.text.split(maxsplit=1)
    target_id = find_user(args[1].strip()) if len(args) > 1 else None
    if not target_id: bot.reply_to(message, "❌ Не найден."); return
    user_warns = get_user_warns(target_id)
    if not user_warns: bot.reply_to(message, f"✅ У {get_name(target_id)} нет варнов."); return
    text = f"📊 <b>ВАРНЫ: {html.escape(get_name(target_id))}</b>\n"
    for i, w in enumerate(user_warns, 1): text += f"{i}. {html.escape(w['reason'])}\n"
    bot.reply_to(message, text, parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower().startswith("mute "))
def give_mute(message):
    if sleep_mode or maintenance_mode: return
    if not can_give_warns(message.from_user.id): return
    if not message.reply_to_message:
        bot.reply_to(message, "❌ Ответьте: <code>Mute 1 минута Причина</code>", parse_mode="HTML"); return
    target_id = message.reply_to_message.from_user.id
    target_name = message.reply_to_message.from_user.first_name
    parts = message.text.split(maxsplit=3)
    if len(parts) < 3: return
    try:
        amount = int(parts[1]); unit = parts[2].lower()
        reason = parts[3] if len(parts) > 3 else "Без причины"
        if "мин" in unit or unit == "м": duration = amount * 60
        elif "час" in unit or "ч" in unit: duration = amount * 3600
        elif "дн" in unit or "д" in unit: duration = amount * 86400
        else: bot.reply_to(message, "❌ мин/час/дн"); return
    except: return
    if target_id == OWNER_ID or is_chief(target_id) or target_id in admins_list:
        bot.reply_to(message, "⛔ Нельзя мут администрации!"); return
    until = apply_restriction(target_id, "all", duration, reason, message.from_user.id)
    add_log("mute", f"Мут {target_id} ({target_name}) до {format_time(until)}: {reason}", message.from_user.id)
    try: bot.restrict_chat_member(message.chat.id, target_id, can_send_messages=False, until_date=int(time.time()) + duration)
    except: pass
    bot.reply_to(message, f"🔇 Мут <b>{html.escape(target_name)}</b> до {format_time(until)}\n📌 {html.escape(reason)}", parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "unmute")
def remove_mute(message):
    if sleep_mode or maintenance_mode: return
    if not can_give_warns(message.from_user.id): return
    if not message.reply_to_message: return
    target_id = message.reply_to_message.from_user.id
    if remove_restrictions(target_id):
        try: bot.restrict_chat_member(message.chat.id, target_id, can_send_messages=True, can_send_media_messages=True, can_send_other_messages=True, can_add_web_page_previews=True)
        except: pass
        bot.reply_to(message, "✅ Мут снят.")
    else: bot.reply_to(message, "ℹ️ Нет активного мута.")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "кик")
def kick_user(message):
    if sleep_mode or maintenance_mode: return
    if not can_give_warns(message.from_user.id): return
    if not message.reply_to_message: return
    target_id = message.reply_to_message.from_user.id
    if target_id in admins_list or target_id == OWNER_ID: return
    try:
        bot.kick_chat_member(message.chat.id, target_id)
        bot.reply_to(message, "👢 Кикнут.")
    except: pass

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and (m.text.lower() == "бан" or m.text.lower().startswith("бан ")))
def ban_user(message):
    if sleep_mode or maintenance_mode: return
    if not can_give_warns(message.from_user.id): return
    if not message.reply_to_message:
        bot.reply_to(message, "❌ Ответьте: <code>бан</code> или <code>бан 7 дней Причина</code>", parse_mode="HTML"); return
    target_id = message.reply_to_message.from_user.id
    if target_id in admins_list or target_id == OWNER_ID: return
    parts = message.text.split(maxsplit=3)
    dur = 0; reason = "Без причины"
    if len(parts) >= 3:
        try:
            amount = int(parts[1]); unit = parts[2].lower(); reason = parts[3] if len(parts) > 3 else reason
            if "мин" in unit: dur = amount * 60
            elif "час" in unit: dur = amount * 3600
            elif "дн" in unit: dur = amount * 86400
        except: pass
    try:
        if dur: bot.kick_chat_member(message.chat.id, target_id, until_date=int(time.time()) + dur)
        else: bot.kick_chat_member(message.chat.id, target_id)
        bot.reply_to(message, f"🚫 Забанен ({reason}).")
    except: pass

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "разбан")
def unban_user(message):
    if sleep_mode or maintenance_mode: return
    if not can_give_warns(message.from_user.id): return
    if not message.reply_to_message: return
    try:
        bot.unban_chat_member(message.chat.id, message.reply_to_message.from_user.id)
        bot.reply_to(message, "✅ Разбанен.")
    except: pass

# ==================================================
# ЭКОНОМИКА
# ==================================================

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower().startswith("выдать"))
def cmd_economy_add(message):
    if not can_manage_economy(message.from_user.id): return
    if not message.reply_to_message: return
    try:
        amount = int(message.text.split()[1])
        target_id = message.reply_to_message.from_user.id
        add_coins(target_id, amount)
        bot.reply_to(message, f"✅ Выдано {amount} 🪙")
    except: pass

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower().startswith("отобрать"))
def cmd_economy_remove(message):
    if not can_manage_economy(message.from_user.id): return
    if not message.reply_to_message: return
    try:
        amount = int(message.text.split()[1])
        target_id = message.reply_to_message.from_user.id
        add_coins(target_id, -amount)
        bot.reply_to(message, f"✅ Отобрано {amount} 🪙")
    except: pass

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() in ["баланс", "монеты"])
def cmd_balance(message):
    if sleep_mode or maintenance_mode: return
    uid = message.from_user.id
    register_user(message.from_user)
    bot.reply_to(message, f"💰 <b>БАЛАНС</b>: {get_user_coins(uid)} 🪙", parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "магазин")
def cmd_shop(message):
    if sleep_mode or maintenance_mode: return
    if not games_enabled: return bot.reply_to(message, "🎮 Игры отключены.")
    bot.reply_to(message, "🛒 <b>МАГАЗИН</b>\nВыберите товар:", parse_mode="HTML", reply_markup=shop_keyboard())

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "лидеры")
def cmd_leaders(message):
    if sleep_mode or maintenance_mode: return
    if not economy: return bot.reply_to(message, "🏆 Нет монет.")
    text = "🏆 <b>ЛИДЕРЫ</b>\n"
    for i, (uid_str, coins) in enumerate(sorted(economy.items(), key=lambda x: x[1], reverse=True)[:10], 1):
        text += f"{i}. {html.escape(get_display_name(int(uid_str)))} — {coins} 🪙\n"
    bot.reply_to(message, text, parse_mode="HTML")

# ==================================================
# КАЗИНО
# ==================================================

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower().startswith("казино"))
def cmd_casino(message):
    if sleep_mode: return
    if maintenance_mode: return
    if not games_enabled: return bot.reply_to(message, "🎮 Игры отключены.")
    uid = message.from_user.id
    register_user(message.from_user)
    now = time.time()
    if now - last_casino_action.get(uid, 0) < CASINO_COOLDOWN:
        return bot.reply_to(message, f"⏳ Ждите {int(CASINO_COOLDOWN - (now - last_casino_action.get(uid, 0)))} сек.")
    args = message.text.split()
    if len(args) < 2 or not args[1].isdigit():
        return bot.reply_to(message, "❌ Формат: <code>казино 100</code>", parse_mode="HTML")
    bet = int(args[1])
    if bet < 10: return bot.reply_to(message, "❌ Мин. ставка 10.")
    if get_user_coins(uid) < bet: return bot.reply_to(message, "❌ Мало монет.")
    last_casino_action[uid] = now
    add_coins(uid, -bet)
    active_casino_games[uid] = {"bet": bet, "chat_id": message.chat.id, "msg_id": message.message_id}
    bot.reply_to(message, f"🎰 Ставка <b>{bet}</b> принята. Отмена невозможна!\nВыберите игру:", parse_mode="HTML", reply_markup=casino_games_keyboard())

@bot.callback_query_handler(func=lambda call: call.data.startswith("cas_"))
def casino_callbacks(call):
    uid = call.from_user.id
    data = call.data
    game = active_casino_games.get(uid)
    if not game: return bot.answer_callback_query(call.id, "Игра окончена.", show_alert=True)
    bot.answer_callback_query(call.id)
    bet = game["bet"]
    boost = casino_boost_lvl.get(uid, 0)
    
    if data == "cas_coin":
        win = random.randint(1, 100) <= (50 + boost * 0.1)
        res = "🦅 Орёл" if random.random() < 0.5 else "🪙 Решка"
        if win: add_coins(uid, bet * 2)
        del active_casino_games[uid]
        bot.edit_message_text(f"🪙 Выпало: {res}\n{'🎉 Выигрыш ' + str(bet*2) if win else '😢 Проигрыш ' + str(bet)}", call.message.chat.id, call.message.message_id)
    
    elif data == "cas_dice":
        d1, d2 = random.randint(1, 6), random.randint(1, 6)
        sum_d = d1 + d2
        win = sum_d > 7
        if win: add_coins(uid, bet * 2)
        del active_casino_games[uid]
        bot.edit_message_text(f"🎲 Кубики: {d1} + {d2} = {sum_d}\n{'🎉 Победа! +' + str(bet*2) if win else '😢 Проигрыш (<= 7).'}", call.message.chat.id, call.message.message_id)
    
    elif data == "cas_num":
        game["secret"] = random.randint(1, 13)
        game["attempts"] = 4
        game["type"] = "num"
        bot.edit_message_text("🔢 Я загадал число от 1 до 13.\nНапишите ваш вариант в чат.", call.message.chat.id, call.message.message_id)
    
    elif data == "cas_mines":
        game["type"] = "mines"
        game["opened"] = []
        game["mines"] = random.sample(range(25), 5)
        game["win_sum"] = 0
        active_mines[uid] = game
        del active_casino_games[uid]
        draw_mines(call.message.chat.id, call.message.message_id, uid)

def draw_mines(chat_id, msg_id, uid):
    game = active_mines.get(uid)
    if not game: return
    kb = types.InlineKeyboardMarkup(row_width=5)
    btns = []
    for i in range(25):
        if i in game["opened"]:
            if i in game["mines"]: btns.append(types.InlineKeyboardButton("💣", callback_data="mine_skip"))
            else: btns.append(types.InlineKeyboardButton("✅", callback_data="mine_skip"))
        else: btns.append(types.InlineKeyboardButton("⬜", callback_data=f"mine_open_{i}"))
    
    for i in range(0, 25, 5): kb.add(*btns[i:i+5])
    if game["win_sum"] > 0: kb.add(types.InlineKeyboardButton(f"💰 Забрать {int(game['win_sum'])}", callback_data="mine_take"))
    
    try:
        bot.edit_message_text(f"💣 <b>МИННОЕ ПОЛЕ</b>\nСтавка: {game['bet']}\nНакоплено: {int(game['win_sum'])}\n", chat_id, msg_id, reply_markup=kb, parse_mode="HTML")
    except: pass

@bot.callback_query_handler(func=lambda call: call.data.startswith("mine_"))
def mine_callback(call):
    if call.data == "mine_skip": return bot.answer_callback_query(call.id)
    uid = call.from_user.id
    game = active_mines.get(uid)
    if not game: return bot.answer_callback_query(call.id, "Игра не найдена.", show_alert=True)
    if call.data == "mine_take":
        add_coins(uid, int(game["win_sum"]))
        bot.edit_message_text(f"💰 Вы забрали {int(game['win_sum'])} монет!", call.message.chat.id, call.message.message_id)
        del active_mines[uid]; return
    idx = int(call.data.split("_")[2])
    if idx in game["opened"]: return bot.answer_callback_query(call.id)
    if idx in game["mines"]:
        game["opened"].append(idx); draw_mines(call.message.chat.id, call.message.message_id, uid)
        bot.send_message(call.message.chat.id, f"💥 БУМ! Вы потеряли {game['bet']} монет.")
        del active_mines[uid]
    else:
        game["opened"].append(idx); game["win_sum"] += game["bet"] * 0.5
        bot.answer_callback_query(call.id, "+" + str(int(game["bet"]*0.5)) + " монет!")
        draw_mines(call.message.chat.id, call.message.message_id, uid)

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.isdigit())
def casino_number_input(message):
    uid = message.from_user.id
    game = active_casino_games.get(uid)
    if not game or game.get("type") != "num": return
    guess = int(message.text)
    if guess < 1 or guess > 13: return bot.reply_to(message, "❌ От 1 до 13.")
    game["attempts"] -= 1
    secret = game["secret"]; bet = game["bet"]
    if guess == secret:
        add_coins(uid, bet * 2)
        bot.reply_to(message, f"🎉 Угадали! {secret}. +{bet*2} монет.")
        del active_casino_games[uid]
    elif game["attempts"] <= 0:
        bot.reply_to(message, f"😢 Попытки кончились. Было {secret}.")
        del active_casino_games[uid]
    else:
        hint = "больше" if secret > guess else "меньше"
        bot.reply_to(message, f"📉 Число {hint}, чем {guess}. Осталось: {game['attempts']}")

# ==================================================
# МАГАЗИН
# ==================================================

@bot.callback_query_handler(func=lambda call: call.data.startswith("shop_"))
def shop_callback(call):
    uid = call.from_user.id
    data = call.data
    coins = get_user_coins(uid)
    if data == "shop_boost":
        lvl = casino_boost_lvl.get(uid, 0)
        prices = [1000, 2000, 5000, 10000, 100000]
        if lvl >= 5: return bot.answer_callback_query(call.id, "Скоро будет!", show_alert=True)
        if coins < prices[lvl]: return bot.answer_callback_query(call.id, f"Нужно {prices[lvl]}.", show_alert=True)
        add_coins(uid, -prices[lvl]); casino_boost_lvl[uid] = lvl + 1
        bot.answer_callback_query(call.id, f"✅ Буст +{(lvl+1)*0.1}%", show_alert=True)
    elif data == "shop_mult":
        if coins < 2000: return bot.answer_callback_query(call.id, "Нужно 2000.", show_alert=True)
        add_coins(uid, -2000); bot.answer_callback_query(call.id, "✅ Множитель (1ч)!", show_alert=True)
    elif data == "shop_chest":
        if coins < 300: return bot.answer_callback_query(call.id, "Нужно 300.", show_alert=True)
        add_coins(uid, -300); r = random.random()
        gain = 0 if r < 0.5 else 100 if r < 0.8 else 500 if r < 0.95 else 1000 if r < 0.999 else 5000
        add_coins(uid, gain); bot.answer_callback_query(call.id, f"🎁 Выбили: {gain} монет!", show_alert=True)
    elif data == "shop_vip":
        if coins < 10000: return bot.answer_callback_query(call.id, "Нужно 10000.", show_alert=True)
        add_coins(uid, -10000); vip_until[uid] = max(time.time(), vip_until.get(uid, time.time())) + 7*24*3600
        bot.answer_callback_query(call.id, "⭐ VIP (7 дней)!", show_alert=True)
    elif data == "shop_freebet":
        if coins < 1500: return bot.answer_callback_query(call.id, "Нужно 1500.", show_alert=True)
        add_coins(uid, -1500); free_bets[uid] = free_bets.get(uid, 0) + 1
        bot.answer_callback_query(call.id, "🎟 Бесплатная ставка!", show_alert=True)
    elif data == "shop_empire":
        if coins < 99999999999: return bot.answer_callback_query(call.id, "😂 У вас нет столько.", show_alert=True)
        add_coins(uid, -99999999999); bot.answer_callback_query(call.id, "👑 Вас заскамили!", show_alert=True)

# ==================================================
# ИГРА В ЧИСЛО
# ==================================================

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() in ["угадай", "число"])
def start_guess_game(message):
    if sleep_mode or maintenance_mode: return
    if not games_enabled: return bot.reply_to(message, "🎮 Игры отключены.")
    chat_id = message.chat.id
    register_user(message.from_user)
    if chat_id in active_games: return bot.reply_to(message, "⚠️ Игра уже идет.")
    active_games[chat_id] = random.randint(1, 100)
    bot.reply_to(message, "🎲 <b>ИГРА «УГАДАЙ ЧИСЛО»</b>\nОт 1 до 100. Пишите варианты!", parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.chat.id in active_games and m.text and m.text.isdigit())
def check_guess(message):
    if sleep_mode or maintenance_mode: return
    chat_id = message.chat.id
    guess = int(message.text)
    secret = active_games[chat_id]
    register_user(message.from_user)
    if guess < 1 or guess > 100: return
    if guess < secret: bot.reply_to(message, f"📉 Больше, чем {guess}.")
    elif guess > secret: bot.reply_to(message, f"📈 Меньше, чем {guess}.")
    else:
        del active_games[chat_id]
        add_coins(message.from_user.id, 1)
        bot.reply_to(message, f"🎉 <b>ПОБЕДА!</b> Число {secret}. +1 🪙", parse_mode="HTML")

# ==================================================
# ЛС ОБРАБОТЧИКИ
# ==================================================

@bot.message_handler(chat_types=["private"], content_types=["text"])
def admin_action_text(message):
    uid = message.from_user.id
    action = waiting_for_admin_action.get(uid)
    if not action: return
    if not has_full_access(uid): return
    text = (message.text or "").strip()
    if text.lower() == "отмена":
        waiting_for_admin_action.pop(uid, None); admin_menu(uid); return
    if action == "edit_rules":
        save_player_rules(text); waiting_for_admin_action.pop(uid, None); add_log("rules", "Правила обновлены", uid)
        bot.send_message(uid, "✅ Правила обновлены."); admin_menu(uid); return
    if action == "edit_status":
        global server_status
        server_status = text; waiting_for_admin_action.pop(uid, None); add_log("status", f"Статус: {text}", uid)
        bot.send_message(uid, f"✅ Статус обновлён:\n{html.escape(text)}"); admin_menu(uid); return
    roles_map = {"role_add": (admins_list, "Админ", True), "role_del": (admins_list, "Админ", False), "tech_add": (techs_list, "Техотдел", True), "tech_del": (techs_list, "Техотдел", False), "chief_add": (chiefs_list, "Главный", True), "chief_del": (chiefs_list, "Главный", False)}
    if action in roles_map:
        target = find_user(text)
        if not target: bot.send_message(uid, "❌ Не найден."); return
        lst, name, is_add = roles_map[action]
        if is_add: lst.add(target)
        else: lst.discard(target)
        bot.send_message(uid, f"✅ {name} {'выдан' if is_add else 'снят'} {target}.")
        waiting_for_admin_action.pop(uid, None); admin_menu(uid); return
    if action == "restriction_add_id":
        try: target = int(text)
        except: bot.send_message(uid, "❌ Число."); return
        pending_restrictions[uid] = {"target": target}; waiting_for_admin_action[uid] = "restriction_add_scope"
        bot.send_message(uid, "Что запретить?\n1️⃣ жалобы\n2️⃣ вопросы\n3️⃣ идеи\n4️⃣ жв\n5️⃣ всё", reply_markup=types.ForceReply()); return
    if action == "restriction_add_scope":
        scope_map = {"жалобы": "complaint", "вопросы": "question", "идеи": "idea", "жв": "both", "всё": "all"}
        scope = scope_map.get(text.lower())
        if not scope: bot.send_message(uid, "❌ жалобы/вопросы/идеи/жв/всё"); return
        pending_restrictions.setdefault(uid, {})["scope"] = scope; waiting_for_admin_action[uid] = "restriction_add_minutes"
        bot.send_message(uid, "На сколько минут?"); return
    if action == "restriction_add_minutes":
        try: minutes = int(text)
        except: bot.send_message(uid, "❌ Число."); return
        pending_restrictions.setdefault(uid, {})["minutes"] = minutes; waiting_for_admin_action[uid] = "restriction_add_reason"
        bot.send_message(uid, "Причина?"); return
    if action == "restriction_add_reason":
        data = pending_restrictions.get(uid, {})
        if not data.get("target"): bot.send_message(uid, "❌ Ошибка."); waiting_for_admin_action.pop(uid, None); return
        until = apply_restriction(data["target"], data["scope"], data["minutes"]*60, text, uid)
        pending_restrictions.pop(uid, None); waiting_for_admin_action.pop(uid, None)
        bot.send_message(uid, f"✅ Запрет до {format_time(until)}."); admin_menu(uid); return
    if action == "restriction_remove":
        try: target = int(text)
        except: bot.send_message(uid, "❌ ID."); return
        remove_restrictions(target); waiting_for_admin_action.pop(uid, None)
        bot.send_message(uid, "✅ Снято."); admin_menu(uid); return
    if action == "search":
        try: target = int(text)
        except: bot.send_message(uid, "❌ ID."); return
        waiting_for_admin_action.pop(uid, None); show_logs(uid, search_id=target); return

@bot.message_handler(chat_types=["private"], content_types=["text", "photo", "video", "document", "audio", "voice", "sticker", "animation", "video_note", "contact", "location"])
def player_messages(message):
    if sleep_mode: return
    uid = message.from_user.id
    if uid in waiting_for_admin_action: return
    if maintenance_mode and uid != OWNER_ID and not is_chief(uid) and not is_tech(uid):
        bot.send_message(uid, get_maintenance_text(), parse_mode="HTML"); return
    text = (message.text or "").strip()
    if text.lower() == "статус":
        bot.send_message(uid, get_full_status(), parse_mode="HTML"); return
    if text.lower().startswith("статус ") and can_edit_status(uid):
        global server_status; server_status = text[7:].strip()
        add_log("status", f"Статус: {server_status}", uid); bot.send_message(uid, "✅ Статус обновлён."); return
    if text.lower() == "отмена":
        waiting_for_player_action.pop(uid, None); pending_restrictions.pop(uid, None)
        bot.send_message(uid, "❌ Отменено."); return
    if text.lower() == "/start": return
    if has_full_access(uid) and uid not in waiting_for_player_action: return
    register_user(message.from_user)
    category = waiting_for_player_action.get(uid)
    if not category: bot.send_message(uid, "Выберите действие в меню.", reply_markup=player_keyboard()); return
    category_map = {"ЖАЛОБА": "complaint", "ВОПРОС": "question", "ИДЕЯ": "idea"}
    restriction_type = category_map.get(category)
    restriction = get_active_restriction(uid, restriction_type)
    if restriction:
        bot.send_message(uid, f"🔇 Ограничено до {format_time(restriction['until'])}"); waiting_for_player_action.pop(uid, None); return
    if not has_full_access(uid):
        now = time.time()
        if int(PLAYER_COOLDOWN - (now - last_player_submission.get(uid, 0))) > 0: return
        last_player_submission[uid] = now
    content = message.text or message.caption or "[Вложение]"
    sender = html.escape(message.from_user.first_name or "Игрок")
    footer = f"━━━━━━━━━━━━━━━━━━━━\n👤 <b>{sender}</b>\n🆔 <code>{uid}</code>\n🕒 {message_time(message)}"
    add_message_log(f"{category} от {uid}: {content[:200]}")
    try:
        if message.content_type == "text":
            bot.send_message(ADMIN_CHAT_ID, f"📝 <b>ОБРАЩЕНИЕ: {category}</b>\n{html.escape(message.text)}\n\n{footer}", parse_mode="HTML", message_thread_id=COMPLAINTS_TOPIC_ID)
        else:
            bot.forward_message(ADMIN_CHAT_ID, message.chat.id, message.message_id, message_thread_id=COMPLAINTS_TOPIC_ID)
            bot.send_message(ADMIN_CHAT_ID, f"📝 <b>ОБРАЩЕНИЕ: {category}</b>\n{footer}", parse_mode="HTML", message_thread_id=COMPLAINTS_TOPIC_ID)
    except: bot.send_message(uid, "⚠️ Ошибка передачи."); return
    waiting_for_player_action.pop(uid, None)
    bot.send_message(uid, "✅ Передано администрации.", reply_markup=player_keyboard() if not has_full_access(uid) else admin_keyboard())

@bot.message_handler(func=lambda m: m.chat.id == ADMIN_CHAT_ID, content_types=["text", "photo", "video", "document", "audio", "voice", "sticker", "animation"])
def admin_group_reply(message):
    if sleep_mode: return
    if not message.reply_to_message or not has_full_access(message.from_user.id): return
    original = message.reply_to_message.text or ""
    match = re.search(r"ID:\s*(?:<code>)?(\d+)", original)
    if not match: return
    try:
        bot.copy_message(int(match.group(1)), message.chat.id, message.message_id)
        bot.reply_to(message, "✉️ Доставлено.")
    except: pass

# ==================================================
# CALLBACKS
# ==================================================

@bot.callback_query_handler(func=lambda call: True)
def callbacks(call):
    global maintenance_mode, sleep_mode, moderation_enabled, games_enabled
    uid = call.from_user.id; data = call.data
    register_user(call.from_user)
    if sleep_mode and uid != OWNER_ID: return
    player_buttons = {"player_complaint": "ЖАЛОБА", "player_question": "ВОПРОС", "player_idea": "ИДЕЯ"}
    if data in player_buttons or data in ("player_staff", "player_rules"):
        if has_full_access(uid) and data != "player_staff":
            return bot.answer_callback_query(call.id, "Только для игроков.", show_alert=True)
        bot.answer_callback_query(call.id)
        if data == "player_staff": return show_staff(uid)
        if data == "player_rules": return bot.send_message(uid, get_player_rules(), parse_mode="HTML", reply_markup=player_keyboard())
        waiting_for_player_action[uid] = player_buttons[data]
        return bot.send_message(uid, "Отправьте текст.", reply_markup=types.ForceReply())
    if not has_full_access(uid): return bot.answer_callback_query(call.id, "⛔ Нет доступа.", show_alert=True)
    bot.answer_callback_query(call.id)
    if data == "admin_home": return admin_menu(uid)
    if data == "status_edit":
        if not can_edit_status(uid): return
        waiting_for_admin_action[uid] = "edit_status"
        return bot.send_message(uid, "Отправьте текст статуса.", reply_markup=types.ForceReply())
    if data == "section_settings":
        if not can_manage_maintenance(uid): return
        return bot.send_message(uid, "<b>🛠 НАСТРОЙКИ</b>", parse_mode="HTML", reply_markup=settings_keyboard())
    if data == "maintenance_toggle":
        if not can_manage_maintenance(uid): return
        maintenance_mode = not maintenance_mode
        return bot.send_message(uid, f"🛠 Тех.работы: {'ВКЛ' if maintenance_mode else 'ВЫКЛ'}", reply_markup=settings_keyboard())
    if data == "sleep_toggle":
        if not can_manage_maintenance(uid): return
        sleep_mode = not sleep_mode
        return bot.send_message(uid, f"💤 Сон: {'ВКЛ' if sleep_mode else 'ВЫКЛ'}", reply_markup=settings_keyboard())
    if data == "moderation_toggle":
        if not can_manage_maintenance(uid): return
        moderation_enabled = not moderation_enabled
        return bot.send_message(uid, f"⚖️ Модерация: {'ВКЛ' if moderation_enabled else 'ВЫКЛ'}", reply_markup=settings_keyboard())
    if data == "games_toggle":
        if not can_manage_maintenance(uid): return
        return bot.send_message(uid, "<b>🎮 ИГРЫ</b>", reply_markup=games_keyboard())
    if data == "games_enable_toggle":
        if not can_manage_maintenance(uid): return
        games_enabled = not games_enabled
        return bot.send_message(uid, f"🎲 Игры: {'ВКЛ' if games_enabled else 'ВЫКЛ'}", reply_markup=games_keyboard())
    if data == "section_staff":
        if not can_manage_staff(uid): return
        return bot.send_message(uid, "<b>👥 ПЕРСОНАЛ</b>", parse_mode="HTML", reply_markup=staff_keyboard())
    if data == "show_staff": return show_staff(uid, admin=True)
    if data in ("role_add", "role_del", "tech_add", "tech_del", "chief_add", "chief_del"):
        if not can_manage_staff(uid): return
        waiting_for_admin_action[uid] = data
        return bot.send_message(uid, "Введите ID или @username.", reply_markup=types.ForceReply())
    if data == "chiefs_delete_confirm":
        if not can_manage_staff(uid): return
        chiefs_list.clear(); chiefs_list.update(FORCED_CHIEFS)
        return bot.send_message(uid, "🗑 Все главные удалены.", reply_markup=staff_keyboard())
    if data == "section_logs": return bot.send_message(uid, "<b>📨 ЖУРНАЛЫ</b>", parse_mode="HTML", reply_markup=logs_keyboard())
    if data == "logs_actions": return show_logs(uid)
    if data == "logs_messages": return show_logs(uid, category="messages")
    if data == "search_logs":
        waiting_for_admin_action[uid] = "search"
        return bot.send_message(uid, "Введите ID для поиска.", reply_markup=types.ForceReply())
    if data == "section_restrictions":
        if not can_manage_restrictions(uid): return
        return bot.send_message(uid, "<b>🔇 ОГРАНИЧЕНИЯ</b>", parse_mode="HTML", reply_markup=restrictions_keyboard())
    if data == "restriction_list": return show_restrictions(uid)
    if data == "restriction_add":
        if not can_manage_restrictions(uid): return
        waiting_for_admin_action[uid] = "restriction_add_id"
        return bot.send_message(uid, "Шаг 1/4. Введите ID пользователя:", reply_markup=types.ForceReply())
    if data == "restriction_remove":
        if not can_manage_restrictions(uid): return
        waiting_for_admin_action[uid] = "restriction_remove"
        return bot.send_message(uid, "Введите ID для снятия:", reply_markup=types.ForceReply())
    if data == "player_rules_admin":
        if not can_edit_rules(uid): return
        return bot.send_message(uid, get_player_rules(), parse_mode="HTML", reply_markup=player_rules_keyboard())
    if data == "admin_rules":
        if not can_edit_rules(uid): return
        return bot.send_message(uid, ADMIN_RULES, parse_mode="HTML")
    if data == "rules_edit":
        if not can_edit_rules(uid): return
        waiting_for_admin_action[uid] = "edit_rules"
        return bot.send_message(uid, "Отправьте текст правил.", reply_markup=types.ForceReply())
    if data == "rules_restore":
        if not can_edit_rules(uid): return
        save_player_rules(DEFAULT_PLAYER_RULES)
        return bot.send_message(uid, "♻️ Восстановлены.", reply_markup=player_rules_keyboard())
    if data == "rules_delete_confirm":
        if not can_edit_rules(uid): return
        save_player_rules("")
        return bot.send_message(uid, "🗑 Удалены.", reply_markup=player_rules_keyboard())

# ==================================================
# ЗАПУСК
# ==================================================

if __name__ == "__main__":
    if not TOKEN: print("ОШИБКА: BOT_TOKEN не задан!")
    else:
        Thread(target=run_web, daemon=True).start()
        bot.infinity_polling(timeout=10, long_polling_timeout=5, skip_pending=True)
