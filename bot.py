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

FORCED_PLAYERS = set()
FORCED_CHIEFS = {6082286875}
FORCED_ADMINS = {2053473368}
FORCED_TECHS = {8309209470}

FORCED_NAMES = {
    6082286875: "@Staucori",
    2053473368: "@LoveHelsinki",
    8309209470: "@Новый_Техотдел"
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

maintenance_mode = False
sleep_mode = False 
moderation_enabled = True 

# Инициализация ролей (закрепленные)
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
    return data.get("name") or data.get("username") or str(uid)

def get_username(uid):
    if uid in FORCED_NAMES: return ""
    username = users.get(str(uid), {}).get("username", "")
    return "@" + username if username else ""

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
    economy[uid_str] = economy.get(uid_str, 0) + amount

# ==================================================
# ЖУРНАЛЫ И ОГРАНИЧЕНИЯ
# ==================================================

def write_log(category, actor=None, details=None):
    pass # Временно отключено для памяти

def log_admin_action(user, action, details=None):
    pass

def get_logs(category=None, limit=40, search_id=None):
    return []

def show_logs(uid, category=None, search_id=None):
    bot.send_message(uid, "📭 Записей пока нет (логи временно отключены).")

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
            result.append(f"👤 {html.escape(get_name(int(target)))}\n🆔 <code>{target}</code>\n🚫 {', '.join(x[0] for x in active)}\n⏳ До: {format_time(max(x[1] for x in active))} МСК")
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

def get_player_rules():
    return rules_data.get("player_rules", DEFAULT_PLAYER_RULES)

def save_player_rules(value):
    rules_data["player_rules"] = value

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
    markup.add(types.InlineKeyboardButton("🛠 Технические работы: " + ("🔴 ВКЛ" if maintenance_mode else "🟢 ВЫКЛ"), callback_data="maintenance_toggle"))
    markup.add(types.InlineKeyboardButton("💤 Спящий режим: " + ("🔴 ВКЛ" if sleep_mode else "🟢 ВЫКЛ"), callback_data="sleep_toggle"))
    markup.add(types.InlineKeyboardButton("⚖️ Команды модерации: " + ("🟢 ВКЛ" if moderation_enabled else "🔴 ВЫКЛ"), callback_data="moderation_toggle"))
    markup.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return markup

def staff_text():
    sections = [("👑 ГЛАВНЫЕ СОЗДАТЕЛИ", chiefs_list), ("🖥 ТЕХНИЧЕСКИЙ ОТДЕЛ", techs_list), ("🛡 АДМИНИСТРАТОРЫ", admins_list)]
    output = []
    for title, members in sections:
        if not members: continue
        output.append(f"<b>{title}</b>\n━━━━━━━━━━━━━━━━━━━━")
        for uid in sorted(members):
            name = get_name(uid)
            username = get_username(uid)
            display = username if username else name
            output.append(f"👤 {html.escape(display)}\n🆔 <code>{uid}</code>")
    return "\n\n".join(output) or "Состав пока пуст."

def show_staff(uid, admin=False):
    bot.send_message(uid, "<b>👥 СОСТАВ СТАФФА</b>\n" + staff_text(), parse_mode="HTML", reply_markup=staff_keyboard() if admin else player_keyboard())

def player_menu(uid):
    bot.send_message(uid, "<b>✨ ПРИЁМНАЯ АДМИНИСТРАЦИИ</b>\n📝 Жалоба — сообщить о нарушении.\n❓ Вопрос — задать вопрос администрации.\n💡 Идея — предложить улучшение бота.\n👥 Весь стафф — список сотрудников.\n📜 Правила — правила использования.", parse_mode="HTML", reply_markup=player_keyboard())

def admin_menu(uid):
    bot.send_message(
        uid,
        f"<b>⚙️ ЦЕНТР УПРАВЛЕНИЯ</b>\n👤 {html.escape(get_name(uid))}\n🏷 Роль: <b>{get_role(uid)}</b>\n🕒 {current_time()} МСК\n🛠 Технические работы: {'🔴 ВКЛЮЧЕНЫ' if maintenance_mode else '🟢 ВЫКЛЮЧЕНЫ'}\n💤 Спящий режим: {'🔴 ВКЛ' if sleep_mode else '🟢 ВЫКЛ'}\n⚖️ Модерация: {'🟢 ВКЛ' if moderation_enabled else '🔴 ВЫКЛ'}\nВыберите раздел.",
        parse_mode="HTML", reply_markup=admin_keyboard()
    )

def get_maintenance_text():
    return "━━━━━━━━━━━━━━━━━━━━━━\n🔧 <b>ВЕДУТСЯ ТЕХНИЧЕСКИЕ РАБОТЫ</b>\n━━━━━━━━━━━━━━━━━━━━━━\n\n⚙️ Бот временно недоступен. Попробуйте позже.\n\n━━━━━━━━━━━━━━━━━━━━━━\n🔴 Приносим извинения!\n━━━━━━━━━━━━━━━━━━━━━━"

# ==================================================
# FLASK И ЗАПУСК
# ==================================================

@app.route("/")
def home():
    return "Bot is running."

def run_web():
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))

# ==================================================
# ОБРАБОТЧИКИ КОМАНД
# ==================================================

@bot.message_handler(commands=["start"])
def start(message):
    global sleep_mode
    if message.chat.type != "private": return
    uid = message.from_user.id
    register_user(message.from_user)
    
    if sleep_mode:
        if uid == OWNER_ID:
            sleep_mode = False
            bot.send_message(uid, "▶️ <b>Бот успешно включен!</b>", parse_mode="HTML")
        else: return
            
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
        "🎲 <b>угадай</b> — запустить игру «Угадай число».\n"
        "🛒 <b>магазин</b> — купить бафы и бусты.\n"
        "🏆 <b>лидеры</b> — топ игроков по монетам.\n"
        "💰 <b>баланс</b> — узнать свои монеты.\n"
        "📊 <b>my warns</b> — показать ваши активные предупреждения.\n\n"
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
            "🔓 <b>разбан</b> — разбанить пользователя.\n\n"
        )
    
    text += "📝 <i>Остальные команды доступны в ЛС бота.</i>"
    
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton("Перейти в ЛС бота", url=f"https://t.me/{bot.get_me().username}"))
    
    bot.reply_to(message, text, parse_mode="HTML", reply_markup=markup)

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
            
        bot.reply
