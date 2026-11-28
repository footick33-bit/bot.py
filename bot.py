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

DOCS_LINK = "https://docs.google.com/document/d/1vTRD_L5dsLxm2nseVOIj_24jqa75rPYLALlOH3ku4os/edit?usp=drivesdk"

bot = telebot.TeleBot(TOKEN)
app = Flask(__name__)
data_lock = RLock()
log_lock = Lock()

last_player_submission = {}

admins_list, chiefs_list, techs_list = set(), set(), set()
users, restrictions, warns = {}, {}, {}

waiting_for_admin_action, waiting_for_player_action = {}, {}
pending_restrictions, test_mode_chats = {}, set()
action_logs, message_logs = [], []

server_status = ""
maintenance_mode = sleep_mode = False
moderation_enabled = True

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
]
SLEEP_PHRASES = [
    "💤 Бот ушёл в спящий режим.",
    "😴 Тихо-тихо… сервер дремлет.",
]
DENY_PHRASES_HTML = [
    "🚫 У вас нет доступа к этой команде.\n🔐 <b>Доступно только:</b> {who}",
    "⛔ Не хватает прав. Эта функция под замком.\n🔑 <b>Ключик есть только у:</b> {who}",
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

# ==================================================
# СОХРАНЕНИЕ
# ==================================================
def save_data():
    with data_lock:
        payload = {
            "admins": list(admins_list), "chiefs": list(chiefs_list), "techs": list(techs_list),
            "users": users, "restrictions": restrictions, "warns": warns,
            "rules": rules_data,
            "status": server_status, "maintenance": maintenance_mode, "sleep": sleep_mode,
            "moderation": moderation_enabled,
            "test_chats": list(test_mode_chats),
            "notes": notes_data, # Сохраняем заметки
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
    global server_status, maintenance_mode, sleep_mode, moderation_enabled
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
        
        rules_data.update(d.get("rules", {}))
        notes_data.update({int(k): v for k, v in d.get("notes", {}).items()}) # Загрузка заметок
        
        server_status = d.get("status", "")
        maintenance_mode = bool(d.get("maintenance", False))
        sleep_mode = bool(d.get("sleep", False))
        moderation_enabled = bool(d.get("moderation", True))
        test_mode_chats.update(map(int, d.get("test_chats", [])))
        action_logs.extend(d.get("actions", []))
        message_logs.extend(d.get("messages", []))
    except Exception as e:
        print("Ошибка загрузки данных:", e)

# ==================================================
# ОГРАНИЧЕНИЯ / ВАРНЫ / ПРАВИЛА / ЗАМЕТКИ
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
rules_data = {"player_rules": DEFAULT_PLAYER_RULES}
notes_data = {} # user_id: {"text": "...", "author_id": ..., "date": ...}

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
def can_give_warns(uid): return moderation_enabled and (uid == OWNER_ID or is_chief(uid) or uid in admins_list)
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

def add_log(cat, text, admin_id=None):
    with log_lock:
        action_logs.append({"time": int(time.time()), "cat": cat, "text": text, "admin_id": admin_id})
        del action_logs[:-500]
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

def get_status_text():
    if maintenance_mode: return "🔧 Тех. работы"
    if sleep_mode: return "💤 Сон"
    return server_status if server_status else "🟢 Работает штатно"

def get_full_status():
    status = get_status_text()
    return f"📊 <b>СТАТУС СЕРВЕРА</b>\n━━━━━━━━━━━━━━━━━━━━\n{html.escape(status)}\n🕒 {current_time()} МСК"

def get_maintenance_text(): return pick(MAINTENANCE_PHRASES)
def get_sleep_text(): return pick(SLEEP_PHRASES)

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
    if uid != OWNER_ID and not is_tech(uid): return bot.reply_to(message, deny_text("owner", "tech"), parse_mode="HTML")
    if message.text.lower().strip() == "тест":
        test_mode_chats.add(chat); save_data()
        bot.reply_to(message, "🧪 <b>ТЕСТОВЫЙ РЕЖИМ ВКЛЮЧЁН.</b>", parse_mode="HTML")
    else:
        test_mode_chats.discard(chat); save_data()
        bot.reply_to(message, "✅ Тестовый режим выключен.")

@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().strip() in ("команды", "помощь", "help", "хелп"))
def group_commands(message):
    if sleep_mode: return
    if test_mode(message.chat.id): return bot.reply_to(message, "🧪 Тестовый режим.")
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
# ЗАМЕТКИ (НОВАЯ ФУНКЦИЯ)
# ==================================================
@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().strip() == "заметка")
def show_notes(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode: return
    uid = message.from_user.id
    note = notes_data.get(uid)
    
    if not note:
        return bot.reply_to(message, "📝 <b>ЗАМЕТКИ</b>\n━━━━━━━━━━━━━━━━━━━━\nℹ️ На вас нет заметок от администрации.\nВы чисты как слеза младенца! ✨", parse_mode="HTML")
    
    author_name = get_display_name(note["author_id"])
    date_str = format_time(note["date"])
    
    text = (
        f"📝 <b>ВАША ЗАМЕТКА</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 <b>Имя игрока:</b> {html.escape(get_display_name(uid))}\n"
        f"📌 <b>Заметка:</b> {html.escape(note['text'])}\n"
        f"✍️ <b>Создал:</b> {html.escape(author_name)}\n"
        f"🕒 <b>Дата:</b> {date_str}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"<i>Эта запись видна только вам и администрации.</i>"
    )
    bot.reply_to(message, text, parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().strip() == "заметки")
def show_all_notes_admin(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode: return
    if not can_give_warns(message.from_user.id):
        return bot.reply_to(message, deny_text("owner", "chief", "admin"), parse_mode="HTML")
    
    if not notes_data:
        return bot.reply_to(message, "📂 <b>БАЗА ЗАМЕТОК</b>\n━━━━━━━━━━━━━━━━━━━━\nПусто. Никого не пометили. 🕊️", parse_mode="HTML")
    
    text = "📂 <b>ВСЕ ЗАМЕТКИ</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    count = 0
    for uid, note in notes_data.items():
        if count >= 15: break # Лимит вывода
        author = get_display_name(note["author_id"])
        text += f"👤 {html.escape(get_display_name(uid))}\n📌 {html.escape(note['text'][:50])}...\n✍️ {html.escape(author)}\n\n"
        count += 1
    
    bot.reply_to(message, text, parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().startswith("заметка "))
def add_note_cmd(message):
    if test_mode(message.chat.id) or sleep_mode or maintenance_mode: return
    if not can_give_warns(message.from_user.id):
        return bot.reply_to(message, deny_text("owner", "chief", "admin"), parse_mode="HTML")
    
    if not message.reply_to_message:
        return bot.reply_to(message, "⚠️ Ответьте на сообщение игрока, чтобы оставить заметку.\nПример: <code>заметка еблан</code>", parse_mode="HTML")
    
    target = message.reply_to_message.from_user
    if target.is_bot: return
    
    register_user(target)
    note_text = message.text[8:].strip() # "заметка " = 8 символов
    
    if not note_text:
        return bot.reply_to(message, "❌ Введите текст заметки после команды.")
    
    notes_data[target.id] = {
        "text": note_text,
        "author_id": message.from_user.id,
        "date": int(time.time())
    }
    save_data()
    
    bot.reply_to(message, f"✅ Заметка для {html.escape(get_display_name(target.id))} сохранена!\n📝 Текст: {html.escape(note_text)}", parse_mode="HTML")

# ==================================================
# АПЕЛЛЯЦИЯ НА РАЗБАН (НОВАЯ ФУНКЦИЯ)
# ==================================================
@bot.message_handler(func=lambda m: m.chat.type == "private" and m.text and m.text.lower().strip() == "апелляция")
def appeal_start(message):
    uid = message.from_user.id
    register_user(message.from_user)
    waiting_for_player_action[uid] = "APPEAL"
    bot.send_message(uid, "⚖️ <b>АПЕЛЛЯЦИЯ НА РАЗБАН</b>\n━━━━━━━━━━━━━━━━━━━━\nНапишите причину, почему вас следует разбанить.\n<i>Ваше обращение будет отправлено администрации.</i>", parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type in ("group", "supergroup") and m.text and m.text.lower().strip() == "апелляция")
def appeal_group_info(message):
    bot.reply_to(message, "⚖️ Чтобы подать апелляцию на разбан, напишите боту в личные сообщения:\n👉 /start\n👉 Команда: <code>апелляция</code>", parse_mode="HTML")

# ==================================================
# МОДЕРАЦИЯ (WARN/MUTE/BAN)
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
# ЛС АДМИНА / ИГРОКА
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
    
    # Обработка Апелляции
    if waiting_for_player_action.get(uid) == "APPEAL":
        text = message.text or "[Вложение]"
        footer = f"━━━━━━━━━━━━━━━━━━━━\n👤 {html.escape(get_display_name(uid))}\n🆔 {uid}\n🕒 {message_time(message)}"
        
        try:
            if message.content_type == "text":
                bot.send_message(ADMIN_CHAT_ID, f"⚖️ <b>АПЕЛЛЯЦИЯ НА РАЗБАН</b>\n{html.escape(message.text)}\n\n{footer}", parse_mode="HTML", message_thread_id=COMPLAINTS_TOPIC_ID)
            else:
                bot.forward_message(ADMIN_CHAT_ID, message.chat.id, message.message_id, message_thread_id=COMPLAINTS_TOPIC_ID)
                bot.send_message(ADMIN_CHAT_ID, f"⚖️ <b>АПЕЛЛЯЦИЯ НА РАЗБАН</b>\n{footer}", parse_mode="HTML", message_thread_id=COMPLAINTS_TOPIC_ID)
            
            waiting_for_player_action.pop(uid, None)
            bot.send_message(uid, "✅ Ваша апелляция отправлена администрации. Ожидайте решения.", reply_markup=types.ReplyKeyboardRemove())
        except Exception as e:
            bot.send_message(uid, f"⚠️ Не удалось отправить: {html.escape(str(e)[:180])}")
        return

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
    restriction = get_active_restriction(uid, category_map.get(category, ""))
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

def add_message_log(text):
    with log_lock:
        message_logs.append({"time": int(time.time()), "text": text})
        del message_logs[:-500]
    save_data()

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
    global maintenance_mode, sleep_mode, moderation_enabled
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

    if not has_full_access(uid): return bot.answer_callback_query(call.id, "Нет доступа.", show_alert=True)
    bot.answer_callback_query(call.id)

    if data == "admin_home": return admin_menu(uid)
    if data == "status_edit":
        if uid != OWNER_ID and not is_chief(uid) and not is_tech(uid): return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        waiting_for_admin_action[uid] = "edit_status"; return bot.send_message(uid, "Отправьте текст статуса.", reply_markup=types.ForceReply())
    if data == "section_settings":
        if uid != OWNER_ID and not is_chief(uid) and not is_tech(uid): return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        return bot.send_message(uid, "🛠 <b>НАСТРОЙКИ</b>", parse_mode="HTML", reply_markup=settings_keyboard())
    if data in ("maintenance_toggle", "sleep_toggle", "moderation_toggle"):
        if uid != OWNER_ID and not is_chief(uid) and not is_tech(uid): return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        if data == "maintenance_toggle": maintenance_mode = not maintenance_mode; label, state = "🛠 Техобслуживание", maintenance_mode
        elif data == "sleep_toggle": sleep_mode = not sleep_mode; label, state = "💤 Сон", sleep_mode
        else: moderation_enabled = not moderation_enabled; label, state = "⚖️ Модерация", moderation_enabled
        save_data(); return bot.send_message(uid, f"{label}: {'🔴 ВКЛ' if state else '🟢 ВЫКЛ'}", reply_markup=settings_keyboard())
    if data == "section_staff":
        if uid != OWNER_ID and not is_chief(uid): return bot.send_message(uid, deny_text("owner", "chief"), parse_mode="HTML")
        return bot.send_message(uid, "👥 <b>ПЕРСОНАЛ</b>", parse_mode="HTML", reply_markup=staff_keyboard())
    if data == "show_staff": return show_staff(uid, admin=True)
    if data in ("role_add", "role_del", "tech_add", "tech_del", "chief_add", "chief_del"):
        if uid != OWNER_ID and not is_chief(uid): return bot.send_message(uid, deny_text("owner", "chief"), parse_mode="HTML")
        waiting_for_admin_action[uid] = data; return bot.send_message(uid, "Введите @username или ID.", reply_markup=types.ForceReply())
    if data == "section_logs": return bot.send_message(uid, "📨 <b>ЖУРНАЛЫ</b>", parse_mode="HTML", reply_markup=logs_keyboard())
    if data == "logs_actions": return show_logs(uid)
    if data == "logs_messages": return show_logs(uid, category="messages")
    if data == "search_logs":
        waiting_for_admin_action[uid] = "search"; return bot.send_message(uid, "Введите ID для поиска.", reply_markup=types.ForceReply())
    if data == "section_restrictions":
        if uid != OWNER_ID and not is_chief(uid) and uid not in admins_list: return bot.send_message(uid, deny_text("owner", "chief", "admin"), parse_mode="HTML")
        return bot.send_message(uid, "🔇 <b>ОГРАНИЧЕНИЯ</b>", parse_mode="HTML", reply_markup=restrictions_keyboard())
    if data == "restriction_list": return show_restrictions(uid)
    if data == "restriction_add":
        if uid != OWNER_ID and not is_chief(uid) and uid not in admins_list: return bot.send_message(uid, deny_text("owner", "chief", "admin"), parse_mode="HTML")
        waiting_for_admin_action[uid] = "restriction_add_id"; return bot.send_message(uid, "Введите ID:", reply_markup=types.ForceReply())
    if data == "restriction_remove":
        if uid != OWNER_ID and not is_chief(uid) and uid not in admins_list: return bot.send_message(uid, deny_text("owner", "chief", "admin"), parse_mode="HTML")
        waiting_for_admin_action[uid] = "restriction_remove"; return bot.send_message(uid, "ID для снятия:", reply_markup=types.ForceReply())
    if data == "admin_idea_submit":
        waiting_for_admin_action[uid] = "admin_idea"; return bot.send_message(uid, "💡 Напишите вашу идею (текстом).", reply_markup=types.ForceReply())
    if data == "player_rules_admin":
        if uid != OWNER_ID and not is_chief(uid) and not is_tech(uid): return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        k = types.InlineKeyboardMarkup()
        k.add(types.InlineKeyboardButton("✏️ Изменить", callback_data="rules_edit"), types.InlineKeyboardButton("🗑 Удалить", callback_data="rules_delete_confirm"))
        k.add(types.InlineKeyboardButton("♻️ Стандартные", callback_data="rules_restore"), types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_home"))
        return bot.send_message(uid, get_player_rules() or "Правила удалены.", parse_mode="HTML", reply_markup=k)
    if data == "admin_rules":
        if uid != OWNER_ID and not is_chief(uid) and not is_tech(uid): return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        return bot.send_message(uid, "━━━━━━━━━━━━━━━━━━━━━━\n🛡 ПРАВИЛА ДЛЯ АДМИНИСТРАЦИИ\n━━━━━━━━━━━━━━━━━━━━━━\n\n1️⃣ Запрещено злоупотреблять полномочиями.\n\n2️⃣ Запрещено выдавать роли без причины.\n\n3️⃣ Администратор обязан соблюдать спокойствие.\n\n4️⃣ Отвечать игрокам вежливо и по делу.\n\n5️⃣ Не разглашать внутренние логи.", parse_mode="HTML")
    if data == "rules_edit":
        if uid != OWNER_ID and not is_chief(uid) and not is_tech(uid): return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        waiting_for_admin_action[uid] = "edit_rules"; return bot.send_message(uid, "Отправьте текст правил.", reply_markup=types.ForceReply())
    if data == "rules_restore":
        if uid != OWNER_ID and not is_chief(uid) and not is_tech(uid): return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        save_player_rules(DEFAULT_PLAYER_RULES); return bot.send_message(uid, "♻️ Стандартные правила восстановлены.")
    if data == "rules_delete_confirm":
        if uid != OWNER_ID and not is_chief(uid) and not is_tech(uid): return bot.send_message(uid, deny_text("owner", "chief", "tech"), parse_mode="HTML")
        save_player_rules(""); return bot.send_message(uid, "🗑 Правила удалены.")

def show_logs(uid, category=None, search_id=None):
    lines = []
    source = action_logs if category != "messages" else message_logs
    if search_id:
        source = [l for l in source if str(search_id) in str(l.get("text", ""))]
    
    if not source:
        return bot.send_message(uid, "📭 Журнал пуст.")
        
    for item in reversed(source[-20:]):
        t = format_time(item["time"]) if isinstance(item, dict) else "?"
        txt = item.get("text", "") if isinstance(item, dict) else str(item)
        lines.append(f"🕒 {t}\n📝 {html.escape(txt[:150])}\n")
        
    bot.send_message(uid, "📜 <b>ЖУРНАЛ</b>\n━━━━━━━━━━━━━━━━━━━━\n" + "\n".join(lines), parse_mode="HTML")

def show_restrictions(uid):
    active = []
    for uid_str, data in restrictions.items():
        for cat, item in data.items():
            if int(item.get("until", 0)) > int(time.time()):
                active.append((int(uid_str), item))
    
    if not active:
        return bot.send_message(uid, "🟢 Нет активных ограничений.")
        
    text = "🔇 <b>АКТИВНЫЕ ОГРАНИЧЕНИЯ</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    for target_id, item in active[:15]:
        text += f"👤 {html.escape(get_display_name(target_id))}\n📌 {html.escape(item['reason'])}\n⏳ До: {format_time(item['until'])}\n\n"
        
    bot.send_message(uid, text, parse_mode="HTML")

# ==================================================
# ЗАПУСК
# ==================================================
if __name__ == "__main__":
    load_data()
    import logging
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    Thread(target=run_web, daemon=True).start()
    print("🤖 Бот запущен (Clean Mode) | База загружена | Веб-сервер активен")
    bot.infinity_polling(timeout=10, long_polling_timeout=5, skip_pending=True)
