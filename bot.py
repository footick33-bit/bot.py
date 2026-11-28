import os
import re
import json
import html
import time
import logging
from datetime import datetime, timedelta
from threading import Thread, RLock
from zoneinfo import ZoneInfo

import telebot
from telebot import types
from flask import Flask

# ============================================================
# CONFIG
# ============================================================

TOKEN = os.getenv("BOT_TOKEN")
if not TOKEN:
    raise RuntimeError("BOT_TOKEN не задан")

OWNER_ID = 5267430956
ADMIN_CHAT_ID = -1004362249784
TOPIC_ID = 936

DATA_FILE = os.getenv("BOT_DATA_FILE", "bot_data.json")
TZ = ZoneInfo("Europe/Moscow")

FORCED_CHIEFS = {6082286875}
FORCED_ADMINS = {2053473368}
FORCED_TECHS = {8309209470}

FORCED_NAMES = {
    6082286875: "@Staucori",
    2053473368: "@LoveHelsinki",
    8309209470: "@CMEPTb_OT_ALKO",
}

bot = telebot.TeleBot(TOKEN)
app = Flask(__name__)
lock = RLock()

# ============================================================
# DATA
# ============================================================

admins = set(FORCED_ADMINS)
chiefs = set(FORCED_CHIEFS)
techs = set(FORCED_TECHS)
techs.add(OWNER_ID)

users = {}
warns = {}
notes = {}
logs = []
requests = {}
appeals = {}
settings = {
    "maintenance": False,
    "sleep": False,
    "moderation": True,
    "test_chats": [],
}

# ============================================================
# SAVE / LOAD
# ============================================================

def save():
    with lock:
        data = {
            "admins": list(admins),
            "chiefs": list(chiefs),
            "techs": list(techs),
            "users": users,
            "warns": warns,
            "notes": notes,
            "logs": logs[-500:],
            "requests": requests,
            "appeals": appeals,
            "settings": settings,
        }

        temp = DATA_FILE + ".tmp"

        try:
            with open(temp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)

            os.replace(temp, DATA_FILE)

        except Exception as e:
            logging.exception("Ошибка сохранения: %s", e)


def load():
    global admins, chiefs, techs
    if not os.path.exists(DATA_FILE):
        save()
        return

    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)

        admins = set(d.get("admins", [])) | FORCED_ADMINS
        chiefs = set(d.get("chiefs", [])) | FORCED_CHIEFS
        techs = set(d.get("techs", [])) | FORCED_TECHS | {OWNER_ID}

        users.update(d.get("users", {}))
        warns.update(d.get("warns", {}))
        notes.update(d.get("notes", {}))
        logs.extend(d.get("logs", []))
        requests.update(d.get("requests", {}))
        appeals.update(d.get("appeals", {}))
        settings.update(d.get("settings", {}))

    except Exception:
        logging.exception("Ошибка загрузки данных")


load()

# ============================================================
# USERS / ROLES
# ============================================================

def register_user(u):
    if not u:
        return

    uid = str(u.id)

    users.setdefault(uid, {})
    users[uid]["id"] = u.id
    users[uid]["username"] = u.username
    users[uid]["first_name"] = u.first_name or "Игрок"

    save()


def user_name(uid):
    uid = int(uid)
    if uid in FORCED_NAMES:
        return FORCED_NAMES[uid]

    u = users.get(str(uid), {})
    if u.get("username"):
        return "@" + u["username"]

    return u.get("first_name", str(uid))


def is_owner(uid):
    return int(uid) == OWNER_ID


def is_chief(uid):
    return int(uid) in chiefs or is_owner(uid)


def is_admin(uid):
    return int(uid) in admins or is_chief(uid)


def is_tech(uid):
    return int(uid) in techs or is_owner(uid)


def is_staff(uid):
    return is_admin(uid) or is_tech(uid)


def can_moderate(uid):
    return is_admin(uid)


def protected(uid):
    return is_staff(uid)


def role(uid):
    if is_owner(uid):
        return "👑 Владелец"
    if int(uid) in chiefs:
        return "👑 Главный создатель"
    if int(uid) in techs:
        return "🖥 Техотдел"
    if int(uid) in admins:
        return "🛡 Администратор"
    return "Игрок"


def log_action(actor, action, target=None, reason=""):
    entry = {
        "date": datetime.now(TZ).strftime("%d.%m.%Y %H:%M"),
        "actor": int(actor),
        "action": action,
        "target": target,
        "reason": reason,
    }

    logs.append(entry)
    del logs[:-500]
    save()


def send_admin(text, markup=None):
    try:
        bot.send_message(
            ADMIN_CHAT_ID,
            text,
            message_thread_id=TOPIC_ID,
            parse_mode="HTML",
            reply_markup=markup
        )
    except Exception:
        logging.exception("Ошибка отправки в админ-чат")


def deny(message):
    bot.reply_to(message, "⛔ Недостаточно прав.")


# ============================================================
# DURATION
# ============================================================

DURATION_UNITS = {
    "сек": 1,
    "секунда": 1,
    "секунды": 1,
    "секунд": 1,

    "мин": 60,
    "минута": 60,
    "минуты": 60,
    "минут": 60,

    "час": 3600,
    "часа": 3600,
    "часов": 3600,

    "день": 86400,
    "дня": 86400,
    "дней": 86400,

    "неделя": 604800,
    "недели": 604800,
    "недель": 604800,

    "месяц": 2592000,
    "месяца": 2592000,
    "месяцев": 2592000,

    "год": 31536000,
    "года": 31536000,
    "лет": 31536000,
}


def parse_duration(text):
    text = text.lower().strip()

    match = re.match(
        r"^(\d+)\s*([а-яё]+)",
        text
    )

    if not match:
        return None, text

    amount = int(match.group(1))
    unit = match.group(2)

    if unit not in DURATION_UNITS:
        return None, text

    seconds = amount * DURATION_UNITS[unit]
    remaining = text[match.end():].strip()

    return seconds, remaining


def format_duration(seconds):
    if seconds >= 31536000:
        n = seconds // 31536000
        return f"{n} г."

    if seconds >= 2592000:
        n = seconds // 2592000
        return f"{n} мес."

    if seconds >= 604800:
        n = seconds // 604800
        return f"{n} нед."

    if seconds >= 86400:
        n = seconds // 86400
        return f"{n} дн."

    if seconds >= 3600:
        n = seconds // 3600
        return f"{n} ч."

    if seconds >= 60:
        n = seconds // 60
        return f"{n} мин."

    return f"{seconds} сек."


# ============================================================
# TARGET PARSING
# ============================================================

def get_target(message, parts):
    # Reply target
    if message.reply_to_message:
        u = message.reply_to_message.from_user
        register_user(u)
        return u.id, parts

    # Mention target
    for entity in message.entities or []:
        if entity.type == "text_mention":
            u = entity.user
            register_user(u)
            return u.id, parts

    # @username
    for part in parts:
        if part.startswith("@"):
            username = part[1:].lower()

            for uid, data in users.items():
                if data.get("username", "").lower() == username:
                    return int(uid), parts

            return None, parts

    return None, parts


def strip_target(parts):
    return [
        p for p in parts
        if not p.startswith("@")
    ]


def get_reason(text):
    return text.strip() or "Причина не указана"


# ============================================================
# WARN SYSTEM
# ============================================================

def add_warn(uid, actor, reason):
    uid = str(uid)

    warns.setdefault(uid, [])

    warns[uid].append({
        "date": datetime.now(TZ).strftime("%d.%m.%Y %H:%M"),
        "actor": int(actor),
        "reason": reason,
    })

    save()


def remove_warn(uid):
    uid = str(uid)

    if warns.get(uid):
        warns[uid].pop()
        save()
        return True

    return False


def show_warns(uid):
    entries = warns.get(str(uid), [])

    if not entries:
        return f"⚠️ У {html.escape(user_name(uid))} нет варнов."

    text = f"⚠️ <b>Варны: {html.escape(user_name(uid))}</b>\n\n"

    for i, w in enumerate(entries, 1):
        text += (
            f"<b>{i}.</b> {html.escape(w['date'])}\n"
            f"Причина: {html.escape(w['reason'])}\n"
            f"Выдал: {html.escape(user_name(w['actor']))}\n\n"
        )

    return text


# ============================================================
# MODERATION
# ============================================================

def moderation_check(message):
    if not settings.get("moderation", True):
        return False

    if settings.get("maintenance"):
        return False

    if message.chat.id in settings.get("test_chats", []):
        return False

    return can_moderate(message.from_user.id)


def moderation_error(message, error):
    bot.reply_to(
        message,
        "❌ Ошибка Telegram:\n"
        + html.escape(str(error)[:300])
    )


def parse_command(message):
    text = message.text.strip()
    parts = text.split()

    if not parts:
        return "", []

    command = parts[0].lower()
    return command, parts[1:]


def command_reason(parts):
    return get_reason(" ".join(parts))


# ============================================================
# BAN
# ============================================================

@bot.message_handler(
    func=lambda m: m.chat.type in ("group", "supergroup")
    and m.text and m.text.lower().startswith("ban ")
)
def cmd_ban(message):
    if not moderation_check(message):
        return

    command, parts = parse_command(message)
    target, remaining = get_target(message, parts)

    if not target:
        return bot.reply_to(
            message,
            "Использование:\n"
            "<code>ban @username 1 день причина</code>\n"
            "или ответом:\n"
            "<code>ban 1 день причина</code>",
            parse_mode="HTML"
        )

    if protected(target) and not is_owner(message.from_user.id):
        return bot.reply_to(message, "⛔ Нельзя банить администрацию.")

    remaining = strip_target(remaining)

    seconds = None
    reason = "Причина не указана"

    if remaining:
        seconds, rest = parse_duration(" ".join(remaining))

        if seconds:
            reason = get_reason(rest)
        else:
            reason = get_reason(" ".join(remaining))

    try:
        if seconds:
            until = int(time.time() + seconds)

            bot.ban_chat_member(
                message.chat.id,
                target,
                until_date=until
            )

            bot.reply_to(
                message,
                "🔨 <b>Пользователь заблокирован</b>\n"
                f"👤 {html.escape(user_name(target))}\n"
                f"⏳ {format_duration(seconds)}\n"
                f"📄 {html.escape(reason)}",
                parse_mode="HTML"
            )

        else:
            bot.ban_chat_member(message.chat.id, target)

            bot.reply_to(
                message,
                "🔨 <b>Пользователь заблокирован навсегда</b>\n"
                f"👤 {html.escape(user_name(target))}\n"
                f"📄 {html.escape(reason)}",
                parse_mode="HTML"
            )

        log_action(message.from_user.id, "BAN", target, reason)

    except Exception as e:
        moderation_error(message, e)


# ============================================================
# UNBAN
# ============================================================

@bot.message_handler(
    func=lambda m: m.chat.type in ("group", "supergroup")
    and m.text and m.text.lower().strip().startswith("unban")
)
def cmd_unban(message):
    if not moderation_check(message):
        return

    _, parts = parse_command(message)
    target, _ = get_target(message, parts)

    if not target:
        return bot.reply_to(
            message,
            "Укажите пользователя или ответьте на его сообщение."
        )

    try:
        bot.unban_chat_member(
            message.chat.id,
            target,
            only_if_banned=True
        )

        bot.reply_to(
            message,
            f"✅ Разбанен: {html.escape(user_name(target))}"
        )

        log_action(message.from_user.id, "UNBAN", target)

    except Exception as e:
        moderation_error(message, e)


# ============================================================
# KICK
# ============================================================

@bot.message_handler(
    func=lambda m: m.chat.type in ("group", "supergroup")
    and m.text and m.text.lower().startswith("kick")
)
def cmd_kick(message):
    if not moderation_check(message):
        return

    _, parts = parse_command(message)
    target, remaining = get_target(message, parts)

    if not target:
        return bot.reply_to(
            message,
            "Использование: <code>kick @username причина</code>\n"
            "или ответом: <code>kick причина</code>",
            parse_mode="HTML"
        )

    if protected(target) and not is_owner(message.from_user.id):
        return bot.reply_to(message, "⛔ Нельзя кикать администрацию.")

    reason = command_reason(strip_target(remaining))

    try:
        bot.ban_chat_member(message.chat.id, target)
        bot.unban_chat_member(message.chat.id, target)

        bot.reply_to(
            message,
            f"👢 Исключён: {html.escape(user_name(target))}\n"
            f"📄 {html.escape(reason)}"
        )

        log_action(message.from_user.id, "KICK", target, reason)

    except Exception as e:
        moderation_error(message, e)


# ============================================================
# MUTE
# ============================================================

@bot.message_handler(
    func=lambda m: m.chat.type in ("group", "supergroup")
    and m.text and m.text.lower().startswith("mute")
)
def cmd_mute(message):
    if not moderation_check(message):
        return

    _, parts = parse_command(message)
    target, remaining = get_target(message, parts)

    if not target:
        return bot.reply_to(
            message,
            "Использование:\n"
            "<code>mute @username 2 часа причина</code>\n"
            "или ответом:\n"
            "<code>mute 2 часа причина</code>",
            parse_mode="HTML"
        )

    if protected(target) and not is_owner(message.from_user.id):
        return bot.reply_to(message, "⛔ Нельзя мутить администрацию.")

    remaining = strip_target(remaining)
    seconds, reason = parse_duration(" ".join(remaining))

    if not seconds:
        return bot.reply_to(
            message,
            "Укажите срок.\n"
            "Например: <code>mute 30 минут флуд</code>",
            parse_mode="HTML"
        )

    reason = get_reason(reason)

    try:
        until = int(time.time() + seconds)

        bot.restrict_chat_member(
            message.chat.id,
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

        bot.reply_to(
            message,
            "🔇 <b>Мут выдан</b>\n"
            f"👤 {html.escape(user_name(target))}\n"
            f"⏳ {format_duration(seconds)}\n"
            f"📄 {html.escape(reason)}",
            parse_mode="HTML"
        )

        log_action(message.from_user.id, "MUTE", target, reason)

    except Exception as e:
        moderation_error(message, e)


# ============================================================
# UNMUTE
# ============================================================

@bot.message_handler(
    func=lambda m: m.chat.type in ("group", "supergroup")
    and m.text and m.text.lower().strip().startswith("unmute")
)
def cmd_unmute(message):
    if not moderation_check(message):
        return

    _, parts = parse_command(message)
    target, _ = get_target(message, parts)

    if not target:
        return bot.reply_to(
            message,
            "Ответьте на пользователя или укажите @username."
        )

    try:
        bot.restrict_chat_member(
            message.chat.id,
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

        bot.reply_to(
            message,
            f"🔊 Мут снят: {html.escape(user_name(target))}"
        )

        log_action(message.from_user.id, "UNMUTE", target)

    except Exception as e:
        moderation_error(message, e)


# ============================================================
# WARN
# ============================================================

@bot.message_handler(
    func=lambda m: m.chat.type in ("group", "supergroup")
    and m.text and m.text.lower().startswith("warn")
)
def cmd_warn(message):
    if not moderation_check(message):
        return

    _, parts = parse_command(message)
    target, remaining = get_target(message, parts)

    if not target:
        return bot.reply_to(
            message,
            "Использование:\n"
            "<code>warn @username причина</code>\n"
            "или ответом:\n"
            "<code>warn причина</code>",
            parse_mode="HTML"
        )

    if protected(target) and not is_owner(message.from_user.id):
        return bot.reply_to(message, "⛔ Нельзя выдавать варны администрации.")

    reason = command_reason(strip_target(remaining))

    add_warn(target, message.from_user.id, reason)

    bot.reply_to(
        message,
        f"⚠️ Варн выдан: {html.escape(user_name(target))}\n"
        f"📄 {html.escape(reason)}\n"
        f"Всего: {len(warns.get(str(target), []))}",
        parse_mode="HTML"
    )

    log_action(message.from_user.id, "WARN", target, reason)


# ============================================================
# UNWARN
# ============================================================

@bot.message_handler(
    func=lambda m: m.chat.type in ("group", "supergroup")
    and m.text and m.text.lower().strip().startswith("unwarn")
)
def cmd_unwarn(message):
    if not moderation_check(message):
        return

    _, parts = parse_command(message)
    target, _ = get_target(message, parts)

    if not target:
        return bot.reply_to(
            message,
            "Ответьте на пользователя или укажите @username."
        )

    if protected(target) and not is_owner(message.from_user.id):
        return bot.reply_to(message, "⛔ Нельзя снимать варны администрации.")

    if remove_warn(target):
        bot.reply_to(
            message,
            f"✅ Один варн снят с {html.escape(user_name(target))}\n"
            f"Осталось: {len(warns.get(str(target), []))}"
        )
        log_action(message.from_user.id, "UNWARN", target)

    else:
        bot.reply_to(message, "У пользователя нет варнов.")


# ============================================================
# WARNS
# ============================================================

@bot.message_handler(
    func=lambda m: m.chat.type in ("group", "supergroup")
    and m.text and m.text.lower().strip().startswith("warns")
)
def cmd_warns(message):
    _, parts = parse_command(message)

    target, _ = get_target(message, parts)

    # Без упоминания и без ответа смотрим свои варны
    if not target:
        target = message.from_user.id

    bot.reply_to(
        message,
        show_warns(target),
        parse_mode="HTML"
    )


# ============================================================
# NOTES
# ============================================================

@bot.message_handler(
    func=lambda m: m.chat.type in ("group", "supergroup")
    and m.text and m.text.lower().startswith("note ")
)
def cmd_note(message):
    if not is_staff(message.from_user.id):
        return

    if not message.reply_to_message:
        return bot.reply_to(
            message,
            "Ответьте на пользователя:\n"
            "<code>note текст заметки</code>",
            parse_mode="HTML"
        )

    target = message.reply_to_message.from_user
    register_user(target)

    note_text = message.text.split(maxsplit=1)[1].strip()
    uid = str(target.id)

    notes.setdefault(uid, [])

    notes[uid].append({
        "text": note_text,
        "author": message.from_user.id,
        "date": datetime.now(TZ).strftime("%d.%m.%Y %H:%M"),
    })

    save()

    bot.reply_to(message, "📝 Заметка сохранена.")
    log_action(message.from_user.id, "NOTE", target.id, note_text)


@bot.message_handler(
    func=lambda m: m.chat.type in ("group", "supergroup")
    and m.text and m.text.lower().strip() == "notes"
)
def cmd_notes(message):
    if not is_staff(message.from_user.id):
        return

    if not message.reply_to_message:
        return bot.reply_to(message, "Ответьте на пользователя.")

    target = message.reply_to_message.from_user
    entries = notes.get(str(target.id), [])

    if not entries:
        return bot.reply_to(message, "📝 Заметок нет.")

    text = f"📝 <b>Заметки: {html.escape(user_name(target.id))}</b>\n\n"

    for i, n in enumerate(entries, 1):
        text += (
            f"<b>{i}.</b> {html.escape(n['date'])}\n"
            f"{html.escape(n['text'])}\n"
            f"Автор: {html.escape(user_name(n['author']))}\n\n"
        )

    bot.reply_to(message, text, parse_mode="HTML")


@bot.message_handler(
    func=lambda m: m.chat.type in ("group", "supergroup")
    and m.text and m.text.lower().strip() == "delnote"
)
def cmd_delnote(message):
    if not is_staff(message.from_user.id):
        return

    if not message.reply_to_message:
        return bot.reply_to(message, "Ответьте на пользователя.")

    target = message.reply_to_message.from_user
    uid = str(target.id)

    if notes.get(uid):
        notes[uid].pop()
        save()
        bot.reply_to(message, "🗑 Последняя заметка удалена.")
    else:
        bot.reply_to(message, "Заметок нет.")


# ============================================================
# STAFF LIST
# ============================================================

@bot.message_handler(
    func=lambda m: m.text and m.text.lower().strip() == "staff"
)
def cmd_staff(message):
    text = "👥 <b>Команда</b>\n\n"

    text += "👑 <b>Владелец</b>\n"
    text += f"• {OWNER_ID}\n\n"

    text += "👑 <b>Главные создатели</b>\n"
    for uid in chiefs:
        text += f"• {html.escape(user_name(uid))} (<code>{uid}</code>)\n"

    text += "\n🛡 <b>Администраторы</b>\n"
    for uid in admins:
        text += f"• {html.escape(user_name(uid))} (<code>{uid}</code>)\n"

    text += "\n🖥 <b>Техотдел</b>\n"
    for uid in techs:
        text += f"• {html.escape(user_name(uid))} (<code>{uid}</code>)\n"

    bot.reply_to(message, text, parse_mode="HTML")


# ============================================================
# STAFF MANAGEMENT
# ============================================================

@bot.message_handler(
    func=lambda m: m.text and m.text.lower().startswith("staffadd ")
)
def staff_add(message):
    if not is_owner(message.from_user.id):
        return deny(message)

    parts = message.text.split()

    if len(parts) < 3:
        return bot.reply_to(
            message,
            "Формат:\n"
            "<code>staffadd admin 123456</code>\n"
            "<code>staffadd chief 123456</code>\n"
            "<code>staffadd tech 123456</code>",
            parse_mode="HTML"
        )

    role_name = parts[1].lower()

    try:
        uid = int(parts[2])
    except ValueError:
        return bot.reply_to(message, "ID должен быть числом.")

    if role_name == "admin":
        admins.add(uid)
    elif role_name == "chief":
        chiefs.add(uid)
    elif role_name == "tech":
        techs.add(uid)
    else:
        return bot.reply_to(message, "Неизвестная роль.")

    save()
    log_action(message.from_user.id, "STAFF_ADD", uid, role_name)

    bot.reply_to(message, "✅ Роль выдана.")


@bot.message_handler(
    func=lambda m: m.text and m.text.lower().startswith("staffremove ")
)
def staff_remove(message):
    if not is_owner(message.from_user.id):
        return deny(message)

    parts = message.text.split()

    if len(parts) < 3:
        return bot.reply_to(
            message,
            "Формат: <code>staffremove admin 123456</code>",
            parse_mode="HTML"
        )

    role_name = parts[1].lower()

    try:
        uid = int(parts[2])
    except ValueError:
        return bot.reply_to(message, "ID должен быть числом.")

    if uid == OWNER_ID:
        return bot.reply_to(message, "Владельца нельзя удалить.")

    if uid in FORCED_CHIEFS | FORCED_ADMINS | FORCED_TECHS:
        return bot.reply_to(message, "Эта роль закреплена в коде.")

    if role_name == "admin":
        admins.discard(uid)
    elif role_name == "chief":
        chiefs.discard(uid)
    elif role_name == "tech":
        techs.discard(uid)
    else:
        return bot.reply_to(message, "Неизвестная роль.")

    save()
    log_action(message.from_user.id, "STAFF_REMOVE", uid, role_name)

    bot.reply_to(message, "🗑 Роль удалена.")


# ============================================================
# LOGS
# ============================================================

@bot.message_handler(
    func=lambda m: m.text and m.text.lower().strip() == "logs"
)
def cmd_logs(message):
    if not is_staff(message.from_user.id):
        return deny(message)

    if not logs:
        return bot.reply_to(message, "Логов пока нет.")

    text = "📋 <b>Последние события</b>\n\n"

    for item in logs[-20:][::-1]:
        text += (
            f"🕒 {html.escape(item.get('date', ''))}\n"
            f"👤 {html.escape(user_name(item.get('actor', 0)))}\n"
            f"⚙️ {html.escape(item.get('action', ''))}\n"
        )

        if item.get("target"):
            text += f"🎯 {html.escape(user_name(item['target']))}\n"

        if item.get("reason"):
            text += f"📄 {html.escape(item['reason'])}\n"

        text += "\n"

    bot.reply_to(message, text, parse_mode="HTML")


# ============================================================
# STATUS
# ============================================================

@bot.message_handler(
    func=lambda m: m.text and m.text.lower().strip() == "status"
)
def cmd_status(message):
    text = (
        "📊 <b>Статус бота</b>\n\n"
        f"Тех. обслуживание: {'🔴' if settings['maintenance'] else '🟢'}\n"
        f"Спящий режим: {'🔴' if settings['sleep'] else '🟢'}\n"
        f"Модерация: {'🟢' if settings['moderation'] else '🔴'}\n"
    )

    bot.reply_to(message, text, parse_mode="HTML")


@bot.message_handler(
    func=lambda m: m.text and m.text.lower().startswith("maintenance ")
)
def cmd_maintenance(message):
    if not is_owner(message.from_user.id) and not is_tech(message.from_user.id):
        return deny(message)

    value = message.text.split(maxsplit=1)[1].lower()

    if value in ("on", "вкл"):
        settings["maintenance"] = True
    elif value in ("off", "выкл"):
        settings["maintenance"] = False
    else:
        return bot.reply_to(message, "maintenance on/off")

    save()
    bot.reply_to(message, "🔧 Настройки обновлены.")


@bot.message_handler(
    func=lambda m: m.text and m.text.lower().startswith("sleep ")
)
def cmd_sleep(message):
    if not is_owner(message.from_user.id) and not is_tech(message.from_user.id):
        return deny(message)

    value = message.text.split(maxsplit=1)[1].lower()

    if value in ("on", "вкл"):
        settings["sleep"] = True
    elif value in ("off", "выкл"):
        settings["sleep"] = False
    else:
        return bot.reply_to(message, "sleep on/off")

    save()
    bot.reply_to(message, "💤 Настройки обновлены.")


@bot.message_handler(
    func=lambda m: m.text and m.text.lower().startswith("mod ")
)
def cmd_mod(message):
    if not is_owner(message.from_user.id) and not is_chief(message.from_user.id):
        return deny(message)

    value = message.text.split(maxsplit=1)[1].lower()

    if value == "on":
        settings["moderation"] = True
    elif value == "off":
        settings["moderation"] = False
    else:
        return bot.reply_to(message, "mod on/off")

    save()
    bot.reply_to(message, "🛡 Модерация обновлена.")


# ============================================================
# REQUESTS: COMPLAINTS / IDEAS / QUESTIONS
# ============================================================

def request_menu():
    markup = types.InlineKeyboardMarkup()

    markup.add(
        types.InlineKeyboardButton(
            "📨 Жалоба",
            callback_data="request_complaint"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "💡 Идея",
            callback_data="request_idea"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "❓ Вопрос",
            callback_data="request_question"
        )
    )

    markup.add(
        types.InlineKeyboardButton(
            "⚖️ Апелляция",
            callback_data="appeal_start"
        )
    )

    return markup


@bot.message_handler(commands=["start"])
def cmd_start(message):
    register_user(message.from_user)

    if message.chat.type != "private":
        return

    text = (
        "👋 <b>Привет!</b>\n\n"
        "Здесь можно отправить жалобу, идею, вопрос "
        "или апелляцию.\n\n"
        "Выберите действие:"
    )

    bot.send_message(
        message.chat.id,
        text,
        reply_markup=request_menu(),
        parse_mode="HTML"
    )


# ============================================================
# REQUESTS CALLBACKS
# ============================================================

@bot.callback_query_handler(
    func=lambda c: c.data.startswith("request_")
)
def request_callback(call):
    if call.data in (
        "request_complaint",
        "request_idea",
        "request_question"
    ):
        kind = call.data.replace("request_", "")

        names = {
            "complaint": "жалобу",
            "idea": "идею",
            "question": "вопрос",
        }

        bot.answer_callback_query(call.id)

        msg = bot.send_message(
            call.message.chat.id,
            f"✍️ Напишите {names[kind]} одним сообщением."
        )

        bot.register_next_step_handler(
            msg,
            process_request,
            kind
        )


def process_request(message, kind):
    if message.chat.type != "private":
        return

    register_user(message.from_user)

    rid = str(int(time.time() * 1000))

    requests[rid] = {
        "user": message.from_user.id,
        "kind": kind,
        "text": message.text or "",
        "status": "open",
        "date": datetime.now(TZ).strftime("%d.%m.%Y %H:%M"),
    }

    save()

    names = {
        "complaint": "ЖАЛОБА",
        "idea": "ИДЕЯ",
        "question": "ВОПРОС",
    }

    markup = types.InlineKeyboardMarkup()

    markup.row(
        types.InlineKeyboardButton(
            "✅ Принято",
            callback_data=f"req_done_{rid}"
        ),
        types.InlineKeyboardButton(
            "❌ Отклонить",
            callback_data=f"req_reject_{rid}"
        )
    )

    send_admin(
        f"📨 <b>{names[kind]}</b>\n\n"
        f"👤 {html.escape(user_name(message.from_user.id))}\n"
        f"ID: <code>{message.from_user.id}</code>\n"
        f"🕒 {requests[rid]['date']}\n\n"
        f"{html.escape(message.text or '')}",
        markup
    )

    bot.send_message(
        message.chat.id,
        "✅ Сообщение отправлено администрации.",
        reply_markup=request_menu()
    )


@bot.callback_query_handler(
    func=lambda c: c.data.startswith("req_done_")
    or c.data.startswith("req_reject_")
)
def request_admin_callback(call):
    if not is_staff(call.from_user.id):
        return bot.answer_callback_query(
            call.id,
            "Нет доступа",
            show_alert=True
        )

    action, rid = call.data.split("_", 2)[1:]
    req = requests.get(rid)

    if not req:
        return bot.answer_callback_query(call.id, "Запись не найдена.")

    req["status"] = "done" if action == "done" else "rejected"
    req["admin"] = call.from_user.id
    save()

    try:
        bot.send_message(
            req["user"],
            "✅ Ваше обращение принято."
            if action == "done"
            else "❌ Ваше обращение отклонено."
        )
    except Exception:
        pass

    bot.answer_callback_query(call.id, "Обработано")
    bot.edit_message_reply_markup(
        call.message.chat.id,
        call.message.message_id,
        reply_markup=None
    )


# ============================================================
# APPEALS
# ============================================================

@bot.callback_query_handler(
    func=lambda c: c.data == "appeal_start"
)
def appeal_start(call):
    bot.answer_callback_query(call.id)

    markup = types.InlineKeyboardMarkup()

    for item, name in (
        ("ban", "🔨 Бан"),
        ("mute", "🔇 Мут"),
        ("warn", "⚠️ Варн"),
        ("other", "❓ Другое"),
    ):
        markup.add(
            types.InlineKeyboardButton(
                name,
                callback_data=f"appeal_type_{item}"
            )
        )

    bot.send_message(
        call.message.chat.id,
        "Выберите наказание, на которое подаёте апелляцию:",
        reply_markup=markup
    )


@bot.callback_query_handler(
    func=lambda c: c.data.startswith("appeal_type_")
)
def appeal_type(call):
    kind = call.data.replace("appeal_type_", "")

    bot.answer_callback_query(call.id)

    msg = bot.send_message(
        call.message.chat.id,
        "✍️ Напишите причину апелляции:"
    )

    bot.register_next_step_handler(
        msg,
        process_appeal,
        kind
    )


def process_appeal(message, kind):
    if message.chat.type != "private":
        return

    uid = message.from_user.id
    register_user(message.from_user)

    aid = str(int(time.time() * 1000))

    appeals[aid] = {
        "user": uid,
        "kind": kind,
        "text": message.text or "",
        "status": "open",
        "date": datetime.now(TZ).strftime("%d.%m.%Y %H:%M"),
    }

    save()

    markup = types.InlineKeyboardMarkup()

    markup.row(
        types.InlineKeyboardButton(
            "✅ Одобрить",
            callback_data=f"appeal_yes_{aid}"
        ),
        types.InlineKeyboardButton(
            "❌ Отклонить",
            callback_data=f"appeal_no_{aid}"
        )
    )

    send_admin(
        "⚖️ <b>АПЕЛЛЯЦИЯ</b>\n\n"
        f"👤 {html.escape(user_name(uid))}\n"
        f"ID: <code>{uid}</code>\n"
        f"Наказание: {html.escape(kind)}\n"
        f"Дата: {appeals[aid]['date']}\n\n"
        f"📄 {html.escape(message.text or '')}",
        markup
    )

    bot.send_message(
        message.chat.id,
        "✅ Апелляция отправлена администрации.",
        reply_markup=request_menu()
    )


@bot.callback_query_handler(
    func=lambda c: c.data.startswith("appeal_yes_")
    or c.data.startswith("appeal_no_")
)
def appeal_admin_callback(call):
    if not is_staff(call.from_user.id):
        return bot.answer_callback_query(
            call.id,
            "Нет доступа",
            show_alert=True
        )

    action, aid = call.data.split("_", 2)[1:]
    appeal = appeals.get(aid)

    if not appeal:
        return bot.answer_callback_query(call.id, "Не найдена.")

    appeal["status"] = "approved" if action == "yes" else "rejected"
    appeal["admin"] = call.from_user.id
    save()

    try:
        bot.send_message(
            appeal["user"],
            "✅ Ваша апелляция одобрена."
            if action == "yes"
            else "❌ Ваша апелляция отклонена."
        )
    except Exception:
        pass

    bot.answer_callback_query(call.id, "Решение сохранено")

    bot.edit_message_reply_markup(
        call.message.chat.id,
        call.message.message_id,
        reply_markup=None
    )


# ============================================================
# PRIVATE STAFF PANEL
# ============================================================

def staff_panel_markup():
    markup = types.InlineKeyboardMarkup()

    markup.row(
        types.InlineKeyboardButton(
            "👥 Состав",
            callback_data="panel_staff"
        ),
        types.InlineKeyboardButton(
            "📋 Логи",
            callback_data="panel_logs"
        )
    )

    markup.row(
        types.InlineKeyboardButton(
            "📊 Статус",
            callback_data="panel_status"
        ),
        types.InlineKeyboardButton(
            "🔧 Тех. настройки",
            callback_data="panel_settings"
        )
    )

    markup.row(
        types.InlineKeyboardButton(
            "📨 Обращения",
            callback_data="panel_requests"
        ),
        types.InlineKeyboardButton(
            "⚖️ Апелляции",
            callback_data="panel_appeals"
        )
    )

    return markup


@bot.message_handler(commands=["panel"])
def panel(message):
    if message.chat.type != "private":
        return

    if not is_staff(message.from_user.id):
        return bot.reply_to(message, "⛔ Нет доступа.")

    bot.send_message(
        message.chat.id,
        "🛠 <b>Панель управления</b>",
        reply_markup=staff_panel_markup(),
        parse_mode="HTML"
    )


@bot.callback_query_handler(
    func=lambda c: c.data.startswith("panel_")
)
def panel_callback(call):
    if not is_staff(call.from_user.id):
        return bot.answer_callback_query(
            call.id,
            "Нет доступа",
            show_alert=True
        )

    action = call.data.replace("panel_", "")
    bot.answer_callback_query(call.id)

    if action == "staff":
        text = "👥 <b>Состав администрации</b>\n\n"

        for uid in chiefs:
            text += f"👑 {html.escape(user_name(uid))}\n"

        for uid in admins:
            text += f"🛡 {html.escape(user_name(uid))}\n"

        for uid in techs:
            text += f"🖥 {html.escape(user_name(uid))}\n"

        bot.send_message(call.message.chat.id, text, parse_mode="HTML")

    elif action == "logs":
        bot.send_message(
            call.message.chat.id,
            "Последние события:\n\n" + "\n".join(
                f"{x['date']} — {x['action']}"
                for x in logs[-15:]
            )
        )

    elif action == "status":
        bot.send_message(
            call.message.chat.id,
            f"Тех. обслуживание: {settings['maintenance']}\n"
            f"Спящий режим: {settings['sleep']}\n"
            f"Модерация: {settings['moderation']}"
        )

    elif action == "settings":
        if not is_owner(call.from_user.id) and not is_tech(call.from_user.id):
            return

        markup = types.InlineKeyboardMarkup()

        markup.row(
            types.InlineKeyboardButton(
                "Техобслуживание",
                callback_data="toggle_maintenance"
            )
        )

        markup.row(
            types.InlineKeyboardButton(
                "Спящий режим",
                callback_data="toggle_sleep"
            )
        )

        markup.row(
            types.InlineKeyboardButton(
                "Модерация",
                callback_data="toggle_mod"
            )
        )

        bot.send_message(
            call.message.chat.id,
            "⚙️ Настройки:",
            reply_markup=markup
        )

    elif action == "requests":
        open_reqs = [
            (rid, r) for rid, r in requests.items()
            if r.get("status") == "open"
        ]

        if not open_reqs:
            return bot.send_message(
                call.message.chat.id,
                "📨 Нет открытых обращений."
            )

        text = "📨 <b>Открытые обращения</b>\n\n"

        for rid, r in open_reqs[-10:]:
            text += (
                f"ID: {rid}\n"
                f"От: {html.escape(user_name(r['user']))}\n"
                f"Тип: {r['kind']}\n"
                f"{html.escape(r['text'][:300])}\n\n"
            )

        bot.send_message(call.message.chat.id, text, parse_mode="HTML")

    elif action == "appeals":
        open_appeals = [
            (aid, a) for aid, a in appeals.items()
            if a.get("status") == "open"
        ]

        if not open_appeals:
            return bot.send_message(
                call.message.chat.id,
                "⚖️ Нет открытых апелляций."
            )

        text = "⚖️ <b>Открытые апелляции</b>\n\n"

        for aid, a in open_appeals[-10:]:
            text += (
                f"ID: {aid}\n"
                f"От: {html.escape(user_name(a['user']))}\n"
                f"Тип: {a['kind']}\n"
                f"{html.escape(a['text'][:300])}\n\n"
            )

        bot.send_message(call.message.chat.id, text, parse_mode="HTML")


# ============================================================
# SETTINGS CALLBACKS
# ============================================================

@bot.callback_query_handler(
    func=lambda c: c.data.startswith("toggle_")
)
def toggle_callback(call):
    if not is_owner(call.from_user.id) and not is_tech(call.from_user.id):
        return bot.answer_callback_query(call.id, "Нет доступа", show_alert=True)

    key = call.data.replace("toggle_", "")

    setting_names = {
        "maintenance": "maintenance",
        "sleep": "sleep",
        "mod": "moderation",
    }

    if key not in setting_names:
        return

    setting = setting_names[key]
    settings[setting] = not settings[setting]

    save()

    bot.answer_callback_query(call.id, "Обновлено")

    bot.send_message(
        call.message.chat.id,
        f"Настройка <b>{setting}</b>: "
        f"{'ВКЛ' if settings[setting] else 'ВЫКЛ'}",
        parse_mode="HTML"
    )


# ============================================================
# TRACK USERS
# ============================================================

@bot.message_handler(
    func=lambda m: m.chat.type in ("group", "supergroup")
)
def track_group_users(message):
    if message.from_user:
        register_user(message.from_user)


# ============================================================
# COMMAND HELP
# ============================================================

@bot.message_handler(commands=["help"])
def help_command(message):
    text = (
        "📚 <b>Команды</b>\n\n"
        "<b>Модерация:</b>\n"
        "<code>ban @user 1 день причина</code>\n"
        "<code>ban причина</code> — ответом, навсегда\n"
        "<code>unban @user</code>\n"
        "<code>kick @user причина</code>\n"
        "<code>mute @user 2 часа причина</code>\n"
        "<code>unmute @user</code>\n"
        "<code>warn @user причина</code>\n"
        "<code>unwarn @user</code>\n"
        "<code>warns</code> — свои варны\n"
        "<code>warns @user</code> — чужие варны\n\n"
        "<b>Заметки:</b>\n"
        "<code>note текст</code> — ответом\n"
        "<code>notes</code> — ответом\n"
        "<code>delnote</code> — удалить последнюю\n\n"
        "<b>Администрация:</b>\n"
        "<code>staff</code>\n"
        "<code>logs</code>\n"
        "<code>status</code>\n"
        "<code>/panel</code>\n\n"
        "<b>Владелец:</b>\n"
        "<code>staffadd admin ID</code>\n"
        "<code>staffadd chief ID</code>\n"
        "<code>staffadd tech ID</code>\n"
        "<code>staffremove admin ID</code>\n"
        "<code>maintenance on/off</code>\n"
        "<code>sleep on/off</code>\n"
        "<code>mod on/off</code>"
    )

    bot.reply_to(message, text, parse_mode="HTML")


# ============================================================
# ERROR HANDLING
# ============================================================

@bot.message_handler(func=lambda m: False)
def unused_handler(message):
    pass


# ============================================================
# RENDER
# ============================================================

@app.route("/")
def home():
    return "Bot is running!"


@app.route("/health")
def health():
    return "OK", 200


def run_flask():
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", 10000))
    )


# ============================================================
# START
# ============================================================

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)

    Thread(
        target=run_flask,
        daemon=True
    ).start()

    print("Bot started")

    bot.infinity_polling(
        timeout=30,
        long_polling_timeout=30,
        skip_pending=True
        )
