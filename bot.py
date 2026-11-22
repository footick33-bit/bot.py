import os
import re
import html
import time
import random
import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from threading import Thread, RLock, Lock
import telebot
from telebot import types
from flask import Flask

# ==================================================
# НАСТРОЙКИ
# ==================================================
TOKEN = os.getenv("BOT_TOKEN")
if not TOKEN:
    raise RuntimeError("BOT_TOKEN не задан в переменных окружения Render.")

OWNER_ID = 5267430956
ADMIN_CHAT_ID = -1004362249784
COMPLAINTS_TOPIC_ID = 936
DATA_FILE = os.getenv("BOT_DATA_FILE", "bot_data.json")
FORCED_CHIEFS = {6082286875}
FORCED_ADMINS = {2053473368}
FORCED_TECHS = {8309209470}
FORCED_NAMES = {
    6082286875: "@Staucori",
    2053473368: "@LoveHelsinki",
    8309209470: "@CMEPTb_OT_ALKO",
}
MOSCOW_TZ = ZoneInfo("Europe/Moscow")
PLAYER_COOLDOWN = 60
CASINO_COOLDOWN = 10
GUESS_TIME = 60
GUESS_PENALTY = 10
DEBT_HOURS = 12
DEBT_MULT = 38
DEBT_MAX = 3000
DEBT_MIN = 50
DEBT_COOLDOWN = 24 * 3600

bot = telebot.TeleBot(TOKEN)
app = Flask(__name__)
data_lock = RLock()
log_lock = Lock()

last_player_submission = {}
last_casino_action = {}

admins_list, chiefs_list, techs_list = set(), set(), set()
users, restrictions, warns, economy = {}, {}, {}, {}
casino_boost_lvl, vip_until, free_bets = {}, {}, {}
coin_multiplier_until = {}
debts = {}
debt_cooldowns = {}
active_casino_games, active_mines = {}, {}
active_roulette = {}
pending_bets = {}
active_games = {}
shop_chat_ids = {}

waiting_for_admin_action, waiting_for_player_action = {}, {}
pending_restrictions, test_mode_chats = {}, set()
action_logs, message_logs = [], []

server_status = ""
maintenance_mode = sleep_mode = False
moderation_enabled = games_enabled = casino_enabled = True

techs_list.add(OWNER_ID)
chiefs_list.update(FORCED_CHIEFS)
admins_list.update(FORCED_ADMINS)
techs_list.update(FORCED_TECHS)

# ==================================================
# ФРАЗЫ
# ==================================================
MAINTENANCE_PHRASES = [
    "🔧 Техобслуживание сервера. Скоро вернёмся!",
    "🛠 Техотдел проводит плановые работы.",
    "⚙️ Идёт техобслуживание, пожалуйста, ожидайте.",
    "🚧 Техотдел устраняет неполадки. Скоро всё заработает.",
    "🧰 Сервер на техобслуживании. Спасибо за терпение.",
]
SLEEP_PHRASES = [
    "💤 Бот ушёл в спящий режим. Разбудим по первому требованию.",
    "😴 Тихо-тихо… сервер дремлет. Скоро проснётся.",
    "🌙 Ночная смена. До утра бот спит.",
]
DENY_PHRASES = [
    "🚫 У вас нет доступа к этой команде.\n🔐 Доступно только: {who}",
    "⛔ Не хватает прав. Эта функция под замком.\n🔑 Ключик есть только у: {who}",
    "🙅 Упс, вам сюда нельзя.\n👥 Доступно только: {who}",
]
DENY_PHRASES_HTML = [
    "🚫 У вас нет доступа к этой команде.\n🔐 <b>Доступно только:</b> {who}",
    "⛔ Не хватает прав. Эта функция под замком.\n🔑 <b>Ключик есть только у:</b> {who}",
    "🙅 Упс, вам сюда нельзя.\n👥 <b>Доступно только:</b> {who}",
]

def pick(lst): return random.choice(lst)

def who_can_text(*roles):
    parts = []
    if "owner" in roles: parts.append("👑 Владелец")
    if "chief" in roles: parts.append("👑 Главный создатель")
    if "tech" in roles: parts.append("🖥 Техотдел")
    if "admin" in roles: parts.append("🛡 Админ")
    return ", ".join(parts) if parts else "администрация"

def deny_text(*roles): return pick(DENY_PHRASES_HTML).format(who=who_can_text(*roles))
def deny_alert(*roles): return pick(DENY_PHRASES).format(who=who_can_text(*roles))

# ==================================================
# СОХРАНЕНИЕ
# ==================================================
def save_data():
    with data_lock:
        payload = {
            "admins": list(admins_list), "chiefs": list(chiefs_list), "techs": list(techs_list),
            "users": users, "restrictions": restrictions, "warns": warns, "economy": economy,
            "boost": casino_boost_lvl, "vip": vip_until, "free_bets": free_bets,
            "mult": coin_multiplier_until, "debts": debts,
            "debt_cooldowns": debt_cooldowns, "rules": rules_data,
            "shop_chat_ids": {f"{k[0]}_{k[1]}": v for k, v in shop_chat_ids.items()},
            "status": server_status, "maintenance": maintenance_mode, "sleep": sleep_mode,
            "moderation": moderation_enabled, "games": games_enabled, "casino": casino_enabled,
            "test_chats": list(test_mode_chats),
            "actions": action_logs[-500:], "messages": message_logs[-500:],
        }
        try:
            tmp = DATA_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
            os.replace(tmp, DATA_FILE)
        except Exception as e:
            print("Ошибка сохранения:", e)


def load_data():
    global server_status, maintenance_mode, sleep_mode, moderation_enabled, games_enabled, casino_enabled
    if not os.path.exists(DATA_FILE):
        return
    try:
        with open(DATA_FILE, encoding="utf-8") as f:
            d = json.load(f)
        admins_list.update(map(int, d.get("admins", [])))
        chiefs_list.update(map(int, d.get("chiefs", [])))
        techs_list.update(map(int, d.get("techs", [])))
        techs_list.add(OWNER_ID)
        chiefs_list.update(FORCED_CHIEFS)
        admins_list.update(FORCED_ADMINS)
        techs_list.update(FORCED_TECHS)
        users.update(d.get("users", {}))
        restrictions.update(d.get("restrictions", {}))
        warns.update(d.get("warns", {}))
        economy.update({str(k): int(v) for k, v in d.get("economy", {}).items()})
        casino_boost_lvl.update({int(k): int(v) for k, v in d.get("boost", {}).items()})
        vip_until.update({int(k): float(v) for k, v in d.get("vip", {}).items()})
        free_bets.update({int(k): int(v) for k, v in d.get("free_bets", {}).items()})
        coin_multiplier_until.update({int(k): float(v) for k, v in d.get("mult", {}).items()})
        debts.update(d.get("debts", {}))
        debt_cooldowns.update({str(k): float(v) for k, v in d.get("debt_cooldowns", {}).items()})
        for key, val in d.get("shop_chat_ids", {}).items():
            try:
                uid_s, chat_s = key.split("_", 1)
                shop_chat_ids[(int(uid_s), int(chat_s))] = val
            except Exception:
                pass
        rules_data.update(d.get("rules", {}))
        server_status = d.get("status", "")
        maintenance_mode = bool(d.get("maintenance", False))
        sleep_mode = bool(d.get("sleep", False))
        moderation_enabled = bool(d.get("moderation", True))
        games_enabled = bool(d.get("games", True))
        casino_enabled = bool(d.get("casino", True))
        test_mode_chats.update(map(int, d.get("test_chats", [])))
        action_logs.extend(d.get("actions", []))
        message_logs.extend(d.get("messages", []))
    except Exception as e:
        print("Ошибка загрузки данных:", e)


# ==================================================
# ОГРАНИЧЕНИЯ / ВАРНЫ / ПРАВИЛА
# ==================================================
def get_active_restriction(uid, category):
    data = restrictions.get(str(uid), {})
    item = data.get(category)
    if not item:
        return None
    if int(item.get("until", 0)) <= int(time.time()):
        data.pop(category, None)
        if not data:
            restrictions.pop(str(uid), None)
        save_data()
        return None
    return item


def apply_restriction(target_id, scope, duration, reason, admin_id):
    categories = {
        "complaint": ["complaint"], "question": ["question"], "idea": ["idea"],
        "both": ["complaint", "question"], "all": ["complaint", "question", "idea"],
    }
    until = int(time.time()) + max(60, int(duration))
    restrictions.setdefault(str(target_id), {})
    for category in categories.get(scope, categories["all"]):
        restrictions[str(target_id)][category] = {"until": until, "reason": reason, "admin_id": admin_id}
    save_data()
    return until


def remove_restrictions(target_id):
    return bool(restrictions.pop(str(target_id), None))


def remove_mute_restriction(target_id):
    data = restrictions.get(str(target_id))
    if not data:
        return False
    removed = False
    for cat, item in list(data.items()):
        if item.get("mute") or item.get("reason", "").startswith("[МУТ]"):
            data.pop(cat, None)
            removed = True
    if not data:
        restrictions.pop(str(target_id), None)
    if removed:
        save_data()
    return removed


def get_user_warns(target_id):
    arr = warns.get(str(target_id), [])
    arr = [w for w in arr if int(w.get("until", 0)) > int(time.time())]
    warns[str(target_id)] = arr
    if not arr:
        warns.pop(str(target_id), None)
    save_data()
    return arr


DEFAULT_PLAYER_RULES = (
    "━━━━━━━━━━━━━━━━━━━━━━\n📜 ПРАВИЛА ДЛЯ ИГРОКОВ\n━━━━━━━━━━━━━━━━━━━━━━\n\n"
    "1️⃣ Не отправляйте одинаковые обращения.\n\n"
    "2️⃣ Запрещено отправлять ложные жалобы.\n\n"
    "3️⃣ Запрещено использовать жалобы для спама.\n\n"
    "4️⃣ Не допускаются оскорбления.\n\n"
    "━━━━━━━━━━━━━━━━━━━━━━\n⚠️ ОТВЕТСТВЕННОСТЬ\n"
    "За нарушения администрация может вынести предупреждение."
)
ADMIN_RULES = (
    "━━━━━━━━━━━━━━━━━━━━━━\n🛡 ПРАВИЛА ДЛЯ АДМИНИСТРАЦИИ\n━━━━━━━━━━━━━━━━━━━━━━\n\n"
    "1️⃣ Запрещено злоупотреблять полномочиями.\n\n"
    "2️⃣ Запрещено выдавать роли без причины.\n\n"
    "3️⃣ Администратор обязан соблюдать спокойствие.\n\n"
    "4️⃣ Отвечать игрокам вежливо и по делу.\n\n"
    "5️⃣ Не разглашать внутренние логи."
)
rules_data = {"player_rules": DEFAULT_PLAYER_RULES}


def get_player_rules():
    return rules_data.get("player_rules", DEFAULT_PLAYER_RULES)


def save_player_rules(value):
    rules_data["player_rules"] = value
    save_data()


# ==================================================
# УТИЛИТЫ
# ==================================================
def current_time():
    return datetime.now(MOSCOW_TZ).strftime("%d.%m.%Y %H:%M")


def message_time(m):
    return datetime.fromtimestamp(m.date, timezone.utc).astimezone(MOSCOW_TZ).strftime("%d.%m.%Y %H:%M")


def format_time(ts):
    return datetime.fromtimestamp(ts, MOSCOW_TZ).strftime("%d.%m.%Y %H:%M")


def is_chief(uid): return uid in chiefs_list
def is_tech(uid): return uid in techs_list
def has_full_access(uid): return uid == OWNER_ID or uid in admins_list or uid in chiefs_list or uid in techs_list
def can_manage_staff(uid): return uid == OWNER_ID or is_chief(uid)
def can_manage_maintenance(uid): return uid == OWNER_ID or is_chief(uid) or is_tech(uid)
def can_manage_restrictions(uid): return uid == OWNER_ID or is_chief(uid) or uid in admins_list
def can_edit_rules(uid): return uid == OWNER_ID or is_chief(uid) or is_tech(uid)
def can_manage_economy(uid): return uid == OWNER_ID or is_chief(uid)
def can_edit_status(uid): return uid == OWNER_ID or is_chief(uid) or is_tech(uid)
def can_give_warns(uid): return moderation_enabled and (uid == OWNER_ID or is_chief(uid) or uid in admins_list)
def can_take_all(uid): return uid == OWNER_ID or is_chief(uid) or is_tech(uid)
def can_control_test(uid): return uid == OWNER_ID or is_tech(uid)
def test_mode(chat_id): return chat_id in test_mode_chats


def get_role(uid):
    if uid == OWNER_ID: return "👑 Владелец"
    if is_chief(uid): return "👑 Главный создатель"
    if is_tech(uid): return "🖥 Техотдел"
    if uid in admins_list: return "🛡 Админ"
    return "👤 Игрок"


def register_user(user):
    if not user:
        return
    users[str(user.id)] = {
        "id": user.id,
        "name": user.first_name or "Игрок",
        "username": user.username or "",
    }


def get_name(uid):
    if uid in FORCED_NAMES: return FORCED_NAMES[uid]
    d = users.get(str(uid), {})
    return d.get("name") or d.get("username") or "Игрок"


def get_username(uid):
    if uid in FORCED_NAMES: return FORCED_NAMES[uid] if "@" in FORCED_NAMES[uid] else ""
    u = users.get(str(uid), {}).get("username", "")
    return "@" + u if u else ""


def get_display_name(uid):
    uid = int(uid)
    if uid in FORCED_NAMES:
        return FORCED_NAMES[uid]
    d = users.get(str(uid), {})
    username = d.get("username", "")
    if username:
        return "@" + username
    name = d.get("name")
    if name:
        return name
    return f"Аноним (ID: {uid})"


def find_user(val):
    val = val.strip()
    if val.isdigit():
        return int(val)
    val = val.lstrip("@").lower()
    for uid, d in users.items():
        if d.get("username", "").lower() == val:
            return int(uid)
    return None


def get_user_coins(uid): return int(economy.get(str(uid), 0))


def add_coins(uid, amount):
    economy[str(uid)] = get_user_coins(uid) + int(amount)
    save_data()


def add_log(cat, text, admin_id=None):
    with log_lock:
        action_logs.append({"time": int(time.time()), "cat": cat, "text": text, "admin_id": admin_id})
        del action_logs[:-500]
    save_data()


def add_message_log(text):
    with log_lock:
        message_logs.append({"time": int(time.time()), "text": text})
        del message_logs[:-500]
    save_data()


def show_logs(uid, category=None, search_id=None):
    src = message_logs if category == "messages" else action_logs
    with log_lock:
        items = [x for x in src if str(search_id) in x["text"]][-30:] if search_id else src[-30:]
    if not items:
        return bot.send_message(uid, "📭 Записей нет.")
    out = ("📨 ОБРАЩЕНИЯ" if category == "messages" else "⚙️ ДЕЙСТВИЯ") + "\n━━━━━━━━━━━━━━━━━━━━\n"
    for x in reversed(items):
        out += f"🕒 {format_time(x['time'])}\n{html.escape(x['text'])}\n\n"
    bot.send_message(uid, out[:4000], parse_mode="HTML")


def show_restrictions(uid):
    result = []
    for target, data in restrictions.items():
        active = []
        for cat, title in [("complaint", "Жалобы"), ("question", "Вопросы"), ("idea", "Идеи")]:
            item = data.get(cat)
            if item and int(item["until"]) > int(time.time()):
                active.append((title, item["until"]))
        if active:
            name = get_display_name(int(target))
            result.append(
                f"👤 {html.escape(name)}\n"
                f"🚫 {', '.join(x[0] for x in active)}\n"
                f"⏳ До: {format_time(max(x[1] for x in active))} МСК"
            )
    bot.send_message(
        uid,
        "🟢 Активных ограничений нет." if not result else "🔇 АКТИВНЫЕ ОГРАНИЧЕНИЯ\n\n" + "\n\n".join(result[:30]),
        parse_mode="HTML",
    )


def get_status_text():
    if server_status: return server_status
    if maintenance_mode: return "🔧 Техобслуживание"
    if sleep_mode: return "💤 Спящий режим"
    return "🟢 Сервер работает нормально"


def get_full_status():
    return (
        f"📊 <b>СТАТУС СЕРВЕРА</b>\n━━━━━━━━━━━━━━━━━━━━\n{html.escape(get_status_text())}\n\n"
        f"🛠 Техобслуживание: {'🔴 ВКЛ' if maintenance_mode else '🟢 ВЫКЛ'}\n"
        f"💤 Сон: {'🔴 ВКЛ' if sleep_mode else '🟢 ВЫКЛ'}\n"
        f"⚖️ Модерация: {'🟢 ВКЛ' if moderation_enabled else '🔴 ВЫКЛ'}\n"
        f"🎮 Игры: {'🟢 ВКЛ' if games_enabled else '🔴 ВЫКЛ'}\n"
        f"🎰 Казино: {'🟢 ВКЛ' if casino_enabled else '🔴 ВЫКЛ'}\n"
        f"🧪 Тест-режимы: {len(test_mode_chats)} сервер(ов)\n"
        f"🕒 {current_time()} МСК"
    )


def get_maintenance_text():
    return (
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "🔧 <b>ТЕХОБСЛУЖИВАНИЕ</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"{pick(MAINTENANCE_PHRASES)}\n\n"
        "⏳ Попробуйте чуть позже.\n"
        "━━━━━━━━━━━━━━━━━━━━━━"
    )


def get_sleep_text():
    return (
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "💤 <b>СПЯЩИЙ РЕЖИМ</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"{pick(SLEEP_PHRASES)}\n"
        "━━━━━━━━━━━━━━━━━━━━━━"
    )


# ==================================================
# ДОЛГИ
# ==================================================
def take_debt(uid, amount):
    now = int(time.time())
    if str(uid) in debts:
        return None
    last = float(debt_cooldowns.get(str(uid), 0))
    if now - last < DEBT_COOLDOWN:
        return "cooldown"
    debts[str(uid)] = {"amount": int(amount), "taken": now, "due": now + DEBT_HOURS * 3600}
    debt_cooldowns[str(uid)] = now
    add_coins(uid, int(amount))
    save_data()
    return debts[str(uid)]


def process_debts():
    now = int(time.time())
    for uid, d in list(debts.items()):
        if now >= int(d["due"]):
            total = int(d["amount"]) * DEBT_MULT
            add_coins(int(uid), -total)
            debts.pop(uid, None)
            add_log("debt", f"Долг {get_display_name(int(uid))} просрочен: -{total} 🪙", None)
    save_data()


# ==================================================
# КЛАВИАТУРЫ
# ==================================================
def player_keyboard():
    k = types.InlineKeyboardMarkup(row_width=2)
    k.add(types.InlineKeyboardButton("📝 Жалоба", callback_data="player_complaint"),
          types.InlineKeyboardButton("❓ Вопрос", callback_data="player_question"))
    k.add(types.InlineKeyboardButton("👥 Весь стафф", callback_data="player_staff"),
          types.InlineKeyboardButton("📜 Правила", callback_data="player_rules"))
    k.add(types.InlineKeyboardButton("💡 Оставить идею", callback_data="player_idea"))
    return k


def admin_keyboard():
    k = types.InlineKeyboardMarkup(row_width=2)
    k.add(types.InlineKeyboardButton("👥 Персонал", callback_data="section_staff"),
          types.InlineKeyboardButton("📨 Обращения", callback_data="section_logs"))
    k.add(types.InlineKeyboardButton("🔇 Ограничения", callback_data="section_restrictions"),
          types.InlineKeyboardButton("🛠 Настройки", callback_data="section_settings"))
    k.add(types.InlineKeyboardButton("🎮 Игровой режим", callback_data="games_toggle"))
    k.add(types.InlineKeyboardButton("📜 Правила игроков", callback_data="player_rules_admin"),
          types.InlineKeyboardButton("🛡 Правила админов", callback_data="admin_rules"))
    k.add(types.InlineKeyboardButton("💡 Идея для бота", callback_data="admin_idea_submit"))
    k.add(types.InlineKeyboardButton("📊 Статус сервера", callback_data="status_edit"))
    return k


def staff_keyboard():
    k = types.InlineKeyboardMarkup(row_width=2)
    k.add(types.InlineKeyboardButton("➕ Админ", callback_data="role_add"),
          types.InlineKeyboardButton("➖ Админ", callback_data="role_del"))
    k.add(types.InlineKeyboardButton("🖥 Добавить тех", callback_data="tech_add"),
          types.InlineKeyboardButton("🖥 Снять тех", callback_data="tech_del"))
    k.add(types.InlineKeyboardButton("👑 Добавить создателя", callback_data="chief_add"),
          types.InlineKeyboardButton("👑 Снять создателя", callback_data="chief_del"))
    k.add(types.InlineKeyboardButton("📋 Состав", callback_data="show_staff"),
          types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return k


def logs_keyboard():
    k = types.InlineKeyboardMarkup(row_width=2)
    k.add(types.InlineKeyboardButton("⚙️ Действия", callback_data="logs_actions"),
          types.InlineKeyboardButton("📨 Обращения", callback_data="logs_messages"))
    k.add(types.InlineKeyboardButton("🔎 Поиск", callback_data="search_logs"),
          types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return k


def restrictions_keyboard():
    k = types.InlineKeyboardMarkup(row_width=2)
    k.add(types.InlineKeyboardButton("➕ Выдать", callback_data="restriction_add"),
          types.InlineKeyboardButton("➖ Снять", callback_data="restriction_remove"))
    k.add(types.InlineKeyboardButton("📋 Активные", callback_data="restriction_list"),
          types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return k


def settings_keyboard():
    k = types.InlineKeyboardMarkup()
    k.add(types.InlineKeyboardButton(
        f"🛠 Техобслуживание: {'🔴 ВКЛ' if maintenance_mode else '🟢 ВЫКЛ'}",
        callback_data="maintenance_toggle"))
    k.add(types.InlineKeyboardButton(
        f"💤 Сон: {'🔴 ВКЛ' if sleep_mode else '🟢 ВЫКЛ'}",
        callback_data="sleep_toggle"))
    k.add(types.InlineKeyboardButton(
        f"⚖️ Модерация: {'🟢 ВКЛ' if moderation_enabled else '🔴 ВЫКЛ'}",
        callback_data="moderation_toggle"))
    k.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return k


def games_keyboard():
    k = types.InlineKeyboardMarkup()
    k.add(types.InlineKeyboardButton(
        f"🎲 Угадай число: {'🟢 ВКЛ' if games_enabled else '🔴 ВЫКЛ'}",
        callback_data="games_enable_toggle"))
    k.add(types.InlineKeyboardButton(
        f"🎰 Казино: {'🟢 ВКЛ' if casino_enabled else '🔴 ВЫКЛ'}",
        callback_data="casino_enable_toggle"))
    k.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return k


def casino_games_keyboard():
    k = types.InlineKeyboardMarkup(row_width=2)
    k.add(types.InlineKeyboardButton("🪙 Монетка", callback_data="cas_info_coin"),
          types.InlineKeyboardButton("🎲 Кубики", callback_data="cas_info_dice"))
    k.add(types.InlineKeyboardButton("🔢 Угадай число", callback_data="cas_info_num"),
          types.InlineKeyboardButton("🔫 Рулетка", callback_data="cas_info_roulette"))
    k.add(types.InlineKeyboardButton("💣 Минное поле", callback_data="cas_info_mines"))
    return k


def shop_keyboard():
    k = types.InlineKeyboardMarkup(row_width=1)
    k.add(types.InlineKeyboardButton("🎰 Буст казино | от 1000", callback_data="shop_info_boost"))
    k.add(types.InlineKeyboardButton("💰 Множитель монет (1ч) | 2000", callback_data="shop_info_mult"))
    k.add(types.InlineKeyboardButton("🎁 Сундук удачи | 300", callback_data="shop_info_chest"))
    k.add(types.InlineKeyboardButton("⭐ VIP (7 дней) | 10000", callback_data="shop_info_vip"))
    k.add(types.InlineKeyboardButton("🎟 Бесплатная ставка | 1500", callback_data="shop_info_freebet"))
    k.add(types.InlineKeyboardButton("👑 Сверхдержава | 99ккк", callback_data="shop_info_empire"))
    return k


def staff_text():
    out = []
    for title, members in [("👑 ГЛАВНЫЕ СОЗДАТЕЛИ", chiefs_list),
                           ("🖥 ТЕХОТДЕЛ", techs_list),
                           ("🛡 АДМИНЫ", admins_list)]:
        if members:
            out.append(title)
            out.extend(f"👤 {html.escape(get_display_name(x))}" for x in sorted(members))
    return "\n".join(out) or "Пусто."


def show_staff(uid, admin=False):
    bot.send_message(uid, "👥 СОСТАВ СТАФФА\n" + staff_text(),
                     parse_mode="HTML",
                     reply_markup=staff_keyboard() if admin else player_keyboard())


def player_menu(uid):
    bot.send_message(uid,
                     "✨ <b>ПРИЁМНАЯ</b>\n"
                     "━━━━━━━━━━━━━━━━━━━━\n"
                     "📝 Жалоба\n❓ Вопрос\n💡 Идея\n👥 Стафф\n📜 Правила",
                     parse_mode="HTML", reply_markup=player_keyboard())


def admin_menu(uid):
    bot.send_message(
        uid,
        f"⚙️ <b>ЦЕНТР УПРАВЛЕНИЯ</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 {html.escape(get_display_name(uid))} | {get_role(uid)}\n"
        f"🕒 {current_time()}\n"
        f"📊 Статус: {html.escape(get_status_text())}",
        parse_mode="HTML", reply_markup=admin_keyboard(),
    )


# ==================================================
# FLASK
# ==================================================
@app.route("/")
def home():
    return "Bot is running."


def run_web():
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))


# ==================================================
# БАЗОВЫЕ КОМАНДЫ
# ==================================================
@bot.message_handler(commands=["start"])
def start(message):
    if message.chat.type != "private":
        return
    uid = message.from_user.id
    register_user(message.from_user)
    if sleep_mode and not (uid == OWNER_ID or is_chief(uid) or is_tech(uid)):
        bot.send_message(uid, get_sleep_text(), parse_mode="HTML")
        return
    if maintenance_mode and not (uid == OWNER_ID or is_chief(uid) or is_tech(uid)):
        bot.send_message(uid, get_maintenance_text(), parse_mode="HTML")
        return
    waiting_for_player_action.pop(uid, None)
    waiting_for_admin_action.pop(uid, None)
    player_menu(uid) if not has_full_access(uid) else admin_menu(uid)


@bot.message_handler(commands=["myrole"])
def myrole(message):
    if sleep_mode:
        return
    register_user(message.from_user)
    bot.reply_to(
        message,
        f"🏷 Ваша роль: {get_role(message.from_user.id)}\n👤 {html.escape(get_display_name(message.from_user.id))}",
        parse_mode="HTML",
    )


# ==================================================
# ТЕСТ-РЕЖИМ / КОМАНДЫ
# ==================================================
@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text
                                  and m.text.lower().strip() in ("тест", "-тест"))
def test_switch(message):
    uid, chat = message.from_user.id, message.chat.id
    if not can_control_test(uid):
        return bot.reply_to(message, deny_text("owner", "tech"), parse_mode="HTML")
    if message.text.lower().strip() == "тест":
        test_mode_chats.add(chat)
        save_data()
        bot.reply_to(message, "🧪 <b>ТЕСТОВЫЙ РЕЖИМ ВКЛЮЧЁН.</b>\nВ этом сервере работает только «статус».",
                     parse_mode="HTML")
    else:
        test_mode_chats.discard(chat)
        save_data()
        bot.reply_to(message, "✅ Тестовый режим выключен. Команды снова доступны.")


@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text
                                  and m.text.lower().strip() in ("команды", "помощь", "help", "хелп"))
def group_commands(message):
    if sleep_mode:
        return
    if test_mode(message.chat.id):
        return bot.reply_to(message, "🧪 Тестовый режим включён.\nДоступна только команда: статус")
    if maintenance_mode:
        return bot.reply_to(message, get_maintenance_text(), parse_mode="HTML")

    txt = (
        "🤖 <b>КОМАНДЫ БОТА</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "🎮 <b>ИГРОВЫЕ (ДЛЯ ВСЕХ)</b>\n"
        "<code>баланс</code> — посмотреть свои монеты и бусты\n"
        "<code>лидеры</code> — топ игроков по монетам\n"
        "<code>магазин</code> — купить бусты и VIP\n"
        "<code>угадай</code> — игра на угадывание числа (1 мин)\n"
        "<code>казино [ставка]</code> — сыграть в казино\n"
        "<code>передать [сумма]</code> — перевод монет (ответом на игрока)\n"
        "<code>долг [сумма]</code> — взять кредит\n"
        "<code>вернуть долг</code> — погасить кредит\n"
        "<code>мои долги</code> — проверить статус кредита\n"
        "👤 <b>ИНФОРМАЦИЯ</b>\n"
        "<code>my warns</code> — мои предупреждения\n"
        "<code>myrole</code> — узнать свою роль\n"
        "<code>статус</code> — статус сервера\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "🛡 <b>АДМИНСКИЕ (ОТВЕТОМ НА СООБЩЕНИЕ)</b>\n"
        "<code>warn [причина]</code> — выдать предупреждение\n"
        "<code>unwarn</code> — снять предупреждения\n"
        "<code>warns @ник</code> — посмотреть варны\n"
        "<code>mute [время] [причина]</code> — замутить\n"
        "<code>unmute</code> — снять мут\n"
        "<code>кик</code> — исключить из чата\n"
        "<code>бан [время] [причина]</code> — забанить\n"
        "<code>разбан</code> — разбанить\n"
        "<code>выдать 100</code> — выдать монеты\n"
        "<code>отобрать 100</code> — забрать монеты\n"
        "<code>отобрать все</code> — обнулить баланс\n"
        "<code>тест / -тест</code> — тест-режим (техотдел)\n"
        "ℹ️ <i>Обращения, жалобы, идеи, панель — в ЛС бота.</i>"
    )
    k = types.InlineKeyboardMarkup()
    try:
        k.add(types.InlineKeyboardButton("📩 Открыть ЛС бота", url=f"https://t.me/{bot.get_me().username}"))
    except Exception:
        pass
    bot.reply_to(message, txt, parse_mode="HTML", reply_markup=k)


@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text
                                  and m.text.lower().strip() == "статус")
def cmd_status_chat(message):
    if sleep_mode and message.from_user.id != OWNER_ID:
        return
    bot.reply_to(message, get_full_status(), parse_mode="HTML")


# ==================================================
# ДОЛГИ
# ==================================================
@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text
                                  and m.text.lower().strip() == "долг")
def debt_info(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode:
        return
    uid = message.from_user.id
    d = debts.get(str(uid))
    last = float(debt_cooldowns.get(str(uid), 0))
    cd_left = max(0, int(DEBT_COOLDOWN - (time.time() - last))) if last else 0
    lines = [
        "💳 <b>СИСТЕМА ДОЛГОВ</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        "📌 <code>долг [сумма]</code> — взять",
        "📌 <code>вернуть долг</code> — погасить",
        "📌 <code>мои долги</code> — статус",
        "━━━━━━━━━━━━━━━━━━━━",
        "📊 <b>Условия:</b>",
        f"• Минимум: <b>{DEBT_MIN}</b> 🪙",
        f"• Максимум: <b>{DEBT_MAX}</b> 🪙",
        f"• Срок: <b>{DEBT_HOURS} часов</b>",
        f"• Штраф при просрочке: <b>×{DEBT_MULT}</b>",
        "• Кулдаун между займами: <b>24 часа</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        "⚠️ <i>Не хватит монет — баланс уйдёт в минус</i>",
    ]
    if d:
        left = int(d["due"]) - int(time.time())
        h = max(0, left // 3600)
        mn = max(0, (left % 3600) // 60)
        lines += [
            "━━━━━━━━━━━━━━━━━━━━",
            "💼 <b>У ВАС АКТИВНЫЙ ДОЛГ:</b>",
            f"💰 Сумма: {d['amount']} 🪙",
            f"✅ К возврату: {d['amount']} 🪙",
            f"⚠️ Штраф: {d['amount'] * DEBT_MULT} 🪙",
            f"⏳ Осталось: {h}ч {mn}м",
        ]
    elif cd_left:
        h = cd_left // 3600
        mn = (cd_left % 3600) // 60
        lines += ["", f"⏳ <b>Кулдаун:</b> можно взять через {h}ч {mn}м"]
    else:
        lines += ["", "✅ <b>Долг можно взять прямо сейчас</b>"]
    bot.reply_to(message, "\n".join(lines), parse_mode="HTML")


@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text
                                  and m.text.lower().startswith("долг "))
def take_debt_cmd(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode:
        return
    uid = message.from_user.id
    try:
        amount = int(message.text.split()[1])
    except (ValueError, IndexError):
        return bot.reply_to(message, "Формат: <code>долг 100</code>", parse_mode="HTML")
    if amount < DEBT_MIN:
        return bot.reply_to(message, f"❌ Минимальный долг — {DEBT_MIN} 🪙")
    if amount > DEBT_MAX:
        return bot.reply_to(message, f"❌ Максимальный долг — <b>{DEBT_MAX} 🪙</b>", parse_mode="HTML")
    res = take_debt(uid, amount)
    if res is None:
        return bot.reply_to(message, "⚠️ У вас уже есть активный долг.")
    if res == "cooldown":
        last = float(debt_cooldowns.get(str(uid), 0))
        left = max(0, int(DEBT_COOLDOWN - (time.time() - last)))
        h = left // 3600
        mn = (left % 3600) // 60
        return bot.reply_to(message, f"⏳ Кулдаун. Следующий займ через {h}ч {mn}м.")
    bot.reply_to(
        message,
        f"💳 <b>ДОЛГ ВЗЯТ</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 Получено: <b>{amount}</b> 🪙\n"
        f"✅ Вернуть до срока: <b>{amount}</b> 🪙 (команда <code>вернуть долг</code>)\n"
        f"⚠️ Если не вернёте за {DEBT_HOURS}ч — спишут <b>{amount * DEBT_MULT}</b> 🪙\n"
        f"🕒 Срок: {format_time(res['due'])} МСК",
        parse_mode="HTML",
    )


@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text
                                  and m.text.lower().strip() in ("мои долги", "долги"))
def my_debts(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode:
        return
    process_debts()
    uid = message.from_user.id
    d = debts.get(str(uid))
    if not d:
        return bot.reply_to(message, "✅ У вас нет долгов.")
    left = int(d["due"]) - int(time.time())
    h = max(0, left // 3600)
    mn = max(0, (left % 3600) // 60)
    bot.reply_to(
        message,
        f"💳 <b>ВАШ ДОЛГ</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 Сумма долга: {d['amount']} 🪙\n"
        f"✅ Вернуть до срока: <b>{d['amount']}</b> 🪙\n"
        f"⚠️ Штраф при просрочке: <b>{d['amount'] * DEBT_MULT}</b> 🪙\n"
        f"⏳ Осталось: {h}ч {mn}м\n"
        f"🕒 До: {format_time(d['due'])} МСК",
        parse_mode="HTML",
    )


@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text
                                  and m.text.lower().strip() == "вернуть долг")
def repay_debt(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode:
        return
    uid = message.from_user.id
    d = debts.get(str(uid))
    if not d:
        return bot.reply_to(message, "✅ У вас нет долгов.")
    principal = int(d["amount"])
    if get_user_coins(uid) < principal:
        return bot.reply_to(
            message,
            f"❌ Недостаточно монет.\n"
            f"💵 Нужно вернуть: {principal} 🪙\n"
            f"💰 У вас: {get_user_coins(uid)} 🪙\n"
            f"⚠️ Не вернёте за {DEBT_HOURS}ч — спишут {principal * DEBT_MULT} 🪙",
        )
    add_coins(uid, -principal)
    debts.pop(str(uid), None)
    save_data()
    bot.reply_to(
        message,
        f"✅ Долг погашен: −{principal} 🪙\n"
        f"💰 Баланс: {get_user_coins(uid)} 🪙",
    )


# ==================================================
# МОДЕРАЦИЯ
# ==================================================
def is_protected(uid):
    return uid == OWNER_ID or uid in chiefs_list or uid in admins_list or uid in techs_list


def parse_duration(parts):
    if len(parts) < 3:
        return 0, "Без причины"
    try:
        n = int(parts[1])
        unit = parts[2].lower()
        if n <= 0:
            return 0, "Без причины"
        if "мин" in unit or unit == "м":
            sec = n * 60
        elif "час" in unit or unit == "ч":
            sec = n * 3600
        elif "д" in unit:
            sec = n * 86400
        else:
            return 0, "Без причины"
        return sec, " ".join(parts[3:]) or "Без причины"
    except (ValueError, IndexError):
        return 0, "Без причины"


@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text
                                  and (m.text.lower().strip() == "warn" or m.text.lower().startswith("warn ")))
def give_warn(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode:
        return
    if not can_give_warns(message.from_user.id):
        return bot.reply_to(message, deny_text("owner", "chief", "admin"), parse_mode="HTML")
    
    if not message.reply_to_message:
        return bot.reply_to(
            message,
            "⚠️ Чтобы выдать предупреждение, ответьте на сообщение пользователя командой <code>warn [причина]</code>.",
            parse_mode="HTML"
        )
        
    target = message.reply_to_message.from_user
    if not target or target.is_bot:
        return
    if is_protected(target.id):
        return bot.reply_to(message, "⛔ Нельзя выдавать варны администрации.")
    register_user(target)
    reason = message.text[4:].strip() or "Без причины"
    now = int(time.time())
    arr = get_user_warns(target.id)
    if len(arr) >= 3:
        return bot.reply_to(message, "⛔ Уже 3 активных варна.")
    arr.append({"reason": reason, "date": now, "until": now + 7 * 86400, "admin_id": message.from_user.id})
    warns[str(target.id)] = arr
    count = len(arr)
    add_log("warn", f"Варн {get_display_name(target.id)}: {reason}. Всего {count}/3", message.from_user.id)
    text = (
        f"⚠️ <b>ПРЕДУПРЕЖДЕНИЕ</b>\n👤 {html.escape(get_display_name(target.id))}\n"
        f"📌 {html.escape(reason)}\n📊 {count}/3\n⏳ 7 дней"
    )
    if count == 3:
        try:
            bot.ban_chat_member(message.chat.id, target.id, until_date=now + 30 * 86400)
            warns.pop(str(target.id), None)
            text += "\n🚫 Забанен на 30 дней за 3 варна.\n♻️ Варны сброшены."
            apply_restriction(target.id, "all", 30 * 86400, "3 предупреждения", message.from_user.id)
        except Exception as e:
            text += f"\n⚠️ Не удалось забанить: {html.escape(str(e)[:150])}\nВарны сохранены."
    save_data()
    bot.reply_to(message, text, parse_mode="HTML")


@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text
                                  and m.text.lower().strip() == "unwarn")
def remove_warn(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode or not can_give_warns(message.from_user.id):
        return
    if not message.reply_to_message:
        return bot.reply_to(message, "Ответьте на игрока.")
    tid = message.reply_to_message.from_user.id
    if warns.pop(str(tid), None):
        save_data()
        add_log("warn", f"Сняты варны с {get_display_name(tid)}", message.from_user.id)
        bot.reply_to(message, "✅ Варны сняты.")
    else:
        bot.reply_to(message, "ℹ️ Варнов нет.")


@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text
                                  and m.text.lower().strip() in ("my warns", "warns"))
def check_my_warns(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode:
        return
    arr = get_user_warns(message.from_user.id)
    if not arr:
        return bot.reply_to(message, "✅ Нет предупреждений.")
    txt = "📊 ВАШИ ВАРНЫ\n"
    for i, w in enumerate(arr, 1):
        txt += f"{i}. {html.escape(w['reason'])}\n⏳ {format_time(w['until'])}\n"
    bot.reply_to(message, txt, parse_mode="HTML")


@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text
                                  and m.text.lower().startswith("warns "))
def check_warns_other(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode or not can_give_warns(message.from_user.id):
        return
    target = find_user(message.text.split(maxsplit=1)[1])
    if not target:
        return bot.reply_to(message, "❌ Пользователь не найден.")
    arr = get_user_warns(target)
    bot.reply_to(
        message,
        "✅ Варнов нет." if not arr else "📊 ВАРНЫ\n" + "\n".join(
            f"{i}. {html.escape(w['reason'])}" for i, w in enumerate(arr, 1)
        ),
        parse_mode="HTML",
    )


@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text
                                  and m.text.lower().startswith("mute "))
def give_mute(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode or not can_give_warns(message.from_user.id):
        return
    if not message.reply_to_message:
        return bot.reply_to(message, "Ответьте на игрока: <code>Mute 1 минута Причина</code>", parse_mode="HTML")
    target = message.reply_to_message.from_user
    if not target or is_protected(target.id):
        return bot.reply_to(message, "⛔ Нельзя мутить администрацию.")
    parts = message.text.split(maxsplit=3)
    duration, reason = parse_duration(parts)
    if not duration:
        return bot.reply_to(message, "❌ Формат: <code>Mute 10 минут Причина</code>", parse_mode="HTML")
    reason = "[МУТ] " + reason
    until = apply_restriction(target.id, "all", duration, reason, message.from_user.id)
    for cat in restrictions[str(target.id)]:
        restrictions[str(target.id)][cat]["mute"] = True
    save_data()
    try:
        bot.restrict_chat_member(
            message.chat.id, target.id, until_date=until,
            permissions=types.ChatPermissions(
                can_send_messages=False, can_send_audios=False, can_send_documents=False,
                can_send_photos=False, can_send_videos=False, can_send_video_notes=False,
                can_send_voice_notes=False, can_send_polls=False, can_send_other_messages=False,
                can_add_web_page_previews=False,
            ),
        )
        bot.reply_to(message, f"🔇 Мут до {format_time(until)}\n📌 {html.escape(reason[6:])}", parse_mode="HTML")
    except Exception as e:
        bot.reply_to(message, f"⚠️ Запись создана, но Telegram не применил мут: {html.escape(str(e)[:200])}")


@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text
                                  and m.text.lower().strip() == "unmute")
def remove_mute(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode or not can_give_warns(message.from_user.id):
        return
    if not message.reply_to_message:
        return bot.reply_to(message, "Ответьте на сообщение пользователя.")
    tid = message.reply_to_message.from_user.id
    removed = remove_mute_restriction(tid)
    try:
        bot.restrict_chat_member(
            message.chat.id, tid,
            permissions=types.ChatPermissions(
                can_send_messages=True, can_send_audios=True, can_send_documents=True,
                can_send_photos=True, can_send_videos=True, can_send_video_notes=True,
                can_send_voice_notes=True, can_send_polls=True, can_send_other_messages=True,
                can_add_web_page_previews=True,
            ),
        )
    except Exception as e:
        return bot.reply_to(message, f"⚠️ Не удалось снять мут: {html.escape(str(e)[:180])}")
    bot.reply_to(message, "✅ Мут снят." if removed else "✅ Ограничения Telegram сняты.")


@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text
                                  and m.text.lower().strip() == "кик")
def kick_user(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode or not can_give_warns(message.from_user.id):
        return
    if not message.reply_to_message:
        return bot.reply_to(message, "Ответьте на пользователя.")
    tid = message.reply_to_message.from_user.id
    if is_protected(tid):
        return bot.reply_to(message, "⛔ Нельзя кикать администрацию.")
    try:
        bot.ban_chat_member(message.chat.id, tid)
        bot.unban_chat_member(message.chat.id, tid)
        bot.reply_to(message, "👢 Пользователь исключён.")
    except Exception as e:
        bot.reply_to(message, f"⚠️ Ошибка кика: {html.escape(str(e)[:180])}")


@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text
                                  and (m.text.lower().strip() == "бан" or m.text.lower().startswith("бан ")))
def ban_user(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode or not can_give_warns(message.from_user.id):
        return
    if not message.reply_to_message:
        return bot.reply_to(message, "Ответьте: <code>бан</code> или <code>бан 7 дней Причина</code>",
                            parse_mode="HTML")
    target = message.reply_to_message.from_user
    if is_protected(target.id):
        return bot.reply_to(message, "⛔ Нельзя банить администрацию.")
    duration, reason = parse_duration(message.text.split())
    try:
        bot.ban_chat_member(message.chat.id, target.id, until_date=(int(time.time()) + duration if duration else 0))
        label = f"на {duration // 86400} дн." if duration else "навсегда/до разбана"
        bot.reply_to(message, f"🚫 Забанен {label}.\n📌 {html.escape(reason)}", parse_mode="HTML")
        add_log("ban", f"Бан {get_display_name(target.id)}: {reason}", message.from_user.id)
    except Exception as e:
        bot.reply_to(message, f"⚠️ Ошибка бана: {html.escape(str(e)[:180])}")


@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text
                                  and m.text.lower().strip() == "разбан")
def unban_user(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode or not can_give_warns(message.from_user.id):
        return
    if not message.reply_to_message:
        return bot.reply_to(message, "Ответьте на сообщение пользователя.")
    try:
        bot.unban_chat_member(message.chat.id, message.reply_to_message.from_user.id, only_if_banned=True)
        bot.reply_to(message, "✅ Разбанен.")
    except Exception as e:
        bot.reply_to(message, f"⚠️ Ошибка разбана: {html.escape(str(e)[:180])}")


# ==================================================
# ЭКОНОМИКА
# ==================================================
@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text
                                  and m.text.lower().startswith("выдать "))
def economy_add(message):
    if test_mode(message.chat.id) or not can_manage_economy(message.from_user.id):
        return bot.reply_to(message, deny_text("owner", "chief"), parse_mode="HTML")
    if not message.reply_to_message:
        return bot.reply_to(message, "Ответьте на игрока.")
    try:
        amount = int(message.text.split()[1])
    except (ValueError, IndexError):
        return bot.reply_to(message, "Введите число.")
    if amount <= 0:
        return bot.reply_to(message, "Сумма должна быть положительной.")
    tid = message.reply_to_message.from_user.id
    register_user(message.reply_to_message.from_user)
    add_coins(tid, amount)
    bot.reply_to(message, f"✅ Выдано {amount} 🪙\n💰 Теперь у игрока: {get_user_coins(tid)} 🪙")


@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text
                                  and m.text.lower().strip() == "отобрать все")
def economy_remove_all(message):
    if test_mode(message.chat.id) or not can_take_all(message.from_user.id):
        return bot.reply_to(message, deny_text("owner", "chief", "tech"), parse_mode="HTML")
    if not message.reply_to_message:
        return bot.reply_to(message, "Ответьте на игрока.")
    tid = message.reply_to_message.from_user.id
    register_user(message.reply_to_message.from_user)
    economy[str(tid)] = 0
    save_data()
    bot.reply_to(message, "✅ Баланс обнулён.")


@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text
                                  and m.text.lower().startswith("отобрать "))
def economy_remove(message):
    if test_mode(message.chat.id) or not can_manage_economy(message.from_user.id):
        return bot.reply_to(message, deny_text("owner", "chief"), parse_mode="HTML")
    if not message.reply_to_message:
        return bot.reply_to(message, "Ответьте на игрока.")
    try:
        amount = int(message.text.split()[1])
    except (ValueError, IndexError):
        return bot.reply_to(message, "Введите число.")
    if amount <= 0:
        return bot.reply_to(message, "Сумма должна быть положительной.")
    tid = message.reply_to_message.from_user.id
    register_user(message.reply_to_message.from_user)
    add_coins(tid, -amount)
    bot.reply_to(message, f"✅ Отобрано {amount} 🪙\n💰 Остаток: {get_user_coins(tid)} 🪙")


@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text
                                  and m.text.lower().startswith("передать"))
def transfer(message):
    if test_mode(message.chat.id):
        return
    if not message.reply_to_message:
        return bot.reply_to(message, "Ответьте игроку: <code>передать 50</code>", parse_mode="HTML")
    try:
        amount = int(message.text.split()[1])
    except (ValueError, IndexError):
        return bot.reply_to(message, "Формат: <code>передать 50</code>", parse_mode="HTML")
    if amount <= 0:
        return bot.reply_to(message, "Сумма должна быть положительной.")
    sender = message.from_user.id
    target = message.reply_to_message.from_user.id
    if sender == target:
        return bot.reply_to(message, "❌ Себе переводить нельзя.")
    register_user(message.reply_to_message.from_user)
    register_user(message.from_user)
    with data_lock:
        if get_user_coins(sender) < amount:
            return bot.reply_to(message, "❌ Недостаточно монет.")
        economy[str(sender)] = get_user_coins(sender) - amount
        economy[str(target)] = get_user_coins(target) + amount
        save_data()
    bot.reply_to(
        message,
        f"💸 {html.escape(get_display_name(sender))} → {html.escape(get_display_name(target))}\n"
        f"📦 Сумма: {amount} 🪙",
    )


@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text
                                  and m.text.lower().strip() in ("баланс", "монеты"))
def balance(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode:
        return
    process_debts()
    uid = message.from_user.id
    register_user(message.from_user)
    boost = casino_boost_lvl.get(uid, 0)
    vip = vip_until.get(uid, 0)
    free = free_bets.get(uid, 0)
    mult = coin_multiplier_until.get(uid, 0)
    debt = debts.get(str(uid))
    debt_line = ""
    if debt:
        left = int(debt["due"]) - int(time.time())
        debt_line = (
            f"\n💳 Долг: {debt['amount']} 🪙 "
            f"(вернуть до {format_time(debt['due'])}, осталось {max(0, left // 3600)}ч, "
            f"иначе штраф {debt['amount'] * DEBT_MULT} 🪙)"
        )
    txt = (
        f"💰 <b>ВАШ ПРОФИЛЬ</b>\n━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 {html.escape(get_display_name(uid))}\n"
        f"🪙 Монеты: <b>{get_user_coins(uid)}</b>\n"
        f"🎰 Буст: ур. {boost} (+{boost * 2}% шанс)\n"
        f"⭐ VIP: {'до ' + format_time(vip) if vip > time.time() else 'Нет'}\n"
        f"💰 Множитель: {'активен до ' + format_time(mult) if mult > time.time() else 'Нет'}\n"
        f"🎟 Бесплатных ставок: {free}{debt_line}"
    )
    bot.reply_to(message, txt, parse_mode="HTML")


@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text
                                  and m.text.lower().strip() == "магазин")
def shop(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode:
        return
    if not games_enabled:
        return bot.reply_to(message, "🎮 Игры отключены.")
    shop_chat_ids[(message.from_user.id, message.chat.id)] = {
        "chat_id": message.chat.id,
        "thread_id": message.message_thread_id,
    }
    save_data()
    bot.reply_to(message, "🛒 <b>МАГАЗИН</b>\nВыберите товар 👇", parse_mode="HTML",
                 reply_markup=shop_keyboard())


@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text
                                  and m.text.lower().strip() == "лидеры")
def leaders(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode:
        return
    if not economy:
        return bot.reply_to(message, "🏆 Пока нет игроков в рейтинге.")
        
    txt = "🏆 <b>ТОП ПО МОНЕТАМ</b>\n"
    sorted_eco = sorted(economy.items(), key=lambda x: x[1], reverse=True)[:10]
    
    for i, (uid_str, coins) in enumerate(sorted_eco, 1):
        uid = int(uid_str)
        vip = "⭐ " if vip_until.get(uid, 0) > time.time() else ""
        name = get_display_name(uid)
        txt += f"{i}. {vip}{html.escape(name)} — {coins} 🪙\n"
        
    bot.reply_to(message, txt, parse_mode="HTML")


# ==================================================
# КАЗИНО
# ==================================================
def casino_menu_text(uid, bet, free=False):
    coins = get_user_coins(uid)
    boost = casino_boost_lvl.get(uid, 0)
    vip = vip_until.get(uid, 0) > time.time()
    mult = coin_multiplier_until.get(uid, 0) > time.time()
    free_cnt = free_bets.get(uid, 0)
    label = "🎟 БЕСПЛАТНАЯ СТАВКА" if free else f"💰 Ставка: {bet} 🪙"
    return (
        "🎰 <b>КАЗИНО</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"{label}\n"
        f"🪙 Баланс: {coins}\n"
        f"🎰 Буст: ур. {boost} (+{boost * 2}% шанс)\n"
        f"⭐ VIP: {'✅ активен (+5%)' if vip else '❌ нет'}\n"
        f"💰 Множитель: {'✅ x2 активен' if mult else '❌ нет'}\n"
        f"🎟 Бесплатных ставок: {free_cnt}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Выберите игру 👇"
    )


def casino_start(message):
    uid = message.from_user.id
    now = time.time()
    if now - last_casino_action.get(uid, 0) < CASINO_COOLDOWN:
        return bot.reply_to(
            message,
            f"⏳ Подождите {int(CASINO_COOLDOWN - (now - last_casino_action.get(uid, 0)))} сек.",
        )
    try:
        bet = int(message.text.split()[1])
    except (ValueError, IndexError):
        return bot.reply_to(
            message,
            "🎰 <b>КАЗИНО</b>\n━━━━━━━━━━━━━━━━━━━━\n"
            "Формат: <code>казино 100</code>\n"
            "Минимальная ставка — 10 🪙",
            parse_mode="HTML",
        )
    if bet < 10:
        return bot.reply_to(message, "❌ Минимальная ставка — 10 🪙")
    free = free_bets.get(uid, 0) > 0
    if not free and get_user_coins(uid) < bet:
        return bot.reply_to(
            message,
            f"❌ Недостаточно монет.\n💰 У вас: {get_user_coins(uid)} 🪙\n🎰 Нужно: {bet} 🪙",
        )
    if uid in active_casino_games or uid in active_mines or uid in active_roulette or uid in pending_bets:
        return bot.reply_to(message, "⚠️ У вас уже есть активная игра. Завершите её.")
    if free:
        free_bets[uid] -= 1
        save_data()
    else:
        add_coins(uid, -bet)
    last_casino_action[uid] = now
    pending_bets[uid] = {
        "bet": bet,
        "chat_id": message.chat.id,
        "thread_id": message.message_thread_id,
        "free": free,
    }
    bot.reply_to(message, casino_menu_text(uid, bet, free), parse_mode="HTML",
                 reply_markup=casino_games_keyboard())


def check_stale_mines(uid):
    game = active_mines.get(uid)
    if game:
        if time.time() - game.get("start_time", 0) > 300:
            active_mines.pop(uid, None)
            return True
    return False


@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text
                                  and m.text.lower().startswith("казино"))
def cmd_casino(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode:
        return
    if not casino_enabled:
        return bot.reply_to(message, "🎰 Казино отключено администрацией.")
    register_user(message.from_user)
    check_stale_mines(message.from_user.id)
    casino_start(message)


def boost_bonus(uid):
    return min(casino_boost_lvl.get(uid, 0) * 0.02, 0.10)


def win_payout(uid, bet, multiplier=2):
    vip_bonus = 1.05 if vip_until.get(uid, 0) > time.time() else 1.0
    mult_extra = 1.0 if coin_multiplier_until.get(uid, 0) > time.time() else 0.0
    amount = int(bet * multiplier * vip_bonus * (1 + mult_extra))
    add_coins(uid, amount)
    return amount


def result_text(title, bet, lines, won=0, balance=0, extra=""):
    body = "\n".join(lines)
    footer = "━━━━━━━━━━━━━━━━━━━━"
    if won > 0:
        res = f"🎉 <b>ВЫИГРЫШ: +{won} 🪙</b>"
    else:
        res = f"💸 <b>Проигрыш: -{bet} 🪙</b>"
    tail = f"\n{extra}" if extra else ""
    return f"{title}\n{footer}\n{body}{tail}\n{footer}\n{res}\n💰 Баланс: {balance} 🪙"


def casino_finish(call, uid, text):
    active_casino_games.pop(uid, None)
    active_mines.pop(uid, None)
    active_roulette.pop(uid, None)
    pending_bets.pop(uid, None)
    try:
        bot.edit_message_text(text, call.message.chat.id, call.message.message_id, parse_mode="HTML")
    except Exception:
        try:
            bot.send_message(call.message.chat.id, text, parse_mode="HTML")
        except Exception:
            pass


@bot.callback_query_handler(func=lambda c: c.data.startswith("cas_") and c.data != "cas_roul_noop")
def casino_callbacks(call):
    uid = call.from_user.id
    data = call.data
    
    game = pending_bets.get(uid) or active_casino_games.get(uid)

    if data.startswith("cas_info_"):
        bot.answer_callback_query(call.id)
        if not game:
            try:
                bot.edit_message_text(
                    "🎰 Игра завершена. Начните: <code>казино [ставка]</code>",
                    call.message.chat.id, call.message.message_id,
                    parse_mode="HTML", reply_markup=casino_games_keyboard(),
                )
            except Exception:
                pass
            return
        bet = game["bet"]
        boost = boost_bonus(uid)
        key = data[len("cas_info_"):]
        
        infos = {
            "coin": (
                "🪙 <b>МОНЕТКА</b>\n━━━━━━━━━━━━━━━━━━━━\n"
                f"💰 Ставка: {bet} 🪙\n\n"
                "🦅 Орёл — x2\n🪙 Решка — x2\n🧱 Ребро — x3 (22%)\n\n"
                f"🎰 Твой буст: {boost * 100:.0f}%\n"
                f"🏆 Победа Орёл/Решка: +{bet * 2} 🪙\n"
                f"🏆 Победа Ребро: +{bet * 3} 🪙"
            ),
            "dice": (
                "🎲 <b>КУБИКИ</b>\n━━━━━━━━━━━━━━━━━━━━\n"
                f"💰 Ставка: {bet} 🪙\n\n"
                "✅ Сумма > 7 — x2\n❌ Сумма ≤ 7 — проигрыш\n\n"
                f"🎰 Буст даёт переброс: {boost * 100:.0f}%\n"
                f"🏆 Выигрыш: +{bet * 2} 🪙"
            ),
            "num": (
                "🔢 <b>УГАДАЙ ЧИСЛО</b>\n━━━━━━━━━━━━━━━━━━━━\n"
                f"💰 Ставка: {bet} 🪙\n\n"
                "🎯 Диапазон 1–30\n🔁 Попыток: 5\n"
                "✅ Угадали — x2\n\n"
                f"🏆 Выигрыш: +{bet * 2} 🪙"
            ),
            "roulette": (
                "🔫 <b>РУССКАЯ РУЛЕТКА</b>\n━━━━━━━━━━━━━━━━━━━━\n"
                f"💰 Ставка: {bet} 🪙\n\n"
                "1 патрон → x1.5\n2 патрона → x2.0\n"
                "3 патрона → x2.5\n4 патрона → x3.0\n"
                "5 патронов → x3.5\n\n"
                f"🎰 Буст спасает: {boost * 100:.0f}%"
            ),
            "mines": (
                "💣 <b>МИННОЕ ПОЛЕ 5×5</b>\n━━━━━━━━━━━━━━━━━━━━\n"
                f"💰 Ставка: {bet} 🪙\n\n"
                "✅ Клетка: +80% ставки\n"
                "💥 Мина — теряешь всё\n"
                "💰 «Забрать» — забрать накопленное"
            ),
        }
        k = types.InlineKeyboardMarkup(row_width=1)
        k.add(types.InlineKeyboardButton(f"▶️ Играть (ставка {bet})", callback_data="cas_play_" + key))
        k.add(types.InlineKeyboardButton("⬅️ Назад к играм", callback_data="cas_back"))
        try:
            bot.edit_message_text(
                infos.get(key, "Игра"), call.message.chat.id, call.message.message_id,
                reply_markup=k, parse_mode="HTML",
            )
        except Exception as e:
            print("cas_info_ fail:", e)
        return

    if data == "cas_back":
        bot.answer_callback_query(call.id)
        if not game:
            return
        try:
            bot.edit_message_text(
                casino_menu_text(uid, game["bet"], game.get("free", False)),
                call.message.chat.id, call.message.message_id,
                reply_markup=casino_games_keyboard(), parse_mode="HTML",
            )
        except Exception:
            pass
        return

    if data.startswith("cas_roul_") or data == "cas_roul_shoot":
        bot.answer_callback_query(call.id)
        return _roulette_callback(uid, data, call)

    if not game:
        return bot.answer_callback_query(call.id, "Игра завершена. Начните: казино [ставка]", show_alert=True)
    if game.get("chat_id") != call.message.chat.id:
        return bot.answer_callback_query(call.id, "Эта игра в другом чате.", show_alert=True)

    bot.answer_callback_query(call.id)
    bet = game["bet"]
    boost = boost_bonus(uid)
    chat_id = call.message.chat.id
    msg_id = call.message.message_id

    if uid in pending_bets:
        active_casino_games[uid] = pending_bets.pop(uid)
        game = active_casino_games[uid]

    if data == "cas_play_coin":
        k = types.InlineKeyboardMarkup(row_width=2)
        k.add(types.InlineKeyboardButton("🦅 Орёл (x2)", callback_data="cas_coin_eagle"),
              types.InlineKeyboardButton("🪙 Решка (x2)", callback_data="cas_coin_tail"))
        k.add(types.InlineKeyboardButton("🧱 Ребро (x3, 22%)", callback_data="cas_coin_edge"))
        try:
            bot.edit_message_text(
                f"🪙 <b>МОНЕТКА</b>\n━━━━━━━━━━━━━━━━━━━━\n"
                f"💰 Ставка: {bet} 🪙\n🎰 Шанс ребра: 22% (буст: {boost * 100:.0f}%)\n"
                f"━━━━━━━━━━━━━━━━━━━━\nВыберите сторону 👇",
                chat_id, msg_id, reply_markup=k, parse_mode="HTML",
            )
        except Exception:
            pass
        return

    if data == "cas_play_dice":
        d1, d2 = random.randint(1, 6), random.randint(1, 6)
        total = d1 + d2
        rerolled = False
        if total <= 7 and random.random() < boost:
            d1, d2 = random.randint(1, 6), random.randint(1, 6)
            total = d1 + d2
            rerolled = True
        won = win_payout(uid, bet, 2) if total > 7 else 0
        lines = [
            f"🎲 Кубик 1: {d1}", f"🎲 Кубик 2: {d2}", f"➕ Сумма: {total}",
            f"🎯 Условие: {'✅ выполнено' if total > 7 else '❌ не выполнено'} (нужно > 7)",
        ]
        extra = "🎰 Сработал буст — переброс!" if rerolled else ""
        return casino_finish(call, uid, result_text("🎲 <b>КУБИКИ — РЕЗУЛЬТАТ</b>", bet, lines,
                                                    won, get_user_coins(uid), extra))

    if data == "cas_play_num":
        secret = random.randint(1, 30)
        game["game_type"] = "num"
        game["secret"] = secret
        game["attempts"] = 5
        game["chat_id"] = chat_id
        try:
            bot.edit_message_text(
                "🔢 <b>УГАДАЙ ЧИСЛО</b>\n━━━━━━━━━━━━━━━━━━━━\n"
                f"💰 Ставка: {bet} 🪙\n🎯 Диапазон: 1–30\n"
                f"🔁 Попыток: 5\n🏆 Выигрыш: x2\n"
                "━━━━━━━━━━━━━━━━━━━━\n💬 Напишите число прямо в чат:",
                chat_id, msg_id, parse_mode="HTML",
            )
        except Exception:
            pass
        return

    if data == "cas_play_roulette":
        active_roulette[uid] = {
            "bet": bet,
            "bullets": 1,
            "chat_id": chat_id,
            "msg_id": msg_id,
            "free": game.get("free", False),
        }
        active_casino_games.pop(uid, None)
        return roulette_render(uid)

    if data == "cas_play_mines":
        game["game_type"] = "mines"
        game["opened"] = []
        game["start_time"] = time.time()
        mine_count = max(3, 5 - min(casino_boost_lvl.get(uid, 0) // 2, 2))
        game["mines"] = random.sample(range(25), mine_count)
        game["win_sum"] = 0
        active_mines[uid] = game
        active_casino_games.pop(uid, None)
        draw_mines(chat_id, msg_id, uid)
        return

    if data.startswith("cas_coin_"):
        choice = data.split("_")[-1]
        edge_chance = max(0.22 + boost, 0.10)
        r = random.random()
        if r < edge_chance:
            side = "edge"
        else:
            side = random.choice(["eagle", "tail"])
        names = {"eagle": "🦅 Орёл", "tail": "🪙 Решка", "edge": "🧱 Ребро"}
        won = win_payout(uid, bet, 3 if choice == "edge" else 2) if choice == side else 0
        text = result_text(
            "🪙 <b>МОНЕТКА — РЕЗУЛЬТАТ</b>", bet,
            [f"👤 Ваш выбор: {names[choice]}",
             f"🎲 Выпало: {names[side]}",
             f"🎯 Множитель: x{3 if side == 'edge' else 2}"],
            won, get_user_coins(uid),
        )
        return casino_finish(call, uid, text)


def _roulette_callback(uid, data, call):
    if data == "cas_roul_shoot":
        st = active_roulette.pop(uid, None)
        if not st:
            return bot.answer_callback_query(call.id, "Игра устарела.", show_alert=True)
        bet = st["bet"]
        bullets = st["bullets"]
        mult = 1.0 + 0.5 * bullets
        slot = random.randint(1, 6)
        shot = slot <= bullets
        saved = False
        boost = boost_bonus(uid)
        if shot and boost > 0 and random.random() < boost:
            shot = False
            saved = True
        won = win_payout(uid, bet, mult) if not shot else 0
        lines = [
            f"🔫 Патронов: {bullets} из 6",
            f"🎲 Выпало гнездо: {slot}",
            f"🎯 Множитель: x{mult}",
            f"💀 {'Выстрел!' if shot else 'Щелчок — вы живы'}",
        ]
        extra = "🎰 Буст спас вас от выстрела!" if saved else ""
        return casino_finish(call, uid, result_text("🔫 <b>РУССКАЯ РУЛЕТКА — РЕЗУЛЬТАТ</b>", bet, lines,
                                                    won, get_user_coins(uid), extra))

    if data.startswith("cas_roul_") and data[9:].isdigit():
        bullets = int(data[9:])
        st = active_roulette.get(uid)
        if not st:
            return bot.answer_callback_query(call.id, "Игра устарела.", show_alert=True)
        st["bullets"] = max(1, min(5, bullets))
        return roulette_render(uid)


def roulette_render(uid):
    st = active_roulette.get(uid)
    if not st:
        return
    bullets = st["bullets"]
    bet = st["bet"]
    mult = 1.0 + 0.5 * bullets
    boost = boost_bonus(uid)
    text = (
        "🔫 <b>РУССКАЯ РУЛЕТКА</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 Ставка: {bet} 🪙\n"
        f"🔫 Патронов: <b>{bullets}</b> из 6\n"
        f"🎯 Шанс выстрела: {int(bullets / 6 * 100)}%\n"
        f"🏆 Множитель: x{mult}\n"
        f"🎰 Шанс спастись (буст): {int(boost * 100)}%\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Настройте патроны и жмите «Выстрел» 👇"
    )
    k = types.InlineKeyboardMarkup(row_width=3)
    k.add(
        types.InlineKeyboardButton("➖", callback_data=f"cas_roul_{max(1, bullets - 1)}"),
        types.InlineKeyboardButton(f"{bullets} 🔫 / 6", callback_data="cas_roul_noop"),
        types.InlineKeyboardButton("➕", callback_data=f"cas_roul_{min(5, bullets + 1)}"),
    )
    k.add(types.InlineKeyboardButton(f"🔥 ВЫСТРЕЛ (x{mult})", callback_data="cas_roul_shoot"))
    k.add(types.InlineKeyboardButton("⬅️ Назад к играм", callback_data="cas_back"))
    try:
        bot.edit_message_text(text, st["chat_id"], st["msg_id"], reply_markup=k, parse_mode="HTML")
    except Exception as e:
        print("roulette_render fail:", e)


@bot.callback_query_handler(func=lambda c: c.data == "cas_roul_noop")
def roulette_noop(call):
    bot.answer_callback_query(call.id)


def draw_mines(chat_id, msg_id, uid):
    game = active_mines.get(uid)
    if not game:
        return
    bet = game["bet"]
    opened = len(game["opened"])
    mine_count = len(game["mines"])
    win_sum = int(game["win_sum"])
    k = types.InlineKeyboardMarkup(row_width=5)
    buttons = []
    for i in range(25):
        if i in game["opened"]:
            buttons.append(types.InlineKeyboardButton(
                "💣" if i in game["mines"] else "✅", callback_data="mine_skip"))
        else:
            buttons.append(types.InlineKeyboardButton("⬜", callback_data=f"mine_open_{i}"))
    for i in range(0, 25, 5):
        k.add(buttons[i:i + 5])
    if game["win_sum"] > 0:
        k.add(types.InlineKeyboardButton(f"💰 Забрать {win_sum} 🪙", callback_data="mine_take"))
    text = (
        "💣 <b>МИННОЕ ПОЛЕ 5×5</b>\n━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 Ставка: {bet} 🪙\n💥 Мин на поле: {mine_count}\n"
        f"✅ Открыто: {opened}\n🪙 Накоплено: {win_sum} 🪙\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Открывайте клетки. Можно забрать в любой момент."
    )
    try:
        bot.edit_message_text(text, chat_id, msg_id, reply_markup=k, parse_mode="HTML")
    except Exception:
        pass


@bot.callback_query_handler(func=lambda c: c.data.startswith("mine_"))
def mine_callback(call):
    uid = call.from_user.id
    game = active_mines.get(uid)
    if call.data == "mine_skip":
        return bot.answer_callback_query(call.id)
    if not game:
        return bot.answer_callback_query(call.id, "Игра не найдена.", show_alert=True)
    if game.get("chat_id") != call.message.chat.id:
        return bot.answer_callback_query(call.id, "Игра в другом чате.", show_alert=True)
    if call.data == "mine_take":
        amount = int(game["win_sum"])
        add_coins(uid, amount)
        active_mines.pop(uid, None)
        bot.answer_callback_query(call.id, "Вы забрали выигрыш.")
        try:
            bot.edit_message_text(
                f"💰 Вы забрали {amount} монет!\n💰 Баланс: {get_user_coins(uid)} 🪙",
                call.message.chat.id, call.message.message_id, parse_mode="HTML",
            )
        except Exception:
            pass
        return

    try:
        idx = int(call.data.rsplit("_", 1)[1])
    except ValueError:
        return bot.answer_callback_query(call.id, "Некорректная клетка.")
    if idx < 0 or idx > 24 or idx in game["opened"]:
        return bot.answer_callback_query(call.id, "Клетка уже открыта.")
    game["opened"].append(idx)
    if idx in game["mines"]:
        active_mines.pop(uid, None)
        try:
            bot.edit_message_text(
                f"💥 <b>БАХ!</b>\nВы попали на мину и потеряли ставку {game['bet']} 🪙.\n"
                f"💰 Баланс: {get_user_coins(uid)} 🪙",
                call.message.chat.id, call.message.message_id, parse_mode="HTML",
            )
        except Exception:
            pass
        return bot.answer_callback_query(call.id, "Мина! Ставка проиграна.")
    game["win_sum"] += game["bet"] * 0.8
    bot.answer_callback_query(call.id, f"+{int(game['bet'] * 0.8)} монет потенциального выигрыша")
    draw_mines(call.message.chat.id, call.message.message_id, uid)


# ==================================================
# УГАДАЙ ЧИСЛО ВНЕ КАЗИНО
# ==================================================
def _guess_timeout(chat_id):
    time.sleep(GUESS_TIME)
    game = active_games.pop(chat_id, None)
    if not game:
        return
    owner_id = game.get("owner")
    thread_id = game.get("thread_id")
    if owner_id:
        add_coins(owner_id, -GUESS_PENALTY)
        add_log("guess", f"Штраф за просрочку {get_display_name(owner_id)}: -{GUESS_PENALTY} 🪙", None)
        try:
            bot.send_message(
                chat_id,
                f"⏰ <b>ВРЕМЯ ВЫШЛО!</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"🎲 Число было: <b>{game['secret']}</b>\n"
                f"💸 Штраф: −{GUESS_PENALTY} 🪙\n"
                f"👤 {html.escape(get_display_name(owner_id))}, баланс: {get_user_coins(owner_id)} 🪙",
                parse_mode="HTML",
                message_thread_id=thread_id
            )
        except Exception:
            pass


@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text
                                  and m.text.lower().strip() in ("угадай", "число"))
def start_guess(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode:
        return
    if not games_enabled:
        return bot.reply_to(message, "🎮 Игры отключены.")
    chat = message.chat.id
    if chat in active_games:
        return bot.reply_to(message, "⚠️ Игра уже идёт.")
    secret = random.randint(1, 100)
    active_games[chat] = {
        "secret": secret, 
        "owner": message.from_user.id,
        "end": time.time() + GUESS_TIME,
        "thread_id": message.message_thread_id
    }
    Thread(target=_guess_timeout, args=(chat,), daemon=True).start()
    bot.reply_to(
        message,
        "🎲 <b>УГАДАЙ ЧИСЛО</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Диапазон: <b>1–100</b>\n"
        f"⏱ Время: <b>{GUESS_TIME} сек</b>\n"
        f"🏆 Награда: <b>+10 🪙</b>\n"
        f"💸 Штраф за просрочку: <b>−{GUESS_PENALTY} 🪙</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Пишите числа в чат:",
        parse_mode="HTML",
    )


@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.isdigit())
def numeric_games(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode:
        return
    uid = message.from_user.id
    guess = int(message.text)

    game = active_casino_games.get(uid)
    if game and game.get("game_type") == "num" and game.get("chat_id") == message.chat.id:
        if not 1 <= guess <= 30:
            return bot.reply_to(message, "Число от 1 до 30.")
        game["attempts"] -= 1
        secret = game["secret"]
        bet = game["bet"]
        if guess == secret:
            won = win_payout(uid, bet, 2)
            active_casino_games.pop(uid, None)
            bot.reply_to(message, f"🎉 Угадали {secret}! +{won} 🪙\n💰 Баланс: {get_user_coins(uid)} 🪙")
        elif game["attempts"] <= 0:
            active_casino_games.pop(uid, None)
            bot.reply_to(message, f"Попытки закончились. Число: {secret}.\n💰 Баланс: {get_user_coins(uid)} 🪙")
        else:
            hint = "больше" if secret > guess else "меньше"
            bot.reply_to(message, f"Число {hint} {guess}. Осталось: {game['attempts']}")
        return

    game = active_games.get(message.chat.id)
    if not game:
        return
    secret = game["secret"]
    if time.time() > game["end"]:
        active_games.pop(message.chat.id, None)
        owner_id = game.get("owner")
        if owner_id:
            add_coins(owner_id, -GUESS_PENALTY)
            add_log("guess", f"Штраф за просрочку {get_display_name(owner_id)}: -{GUESS_PENALTY} 🪙", None)
            bot.reply_to(
                message,
                f"⏰ <b>ВРЕМЯ ВЫШЛО!</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"🎲 Число было: <b>{secret}</b>\n"
                f"💸 Штраф: −{GUESS_PENALTY} 🪙\n"
                f"👤 {html.escape(get_display_name(owner_id))}, баланс: {get_user_coins(owner_id)} 🪙",
                parse_mode="HTML",
            )
        return
    if guess < secret:
        bot.reply_to(message, f"📉 Больше, чем {guess}.")
    elif guess > secret:
        bot.reply_to(message, f"📈 Меньше, чем {guess}.")
    else:
        active_games.pop(message.chat.id, None)
        register_user(message.from_user)
        reward = 10 * (2 if coin_multiplier_until.get(uid, 0) > time.time() else 1)
        if vip_until.get(uid, 0) > time.time():
            reward = int(reward * 1.05)
        add_coins(uid, reward)
        bot.reply_to(message, f"🎉 ПОБЕДА! Число {secret}. +{reward} 🪙\n💰 Баланс: {get_user_coins(uid)} 🪙",
                     parse_mode="HTML")


# ==================================================
# МАГАЗИН
# ==================================================
def shop_item_info(uid, item):
    lvl = casino_boost_lvl.get(uid, 0)
    prices = [1000, 2000, 5000, 10000, 100000]
    infos = {
        "boost": (
            "🎰 <b>БУСТ КАЗИНО</b>\n━━━━━━━━━━━━━━━━━━━━\n"
            "Улучшает шансы во всех играх казино.\n\n"
            f"📈 Ваш уровень: <b>{lvl}</b> / 5\n"
            f"💵 Цена следующего: <b>{prices[lvl] if lvl < 5 else '—'}</b> 🪙\n"
            "✨ Каждый уровень: +2% к шансам (до +10%)"
        ),
        "mult": (
            "💰 <b>МНОЖИТЕЛЬ МОНЕТ</b>\n━━━━━━━━━━━━━━━━━━━━\n"
            "Удваивает награды на 1 час.\n\n"
            "💵 Цена: <b>2000</b> 🪙\n⏱ Длительность: 1 час\n"
            "🎁 Суммируется с VIP-бонусом"
        ),
        "chest": (
            "🎁 <b>СУНДУК УДАЧИ</b>\n━━━━━━━━━━━━━━━━━━━━\n"
            "Внутри случайный приз.\n\n"
            "💵 Цена: <b>300</b> 🪙\n"
            "🎲 Дроп: 0 / 200 / 1000 / 3000 / 10000 🪙\n"
            "🍀 Шансы: 0–30% / 30–60% / 60–85% / 85–97% / 97–100%"
        ),
        "vip": (
            "⭐ <b>VIP НА 7 ДНЕЙ</b>\n━━━━━━━━━━━━━━━━━━━━\n"
            "Премиум-статус игрока.\n\n"
            "💵 Цена: <b>10000</b> 🪙\n"
            "✨ +5% к выигрышам\n⭐ Звезда в топе\n⏱ 7 дней"
        ),
        "freebet": (
            "🎟 <b>БЕСПЛАТНАЯ СТАВКА</b>\n━━━━━━━━━━━━━━━━━━━━\n"
            "Одна игра без списания ставки.\n\n"
            "💵 Цена: <b>1500</b> 🪙\n"
            f"🎁 Кол-во у вас: <b>{free_bets.get(uid, 0)}</b> шт."
        ),
        "empire": (
            "👑 <b>СВЕРХДЕРЖАВА</b>\n━━━━━━━━━━━━━━━━━━━━\n"
            "Шуточный товар для олигархов.\n\n"
            "💵 Цена: <b>99 999 999 999</b> 🪙"
        ),
    }
    return infos.get(item)


@bot.callback_query_handler(func=lambda c: c.data.startswith("shop_info_"))
def shop_info(call):
    uid = call.from_user.id
    item = call.data.replace("shop_info_", "")
    if test_mode(call.message.chat.id):
        return bot.answer_callback_query(call.id, "🧪 Магазин отключён в тестовом режиме.", show_alert=True)
    bot.answer_callback_query(call.id)
    info = shop_item_info(uid, item)
    if not info:
        return
    k = types.InlineKeyboardMarkup(row_width=1)
    k.add(types.InlineKeyboardButton("💳 Купить", callback_data=f"shop_buy_{item}"))
    k.add(types.InlineKeyboardButton("❌ Отмена", callback_data="shop_cancel"))
    
    saved = shop_chat_ids.get((uid, call.message.chat.id))
    thread_id = saved.get("thread_id") if isinstance(saved, dict) else (saved if isinstance(saved, int) else None)
    
    try:
        if thread_id:
            bot.send_message(call.message.chat.id, info, parse_mode="HTML", reply_markup=k, message_thread_id=thread_id)
        else:
            bot.send_message(call.message.chat.id, info, parse_mode="HTML", reply_markup=k)
    except Exception:
        bot.send_message(call.message.chat.id, info, parse_mode="HTML", reply_markup=k)


@bot.callback_query_handler(func=lambda c: c.data.startswith("shop_") and not c.data.startswith("shop_info_"))
def shop_buy(call):
    uid, chat = call.from_user.id, call.message.chat.id
    if call.data == "shop_cancel":
        bot.answer_callback_query(call.id, "Отменено.")
        try:
            bot.delete_message(chat, call.message.message_id)
        except Exception:
            pass
        return

    item = call.data.replace("shop_buy_", "")
    if (uid, chat) not in shop_chat_ids:
        return bot.answer_callback_query(call.id, "Откройте магазин в этом чате.", show_alert=True)
    if test_mode(chat):
        return bot.answer_callback_query(call.id, "Тестовый режим.", show_alert=True)

    coins = get_user_coins(uid)
    res = ""
    if item == "boost":
        lvl = casino_boost_lvl.get(uid, 0)
        prices = [1000, 2000, 5000, 10000, 100000]
        if lvl >= 5:
            return bot.answer_callback_query(call.id, "Максимальный уровень!", show_alert=True)
        price = prices[lvl]
        if coins < price:
            return bot.answer_callback_query(call.id, f"Нужно {price} монет.", show_alert=True)
        add_coins(uid, -price)
        casino_boost_lvl[uid] = lvl + 1
        res = f"🎰 {get_display_name(uid)} купил буст казино (уровень {lvl + 1})!"
    elif item == "mult":
        if coins < 2000:
            return bot.answer_callback_query(call.id, "Нужно 2000 монет.", show_alert=True)
        add_coins(uid, -2000)
        coin_multiplier_until[uid] = max(time.time(), coin_multiplier_until.get(uid, 0)) + 3600
        res = f"💰 {get_display_name(uid)} купил множитель монет на 1 час!"
    elif item == "chest":
        if coins < 300:
            return bot.answer_callback_query(call.id, "Нужно 300 монет.", show_alert=True)
        add_coins(uid, -300)
        r = random.random()
        gain = 0 if r < .30 else 200 if r < .60 else 1000 if r < .85 else 3000 if r < .97 else 10000
        add_coins(uid, gain)
        res = f"🎁 {get_display_name(uid)} открыл сундук: +{gain} монет!"
    elif item == "vip":
        if coins < 10000:
            return bot.answer_callback_query(call.id, "Нужно 10000 монет.", show_alert=True)
        add_coins(uid, -10000)
        vip_until[uid] = max(time.time(), vip_until.get(uid, 0)) + 7 * 86400
        res = f"⭐ {get_display_name(uid)} приобрёл VIP на 7 дней!"
    elif item == "freebet":
        if coins < 1500:
            return bot.answer_callback_query(call.id, "Нужно 1500 монет.", show_alert=True)
        add_coins(uid, -1500)
        free_bets[uid] = free_bets.get(uid, 0) + 1
        res = f"🎟 {get_display_name(uid)} купил бесплатную ставку!"
    elif item == "empire":
        price = 99999999999
        if coins < price:
            return bot.answer_callback_query(call.id, "Недостаточно монет 😂", show_alert=True)
        add_coins(uid, -price)
        res = f"👑 {get_display_name(uid)} приобрёл сверхдержаву!"
    else:
        return

    save_data()
    bot.answer_callback_query(call.id, "Покупка успешна!")
    try:
        bot.delete_message(chat, call.message.message_id)
    except Exception:
        pass
    
    saved = shop_chat_ids.get((uid, chat))
    if isinstance(saved, dict):
        origin_chat = saved.get("chat_id", chat)
        thread_id = saved.get("thread_id")
    else:
        origin_chat = chat
        thread_id = None

    try:
        if thread_id:
            bot.send_message(origin_chat, res, parse_mode="HTML", message_thread_id=thread_id)
        else:
            bot.send_message(origin_chat, res, parse_mode="HTML")
    except Exception:
        bot.send_message(origin_chat, res, parse_mode="HTML")


# ==================================================
# ЛС АДМИНА / ОБРАЩЕНИЯ
# ==================================================
@bot.message_handler(chat_types=["private"], content_types=["text"])
def admin_action_text(message):
    uid = message.from_user.id
    action = waiting_for_admin_action.get(uid)
    if not action or not has_full_access(uid):
        return
    text = (message.text or "").strip()
    if text.lower() == "отмена":
        waiting_for_admin_action.pop(uid, None)
        pending_restrictions.pop(uid, None)
        admin_menu(uid)
        return
    if action == "edit_rules":
        save_player_rules(text)
        waiting_for_admin_action.pop(uid, None)
        add_log("rules", "Правила обновлены", uid)
        bot.send_message(uid, "✅ Правила обновлены.")
        admin_menu(uid)
        return
    if action == "edit_status":
        global server_status
        server_status = text
        waiting_for_admin_action.pop(uid, None)
        add_log("status", f"Статус: {text}", uid)
        save_data()
        bot.send_message(uid, "✅ Статус обновлён.")
        admin_menu(uid)
        return

    rolemap = {
        "role_add": (admins_list, "🛡 Админ", True),
        "role_del": (admins_list, "🛡 Админ", False),
        "tech_add": (techs_list, "🖥 Техотдел", True),
        "tech_del": (techs_list, "🖥 Техотдел", False),
        "chief_add": (chiefs_list, "👑 Главный создатель", True),
        "chief_del": (chiefs_list, "👑 Главный создатель", False),
    }
    if action in rolemap:
        if not can_manage_staff(uid):
            return bot.send_message(uid, deny_text("owner", "chief"), parse_mode="HTML")
        target = find_user(text)
        if not target:
            return bot.send_message(uid, "❌ Не найден. Пользователь должен ранее взаимодействовать с ботом.")
        lst, title, add = rolemap[action]
        if target == OWNER_ID:
            return bot.send_message(uid, "Нельзя менять роль владельца.")
        if add:
            lst.add(target)
        else:
            lst.discard(target)
        waiting_for_admin_action.pop(uid, None)
        save_data()
        add_log("staff", f"{title} {'выдан' if add else 'снят'} {get_display_name(target)}", uid)
        bot.send_message(uid, f"✅ {title} {'выдан' if add else 'снят'}: {get_display_name(target)}")
        if add:
            try:
                bot.send_message(
                    target,
                    f"🎉 <b>ПОЗДРАВЛЯЕМ!</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"Вам выдана роль <b>{title}</b>.\n\n"
                    f"👤 Выдал: {html.escape(get_display_name(uid))}\n"
                    f"🕒 {current_time()} МСК\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"Добро пожаловать в команду! ✨",
                    parse_mode="HTML",
                )
            except Exception:
                pass
        admin_menu(uid)
        return

    if action == "restriction_add_id":
        try:
            target = int(text)
        except ValueError:
            return bot.send_message(uid, "❌ Введите числовой ID.")
        pending_restrictions[uid] = {"target": target}
        waiting_for_admin_action[uid] = "restriction_add_scope"
        return bot.send_message(uid, "Выберите: жалобы / вопросы / идеи / жв / всё")
    if action == "restriction_add_scope":
        scope = {"жалобы": "complaint", "вопросы": "question", "идеи": "idea",
                 "жв": "both", "всё": "all"}.get(text.lower())
        if not scope:
            return bot.send_message(uid, "❌ Жалобы/вопросы/идеи/жв/всё")
        pending_restrictions[uid]["scope"] = scope
        waiting_for_admin_action[uid] = "restriction_add_minutes"
        return bot.send_message(uid, "На сколько минут? (минимум 1)")
    if action == "restriction_add_minutes":
        try:
            mins = int(text)
        except ValueError:
            return bot.send_message(uid, "❌ Число.")
        if mins < 1 or mins > 525600:
            return bot.send_message(uid, "❌ От 1 минуты до 365 дней.")
        pending_restrictions[uid]["minutes"] = mins
        waiting_for_admin_action[uid] = "restriction_add_reason"
        return bot.send_message(uid, "Причина?")
    if action == "restriction_add_reason":
        d = pending_restrictions.pop(uid, {})
        if not d:
            return bot.send_message(uid, "❌ Данные потеряны.")
        until = apply_restriction(d["target"], d["scope"], d["minutes"] * 60, text, uid)
        waiting_for_admin_action.pop(uid, None)
        bot.send_message(uid, f"✅ Ограничение до {format_time(until)}.")
        admin_menu(uid)
        return
    if action == "restriction_remove":
        try:
            target = int(text)
        except ValueError:
            return bot.send_message(uid, "❌ ID.")
        remove_restrictions(target)
        save_data()
        waiting_for_admin_action.pop(uid, None)
        bot.send_message(uid, "✅ Ограничения сняты.")
        admin_menu(uid)
        return
    if action == "search":
        try:
            target = int(text)
        except ValueError:
            return bot.send_message(uid, "❌ ID.")
        waiting_for_admin_action.pop(uid, None)
        show_logs(uid, search_id=target)
        return
    if action == "admin_idea":
        waiting_for_admin_action.pop(uid, None)
        try:
            bot.send_message(
                ADMIN_CHAT_ID,
                f"💡 <b>ИДЕЯ ОТ АДМИНИСТРАЦИИ</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"{html.escape(text)}\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"👤 {html.escape(get_display_name(uid))}\n"
                f"🏷 {get_role(uid)}\n"
                f"🕒 {current_time()} МСК",
                parse_mode="HTML",
                message_thread_id=COMPLAINTS_TOPIC_ID,
            )
            bot.send_message(uid, "✅ Идея отправлена администрации!")
        except Exception as e:
            bot.send_message(uid, f"⚠️ Не удалось отправить: {html.escape(str(e)[:150])}")
        admin_menu(uid)
        return


@bot.message_handler(
    chat_types=["private"],
    content_types=["text", "photo", "video", "document", "audio", "voice",
                   "sticker", "animation", "video_note", "contact", "location"],
)
def player_messages(message):
    global server_status
    if sleep_mode:
        return
    uid = message.from_user.id
    if uid in waiting_for_admin_action:
        return
    if maintenance_mode and not (uid == OWNER_ID or is_chief(uid) or is_tech(uid)):
        bot.send_message(uid, get_maintenance_text(), parse_mode="HTML")
        return
    text = (message.text or "").strip()
    if text.lower() == "статус":
        bot.send_message(uid, get_full_status(), parse_mode="HTML")
        return
    if text.lower().startswith("статус ") and can_edit_status(uid):
        server_status = text[7:].strip()
        add_log("status", f"Статус: {server_status}", uid)
        save_data()
        bot.send_message(uid, "✅ Статус обновлён.")
        return
    if text.lower() == "отмена":
        waiting_for_player_action.pop(uid, None)
        pending_restrictions.pop(uid, None)
        bot.send_message(uid, "❌ Отменено.")
        return
    if text.lower() == "/start":
        return
    if has_full_access(uid) and uid not in waiting_for_player_action:
        return
    register_user(message.from_user)
    category = waiting_for_player_action.get(uid)
    if not category:
        return bot.send_message(uid, "Выберите действие в меню.", reply_markup=player_keyboard())
    category_map = {"ЖАЛОБА": "complaint", "ВОПРОС": "question", "ИДЕЯ": "idea"}
    restriction = get_active_restriction(uid, category_map[category])
    if restriction:
        bot.send_message(
            uid,
            f"🔇 Ограничено до {format_time(restriction['until'])}\n"
            f"Причина: {html.escape(restriction.get('reason', ''))}",
            parse_mode="HTML",
        )
        waiting_for_player_action.pop(uid, None)
        return
    now = time.time()
    if not has_full_access(uid) and now - last_player_submission.get(uid, 0) < PLAYER_COOLDOWN:
        return bot.send_message(uid, f"⏳ Подождите {int(PLAYER_COOLDOWN - (now - last_player_submission[uid]))} сек.")
    last_player_submission[uid] = now
    content = message.text or message.caption or "[Вложение]"
    sender = html.escape(get_display_name(uid))
    footer = f"━━━━━━━━━━━━━━━━━━━━\n👤 {sender}\n🆔 {uid}\n🕒 {message_time(message)}"
    add_message_log(f"{category} от {uid}: {content[:200]}")
    try:
        if message.content_type == "text":
            bot.send_message(
                ADMIN_CHAT_ID,
                f"📝 ОБРАЩЕНИЕ: {category}\n{html.escape(message.text)}\n\n{footer}",
                parse_mode="HTML", message_thread_id=COMPLAINTS_TOPIC_ID,
            )
        else:
            bot.forward_message(ADMIN_CHAT_ID, message.chat.id, message.message_id,
                                message_thread_id=COMPLAINTS_TOPIC_ID)
            bot.send_message(ADMIN_CHAT_ID, f"📝 ОБРАЩЕНИЕ: {category}\n{footer}",
                             parse_mode="HTML", message_thread_id=COMPLAINTS_TOPIC_ID)
    except Exception as e:
        bot.send_message(uid, f"⚠️ Не удалось передать обращение: {html.escape(str(e)[:180])}")
        return
    waiting_for_player_action.pop(uid, None)
    bot.send_message(
        uid, "✅ Передано администрации.",
        reply_markup=player_keyboard() if not has_full_access(uid) else admin_keyboard(),
    )


@bot.message_handler(
    func=lambda m: m.chat.id == ADMIN_CHAT_ID,
    content_types=["text", "photo", "video", "document", "audio", "voice", "sticker", "animation"],
)
def admin_group_reply(message):
    if sleep_mode or not message.reply_to_message or not has_full_access(message.from_user.id):
        return
    original = message.reply_to_message.text or message.reply_to_message.caption or ""
    match = re.search(r"🆔\s*(\d+)", original)
    if not match:
        return bot.reply_to(message, "ℹ️ Ответьте на футер обращения (там есть 🆔).")
    target = int(match.group(1))
    try:
        bot.copy_message(target, message.chat.id, message.message_id)
        bot.reply_to(message, "✉️ Доставлено.")
    except Exception as e:
        bot.reply_to(message, f"⚠️ Не доставлено: {html.escape(str(e)[:180])}")


# ==================================================
# CALLBACKS / АДМИН-ПАНЕЛЬ
# ==================================================
@bot.callback_query_handler(func=lambda c: not c.data.startswith(("cas_", "mine_", "shop_")))
def callbacks(call):
    global maintenance_mode, sleep_mode, moderation_enabled, games_enabled, casino_enabled
    uid, data = call.from_user.id, call.data
    register_user(call.from_user)
    if sleep_mode and uid != OWNER_ID:
        return bot.answer_callback_query(call.id, "💤 Спящий режим.", show_alert=True)

    player_btn = {"player_complaint": "ЖАЛОБА", "player_question": "ВОПРОС", "player_idea": "ИДЕЯ"}
    if data in player_btn or data in ("player_staff", "player_rules"):
        if has_full_access(uid) and data not in ("player_staff",):
            return bot.answer_callback_query(call.id, "Только для игроков.", show_alert=True)
        bot.answer_callback_query(call.id)
        if data == "player_staff":
            return show_staff(uid)
        if data == "player_rules":
            return bot.send_message(uid, get_player_rules() or "Правила удалены.",
                                    parse_mode="HTML", reply_markup=player_keyboard())
        waiting_for_player_action[uid] = player_btn[data]
        return bot.send_message(uid, "📩 Отправьте сообщение/вложение.", reply_markup=types.ForceReply())

    if not has_full_access(uid):
        return bot.answer_callback_query(call.id, deny_alert("owner", "chief", "admin", "tech"),
                                         show_alert=True)
    bot.answer_callback_query(call.id)

    if data == "admin_home":
        return admin_menu(uid)

    if data == "status_edit":
        if not can_edit_status(uid):
            return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        waiting_for_admin_action[uid] = "edit_status"
        return bot.send_message(uid, "Отправьте текст статуса.", reply_markup=types.ForceReply())

    if data == "section_settings":
        if not can_manage_maintenance(uid):
            return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        return bot.send_message(uid, "🛠 <b>НАСТРОЙКИ</b>", parse_mode="HTML", reply_markup=settings_keyboard())

    if data in ("maintenance_toggle", "sleep_toggle", "moderation_toggle"):
        if not can_manage_maintenance(uid):
            return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        if data == "maintenance_toggle":
            maintenance_mode = not maintenance_mode
            label, state = "🛠 Техобслуживание", maintenance_mode
        elif data == "sleep_toggle":
            sleep_mode = not sleep_mode
            label, state = "💤 Сон", sleep_mode
        else:
            moderation_enabled = not moderation_enabled
            label, state = "⚖️ Модерация", moderation_enabled
        save_data()
        return bot.send_message(uid, f"{label}: {'🔴 ВКЛ' if state else '🟢 ВЫКЛ'}",
                                reply_markup=settings_keyboard())

    if data == "games_toggle":
        if not can_manage_maintenance(uid):
            return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        return bot.send_message(uid, "🎮 <b>ИГРЫ</b>", parse_mode="HTML", reply_markup=games_keyboard())

    if data in ("games_enable_toggle", "casino_enable_toggle"):
        if not can_manage_maintenance(uid):
            return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        if data == "games_enable_toggle":
            games_enabled = not games_enabled
        else:
            casino_enabled = not casino_enabled
        save_data()
        return bot.send_message(uid, "✅ Настройка изменена.", reply_markup=games_keyboard())

    if data == "section_staff":
        if not can_manage_staff(uid):
            return bot.send_message(uid, deny_text("owner", "chief"), parse_mode="HTML")
        return bot.send_message(uid, "👥 <b>ПЕРСОНАЛ</b>", parse_mode="HTML", reply_markup=staff_keyboard())

    if data == "show_staff":
        return show_staff(uid, admin=True)

    if data in ("role_add", "role_del", "tech_add", "tech_del", "chief_add", "chief_del"):
        if not can_manage_staff(uid):
            return bot.send_message(uid, deny_text("owner", "chief"), parse_mode="HTML")
        waiting_for_admin_action[uid] = data
        return bot.send_message(uid, "Введите @username или ID.", reply_markup=types.ForceReply())

    if data == "section_logs":
        return bot.send_message(uid, "📨 <b>ЖУРНАЛЫ</b>", parse_mode="HTML", reply_markup=logs_keyboard())

    if data == "logs_actions":
        return show_logs(uid)
    if data == "logs_messages":
        return show_logs(uid, category="messages")
    if data == "search_logs":
        waiting_for_admin_action[uid] = "search"
        return bot.send_message(uid, "Введите ID для поиска.", reply_markup=types.ForceReply())

    if data == "section_restrictions":
        if not can_manage_restrictions(uid):
            return bot.send_message(uid, deny_text("owner", "chief", "admin"), parse_mode="HTML")
        return bot.send_message(uid, "🔇 <b>ОГРАНИЧЕНИЯ</b>", parse_mode="HTML",
                                reply_markup=restrictions_keyboard())
    if data == "restriction_list":
        return show_restrictions(uid)
    if data == "restriction_add":
        if not can_manage_restrictions(uid):
            return bot.send_message(uid, deny_text("owner", "chief", "admin"), parse_mode="HTML")
        waiting_for_admin_action[uid] = "restriction_add_id"
        return bot.send_message(uid, "Введите ID:", reply_markup=types.ForceReply())
    if data == "restriction_remove":
        if not can_manage_restrictions(uid):
            return bot.send_message(uid, deny_text("owner", "chief", "admin"), parse_mode="HTML")
        waiting_for_admin_action[uid] = "restriction_remove"
        return bot.send_message(uid, "ID для снятия:", reply_markup=types.ForceReply())

    if data == "admin_idea_submit":
        waiting_for_admin_action[uid] = "admin_idea"
        return bot.send_message(uid, "💡 Напишите вашу идею для бота (текстом).",
                                reply_markup=types.ForceReply())

    if data == "player_rules_admin":
        if not can_edit_rules(uid):
            return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        k = types.InlineKeyboardMarkup()
        k.add(types.InlineKeyboardButton("✏️ Изменить", callback_data="rules_edit"),
              types.InlineKeyboardButton("🗑 Удалить", callback_data="rules_delete_confirm"))
        k.add(types.InlineKeyboardButton("♻️ Стандартные", callback_data="rules_restore"),
              types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
        return bot.send_message(uid, get_player_rules() or "Правила удалены.",
                                parse_mode="HTML", reply_markup=k)

    if data == "admin_rules":
        if not can_edit_rules(uid):
            return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        return bot.send_message(uid, ADMIN_RULES, parse_mode="HTML")

    if data == "rules_edit":
        if not can_edit_rules(uid):
            return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        waiting_for_admin_action[uid] = "edit_rules"
        return bot.send_message(uid, "Отправьте текст правил.", reply_markup=types.ForceReply())

    if data == "rules_restore":
        if not can_edit_rules(uid):
            return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        save_player_rules(DEFAULT_PLAYER_RULES)
        return bot.send_message(uid, "♻️ Стандартные правила восстановлены.")

    if data == "rules_delete_confirm":
        if not can_edit_rules(uid):
            return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        save_player_rules("")
        return bot.send_message(uid, "🗑 Правила удалены.")


# ==================================================
# ФОНОВЫЙ ПРОЦЕСС ДОЛГОВ
# ==================================================
def _debts_worker():
    while True:
        try:
            process_debts()
        except Exception as e:
            print("debt worker:", e)
        time.sleep(60)


# ==================================================
# ЗАПУСК
# ==================================================
if __name__ == "__main__":
    load_data()
    import logging
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    Thread(target=run_web, daemon=True).start()
    Thread(target=_debts_worker, daemon=True).start()
    print("🤖 Бот запущен | База загружена | Веб-сервер активен")
    bot.infinity_polling(timeout=10, long_polling_timeout=5, skip_pending=True)
