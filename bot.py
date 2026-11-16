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
shop_chat_ids = {} # Храним ID чата, где открыли магазин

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
casino_enabled = True

techs_list.add(OWNER_ID)
chiefs_list.update(FORCED_CHIEFS)
admins_list.update(FORCED_ADMINS)
techs_list.update(FORCED_TECHS)

# ==================================================
# ВАРНЫ И ОГРАНИЧЕНИЯ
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
    for category in categories.get(scope, ["all"]):
        restrictions[str(target_id)][category] = item.copy()
    return until

def remove_restrictions(target_id):
    if str(target_id) not in restrictions: return False
    restrictions.pop(str(target_id))
    return True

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
    "4️⃣ Не допускаются оскорбления.\n\n"
    "━━━━━━━━━━━━━━━━━━━━━━\n"
    "⚠️ <b>ОТВЕТСТВЕННОСТЬ</b>\n"
    "За нарушения администрация может вынести предупреждение."
)
ADMIN_RULES = (
    "━━━━━━━━━━━━━━━━━━━━━━\n"
    "🛡 <b>ПРАВИЛА ДЛЯ АДМИНИСТРАЦИИ</b>\n"
    "━━━━━━━━━━━━━━━━━━━━━━\n\n"
    "1️⃣ Запрещено злоупотреблять полномочиями.\n\n"
    "2️⃣ Запрещено выдавать роли без причины.\n\n"
    "3️⃣ Администратор обязан соблюдать спокойствие."
)
rules_data = {"player_rules": DEFAULT_PLAYER_RULES}
def get_player_rules(): return rules_data.get("player_rules", DEFAULT_PLAYER_RULES)
def save_player_rules(value): rules_data["player_rules"] = value

def player_rules_keyboard():
    m = types.InlineKeyboardMarkup(row_width=2)
    m.add(types.InlineKeyboardButton("✏️ Изменить", callback_data="rules_edit"), types.InlineKeyboardButton("🗑 Удалить", callback_data="rules_delete_confirm"))
    m.add(types.InlineKeyboardButton("♻️ Стандартные", callback_data="rules_restore"))
    m.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return m

# ==================================================
# УТИЛИТЫ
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
def can_give_warns(uid): return moderation_enabled and (uid == OWNER_ID or is_chief(uid) or uid in admins_list)
def can_take_all(uid): return uid == OWNER_ID or is_chief(uid) or is_tech(uid)

def get_role(uid):
    if uid == OWNER_ID: return "👑 Владелец"
    if is_chief(uid): return "👑 Главный"
    if is_tech(uid): return "🖥 Техотдел"
    if uid in admins_list: return "🛡 Админ"
    return "👤 Игрок"

def register_user(user):
    users[str(user.id)] = {"id": user.id, "name": user.first_name or "Игрок", "username": user.username or ""}

def get_name(uid):
    if uid in FORCED_NAMES: return FORCED_NAMES[uid]
    data = users.get(str(uid), {})
    return data.get("name") or data.get("username") or "Игрок"

def get_username(uid):
    if uid in FORCED_NAMES: return ""
    u = users.get(str(uid), {}).get("username", "")
    return f"@{u}" if u else ""

def get_display_name(uid):
    u = get_username(uid)
    return u if u else get_name(uid)

def find_user(val):
    val = val.strip()
    if val.isdigit(): return int(val)
    val = val.lstrip("@").lower()
    for uid, d in users.items():
        if d.get("username", "").lower() == val: return int(uid)
    return None

def get_user_coins(uid): return economy.get(str(uid), 0)
def add_coins(uid, amount):
    economy[str(uid)] = max(0, economy.get(str(uid), 0) + amount)

def add_log(cat, text, admin_id=None):
    with log_lock:
        action_logs.append({"time": int(time.time()), "cat": cat, "text": text, "admin_id": admin_id})
        del action_logs[:-500]

def add_message_log(text):
    with log_lock:
        message_logs.append({"time": int(time.time()), "text": text})
        del message_logs[:-500]

def show_logs(uid, category=None, search_id=None):
    try:
        with log_lock:
            src = message_logs if category == "messages" else action_logs
            items = [x for x in src if str(search_id) in x["text"]][-30:] if search_id else src[-30:]
        if not items: return bot.send_message(uid, "📭 Записей нет.")
        out = f"<b>{'📨 ОБРАЩЕНИЯ' if category == 'messages' else '⚙️ ДЕЙСТВИЯ'}</b>\n━━━━━━━━━━━━━━━━━━━━\n"
        for x in reversed(items): out += f"🕒 {format_time(x['time'])}\n{html.escape(x['text'])}\n\n"
        bot.send_message(uid, out[:4000], parse_mode="HTML")
    except Exception as e: bot.send_message(uid, f"⚠️ Ошибка: {e}")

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
    if not result: bot.send_message(uid, "🟢 Активных ограничений нет.")
    else: bot.send_message(uid, "<b>🔇 АКТИВНЫЕ ОГРАНИЧЕНИЯ</b>\n" + "\n\n".join(result[:30]), parse_mode="HTML")

def get_status_text():
    if server_status: return server_status
    if maintenance_mode: return "🔧 Технические работы"
    if sleep_mode: return "💤 Спящий режим"
    return "🟢 Сервер работает нормально"

def get_full_status():
    return (f"📊 <b>СТАТУС СЕРВЕРА</b>\n━━━━━━━━━━━━━━━━━━━━\n{html.escape(get_status_text())}\n\n"
            f"🛠 Тех. работы: {'🔴 ВКЛ' if maintenance_mode else '🟢 ВЫКЛ'}\n"
            f"💤 Сон: {'🔴 ВКЛ' if sleep_mode else '🟢 ВЫКЛ'}\n"
            f"⚖️ Модерация: {'🟢 ВКЛ' if moderation_enabled else '🔴 ВЫКЛ'}\n"
            f"🎮 Игры: {'🟢 ВКЛ' if games_enabled else '🔴 ВЫКЛ'}\n"
            f"🎰 Казино: {'🟢 ВКЛ' if casino_enabled else '🔴 ВЫКЛ'}\n"
            f"🕒 {current_time()} МСК")

# ==================================================
# КЛАВИАТУРЫ
# ==================================================

def player_keyboard():
    m = types.InlineKeyboardMarkup(row_width=2)
    m.add(types.InlineKeyboardButton("📝 Жалоба", callback_data="player_complaint"), types.InlineKeyboardButton("❓ Вопрос", callback_data="player_question"))
    m.add(types.InlineKeyboardButton("👥 Весь стафф", callback_data="player_staff"), types.InlineKeyboardButton("📜 Правила", callback_data="player_rules"))
    m.add(types.InlineKeyboardButton("💡 Оставить идею", callback_data="player_idea"))
    return m

def admin_keyboard():
    m = types.InlineKeyboardMarkup(row_width=2)
    m.add(types.InlineKeyboardButton("👥 Персонал", callback_data="section_staff"), types.InlineKeyboardButton("📨 Обращения", callback_data="section_logs"))
    m.add(types.InlineKeyboardButton("🔇 Ограничения", callback_data="section_restrictions"), types.InlineKeyboardButton("🛠 Настройки", callback_data="section_settings"))
    m.add(types.InlineKeyboardButton("🎮 Игровой режим", callback_data="games_toggle"))
    m.add(types.InlineKeyboardButton("📜 Правила игроков", callback_data="player_rules_admin"), types.InlineKeyboardButton("🛡 Правила админов", callback_data="admin_rules"))
    m.add(types.InlineKeyboardButton("📊 Статус сервера", callback_data="status_edit"))
    return m

def staff_keyboard():
    m = types.InlineKeyboardMarkup(row_width=2)
    m.add(types.InlineKeyboardButton("➕ Админ", callback_data="role_add"), types.InlineKeyboardButton("➖ Админ", callback_data="role_del"))
    m.add(types.InlineKeyboardButton("🖥 Тех", callback_data="tech_add"), types.InlineKeyboardButton("🖥 Тех", callback_data="tech_del"))
    m.add(types.InlineKeyboardButton("👑 Главный", callback_data="chief_add"), types.InlineKeyboardButton("👑 Главный", callback_data="chief_del"))
    m.add(types.InlineKeyboardButton("📋 Состав", callback_data="show_staff"))
    m.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return m

def logs_keyboard():
    m = types.InlineKeyboardMarkup(row_width=2)
    m.add(types.InlineKeyboardButton("⚙️ Действия", callback_data="logs_actions"), types.InlineKeyboardButton("📨 Обращения", callback_data="logs_messages"))
    m.add(types.InlineKeyboardButton("🔎 Поиск по ID", callback_data="search_logs"))
    m.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return m

def restrictions_keyboard():
    m = types.InlineKeyboardMarkup(row_width=2)
    m.add(types.InlineKeyboardButton("➕ Выдать", callback_data="restriction_add"), types.InlineKeyboardButton("➖ Снять", callback_data="restriction_remove"))
    m.add(types.InlineKeyboardButton("📋 Активные", callback_data="restriction_list"))
    m.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return m

def settings_keyboard():
    m = types.InlineKeyboardMarkup()
    m.add(types.InlineKeyboardButton(f"🛠 Тех.работы: {'🔴 ВКЛ' if maintenance_mode else '🟢 ВЫКЛ'}", callback_data="maintenance_toggle"))
    m.add(types.InlineKeyboardButton(f"💤 Сон: {'🔴 ВКЛ' if sleep_mode else '🟢 ВЫКЛ'}", callback_data="sleep_toggle"))
    m.add(types.InlineKeyboardButton(f"⚖️ Модерация: {'🟢 ВКЛ' if moderation_enabled else '🔴 ВЫКЛ'}", callback_data="moderation_toggle"))
    m.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return m

def games_keyboard():
    m = types.InlineKeyboardMarkup()
    m.add(types.InlineKeyboardButton(f"🎲 Угадай число: {'🟢 ВКЛ' if games_enabled else '🔴 ВЫКЛ'}", callback_data="games_enable_toggle"))
    m.add(types.InlineKeyboardButton(f"🎰 Казино: {'🟢 ВКЛ' if casino_enabled else '🔴 ВЫКЛ'}", callback_data="casino_enable_toggle"))
    m.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return m

def casino_games_keyboard():
    m = types.InlineKeyboardMarkup(row_width=2)
    m.add(types.InlineKeyboardButton("🪙 Монетка", callback_data="cas_info_coin"), types.InlineKeyboardButton("🎲 Кубики", callback_data="cas_info_dice"))
    m.add(types.InlineKeyboardButton("🔢 Угадай число", callback_data="cas_info_num"), types.InlineKeyboardButton("💣 Минное поле", callback_data="cas_info_mines"))
    return m

def shop_keyboard():
    m = types.InlineKeyboardMarkup(row_width=1)
    m.add(types.InlineKeyboardButton("🎰 Буст казино (+шанс) | 1000+", callback_data="shop_info_boost"))
    m.add(types.InlineKeyboardButton("💰 Множитель монет (1ч) | 2000", callback_data="shop_info_mult"))
    m.add(types.InlineKeyboardButton("🎁 Сундук удачи | 300", callback_data="shop_info_chest"))
    m.add(types.InlineKeyboardButton("⭐ VIP статус (7 дней) | 10000", callback_data="shop_info_vip"))
    m.add(types.InlineKeyboardButton("🎟 Бесплатная ставка | 1500", callback_data="shop_info_freebet"))
    m.add(types.InlineKeyboardButton("👑 Сверхдержава | 99ккк", callback_data="shop_info_empire"))
    return m

def staff_text():
    sections = [("👑 ГЛАВНЫЕ", chiefs_list), ("🖥 ТЕХОТДЕЛ", techs_list), ("🛡 АДМИНЫ", admins_list)]
    out = []
    for title, members in sections:
        if not members: continue
        out.append(f"<b>{title}</b>")
        for uid in sorted(members): out.append(f"👤 {html.escape(get_display_name(uid))} | <code>{uid}</code>")
    return "\n".join(out) or "Пусто."

def show_staff(uid, admin=False):
    bot.send_message(uid, "<b>👥 СОСТАВ СТАФФА</b>\n" + staff_text(), parse_mode="HTML", reply_markup=staff_keyboard() if admin else player_keyboard())

def player_menu(uid):
    bot.send_message(uid, "<b>✨ ПРИЁМНАЯ</b>\n📝 Жалоба\n❓ Вопрос\n💡 Идея\n👥 Стафф\n📜 Правила", parse_mode="HTML", reply_markup=player_keyboard())

def admin_menu(uid):
    bot.send_message(uid, f"<b>⚙️ ЦЕНТР УПРАВЛЕНИЯ</b>\n👤 {html.escape(get_display_name(uid))} | {get_role(uid)}\n🕒 {current_time()}\n📊 Статус: {html.escape(get_status_text())}", parse_mode="HTML", reply_markup=admin_keyboard())

def get_maintenance_text(): return "━━━━━━━━━━━━━━━━━━━━━━\n🔧 <b>ТЕХНИЧЕСКИЕ РАБОТЫ</b>\n━━━━━━━━━━━━━━━━━━━━━━\n\n⚙️ Бот временно недоступен. Попробуйте позже.\n\n━━━━━━━━━━━━━━━━━━━━━━"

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
        bot.reply_to(message, "🔧 <b>ПРОШУ ПРОЩЕНИЯ ЗА ТЕХНИЧЕСКИЕ РАБОТЫ</b>\n\nВ данный момент бот временно ограничен в функционале из-за технических работ на сервере. Мы уже работаем над восстановлением!\n\n📊 <b>Доступные команды:</b>\nстатус — статус сервера.", parse_mode="HTML"); return
    
    text = (
        "🤖 <b>ДОСТУПНЫЕ КОМАНДЫ НА ЭТОМ СЕРВЕРЕ</b>\n\n"
        "🎲 <b>угадай</b> — запустить игру «Угадай число» (награда 10 монет).\n"
        "🛒 <b>магазин</b> — купить бафы и бусты за монеты.\n"
        "🏆 <b>лидеры</b> — посмотреть топ игроков по монетам.\n"
        "💰 <b>баланс</b> — узнать свои монеты и активные покупки.\n"
        "📊 <b>my warns</b> — показать ваши активные предупреждения.\n"
        "📊 <b>статус</b> — узнать текущий статус сервера.\n"
        "🎰 <b>казино [сумма]</b> — сыграть в казино на монеты.\n"
        "💸 <b>передать [сумма]</b> — перевести монеты игроку (ответом).\n\n"
    )
    text += (
        "💰 <b>выдать 10</b> — выдать монеты (ответом на сообщение).\n"
        "💸 <b>отобрать 10</b> — отобрать монеты (ответом на сообщение).\n"
        "💸 <b>отобрать все</b> — обнулить баланс (ответом).\n\n"
    )
    if moderation_enabled:
        text += (
            "🛡 <i>Команды администрации:</i>\n"
            "🔨 <b>Warn Причина</b> — выдать предупреждение.\n"
            "🔧 <b>unwarn</b> — снять предупреждения.\n"
            "🔍 <b>Warns @username</b> — проверить варны игрока.\n"
            "🔇 <b>Mute 1 минута Причина</b> — выдать мут.\n"
            "🔊 <b>unmute</b> — снять мут.\n"
            "👢 <b>кик</b> — исключить из чата.\n"
            "🚫 <b>бан</b> / <b>бан 7 дней Причина</b> — забанить.\n"
            "🔓 <b>разбан</b> — разбанить пользователя.\n\n"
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
        except Exception:
            text += "\n🚫 <b>ЗАБАНЕН (в боте).</b>"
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
# ЭКОНОМИКА (БАЛАНС, МАГАЗИН, ЛИДЕРЫ, ПЕРЕВОДЫ)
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

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "отобрать все")
def cmd_economy_remove_all(message):
    if not can_take_all(message.from_user.id): return
    if not message.reply_to_message: return
    target_id = message.reply_to_message.from_user.id
    economy[str(target_id)] = 0
    bot.reply_to(message, f"✅ Все монеты обнулены у {html.escape(get_name(target_id))}.")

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

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower().startswith("передать"))
def cmd_transfer(message):
    if not message.reply_to_message: return bot.reply_to(message, "❌ Ответьте на сообщение игрока: <code>передать 50</code>", parse_mode="HTML")
    try: amount = int(message.text.split()[1])
    except: return
    if amount <= 0: return
    sender_id = message.from_user.id
    target_id = message.reply_to_message.from_user.id
    if sender_id == target_id: return bot.reply_to(message, "❌ Нельзя передать монеты самому себе.")
    if get_user_coins(sender_id) < amount: return bot.reply_to(message, "❌ У вас недостаточно монет.")
    add_coins(sender_id, -amount)
    add_coins(target_id, amount)
    bot.reply_to(message, f"✅ {html.escape(get_name(sender_id))} перевёл {amount} 🪙 для {html.escape(get_name(target_id))}.")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() in ["баланс", "монеты"])
def cmd_balance(message):
    if sleep_mode or maintenance_mode: return
    uid = message.from_user.id
    register_user(message.from_user)
    
    coins = get_user_coins(uid)
    boost = casino_boost_lvl.get(uid, 0)
    free = free_bets.get(uid, 0)
    vip = vip_until.get(uid, 0)
    
    text = f"💰 <b>ВАШ ПРОФИЛЬ</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    text += f"👤 Игрок: {html.escape(get_name(uid))}\n"
    text += f"🪙 Монеты: <b>{coins}</b>\n"
    text += f"🎰 Буст казино: <b>+{boost * 0.1}%</b> (уровень {boost})\n"
    
    if vip > time.time(): text += f"⭐ VIP статус: <b>Активен до {format_time(vip)}</b>\n"
    else: text += "⭐ VIP статус: <b>Нет</b>\n"
        
    if free > 0: text += f"🎟 Бесплатные ставки: <b>{free} шт.</b>\n"
        
    bot.reply_to(message, text, parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "магазин")
def cmd_shop(message):
    if sleep_mode or maintenance_mode: return
    if not games_enabled: return bot.reply_to(message, "🎮 Игры отключены.")
    shop_chat_ids[message.from_user.id] = message.chat.id
    bot.reply_to(message, "🛒 <b>МАГАЗИН</b>\nВыберите товар:", parse_mode="HTML", reply_markup=shop_keyboard())

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() == "лидеры")
def cmd_leaders(message):
    if sleep_mode or maintenance_mode: return
    if not economy:
        return bot.reply_to(message, "🏆 <b>ТОП ИГРОКОВ</b>\n━━━━━━━━━━━━━━━━━━━━\n\n😔 Пока что здесь пусто... Станьте первым, кто заработает монеты! Играйте в «Угадай число» или в казино, чтобы попасть в этот список.", parse_mode="HTML")
    text = "🏆 <b>ТОП ИГРОКОВ ПО МОНЕТАМ</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    for i, (uid_str, coins) in enumerate(sorted(economy.items(), key=lambda x: x[1], reverse=True)[:10], 1):
        vip_star = "⭐ " if vip_until.get(int(uid_str), 0) > time.time() else ""
        text += f"{i}. {vip_star}{html.escape(get_display_name(int(uid_str)))} — <b>{coins} 🪙</b>\n"
    bot.reply_to(message, text, parse_mode="HTML")

# ==================================================
# КАЗИНО
# ==================================================

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower().startswith("казино"))
def cmd_casino(message):
    if sleep_mode: return
    if maintenance_mode: return
    if not casino_enabled: return bot.reply_to(message, "🎰 Казино отключено.")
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
    
    bet = game["bet"]
    boost = casino_boost_lvl.get(uid, 0)
    
    if data.startswith("cas_info_"):
        bot.answer_callback_query(call.id)
        m = types.InlineKeyboardMarkup()
        if data == "cas_info_coin":
            txt = "🪙 <b>МОНЕТКА</b>\n\nВыберите Орёл или Решка. Если угадаете сторону, которая выиграет — забираете x2 от ставки!"
            m.add(types.InlineKeyboardButton("Играть", callback_data="cas_play_coin"))
        elif data == "cas_info_dice":
            txt = "🎲 <b>КУБИКИ</b>\n\nБросаются 2 кубика. Если сумма очков больше 7 — вы выиграли x2!"
            m.add(types.InlineKeyboardButton("Играть", callback_data="cas_play_dice"))
        elif data == "cas_info_num":
            txt = "🔢 <b>УГАДАЙ ЧИСЛО</b>\n\nБот загадает число от 1 до 22. У вас 5 попыток. Угадали — забираете x2!"
            m.add(types.InlineKeyboardButton("Играть", callback_data="cas_play_num"))
        elif data == "cas_info_mines":
            txt = "💣 <b>МИННОЕ ПОЛЕ</b>\n\nПоле 5x5, 5 мин. За каждую безопасную клетку +80% от ставки. Попадете на мину — теряете всё! Забрать можно в любой момент."
            m.add(types.InlineKeyboardButton("Играть", callback_data="cas_play_mines"))
        
        m.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="cas_back"))
        return bot.edit_message_text(txt, call.message.chat.id, call.message.message_id, reply_markup=m, parse_mode="HTML")
        
    if data == "cas_back":
        bot.answer_callback_query(call.id)
        return bot.edit_message_text(f"🎰 Ставка {bet} принята. Выберите игру:", call.message.chat.id, call.message.message_id, reply_markup=casino_games_keyboard())

    bot.answer_callback_query(call.id)
    if data == "cas_play_coin":
        m = types.InlineKeyboardMarkup(row_width=2)
        m.add(types.InlineKeyboardButton("🦅 Орёл", callback_data="cas_coin_eagle"), types.InlineKeyboardButton("🪙 Решка", callback_data="cas_coin_tail"))
        return bot.edit_message_text("🪙 Выберите сторону монетки:", call.message.chat.id, call.message.message_id, reply_markup=m)

    if data.startswith("cas_coin_"):
        choice = "eagle" if data == "cas_coin_eagle" else "tail"
        win_side = random.choice(["eagle", "tail"])
        win_text = "Орёл" if win_side == "eagle" else "Решка"
        if choice == win_side:
            add_coins(uid, bet * 2)
            res = f"🎉 Выпало: {win_text}! Вы угадали и выиграли {bet*2} монет!"
        else:
            res = f"😢 Выпало: {win_text}. Вы не угадали и проиграли {bet} монет."
        del active_casino_games[uid]
        return bot.edit_message_text(f"🪙 <b>МОНЕТКА</b>\n\n{res}", call.message.chat.id, call.message.message_id, parse_mode="HTML")

    if data == "cas_play_dice":
        d1, d2 = random.randint(1, 6), random.randint(1, 6)
        sum_d = d1 + d2
        win = sum_d > 7
        if win: add_coins(uid, bet * 2)
        del active_casino_games[uid]
        return bot.edit_message_text(f"🎲 <b>КУБИКИ</b>\n\nВыпало: {d1} + {d2} = {sum_d}\n{'🎉 Победа! Вы выиграли ' + str(bet*2) if win else '😢 Проигрыш (сумма <= 7).'}", call.message.chat.id, call.message.message_id, parse_mode="HTML")

    if data == "cas_play_num":
        game["secret"] = random.randint(1, 22)
        game["attempts"] = 5
        game["type"] = "num"
        return bot.edit_message_text("🔢 <b>УГАДАЙ ЧИСЛО</b>\n\nЯ загадал число от 1 до 22.\nНапишите ваш вариант в чат.", call.message.chat.id, call.message.message_id, parse_mode="HTML")

    if data == "cas_play_mines":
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
    
    chat_id = game.get("chat_id", call.message.chat.id)
    
    if call.data == "mine_take":
        add_coins(uid, int(game["win_sum"]))
        bot.edit_message_text(f"💰 Вы забрали {int(game['win_sum'])} монет!", chat_id, call.message.message_id)
        del active_mines[uid]; return
    idx = int(call.data.split("_")[2])
    if idx in game["opened"]: return bot.answer_callback_query(call.id)
    if idx in game["mines"]:
        game["opened"].append(idx)
        draw_mines(chat_id, call.message.message_id, uid)
        bot.send_message(chat_id, f"💥 <b>БУМ!</b> Вы попали на мину и проиграли ставку: <b>{game['bet']} 🪙</b>", parse_mode="HTML")
        del active_mines[uid]
    else:
        win_add = game["bet"] * 0.8
        game["opened"].append(idx); game["win_sum"] += win_add
        bot.answer_callback_query(call.id, "+" + str(int(win_add)) + " монет!")
        draw_mines(chat_id, call.message.message_id, uid)

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.isdigit())
def handle_all_numbers(message):
    uid = message.from_user.id
    guess = int(message.text)
    
    game = active_casino_games.get(uid)
    if game and game.get("type") == "num":
        if guess < 1 or guess > 22: return bot.reply_to(message, "❌ От 1 до 22.")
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
        return
        
    chat_id = message.chat.id
    if chat_id in active_games:
        secret = active_games[chat_id]
        register_user(message.from_user)
        if guess < 1 or guess > 100: return
        if guess < secret: bot.reply_to(message, f"📉 Больше, чем {guess}.")
        elif guess > secret: bot.reply_to(message, f"📈 Меньше, чем {guess}.")
        else:
            del active_games[chat_id]
            add_coins(message.from_user.id, 10)
            bot.reply_to(message, f"🎉 <b>ПОБЕДА!</b> Число {secret}. +10 🪙", parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and m.text and m.text.lower() in ["угадай", "число"])
def start_guess_game(message):
    if sleep_mode or maintenance_mode: return
    if not games_enabled: return bot.reply_to(message, "🎮 Игры отключены.")
    chat_id = message.chat.id
    register_user(message.from_user)
    if chat_id in active_games: return bot.reply_to(message, "⚠️ Игра уже идет.")
    active_games[chat_id] = random.randint(1, 100)
    bot.reply_to(message, "🎲 <b>ИГРА «УГАДАЙ ЧИСЛО»</b>\nОт 1 до 100. Пишите варианты!\n\n<i>За победу вы получите 10 монет!</i>", parse_mode="HTML")

# ==================================================
# МАГАЗИН (ИНФО И ПОКУПКА)
# ==================================================

@bot.callback_query_handler(func=lambda call: call.data.startswith("shop_info_"))
def shop_info_callback(call):
    uid = call.from_user.id
    item = call.data.replace("shop_info_", "")
    bot.answer_callback_query(call.id)
    
    m = types.InlineKeyboardMarkup(row_width=2)
    m.add(types.InlineKeyboardButton("💳 Купить", callback_data=f"shop_buy_{item}"))
    m.add(types.InlineKeyboardButton("❌ Отмена", callback_data="shop_cancel"))
    
    if item == "boost":
        lvl = casino_boost_lvl.get(uid, 0)
        price = [1000, 2000, 5000, 10000, 100000][lvl] if lvl < 5 else "Максимум"
        txt = f"🎰 <b>БУСТ КАЗИНО</b>\n\nПовышает шанс победы в казино (кроме минного поля).\nТекущий уровень: {lvl} (+{lvl*0.1}%)\nЦена: <b>{price} 🪙</b>"
    elif item == "mult":
        txt = "💰 <b>МНОЖИТЕЛЬ МОНЕТ</b>\n\nУвеличивает получаемые монеты (1 час).\nЦена: <b>2000 🪙</b>"
    elif item == "chest":
        txt = "🎁 <b>СУНДУК УДАЧИ</b>\n\nШанс выбить хороший приз увеличен!\nЦена: <b>300 🪙</b>"
    elif item == "vip":
        txt = "⭐ <b>VIP СТАТУС (7 дней)</b>\n\nЗвездочка в топе и +5% к выигрышу в казино.\nЦена: <b>10000 🪙</b>"
    elif item == "freebet":
        txt = "🎟 <b>БЕСПЛАТНАЯ СТАВКА</b>\n\nДает 1 бесплатную игру в казино.\nЦена: <b>1500 🪙</b>"
    elif item == "empire":
        txt = "👑 <b>БРОНИРОВАНИЕ СВЕРХДЕРЖАВЫ</b>\n\nАбсолютная власть (или скам?).\nЦена: <b>99 999 999 999 🪙</b>"
    else: return

    bot.send_message(call.message.chat.id, txt, parse_mode="HTML", reply_markup=m)

@bot.callback_query_handler(func=lambda call: call.data.startswith("shop_"))
def shop_buy_callback(call):
    if call.data == "shop_cancel":
        bot.answer_callback_query(call.id)
        try: bot.delete_message(call.message.chat.id, call.message.message_id)
        except: pass
        return
        
    uid = call.from_user.id
    # Берем ID чата, где открывали магазин. Если нет - берем текущий.
    target_chat_id = shop_chat_ids.get(uid, call.message.chat.id)
    
    item = call.data.replace("shop_buy_", "")
    coins = get_user_coins(uid)
    
    if item == "boost":
        lvl = casino_boost_lvl.get(uid, 0)
        price = [1000, 2000, 5000, 10000, 100000][lvl] if lvl < 5 else 0
        if lvl >= 5: return bot.answer_callback_query(call.id, "Скоро будет!", show_alert=True)
        if coins < price: return bot.answer_callback_query(call.id, f"Нужно {price}.", show_alert=True)
        add_coins(uid, -price); casino_boost_lvl[uid] = lvl + 1
        res = f"✅ {get_name(uid)} купил Буст казино! Теперь его шанс +{(lvl+1)*0.1}%"
    elif item == "mult":
        if coins < 2000: return bot.answer_callback_query(call.id, "Нужно 2000.", show_alert=True)
        add_coins(uid, -2000); res = f"✅ {get_name(uid)} купил Множитель монет (1ч)!"
    elif item == "chest":
        if coins < 300: return bot.answer_callback_query(call.id, "Нужно 300.", show_alert=True)
        add_coins(uid, -300); r = random.random()
        if r < 0.30: gain = 0
        elif r < 0.60: gain = 200
        elif r < 0.85: gain = 1000
        elif r < 0.97: gain = 3000
        else: gain = 10000
        add_coins(uid, gain); res = f"🎁 {get_name(uid)} открыл Сундук и выбил {gain} монет!"
    elif item == "vip":
        if coins < 10000: return bot.answer_callback_query(call.id, "Нужно 10000.", show_alert=True)
        add_coins(uid, -10000); vip_until[uid] = max(time.time(), vip_until.get(uid, time.time())) + 7*24*3600
        res = f"⭐ {get_name(uid)} купил VIP статус на 7 дней!"
    elif item == "freebet":
        if coins < 1500: return bot.answer_callback_query(call.id, "Нужно 1500.", show_alert=True)
        add_coins(uid, -1500); free_bets[uid] = free_bets.get(uid, 0) + 1
        res = f"🎟 {get_name(uid)} купил Бесплатную ставку!"
    elif item == "empire":
        if coins < 99999999999: return bot.answer_callback_query(call.id, "😂 Мало монет.", show_alert=True)
        add_coins(uid, -99999999999); res = f"👑 {get_name(uid)} купил Бронирование сверхдержавы! (Вас заскамили 😂)"
    else: return
    
    bot.answer_callback_query(call.id, "Успешно куплено!")
    try: bot.delete_message(call.message.chat.id, call.message.message_id)
    except: pass
    
    # Отправляем уведомление в правильный чат
    bot.send_message(target_chat_id, res, parse_mode="HTML")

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
    global maintenance_mode, sleep_mode, moderation_enabled, games_enabled, casino_enabled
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
        return bot.send_message(uid, "<b>🎮 ИГРЫ</b>", parse_mode="HTML", reply_markup=games_keyboard())
    if data == "games_enable_toggle":
        if not can_manage_maintenance(uid): return
        games_enabled = not games_enabled
        return bot.send_message(uid, f"🎲 Угадай число: {'ВКЛ' if games_enabled else 'ВЫКЛ'}", reply_markup=games_keyboard())
    if data == "casino_enable_toggle":
        if not can_manage_maintenance(uid): return
        casino_enabled = not casino_enabled
        return bot.send_message(uid, f"🎰 Казино: {'ВКЛ' if casino_enabled else 'ВЫКЛ'}", reply_markup=games_keyboard())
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
