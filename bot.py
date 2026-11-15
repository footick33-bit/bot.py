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
ADMIN_COOLDOWN = 2

last_player_submission = {}
last_admin_action = {}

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
            action_logs.append({
                "time": int(time.time()),
                "category": str(category),
                "text": str(text),
                "admin_id": admin_id
            })
            if len(action_logs) > 500:
                del action_logs[:-500]
    except Exception as e:
        print("Ошибка записи лога:", e)

def add_message_log(text):
    try:
        with log_lock:
            message_logs.append({"time": int(time.time()), "text": str(text)})
            if len(message_logs) > 500:
                del message_logs[:-500]
    except Exception as e:
        print("Ошибка записи лога обращения:", e)

def show_logs(uid, category=None, search_id=None):
    try:
        with log_lock:
            source = message_logs if category == "messages" else action_logs
            if search_id is not None:
                items = [x for x in source if str(search_id) in str(x.get("text", ""))][-30:]
            else:
                items = list(source[-30:])
        if not items:
            bot.send_message(uid, "📭 Записей нет.")
            return
        title = "📨 ВСЕ ОБРАЩЕНИЯ" if category == "messages" else "⚙️ ЖУРНАЛ ДЕЙСТВИЙ"
        out = f"<b>{title}</b>\n━━━━━━━━━━━━━━━━━━━━\n"
        for x in reversed(items):
            out += f"🕒 {format_time(x['time'])} МСК\n{html.escape(str(x.get('text','')))}\n\n"
        bot.send_message(uid, out[:4000], parse_mode="HTML")
    except Exception as e:
        print("Ошибка показа логов:", e)
        bot.send_message(uid, f"⚠️ Ошибка при показе логов: {html.escape(str(e))}")

# ==================================================
# ОГРАНИЧЕНИЯ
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
    categories = {
        "complaint": ["complaint"], "question": ["question"], "idea": ["idea"],
        "both": ["complaint", "question"], "all": ["complaint", "question", "idea"]
    }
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
            result.append(
                f"👤 {html.escape(get_display_name(int(target)))}\n"
                f"🆔 <code>{target}</code>\n"
                f"🚫 {', '.join(x[0] for x in active)}\n"
                f"⏳ До: {format_time(max(x[1] for x in active))} МСК"
            )
    if not result:
        bot.send_message(uid, "🟢 Активных ограничений нет.")
        return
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

rules_data = {"player_rules": DEFAULT_PLAYER_RULES}

def get_player_rules(): return rules_data.get("player_rules", DEFAULT_PLAYER_RULES)
def save_player_rules(value): rules_data["player_rules"] = value

def player_rules_keyboard():
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(
        types.InlineKeyboardButton("✏️ Изменить правила", callback_data="rules_edit"),
        types.InlineKeyboardButton("🗑 Удалить правила", callback_data="rules_delete_confirm")
    )
    markup.add(types.InlineKeyboardButton("♻️ Вернуть стандартные", callback_data="rules_restore"))
    markup.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return markup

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
    markup.add(types.InlineKeyboardButton("🎮 Игровой режим", callback_data="games_toggle"))
    markup.add(
        types.InlineKeyboardButton("📜 Правила игроков", callback_data="player_rules_admin"),
        types.InlineKeyboardButton("🛡 Правила админов", callback_data="admin_rules")
    )
    markup.add(types.InlineKeyboardButton("📊 Статус сервера", callback_data="status_edit"))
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
    markup.add(types.InlineKeyboardButton("🛠 Технические работы: " + ("🔴 ВКЛ" if maintenance_mode else "🟢 ВЫКЛ"), callback_data="maintenance_toggle"))
    markup.add(types.InlineKeyboardButton("💤 Спящий режим: " + ("🔴 ВКЛ" if sleep_mode else "🟢 ВЫКЛ"), callback_data="sleep_toggle"))
    markup.add(types.InlineKeyboardButton("⚖️ Команды модерации: " + ("🟢 ВКЛ" if moderation_enabled else "🔴 ВЫКЛ"), callback_data="moderation_toggle"))
    markup.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return markup

def games_keyboard():
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton("🎲 Угадай число: " + ("🟢 ВКЛ" if games_enabled else "🔴 ВЫКЛ"), callback_data="games_enable_toggle"))
    markup.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return markup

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
    bot.send_message(uid, "<b>✨ ПРИЁМНАЯ АДМИНИСТРАЦИИ</b>\n📝 Жалоба — сообщить о нарушении.\n❓ Вопрос — задать вопрос администрации.\n💡 Идея — предложить улучшение бота.\n👥 Весь стафф — список сотрудников.\n📜 Правила — правила использования.", parse_mode="HTML", reply_markup=player_keyboard())

def admin_menu(uid):
    bot.send_message(uid, f"<b>⚙️ ЦЕНТР УПРАВЛЕНИЯ</b>\n👤 {html.escape(get_display_name(uid))}\n🏷 Роль: <b>{get_role(uid)}</b>\n🕒 {current_time()} МСК\n🛠 Технические работы: {'🔴 ВКЛЮЧЕНЫ' if maintenance_mode else '🟢 ВЫКЛЮЧЕНЫ'}\n💤 Спящий режим: {'🔴 ВКЛ' if sleep_mode else '🟢 ВЫКЛ'}\n⚖️ Модерация: {'🟢 ВКЛ' if moderation_enabled else '🔴 ВЫКЛ'}\n🎮 Игры: {'🟢 ВКЛ' if games_enabled else '🔴 ВЫКЛ'}\n📊 Статус: {html.escape(get_status_text())}", parse_mode="HTML", reply_markup=admin_keyboard())

def get_maintenance_text():
    return "━━━━━━━━━━━━━━━━━━━━━━\n🔧 <b>ВЕДУТСЯ ТЕХНИЧЕСКИЕ РАБОТЫ</b>\n━━━━━━━━━━━━━━━━━━━━━━\n\n⚙️ Бот временно недоступен. Попробуйте позже.\n\n━━━━━━━━━━━━━━━━━━━━━━\n🔴 Приносим извинения!\n━━━━━━━━━━━━━━━━━━━━━━"

# ==================================================
# СТАТУС СЕРВЕРА
# ==================================================

def get_status_text():
    if server_status:
        return server_status
    if maintenance_mode:
        return "🔧 Ведутся технические работы"
    if sleep_mode:
        return "💤 Спящий режим"
    if not moderation_enabled:
        return "⚖️ Модерация отключена"
    if not games_enabled:
        return "🎮 Игры отключены"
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

def run_web():
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))

# ==================================================
# СТАРТ И РОЛЬ
# ==================================================

@bot.message_handler(commands=["start"])
def start(message):
    if message.chat.type != "private": return
    uid = message.from_user.id
    register_user(message.from_user)
    if sleep_mode and uid != OWNER_ID: return
    if maintenance_mode and uid != OWNER_ID and not is_chief(uid) and not is_tech(uid):
        bot.send_message(uid, get_maintenance_text(), parse_mode="HTML"); return
    waiting_for_player_action.pop(uid, None)
    waiting_for_admin_action.pop(uid, None)
    if not has_full_access(uid): player_menu(uid); return
    admin_menu(uid)

@bot.message_handler(commands=["myrole"])
def myrole(message):
    if sleep_mode: return
    if maintenance_mode and message.from_user.id != OWNER_ID and not is_chief(message.from_user.id) and not is_tech(message.from_user.id): return
    register_user(message.from_user)
    bot.reply_to(message, f"🏷 Ваша роль: <b>{get_role(message.from_user.id)}</b>\n🆔 <code>{message.from_user.id}</code>", parse_mode="HTML")

# ==================================================
# КОМАНДЫ В ЧАТЕ
# ==================================================

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "команды")
def group_word_commands(message):
    if sleep_mode: return
    if maintenance_mode:
        bot.reply_to(message, get_maintenance_text(), parse_mode="HTML"); return
    text = (
        "🤖 <b>ДОСТУПНЫЕ КОМАНДЫ НА ЭТОМ СЕРВЕРЕ</b>\n"
        "🎲 <b>угадай</b> — запустить игру «Угадай число».\n"
        "🛒 <b>магазин</b> — купить бафы и бусты.\n"
        "🏆 <b>лидеры</b> — топ игроков по монетам.\n"
        "💰 <b>баланс</b> — узнать свои монеты.\n"
        "📊 <b>my warns</b> — показать ваши активные предупреждения.\n"
        "📊 <b>статус</b> — статус сервера.\n\n"
    )
    text += (
        "💰 <b>выдать 10</b> — выдать монеты (ответом на сообщение).\n"
        "💸 <b>отобрать 10</b> — отобрать монеты (ответом на сообщение).\n\n"
    )
    if moderation_enabled:
        text += (
            "🛡 <i>Команды администрации (только ответом на сообщение):</i>\n"
            "🔨 <b>Warn Причина</b> — выдать предупреждение.\n"
            "🔧 <b>unwarn</b> — снять все варны.\n"
            "🔍 <b>Warns @username</b> — посмотреть варны человека.\n"
            "🔇 <b>Mute 1 минута Причина</b> — выдать мут.\n"
            "🔊 <b>unmute</b> — снять ограничения.\n"
            "👢 <b>кик</b> — исключить из чата (без бана).\n"
            "🚫 <b>бан</b> — забанить навсегда.\n"
            "🚫 <b>бан 7 дней Причина</b> — забанить на срок.\n"
            "🔓 <b>разбан</b> — разбанить пользователя.\n\n"
        )
    text += "📝 <i>Остальные команды доступны в ЛС бота.</i>"
    markup = types.InlineKeyboardMarkup()
    try:
        markup.add(types.InlineKeyboardButton("Перейти в ЛС бота", url=f"https://t.me/{bot.get_me().username}"))
    except Exception: pass
    bot.reply_to(message, text, parse_mode="HTML", reply_markup=markup)

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "статус")
def cmd_status_chat(message):
    if sleep_mode: return
    bot.reply_to(message, get_full_status(), parse_mode="HTML")

# ==================================================
# МОДЕРАЦИЯ В ЧАТЕ
# ==================================================

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and (m.text.lower() == "warn" or m.text.lower().startswith("warn ")))
def give_warn(message):
    if sleep_mode or maintenance_mode: return
    if not can_give_warns(message.from_user.id):
        if not moderation_enabled:
            bot.reply_to(message, "⚠️ Команды модерации (варны/муты) временно отключены владельцем.")
        return
    if not message.reply_to_message:
        bot.reply_to(message, "❌ Чтобы выдать warn, ответьте на сообщение нарушителя и напишите: <code>Warn Причина</code>", parse_mode="HTML"); return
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
        bot.reply_to(message, "⛔ У пользователя уже 3 варна. Он уже забанен."); return
    user_warns.append({"reason": reason, "date": now, "until": now + 7*24*60*60, "admin_id": message.from_user.id})
    warns[str(target_id)] = user_warns
    count = len(user_warns)
    add_log("warn", f"Варн {target_id} ({target_name}): {reason}. Всего {count}/3", message.from_user.id)
    text = f"⚠️ <b>ВЫДАНО ПРЕДУПРЕЖДЕНИЕ</b>\n━━━━━━━━━━━━━━━━━━━━\n👤 Нарушитель: <b>{html.escape(target_name)}</b>\n📌 Причина: {html.escape(reason)}\n📊 Всего варнов: <b>{count}/3</b>\n⏳ Истекает: через 7 дней\n"
    if count >= 3:
        apply_restriction(target_id, "all", 30*24*60*60, "3 предупреждения", message.from_user.id)
        try:
            bot.kick_chat_member(message.chat.id, target_id, until_date=int(time.time()) + 30*24*60*60)
            text += "\n🚫 <b>ПОЛЬЗОВАТЕЛЬ ЗАБАНЕН НА 1 МЕСЯЦ (30 дней)!</b>\n<i>Достигнут лимит в 3 варна. Он был исключен из чата.</i>"
        except Exception as e:
            text += f"\n🚫 <b>ПОЛЬЗОВАТЕЛЬ ЗАБАНЕН НА 1 МЕСЯЦ (30 дней)!</b>\n<i>Достигнут лимит в 3 варна.</i>\n⚠️ <i>Не удалось кикнуть (нет прав админа?): {e}</i>"
    bot.reply_to(message, text, parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "unwarn")
def remove_warn(message):
    if sleep_mode or maintenance_mode: return
    if not can_give_warns(message.from_user.id):
        if not moderation_enabled:
            bot.reply_to(message, "⚠️ Команды модерации временно отключены владельцем.")
        return
    if not message.reply_to_message:
        bot.reply_to(message, "❌ Ответьте на сообщение и напишите: <code>unwarn</code>", parse_mode="HTML"); return
    target_user = message.reply_to_message.from_user
    target_id = target_user.id
    target_name = target_user.first_name or "Игрок"
    if str(target_id) in warns:
        warns.pop(str(target_id))
        add_log("warn", f"Сняты варны с {target_id} ({target_name})", message.from_user.id)
        bot.reply_to(message, f"✅ Все варны с пользователя <b>{html.escape(target_name)}</b> сняты.", parse_mode="HTML")
        try: bot.send_message(target_id, "📢 С вас были сняты все предупреждения администрацией.")
        except: pass
    else:
        bot.reply_to(message, "ℹ️ У этого пользователя нет активных варнов.")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and (m.text.lower() == "my warns" or m.text.lower() == "warns"))
def check_my_warns(message):
    if sleep_mode or maintenance_mode: return
    target_user = message.from_user
    target_id = target_user.id
    register_user(target_user)
    user_warns = get_user_warns(target_id)
    if not user_warns:
        bot.reply_to(message, "✅ У вас нет активных предупреждений.", parse_mode="HTML"); return
    text = "📊 <b>ВАШИ ПРЕДУПРЕЖДЕНИЯ:</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    for i, warn in enumerate(user_warns, 1):
        text += f"{i}. 📌 {html.escape(warn['reason'])}\n   ⏳ Сгорит: {format_time(warn['until'])} МСК\n"
    text += f"\n🔴 Всего: <b>{len(user_warns)}/3</b>"
    if len(user_warns) >= 3: text += " (Забанен на месяц)"
    bot.reply_to(message, text, parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower().startswith("warns "))
def check_warns_other(message):
    if sleep_mode or maintenance_mode: return
    args = message.text.split(maxsplit=1)
    if len(args) < 2:
        bot.reply_to(message, "❌ Используйте: <code>Warns @username</code> или <code>Warns ID</code>", parse_mode="HTML"); return
    target_id = find_user(args[1].strip())
    if target_id is None:
        bot.reply_to(message, "❌ Пользователь не найден."); return
    target_name = get_name(target_id)
    user_warns = get_user_warns(target_id)
    if not user_warns:
        bot.reply_to(message, f"✅ У пользователя {html.escape(target_name)} нет активных предупреждений.", parse_mode="HTML"); return
    text = f"📊 <b>ПРЕДУПРЕЖДЕНИЯ: {html.escape(target_name)}</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    for i, warn in enumerate(user_warns, 1):
        text += f"{i}. 📌 {html.escape(warn['reason'])}\n   ⏳ Сгорит: {format_time(warn['until'])} МСК\n"
    text += f"\n🔴 Всего: <b>{len(user_warns)}/3</b>"
    if len(user_warns) >= 3: text += " (Забанен на месяц)"
    bot.reply_to(message, text, parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower().startswith("mute "))
def give_mute(message):
    if sleep_mode or maintenance_mode: return
    if not can_give_warns(message.from_user.id):
        if not moderation_enabled:
            bot.reply_to(message, "⚠️ Команды модерации временно отключены владельцем.")
        return
    if not message.reply_to_message:
        bot.reply_to(message, "❌ Ответьте на сообщение: <code>Mute 1 минута Причина</code>", parse_mode="HTML"); return
    target_user = message.reply_to_message.from_user
    target_id = target_user.id
    target_name = target_user.first_name or "Игрок"
    register_user(target_user)
    text_parts = message.text.split(maxsplit=3)
    if len(text_parts) < 3:
        bot.reply_to(message, "❌ Используйте: ответ + <code>Mute 1 минута Причина</code>", parse_mode="HTML"); return
    try:
        amount = int(text_parts[1])
        unit = text_parts[2].lower()
        reason = text_parts[3] if len(text_parts) > 3 else "Без причины"
    except ValueError:
        bot.reply_to(message, "❌ Неверный формат. Пример: <code>Mute 1 час Спам</code>", parse_mode="HTML"); return
    if "мин" in unit or unit == "м": duration = amount * 60
    elif "час" in unit or "ч" in unit: duration = amount * 3600
    elif "дн" in unit or "д" in unit: duration = amount * 86400
    else:
        bot.reply_to(message, "❌ Неизвестная единица. Используйте: минута, час, день.", parse_mode="HTML"); return
    if target_id == OWNER_ID or is_chief(target_id) or target_id in admins_list:
        bot.reply_to(message, "⛔ Нельзя выдавать мут администрации!"); return
    until = apply_restriction(target_id, "all", duration, reason, message.from_user.id)
    add_log("mute", f"Мут {target_id} ({target_name}) до {format_time(until)}: {reason}", message.from_user.id)
    try:
        bot.restrict_chat_member(message.chat.id, target_id, can_send_messages=False, until_date=int(time.time()) + duration)
        text = "🔇 <b>ВЫДАН МУТ</b>\n"
    except Exception:
        text = "🔇 <b>МУТ ВЫДАН В БОТЕ (нет прав в чате)</b>\n"
    bot.reply_to(message, f"{text}━━━━━━━━━━━━━━━━━━━━\n👤 Нарушитель: <b>{html.escape(target_name)}</b>\n📌 Причина: {html.escape(reason)}\n⏳ До: {format_time(until)} МСК", parse_mode="HTML")
    try: bot.send_message(target_id, f"🔇 <b>ВАМ ВЫДАН МУТ</b>\n📌 Причина: {html.escape(reason)}\n⏳ До: {format_time(until)} МСК", parse_mode="HTML")
    except: pass

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "unmute")
def remove_mute(message):
    if sleep_mode or maintenance_mode: return
    if not can_give_warns(message.from_user.id):
        if not moderation_enabled:
            bot.reply_to(message, "⚠️ Команды модерации временно отключены владельцем.")
        return
    if not message.reply_to_message:
        bot.reply_to(message, "❌ Ответьте на сообщение: <code>unmute</code>", parse_mode="HTML"); return
    target_user = message.reply_to_message.from_user
    target_id = target_user.id
    target_name = target_user.first_name or "Игрок"
    if remove_restrictions(target_id):
        try:
            bot.restrict_chat_member(message.chat.id, target_id, can_send_messages=True, can_send_media_messages=True, can_send_other_messages=True, can_add_web_page_previews=True)
        except: pass
        add_log("unmute", f"Снят мут с {target_id} ({target_name})", message.from_user.id)
        bot.reply_to(message, f"✅ Мут с пользователя <b>{html.escape(target_name)}</b> снят.", parse_mode="HTML")
        try: bot.send_message(target_id, "📢 С вас были сняты все ограничения администрацией.")
        except: pass
    else:
        bot.reply_to(message, "ℹ️ У этого пользователя нет активных мутов.")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "кик")
def kick_user(message):
    if sleep_mode or maintenance_mode: return
    if not can_give_warns(message.from_user.id): return
    if not message.reply_to_message:
        bot.reply_to(message, "❌ Ответьте на сообщение: <code>кик</code>", parse_mode="HTML"); return
    target_user = message.reply_to_message.from_user
    target_id = target_user.id
    target_name = target_user.first_name or "Игрок"
    if target_id == OWNER_ID or is_chief(target_id) or target_id in admins_list:
        bot.reply_to(message, "⛔ Нельзя кикать администрацию!"); return
    try:
        bot.kick_chat_member(message.chat.id, target_id)
        add_log("kick", f"Кик {target_id} ({target_name})", message.from_user.id)
        bot.reply_to(message, f"👢 Пользователь <b>{html.escape(target_name)}</b> был исключен из чата.", parse_mode="HTML")
    except Exception as e:
        bot.reply_to(message, f"⚠️ Не удалось кикнуть (нет прав админа?): {e}")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and (m.text.lower() == "бан" or m.text.lower().startswith("бан ")))
def ban_user(message):
    if sleep_mode or maintenance_mode: return
    if not can_give_warns(message.from_user.id):
        if not moderation_enabled:
            bot.reply_to(message, "⚠️ Команды модерации временно отключены владельцем.")
        return
    if not message.reply_to_message:
        bot.reply_to(message, "❌ Ответьте на сообщение: <code>бан</code> или <code>бан 7 дней Причина</code>", parse_mode="HTML"); return
    target_user = message.reply_to_message.from_user
    target_id = target_user.id
    target_name = target_user.first_name or "Игрок"
    if target_id == OWNER_ID or is_chief(target_id) or target_id in admins_list:
        bot.reply_to(message, "⛔ Нельзя банить администрацию!"); return
    parts = message.text.split(maxsplit=3)
    duration = 0
    reason = "Без причины"
    if len(parts) >= 3:
        try:
            amount = int(parts[1])
            unit = parts[2].lower()
            reason = parts[3] if len(parts) > 3 else "Без причины"
            if "мин" in unit or unit == "м": duration = amount * 60
            elif "час" in unit or "ч" in unit: duration = amount * 3600
            elif "дн" in unit or "д" in unit: duration = amount * 86400
            else:
                bot.reply_to(message, "❌ Единица: минута, час, день.", parse_mode="HTML"); return
        except ValueError:
            bot.reply_to(message, "❌ Формат: <code>бан</code> или <code>бан 7 дней Причина</code>", parse_mode="HTML"); return
    add_log("ban", f"Бан {target_id} ({target_name}) {'на '+str(duration)+' сек' if duration else 'навсегда'}: {reason}", message.from_user.id)
    try:
        if duration:
            bot.kick_chat_member(message.chat.id, target_id, until_date=int(time.time()) + duration)
        else:
            bot.kick_chat_member(message.chat.id, target_id)
        bot.reply_to(message, f"🚫 Пользователь <b>{html.escape(target_name)}</b> забанен {'на '+str(duration//86400)+' дн.' if duration >= 86400 else ('на '+str(duration//3600)+' ч.' if duration >= 3600 else ('на '+str(duration//60)+' мин.' if duration else 'навсегда'))}.\n📌 Причина: {html.escape(reason)}", parse_mode="HTML")
    except Exception as e:
        bot.reply_to(message, f"⚠️ Не удалось забанить (нет прав админа?): {e}")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "разбан")
def unban_user(message):
    if sleep_mode or maintenance_mode: return
    if not can_give_warns(message.from_user.id): return
    if not message.reply_to_message:
        bot.reply_to(message, "❌ Ответьте на сообщение: <code>разбан</code>", parse_mode="HTML"); return
    target_user = message.reply_to_message.from_user
    target_id = target_user.id
    target_name = target_user.first_name or "Игрок"
    if str(target_id) in warns: warns.pop(str(target_id))
    remove_restrictions(target_id)
    try: bot.unban_chat_member(message.chat.id, target_id)
    except Exception as e:
        bot.reply_to(message, f"⚠️ Ошибка разбана в Telegram: {e}"); return
    add_log("unban", f"Разбан {target_id} ({target_name})", message.from_user.id)
    bot.reply_to(message, f"✅ Пользователь <b>{html.escape(target_name)}</b> разбанен и его варны сняты.", parse_mode="HTML")

# ==================================================
# ЭКОНОМИКА (только владелец + главный)
# ==================================================

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower().startswith("выдать"))
def cmd_economy_add(message):
    if not can_manage_economy(message.from_user.id): return
    if not message.reply_to_message:
        bot.reply_to(message, "❌ Ответьте на сообщение: <code>выдать 10</code>", parse_mode="HTML"); return
    try:
        amount = int(message.text.split()[1])
        target_id = message.reply_to_message.from_user.id
        register_user(message.reply_to_message.from_user)
        add_coins(target_id, amount)
        add_log("economy", f"Выдано {amount} монет {target_id} ({get_display_name(target_id)})", message.from_user.id)
        bot.reply_to(message, f"✅ Пользователю {html.escape(get_display_name(target_id))} выдано {amount} 🪙")
    except (ValueError, IndexError):
        bot.reply_to(message, "❌ Формат: <code>выдать 10</code> (ответом на сообщение)", parse_mode="HTML")
    except Exception as e:
        print("Ошибка выдачи монет:", e)

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower().startswith("отобрать"))
def cmd_economy_remove(message):
    if not can_manage_economy(message.from_user.id): return
    if not message.reply_to_message:
        bot.reply_to(message, "❌ Ответьте на сообщение: <code>отобрать 10</code>", parse_mode="HTML"); return
    try:
        amount = int(message.text.split()[1])
        target_id = message.reply_to_message.from_user.id
        add_coins(target_id, -amount)
        add_log("economy", f"Отобрано {amount} монет у {target_id} ({get_display_name(target_id)})", message.from_user.id)
        bot.reply_to(message, f"✅ У пользователя {html.escape(get_display_name(target_id))} отобрано {amount} 🪙")
    except (ValueError, IndexError):
        bot.reply_to(message, "❌ Формат: <code>отобрать 10</code> (ответом на сообщение)", parse_mode="HTML")
    except Exception as e:
        print("Ошибка отбора монет:", e)

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() in ["баланс", "монеты"])
def cmd_balance(message):
    if sleep_mode or maintenance_mode: return
    uid = message.from_user.id
    register_user(message.from_user)
    coins = get_user_coins(uid)
    bot.reply_to(message, f"💰 <b>ВАШ БАЛАНС</b>\n━━━━━━━━━━━━━━━━━━━━\n👤 {html.escape(message.from_user.first_name)}\n🪙 Монет: <b>{coins}</b>", parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "магазин")
def cmd_shop(message):
    if sleep_mode or maintenance_mode: return
    bot.reply_to(message, "🛒 <b>МАГАЗИН БАФОВ</b>\n━━━━━━━━━━━━━━━━━━━━\n😔 Пока что тут пусто... Скоро здесь появятся крутые бусты и роли!\n\n<i>Следите за обновлениями.</i>", parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "лидеры")
def cmd_leaders(message):
    if sleep_mode or maintenance_mode: return
    if not economy:
        bot.reply_to(message, "🏆 Пока что никто не заработал монет. Сыграйте в «Угадай число»!"); return
    sorted_econ = sorted(economy.items(), key=lambda x: x[1], reverse=True)
    text = "🏆 <b>ТОП ИГРОКОВ ПО МОНЕТАМ</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    for i, (uid_str, coins) in enumerate(sorted_econ[:10], 1):
        text += f"{i}. {html.escape(get_display_name(int(uid_str)))} — <b>{coins} 🪙</b>\n"
    bot.reply_to(message, text, parse_mode="HTML")

# ==================================================
# ИГРЫ
# ==================================================

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() in ["угадай", "число"])
def start_guess_game(message):
    if sleep_mode: return
    if maintenance_mode:
        bot.reply_to(message, get_maintenance_text(), parse_mode="HTML"); return
    if not games_enabled:
        bot.reply_to(message, "🎮 Игры временно отключены администрацией."); return
    chat_id = message.chat.id
    register_user(message.from_user)
    if chat_id in active_games:
        bot.reply_to(message, "⚠️ Игра уже идет! Попробуйте угадать текущее число."); return
    active_games[chat_id] = random.randint(1, 100)
    bot.reply_to(message, "🎲 <b>ИГРА «УГАДАЙ ЧИСЛО»</b>\n━━━━━━━━━━━━━━━━━━━━\nЯ загадал число от <b>1 до 100</b>.\nПишите свои варианты в чат!\n\n<i>За победу вы получите 1 монету!</i>", parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.chat.id in active_games and m.text and m.text.isdigit())
def check_guess(message):
    if sleep_mode or maintenance_mode: return
    chat_id = message.chat.id
    guess = int(message.text)
    secret_number = active_games[chat_id]
    register_user(message.from_user)
    if guess < 1 or guess > 100: return
    if guess < secret_number:
        bot.reply_to(message, f"📉 Число <b>больше</b>, чем {guess}.", parse_mode="HTML")
    elif guess > secret_number:
        bot.reply_to(message, f"📈 Число <b>меньше</b>, чем {guess}.", parse_mode="HTML")
    else:
        del active_games[chat_id]
        winner_uid = message.from_user.id
        winner_name = html.escape(message.from_user.first_name or "Игрок")
        add_coins(winner_uid, 1)
        bot.reply_to(message, f"🎉 <b>ПОБЕДА!</b> 🎉\n━━━━━━━━━━━━━━━━━━━━\n👤 {winner_name} угадал(а) число <b>{secret_number}</b>!\n🪙 Получено монет: <b>+1</b>\n🏆 Поздравляем!", parse_mode="HTML")

# ==================================================
# ОБРАБОТКА ОТВЕТОВ АДМИНА (СТОИТ ДО player_messages!)
# ==================================================

@bot.message_handler(chat_types=["private"], content_types=["text"])
def admin_action_text(message):
    uid = message.from_user.id
    action = waiting_for_admin_action.get(uid)
    if not action: return
    if not has_full_access(uid): return
    text = (message.text or "").strip()
    
    if text.lower() == "отмена":
        waiting_for_admin_action.pop(uid, None)
        admin_menu(uid); return
        
    if action == "edit_rules":
        save_player_rules(text)
        waiting_for_admin_action.pop(uid, None)
        add_log("rules", "Обновлены правила игроков", uid)
        bot.send_message(uid, "✅ Правила обновлены.")
        admin_menu(uid); return
        
    if action == "edit_status":
        global server_status
        server_status = text
        waiting_for_admin_action.pop(uid, None)
        add_log("status", f"Статус изменён: {text[:100]}", uid)
        bot.send_message(uid, f"✅ Статус обновлён:\n{html.escape(text)}")
        admin_menu(uid); return
        
    roles_map = {
        "role_add": (admins_list, "Админ", True), "role_del": (admins_list, "Админ", False),
        "tech_add": (techs_list, "Техотдел", True), "tech_del": (techs_list, "Техотдел", False),
        "chief_add": (chiefs_list, "Главный", True), "chief_del": (chiefs_list, "Главный", False),
    }
    if action in roles_map:
        target = find_user(text)
        if not target:
            bot.send_message(uid, "❌ Пользователь не найден."); return
        lst, name, is_add = roles_map[action]
        if is_add:
            lst.add(target); add_log("role", f"Выдана роль {name}: {target}", uid)
            bot.send_message(uid, f"✅ {name} выдан {target}.")
        else:
            lst.discard(target); add_log("role", f"Снята роль {name}: {target}", uid)
            bot.send_message(uid, f"✅ {name} снят с {target}.")
        waiting_for_admin_action.pop(uid, None)
        admin_menu(uid); return
        
    if action == "restriction_add_id":
        try: target = int(text)
        except ValueError:
            bot.send_message(uid, "❌ ID должен быть числом. Попробуйте снова или напишите «отмена»."); return
        pending_restrictions[uid] = {"target": target}
        waiting_for_admin_action[uid] = "restriction_add_scope"
        bot.send_message(uid, "Что запретить?\n1️⃣ жалобы\n2️⃣ вопросы\n3️⃣ идеи\n4️⃣ жалобы+вопросы\n5️⃣ всё\n\nНапишите: <code>жалобы</code>, <code>вопросы</code>, <code>идеи</code>, <code>жв</code> или <code>всё</code>", parse_mode="HTML")
        return
        
    if action == "restriction_add_scope":
        scope_map = {
            "жалобы": "complaint", "жалоба": "complaint",
            "вопросы": "question", "вопрос": "question",
            "идеи": "idea", "идея": "idea",
            "жв": "both", "жалобы+вопросы": "both",
            "всё": "all", "все": "all"
        }
        scope = scope_map.get(text.lower())
        if not scope:
            bot.send_message(uid, "❌ Не понял. Напишите: жалобы / вопросы / идеи / жв / всё"); return
        pending_restrictions.setdefault(uid, {})["scope"] = scope
        waiting_for_admin_action[uid] = "restriction_add_minutes"
        bot.send_message(uid, "На сколько минут? (напишите число, например 60)")
        return
        
    if action == "restriction_add_minutes":
        try: minutes = int(text)
        except ValueError:
            bot.send_message(uid, "❌ Введите число минут."); return
        pending_restrictions.setdefault(uid, {})["minutes"] = minutes
        waiting_for_admin_action[uid] = "restriction_add_reason"
        bot.send_message(uid, "Причина? (напишите текст)")
        return
        
    if action == "restriction_add_reason":
        data = pending_restrictions.get(uid, {})
        if not data.get("target") or not data.get("scope") or not data.get("minutes"):
            bot.send_message(uid, "❌ Что-то пошло не так. Начните заново."); 
            waiting_for_admin_action.pop(uid, None); admin_menu(uid); return
        until = apply_restriction(data["target"], data["scope"], data["minutes"] * 60, text, uid)
        pending_restrictions.pop(uid, None)
        waiting_for_admin_action.pop(uid, None)
        add_log("restriction", f"Выдан запрет {data['scope']} для {data['target']} до {format_time(until)}: {text}", uid)
        bot.send_message(uid, f"✅ Запрет выдан до {format_time(until)} МСК.\n📌 Причина: {html.escape(text)}")
        admin_menu(uid); return
        
    if action == "restriction_remove":
        try: target = int(text)
        except ValueError:
            bot.send_message(uid, "❌ Введите ID цифрами."); return
        remove_restrictions(target)
        add_log("restriction", f"Сняты запреты с {target}", uid)
        bot.send_message(uid, "✅ Снято.")
        waiting_for_admin_action.pop(uid, None)
        admin_menu(uid); return
        
    if action == "search":
        try: target = int(text)
        except ValueError:
            bot.send_message(uid, "❌ Введите ID цифрами."); return
        waiting_for_admin_action.pop(uid, None)
        show_logs(uid, search_id=target); return

# ==================================================
# ОБРАЩЕНИЯ ИГРОКОВ (ЛС) - СТОИТ ПОСЛЕ admin_action_text
# ==================================================

@bot.message_handler(chat_types=["private"], content_types=["text", "photo", "video", "document", "audio", "voice", "sticker", "animation", "video_note", "contact", "location"])
def player_messages(message):
    if sleep_mode: return
    uid = message.from_user.id
    
    # Защита: если админ в режиме ввода, не перехватываем
    if uid in waiting_for_admin_action:
        return

    if maintenance_mode and uid != OWNER_ID and not is_chief(uid) and not is_tech(uid):
        bot.send_message(uid, get_maintenance_text(), parse_mode="HTML"); return
        
    text = (message.text or "").strip()
    
    if text.lower() == "статус":
        bot.send_message(uid, get_full_status(), parse_mode="HTML")
        return
        
    if text.lower().startswith("статус ") and can_edit_status(uid):
        global server_status
        new_status = text[7:].strip()
        if new_status:
            server_status = new_status
            add_log("status", f"Статус изменён: {new_status[:100]}", uid)
            bot.send_message(uid, f"✅ Статус обновлён:\n{html.escape(new_status)}")
        return

    if text.lower() == "отмена":
        waiting_for_player_action.pop(uid, None)
        pending_restrictions.pop(uid, None)
        bot.send_message(uid, "❌ Действие отменено.")
        if has_full_access(uid): admin_menu(uid)
        else: player_menu(uid)
        return
        
    if text.lower() == "/start": return
    
    if has_full_access(uid) and uid not in waiting_for_player_action: return
    
    register_user(message.from_user)
    category = waiting_for_player_action.get(uid)
    if not category:
        if has_full_access(uid): bot.send_message(uid, "Сначала выберите действие в меню.")
        else: bot.send_message(uid, "Сначала выберите действие в меню.", reply_markup=player_keyboard())
        return
        
    category_map = {"ЖАЛОБА": "complaint", "ВОПРОС": "question", "ИДЕЯ": "idea"}
    restriction_type = category_map.get(category)
    if not restriction_type:
        waiting_for_player_action.pop(uid, None); return
        
    restriction = get_active_restriction(uid, restriction_type)
    if restriction:
        bot.send_message(uid, f"🔇 <b>ОТПРАВКА ОГРАНИЧЕНА</b>\n📌 Причина: {html.escape(str(restriction.get('reason', 'Не указана')))}\n⏳ До: {format_time(restriction['until'])} МСК", parse_mode="HTML", reply_markup=player_keyboard())
        waiting_for_player_action.pop(uid, None); return
        
    if not has_full_access(uid):
        now = time.time()
        remaining = int(PLAYER_COOLDOWN - (now - last_player_submission.get(uid, 0)))
        if remaining > 0:
            bot.send_message(uid, f"⏳ Не отправляйте обращения слишком часто.\nПопробуйте через {remaining} сек."); return
        last_player_submission[uid] = now
        
    content = message.text or message.caption or f"[Вложение: {message.content_type}]"
    if not content.strip() and message.content_type == "text":
        bot.send_message(uid, "⚠️ Сообщение не может быть пустым."); return
        
    icons = {"ЖАЛОБА": "📝", "ВОПРОС": "❓", "ИДЕЯ": "💡"}
    icon = icons[category]
    sender = html.escape(message.from_user.first_name or "Игрок")
    username = html.escape(get_username(uid))
    footer = f"━━━━━━━━━━━━━━━━━━━━\n👤 Отправитель: <b>{sender}</b>\n🔗 Username: {username}\n🆔 ID: <code>{uid}</code>\n🕒 Время МСК: <b>{message_time(message)}</b>"
    
    add_message_log(f"{category} от {uid}: {content[:200]}")
    
    try:
        if message.content_type == "text":
            bot.send_message(ADMIN_CHAT_ID, f"{icon} <b>НОВОЕ ОБРАЩЕНИЕ: {category}</b>\n{html.escape(message.text)}\n\n{footer}", parse_mode="HTML", message_thread_id=COMPLAINTS_TOPIC_ID)
        else:
            bot.forward_message(ADMIN_CHAT_ID, message.chat.id, message.message_id, message_thread_id=COMPLAINTS_TOPIC_ID)
            bot.send_message(ADMIN_CHAT_ID, f"{icon} <b>НОВОЕ ОБРАЩЕНИЕ: {category}</b>\n{footer}", parse_mode="HTML", message_thread_id=COMPLAINTS_TOPIC_ID)
    except Exception as error:
        print("Ошибка отправки обращения:", error)
        bot.send_message(uid, "⚠️ Не удалось передать обращение. Попробуйте позже."); return
        
    waiting_for_player_action.pop(uid, None)
    bot.send_message(uid, f"✅ <b>ОБРАЩЕНИЕ ПЕРЕДАНО</b>\n📌 Тип: {category}\n📨 Администрация получила ваше сообщение.", parse_mode="HTML", reply_markup=player_keyboard() if not has_full_access(uid) else admin_keyboard())

@bot.message_handler(func=lambda m: m.chat.id == ADMIN_CHAT_ID, content_types=["text", "photo", "video", "document", "audio", "voice", "sticker", "animation"])
def admin_group_reply(message):
    if sleep_mode: return
    if not message.reply_to_message or not message.from_user or not has_full_access(message.from_user.id): return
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
# CALLBACKS
# ==================================================

@bot.callback_query_handler(func=lambda call: True)
def callbacks(call):
    global maintenance_mode, sleep_mode, moderation_enabled, games_enabled, server_status
    uid = call.from_user.id
    data = call.data
    register_user(call.from_user)
    if sleep_mode and uid != OWNER_ID: return
    player_buttons = {"player_complaint": "ЖАЛОБА", "player_question": "ВОПРОС", "player_idea": "ИДЕЯ"}
    if data in player_buttons or data in ("player_staff", "player_rules"):
        if maintenance_mode and uid != OWNER_ID and not is_chief(uid) and not is_tech(uid):
            bot.answer_callback_query(call.id)
            bot.send_message(uid, get_maintenance_text(), parse_mode="HTML"); return
        if has_full_access(uid) and data != "player_staff":
            bot.answer_callback_query(call.id, "Это меню для игроков.", show_alert=True); return
        bot.answer_callback_query(call.id)
        if data == "player_staff": show_staff(uid); return
        if data == "player_rules":
            bot.send_message(uid, get_player_rules(), parse_mode="HTML", reply_markup=player_keyboard()); return
        waiting_for_player_action[uid] = player_buttons[data]
        bot.send_message(uid, "Отправьте ваш текст.", reply_markup=types.ForceReply()); return
    if not has_full_access(uid):
        bot.answer_callback_query(call.id, "⛔ Нет доступа.", show_alert=True); return
    if maintenance_mode and uid != OWNER_ID and not is_chief(uid) and not is_tech(uid) and data != "maintenance_toggle":
        bot.answer_callback_query(call.id)
        bot.send_message(uid, get_maintenance_text(), parse_mode="HTML"); return
    bot.answer_callback_query(call.id)
    if data == "admin_home": admin_menu(uid); return
    if data == "status_edit":
        if not can_edit_status(uid): return
        waiting_for_admin_action[uid] = "edit_status"
        bot.send_message(uid, "Отправьте текст статуса. Например:\n<code>Сервер на тех. работах до 18:00</code>", parse_mode="HTML", reply_markup=types.ForceReply())
        return
    if data == "section_settings":
        if not can_manage_maintenance(uid): return
        bot.send_message(uid, "<b>🛠 НАСТРОЙКИ</b>", parse_mode="HTML", reply_markup=settings_keyboard()); return
    if data == "maintenance_toggle":
        if not can_manage_maintenance(uid): return
        maintenance_mode = not maintenance_mode
        bot.send_message(uid, f"🛠 Тех. работы: {'ВКЛ' if maintenance_mode else 'ВЫКЛ'}", reply_markup=settings_keyboard()); return
    if data == "sleep_toggle":
        if not can_manage_maintenance(uid): return
        sleep_mode = not sleep_mode
        bot.send_message(uid, f"💤 Сон: {'ВКЛ' if sleep_mode else 'ВЫКЛ'}", reply_markup=settings_keyboard()); return
    if data == "moderation_toggle":
        if not can_manage_maintenance(uid): return
        moderation_enabled = not moderation_enabled
        bot.send_message(uid, f"⚖️ Модерация: {'ВКЛ' if moderation_enabled else 'ВЫКЛ'}", reply_markup=settings_keyboard()); return
    if data == "games_toggle":
        if not can_manage_maintenance(uid): return
        bot.send_message(uid, "<b>🎮 УПРАВЛЕНИЕ ИГРАМИ</b>", reply_markup=games_keyboard()); return
    if data == "games_enable_toggle":
        if not can_manage_maintenance(uid): return
        games_enabled = not games_enabled
        bot.send_message(uid, f"🎲 Угадай число: {'ВКЛ' if games_enabled else 'ВЫКЛ'}", reply_markup=games_keyboard()); return
    if data == "section_staff":
        if not can_manage_staff(uid): return
        bot.send_message(uid, "<b>👥 УПРАВЛЕНИЕ ПЕРСОНАЛОМ</b>", parse_mode="HTML", reply_markup=staff_keyboard()); return
    if data == "show_staff": show_staff(uid, admin=True); return
    if data in ("role_add", "role_del", "tech_add", "tech_del", "chief_add", "chief_del"):
        if not can_manage_staff(uid): return
        waiting_for_admin_action[uid] = data
        bot.send_message(uid, "Введите ID или @username пользователя.", reply_markup=types.ForceReply()); return
    if data == "chiefs_delete_confirm":
        if not can_manage_staff(uid): return
        chiefs_list.clear()
        chiefs_list.update(FORCED_CHIEFS)
        add_log("role", "Удалены все главные (кроме FORCED)", uid)
        bot.send_message(uid, "🗑 Все главные удалены (кроме фиксированных).", reply_markup=staff_keyboard()); return
    if data == "section_logs":
        bot.send_message(uid, "<b>📨 ЖУРНАЛЫ</b>", parse_mode="HTML", reply_markup=logs_keyboard()); return
    if data == "logs_actions": show_logs(uid); return
    if data == "logs_messages": show_logs(uid, category="messages"); return
    if data == "search_logs":
        waiting_for_admin_action[uid] = "search"
        bot.send_message(uid, "Введите ID для поиска.", reply_markup=types.ForceReply()); return
    if data == "section_restrictions":
        if not can_manage_restrictions(uid):
            bot.send_message(uid, "⛔ Нет доступа.", parse_mode="HTML"); return
        bot.send_message(uid, "<b>🔇 ОГРАНИЧЕНИЯ</b>", parse_mode="HTML", reply_markup=restrictions_keyboard()); return
    if data == "restriction_list": show_restrictions(uid); return
    if data == "restriction_add":
        if not can_manage_restrictions(uid): return
        waiting_for_admin_action[uid] = "restriction_add_id"
        bot.send_message(uid, "Шаг 1/4. Введите ID пользователя, которому нужно запретить отправку:", reply_markup=types.ForceReply())
        return
    if data == "restriction_remove":
        if not can_manage_restrictions(uid): return
        waiting_for_admin_action[uid] = "restriction_remove"
        bot.send_message(uid, "Введите ID пользователя, с которого нужно снять запрет:", reply_markup=types.ForceReply()); return
    if data == "player_rules_admin":
        if not can_edit_rules(uid): return
        bot.send_message(uid, get_player_rules(), parse_mode="HTML", reply_markup=player_rules_keyboard()); return
    if data == "admin_rules":
        if not can_edit_rules(uid): return
        bot.send_message(uid, ADMIN_RULES, parse_mode="HTML"); return
    if data == "rules_edit":
        if not can_edit_rules(uid): return
        waiting_for_admin_action[uid] = "edit_rules"
        bot.send_message(uid, "Отправьте новый текст правил (можно HTML).", reply_markup=types.ForceReply()); return
    if data == "rules_restore":
        if not can_edit_rules(uid): return
        save_player_rules(DEFAULT_PLAYER_RULES)
        add_log("rules", "Правила восстановлены", uid)
        bot.send_message(uid, "♻️ Правила восстановлены.", reply_markup=player_rules_keyboard()); return
    if data == "rules_delete_confirm":
        if not can_edit_rules(uid): return
        save_player_rules("")
        add_log("rules", "Правила удалены", uid)
        bot.send_message(uid, "🗑 Правила удалены.", reply_markup=player_rules_keyboard()); return

# ==================================================
# ЗАПУСК
# ==================================================

if __name__ == "__main__":
    if not TOKEN:
        print("ОШИБКА: Переменная BOT_TOKEN не установлена!")
    else:
        Thread(target=run_web, daemon=True).start()
        bot.infinity_polling(timeout=10, long_polling_timeout=5, skip_pending=True)
