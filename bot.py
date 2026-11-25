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
GUESS_TIME = 40
GUESS_PENALTY = 10
DEBT_HOURS = 12
DEBT_MULT = 38
DEBT_MAX = 3000
DEBT_MIN = 50
DEBT_COOLDOWN = 24 * 3600
DUEL_WAIT_TIME = 120
DUEL_COOLDOWN = 420

DOCS_LINK = "https://docs.google.com/document/d/1vTRD_L5dsLxm2nseVOIj_24jqa75rPYLALlOH3ku4os/edit?usp=drivesdk"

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
active_casino_games = {}
active_roulette = {}
active_duels = {}
pending_bets = {}
active_games = {}
shop_chat_ids = {}
inventory = {} # user_id: {"vip": 1, "chest": 2, "freebet": 1, "mult": 0, "garant": 0}
active_trials = {}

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
            "inventory": {str(k): v for k, v in inventory.items()},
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
        if "inventory" in d:
            inventory.update({int(k): v for k, v in d["inventory"].items()})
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
    if not item: return None
    if int(item.get("until", 0)) <= int(time.time()):
        data.pop(category, None)
        if not data: restrictions.pop(str(uid), None)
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
    if not data: return False
    removed = False
    for cat, item in list(data.items()):
        if item.get("mute") or item.get("reason", "").startswith("[МУТ]"):
            data.pop(cat, None)
            removed = True
    if not data: restrictions.pop(str(target_id), None)
    if removed: save_data()
    return removed

def get_user_warns(target_id):
    arr = warns.get(str(target_id), [])
    arr = [w for w in arr if int(w.get("until", 0)) > int(time.time())]
    warns[str(target_id)] = arr
    if not arr: warns.pop(str(target_id), None)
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

def get_player_rules(): return rules_data.get("player_rules", DEFAULT_PLAYER_RULES)
def save_player_rules(value): rules_data["player_rules"] = value; save_data()

# ==================================================
# УТИЛИТЫ
# ==================================================
def current_time(): return datetime.now(MOSCOW_TZ).strftime("%d.%m.%Y %H:%M")
def message_time(m): return datetime.fromtimestamp(m.date, timezone.utc).astimezone(MOSCOW_TZ).strftime("%d.%m.%Y %H:%M")
def format_time(ts): return datetime.fromtimestamp(ts, MOSCOW_TZ).strftime("%d.%m.%Y %H:%M")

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
    if not user: return
    users[str(user.id)] = {"id": user.id, "name": user.first_name or "Игрок", "username": user.username or ""}

def get_display_name(uid):
    uid = int(uid)
    if uid in FORCED_NAMES: return FORCED_NAMES[uid]
    d = users.get(str(uid), {})
    username = d.get("username", "")
    if username: return "@" + username
    name = d.get("name")
    if name: return name
    return f"Аноним (ID: {uid})"

def find_user(val):
    val = val.strip()
    if val.isdigit(): return int(val)
    val = val.lstrip("@").lower()
    for uid, d in users.items():
        if d.get("username", "").lower() == val: return int(uid)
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

def get_inventory(uid):
    return inventory.setdefault(int(uid), {"vip": 0, "chest": 0, "freebet": 0, "mult": 0, "garant": 0})

# ==================================================
# ДОЛГИ
# ==================================================
def take_debt(uid, amount):
    now = int(time.time())
    if str(uid) in debts: return None
    last = float(debt_cooldowns.get(str(uid), 0))
    if now - last < DEBT_COOLDOWN: return "cooldown"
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
    k.add(types.InlineKeyboardButton(f"🛠 Техобслуживание: {'🔴 ВКЛ' if maintenance_mode else '🟢 ВЫКЛ'}", callback_data="maintenance_toggle"))
    k.add(types.InlineKeyboardButton(f"💤 Сон: {'🔴 ВКЛ' if sleep_mode else '🟢 ВЫКЛ'}", callback_data="sleep_toggle"))
    k.add(types.InlineKeyboardButton(f"⚖️ Модерация: {'🟢 ВКЛ' if moderation_enabled else '🔴 ВЫКЛ'}", callback_data="moderation_toggle"))
    k.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return k

def games_keyboard():
    k = types.InlineKeyboardMarkup()
    k.add(types.InlineKeyboardButton(f"🎲 Угадай число: {'🟢 ВКЛ' if games_enabled else '🔴 ВЫКЛ'}", callback_data="games_enable_toggle"))
    k.add(types.InlineKeyboardButton(f"🎰 Казино: {'🟢 ВКЛ' if casino_enabled else '🔴 ВЫКЛ'}", callback_data="casino_enable_toggle"))
    k.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
    return k

def casino_games_keyboard():
    k = types.InlineKeyboardMarkup(row_width=2)
    k.add(types.InlineKeyboardButton("🪙 Монетка", callback_data="cas_info_coin"),
          types.InlineKeyboardButton("🎲 Кубики", callback_data="cas_info_dice"))
    k.add(types.InlineKeyboardButton("🔢 Угадай число", callback_data="cas_info_num"),
          types.InlineKeyboardButton("🔫 Рулетка", callback_data="cas_info_roulette"))
    k.add(types.InlineKeyboardButton("⚔️ Дуэль на двоих", callback_data="cas_info_duel"))
    return k

def shop_keyboard():
    k = types.InlineKeyboardMarkup(row_width=1)
    k.add(types.InlineKeyboardButton("🎰 Буст казино | от 1000", callback_data="shop_info_boost"))
    k.add(types.InlineKeyboardButton("💰 Множитель монет (1ч) | 2000", callback_data="shop_info_mult"))
    k.add(types.InlineKeyboardButton("🎁 Сундук удачи | 300", callback_data="shop_info_chest"))
    k.add(types.InlineKeyboardButton("⭐ VIP (7 дней) | 10000", callback_data="shop_info_vip"))
    k.add(types.InlineKeyboardButton("🎟 Бесплатная ставка | 1500", callback_data="shop_info_freebet"))
    k.add(types.InlineKeyboardButton("🛡 Гарант (Страховка) | 5000", callback_data="shop_info_garant"))
    k.add(types.InlineKeyboardButton("👑 Сверхдержава | 99ккк", callback_data="shop_info_empire"))
    return k

def staff_text():
    out = []
    for title, members in [("👑 ГЛАВНЫЕ СОЗДАТЕЛИ", chiefs_list), ("🖥 ТЕХОТДЕЛ", techs_list), ("🛡 АДМИНЫ", admins_list)]:
        if members:
            out.append(title)
            out.extend(f"👤 {html.escape(get_display_name(x))}" for x in sorted(members))
    return "\n".join(out) or "Пусто."

def show_staff(uid, admin=False):
    bot.send_message(uid, "👥 СОСТАВ СТАФФА\n" + staff_text(), parse_mode="HTML", reply_markup=staff_keyboard() if admin else player_keyboard())

def player_menu(uid):
    bot.send_message(uid, "✨ <b>ПРИЁМНАЯ</b>\n━━━━━━━━━━━━━━━━━━━━\n📝 Жалоба\n❓ Вопрос\n💡 Идея\n👥 Стафф\n📜 Правила", parse_mode="HTML", reply_markup=player_keyboard())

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
# FLASK & БАЗОВЫЕ КОМАНДЫ
# ==================================================
@app.route("/")
def home(): return "Bot is running."

def run_web(): app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))

@bot.message_handler(commands=["start"])
def start(message):
    if message.chat.type != "private": return
    uid = message.from_user.id
    register_user(message.from_user)
    if sleep_mode and not (uid == OWNER_ID or is_chief(uid) or is_tech(uid)):
        return bot.send_message(uid, get_sleep_text(), parse_mode="HTML")
    if maintenance_mode and not (uid == OWNER_ID or is_chief(uid) or is_tech(uid)):
        return bot.send_message(uid, get_maintenance_text(), parse_mode="HTML")
    waiting_for_player_action.pop(uid, None)
    waiting_for_admin_action.pop(uid, None)
    player_menu(uid) if not has_full_access(uid) else admin_menu(uid)

# ==================================================
# ТЕСТ-РЕЖИМ / КОМАНДЫ
# ==================================================
@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().strip() in ("тест", "-тест"))
def test_switch(message):
    uid, chat = message.from_user.id, message.chat.id
    if not can_control_test(uid): return bot.reply_to(message, deny_text("owner", "tech"), parse_mode="HTML")
    if message.text.lower().strip() == "тест":
        test_mode_chats.add(chat); save_data()
        bot.reply_to(message, "🧪 <b>ТЕСТОВЫЙ РЕЖИМ ВКЛЮЧЁН.</b>\nВ этом сервере работает только «статус».", parse_mode="HTML")
    else:
        test_mode_chats.discard(chat); save_data()
        bot.reply_to(message, "✅ Тестовый режим выключен. Команды снова доступны.")

@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().strip() in ("команды", "помощь", "help", "хелп"))
def group_commands(message):
    if sleep_mode: return
    if test_mode(message.chat.id): return bot.reply_to(message, "🧪 Тестовый режим включён.\nДоступна только команда: статус")
    if maintenance_mode: return bot.reply_to(message, get_maintenance_text(), parse_mode="HTML")
    txt = "🤖 <b>КОМАНДЫ БОТА</b>\n━━━━━━━━━━━━━━━━━━━━\n📚 Все подробные гайды, команды и правила теперь находятся тут.\n\n👇 Жми на кнопку ниже, чтобы открыть."
    k = types.InlineKeyboardMarkup()
    k.add(types.InlineKeyboardButton("📖 Тут", url=DOCS_LINK))
    try:
        bot_info = bot.get_me()
        if bot_info and bot_info.username: k.add(types.InlineKeyboardButton("📩 Открыть ЛС бота", url=f"https://t.me/{bot_info.username}"))
    except Exception: pass
    bot.reply_to(message, txt, parse_mode="HTML", reply_markup=k)

@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().strip() == "статус")
def cmd_status_chat(message):
    if sleep_mode and message.from_user.id != OWNER_ID: return
    bot.reply_to(message, get_full_status(), parse_mode="HTML")

# ==================================================
# ДОЛГИ (Фикс пробелов)
# ==================================================
@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().strip() == "долг")
def debt_info(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode: return
    uid = message.from_user.id
    d = debts.get(str(uid))
    last = float(debt_cooldowns.get(str(uid), 0))
    cd_left = max(0, int(DEBT_COOLDOWN - (time.time() - last))) if last else 0
    lines = [
        "💳 <b>СИСТЕМА ДОЛГОВ</b>", "━━━━━━━━━━━━━━━━━━━━",
        "📌 <code>долг 100</code> — взять", "📌 <code>вернуть долг</code> — погасить", "📌 <code>мои долги</code> — статус", "━━━━━━━━━━━━━━━━━━━━",
        f"• Минимум: <b>{DEBT_MIN}</b> 🪙", f"• Максимум: <b>{DEBT_MAX}</b> 🪙", f"• Срок: <b>{DEBT_HOURS} часов</b>", f"• Штраф: <b>×{DEBT_MULT}</b>", "• Кулдаун: <b>24 часа</b>"
    ]
    if d:
        left = int(d["due"]) - int(time.time())
        lines += ["", f"💼 <b>АКТИВНЫЙ ДОЛГ:</b> {d['amount']} 🪙", f"⏳ Осталось: {max(0, left // 3600)}ч"]
    elif cd_left:
        lines += ["", f"⏳ Кулдаун: {cd_left // 3600}ч {(cd_left % 3600) // 60}м"]
    else:
        lines += ["", "✅ Долг можно взять прямо сейчас"]
    bot.reply_to(message, "\n".join(lines), parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().startswith("долг "))
def take_debt_cmd(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode: return
    uid = message.from_user.id
    clean_text = re.sub(r'\s+', ' ', message.text)
    try:
        amount = int(clean_text.split()[1])
    except (ValueError, IndexError):
        return bot.reply_to(message, "Формат: <code>долг 100</code>", parse_mode="HTML")
    if amount < DEBT_MIN: return bot.reply_to(message, f"❌ Минимум {DEBT_MIN} 🪙")
    if amount > DEBT_MAX: return bot.reply_to(message, f"❌ Максимум {DEBT_MAX} 🪙")
    res = take_debt(uid, amount)
    if res is None: return bot.reply_to(message, "⚠️ У вас уже есть активный долг.")
    if res == "cooldown":
        last = float(debt_cooldowns.get(str(uid), 0))
        left = max(0, int(DEBT_COOLDOWN - (time.time() - last)))
        return bot.reply_to(message, f"⏳ Кулдаун. Следующий займ через {left // 3600}ч {(left % 3600) // 60}м.")
    bot.reply_to(message, f"💳 <b>ДОЛГ ВЗЯТ</b>\n━━━━━━━━━━━━━━━━━━━━\n💰 Получено: <b>{amount}</b> 🪙\n✅ Вернуть до срока: <b>{amount}</b> 🪙\n⚠️ Штраф при просрочке: <b>{amount * DEBT_MULT}</b> 🪙\n🕒 Срок: {format_time(res['due'])} МСК", parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().strip() in ("мои долги", "долги"))
def my_debts(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode: return
    process_debts()
    uid = message.from_user.id
    d = debts.get(str(uid))
    if not d: return bot.reply_to(message, "✅ У вас нет долгов.")
    left = int(d["due"]) - int(time.time())
    bot.reply_to(message, f"💳 <b>ВАШ ДОЛГ</b>\n━━━━━━━━━━━━━━━━━━━━\n💰 Сумма: {d['amount']} 🪙\n✅ Вернуть: {d['amount']} 🪙\n⚠️ Штраф: {d['amount'] * DEBT_MULT} 🪙\n⏳ Осталось: {max(0, left // 3600)}ч\n🕒 До: {format_time(d['due'])} МСК", parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().strip() == "вернуть долг")
def repay_debt(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode: return
    uid = message.from_user.id
    d = debts.get(str(uid))
    if not d: return bot.reply_to(message, "✅ У вас нет долгов.")
    principal = int(d["amount"])
    if get_user_coins(uid) < principal:
        return bot.reply_to(message, f"❌ Недостаточно монет.\n💵 Нужно вернуть: {principal} 🪙\n💰 У вас: {get_user_coins(uid)} 🪙")
    add_coins(uid, -principal)
    debts.pop(str(uid), None)
    save_data()
    bot.reply_to(message, f"✅ Долг погашен: −{principal} 🪙\n💰 Баланс: {get_user_coins(uid)} 🪙")

# ==================================================
# СПИСОК НАКАЗАНИЙ
# ==================================================
@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().strip() in ("досье", "нарушители", "наказания"))
def show_punishments(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode: return
    if not can_give_warns(message.from_user.id):
        return bot.reply_to(message, deny_text("owner", "chief", "admin"), parse_mode="HTML")
    
    target = None
    if message.reply_to_message:
        target = message.reply_to_message.from_user.id
    else:
        txt = message.text.split()
        if len(txt) > 1:
            target = find_user(" ".join(txt[1:]))
    
    if target:
        register_user(message.reply_to_message.from_user) if message.reply_to_message else None
        warn_list = get_user_warns(target)
        restriction = get_active_restriction(target, "all")
        
        text = f"📁 <b>ДОСЬЕ НАРУШИТЕЛЯ</b>\n━━━━━━━━━━━━━━━━━━━━\n👤 {html.escape(get_display_name(target))}\n"
        text += f"⚠️ Варны: {len(warn_list)}/3\n"
        if restriction:
            text += f"🔇 Мут: до {format_time(restriction['until'])}\n📌 Причина: {html.escape(restriction['reason'])}\n"
        else:
            text += "🔇 Мут: Нет\n"
            
        if len(warn_list) > 0:
            text += "━━━━━━━━━━━━━━━━━━━━\n"
            for i, w in enumerate(warn_list, 1):
                text += f"{i}. {html.escape(w['reason'])} (до {format_time(w['until'])})\n"
        
        return bot.reply_to(message, text, parse_mode="HTML")
    
    # Общий список, если не указан игрок
    active_users = []
    for uid_str, data in restrictions.items():
        if data: active_users.append(int(uid_str))
    for uid_str, arr in warns.items():
        if arr and int(uid_str) not in active_users: active_users.append(int(uid_str))
        
    if not active_users:
        return bot.reply_to(message, "🟢 Список наказаний пуст. Все чистые!")
        
    text = "📁 <b>СПИСОК НАКАЗАНИЙ</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    for uid in active_users[:15]:
        w_count = len(get_user_warns(uid))
        r_item = get_active_restriction(uid, "all")
        m_status = "🔇 Мут" if r_item else "✅ Чист"
        text += f"👤 {html.escape(get_display_name(uid))} | Варны: {w_count}/3 | {m_status}\n"
    
    bot.reply_to(message, text, parse_mode="HTML")

# ==================================================
# ТЕАТР ТЕНЕЙ И СУД ПРИСЯЖНЫХ
# ==================================================
@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and (m.text.lower().strip() == "варн-тень" or m.text.lower().startswith("варн-тень ")))
def shadow_warn(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode: return
    if not can_give_warns(message.from_user.id): return bot.reply_to(message, deny_text("owner", "chief", "admin"), parse_mode="HTML")
    if not message.reply_to_message: return bot.reply_to(message, "⚠️ Ответьте на сообщение нарушителя.", parse_mode="HTML")
    
    target = message.reply_to_message.from_user
    if not target or target.is_bot: return
    if is_protected(target.id) and message.from_user.id != OWNER_ID: return bot.reply_to(message, "⛔ Нельзя выдавать варны администрации.")
    
    register_user(target)
    reason = message.text[10:].strip() or "Без причины"
    now = int(time.time())
    arr = get_user_warns(target.id)
    if len(arr) >= 3: return bot.reply_to(message, "⛔ Уже 3 активных варна.")
    
    arr.append({"reason": reason, "date": now, "until": now + 7 * 86400, "admin_id": message.from_user.id})
    warns[str(target.id)] = arr
    count = len(arr)
    add_log("warn", f"Анонимный варн {get_display_name(target.id)}: {reason}. Всего {count}/3", message.from_user.id)
    
    text = f"⚠️ <b>ВНИМАНИЕ, НАРУШЕНИЕ!</b>\n👤 {html.escape(get_display_name(target.id))}\n📌 Причина: {html.escape(reason)}\n📊 Предупреждение: {count}/3\n⏳ Действует 7 дней\n━━━━━━━━━━━━━━━━━━━━\n<i>Администратор пожелал остаться анонимным.</i>"
    bot.reply_to(message, text, parse_mode="HTML")
    
    if count == 3:
        try:
            bot.ban_chat_member(message.chat.id, target.id, until_date=now + 30 * 86400)
            warns.pop(str(target.id), None)
            apply_restriction(target.id, "all", 30 * 86400, "3 предупреждения", message.from_user.id)
            bot.send_message(message.chat.id, f"🚫 <b>{html.escape(get_display_name(target.id))}</b> забанен на 30 дней за 3 варна.\n♻️ Варны сброшены.", parse_mode="HTML")
        except Exception as e:
            bot.send_message(message.chat.id, f"⚠️ Не удалось забанить: {html.escape(str(e)[:150])}")

@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and (m.text.lower().strip() == "суд" or m.text.lower().startswith("суд ")))
def trial_start(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode: return
    if not can_give_warns(message.from_user.id): return bot.reply_to(message, deny_text("owner", "chief", "admin"), parse_mode="HTML")
    if not message.reply_to_message: return bot.reply_to(message, "⚠️ Ответьте на сообщение нарушителя: <code>суд [причина]</code>.", parse_mode="HTML")
    
    target = message.reply_to_message.from_user
    if not target or target.is_bot: return
    if is_protected(target.id) and message.from_user.id != OWNER_ID: return bot.reply_to(message, "⛔ Нельзя судить администрацию.")
    
    chat = message.chat.id
    if chat in active_trials: return bot.reply_to(message, "⚠️ В этом чате уже идет суд. Дождитесь вердикта.")
    
    reason = message.text[4:].strip() or "Без причины"
    text = f"⚖️ <b>СУД ПРИСЯЖНЫХ</b>\n━━━━━━━━━━━━━━━━━━━━\n👤 Подсудимый: {html.escape(get_display_name(target.id))}\n📌 Обвинение: {html.escape(reason)}\n👨‍⚖️ Инициатор: {html.escape(get_display_name(message.from_user.id))}\n━━━━━━━━━━━━━━━━━━━━\n<i>Голосование длится 60 секунд.</i>\n👇 Голосуйте кнопками ниже!"
    
    k = types.InlineKeyboardMarkup(row_width=2)
    k.add(types.InlineKeyboardButton("✅ ЗА БАН", callback_data="trial_yes"), types.InlineKeyboardButton("❌ ПРОТИВ", callback_data="trial_no"))
    
    msg = bot.reply_to(message, text, parse_mode="HTML", reply_markup=k)
    active_trials[chat] = {"target": target.id, "reason": reason, "votes_yes": set(), "votes_no": set(), "msg_id": msg.message_id}
    Thread(target=_trial_timeout, args=(chat,), daemon=True).start()

def _trial_timeout(chat_id):
    time.sleep(60)
    trial = active_trials.pop(chat_id, None)
    if not trial: return
    target = trial["target"]
    yes, no = len(trial["votes_yes"]), len(trial["votes_no"])
    result = f"⚖️ <b>ВЕРДИКТ СУДА</b>\n━━━━━━━━━━━━━━━━━━━━\n👤 Подсудимый: {html.escape(get_display_name(target))}\n✅ За бан: {yes}\n❌ Против: {no}\n━━━━━━━━━━━━━━━━━━━━\n"
    
    if yes > no:
        result += "🚫 <b>ВЕРДИКТ: ЗАБАНЕН!</b>"
        try:
            bot.ban_chat_member(chat_id, target, until_date=int(time.time()) + 30 * 86400)
            apply_restriction(target, "all", 30 * 86400, "Решение суда присяжных", None)
        except Exception:
            result += "\n⚠️ (Telegram не позволил забанить)"
    elif no > yes:
        result += "✅ <b>ВЕРДИКТ: ОПРАВДАН!</b>"
    else:
        result += "⚖️ <b>ВЕРДИКТ: НИЧЬЯ.</b>"
    try: bot.edit_message_text(result, chat_id, trial["msg_id"], parse_mode="HTML", reply_markup=None)
    except Exception: bot.send_message(chat_id, result, parse_mode="HTML")

@bot.callback_query_handler(func=lambda c: c.data in ("trial_yes", "trial_no"))
def trial_vote(call):
    chat = call.message.chat.id
    trial = active_trials.get(chat)
    if not trial: return bot.answer_callback_query(call.id, "Суд уже завершен.", show_alert=True)
    if call.from_user.id == trial["target"]: return bot.answer_callback_query(call.id, "❌ Подсудимый не может голосовать!", show_alert=True)
    
    if call.data == "trial_yes": trial["votes_yes"].add(call.from_user.id); bot.answer_callback_query(call.id, "Вы за бан.")
    else: trial["votes_no"].add(call.from_user.id); bot.answer_callback_query(call.id, "Вы против бана.")
    
    text = f"⚖️ <b>СУД ПРИСЯЖНЫХ</b>\n━━━━━━━━━━━━━━━━━━━━\n👤 Подсудимый: {html.escape(get_display_name(trial['target']))}\n📌 Обвинение: {html.escape(trial['reason'])}\n━━━━━━━━━━━━━━━━━━━━\n✅ За бан: {len(trial['votes_yes'])}\n❌ Против: {len(trial['votes_no'])}\n<i>Голосование завершится через 60 секунд.</i>"
    try: bot.edit_message_text(text, chat, call.message.message_id, reply_markup=call.message.reply_markup, parse_mode="HTML")
    except Exception: pass

# ==================================================
# МОДЕРАЦИЯ
# ==================================================
def is_protected(uid): return uid == OWNER_ID or uid in chiefs_list or uid in admins_list or uid in techs_list

def parse_duration(parts):
    if len(parts) < 3: return 0, "Без причины"
    try:
        n = int(parts[1]); unit = parts[2].lower()
        if n <= 0: return 0, "Без причины"
        if "мин" in unit or unit == "м": sec = n * 60
        elif "час" in unit or unit == "ч": sec = n * 3600
        elif "д" in unit: sec = n * 86400
        else: return 0, "Без причины"
        return sec, " ".join(parts[3:]) or "Без причины"
    except (ValueError, IndexError): return 0, "Без причины"

@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and (m.text.lower().strip() == "warn" or m.text.lower().startswith("warn ")))
def give_warn(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode: return
    if not can_give_warns(message.from_user.id): return bot.reply_to(message, deny_text("owner", "chief", "admin"), parse_mode="HTML")
    if not message.reply_to_message: return bot.reply_to(message, "⚠️ Чтобы выдать предупреждение, ответьте на сообщение пользователя.", parse_mode="HTML")
    
    target = message.reply_to_message.from_user
    if not target or target.is_bot: return
    if is_protected(target.id) and message.from_user.id != OWNER_ID: return bot.reply_to(message, "⛔ Нельзя выдавать варны администрации.")
    
    register_user(target)
    reason = message.text[4:].strip() or "Без причины"
    now = int(time.time())
    arr = get_user_warns(target.id)
    if len(arr) >= 3: return bot.reply_to(message, "⛔ Уже 3 активных варна.")
    
    arr.append({"reason": reason, "date": now, "until": now + 7 * 86400, "admin_id": message.from_user.id})
    warns[str(target.id)] = arr
    count = len(arr)
    add_log("warn", f"Варн {get_display_name(target.id)}: {reason}. Всего {count}/3", message.from_user.id)
    
    text = f"⚠️ <b>ПРЕДУПРЕЖДЕНИЕ</b>\n👤 {html.escape(get_display_name(target.id))}\n📌 {html.escape(reason)}\n📊 {count}/3\n⏳ 7 дней"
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

@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().strip() == "unwarn")
def remove_warn(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode or not can_give_warns(message.from_user.id): return
    if not message.reply_to_message: return bot.reply_to(message, "Ответьте на игрока.")
    tid = message.reply_to_message.from_user.id
    if warns.pop(str(tid), None):
        save_data(); add_log("warn", f"Сняты варны с {get_display_name(tid)}", message.from_user.id); bot.reply_to(message, "✅ Варны сняты.")
    else: bot.reply_to(message, "ℹ️ Варнов нет.")

@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().strip() in ("my warns", "warns"))
def check_my_warns(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode: return
    arr = get_user_warns(message.from_user.id)
    if not arr: return bot.reply_to(message, "✅ Нет предупреждений.")
    txt = "📊 ВАШИ ВАРНЫ\n"
    for i, w in enumerate(arr, 1): txt += f"{i}. {html.escape(w['reason'])}\n⏳ {format_time(w['until'])}\n"
    bot.reply_to(message, txt, parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().startswith("warns "))
def check_warns_other(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode or not can_give_warns(message.from_user.id): return
    target = find_user(message.text.split(maxsplit=1)[1])
    if not target: return bot.reply_to(message, "❌ Пользователь не найден.")
    arr = get_user_warns(target)
    bot.reply_to(message, "✅ Варнов нет." if not arr else "📊 ВАРНЫ\n" + "\n".join(f"{i}. {html.escape(w['reason'])}" for i, w in enumerate(arr, 1)), parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().startswith("mute "))
def give_mute(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode or not can_give_warns(message.from_user.id): return
    if not message.reply_to_message: return bot.reply_to(message, "Ответьте на игрока: <code>Mute 1 минута Причина</code>", parse_mode="HTML")
    target = message.reply_to_message.from_user
    if not target or is_protected(target.id) and message.from_user.id != OWNER_ID: return bot.reply_to(message, "⛔ Нельзя мутить администрацию.")
    
    parts = message.text.split(maxsplit=3)
    duration, reason = parse_duration(parts)
    if not duration: return bot.reply_to(message, "❌ Формат: <code>Mute 10 минут Причина</code>", parse_mode="HTML")
    reason = "[МУТ] " + reason
    until = apply_restriction(target.id, "all", duration, reason, message.from_user.id)
    for cat in restrictions[str(target.id)]: restrictions[str(target.id)][cat]["mute"] = True
    save_data()
    try:
        bot.restrict_chat_member(
            message.chat.id, target.id, until_date=until,
            permissions=types.ChatPermissions(can_send_messages=False, can_send_audios=False, can_send_documents=False, can_send_photos=False, can_send_videos=False, can_send_video_notes=False, can_send_voice_notes=False, can_send_polls=False, can_send_other_messages=False, can_add_web_page_previews=False)
        )
        bot.reply_to(message, f"🔇 Мут до {format_time(until)}\n📌 {html.escape(reason[6:])}", parse_mode="HTML")
    except Exception as e:
        bot.reply_to(message, f"⚠️ Запись создана, но Telegram не применил мут: {html.escape(str(e)[:200])}")

@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().strip() == "unmute")
def remove_mute(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode or not can_give_warns(message.from_user.id): return
    if not message.reply_to_message: return bot.reply_to(message, "Ответьте на сообщение пользователя.")
    tid = message.reply_to_message.from_user.id
    removed = remove_mute_restriction(tid)
    try:
        bot.restrict_chat_member(
            message.chat.id, tid,
            permissions=types.ChatPermissions(can_send_messages=True, can_send_audios=True, can_send_documents=True, can_send_photos=True, can_send_videos=True, can_send_video_notes=True, can_send_voice_notes=True, can_send_polls=True, can_send_other_messages=True, can_add_web_page_previews=True)
        )
    except Exception as e: return bot.reply_to(message, f"⚠️ Не удалось снять мут: {html.escape(str(e)[:180])}")
    bot.reply_to(message, "✅ Мут снят." if removed else "✅ Ограничения Telegram сняты.")

@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().strip() == "кик")
def kick_user(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode or not can_give_warns(message.from_user.id): return
    if not message.reply_to_message: return bot.reply_to(message, "Ответьте на пользователя.")
    tid = message.reply_to_message.from_user.id
    if is_protected(tid) and message.from_user.id != OWNER_ID: return bot.reply_to(message, "⛔ Нельзя кикать администрацию.")
    try:
        bot.ban_chat_member(message.chat.id, tid); bot.unban_chat_member(message.chat.id, tid)
        bot.reply_to(message, "👢 Пользователь исключён.")
    except Exception as e: bot.reply_to(message, f"⚠️ Ошибка кика: {html.escape(str(e)[:180])}")

@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and (m.text.lower().strip() == "бан" or m.text.lower().startswith("бан ")))
def ban_user(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode or not can_give_warns(message.from_user.id): return
    if not message.reply_to_message: return bot.reply_to(message, "Ответьте: <code>бан</code> или <code>бан 7 дней Причина</code>", parse_mode="HTML")
    target = message.reply_to_message.from_user
    if is_protected(target.id) and message.from_user.id != OWNER_ID: return bot.reply_to(message, "⛔ Нельзя банить администрацию.")
    duration, reason = parse_duration(message.text.split())
    try:
        bot.ban_chat_member(message.chat.id, target.id, until_date=(int(time.time()) + duration if duration else 0))
        label = f"на {duration // 86400} дн." if duration else "навсегда/до разбана"
        bot.reply_to(message, f"🚫 Забанен {label}.\n📌 {html.escape(reason)}", parse_mode="HTML")
        add_log("ban", f"Бан {get_display_name(target.id)}: {reason}", message.from_user.id)
    except Exception as e: bot.reply_to(message, f"⚠️ Ошибка бана: {html.escape(str(e)[:180])}")

@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().strip() == "разбан")
def unban_user(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode or not can_give_warns(message.from_user.id): return
    if not message.reply_to_message: return bot.reply_to(message, "Ответьте на сообщение пользователя.")
    try:
        bot.unban_chat_member(message.chat.id, message.reply_to_message.from_user.id, only_if_banned=True)
        bot.reply_to(message, "✅ Разбанен.")
    except Exception as e: bot.reply_to(message, f"⚠️ Ошибка разбана: {html.escape(str(e)[:180])}")

# ==================================================
# ЭКОНОМИКА И ПЕРЕДАЧА
# ==================================================
@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().startswith("выдать "))
def economy_add(message):
    if test_mode(message.chat.id) or not can_manage_economy(message.from_user.id): return bot.reply_to(message, deny_text("owner", "chief"), parse_mode="HTML")
    if not message.reply_to_message: return bot.reply_to(message, "Ответьте на игрока.")
    try: amount = int(re.sub(r'\s+', ' ', message.text).split()[1])
    except (ValueError, IndexError): return bot.reply_to(message, "Введите число.")
    if amount <= 0: return bot.reply_to(message, "Сумма должна быть положительной.")
    tid = message.reply_to_message.from_user.id
    register_user(message.reply_to_message.from_user)
    add_coins(tid, amount)
    bot.reply_to(message, f"✅ Выдано {amount} 🪙\n💰 Теперь у игрока: {get_user_coins(tid)} 🪙")

@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().strip() == "отобрать все")
def economy_remove_all(message):
    if test_mode(message.chat.id) or not can_take_all(message.from_user.id): return bot.reply_to(message, deny_text("owner", "chief", "tech"), parse_mode="HTML")
    if not message.reply_to_message: return bot.reply_to(message, "Ответьте на игрока.")
    tid = message.reply_to_message.from_user.id
    register_user(message.reply_to_message.from_user)
    economy[str(tid)] = 0
    save_data()
    bot.reply_to(message, "✅ Баланс обнулён.")

@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().startswith("отобрать "))
def economy_remove(message):
    if test_mode(message.chat.id) or not can_manage_economy(message.from_user.id): return bot.reply_to(message, deny_text("owner", "chief"), parse_mode="HTML")
    if not message.reply_to_message: return bot.reply_to(message, "Ответьте на игрока.")
    try: amount = int(re.sub(r'\s+', ' ', message.text).split()[1])
    except (ValueError, IndexError): return bot.reply_to(message, "Введите число.")
    if amount <= 0: return bot.reply_to(message, "Сумма должна быть положительной.")
    tid = message.reply_to_message.from_user.id
    register_user(message.reply_to_message.from_user)
    add_coins(tid, -amount)
    bot.reply_to(message, f"✅ Отобрано {amount} 🪙\n💰 Остаток: {get_user_coins(tid)} 🪙")

@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().startswith("передать"))
def transfer(message):
    if test_mode(message.chat.id): return
    if not message.reply_to_message: return bot.reply_to(message, "Ответьте игроку: <code>передать 50</code> или <code>передать вип</code>", parse_mode="HTML")
    
    clean_text = re.sub(r'\s+', ' ', message.text)
    parts = clean_text.split()
    if len(parts) < 2: return bot.reply_to(message, "Укажите сумму или предмет.", parse_mode="HTML")
    
    sender = message.from_user.id
    target = message.reply_to_message.from_user.id
    if sender == target: return bot.reply_to(message, "❌ Себе передавать нельзя.")
    
    register_user(message.reply_to_message.from_user)
    register_user(message.from_user)
    
    arg = parts[1].lower()
    
    # Передача монет
    if arg.isdigit():
        amount = int(arg)
        if amount <= 0: return bot.reply_to(message, "Сумма должна быть положительной.")
        with data_lock:
            if get_user_coins(sender) < amount: return bot.reply_to(message, "❌ Недостаточно монет.")
            economy[str(sender)] = get_user_coins(sender) - amount
            economy[str(target)] = get_user_coins(target) + amount
            save_data()
        return bot.reply_to(message, f"💸 {html.escape(get_display_name(sender))} → {html.escape(get_display_name(target))}\n📦 Сумма: {amount} 🪙")
    
    # Передача предметов
    item_map = {"вип": "vip", "vip": "vip", "сундук": "chest", "chest": "chest", "ставка": "freebet", "freebet": "freebet", "множитель": "mult", "mult": "mult", "гарант": "garant", "garant": "garant"}
    if arg in item_map:
        item_key = item_map[arg]
        amount = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 1
        
        sender_inv = get_inventory(sender)
        target_inv = get_inventory(target)
        
        # Если это админ - может передавать без наличия
        is_admin = sender == OWNER_ID or is_chief(sender) or is_tech(sender)
        
        if not is_admin and sender_inv.get(item_key, 0) < amount:
            return bot.reply_to(message, f"❌ У вас нет столько ({arg}). В наличии: {sender_inv.get(item_key, 0)}")
            
        if not is_admin:
            sender_inv[item_key] = sender_inv.get(item_key, 0) - amount
        
        target_inv[item_key] = target_inv.get(item_key, 0) + amount
        save_data()
        
        return bot.reply_to(message, f"🎁 {html.escape(get_display_name(sender))} → {html.escape(get_display_name(target))}\n📦 Предмет: {arg.upper()} (x{amount})")
    
    bot.reply_to(message, "❌ Неизвестный предмет. Доступно: вип, сундук, ставка, множитель, гарант.")

# ==================================================
# БАЛАНС И ИНВЕНТАРЬ
# ==================================================
@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().strip() in ("баланс", "монеты"))
def balance(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode: return
    process_debts()
    uid = message.from_user.id
    register_user(message.from_user)
    boost = casino_boost_lvl.get(uid, 0)
    vip = vip_until.get(uid, 0)
    free = free_bets.get(uid, 0)
    mult = coin_multiplier_until.get(uid, 0)
    debt = debts.get(str(uid))
    inv = get_inventory(uid)
    
    debt_line = ""
    if debt:
        left = int(debt["due"]) - int(time.time())
        debt_line = f"\n💳 Долг: {debt['amount']} 🪙 (вернуть до {format_time(debt['due'])}, осталось {max(0, left // 3600)}ч)"
    
    txt = (
        f"💰 <b>ВАШ ПРОФИЛЬ</b>\n━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 {html.escape(get_display_name(uid))}\n"
        f"🪙 Монеты: <b>{get_user_coins(uid)}</b>\n"
        f"🎰 Буст: ур. {boost}\n"
        f"⭐ VIP: {'до ' + format_time(vip) if vip > time.time() else 'Нет'}\n"
        f"💰 Множитель: {'да' if mult > time.time() else 'Нет'}\n"
        f"🎟 Бесплатных ставок: {free}{debt_line}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🎒 <b>ИНВЕНТАРЬ:</b>\n"
        f"⭐ Вип: {inv.get('vip', 0)} | 🎁 Сундук: {inv.get('chest', 0)} | 🎟 Ставка: {inv.get('freebet', 0)}"
    )
    
    k = types.InlineKeyboardMarkup(row_width=2)
    if inv.get('chest', 0) > 0:
        k.add(types.InlineKeyboardButton("📦 Открыть сундук", callback_data="inv_open_chest"))
    if inv.get('vip', 0) > 0:
        k.add(types.InlineKeyboardButton("⭐ Активировать Вип", callback_data="inv_open_vip"))
    if inv.get('freebet', 0) > 0:
        k.add(types.InlineKeyboardButton("🎟 Активировать Ставку", callback_data="inv_open_freebet"))
    
    bot.reply_to(message, txt, parse_mode="HTML", reply_markup=k if k.keyboard else None)

@bot.callback_query_handler(func=lambda c: c.data.startswith("inv_open_"))
def inv_open(call):
    uid = call.from_user.id
    item = call.data.replace("inv_open_", "")
    inv = get_inventory(uid)
    
    if item == "chest":
        if inv.get("chest", 0) <= 0: return bot.answer_callback_query(call.id, "Нет сундуков.", show_alert=True)
        inv["chest"] -= 1
        r = random.random()
        gain = 0 if r < .30 else 200 if r < .60 else 1000 if r < .85 else 3000 if r < .97 else 10000
        add_coins(uid, gain)
        save_data()
        bot.answer_callback_query(call.id, f"Сундук открыт! Выпало: {gain} монет.")
        try: bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
        except: pass
        
    elif item == "vip":
        if inv.get("vip", 0) <= 0: return bot.answer_callback_query(call.id, "Нет VIP.", show_alert=True)
        inv["vip"] -= 1
        vip_until[uid] = max(time.time(), vip_until.get(uid, 0)) + 7 * 86400
        save_data()
        bot.answer_callback_query(call.id, "VIP активирован на 7 дней!")
        
    elif item == "freebet":
        if inv.get("freebet", 0) <= 0: return bot.answer_callback_query(call.id, "Нет ставок.", show_alert=True)
        inv["freebet"] -= 1
        free_bets[uid] = free_bets.get(uid, 0) + 1
        save_data()
        bot.answer_callback_query(call.id, "Бесплатная ставка активирована!")

@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().strip() == "магазин")
def shop(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode: return
    if not games_enabled: return bot.reply_to(message, "🎮 Игры отключены.")
    shop_chat_ids[(message.from_user.id, message.chat.id)] = {"chat_id": message.chat.id, "thread_id": message.message_thread_id}
    save_data()
    bot.reply_to(message, "🛒 <b>МАГАЗИН</b>\nВыберите товар 👇", parse_mode="HTML", reply_markup=shop_keyboard())

@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().strip() == "лидеры")
def leaders(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode: return
    if not economy: return bot.reply_to(message, "🏆 Пока нет игроков в рейтинге.")
    txt = "🏆 <b>ТОП ПО МОНЕТАМ</b>\n"
    sorted_eco = sorted(economy.items(), key=lambda x: x[1], reverse=True)[:10]
    for i, (uid_str, coins) in enumerate(sorted_eco, 1):
        uid = int(uid_str)
        vip = "⭐ " if vip_until.get(uid, 0) > time.time() else ""
        txt += f"{i}. {vip}{html.escape(get_display_name(uid))} — {coins} 🪙\n"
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
    return f"🎰 <b>КАЗИНО</b>\n━━━━━━━━━━━━━━━━━━━━\n{label}\n🪙 Баланс: {coins}\n🎰 Буст: ур. {boost}\n⭐ VIP: {'✅' if vip else '❌'}\n💰 Множитель: {'✅' if mult else '❌'}\n🎟 Ставок: {free_cnt}\n━━━━━━━━━━━━━━━━━━━━\nВыберите игру 👇"

def casino_start(message, is_all=False):
    uid = message.from_user.id
    now = time.time()
    if now - last_casino_action.get(uid, 0) < CASINO_COOLDOWN:
        return bot.reply_to(message, f"⏳ Подождите {int(CASINO_COOLDOWN - (now - last_casino_action.get(uid, 0)))} сек.")
    
    if is_all:
        bet = get_user_coins(uid)
        if bet < 10: return bot.reply_to(message, "❌ У вас меньше 10 монет.")
    else:
        try: bet = int(re.sub(r'\s+', ' ', message.text).split()[1])
        except (ValueError, IndexError): return bot.reply_to(message, "🎰 <b>КАЗИНО</b>\n━━━━━━━━━━━━━━━━━━━━\nФормат: <code>казино 100</code>\nМинимальная ставка — 10 🪙", parse_mode="HTML")
    
    if bet < 10: return bot.reply_to(message, "❌ Минимальная ставка — 10 🪙")
    free = free_bets.get(uid, 0) > 0
    if not free and get_user_coins(uid) < bet: return bot.reply_to(message, f"❌ Недостаточно монет.\n💰 У вас: {get_user_coins(uid)} 🪙\n🎰 Нужно: {bet} 🪙")
    
    if uid in active_casino_games or uid in active_roulette or uid in pending_bets or uid in active_duels:
        return bot.reply_to(message, "⚠️ У вас уже есть активная игра. Завершите её.")
        
    if free:
        free_bets[uid] -= 1; save_data()
    else:
        add_coins(uid, -bet)
        
    last_casino_action[uid] = now
    pending_bets[uid] = {"bet": bet, "chat_id": message.chat.id, "thread_id": message.message_thread_id, "free": free}
    bot.reply_to(message, casino_menu_text(uid, bet, free), parse_mode="HTML", reply_markup=casino_games_keyboard())

@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().startswith("казино"))
def cmd_casino(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode: return
    if not casino_enabled: return bot.reply_to(message, "🎰 Казино отключено администрацией.")
    register_user(message.from_user)
    
    if message.text.lower().strip() == "казино все":
        return casino_start(message, is_all=True)
        
    casino_start(message)

def boost_bonus(uid): return min(casino_boost_lvl.get(uid, 0) * 0.02, 0.10)

def win_payout(uid, bet, multiplier=2):
    vip_bonus = 1.05 if vip_until.get(uid, 0) > time.time() else 1.0
    mult_extra = 1.0 if coin_multiplier_until.get(uid, 0) > time.time() else 0.0
    amount = int(bet * multiplier * vip_bonus * (1 + mult_extra))
    add_coins(uid, amount)
    return amount

def result_text(title, bet, lines, won=0, balance=0, extra=""):
    body = "\n".join(lines)
    footer = "━━━━━━━━━━━━━━━━━━━━"
    res = f"🎉 <b>ВЫИГРЫШ: +{won} 🪙</b>" if won > 0 else f"💸 <b>Проигрыш: -{bet} 🪙</b>"
    tail = f"\n{extra}" if extra else ""
    return f"{title}\n{footer}\n{body}{tail}\n{footer}\n{res}\n💰 Баланс: {balance} 🪙"

def casino_finish(call, uid, text):
    active_casino_games.pop(uid, None); active_roulette.pop(uid, None); pending_bets.pop(uid, None)
    try: bot.edit_message_text(text, call.message.chat.id, call.message.message_id, parse_mode="HTML")
    except: 
        try: bot.send_message(call.message.chat.id, text, parse_mode="HTML")
        except: pass

@bot.callback_query_handler(func=lambda c: c.data.startswith("cas_") and c.data != "cas_roul_noop")
def casino_callbacks(call):
    uid, data = call.from_user.id, call.data
    game = pending_bets.get(uid) or active_casino_games.get(uid)

    if data.startswith("cas_info_"):
        bot.answer_callback_query(call.id)
        if not game:
            try: bot.edit_message_text("🎰 Игра завершена. Начните: <code>казино [ставка]</code>", call.message.chat.id, call.message.message_id, parse_mode="HTML", reply_markup=casino_games_keyboard())
            except: pass
            return
        
        bet = game["bet"]; key = data[len("cas_info_"):]
        
        if key == "num":
            k = types.InlineKeyboardMarkup()
            k.add(types.InlineKeyboardButton("⬅️ Назад к играм", callback_data="cas_back"))
            try:
                bot.edit_message_text("🔢 <b>УГАДАЙ ЧИСЛО</b>\n━━━━━━━━━━━━━━━━━━━━\n🚧 <b>УШЛИ НА ПЕРЕКУР</b>\nИгра временно приостановлена. Скоро вернёмся (нет).\nПока что идите в рулетку, там веселее.", call.message.chat.id, call.message.message_id, reply_markup=k, parse_mode="HTML")
            except: pass
            return
            
        infos = {
            "coin": "🪙 <b>МОНЕТКА</b>\n━━━━━━━━━━━━━━━━━━━━\n🦅 Орёл — x2\n🪙 Решка — x2\n🧱 Ребро — x3 (22%)",
            "dice": "🎲 <b>КУБИКИ</b>\n━━━━━━━━━━━━━━━━━━━━\n✅ Сумма > 7 — x2\n❌ Сумма ≤ 7 — проигрыш",
            "roulette": "🔫 <b>РУССКАЯ РУЛЕТКА</b>\n━━━━━━━━━━━━━━━━━━━━\n1 патрон → x1.5\n2 патрона → x2.0\n3 патрона → x2.5\n4 патрона → x3.0\n5 патронов → x3.5",
            "duel": "⚔️ <b>ДУЭЛЬ НА ДВОИХ</b>\n━━━━━━━━━━━━━━━━━━━━\nСтавка делится на двоих. Один загадывает цвет, второй угадывает.\nКД: 7 минут."
        }
        k = types.InlineKeyboardMarkup(row_width=1)
        k.add(types.InlineKeyboardButton(f"▶️ Играть (ставка {bet})", callback_data="cas_play_" + key), types.InlineKeyboardButton("⬅️ Назад", callback_data="cas_back"))
        try: bot.edit_message_text(infos.get(key, "Игра") + f"\n💰 Ставка: {bet}", call.message.chat.id, call.message.message_id, reply_markup=k, parse_mode="HTML")
        except: pass
        return

    if data == "cas_back":
        bot.answer_callback_query(call.id)
        if not game: return
        try: bot.edit_message_text(casino_menu_text(uid, game["bet"], game.get("free", False)), call.message.chat.id, call.message.message_id, reply_markup=casino_games_keyboard(), parse_mode="HTML")
        except: pass
        return

    if data.startswith("cas_roul_") or data == "cas_roul_shoot":
        bot.answer_callback_query(call.id)
        return _roulette_callback(uid, data, call)

    if not game: return bot.answer_callback_query(call.id, "Игра завершена. Начните: казино [ставка]", show_alert=True)
    if game.get("chat_id") != call.message.chat.id: return bot.answer_callback_query(call.id, "Эта игра в другом чате.", show_alert=True)

    bot.answer_callback_query(call.id)
    bet, boost, chat_id, msg_id = game["bet"], boost_bonus(uid), call.message.chat.id, call.message.message_id

    if uid in pending_bets:
        active_casino_games[uid] = pending_bets.pop(uid); game = active_casino_games[uid]

    if data == "cas_play_coin":
        k = types.InlineKeyboardMarkup(row_width=2)
        k.add(types.InlineKeyboardButton("🦅 Орёл (x2)", callback_data="cas_coin_eagle"), types.InlineKeyboardButton("🪙 Решка (x2)", callback_data="cas_coin_tail"))
        k.add(types.InlineKeyboardButton("🧱 Ребро (x3)", callback_data="cas_coin_edge"))
        try: bot.edit_message_text(f"🪙 <b>МОНЕТКА</b>\n💰 Ставка: {bet} 🪙\nВыберите сторону 👇", chat_id, msg_id, reply_markup=k, parse_mode="HTML")
        except: pass
        return

    if data == "cas_play_dice":
        d1, d2 = random.randint(1, 6), random.randint(1, 6); total = d1 + d2; rerolled = False
        if total <= 7 and random.random() < boost: d1, d2 = random.randint(1, 6), random.randint(1, 6); total = d1 + d2; rerolled = True
        won = win_payout(uid, bet, 2) if total > 7 else 0
        lines = [f"🎲 {d1} + {d2} = {total}", f"🎯 {'✅' if total > 7 else '❌'} (нужно > 7)"]
        return casino_finish(call, uid, result_text("🎲 КУБИКИ", bet, lines, won, get_user_coins(uid), "🎰 Буст!" if rerolled else ""))

    if data == "cas_play_duel":
        active_duels[uid] = {"host": uid, "bet": bet, "chat_id": chat_id, "msg_id": msg_id}
        active_casino_games.pop(uid, None)
        
        text = f"⚔️ <b>ДУЭЛЬ НА ДВОИХ</b>\n━━━━━━━━━━━━━━━━━━━━\n👤 Первый: {html.escape(get_display_name(uid))}\n💰 Ставка: {bet} 🪙\n\n⏳ Ждём второго игрока (2 минуты)..."
        k = types.InlineKeyboardMarkup()
        k.add(types.InlineKeyboardButton("Присоединиться", callback_data="duel_join"))
        
        try: bot.edit_message_text(text, chat_id, msg_id, reply_markup=k, parse_mode="HTML")
        except: pass
        Thread(target=_duel_timeout, args=(uid,), daemon=True).start()
        return

    if data.startswith("cas_coin_"):
        choice = data.split("_")[-1]; edge_chance = max(0.22 + boost, 0.10); r = random.random()
        side = "edge" if r < edge_chance else random.choice(["eagle", "tail"])
        names = {"eagle": "🦅", "tail": "🪙", "edge": "🧱"}
        won = win_payout(uid, bet, 3 if choice == "edge" else 2) if choice == side else 0
        return casino_finish(call, uid, result_text("🪙 МОНЕТКА", bet, [f"Ваш выбор: {names[choice]}", f"Выпало: {names[side]}"], won, get_user_coins(uid)))

# ==================================================
# ДУЭЛЬ
# ==================================================
def _duel_timeout(host_id):
    time.sleep(DUEL_WAIT_TIME)
    duel = active_duels.pop(host_id, None)
    if not duel: return
    bet = duel["bet"]
    add_coins(host_id, bet) # Возврат
    save_data()
    try:
        bot.edit_message_text(f"⚔️ <b>ДУЭЛЬ НЕ СОСТОЯЛАСЬ</b>\nНикто не присоединился. Ставка {bet} 🪙 возвращена.", duel["chat_id"], duel["msg_id"], parse_mode="HTML")
    except: pass

@bot.callback_query_handler(func=lambda c: c.data == "duel_join")
def duel_join(call):
    uid = call.from_user.id
    duel = None
    host_id = None
    for h, d in active_duels.items():
        if d["chat_id"] == call.message.chat.id:
            host_id, duel = h, d
            break
    if not duel: return bot.answer_callback_query(call.id, "Дуэль уже отменена.", show_alert=True)
    if uid == host_id: return bot.answer_callback_query(call.id, "Нельзя играть с самим собой.", show_alert=True)
    if get_user_coins(uid) < duel["bet"]: return bot.answer_callback_query(call.id, f"Нужно {duel['bet']} 🪙.", show_alert=True)
    
    bot.answer_callback_query(call.id, "Вы в игре!")
    add_coins(uid, -duel["bet"])
    active_duels.pop(host_id, None)
    
    # Таймер на раздумье
    color = random.choice(["🔴 КРАСНЫЙ", "🟡 ЖЁЛТЫЙ", "🔵 СИНИЙ", "🟢 ЗЕЛЁНЫЙ"])
    try:
        bot.send_message(uid, f"🎨 Ваш цвет: <b>{color}</b>\n\nТеперь хост должен нажать верный цвет. Если он ошибется — вы получите {duel['bet'] * 4} монет. Если угадает — {duel['bet'] * 2} монет заберет он.", parse_mode="HTML")
    except: pass
    
    text = f"⚔️ <b>ДУЭЛЬ НА ДВОИХ!</b>\n━━━━━━━━━━━━━━━━━━━━\n👤 Хост: {html.escape(get_display_name(host_id))}\n👤 Участник: {html.escape(get_display_name(uid))}\n💰 Банк: {duel['bet'] * 2} 🪙\n━━━━━━━━━━━━━━━━━━━━\n👤 Хост, нажмите верный цвет (участнику он отправлен в ЛС!):"
    
    k = types.InlineKeyboardMarkup(row_width=2)
    k.add(
        types.InlineKeyboardButton("🔴", callback_data=f"duel_pick_red"), types.InlineKeyboardButton("🟡", callback_data=f"duel_pick_yellow"),
        types.InlineKeyboardButton("🔵", callback_data=f"duel_pick_blue"), types.InlineKeyboardButton("🟢", callback_data=f"duel_pick_green")
    )
    try: bot.edit_message_text(text, duel["chat_id"], duel["msg_id"], reply_markup=k, parse_mode="HTML")
    except: pass
    
    duel["secret_color"] = color
    duel["guest"] = uid
    active_duels[host_id] = duel

@bot.callback_query_handler(func=lambda c: c.data.startswith("duel_pick_"))
def duel_pick(call):
    uid = call.from_user.id
    duel = None
    host_id = None
    for h, d in active_duels.items():
        if d["chat_id"] == call.message.chat.id and d.get("guest"):
            host_id, duel = h, d
            break
            
    if not duel or uid != host_id: return bot.answer_callback_query(call.id, "Не ваша дуэль.", show_alert=True)
    
    bot.answer_callback_query(call.id)
    pick = call.data.replace("duel_pick_", "")
    secret = duel["secret_color"]
    bet = duel["bet"]
    guest = duel["guest"]
    active_duels.pop(host_id, None)
    
    color_names = {"red": "🔴 КРАСНЫЙ", "yellow": "🟡 ЖЁЛТЫЙ", "blue": "🔵 СИНИЙ", "green": "🟢 ЗЕЛЁНЫЙ"}
    win = pick in secret.lower()
    
    if win:
        payout = win_payout(host_id, bet, 2)
        text = f"⚔️ <b>ДУЭЛЬ ЗАВЕРШЕНА!</b>\n━━━━━━━━━━━━━━━━━━━━\nХост угадал цвет!\n🎉 Победа: {html.escape(get_display_name(host_id))}\n💰 Выигрыш: {payout} 🪙"
    else:
        add_coins(guest, bet * 4)
        text = f"⚔️ <b>ДУЭЛЬ ЗАВЕРШЕНА!</b>\n━━━━━━━━━━━━━━━━━━━━\nХост НЕ угадал цвет (был {secret})!\n🎉 Победа: {html.escape(get_display_name(guest))}\n💰 Выигрыш: {bet * 4} 🪙"
    
    try: bot.edit_message_text(text, duel["chat_id"], duel["msg_id"], parse_mode="HTML")
    except: pass

# ==================================================
# МАГАЗИН (Логика)
# ==================================================
def shop_item_info(uid, item):
    lvl = casino_boost_lvl.get(uid, 0); prices = [1000, 2000, 5000, 10000, 100000]
    infos = {
        "boost": f"🎰 <b>БУСТ КАЗИНО</b>\n━━━━━━━━━━━━━━━━━━━━\n📈 Ур: {lvl}/5\n💵 Цена: {prices[lvl] if lvl < 5 else '—'} 🪙",
        "mult": "💰 <b>МНОЖИТЕЛЬ МОНЕТ</b>\n━━━━━━━━━━━━━━━━━━━━\n💵 Цена: 2000 🪙\n⏱ 1 час",
        "chest": "🎁 <b>СУНДУК УДАЧИ</b>\n━━━━━━━━━━━━━━━━━━━━\n💵 Цена: 300 🪙\n🎲 Дроп: 0 / 200 / 1000 / 3000 / 10000",
        "vip": "⭐ <b>VIP НА 7 ДНЕЙ</b>\n━━━━━━━━━━━━━━━━━━━━\n💵 Цена: 10000 🪙",
        "freebet": f"🎟 <b>БЕСПЛАТНАЯ СТАВКА</b>\n━━━━━━━━━━━━━━━━━━━━\n💵 Цена: 1500 🪙\n🎁 У вас: {free_bets.get(uid, 0)}",
        "garant": "🛡 <b>ГАРАНТ</b>\n━━━━━━━━━━━━━━━━━━━━\n💵 Цена: 5000 🪙\nВозвращает 50% при проигрыше.",
        "empire": "👑 <b>СВЕРХДЕРЖАВА</b>\n━━━━━━━━━━━━━━━━━━━━\n💵 Цена: 99 999 999 999 🪙"
    }
    return infos.get(item)

@bot.callback_query_handler(func=lambda c: c.data.startswith("shop_info_"))
def shop_info(call):
    uid, item = call.from_user.id, call.data.replace("shop_info_", "")
    if test_mode(call.message.chat.id): return bot.answer_callback_query(call.id, "🧪 Тест.", show_alert=True)
    bot.answer_callback_query(call.id)
    info = shop_item_info(uid, item)
    if not info: return
    k = types.InlineKeyboardMarkup(row_width=1)
    k.add(types.InlineKeyboardButton("💳 Купить", callback_data=f"shop_buy_{item}"), types.InlineKeyboardButton("❌ Отмена", callback_data="shop_cancel"))
    saved = shop_chat_ids.get((uid, call.message.chat.id)); thread_id = saved.get("thread_id") if isinstance(saved, dict) else None
    try:
        if thread_id: bot.send_message(call.message.chat.id, info, parse_mode="HTML", reply_markup=k, message_thread_id=thread_id)
        else: bot.send_message(call.message.chat.id, info, parse_mode="HTML", reply_markup=k)
    except: bot.send_message(call.message.chat.id, info, parse_mode="HTML", reply_markup=k)

@bot.callback_query_handler(func=lambda c: c.data.startswith("shop_") and not c.data.startswith("shop_info_"))
def shop_buy(call):
    uid, chat = call.from_user.id, call.message.chat.id
    if call.data == "shop_cancel":
        bot.answer_callback_query(call.id, "Отменено.")
        try: bot.delete_message(chat, call.message.message_id)
        except: pass
        return

    item = call.data.replace("shop_buy_", "")
    if (uid, chat) not in shop_chat_ids: return bot.answer_callback_query(call.id, "Откройте магазин.", show_alert=True)
    if test_mode(chat): return bot.answer_callback_query(call.id, "Тест.", show_alert=True)

    coins = get_user_coins(uid); res = ""
    if item == "boost":
        lvl = casino_boost_lvl.get(uid, 0); prices = [1000, 2000, 5000, 10000, 100000]
        if lvl >= 5: return bot.answer_callback_query(call.id, "Максимум!", show_alert=True)
        price = prices[lvl]
        if coins < price: return bot.answer_callback_query(call.id, f"Нужно {price}.", show_alert=True)
        add_coins(uid, -price); casino_boost_lvl[uid] = lvl + 1
        res = f"🎰 Буст куплен!"
    elif item == "mult":
        if coins < 2000: return bot.answer_callback_query(call.id, "Нужно 2000.", show_alert=True)
        add_coins(uid, -2000)
        get_inventory(uid)["mult"] = get_inventory(uid).get("mult", 0) + 1
        res = f"💰 Множитель в инвентаре!"
    elif item == "chest":
        if coins < 300: return bot.answer_callback_query(call.id, "Нужно 300.", show_alert=True)
        add_coins(uid, -300)
        get_inventory(uid)["chest"] = get_inventory(uid).get("chest", 0) + 1
        res = f"🎁 Сундук в инвентаре!"
    elif item == "vip":
        if coins < 10000: return bot.answer_callback_query(call.id, "Нужно 10000.", show_alert=True)
        add_coins(uid, -10000)
        get_inventory(uid)["vip"] = get_inventory(uid).get("vip", 0) + 1
        res = f"⭐ VIP в инвентаре!"
    elif item == "freebet":
        if coins < 1500: return bot.answer_callback_query(call.id, "Нужно 1500.", show_alert=True)
        add_coins(uid, -1500)
        get_inventory(uid)["freebet"] = get_inventory(uid).get("freebet", 0) + 1
        res = f"🎟 Бесплатная ставка в инвентаре!"
    elif item == "garant":
        if coins < 5000: return bot.answer_callback_query(call.id, "Нужно 5000.", show_alert=True)
        add_coins(uid, -5000)
        get_inventory(uid)["garant"] = get_inventory(uid).get("garant", 0) + 1
        res = f"🛡 Гарант в инвентаре!"
    elif item == "empire":
        if coins < 99999999999: return bot.answer_callback_query(call.id, "😂", show_alert=True)
        add_coins(uid, -99999999999); res = f"👑 Олигарх!"
    else: return

    save_data(); bot.answer_callback_query(call.id, "Куплено!")
    try: bot.delete_message(chat, call.message.message_id)
    except: pass
    saved = shop_chat_ids.get((uid, chat)); origin_chat = saved.get("chat_id", chat) if isinstance(saved, dict) else chat; thread_id = saved.get("thread_id") if isinstance(saved, dict) else None
    try:
        if thread_id: bot.send_message(origin_chat, res, parse_mode="HTML", message_thread_id=thread_id)
        else: bot.send_message(origin_chat, res, parse_mode="HTML")
    except: bot.send_message(origin_chat, res, parse_mode="HTML")

# ==================================================
# ЛС АДМИНА
# ==================================================
@bot.message_handler(chat_types=["private"], content_types=["text"])
def admin_action_text(message):
    uid = message.from_user.id
    action = waiting_for_admin_action.get(uid)
    if not action or not has_full_access(uid): return
    text = (message.text or "").strip()
    if text.lower() == "отмена":
        waiting_for_admin_action.pop(uid, None); pending_restrictions.pop(uid, None); admin_menu(uid); return
    if action == "edit_rules":
        save_player_rules(text); waiting_for_admin_action.pop(uid, None); add_log("rules", "Правила обновлены", uid); bot.send_message(uid, "✅ Обновлено."); admin_menu(uid); return
    if action == "edit_status":
        global server_status; server_status = text; waiting_for_admin_action.pop(uid, None); add_log("status", f"Статус: {text}", uid); save_data(); bot.send_message(uid, "✅ Статус обновлён."); admin_menu(uid); return

    rolemap = {"role_add": (admins_list, "🛡 Админ", True), "role_del": (admins_list, "🛡 Админ", False), "tech_add": (techs_list, "🖥 Техотдел", True), "tech_del": (techs_list, "🖥 Техотдел", False), "chief_add": (chiefs_list, "👑 Главный создатель", True), "chief_del": (chiefs_list, "👑 Главный создатель", False)}
    if action in rolemap:
        if not can_manage_staff(uid): return bot.send_message(uid, deny_text("owner", "chief"), parse_mode="HTML")
        target = find_user(text)
        if not target: return bot.send_message(uid, "❌ Не найден.")
        lst, title, add = rolemap[action]
        if target == OWNER_ID: return bot.send_message(uid, "Нельзя менять роль владельца.")
        if add: lst.add(target)
        else: lst.discard(target)
        waiting_for_admin_action.pop(uid, None); save_data(); add_log("staff", f"{title} {'выдан' if add else 'снят'} {get_display_name(target)}", uid)
        bot.send_message(uid, f"✅ {title} {'выдан' if add else 'снят'}: {get_display_name(target)}")
        if add:
            try: bot.send_message(target, f"🎉 Вам выдана роль <b>{title}</b>.\nВыдал: {html.escape(get_display_name(uid))}", parse_mode="HTML")
            except: pass
        admin_menu(uid); return

    if action == "restriction_add_id":
        try: target = int(text)
        except ValueError: return bot.send_message(uid, "❌ ID.")
        pending_restrictions[uid] = {"target": target}; waiting_for_admin_action[uid] = "restriction_add_scope"; return bot.send_message(uid, "Выберите: жалобы / вопросы / идеи / жв / всё")
    if action == "restriction_add_scope":
        scope = {"жалобы": "complaint", "вопросы": "question", "идеи": "idea", "жв": "both", "всё": "all"}.get(text.lower())
        if not scope: return bot.send_message(uid, "❌ Жалобы/вопросы/идеи/жв/всё")
        pending_restrictions[uid]["scope"] = scope; waiting_for_admin_action[uid] = "restriction_add_minutes"; return bot.send_message(uid, "На сколько минут?")
    if action == "restriction_add_minutes":
        try: mins = int(text)
        except ValueError: return bot.send_message(uid, "❌ Число.")
        if mins < 1 or mins > 525600: return bot.send_message(uid, "❌ От 1 минуты до 365 дней.")
        pending_restrictions[uid]["minutes"] = mins; waiting_for_admin_action[uid] = "restriction_add_reason"; return bot.send_message(uid, "Причина?")
    if action == "restriction_add_reason":
        d = pending_restrictions.pop(uid, {})
        if not d: return bot.send_message(uid, "❌ Данные потеряны.")
        until = apply_restriction(d["target"], d["scope"], d["minutes"] * 60, text, uid)
        waiting_for_admin_action.pop(uid, None); bot.send_message(uid, f"✅ Ограничение до {format_time(until)}."); admin_menu(uid); return
    if action == "restriction_remove":
        try: target = int(text)
        except ValueError: return bot.send_message(uid, "❌ ID.")
        remove_restrictions(target); save_data(); waiting_for_admin_action.pop(uid, None); bot.send_message(uid, "✅ Ограничения сняты."); admin_menu(uid); return
    if action == "search":
        try: target = int(text)
        except ValueError: return bot.send_message(uid, "❌ ID.")
        waiting_for_admin_action.pop(uid, None); show_logs(uid, search_id=target); return
    if action == "admin_idea":
        waiting_for_admin_action.pop(uid, None)
        try:
            bot.send_message(ADMIN_CHAT_ID, f"💡 <b>ИДЕЯ ОТ АДМИНИСТРАЦИИ</b>\n{html.escape(text)}\n👤 {html.escape(get_display_name(uid))}", parse_mode="HTML", message_thread_id=COMPLAINTS_TOPIC_ID)
            bot.send_message(uid, "✅ Отправлено!")
        except: bot.send_message(uid, "⚠️ Ошибка.")
        admin_menu(uid); return

@bot.message_handler(chat_types=["private"], content_types=["text", "photo", "video", "document", "audio", "voice", "sticker", "animation", "video_note", "contact", "location"])
def player_messages(message):
    global server_status
    if sleep_mode: return
    uid = message.from_user.id
    if uid in waiting_for_admin_action: return
    if maintenance_mode and not (uid == OWNER_ID or is_chief(uid) or is_tech(uid)): return bot.send_message(uid, get_maintenance_text(), parse_mode="HTML")
    text = (message.text or "").strip()
    if text.lower() == "статус": return bot.send_message(uid, get_full_status(), parse_mode="HTML")
    if text.lower().startswith("статус ") and can_edit_status(uid):
        server_status = text[7:].strip(); add_log("status", f"Статус: {server_status}", uid); save_data(); bot.send_message(uid, "✅ Статус обновлён."); return
    if text.lower() == "отмена":
        waiting_for_player_action.pop(uid, None); pending_restrictions.pop(uid, None); bot.send_message(uid, "❌ Отменено."); return
    if text.lower() == "/start": return
    if has_full_access(uid) and uid not in waiting_for_player_action: return
    
    register_user(message.from_user)
    category = waiting_for_player_action.get(uid)
    if not category: return bot.send_message(uid, "Выберите действие в меню.", reply_markup=player_keyboard())
    category_map = {"ЖАЛОБА": "complaint", "ВОПРОС": "question", "ИДЕЯ": "idea"}
    restriction = get_active_restriction(uid, category_map[category])
    if restriction:
        bot.send_message(uid, f"🔇 Ограничено до {format_time(restriction['until'])}\nПричина: {html.escape(restriction.get('reason', ''))}", parse_mode="HTML")
        waiting_for_player_action.pop(uid, None); return
    
    now = time.time()
    if not has_full_access(uid) and now - last_player_submission.get(uid, 0) < PLAYER_COOLDOWN:
        return bot.send_message(uid, f"⏳ Подождите {int(PLAYER_COOLDOWN - (now - last_player_submission[uid]))} сек.")
    
    last_player_submission[uid] = now
    content = message.text or message.caption or "[Вложение]"
    sender = html.escape(get_display_name(uid))
    footer = f"━━━━━━━━━━━━━━━━━━━━\n👤 {sender}\n🆔 {uid}\n🕒 {message_time(message)}"
    add_message_log(f"{category} от {uid}: {content[:200]}")
    
    try:
        if message.content_type == "text": bot.send_message(ADMIN_CHAT_ID, f"📝 ОБРАЩЕНИЕ: {category}\n{html.escape(message.text)}\n\n{footer}", parse_mode="HTML", message_thread_id=COMPLAINTS_TOPIC_ID)
        else:
            bot.forward_message(ADMIN_CHAT_ID, message.chat.id, message.message_id, message_thread_id=COMPLAINTS_TOPIC_ID)
            bot.send_message(ADMIN_CHAT_ID, f"📝 ОБРАЩЕНИЕ: {category}\n{footer}", parse_mode="HTML", message_thread_id=COMPLAINTS_TOPIC_ID)
    except Exception as e: return bot.send_message(uid, f"⚠️ Не удалось передать обращение: {html.escape(str(e)[:180])}")
    
    waiting_for_player_action.pop(uid, None)
    bot.send_message(uid, "✅ Передано администрации.", reply_markup=player_keyboard() if not has_full_access(uid) else admin_keyboard())

@bot.message_handler(func=lambda m: m.chat.id == ADMIN_CHAT_ID, content_types=["text", "photo", "video", "document", "audio", "voice", "sticker", "animation"])
def admin_group_reply(message):
    if sleep_mode or not message.reply_to_message or not has_full_access(message.from_user.id): return
    original = message.reply_to_message.text or message.reply_to_message.caption or ""
    match = re.search(r"🆔\s*(\d+)", original)
    if not match: return bot.reply_to(message, "ℹ️ Ответьте на футер обращения.")
    target = int(match.group(1))
    try:
        bot.copy_message(target, message.chat.id, message.message_id)
        bot.reply_to(message, "✉️ Доставлено.")
    except Exception as e: bot.reply_to(message, f"⚠️ Не доставлено: {html.escape(str(e)[:180])}")

# ==================================================
# CALLBACKS / АДМИН-ПАНЕЛЬ
# ==================================================
@bot.callback_query_handler(func=lambda c: not c.data.startswith(("cas_", "shop_", "inv_", "duel_", "trial_")))
def callbacks(call):
    global maintenance_mode, sleep_mode, moderation_enabled, games_enabled, casino_enabled
    uid, data = call.from_user.id, call.data
    register_user(call.from_user)
    if sleep_mode and uid != OWNER_ID: return bot.answer_callback_query(call.id, "💤 Спящий режим.", show_alert=True)

    player_btn = {"player_complaint": "ЖАЛОБА", "player_question": "ВОПРОС", "player_idea": "ИДЕЯ"}
    if data in player_btn or data in ("player_staff", "player_rules"):
        if has_full_access(uid) and data not in ("player_staff",): return bot.answer_callback_query(call.id, "Только для игроков.", show_alert=True)
        bot.answer_callback_query(call.id)
        if data == "player_staff": return show_staff(uid)
        if data == "player_rules": return bot.send_message(uid, get_player_rules() or "Правила удалены.", parse_mode="HTML", reply_markup=player_keyboard())
        waiting_for_player_action[uid] = player_btn[data]
        return bot.send_message(uid, "📩 Отправьте сообщение/вложение.", reply_markup=types.ForceReply())

    if not has_full_access(uid): return bot.answer_callback_query(call.id, deny_alert("owner", "chief", "admin", "tech"), show_alert=True)
    bot.answer_callback_query(call.id)

    if data == "admin_home": return admin_menu(uid)
    if data == "status_edit":
        if not can_edit_status(uid): return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        waiting_for_admin_action[uid] = "edit_status"; return bot.send_message(uid, "Отправьте текст статуса.", reply_markup=types.ForceReply())
    if data == "section_settings":
        if not can_manage_maintenance(uid): return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        return bot.send_message(uid, "🛠 <b>НАСТРОЙКИ</b>", parse_mode="HTML", reply_markup=settings_keyboard())
    if data in ("maintenance_toggle", "sleep_toggle", "moderation_toggle"):
        if not can_manage_maintenance(uid): return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        if data == "maintenance_toggle": maintenance_mode = not maintenance_mode; label, state = "🛠 Техобслуживание", maintenance_mode
        elif data == "sleep_toggle": sleep_mode = not sleep_mode; label, state = "💤 Сон", sleep_mode
        else: moderation_enabled = not moderation_enabled; label, state = "⚖️ Модерация", moderation_enabled
        save_data(); return bot.send_message(uid, f"{label}: {'🔴 ВКЛ' if state else '🟢 ВЫКЛ'}", reply_markup=settings_keyboard())
    if data == "games_toggle":
        if not can_manage_maintenance(uid): return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        return bot.send_message(uid, "🎮 <b>ИГРЫ</b>", parse_mode="HTML", reply_markup=games_keyboard())
    if data in ("games_enable_toggle", "casino_enable_toggle"):
        if not can_manage_maintenance(uid): return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        if data == "games_enable_toggle": games_enabled = not games_enabled
        else: casino_enabled = not casino_enabled
        save_data(); return bot.send_message(uid, "✅ Настройка изменена.", reply_markup=games_keyboard())
    if data == "section_staff":
        if not can_manage_staff(uid): return bot.send_message(uid, deny_text("owner", "chief"), parse_mode="HTML")
        return bot.send_message(uid, "👥 <b>ПЕРСОНАЛ</b>", parse_mode="HTML", reply_markup=staff_keyboard())
    if data == "show_staff": return show_staff(uid, admin=True)
    if data in ("role_add", "role_del", "tech_add", "tech_del", "chief_add", "chief_del"):
        if not can_manage_staff(uid): return bot.send_message(uid, deny_text("owner", "chief"), parse_mode="HTML")
        waiting_for_admin_action[uid] = data; return bot.send_message(uid, "Введите @username или ID.", reply_markup=types.ForceReply())
    if data == "section_logs": return bot.send_message(uid, "📨 <b>ЖУРНАЛЫ</b>", parse_mode="HTML", reply_markup=logs_keyboard())
    if data == "logs_actions": return show_logs(uid)
    if data == "logs_messages": return show_logs(uid, category="messages")
    if data == "search_logs":
        waiting_for_admin_action[uid] = "search"; return bot.send_message(uid, "Введите ID для поиска.", reply_markup=types.ForceReply())
    if data == "section_restrictions":
        if not can_manage_restrictions(uid): return bot.send_message(uid, deny_text("owner", "chief", "admin"), parse_mode="HTML")
        return bot.send_message(uid, "🔇 <b>ОГРАНИЧЕНИЯ</b>", parse_mode="HTML", reply_markup=restrictions_keyboard())
    if data == "restriction_list": return show_restrictions(uid)
    if data == "restriction_add":
        if not can_manage_restrictions(uid): return bot.send_message(uid, deny_text("owner", "chief", "admin"), parse_mode="HTML")
        waiting_for_admin_action[uid] = "restriction_add_id"; return bot.send_message(uid, "Введите ID:", reply_markup=types.ForceReply())
    if data == "restriction_remove":
        if not can_manage_restrictions(uid): return bot.send_message(uid, deny_text("owner", "chief", "admin"), parse_mode="HTML")
        waiting_for_admin_action[uid] = "restriction_remove"; return bot.send_message(uid, "ID для снятия:", reply_markup=types.ForceReply())
    if data == "admin_idea_submit":
        waiting_for_admin_action[uid] = "admin_idea"; return bot.send_message(uid, "💡 Напишите вашу идею (текстом).", reply_markup=types.ForceReply())
    if data == "player_rules_admin":
        if not can_edit_rules(uid): return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        k = types.InlineKeyboardMarkup()
        k.add(types.InlineKeyboardButton("✏️ Изменить", callback_data="rules_edit"), types.InlineKeyboardButton("🗑 Удалить", callback_data="rules_delete_confirm"))
        k.add(types.InlineKeyboardButton("♻️ Стандартные", callback_data="rules_restore"), types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
        return bot.send_message(uid, get_player_rules() or "Правила удалены.", parse_mode="HTML", reply_markup=k)
    if data == "admin_rules":
        if not can_edit_rules(uid): return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        return bot.send_message(uid, ADMIN_RULES, parse_mode="HTML")
    if data == "rules_edit":
        if not can_edit_rules(uid): return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        waiting_for_admin_action[uid] = "edit_rules"; return bot.send_message(uid, "Отправьте текст правил.", reply_markup=types.ForceReply())
    if data == "rules_restore":
        if not can_edit_rules(uid): return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        save_player_rules(DEFAULT_PLAYER_RULES); return bot.send_message(uid, "♻️ Стандартные правила восстановлены.")
    if data == "rules_delete_confirm":
        if not can_edit_rules(uid): return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        save_player_rules(""); return bot.send_message(uid, "🗑 Правила удалены.")

# ==================================================
# ФОНОВЫЙ ПРОЦЕСС ДОЛГОВ
# ==================================================
def _debts_worker():
    while True:
        try: process_debts()
        except Exception as e: print("debt worker:", e)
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
