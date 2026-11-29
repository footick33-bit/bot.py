import os
import re
import json
import html
import time
import logging
import random

from datetime import datetime
from zoneinfo import ZoneInfo
from threading import Thread, RLock

import telebot
from telebot import types
from telebot.handler_backends import ContinueHandling
from flask import Flask


# ==================================================
# НАСТРОЙКИ
# ==================================================

TOKEN = os.getenv('BOT_TOKEN')

if not TOKEN:
    raise RuntimeError('BOT_TOKEN не задан в переменных окружения Render')

OWNER_ID = 5267430956
ADMIN_CHAT_ID = -1004362249784
COMPLAINTS_TOPIC_ID = 936

DATA_FILE = os.getenv('BOT_DATA_FILE', 'bot_data.json')

FORCED_CHIEFS = {6082286875}
FORCED_ADMINS = {2053473368}
FORCED_TECHS = {8309209470}

FORCED_NAMES = {
    6082286875: '@Staucori',
    2053473368: '@LoveHelsinki',
    8309209470: '@CMEPTb_OT_ALKO'
}

TZ = ZoneInfo('Europe/Moscow')

BSOD_FILE = 'Screenshot_2026-11-30-00-02-21-473_com.openai.chatgpt-edit.jpg'

OUTAGE_SECONDS = 600
OUTAGE_CHANCE = 0.09

bot = telebot.TeleBot(TOKEN)
app = Flask(__name__)
lock = RLock()

moderators = set()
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

server_status = ''
player_rules = ''

outage_until = 0
outage_enabled = False

legacy = {}


# ==================================================
# ПРАВИЛА
# ==================================================

DEFAULT_RULES = '''📜 <b>ПРАВИЛА ДЛЯ ИГРОКОВ</b>

1. 🤝 Уважайте других участников. Оскорбления, травля и провокации запрещены.
2. 🚫 Не спамьте сообщениями, стикерами и символами.
3. 📢 Не рекламируйте сторонние проекты и чаты без разрешения администрации.
4. 🔞 Не отправляйте запрещённый, шокирующий или неприемлемый контент.
5. ⚠️ Не обходите муты, баны и другие ограничения через дополнительные аккаунты.
6. 🛡️ Не выдавайте себя за администрацию и не мешайте её работе.
7. 💬 Спорные ситуации решайте спокойно. Если считаете наказание несправедливым — подайте апелляцию через бота.
8. 📌 Незнание правил не освобождает от ответственности.

Администрация может выдать предупреждение или наказание в зависимости от ситуации.'''


ADMIN_RULES = '''🛡️ <b>ПРАВИЛА ДЛЯ АДМИНИСТРАЦИИ</b>

1. Будьте справедливы ко всем игрокам. Личные конфликты не должны влиять на решения.
2. Перед наказанием проверьте ситуацию и убедитесь, что нарушение действительно было.
3. По возможности указывайте понятную причину наказания.
4. Не используйте права для шуток, мести, давления или личной выгоды.
5. Не выдавайте наказания без оснований и не снимайте их без причины.
6. Не раскрывайте личные данные игроков и внутреннюю информацию администрации.
7. Не злоупотребляйте жалобами, заметками и служебными инструментами.
8. Если ситуация спорная или серьёзная — обратитесь к старшей администрации.
9. Не удаляйте и не изменяйте служебные заметки без необходимости.
10. Относитесь к игрокам спокойно и без высокомерия.

⚠️ Злоупотребление полномочиями может привести к снятию роли.'''


# ==================================================
# ОСНОВНЫЕ ФУНКЦИИ
# ==================================================

def now():
    return datetime.now(TZ).strftime('%d.%m.%Y %H:%M:%S')


def safe(s):
    return html.escape(str(s or ''), quote=False)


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


def level(uid):
    if is_chief(uid):
        return 5
    if is_owner(uid):
        return 4
    if is_tech(uid):
        return 3
    if uid in admins:
        return 2
    if uid in moderators:
        return 1
    return 0


def can_mod(uid):
    return moderation and level(uid) >= 1


def protected(uid):
    return full_access(uid)


def display(uid):
    d = users.get(str(uid), {})

    name = (
        d.get('name')
        or d.get('username')
        or FORCED_NAMES.get(uid)
        or str(uid)
    )

    if d.get('username'):
        return '@' + d['username']

    return FORCED_NAMES.get(uid, name)


def register(u):
    if not u:
        return

    users[str(u.id)] = {
        'name': u.full_name,
        'username': u.username,
        'seen': now()
    }


# ==================================================
# СОХРАНЕНИЕ ДАННЫХ
# ==================================================

def add_log(category, text, actor=None):
    action_logs.append({
        'time': now(),
        'category': category,
        'text': str(text),
        'actor': actor
    })

    del action_logs[:-500]
    save_data()


def save_data():
    with lock:
        d = {
            'moderators': list(moderators),
            'admins': list(admins),
            'chiefs': list(chiefs),
            'techs': list(techs),

            'users': users,
            'warns': warns,
            'restrictions': restrictions,
            'notes': notes,
            'appeals': appeals,

            'actions': action_logs[-500:],
            'messages': message_logs[-500:],

            'test_chats': list(test_chats),

            'maintenance': maintenance,
            'sleep': sleeping,
            'moderation': moderation,

            'status': server_status,
            'player_rules': player_rules,

            'outage_until': outage_until,
            'outage_enabled': outage_enabled
        }

        for k, v in legacy.items():
            if k not in d and k in (
                'economy',
                'inventory',
                'debts',
                'boost',
                'vip',
                'free_bets',
                'mult',
                'actions_old'
            ):
                d[k] = v

        tmp = DATA_FILE + '.tmp'

        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(d, f, ensure_ascii=False)

            os.replace(tmp, DATA_FILE)

        except Exception as e:
            print('save error:', e)


def load_data():
    global maintenance
    global sleeping
    global moderation
    global server_status
    global player_rules
    global legacy
    global outage_until
    global outage_enabled

    admins.update(FORCED_ADMINS)
    chiefs.update(FORCED_CHIEFS)
    techs.update(FORCED_TECHS)
    techs.add(OWNER_ID)

    if not os.path.exists(DATA_FILE):
        return

    try:
        with open(DATA_FILE, encoding='utf-8') as f:
            d = json.load(f)

        legacy = d.copy()

        moderators.update(map(int, d.get('moderators', [])))
        admins.update(map(int, d.get('admins', [])))
        chiefs.update(map(int, d.get('chiefs', [])))
        techs.update(map(int, d.get('techs', [])))

        users.update(d.get('users', {}))
        warns.update(d.get('warns', {}))
        restrictions.update(d.get('restrictions', {}))
        notes.update(d.get('notes', {}))
        appeals.update(d.get('appeals', {}))

        action_logs.extend(d.get('actions', []))
        message_logs.extend(d.get('messages', []))

        test_chats.update(map(int, d.get('test_chats', [])))

        maintenance = bool(d.get('maintenance', False))
        sleeping = bool(d.get('sleep', False))
        moderation = bool(d.get('moderation', True))

        server_status = d.get('status', '')

        player_rules = d.get(
            'player_rules',
            d.get('rules', {}).get('player_rules', DEFAULT_RULES)
        )

        outage_until = int(d.get('outage_until', 0))
        outage_enabled = bool(d.get('outage_enabled', False))

    except Exception as e:
        print('load error:', e)


# ==================================================
# РОЛИ
# ==================================================

def get_role(uid):
    if is_owner(uid):
        return 'Овнер бота'

    if is_chief(uid):
        return 'Главный создатель'

    if is_tech(uid):
        return 'Техотдел'

    if uid in admins:
        return 'Администратор'

    if uid in moderators:
        return 'Модератор'

    return 'Игрок'


def staff_text():
    chunks = []

    groups = [
        ('👑 ОВНЕР БОТА', {OWNER_ID}),
        ('👑 ГЛАВНЫЕ СОЗДАТЕЛИ', chiefs),
        ('🖥 ТЕХОТДЕЛ', techs - {OWNER_ID}),
        ('🛡 АДМИНИСТРАТОРЫ', admins),
        ('🔰 МОДЕРАТОРЫ', moderators)
    ]

    for title, ids in groups:
        if ids:
            chunks.append(
                title + '\n' +
                '\n'.join(
                    '• ' + safe(display(i)) +
                    ' — <code>' + str(i) + '</code>'
                    for i in sorted(ids)
                )
            )

    return '\n\n'.join(chunks) or 'Состав пуст.'


def staff_ping(text):
    try:
        bot.send_message(
            ADMIN_CHAT_ID,
            '🔔 <b>УВЕДОМЛЕНИЕ СТАФФУ</b>\n' + text,
            parse_mode='HTML',
            message_thread_id=COMPLAINTS_TOPIC_ID
        )
    except Exception as e:
        print('staff notification failed:', e)


# ==================================================
# КЛАВИАТУРЫ
# ==================================================

def player_kb():
    k = types.InlineKeyboardMarkup(row_width=2)

    k.add(
        types.InlineKeyboardButton('📝 Жалоба', callback_data='p_complaint'),
        types.InlineKeyboardButton('❓ Вопрос', callback_data='p_question')
    )

    k.add(
        types.InlineKeyboardButton('💡 Идея', callback_data='p_idea'),
        types.InlineKeyboardButton('👥 Стафф', callback_data='p_staff')
    )

    k.add(
        types.InlineKeyboardButton('📜 Правила', callback_data='p_rules'),
        types.InlineKeyboardButton('⚖️ Апелляция', callback_data='p_appeal')
    )

    k.add(
        types.InlineKeyboardButton('📚 Команды', callback_data='p_commands')
    )

    return k


def admin_kb(uid):
    k = types.InlineKeyboardMarkup(row_width=2)

    k.add(
        types.InlineKeyboardButton('👥 Персонал', callback_data='a_staff'),
        types.InlineKeyboardButton('📨 Обращения и логи', callback_data='a_logs')
    )

    k.add(
        types.InlineKeyboardButton('🔇 Ограничения', callback_data='a_restrictions'),
        types.InlineKeyboardButton('🛠 Настройки', callback_data='a_settings')
    )

    k.add(
        types.InlineKeyboardButton('📊 Статус сервера', callback_data='a_status'),
        types.InlineKeyboardButton('📜 Правила игроков', callback_data='a_rules')
    )

    k.add(
        types.InlineKeyboardButton('🛡 Правила админов', callback_data='a_adminrules'),
        types.InlineKeyboardButton('📒 Заметки', callback_data='a_notes_help')
    )

    k.add(
        types.InlineKeyboardButton('📚 Команды', callback_data='a_commands')
    )

    return k


def staff_kb():
    k = types.InlineKeyboardMarkup(row_width=2)

    k.add(
        types.InlineKeyboardButton('➕ Админ', callback_data='role_add_admin'),
        types.InlineKeyboardButton('➖ Админ', callback_data='role_del_admin')
    )

    k.add(
        types.InlineKeyboardButton('➕ Главный создатель', callback_data='role_add_chief'),
        types.InlineKeyboardButton('➖ Главный создатель', callback_data='role_del_chief')
    )

    k.add(
        types.InlineKeyboardButton('➕ Техотдел', callback_data='role_add_tech'),
        types.InlineKeyboardButton('➖ Техотдел', callback_data='role_del_tech')
    )

    k.add(
        types.InlineKeyboardButton('📋 Список', callback_data='staff_show'),
        types.InlineKeyboardButton('⬅️ Назад', callback_data='home')
    )

    return k


def settings_kb(uid=None):
    k = types.InlineKeyboardMarkup()

    k.add(
        types.InlineKeyboardButton(
            '🛠 Техобслуживание: ' + ('ВКЛ' if maintenance else 'ВЫКЛ'),
            callback_data='toggle_maintenance'
        )
    )

    k.add(
        types.InlineKeyboardButton(
            '💤 Сон: ' + ('ВКЛ' if sleeping else 'ВЫКЛ'),
            callback_data='toggle_sleep'
        )
    )

    k.add(
        types.InlineKeyboardButton(
            '⚖️ Модерация: ' + ('ВКЛ' if moderation else 'ВЫКЛ'),
            callback_data='toggle_mod'
        )
    )

    if uid == OWNER_ID:
        k.add(
            types.InlineKeyboardButton(
                '💀 Режим поломки: ' + ('ВКЛ' if outage_enabled else 'ВЫКЛ'),
                callback_data='toggle_outage'
            )
        )

    k.add(
        types.InlineKeyboardButton('⬅️ Назад', callback_data='home')
    )

    return k


# ==================================================
# ГЛАВНОЕ МЕНЮ
# ==================================================

def show_home(uid):
    if full_access(uid):
        role = get_role(uid)

        icon = (
            '👑' if is_owner(uid)
            else '🛡️' if uid in admins or uid in chiefs
            else '🖥️'
        )

        text = (
            f'⚙️ <b>ЦЕНТР УПРАВЛЕНИЯ</b>\n'
            f'━━━━━━━━━━━━━━━━━━━━\n'
            f'👤 {safe(display(uid))} | {icon} <b>{role}</b>\n'
            f'🕒 {now()}\n'
            f'📊 Статус: {safe(server_status or "Не установлен")}\n'
            f'🟢 Бот: работает штатно\n'
            f'━━━━━━━━━━━━━━━━━━━━\n'
            f'Выберите нужный раздел:'
        )

        bot.send_message(
            uid,
            text,
            parse_mode='HTML',
            reply_markup=admin_kb(uid)
        )

    else:
        bot.send_message(
            uid,
            '✨ <b>ПРИЁМНАЯ</b>\n'
            '━━━━━━━━━━━━━━━━━━━━\n'
            'Здесь можно связаться с администрацией, '
            'задать вопрос, отправить жалобу или предложить идею.\n\n'
            'Выберите, что хотите сделать:',
            parse_mode='HTML',
            reply_markup=player_kb()
        )


# ==================================================
# ДЛИТЕЛЬНОСТЬ НАКАЗАНИЙ
# ==================================================

def parse_duration(text):
    m = re.match(
        r'^\s*(\d+)\s*'
        r'(мин(?:ут(?:а|ы|ов)?)?|м|час(?:а|ов)?|ч|'
        r'д(?:ень|ня|ней|ням)?|нед(?:еля|ели|ель|елью)?|'
        r'месяц(?:а|ев)?|мес|год(?:а|ов)?|г)\b',
        text,
        re.I
    )

    if not m:
        return None, text.strip()

    n = int(m.group(1))
    u = m.group(2).lower()

    if u.startswith('мин') or u == 'м':
        scale = 60
    elif u.startswith('час') or u == 'ч':
        scale = 3600
    elif u.startswith('д'):
        scale = 86400
    elif u.startswith('нед'):
        scale = 604800
    elif u.startswith('месяц') or u == 'мес':
        scale = 2592000
    else:
        scale = 31536000

    return max(60, n * scale), text[m.end():].strip()


def duration_text(seconds):
    units = [
        (31536000, 'год', 'года', 'лет'),
        (2592000, 'месяц', 'месяца', 'месяцев'),
        (604800, 'неделя', 'недели', 'недель'),
        (86400, 'день', 'дня', 'дней'),
        (3600, 'час', 'часа', 'часов'),
        (60, 'минута', 'минуты', 'минут')
    ]

    for scale, one, few, many in units:
        if seconds >= scale:
            n = seconds // scale
            mod100 = n % 100
            mod10 = n % 10

            word = (
                many if 11 <= mod100 <= 14
                else one if mod10 == 1
                else few if 2 <= mod10 <= 4
                else many
            )

            return f'{n} {word}'

    return 'меньше минуты'


# ==================================================
# ПОИСК ПОЛЬЗОВАТЕЛЯ
# ==================================================

def lookup_target(message, tokens):
    if message.reply_to_message and message.reply_to_message.from_user:
        return (
            message.reply_to_message.from_user.id,
            message.reply_to_message.from_user
        )

    if not tokens:
        return None, None

    val = tokens[0].lstrip('@')

    if val.isdigit():
        return int(val), None

    for uid, d in users.items():
        if (d.get('username') or '').lower() == val.lower():
            return int(uid), None

    return None, None


def resolve_target(message, tokens):
    uid, u = lookup_target(message, tokens)

    if uid is None:
        return None, None

    if u:
        register(u)

    return uid, u


# ==================================================
# ЛОГИ МОДЕРАЦИИ
# ==================================================

def log_mod(action, target, reason, actor, chat):
    add_log(
        'moderation',
        f'{action}: {display(target)} (<code>{target}</code>) — {reason}',
        actor
    )

    staff_ping(
        f'⚖️ {safe(action)}\n'
        f'👤 Цель: <code>{target}</code> ({safe(display(target))})\n'
        f'🛡️ Кто: {safe(display(actor))}\n'
        f'📄 Причина: {safe(reason)}'
    )


# ==================================================
# СИСТЕМА СЛУЧАЙНОГО СБОЯ
# ==================================================

def interaction_eligible(m):
    if not m:
        return False

    if m.text and m.text.startswith('/'):
        return True

    if (
        m.reply_to_message
        and m.reply_to_message.from_user
        and m.reply_to_message.from_user.is_bot
    ):
        return True

    if m.text and m.text.strip().lower() in (
        'ban', 'mute', 'kick', 'unban', 'unmute',
        'warn', 'unwarn', 'warns',
        'заметка', 'заметки',
        'статус', 'команды', 'help', 'помощь',
        'тест', '-тест'
    ):
        return True

    if m.text and re.match(
        r'^(ban|mute|kick|unban|unmute|warn|unwarn|warns)\b',
        m.text.strip(),
        re.I
    ):
        return True

    return False


def outage_gate(m):
    global outage_until

    if not outage_enabled:
        return ContinueHandling()

    if not interaction_eligible(m):
        return ContinueHandling()

    if outage_until > time.time():
        try:
            bot.reply_to(
                m,
                '💀 <b>СИСТЕМНЫЙ СБОЙ</b>\n\n'
                'Бот временно недоступен.\n'
                '⏳ Примерное время восстановления: '
                + duration_text(int(outage_until - time.time())) + '.',
                parse_mode='HTML'
            )
        except Exception as e:
            print('outage notice failed:', e)

        return

    if random.random() < OUTAGE_CHANCE:
        outage_until = int(time.time()) + OUTAGE_SECONDS
        save_data()

        try:
            with open(BSOD_FILE, 'rb') as photo:
                bot.send_photo(
                    m.chat.id,
                    photo,
                    message_thread_id=getattr(m, 'message_thread_id', None)
                )

        except Exception as e:
            print('BSOD photo send failed:', e)

            try:
                bot.reply_to(
                    m,
                    '🖥️ <b>СИСТЕМНЫЙ СБОЙ</b>',
                    parse_mode='HTML'
                )
            except Exception as send_error:
                print('BSOD fallback failed:', send_error)

        return

    return ContinueHandling()


@bot.message_handler(
    func=lambda m: True,
    content_types=[
        'text', 'photo', 'video', 'document', 'audio',
        'voice', 'sticker', 'animation', 'video_note',
        'contact', 'location'
    ]
)
def random_crash_gate(m):
    return outage_gate(m)


# ==================================================
# МОДЕРАЦИЯ
# ==================================================

@bot.message_handler(
    func=lambda m: (
        m.chat.type in ('group', 'supergroup')
        and m.text
        and re.match(
            r'^(ban|mute|kick|unban|unmute|warn|unwarn|warns)\b',
            m.text.strip(),
            re.I
        )
    )
)
def moderation_commands(m):
    if not can_mod(m.from_user.id):
        return

    if (
        is_tech(m.from_user.id)
        and not (
            is_owner(m.from_user.id)
            or is_chief(m.from_user.id)
        )
    ):
        return

    if m.chat.id in test_chats:
        return

    register(m.from_user)

    cmd, rest = (
        m.text.strip().split(maxsplit=1) + ['']
    )[:2]

    cmd = cmd.lower()
    tokens = rest.split()

    if cmd == 'warns' and not m.reply_to_message and not tokens:
        target = m.from_user.id

    elif (
        cmd in ('warn', 'unwarn')
        and not m.reply_to_message
        and not tokens
    ):
        target = None

    else:
        target, _ = resolve_target(m, tokens)

    if cmd == 'warns':
        if (
            level(m.from_user.id) < 2
            or (
                is_tech(m.from_user.id)
                and not (
                    is_owner(m.from_user.id)
                    or is_chief(m.from_user.id)
                )
            )
        ):
            return bot.reply_to(
                m,
                '⛔ Просмотр чужих варнов доступен администрации.'
            )

        if target is None:
            target = m.from_user.id

        active = [
            w for w in warns.get(str(target), [])
            if int(w.get('until', 0)) > time.time()
        ]

        warns[str(target)] = active

        bot.reply_to(
            m,
            f'⚠️ <b>ВАРНЫ</b>\n'
            f'👤 {safe(display(target))}\n'
            f'Количество: {len(active)}\n'
            + (
                '\n'.join(
                    f'• {safe(w.get("reason", "Без причины"))} — '
                    f'до {safe(w.get("until_text", ""))}'
                    for w in active
                )
                if active else 'Варнов нет.'
            ),
            parse_mode='HTML'
        )

        save_data()
        return

    if cmd in ('unban', 'unmute', 'unwarn'):
        if cmd == 'unban' and level(m.from_user.id) < 4:
            return bot.reply_to(
                m,
                '⛔ Разбан доступен только овнеру и главному создателю.'
            )

        if cmd == 'unwarn' and (
            level(m.from_user.id) < 2
            or (
                is_tech(m.from_user.id)
                and not (
                    is_owner(m.from_user.id)
                    or is_chief(m.from_user.id)
                )
            )
        ):
            return bot.reply_to(
                m,
                '⛔ Снятие варнов доступно администраторам и выше.'
            )

        if cmd == 'unmute' and level(m.from_user.id) < 1:
            return bot.reply_to(m, '⛔ Недостаточно прав.')

        if target is None:
            return bot.reply_to(
                m,
                'Укажите @username/ID или ответьте на сообщение.'
            )

        if protected(target) and not is_owner(m.from_user.id):
            return bot.reply_to(
                m,
                '⛔ Нельзя применять действие к администрации.'
            )

        try:
            if cmd == 'unban':
                bot.unban_chat_member(
                    m.chat.id,
                    target,
                    only_if_banned=True
                )
                msg = '✅ Разбан выполнен.'

            elif cmd == 'unmute':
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
                msg = '✅ Мут снят.'

            else:
                warns.pop(str(target), None)
                msg = '✅ Варны сняты.'

            save_data()

            log_mod(
                cmd,
                target,
                'Снятие наказания',
                m.from_user.id,
                m.chat.id
            )

            bot.reply_to(m, msg)

        except Exception as e:
            bot.reply_to(
                m,
                '❌ Ошибка: ' + safe(str(e)[:200]),
                parse_mode='HTML'
            )

        return

    if cmd == 'kick':
        if (
            level(m.from_user.id) < 2
            or (
                is_tech(m.from_user.id)
                and not (
                    is_owner(m.from_user.id)
                    or is_chief(m.from_user.id)
                )
            )
        ):
            return bot.reply_to(
                m,
                '⛔ Кик доступен администраторам и выше.'
            )

        if target is None:
            return bot.reply_to(
                m,
                'Формат: <code>kick @user причина</code> или ответом.',
                parse_mode='HTML'
            )

        if protected(target) and not is_owner(m.from_user.id):
            return bot.reply_to(
                m,
                '⛔ Нельзя кикать администрацию.'
            )

        reason = (
            ' '.join(tokens[1:])
            if not m.reply_to_message
            else rest
        )

        reason = reason or 'Без причины'

        try:
            bot.ban_chat_member(m.chat.id, target)
            bot.unban_chat_member(m.chat.id, target)

            bot.reply_to(
                m,
                f'👢 Пользователь исключён.\n'
                f'Причина: {safe(reason)}',
                parse_mode='HTML'
            )

            log_mod(
                'KICK',
                target,
                reason,
                m.from_user.id,
                m.chat.id
            )

        except Exception as e:
            bot.reply_to(
                m,
                '❌ ' + safe(str(e)[:200]),
                parse_mode='HTML'
            )

        return

    if cmd in ('ban', 'mute'):
        if cmd == 'ban' and level(m.from_user.id) < 4:
            return bot.reply_to(
                m,
                '⛔ Бан доступен только овнеру и главному создателю.'
            )

        if cmd == 'mute' and level(m.from_user.id) < 1:
            return bot.reply_to(m, '⛔ Недостаточно прав.')

        if target is None:
            return bot.reply_to(
                m,
                'Формат: <code>' + cmd +
                ' @user 1 день причина</code> или ответом: '
                '<code>' + cmd + ' 1 день причина</code>',
                parse_mode='HTML'
            )

        if protected(target) and not is_owner(m.from_user.id):
            return bot.reply_to(
                m,
                '⛔ Нельзя наказать администрацию.'
            )

        remaining = rest

        if not m.reply_to_message and tokens:
            remaining = ' '.join(tokens[1:])

        duration, reason = parse_duration(remaining)
        reason = reason or 'Без причины'

        try:
            if cmd == 'ban':
                bot.ban_chat_member(
                    m.chat.id,
                    target,
                    until_date=int(time.time() + duration) if duration else 0
                )

                reply = '🔨 <b>Пользователь забанен</b>'

            else:
                if not duration:
                    return bot.reply_to(
                        m,
                        'Укажите длительность мута: '
                        '<code>mute @user 2 часа причина</code>',
                        parse_mode='HTML'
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
                    'until': until,
                    'reason': reason,
                    'actor': m.from_user.id,
                    'kind': 'mute'
                }

                reply = '🔇 <b>Пользователь замучен</b>'

            bot.reply_to(
                m,
                reply +
                f'\n👤 {safe(display(target))}\n'
                f'⏳ Срок: ' +
                (duration_text(duration) if duration else 'Навсегда') +
                f'\n📄 Причина: {safe(reason)}',
                parse_mode='HTML'
            )

            log_mod(
                cmd.upper(),
                target,
                reason,
                m.from_user.id,
                m.chat.id
            )

            save_data()

        except Exception as e:
            bot.reply_to(
                m,
                '❌ Ошибка: ' + safe(str(e)[:200]),
                parse_mode='HTML'
            )

        return

    if cmd == 'warn':
        if (
            level(m.from_user.id) < 2
            or (
                is_tech(m.from_user.id)
                and not (
                    is_owner(m.from_user.id)
                    or is_chief(m.from_user.id)
                )
            )
        ):
            return bot.reply_to(
                m,
                '⛔ Варны доступны администраторам и выше.'
            )

        if target is None:
            return bot.reply_to(
                m,
                'Формат: <code>warn @user причина</code> '
                'или ответом: <code>warn причина</code>',
                parse_mode='HTML'
            )

        if protected(target) and not is_owner(m.from_user.id):
            return bot.reply_to(
                m,
                '⛔ Нельзя выдавать варн администрации.'
            )

        reason = (
            ' '.join(tokens[1:])
            if not m.reply_to_message
            else rest
        )

        reason = reason or 'Без причины'
        until = int(time.time() + 30 * 86400)

        warns.setdefault(str(target), []).append({
            'reason': reason,
            'actor': m.from_user.id,
            'time': now(),
            'until': until,
            'until_text': datetime.fromtimestamp(
                until,
                TZ
            ).strftime('%d.%m.%Y')
        })

        save_data()

        bot.reply_to(
            m,
            f'⚠️ <b>ВАРН ВЫДАН</b>\n'
            f'👤 {safe(display(target))}\n'
            f'🛡️ {safe(display(m.from_user.id))}\n'
            f'📄 {safe(reason)}\n'
            f'📆 Срок: 30 дней',
            parse_mode='HTML'
        )

        log_mod(
            'WARN',
            target,
            reason,
            m.from_user.id,
            m.chat.id
        )


# ==================================================
# ЗАМЕТКИ
# ==================================================

@bot.message_handler(
    func=lambda m: (
        m.chat.type in ('group', 'supergroup')
        and m.text
        and m.text.lower().startswith('заметка')
        and not m.text.lower().startswith('заметки')
    )
)
def add_note(m):
    if level(m.from_user.id) < 2:
        return

    if (
        is_tech(m.from_user.id)
        and not (
            is_owner(m.from_user.id)
            or is_chief(m.from_user.id)
        )
    ):
        return

    if not m.reply_to_message:
        return bot.reply_to(
            m,
            'Чтобы добавить заметку:\n'
            '1. Ответьте на сообщение игрока.\n'
            '2. Напишите <code>заметка текст</code>.\n\n'
            'Например: <code>заметка Часто нарушает правила</code>',
            parse_mode='HTML'
        )

    target = m.reply_to_message.from_user

    if not target:
        return

    note_text = m.text.partition(' ')[2].strip()

    if not note_text:
        return bot.reply_to(
            m,
            'Напишите текст после команды.\n'
            'Пример: <code>заметка Получил предупреждение</code>',
            parse_mode='HTML'
        )

    note = {
        'id': int(time.time() * 1000),
        'text': note_text,
        'author': m.from_user.id,
        'date': now()
    }

    notes.setdefault(str(target.id), []).append(note)

    save_data()

    add_log(
        'note',
        f'Заметка для {target.id}: {note_text}',
        m.from_user.id
    )

    bot.reply_to(
        m,
        '📒 <b>Заметка сохранена.</b>\n'
        'Она видна только администрации.',
        parse_mode='HTML'
    )


@bot.message_handler(
    func=lambda m: (
        m.chat.type in ('group', 'supergroup')
        and m.text
        and m.text.lower().strip() == 'заметки'
    )
)
def notes_list(m):
    if level(m.from_user.id) < 2:
        return

    if (
        is_tech(m.from_user.id)
        and not (
            is_owner(m.from_user.id)
            or is_chief(m.from_user.id)
        )
    ):
        return

    if not m.reply_to_message:
        return bot.reply_to(
            m,
            'Чтобы посмотреть заметки, ответьте на сообщение игрока командой <code>заметки</code>.',
            parse_mode='HTML'
        )

    uid = m.reply_to_message.from_user.id
    arr = notes.get(str(uid), [])

    if not arr:
        return bot.reply_to(m, '📒 У этого игрока пока нет заметок.')

    send_notes(m.chat.id, uid, 0, m.message_thread_id)


def send_notes(chatid, uid, page, thread=None):
    arr = notes.get(str(uid), [])

    if not arr:
        return

    page = max(0, min(page, len(arr) - 1))
    n = arr[page]

    k = types.InlineKeyboardMarkup(row_width=2)

    if len(arr) > 1:
        buttons = []

        if page > 0:
            buttons.append(
                types.InlineKeyboardButton(
                    '⬅️ Назад',
                    callback_data=f'n_page_{uid}_{page-1}'
                )
            )

        if page < len(arr) - 1:
            buttons.append(
                types.InlineKeyboardButton(
                    'Вперёд ➡️',
                    callback_data=f'n_page_{uid}_{page+1}'
                )
            )

        k.row(*buttons)

    k.add(
        types.InlineKeyboardButton(
            '🗑 Удалить заметку',
            callback_data=f'n_del_{uid}_{n["id"]}'
        )
    )

    bot.send_message(
        chatid,
        f'📒 <b>ЗАМЕТКА {page+1}/{len(arr)}</b>\n'
        f'━━━━━━━━━━━━━━━━━━\n'
        f'👤 Игрок: {safe(display(uid))} (<code>{uid}</code>)\n'
        f'✍️ Автор: {safe(display(n["author"]))}\n'
        f'🕒 Дата: {safe(n["date"])}\n\n'
        f'{safe(n["text"])}',
        parse_mode='HTML',
        reply_markup=k,
        message_thread_id=thread
    )


# ==================================================
# КОМАНДЫ
# ==================================================

@bot.message_handler(commands=['start'])
def start(m):
    if m.chat.type != 'private':
        return

    register(m.from_user)

    waiting_player.pop(m.from_user.id, None)
    waiting_admin.pop(m.from_user.id, None)

    show_home(m.from_user.id)


COMMANDS_TEXT = (
    '📚 <b>СПИСОК КОМАНД</b>\n'
    '━━━━━━━━━━━━━━━━━━━━\n'
    '<b>Модерация (в группе; ответом или @username):</b>\n'
    '<code>ban @user 1 день причина</code> — бан; ответом: '
    '<code>ban 1 день причина</code>; без срока — навсегда\n'
    '<code>unban @user</code> — снять бан\n'
    '<code>mute @user 2 часа причина</code> — мут; ответом: '
    '<code>mute 2 часа причина</code>\n'
    '<code>unmute @user</code> — снять мут\n'
    '<code>kick @user причина</code> — исключить\n'
    '<code>warn @user причина</code> — варн на 30 дней; ответом: '
    '<code>warn причина</code>\n'
    '<code>unwarn @user</code> — снять варны\n'
    '<code>warns</code> — свои варны; ответом/@username — варны игрока\n'
    '<code>заметка текст</code> — добавить заметку игроку (ответом)\n'
    '<code>заметки</code> — посмотреть заметки игрока (ответом)\n'
    '<code>статус</code> — статус сервера\n'
    '<code>тест</code> / <code>-тест</code> — тестовый режим\n'
    '<code>/start</code> — открыть меню бота\n'
    '<code>/cancel</code> — отменить текущее действие\n'
    '━━━━━━━━━━━━━━━━━━━━\n'
    'Игровые команды и экономика отключены.'
)


@bot.message_handler(commands=['commands', 'help'])
def help_private(m):
    if m.chat.type == 'private':
        bot.send_message(
            m.chat.id,
            COMMANDS_TEXT,
            parse_mode='HTML'
        )


@bot.message_handler(
    func=lambda m: (
        m.chat.type in ('group', 'supergroup')
        and m.text
        and m.text.lower().strip() in ('команды', 'help', 'помощь')
    )
)
def help_group(m):
    bot.reply_to(
        m,
        COMMANDS_TEXT,
        parse_mode='HTML'
    )


@bot.message_handler(
    func=lambda m: (
        m.chat.type in ('group', 'supergroup')
        and m.text
        and m.text.lower().strip() == 'статус'
    )
)
def group_status(m):
    bot.reply_to(
        m,
        '📊 ' + safe(server_status or 'Статус не установлен') +
        '\n⚙️ ' +
        ('Техобслуживание' if maintenance else 'Работа') +
        ' | ' +
        ('Сон' if sleeping else 'Активен')
    )


# ==================================================
# ЛИЧНЫЕ СООБЩЕНИЯ И ОБРАЩЕНИЯ
# ==================================================

@bot.message_handler(
    chat_types=['private'],
    content_types=[
        'text', 'photo', 'video', 'document',
        'audio', 'voice', 'sticker', 'animation',
        'video_note', 'contact', 'location'
    ]
)
def private_inbox(m):
    uid = m.from_user.id

    register(m.from_user)

    if outage_enabled and outage_until > time.time():
        if not full_access(uid):
            return

    if (
        full_access(uid)
        and m.content_type == 'text'
        and uid in waiting_admin
    ):
        handle_admin_input(m)
        return

    if uid not in waiting_player:
        return

    category = waiting_player[uid]
    content = m.text or m.caption or '[Вложение]'

    if category == 'appeal_type':
        waiting_player[uid] = 'appeal_reason:' + content

        bot.send_message(
            uid,
            '✍️ Теперь напишите причину апелляции и объясните, почему наказание нужно пересмотреть.'
        )

        return

    if category.startswith('appeal_reason:'):
        punishment = category.split(':', 1)[1]

        appeal_id = str(int(time.time() * 1000))

        appeals[appeal_id] = {
            'user': uid,
            'text': (
                'Наказание: ' + punishment +
                '\nПричина: ' + content
            ),
            'date': now(),
            'status': 'pending'
        }

        k = types.InlineKeyboardMarkup()

        k.add(
            types.InlineKeyboardButton(
                '✅ Принять',
                callback_data=f'ap_ok_{appeal_id}'
            ),
            types.InlineKeyboardButton(
                '❌ Отклонить',
                callback_data=f'ap_no_{appeal_id}'
            )
        )

        try:
            bot.send_message(
                ADMIN_CHAT_ID,
                f'⚖️ <b>АПЕЛЛЯЦИЯ #{appeal_id}</b>\n'
                f'👤 {safe(display(uid))} (<code>{uid}</code>)\n'
                f'🕒 {now()}\n\n'
                f'{safe(appeals[appeal_id]["text"])}',
                parse_mode='HTML',
                reply_markup=k,
                message_thread_id=COMPLAINTS_TOPIC_ID
            )

            bot.send_message(
                uid,
                '✅ Апелляция отправлена администрации.'
            )

        except Exception as e:
            bot.send_message(
                uid,
                '⚠️ Не удалось отправить: ' + safe(str(e)[:150])
            )

        waiting_player.pop(uid, None)
        save_data()

        staff_ping(
            f'Новая апелляция от {safe(display(uid))} (<code>{uid}</code>)'
        )

        return

    if time.time() - last_submission.get(uid, 0) < 30:
        return bot.send_message(
            uid,
            '⏳ Подождите 30 секунд перед следующим обращением.'
        )

    last_submission[uid] = time.time()

    footer = (
        '━━━━━━━━━━━━\n'
        f'👤 {safe(display(uid))}\n'
        f'🆔 <code>{uid}</code>\n'
        f'🕒 {now()}'
    )

    try:
        if m.content_type == 'text':
            bot.send_message(
                ADMIN_CHAT_ID,
                f'📨 <b>{safe(category)}</b>\n'
                f'{safe(content)}\n\n{footer}',
                parse_mode='HTML',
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
                f'📨 {safe(category)}\n{footer}',
                parse_mode='HTML',
                message_thread_id=COMPLAINTS_TOPIC_ID
            )

        bot.send_message(
            uid,
            '✅ Обращение передано администрации. Ожидайте ответа.',
            reply_markup=player_kb()
        )

        staff_ping(
            f'Новое обращение: {safe(category)} от '
            f'{safe(display(uid))} (<code>{uid}</code>)'
        )

    except Exception as e:
        bot.send_message(
            uid,
            '❌ Не удалось передать обращение: ' + safe(str(e)[:180])
        )

    waiting_player.pop(uid, None)
    save_data()


# ==================================================
# ОБРАБОТКА ВВОДА АДМИНИСТРАЦИИ
# ==================================================

def handle_admin_input(m):
    uid = m.from_user.id
    task = waiting_admin.pop(uid, None)
    text = m.text.strip()

    global server_status
    global player_rules

    if task == 'status':
        server_status = text
        bot.send_message(uid, '✅ Статус сервера обновлён.')

    elif task == 'rules':
        player_rules = text
        bot.send_message(uid, '✅ Правила игроков обновлены.')

    elif task and task.startswith('role_'):
        action, role = task[5:].split('_', 1)

        target = int(text) if text.isdigit() else None

        if target is None:
            uname = text.lstrip('@').lower()

            target = next(
                (
                    int(x)
                    for x, d in users.items()
                    if (d.get('username') or '').lower() == uname
                ),
                None
            )

        if target is None:
            return bot.send_message(
                uid,
                '❌ Пользователь не найден.\n'
                'Он должен хотя бы раз написать боту или появиться в чате.'
            )

        bucket = {
            'admin': admins,
            'chief': chiefs,
            'tech': techs
        }[role]

        if target == OWNER_ID and role != 'tech':
            return bot.send_message(
                uid,
                '⛔ Владельцу нельзя менять эту роль.'
            )

        forced = (
            FORCED_CHIEFS if role == 'chief'
            else FORCED_ADMINS if role == 'admin'
            else FORCED_TECHS
        )

        if action == 'del' and target in forced:
            return bot.send_message(
                uid,
                '⛔ Эта роль закреплена в настройках бота.'
            )

        if action == 'add':
            bucket.add(target)
        else:
            bucket.discard(target)

        save_data()

        staff_ping(
            f'Изменение состава: {role} {action} — '
            f'<code>{target}</code>, инициатор {safe(display(uid))}'
        )

        bot.send_message(uid, '✅ Роль обновлена.')

    elif task == 'note_search':
        target = int(text) if text.isdigit() else None

        if target:
            send_notes(uid, target, 0)
        else:
            bot.send_message(uid, 'Введите числовой ID.')

    else:
        bot.send_message(
            uid,
            'Действие отменено или не распознано.'
        )

    save_data()
    show_home(uid)


# ==================================================
# ОТВЕТЫ АДМИНИСТРАЦИИ ИЗ ТЕМЫ
# ==================================================

@bot.message_handler(
    func=lambda m: m.chat.id == ADMIN_CHAT_ID,
    content_types=[
        'text', 'photo', 'video', 'document',
        'audio', 'voice', 'sticker', 'animation'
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
        or ''
    )

    match = re.search(r'🆔\s*(\d+)', source)

    if not match:
        return

    target = int(match.group(1))

    try:
        bot.copy_message(
            target,
            m.chat.id,
            m.message_id
        )

        bot.reply_to(
            m,
            '✉️ Ответ доставлен игроку в личные сообщения.'
        )

    except Exception as e:
        bot.reply_to(
            m,
            '❌ Не удалось доставить ответ: ' + safe(str(e)[:180])
        )


# ==================================================
# КНОПКИ
# ==================================================

@bot.callback_query_handler(func=lambda c: True)
def callbacks(c):
    global maintenance
    global sleeping
    global moderation
    global outage_until
    global outage_enabled

    uid = c.from_user.id
    data = c.data

    register(c.from_user)

    # Эту кнопку можно нажать даже во время активного сбоя.
    if data == 'toggle_outage':
        if not is_owner(uid):
            return bot.answer_callback_query(
                c.id,
                'Только владелец может менять эту настройку.',
                show_alert=True
            )

        outage_enabled = not outage_enabled

        if not outage_enabled:
            outage_until = 0

        save_data()

        bot.answer_callback_query(
            c.id,
            'Режим поломки ' +
            ('включён.' if outage_enabled else 'выключен.')
        )

        try:
            bot.edit_message_reply_markup(
                c.message.chat.id,
                c.message.message_id,
                reply_markup=settings_kb(uid)
            )
        except Exception:
            pass

        bot.send_message(
            uid,
            '💀 <b>РЕЖИМ ПОЛОМКИ</b>\n\n'
            + (
                '🟢 Режим включён.\n'
                'Теперь при подходящем действии может произойти случайный сбой с шансом 9%.'
                if outage_enabled
                else '🔴 Режим выключен.\n'
                'Случайные сбои больше не запускаются.'
            ),
            parse_mode='HTML'
        )

        return

    # Во время сбоя остальные кнопки временно не работают.
    if outage_enabled and outage_until > time.time():
        try:
            bot.answer_callback_query(
                c.id,
                '💀 Бот временно недоступен. Ожидайте восстановления.',
                show_alert=True
            )
        except Exception:
            pass

        return

    # Случайная поломка при нажатии кнопки.
    if outage_enabled and random.random() < OUTAGE_CHANCE:
        outage_until = int(time.time()) + OUTAGE_SECONDS
        save_data()

        try:
            with open(BSOD_FILE, 'rb') as photo:
                bot.send_photo(
                    c.message.chat.id,
                    photo
                )

        except Exception as e:
            print('BSOD callback photo failed:', e)

            try:
                bot.send_message(
                    c.message.chat.id,
                    '🖥️ Системный сбой.'
                )
            except Exception:
                pass

        try:
            bot.answer_callback_query(
                c.id,
                'Сбой системы',
                show_alert=True
            )
        except Exception:
            pass

        return

    try:
        bot.answer_callback_query(c.id)
    except Exception:
        pass

    # Апелляции
    if data.startswith('ap_'):
        if not full_access(uid):
            return

        _, decision, aid = data.split('_', 2)

        a = appeals.get(aid)

        if not a or a.get('status') != 'pending':
            return bot.answer_callback_query(
                c.id,
                'Уже обработано',
                show_alert=True
            )

        a['status'] = (
            'accepted' if decision == 'ok'
            else 'rejected'
        )

        a['moderator'] = uid
        a['processed'] = now()

        save_data()

        try:
            bot.send_message(
                a['user'],
                '⚖️ Апелляция ' +
                ('принята' if decision == 'ok' else 'отклонена') +
                '.'
            )
        except Exception:
            pass

        try:
            bot.edit_message_reply_markup(
                c.message.chat.id,
                c.message.message_id,
                reply_markup=None
            )
        except Exception:
            pass

        add_log(
            'appeal',
            f'{aid} {a["status"]}',
            uid
        )

        return

    # Страницы заметок
    if data.startswith('n_page_'):
        if not can_mod(uid):
            return

        _, _, target, page = data.split('_')

        send_notes(
            c.message.chat.id,
            int(target),
            int(page),
            c.message.message_thread_id
        )

        return

    # Удаление заметки
    if data.startswith('n_del_'):
        if not can_mod(uid):
            return

        _, _, target, nid = data.split('_', 3)

        target = int(target)

        arr = notes.get(str(target), [])

        arr[:] = [
            n for n in arr
            if str(n['id']) != nid
        ]

        if not arr:
            notes.pop(str(target), None)

        save_data()

        try:
            bot.edit_message_reply_markup(
                c.message.chat.id,
                c.message.message_id,
                reply_markup=None
            )
        except Exception:
            pass

        bot.send_message(
            c.message.chat.id,
            '🗑 Заметка удалена.'
        )

        return

    # Меню игроков
    if data.startswith('p_'):
        if full_access(uid) and data not in (
            'p_staff',
            'p_commands'
        ):
            return bot.answer_callback_query(
                c.id,
                'Этот раздел предназначен для игроков.',
                show_alert=True
            )

        if data == 'p_staff':
            bot.send_message(
                uid,
                staff_text(),
                parse_mode='HTML'
            )
            return

        if data == 'p_commands':
            bot.send_message(
                uid,
                COMMANDS_TEXT,
                parse_mode='HTML'
            )
            return

        if data == 'p_rules':
            bot.send_message(
                uid,
                player_rules or DEFAULT_RULES,
                parse_mode='HTML'
            )
            return

        if data == 'p_appeal':
            waiting_player[uid] = 'appeal_type'

            bot.send_message(
                uid,
                '⚖️ <b>Апелляция</b>\n\n'
                'Напишите, какое наказание хотите обжаловать: '
                'бан, мут, варн или другое.',
                parse_mode='HTML'
            )

            return

        categories = {
            'p_complaint': 'ЖАЛОБА',
            'p_question': 'ВОПРОС',
            'p_idea': 'ИДЕЯ'
        }

        waiting_player[uid] = categories.get(
            data,
            'ОБРАЩЕНИЕ'
        )

        bot.send_message(
            uid,
            '✍️ Напишите сообщение одним текстом.\n'
            'Оно будет передано администрации.'
        )

        return

    if not full_access(uid):
        return bot.answer_callback_query(
            c.id,
            'Недостаточно прав.',
            show_alert=True
        )

    if data == 'home':
        show_home(uid)

    elif data == 'a_staff':
        if not can_staff(uid):
            return

        bot.send_message(
            uid,
            '👥 <b>УПРАВЛЕНИЕ ПЕРСОНАЛОМ</b>\n'
            'Здесь можно добавлять и снимать роли.',
            parse_mode='HTML',
            reply_markup=staff_kb()
        )

    elif data == 'staff_show':
        bot.send_message(
            uid,
            staff_text(),
            parse_mode='HTML'
        )

    elif data.startswith('role_'):
        if not can_staff(uid):
            return

        waiting_admin[uid] = data

        bot.send_message(
            uid,
            'Отправьте @username или числовой ID пользователя.\n'
            'Он должен быть известен боту.'
        )

    elif data == 'a_logs':
        bot.send_message(
            uid,
            '📋 <b>ПОСЛЕДНИЕ ДЕЙСТВИЯ</b>\n\n' +
            (
                '\n'.join(
                    f'{x.get("time")} | '
                    f'{x.get("category")} | '
                    f'{safe(x.get("text", ""))}'
                    for x in action_logs[-30:]
                )
                or 'Лог пуст.'
            ),
            parse_mode='HTML',
            reply_markup=admin_kb(uid)
        )

    elif data == 'a_restrictions':
        bot.send_message(
            uid,
            '🔇 <b>ОГРАНИЧЕНИЯ</b>\n\n' +
            (
                '\n'.join(
                    f'{key}: {safe(v)}'
                    for key, v in restrictions.items()
                )
                or 'Нет активных записей.'
            ),
            parse_mode='HTML'
        )

    elif data == 'a_settings':
        bot.send_message(
            uid,
            '🛠 <b>НАСТРОЙКИ БОТА</b>\n'
            'Выберите, что хотите изменить:',
            parse_mode='HTML',
            reply_markup=settings_kb(uid)
        )

    elif data == 'toggle_maintenance' and (
        is_owner(uid) or is_chief(uid) or is_tech(uid)
    ):
        maintenance = not maintenance
        save_data()

        bot.send_message(
            uid,
            '🛠 Техобслуживание ' +
            ('включено.' if maintenance else 'выключено.'),
            reply_markup=settings_kb(uid)
        )

    elif data == 'toggle_sleep' and (
        is_owner(uid) or is_chief(uid) or is_tech(uid)
    ):
        sleeping = not sleeping
        save_data()

        bot.send_message(
            uid,
            '💤 Спящий режим ' +
            ('включён.' if sleeping else 'выключен.'),
            reply_markup=settings_kb(uid)
        )

    elif data == 'toggle_mod' and (
        is_owner(uid) or is_chief(uid) or is_tech(uid)
    ):
        moderation = not moderation
        save_data()

        bot.send_message(
            uid,
            '⚖️ Модерация ' +
            ('включена.' if moderation else 'выключена.'),
            reply_markup=settings_kb(uid)
        )

    elif data == 'a_status':
        waiting_admin[uid] = 'status'

        bot.send_message(
            uid,
            '📊 Отправьте новый статус сервера.'
        )

    elif data == 'a_rules':
        waiting_admin[uid] = 'rules'

        bot.send_message(
            uid,
            '📜 Отправьте новые правила для игроков.\n'
            'Для отмены используйте /cancel.'
        )

    elif data == 'a_notes_help':
        bot.send_message(
            uid,
            '📒 <b>КАК РАБОТАТЬ С ЗАМЕТКАМИ</b>\n'
            '━━━━━━━━━━━━━━━━━━\n'
            'Заметки — это внутренняя информация об игроке. '
            'Игрок их не видит.\n\n'
            '📝 <b>Добавить заметку</b>\n'
            '1. Найдите сообщение нужного игрока в группе.\n'
            '2. Нажмите «Ответить» на это сообщение.\n'
            '3. Напишите команду и текст:\n'
            '<code>заметка Часто нарушает правила</code>\n\n'
            '📚 <b>Посмотреть заметки</b>\n'
            'Ответьте на сообщение игрока командой:\n'
            '<code>заметки</code>\n\n'
            '🗑 <b>Удалить заметку</b>\n'
            'Откройте список и нажмите кнопку удаления под нужной записью.\n\n'
            '⚠️ Заметки доступны администраторам и старшей администрации.',
            parse_mode='HTML'
        )

    elif data == 'a_commands':
        bot.send_message(
            uid,
            COMMANDS_TEXT,
            parse_mode='HTML'
        )

    elif data == 'a_adminrules':
        bot.send_message(
            uid,
            ADMIN_RULES,
            parse_mode='HTML'
        )


# ==================================================
# ОТМЕНА ДЕЙСТВИЙ
# ==================================================

@bot.message_handler(commands=['cancel'])
def cancel(m):
    waiting_admin.pop(m.from_user.id, None)
    waiting_player.pop(m.from_user.id, None)

    bot.reply_to(
        m,
        '✅ Текущее действие отменено.'
    )


# ==================================================
# ТЕСТОВЫЙ РЕЖИМ
# ==================================================

@bot.message_handler(
    func=lambda m: (
        m.chat.type in ('group', 'supergroup')
        and m.text
        and m.text.lower().strip() in ('тест', '-тест')
    )
)
def test_mode_cmd(m):
    if not (
        is_owner(m.from_user.id)
        or is_tech(m.from_user.id)
    ):
        return

    if m.text.strip() == 'тест':
        test_chats.add(m.chat.id)

        bot.reply_to(
            m,
            '🧪 Тестовый режим включён.'
        )

    else:
        test_chats.discard(m.chat.id)

        bot.reply_to(
            m,
            '🧪 Тестовый режим выключен.'
        )

    save_data()


# ==================================================
# FLASK / ЗАПУСК
# ==================================================

@app.route('/')
def home():
    return 'Bot is running.'


def run_web():
    app.run(
        host='0.0.0.0',
        port=int(os.environ.get('PORT', 8080))
    )


def main():
    load_data()

    logging.getLogger('werkzeug').setLevel(logging.ERROR)

    Thread(
        target=run_web,
        daemon=True
    ).start()

    try:
        bot.remove_webhook()
    except Exception as e:
        print('Webhook cleanup warning:', e)

    print(
        'Bot started; game/economy features disabled; data loaded.'
    )

    bot.infinity_polling(
        timeout=20,
        long_polling_timeout=10,
        skip_pending=True
    )


if __name__ == '__main__':
    main()
