import os
import random
import html
from datetime import datetime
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

# ==================================================
# ДАННЫЕ В ПАМЯТИ
# ==================================================

admins_list = set()
chiefs_list = set()
techs_list = set()

users = {}
warns = {}
economy = {}
active_games = {}
waiting_for_player_action = {}
waiting_for_admin_action = {}

maintenance_mode = False
sleep_mode = False 
moderation_enabled = True 
games_enabled = True

# Инициализация ролей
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
# ПОЛЬЗОВАТЕЛИ И ЛИДЕРЫ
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
# ЖУРНАЛЫ И ОГРАНИЧЕНИЯ
# ==================================================

def show_logs(uid, category=None, search_id=None):
    bot.send_message(uid, "📭 Записей пока нет (логи временно отключены).")

def show_restrictions(uid):
    bot.send_message(uid, "🟢 Активных ограничений нет.")

def get_user_warns(target_id):
    uid_str = str(target_id)
    if uid_str not in warns: return []
    now = int(time.time())
    valid_warns = [w for w in warns[uid_str] if int(w["until"]) > now]
    warns[uid_str] = valid_warns
    return valid_warns

def apply_restriction(target_id, scope, duration, reason, admin_id):
    until = int(time.time()) + duration
    item = {"until": until, "reason": reason, "admin_id": admin_id}
    if str(target_id) not in warns: warns[str(target_id)] = []
    return until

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
    markup.add(types.InlineKeyboardButton("💰 Выдать монеты", callback_data="economy_add"))
    markup.add(types.InlineKeyboardButton("📊 Проверить баланс", callback_data="economy_check"))
    markup.add(types.InlineKeyboardButton("🎮 Игровой режим", callback_data="games_toggle"))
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
    markup.add(types.InlineKeyboardButton("📋 Состав стаффа", callback_data="show_staff"))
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
            display = get_display_name(uid)
            output.append(f"👤 {html.escape(display)}\n🆔 <code>{uid}</code>")
    return "\n\n".join(output) or "Состав пока пуст."

def show_staff(uid, admin=False):
    bot.send_message(uid, "<b>👥 СОСТАВ СТАФФА</b>\n" + staff_text(), parse_mode="HTML", reply_markup=staff_keyboard() if admin else player_keyboard())

def player_menu(uid):
    bot.send_message(uid, "<b>✨ ПРИЁМНАЯ АДМИНИСТРАЦИИ</b>\n📝 Жалоба — сообщить о нарушении.\n❓ Вопрос — задать вопрос администрации.\n💡 Идея — предложить улучшение бота.\n👥 Весь стафф — список сотрудников.\n📜 Правила — правила использования.", parse_mode="HTML", reply_markup=player_keyboard())

def admin_menu(uid):
    bot.send_message(
        uid,
        f"<b>⚙️ ЦЕНТР УПРАВЛЕНИЯ</b>\n👤 {html.escape(get_display_name(uid))}\n🏷 Роль: <b>{get_role(uid)}</b>\n🕒 {current_time()} МСК\n🛠 Технические работы: {'🔴 ВКЛЮЧЕНЫ' if maintenance_mode else '🟢 ВЫКЛЮЧЕНЫ'}\n💤 Спящий режим: {'🔴 ВКЛ' if sleep_mode else '🟢 ВЫКЛ'}\n⚖️ Модерация: {'🟢 ВКЛ' if moderation_enabled else '🔴 ВЫКЛ'}\n🎮 Игры: {'🟢 ВКЛ' if games_enabled else '🔴 ВЫКЛ'}",
        parse_mode="HTML", reply_markup=admin_keyboard()
    )

def get_maintenance_text():
    return "━━━━━━━━━━━━━━━━━━━━━━\n🔧 <b>ВЕДУТСЯ ТЕХНИЧЕСКИЕ РАБОТЫ</b>\n━━━━━━━━━━━━━━━━━━━━━━\n\n⚙️ Бот временно недоступен. Попробуйте позже.\n\n━━━━━━━━━━━━━━━━━━━━━━\n🔴 Приносим извинения!\n━━━━━━━━━━━━━━━━━━━━━━"

# ==================================================
# FLASK
# ==================================================

@app.route("/")
def home():
    return "Bot is running."

def run_web():
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))

# ==================================================
# ОБРАБОТЧИКИ
# ==================================================

@bot.message_handler(commands=["start"])
def start(message):
    if message.chat.type != "private": return
    uid = message.from_user.id
    register_user(message.from_user)
    
    if sleep_mode and uid != OWNER_ID: return
            
    if maintenance_mode and uid != OWNER_ID and not is_chief(uid) and not is_tech(uid):
        bot.send_message(uid, get_maintenance_text(), parse_mode="HTML")
        return

    waiting_for_player_action.pop(uid, None)
    waiting_for_admin_action.pop(uid, None)

    if not has_full_access(uid):
        player_menu(uid)
        return
    admin_menu(uid)

# ... ВСТАВЬ СЮДА ВСЕ ОСТАЛЬНЫЕ ОБРАБОТЧИКИ (варны, муты, игры) ...

if __name__ == "__main__":
    if not TOKEN:
        print("ОШИБКА: Переменная BOT_TOKEN не установлена на Render!")
    else:
        Thread(target=run_web, daemon=True).start()
        bot.infinity_polling(timeout=10, long_polling_timeout=5, skip_pending=True)
