import os, re, json, html, time, logging, traceback
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from threading import Thread, RLock

import telebot
from telebot import types
from flask import Flask

# ==================================================
# CONFIG
# ==================================================

TOKEN = os.getenv("BOT_TOKEN")
if not TOKEN:
    raise RuntimeError("BOT_TOKEN не задан в переменных окружения Render")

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
    8309209470: "@CMEPTb_OT_ALKO"
}

TZ = ZoneInfo("Europe/Moscow")

bot = telebot.TeleBot(TOKEN)
app = Flask(__name__)
lock = RLock()

admins = set()
chiefs = set()
techs = {OWNER_ID}

users = {}
warns = {}
restrictions = {}
notes = {}
appeals = {}

action_logs = []
message_logs = []

waiting_player = {}
waiting_admin = {}
last_submission = {}
test_chats = set()

maintenance = False
sleeping = False
moderation = True

server_status = ""
player_rules = ""
legacy = {}


# ==================================================
# TEXT
# ==================================================

DEFAULT_RULES = """📜 Правила чата

1. Уважайте участников.
2. Запрещены спам и реклама без разрешения.
3. Не публикуйте запрещённый контент.
4. Следуйте указаниям администрации.
"""

ADMIN_RULES = """🛡 Правила администрации

• Действуйте справедливо.
• По возможности указывайте причину наказания.
• Не злоупотребляйте полномочиями.
• Не выдавайте наказания администрации без согласования.
"""


def now():
    return datetime.now(TZ).strftime("%d.%m.%Y %H:%M:%S")


def safe(s):
    return html.escape(str(s or ""), quote=False)


def is_owner(uid):
    return uid == OWNER_ID


def is_chief(uid):
    return uid in chiefs


def is_tech(uid):
    return uid in techs


def full_access(uid):
    return (
        is_owner(uid)
        or uid in chiefs
        or uid in admins
        or uid in techs
    )


def can_staff(uid):
    return is_owner(uid) or is_chief(uid)


def can_mod(uid):
    return moderation and (
        is_owner(uid)
        or uid in chiefs
        or uid in admins
    )


def protected(uid):
    return full_access(uid)


def display(uid):
    d = users.get(str(uid), {})
    name = d.get("name") or d.get("username") or FORCED_NAMES.get(uid) or str(uid)

    if d.get("username"):
        return "@" + d["username"]

    return FORCED_NAMES.get(uid, name)


def register(u):
    if not u:
        return

    users[str(u.id)] = {
        "name": u.full_name,
        "username": u.username,
        "seen": now()
    }


# ==================================================
# DATA SAVE / LOAD
# ==================================================

def add_log(category, text, actor=None):
    action_logs.append({
        "time": now(),
        "category": category,
        "text": str(text),
        "actor": actor
    })

    del action_logs[:-500]
    save_data()


def save_data():
    with lock:
        data = {
            "admins": list(admins),
            "chiefs": list(chiefs),
            "techs": list(techs),

            "users": users,
            "warns": warns,
            "restrictions": restrictions,
            "notes": notes,
            "appeals": appeals,

            "actions": action_logs[-500:],
            "messages": message_logs[-500:],

            "test_chats": list(test_chats),

            "maintenance": maintenance,
            "sleep": sleeping,
            "moderation": moderation,

            "status": server_status,
            "player_rules": player_rules
        }

        # Старые игровые данные оставляем в резервном JSON,
        # но игровые функции больше не запускаются.
        for key, value in legacy.items():
            if key not in data and key in (
                "economy",
                "inventory",
                "debts",
                "boost",
                "vip",
                "free_bets",
                "mult",
                "actions_old"
            ):
                data[key] = value

        tmp = DATA_FILE + ".tmp"

        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)

            os.replace(tmp, DATA_FILE)

        except Exception as e:
            print("Save error:", e)


def load_data():
    global maintenance
    global sleeping
    global moderation
    global server_status
    global player_rules
    global legacy

    # Закреплённые роли
    admins.update(FORCED_ADMINS)
    chiefs.update(FORCED_CHIEFS)
    techs.update(FORCED_TECHS)
    techs.add(OWNER_ID)

    if not os.path.exists(DATA_FILE):
        return

    try:
        with open(DATA_FILE, encoding="utf-8") as f:
            data = json.load(f)

        legacy = data.copy()

        admins.update(map(int, data.get("admins", [])))
        chiefs.update(map(int, data.get("chiefs", [])))
        techs.update(map(int, data.get("techs", [])))

        users.update(data.get("users", {}))
        warns.update(data.get("warns", {}))
        restrictions.update(data.get("restrictions", {}))
        notes.update(data.get("notes", {}))
        appeals.update(data.get("appeals", {}))

        action_logs.extend(data.get("actions", []))
        message_logs.extend(data.get("messages", []))

        test_chats.update(map(int, data.get("test_chats", [])))

        maintenance = bool(data.get("maintenance", False))
        sleeping = bool(data.get("sleep", False))
        moderation = bool(data.get("moderation", True))

        server_status = data.get("status", "")

        player_rules = data.get(
            "player_rules",
            data.get("rules", {}).get("player_rules", DEFAULT_RULES)
        )

    except Exception as e:
        print("Load error:", e)


# ==================================================
# ROLES
# ==================================================

def get_role(uid):
    if is_owner(uid):
        return "Владелец"

    if is_chief(uid):
        return "Главный создатель"

    if is_tech(uid):
        return "Техотдел"

    if uid in admins:
        return "Администратор"

    return "Игрок"


def staff_text():
    groups = [
        ("👑 ВЛАДЕЛЕЦ", {OWNER_ID}),
        ("👑 ГЛАВНЫЕ СОЗДАТЕЛИ", chiefs),
        ("🖥 ТЕХОТДЕЛ", techs - {OWNER_ID}),
        ("🛡 АДМИНИСТРАТОРЫ", admins)
    ]

    chunks = []

    for title, ids in groups:
        if ids:
            chunks.append(
                title + "\n" +
                "\n".join(
                    "• " + safe(display(uid)) +
                    " — <code>" + str(uid) + "</code>"
                    for uid in sorted(ids)
                )
            )

    return "\n\n".join(chunks) or "Состав пуст."


def staff_ping(text):
    try:
        bot.send_message(
            ADMIN_CHAT_ID,
            "🔔 <b>УВЕДОМЛЕНИЕ СТАФФУ</b>\n" + text,
            parse_mode="HTML",
            message_thread_id=COMPLAINTS_TOPIC_ID
        )

    except Exception as e:
        print("Staff notification failed:", e)


# ==================================================
# KEYBOARDS
# ==================================================

def player_kb():
    k = types.InlineKeyboardMarkup(row_width=2)

    k.add(
        types.InlineKeyboardButton(
            "📝 Жалоба",
            callback_data="p_complaint"
        ),
        types.InlineKeyboardButton(
            "❓ Вопрос",
            callback_data="p_question"
        )
    )

    k.add(
        types.InlineKeyboardButton(
            "💡 Идея",
            callback_data="p_idea"
        ),
        types.InlineKeyboardButton(
            "👥 Стафф",
            callback_data="p_staff"
        )
    )

    k.add(
        types.InlineKeyboardButton(
            "📜 Правила",
            callback_data="p_rules"
        ),
        types.InlineKeyboardButton(
            "⚖️ Апелляция",
            callback_data="p_appeal"
        )
    )

    k.add(
        types.InlineKeyboardButton(
            "📚 Команды",
            callback_data="p_commands"
        )
    )

    return k


def admin_kb(uid):
    k = types.InlineKeyboardMarkup(row_width=2)

    k.add(
        types.InlineKeyboardButton(
            "👥 Персонал",
            callback_data="a_staff"
        ),
        types.InlineKeyboardButton(
            "📨 Обращения и логи",
            callback_data="a_logs"
        )
    )

    k.add(
        types.InlineKeyboardButton(
            "🔇 Ограничения",
            callback_data="a_restrictions"
        ),
        types.InlineKeyboardButton(
            "🛠 Настройки",
            callback_data="a_settings"
        )
    )

    k.add(
        types.InlineKeyboardButton(
            "📊 Статус сервера",
            callback_data="a_status"
        ),
        types.InlineKeyboardButton(
            "📜 Правила игроков",
            callback_data="a_rules"
        )
    )

    k.add(
        types.InlineKeyboardButton(
            "🛡 Правила админов",
            callback_data="a_adminrules"
        ),
        types.InlineKeyboardButton(
            "📒 Заметки",
            callback_data="a_notes_help"
        )
    )

    k.add(
        types.InlineKeyboardButton(
            "📚 Команды",
            callback_data="a_commands"
        )
    )

    return k


def staff_kb():
    k = types.InlineKeyboardMarkup(row_width=2)

    k.add(
        types.InlineKeyboardButton(
            "➕ Админ",
            callback_data="role_add_admin"
        ),
        types.InlineKeyboardButton(
            "➖ Админ",
            callback_data="role_del_admin"
        )
    )

    k.add(
        types.InlineKeyboardButton(
            "➕ Главный создатель",
            callback_data="role_add_chief"
        ),
        types.InlineKeyboardButton(
            "➖ Главный создатель",
            callback_data="role_del_chief"
        )
    )

    k.add(
        types.InlineKeyboardButton(
            "➕ Техотдел",
            callback_data="role_add_tech"
        ),
        types.InlineKeyboardButton(
            "➖ Техотдел",
            callback_data="role_del_tech"
        )
    )

    k.add(
        types.InlineKeyboardButton(
            "📋 Список",
            callback_data="staff_show"
        ),
        types.InlineKeyboardButton(
            "⬅️ Назад",
            callback_data="home"
        )
    )

    return k


def settings_kb():
    k = types.InlineKeyboardMarkup()

    k.add(
        types.InlineKeyboardButton(
            "🛠 Техобслуживание: " +
            ("ВКЛ" if maintenance else "ВЫКЛ"),
            callback_data="toggle_maintenance"
        )
    )

    k.add(
        types.InlineKeyboardButton(
            "💤 Сон: " +
            ("ВКЛ" if sleeping else "ВЫКЛ"),
            callback_data="toggle_sleep"
        )
    )

    k.add(
        types.InlineKeyboardButton(
            "⚖️ Модерация: " +
            ("ВКЛ" if moderation else "ВЫКЛ"),
            callback_data="toggle_mod"
        )
    )

    k.add(
        types.InlineKeyboardButton(
            "⬅️ Назад",
            callback_data="home"
        )
    )

    return k


# ==================================================
# MENUS
# ==================================================

def show_home(uid):
    if full_access(uid):

        role = get_role(uid)

        if is_owner(uid):
            icon = "👑"
        elif uid in admins or uid in chiefs:
            icon = "🛡️"
        else:
            icon = "🖥️"

        text = (
            "⚙️ <b>ЦЕНТР УПРАВЛЕНИЯ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"👤 {safe(display(uid))} | "
            f"{icon} <b>{role}</b>\n"
            f"🕒 {now()}\n"
            f"📊 Статус: {safe(server_status or 'Не установлен')}\n"
            "🟢 Бот: работает штатно\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Выберите раздел:"
        )

        bot.send_message(
            uid,
            text,
            parse_mode="HTML",
            reply_markup=admin_kb(uid)
        )

    else:
        text = (
            "✨ <b>ПРИЁМНАЯ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Здесь можно отправить жалобу, идею, "
            "вопрос или апелляцию.\n"
            "Выберите действие:"
        )

        bot.send_message(
            uid,
            text,
            parse_mode="HTML",
            reply_markup=player_kb()
        )


# ==================================================
# TARGETS / DURATIONS
# ==================================================

def parse_duration(text):
    pattern = (
        r"^\s*(\d+)\s*"
        r"(мин(?:ут(?:а|ы|ов)?)?|м|"
        r"час(?:а|ов)?|ч|"
        r"д(?:ень|ня|ней|ням)?|"
        r"нед(?:еля|ели|ель|елью)?|"
        r"месяц(?:а|ев)?|мес|"
        r"год(?:а|ов)?|г)\b"
    )

    m = re.match(pattern, text, re.I)

    if not m:
        return None, text.strip()

    n = int(m.group(1))
    u = m.group(2).lower()

    if u.startswith("мин") or u == "м":
        scale = 60
    elif u.startswith("час") or u == "ч":
        scale = 3600
    elif u.startswith("д"):
        scale = 86400
    elif u.startswith("нед"):
        scale = 604800
    elif u.startswith("месяц") or u == "мес":
        scale = 2592000
    else:
        scale = 31536000

    return max(60, n * scale), text[m.end():].strip()


def lookup_target(message, tokens):
    if message.reply_to_message:
        u = message.reply_to_message.from_user

        if u:
            return u.id, u

    if not tokens:
        return None, None

    val = tokens[0].lstrip("@")

    if val.isdigit():
        return int(val), None

    for uid, d in users.items():
        username = d.get("username") or ""

        if username.lower() == val.lower():
            return int(uid), None

    return None, None


def resolve_target(message, tokens):
    uid, u = lookup_target(message, tokens)

    if uid is None:
        return None, None

    if u:
        register(u)

    return uid, u


def log_mod(action, target, reason, actor, chat):
    add_log(
        "moderation",
        f"{action}: {display(target)} "
        f"(<code>{target}</code>) — {reason}",
        actor
    )

    staff_ping(
        f"⚖️ {safe(action)}\n"
        f"👤 Цель: <code>{target}</code> "
        f"({safe(display(target))})\n"
        f"🛡️ Кто: {safe(display(actor))}\n"
        f"📄 Причина: {safe(reason)}"
    )


def duration_text(seconds):
    units = [
        (31536000, "год", "года", "лет"),
        (2592000, "месяц", "месяца", "месяцев"),
        (604800, "неделя", "недели", "недель"),
        (86400, "день", "дня", "дней"),
        (3600, "час", "часа", "часов"),
        (60, "минута", "минуты", "минут")
    ]

    for scale, one, few, many in units:
        if seconds >= scale:
            n = seconds // scale
            mod100 = n % 100
            mod10 = n % 10

            if 11 <= mod100 <= 14:
                word = many
            elif mod10 == 1:
                word = one
            elif 2 <= mod10 <= 4:
                word = few
            else:
                word = many

            return f"{n} {word}"

    return "меньше минуты"


# ==================================================
# MODERATION COMMANDS
# ==================================================

@bot.message_handler(
    func=lambda m:
        m.chat.type in ("group", "supergroup")
        and m.text
        and re.match(
            r"^(ban|mute|kick|unban|unmute|warn|unwarn|warns)\b",
            m.text.strip(),
            re.I
        )
)
def moderation_commands(m):
    if not can_mod(m.from_user.id):
        return

    if test_chats and m.chat.id in test_chats:
        return

    register(m.from_user)

    parts = m.text.strip().split(maxsplit=1)
    cmd = parts[0].lower()
    rest = parts[1] if len(parts) > 1 else ""
    tokens = rest.split()

    if cmd == "warns" and not m.reply_to_message and not tokens:
        target = m.from_user.id
    else:
        target, _ = resolve_target(m, tokens)

    # ----------------------------------------------
    # WARNS LIST
    # ----------------------------------------------

    if cmd == "warns":
        if target is None:
            target = m.from_user.id

        active = [
            w for w in warns.get(str(target), [])
            if int(w.get("until", 0)) > time.time()
        ]

        warns[str(target)] = active

        text = (
            f"⚠️ <b>ВАРНЫ</b>\n"
            f"👤 {safe(display(target))}\n"
            f"Количество: {len(active)}\n"
        )

        if active:
            text += "\n".join(
                f"• {safe(w.get('reason', 'Без причины'))}"
                f" — до {safe(w.get('until_text', ''))}"
                for w in active
            )
        else:
            text += "Варнов нет."

        bot.reply_to(m, text, parse_mode="HTML")
        save_data()
        return

    # ----------------------------------------------
    # REMOVE PUNISHMENT
    # ----------------------------------------------

    if cmd in ("unban", "unmute", "unwarn"):

        if target is None:
            return bot.reply_to(
                m,
                "Укажите @username/ID или ответьте на сообщение."
            )

        if protected(target) and not is_owner(m.from_user.id):
            return bot.reply_to(
                m,
                "⛔ Нельзя применять действие к администрации."
            )

        try:
            if cmd == "unban":
                bot.unban_chat_member(
                    m.chat.id,
                    target,
                    only_if_banned=True
                )
                msg = "✅ Разбан выполнен."

            elif cmd == "unmute":
                bot.restrict_chat_member(
                    m.chat.id,
                    target,
                    permissions=types.ChatPermissions(
                        can_send_messages=True,
                        can_send_audios=True,
                        can_send_documents=True,
                        can_send_photos=True,
                        can_send_videos=True,
                        can_send_video_notes=True,
                        can_send_voice_notes=True,
                        can_send_polls=True,
                        can_send_other_messages=True,
                        can_add_web_page_previews=True
                    )
                )

                restrictions.pop(str(target), None)
                msg = "✅ Мут снят."

            else:
                warns.pop(str(target), None)
                msg = "✅ Варны сняты."

            save_data()

            log_mod(
                cmd,
                target,
                "Снятие наказания",
                m.from_user.id,
                m.chat.id
            )

            bot.reply_to(m, msg)

        except Exception as e:
            bot.reply_to(
                m,
                "❌ Ошибка: " + safe(str(e)[:200]),
                parse_mode="HTML"
            )

        return

    # ----------------------------------------------
    # KICK
    # ----------------------------------------------

    if cmd == "kick":

        if target is None:
            return bot.reply_to(
                m,
                "Формат: <code>kick @user причина</code> "
                "или ответом.",
                parse_mode="HTML"
            )

        if protected(target) and not is_owner(m.from_user.id):
            return bot.reply_to(m, "⛔ Нельзя кикать администрацию.")

        reason = " ".join(tokens[1:]) if not m.reply_to_message else rest
        reason = reason or "Без причины"

        try:
            bot.ban_chat_member(m.chat.id, target)
            bot.unban_chat_member(m.chat.id, target)

            bot.reply_to(
                m,
                f"👢 Пользователь исключён.\n"
                f"Причина: {safe(reason)}",
                parse_mode="HTML"
            )

            log_mod("KICK", target, reason, m.from_user.id, m.chat.id)

        except Exception as e:
            bot.reply_to(
                m,
                "❌ " + safe(str(e)[:200]),
                parse_mode="HTML"
            )

        return

    # ----------------------------------------------
    # BAN / MUTE
    # ----------------------------------------------

    if cmd in ("ban", "mute"):

        if target is None:
            return bot.reply_to(
                m,
                f"Формат: <code>{cmd} @user 1 день причина</code>\n"
                f"Или ответом: <code>{cmd} 1 день причина</code>",
                parse_mode="HTML"
            )

        if protected(target) and not is_owner(m.from_user.id):
            return bot.reply_to(m, "⛔ Нельзя наказать администрацию.")

        remaining = rest

        if not m.reply_to_message and tokens:
            remaining = " ".join(tokens[1:])

        duration, reason = parse_duration(remaining)
        reason = reason or "Без причины"

        try:
            if cmd == "ban":
                bot.ban_chat_member(
                    m.chat.id,
                    target,
                    until_date=int(time.time() + duration)
                    if duration else 0
                )

                reply = "🔨 <b>Пользователь забанен</b>"

            else:
                if not duration:
                    return bot.reply_to(
                        m,
                        "Укажите длительность мута: "
                        "<code>mute @user 2 часа причина</code>",
                        parse_mode="HTML"
                    )

                until = int(time.time() + duration)

                bot.restrict_chat_member(
                    m.chat.id,
                    target,
                    until_date=until,
                    permissions=types.ChatPermissions(
                        can_send_messages=False,
                        can_send_audios=False,
                        can_send_documents=False,
                        can_send_photos=False,
                        can_send_videos=False,
                        can_send_video_notes=False,
                        can_send_voice_notes=False,
                        can_send_polls=False,
                        can_send_other_messages=False,
                        can_add_web_page_previews=False
                    )
                )

                restrictions[str(target)] = {
                    "until": until,
                    "reason": reason,
                    "actor": m.from_user.id,
                    "kind": "mute"
                }

                reply = "🔇 <b>Пользователь замучен</b>"

            bot.reply_to(
                m,
                reply +
                f"\n👤 {safe(display(target))}" +
                f"\n⏳ Срок: " +
                (duration_text(duration) if duration else "Навсегда") +
                f"\n📄 Причина: {safe(reason)}",
                parse_mode="HTML"
            )

            log_mod(cmd.upper(), target, reason, m.from_user.id, m.chat.id)
            save_data()

        except Exception as e:
            bot.reply_to(
                m,
                "❌ Ошибка: " + safe(str(e)[:200]),
                parse_mode="HTML"
            )

        return

    # ----------------------------------------------
    # WARN
    # ----------------------------------------------

    if cmd == "warn":

        if target is None:
            return bot.reply_to(
                m,
                "Формат: <code>warn @user причина</code>\n"
                "Или ответом: <code>warn причина</code>",
                parse_mode="HTML"
            )

        if protected(target) and not is_owner(m.from_user.id):
            return bot.reply_to(m, "⛔ Нельзя выдавать варн администрации.")

        reason = " ".join(tokens[1:]) if not m.reply_to_message else rest
        reason = reason or "Без причины"

        until = int(time.time() + 30 * 86400)

        warns.setdefault(str(target), []).append({
            "reason": reason,
            "actor": m.from_user.id,
            "time": now(),
            "until": until,
            "until_text": datetime.fromtimestamp(
                until, TZ
            ).strftime("%d.%m.%Y")
        })

        save_data()

        bot.reply_to(
            m,
            f"⚠️ <b>ВАРН ВЫДАН</b>\n"
            f"👤 {safe(display(target))}\n"
            f"🛡️ {safe(display(m.from_user.id))}\n"
            f"📄 {safe(reason)}\n"
            f"📆 30 дней",
            parse_mode="HTML"
        )

        log_mod("WARN", target, reason, m.from_user.id, m.chat.id)


# ==================================================
# NOTES
# ==================================================

@bot.message_handler(
    func=lambda m:
        m.chat.type in ("group", "supergroup")
        and m.text
        and m.text.lower().startswith("заметка")
        and not m.text.lower().startswith("заметки")
)
def add_note(m):
    if not can_mod(m.from_user.id):
        return

    if not m.reply_to_message:
        return bot.reply_to(
            m,
            "Ответьте на сообщение пользователя: "
            "<code>заметка текст</code>",
            parse_mode="HTML"
        )

    target = m.reply_to_message.from_user

    if not target:
        return

    text = m.text.partition(" ")[2].strip()

    if not text:
        return bot.reply_to(m, "Добавьте текст заметки после команды.")

    note = {
        "id": int(time.time() * 1000),
        "text": text,
        "author": m.from_user.id,
        "date": now()
    }

    notes.setdefault(str(target.id), []).append(note)
    save_data()

    add_log(
        "note",
        f"Заметка для {target.id}: {text}",
        m.from_user.id
    )

    bot.reply_to(
        m,
        "📒 Внутренняя заметка сохранена (пользователь её не видит)."
    )


@bot.message_handler(
    func=lambda m:
        m.chat.type in ("group", "supergroup")
        and m.text
        and m.text.lower().strip() == "заметки"
)
def notes_list(m):
    if not can_mod(m.from_user.id):
        return

    if not m.reply_to_message:
        return bot.reply_to(
            m,
            "Ответьте на пользователя командой "
            "<code>заметки</code>.",
            parse_mode="HTML"
        )

    uid = m.reply_to_message.from_user.id
    arr = notes.get(str(uid), [])

    if not arr:
        return bot.reply_to(m, "Заметок нет.")

    send_notes(m.chat.id, uid, 0, m.message_thread_id)


def send_notes(chatid, uid, page, thread=None):
    arr = notes.get(str(uid), [])

    if not arr:
        return

    page = max(0, min(page, len(arr) - 1))
    n = arr[page]

    k = types.InlineKeyboardMarkup(row_width=2)

    if len(arr) > 1:
        if page > 0:
            k.add(
                types.InlineKeyboardButton(
                    "⬅️",
                    callback_data=f"n_page_{uid}_{page-1}"
                )
            )

        if page < len(arr) - 1:
            k.add(
                types.InlineKeyboardButton(
                    "➡️",
                    callback_data=f"n_page_{uid}_{page+1}"
                )
            )

    k.add(
        types.InlineKeyboardButton(
            "🗑 Удалить заметку",
            callback_data=f"n_del_{uid}_{n['id']}"
        )
    )

    bot.send_message(
        chatid,
        f"📒 <b>ЗАМЕТКА {page+1}/{len(arr)}</b>\n"
        f"👤 Пользователь: {safe(display(uid))} "
        f"(<code>{uid}</code>)\n"
        f"✍️ Автор: {safe(display(n['author']))}\n"
        f"🕒 {safe(n['date'])}\n\n"
        f"{safe(n['text'])}",
        parse_mode="HTML",
        reply_markup=k,
        message_thread_id=thread
    )


# ==================================================
# COMMAND LIST
# ==================================================

COMMANDS_TEXT = (
    "📚 <b>СПИСОК КОМАНД</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "<b>Модерация (в группе; ответом или @username):</b>\n\n"

    "<code>ban @user 1 день причина</code> — бан\n"
    "Ответом: <code>ban 1 день причина</code>\n"
    "Без срока — навсегда\n\n"

    "<code>unban @user</code> — снять бан\n"
    "<code>mute @user 2 часа причина</code> — мут\n"
    "Ответом: <code>mute 2 часа причина</code>\n"
    "<code>unmute @user</code> — снять мут\n\n"

    "<code>kick @user причина</code> — исключить\n"
    "<code>warn @user причина</code> — варн на 30 дней\n"
    "Ответом: <code>warn причина</code>\n"
    "<code>unwarn @user</code> — снять варны\n\n"

    "<code>warns</code> — свои варны\n"
    "Ответом/@username — варны пользователя\n\n"

    "<code>заметка текст</code> — внутренняя заметка (ответом)\n"
    "<code>заметки</code> — открыть заметки (ответом)\n\n"

    "<code>статус</code> — статус сервера\n"
    "<code>тест</code> / <code>-тест</code> — тестовый режим\n"
    "<code>/start</code> — открыть ЛС-панель\n"
    "<code>/commands</code> — список команд\n"
    "<code>/cancel</code> — отменить действие\n"

    "━━━━━━━━━━━━━━━━━━━━\n"
    "🎮 Игровые команды и экономика отключены."
)


# ==================================================
# START / HELP
# ==================================================

@bot.message_handler(commands=["start"])
def start(m):
    if m.chat.type != "private":
        return

    register(m.from_user)

    waiting_player.pop(m.from_user.id, None)
    waiting_admin.pop(m.from_user.id, None)

    show_home(m.from_user.id)


@bot.message_handler(commands=["commands", "help"])
def help_private(m):
    if m.chat.type == "private":
        bot.send_message(
            m.chat.id,
            COMMANDS_TEXT,
            parse_mode="HTML"
        )


@bot.message_handler(
    func=lambda m:
        m.chat.type in ("group", "supergroup")
        and m.text
        and m.text.lower().strip() in ("команды", "help", "помощь")
)
def help_group(m):
    bot.reply_to(
        m,
        COMMANDS_TEXT,
        parse_mode="HTML"
    )


@bot.message_handler(
    func=lambda m:
        m.chat.type in ("group", "supergroup")
        and m.text
        and m.text.lower().strip() == "статус"
)
def group_status(m):
    bot.reply_to(
        m,
        "📊 " + safe(server_status or "Статус не установлен") +
        "\n⚙️ " +
        ("Техобслуживание" if maintenance else "Работа") +
        " | " +
        ("Сон" if sleeping else "Активен")
    )


# ==================================================
# PRIVATE REQUESTS
# ==================================================

@bot.message_handler(
    chat_types=["private"],
    content_types=[
        "text", "photo", "video", "document",
        "audio", "voice", "sticker", "animation",
        "video_note", "contact", "location"
    ]
)
def private_inbox(m):
    uid = m.from_user.id
    register(m.from_user)

    if full_access(uid) and m.content_type == "text" and uid in waiting_admin:
        handle_admin_input(m)
        return

    if uid not in waiting_player:
        return

    category = waiting_player[uid]
    content = m.text or m.caption or "[Вложение]"

    # ----------------------------------------------
    # APPEAL: punishment
    # ----------------------------------------------

    if category == "appeal_type":
        waiting_player[uid] = "appeal_reason:" + content

        bot.send_message(
            uid,
            "✍️ Теперь напишите причину апелляции "
            "и почему наказание нужно пересмотреть."
        )

        return

    # ----------------------------------------------
    # APPEAL: reason
    # ----------------------------------------------

    if category.startswith("appeal_reason:"):
        punishment = category.split(":", 1)[1]

        appeal_id = str(int(time.time() * 1000))

        appeals[appeal_id] = {
            "user": uid,
            "text": "Наказание: " + punishment +
                    "\nПричина: " + content,
            "date": now(),
            "status": "pending"
        }

        k = types.InlineKeyboardMarkup()

        k.add(
            types.InlineKeyboardButton(
                "✅ Принять",
                callback_data=f"ap_ok_{appeal_id}"
            ),
            types.InlineKeyboardButton(
                "❌ Отклонить",
                callback_data=f"ap_no_{appeal_id}"
            )
        )

        try:
            bot.send_message(
                ADMIN_CHAT_ID,
                f"⚖️ <b>АПЕЛЛЯЦИЯ #{appeal_id}</b>\n"
                f"👤 {safe(display(uid))} "
                f"(<code>{uid}</code>)\n"
                f"🕒 {now()}\n\n"
                f"{safe(appeals[appeal_id]['text'])}",
                parse_mode="HTML",
                reply_markup=k,
                message_thread_id=COMPLAINTS_TOPIC_ID
            )

            bot.send_message(
                uid,
                "✅ Апелляция отправлена администрации."
            )

        except Exception as e:
            bot.send_message(
                uid,
                "⚠️ Не удалось отправить: " +
                safe(str(e)[:150])
            )

        waiting_player.pop(uid, None)
        save_data()

        staff_ping(
            f"Новая апелляция от {safe(display(uid))} "
            f"(<code>{uid}</code>)"
        )

        return

    # ----------------------------------------------
    # REQUEST RATE LIMIT
    # ----------------------------------------------

    if time.time() - last_submission.get(uid, 0) < 30:
        return bot.send_message(
            uid,
            "⏳ Подождите 30 секунд между обращениями."
        )

    last_submission[uid] = time.time()

    footer = (
        "━━━━━━━━━━━━\n"
        f"👤 {safe(display(uid))}\n"
        f"🆔 <code>{uid}</code>\n"
        f"🕒 {now()}"
    )

    try:
        if m.content_type == "text":
            bot.send_message(
                ADMIN_CHAT_ID,
                f"📨 <b>{safe(category)}</b>\n"
                f"{safe(content)}\n\n{footer}",
                parse_mode="HTML",
                message_thread_id=COMPLAINTS_TOPIC_ID
            )

        else:
            bot.forward_message(
                ADMIN_CHAT_ID,
                m.chat.id,
                m.message_id,
                message_thread_id=COMPLAINTS_TOPIC_ID
            )

            bot.send_message(
                ADMIN_CHAT_ID,
                f"📨 {safe(category)}\n{footer}",
                parse_mode="HTML",
                message_thread_id=COMPLAINTS_TOPIC_ID
            )

        bot.send_message(
            uid,
            "✅ Передано администрации.",
            reply_markup=player_kb()
        )

        staff_ping(
            f"Новое обращение: {safe(category)} "
            f"от {safe(display(uid))} (<code>{uid}</code>)"
        )

    except Exception as e:
        bot.send_message(
            uid,
            "❌ Не удалось передать: " +
            safe(str(e)[:180])
        )

    waiting_player.pop(uid, None)
    save_data()


# ==================================================
# ADMIN INPUT
# ==================================================

def handle_admin_input(m):
    uid = m.from_user.id
    task = waiting_admin.pop(uid, None)
    text = m.text.strip()

    global server_status
    global player_rules

    if task == "status":
        server_status = text

    elif task == "rules":
        player_rules = text

    elif task and task.startswith("role_"):
        action, role = task[5:].split("_", 1)

        target = int(text) if text.isdigit() else None

        if target is None:
            uname = text.lstrip("@").lower()

            target = next(
                (
                    int(x)
                    for x, d in users.items()
                    if (d.get("username") or "").lower() == uname
                ),
                None
            )

        if target is None:
            return bot.send_message(
                uid,
                "Не найден ID. Пользователь должен хотя бы "
                "раз написать боту/в чате."
            )

        bucket = {
            "admin": admins,
            "chief": chiefs,
            "tech": techs
        }[role]

        if target == OWNER_ID and role != "tech":
            return bot.send_message(
                uid,
                "⛔ Владельцу нельзя менять эту роль."
            )

        forced = (
            FORCED_CHIEFS if role == "chief"
            else FORCED_ADMINS if role == "admin"
            else FORCED_TECHS
        )

        if action == "del" and target in forced:
            return bot.send_message(
                uid,
                "⛔ Эта роль закреплена в конфигурации."
            )

        if action == "add":
            bucket.add(target)
        else:
            bucket.discard(target)

        save_data()

        staff_ping(
            f"Изменение состава: {role} {action} — "
            f"<code>{target}</code>, инициатор {safe(display(uid))}"
        )

        bot.send_message(uid, "✅ Роль обновлена.")

    elif task == "note_search":
        target = int(text) if text.isdigit() else None

        if target:
            send_notes(uid, target, 0)
        else:
            bot.send_message(uid, "Введите числовой ID.")

    else:
        bot.send_message(uid, "Действие отменено или не распознано.")

    save_data()
    show_home(uid)


# ==================================================
# ADMIN REPLIES
# ==================================================

@bot.message_handler(
    func=lambda m: m.chat.id == ADMIN_CHAT_ID,
    content_types=[
        "text", "photo", "video", "document",
        "audio", "voice", "sticker", "animation"
    ]
)
def admin_reply(m):
    if not full_access(m.from_user.id):
        return

    if not m.reply_to_message:
        return

    source = (
        m.reply_to_message.text
        or m.reply_to_message.caption
        or ""
    )

    match = re.search(r"🆔\s*(\d+)", source)

    if not match:
        return

    target = int(match.group(1))

    try:
        bot.copy_message(
            target,
            m.chat.id,
            m.message_id
        )

        bot.reply_to(m, "✉️ Ответ доставлен в ЛС.")

    except Exception as e:
        bot.reply_to(
            m,
            "❌ Не доставлено: " +
            safe(str(e)[:180])
        )


# ==================================================
# CALLBACKS
# ==================================================

@bot.callback_query_handler(func=lambda c: True)
def callbacks(c):
    global maintenance
    global sleeping
    global moderation

    uid = c.from_user.id
    data = c.data

    register(c.from_user)

    try:
        bot.answer_callback_query(c.id)
    except:
        pass

    # ----------------------------------------------
    # APPEALS
    # ----------------------------------------------

    if data.startswith("ap_"):
        if not full_access(uid):
            return

        _, decision, aid = data.split("_", 2)

        a = appeals.get(aid)

        if not a or a.get("status") != "pending":
            return bot.answer_callback_query(
                c.id,
                "Уже обработано",
                show_alert=True
            )

        a["status"] = (
            "accepted" if decision == "ok" else "rejected"
        )

        a["moderator"] = uid
        a["processed"] = now()

        save_data()

        try:
            bot.send_message(
                a["user"],
                "⚖️ Апелляция " +
                ("принята" if decision == "ok" else "отклонена") +
                "."
            )
        except:
            pass

        try:
            bot.edit_message_reply_markup(
                c.message.chat.id,
                c.message.message_id,
                reply_markup=None
            )
        except:
            pass

        add_log("appeal", f"{aid} {a['status']}", uid)
        return

    # ----------------------------------------------
    # NOTES PAGINATION
    # ----------------------------------------------

    if data.startswith("n_page_"):
        if not can_mod(uid):
            return

        _, _, target, page = data.split("_")

        send_notes(
            c.message.chat.id,
            int(target),
            int(page),
            c.message.message_thread_id
        )

        return

    # ----------------------------------------------
    # DELETE NOTE
    # ----------------------------------------------

    if data.startswith("n_del_"):
        if not can_mod(uid):
            return

        _, _, target, nid = data.split("_", 3)

        target = int(target)
        arr = notes.get(str(target), [])

        arr[:] = [
            n for n in arr
            if str(n["id"]) != nid
        ]

        if not arr:
            notes.pop(str(target), None)

        save_data()

        bot.send_message(
            c.message.chat.id,
            "🗑 Заметка удалена."
        )

        return

    # ----------------------------------------------
    # PLAYER MENU
    # ----------------------------------------------

    if data.startswith("p_"):

        if full_access(uid) and data not in (
            "p_staff",
            "p_commands"
        ):
            return bot.answer_callback_query(
                c.id,
                "Игрокам недоступно",
                show_alert=True
            )

        if data == "p_staff":
            bot.send_message(
                uid,
                staff_text(),
                parse_mode="HTML"
            )
            return

        if data == "p_commands":
            bot.send_message(
                uid,
                COMMANDS_TEXT,
                parse_mode="HTML"
            )
            return

        if data == "p_rules":
            bot.send_message(
                uid,
                player_rules or DEFAULT_RULES,
                parse_mode="HTML"
            )
            return

        if data == "p_appeal":
            waiting_player[uid] = "appeal_type"

            bot.send_message(
                uid,
                "⚖️ Укажите вид наказания, на которое "
                "подаёте апелляцию (бан, мут, варн или другое)."
            )

            return

        categories = {
            "p_complaint": "ЖАЛОБА",
            "p_question": "ВОПРОС",
            "p_idea": "ИДЕЯ"
        }

        waiting_player[uid] = categories.get(
            data,
            "ОБРАЩЕНИЕ"
        )

        bot.send_message(uid, "✍️ Напишите текст обращения.")
        return

    # ----------------------------------------------
    # ADMIN PANEL
    # ----------------------------------------------

    if not full_access(uid):
        return bot.answer_callback_query(
            c.id,
            "Недостаточно прав",
            show_alert=True
        )

    if data == "home":
        show_home(uid)

    elif data == "a_staff":
        if not can_staff(uid):
            return

        bot.send_message(
            uid,
            "👥 <b>Управление персоналом</b>",
            parse_mode="HTML",
            reply_markup=staff_kb()
        )

    elif data == "staff_show":
        bot.send_message(
            uid,
            staff_text(),
            parse_mode="HTML"
        )

    elif data.startswith("role_"):
        if not can_staff(uid):
            return

        waiting_admin[uid] = data

        bot.send_message(
            uid,
            "Отправьте @username или числовой ID.\n"
            "Пользователь должен быть известен боту."
        )

    elif data == "a_logs":
        text = (
            "📋 <b>ПОСЛЕДНИЕ ДЕЙСТВИЯ</b>\n\n" +
            (
                "\n".join(
                    f"{x.get('time')} | "
                    f"{x.get('category')} | "
                    f"{x.get('text')}"
                    for x in action_logs[-30:]
                )
                or "Лог пуст."
            )
        )

        bot.send_message(
            uid,
            text,
            parse_mode="HTML",
            reply_markup=admin_kb(uid)
        )

    elif data == "a_restrictions":
        bot.send_message(
            uid,
            "🔇 <b>ОГРАНИЧЕНИЯ</b>\n\n" +
            (
                "\n".join(
                    f"{key}: {value}"
                    for key, value in restrictions.items()
                )
                or "Нет активных записей."
            ),
            parse_mode="HTML"
        )

    elif data == "a_settings":
        bot.send_message(
            uid,
            "🛠 <b>НАСТРОЙКИ</b>",
            parse_mode="HTML",
            reply_markup=settings_kb()
        )

    elif data == "toggle_maintenance" and (
        is_owner(uid) or is_chief(uid) or is_tech(uid)
    ):
        maintenance = not maintenance
        save_data()

        bot.send_message(
            uid,
            "Техобслуживание " +
            ("включено" if maintenance else "выключено"),
            reply_markup=settings_kb()
        )

    elif data == "toggle_sleep" and (
        is_owner(uid) or is_chief(uid) or is_tech(uid)
    ):
        sleeping = not sleeping
        save_data()

        bot.send_message(
            uid,
            "Спящий режим " +
            ("включён" if sleeping else "выключен"),
            reply_markup=settings_kb()
        )

    elif data == "toggle_mod" and (
        is_owner(uid) or is_chief(uid) or is_tech(uid)
    ):
        moderation = not moderation
        save_data()

        bot.send_message(
            uid,
            "Модерация " +
            ("включена" if moderation else "выключена"),
            reply_markup=settings_kb()
        )

    elif data == "a_status":
        waiting_admin[uid] = "status"
        bot.send_message(uid, "Введите новый статус.")

    elif data == "a_rules":
        waiting_admin[uid] = "rules"

        bot.send_message(
            uid,
            "Введите новые правила игроков "
            "(или /cancel для отмены)."
        )

    elif data == "a_notes_help":
        bot.send_message(
            uid,
            "В группе:\n"
            "Ответ на сообщение + <code>заметка текст</code>\n\n"
            "Ответ + <code>заметки</code> — список.\n"
            "Удаление через кнопки.",
            parse_mode="HTML"
        )

    elif data == "a_commands":
        bot.send_message(
            uid,
            COMMANDS_TEXT,
            parse_mode="HTML"
        )

    elif data == "a_adminrules":
        bot.send_message(
            uid,
            ADMIN_RULES,
            parse_mode="HTML"
        )


# ==================================================
# CANCEL
# ==================================================

@bot.message_handler(commands=["cancel"])
def cancel(m):
    waiting_admin.pop(m.from_user.id, None)
    waiting_player.pop(m.from_user.id, None)

    bot.reply_to(m, "Отменено.")


# ==================================================
# TEST MODE
# ==================================================

@bot.message_handler(
    func=lambda m:
        m.chat.type in ("group", "supergroup")
        and m.text
        and m.text.lower().strip() in ("тест", "-тест")
)
def test_mode_cmd(m):
    if not (
        is_owner(m.from_user.id)
        or is_tech(m.from_user.id)
    ):
        return

    if m.text.strip() == "тест":
        test_chats.add(m.chat.id)

        bot.reply_to(
            m,
            "🧪 Тестовый режим включён."
        )

    else:
        test_chats.discard(m.chat.id)

        bot.reply_to(
            m,
            "Тестовый режим выключен."
        )

    save_data()


# ==================================================
# WEB SERVER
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
# MAIN
# ==================================================

def main():
    load_data()

    logging.getLogger("werkzeug").setLevel(logging.ERROR)

    Thread(
        target=run_web,
        daemon=True
    ).start()

    print(
        "Bot started; game/economy features disabled; "
        "data loaded."
    )

    bot.infinity_polling(
        timeout=20,
        long_polling_timeout=10,
        skip_pending=True
    )


if __name__ == "__main__":
    main()
