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
test_chats = set()

maintenance = False
sleeping = False
moderation = True

server_status = ''

outage_until = 0
outage_enabled = False

legacy = {}


# ==================================================
# ПРАВИЛА
# ==================================================

# Эти правила неизменяемы через интерфейс бота.
# Изменить их можно только вручную в исходном коде.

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
7. Не злоупотребляйте заметками и служебными инструментами.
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
    return level(uid) >= 2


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
    return level(uid) >= 2


def display(uid):
    d = users.get(str(uid), {})

    username = d.get('username')

    if username:
        return '@' + username

    return (
        FORCED_NAMES.get(uid)
        or d.get('name')
        or str(uid)
    )


def register(u):
    if not u:
        return

    users[str(u.id)] = {
        'name': u.full_name,
        'username': u.username,
        'seen': now()
    }


def get_player_rules():
    return DEFAULT_RULES


# ==================================================
# СОХРАНЕНИЕ ДАННЫХ
# ==================================================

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

            'outage_until': outage_until,
            'outage_enabled': outage_enabled
        }

        # Сохраняем старые данные экономики,
        # если они были в прежней версии файла.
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
    global legacy
    global outage_until
    global outage_enabled

    admins.update(FORCED_ADMINS)
    chiefs.update(FORCED_CHIEFS)
    techs.update(FORCED_TECHS)
    techs.add(OWNER_ID)

    if not os.path.exists(DATA_FILE):
        save_data()
        return

    try:
        with open(DATA_FILE, encoding='utf-8') as f:
            d = json.load(f)

        legacy = d.copy()

        moderators.update(map(int, d.get('moderators', [])))
        admins.update(map(int, d.get('admins', [])))
        chiefs.update(map(int, d.get('chiefs', [])))
        techs.update(map(int, d.get('techs', [])))

        # Закреплённые роли всегда восстанавливаются.
        admins.update(FORCED_ADMINS)
        chiefs.update(FORCED_CHIEFS)
        techs.update(FORCED_TECHS)
        techs.add(OWNER_ID)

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

        outage_until = int(d.get('outage_until', 0))
        outage_enabled = bool(d.get('outage_enabled', False))

        # Старые изменяемые правила игнорируются.
        save_data()

    except Exception as e:
        print('load error:', e)


def add_log(category, text, actor=None):
    action_logs.append({
        'time': now(),
        'category': category,
        'text': str(text),
        'actor': actor
    })

    del action_logs[:-500]
    save_data()


# ==================================================
# РОЛИ И УРОВНИ
# ==================================================

def get_role(uid):
    roles = {
        5: 'Главный создатель',
        4: 'Овнер бота',
        3: 'Техотдел',
        2: 'Администратор',
        1: 'Модератор'
    }

    return roles.get(level(uid), 'Игрок')


def set_level(uid, new_level):
    moderators.discard(uid)
    admins.discard(uid)
    chiefs.discard(uid)
    techs.discard(uid)

    if new_level == 1:
        moderators.add(uid)
    elif new_level == 2:
        admins.add(uid)
    elif new_level == 3:
        techs.add(uid)
    elif new_level == 4:
        # Четвёртый уровень зарезервирован за владельцем.
        if uid != OWNER_ID:
            return False
        techs.add(uid)
    elif new_level == 5:
        chiefs.add(uid)

    return True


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


def find_user_id(value):
    value = value.strip()

    if value.isdigit():
        return int(value)

    username = value.lstrip('@').lower()

    for uid, data in users.items():
        if (data.get('username') or '').lower() == username:
            return int(uid)

    return None


def role_change_allowed(actor, target, new_level):
    actor_level = level(actor)
    target_level = level(target)

    if actor_level < 4:
        return False, 'Изменять роли могут только овнер и главный создатель.'

    if target == OWNER_ID:
        return False, 'Нельзя изменять роль владельца бота.'

    if target in FORCED_CHIEFS:
        return False, 'Этот главный создатель закреплён в настройках.'

    if target_level >= actor_level:
        return False, 'Нельзя изменять роль сотрудника своего или более высокого уровня.'

    if new_level >= actor_level:
        return False, 'Нельзя назначить уровень равный вашему или выше.'

    if new_level == 4:
        return False, 'Четвёртый уровень закреплён за владельцем бота.'

    if new_level == 5 and not is_chief(actor):
        return False, 'Назначать главных создателей может только главный создатель.'

    return True, ''


def change_staff_level(actor, target, new_level):
    allowed, reason = role_change_allowed(
        actor,
        target,
        new_level
    )

    if not allowed:
        return False, reason

    if new_level == 0:
        moderators.discard(target)
        admins.discard(target)
        techs.discard(target)
        chiefs.discard(target)
    else:
        if not set_level(target, new_level):
            return False, 'Не удалось изменить роль.'

    save_data()

    add_log(
        'staff',
        f'{display(target)} ({target}): уровень изменён на {new_level}',
        actor
    )

    staff_ping(
        f'👥 Изменение персонала\n'
        f'👤 Пользователь: {safe(display(target))} (<code>{target}</code>)\n'
        f'📊 Новый уровень: {new_level}\n'
        f'🛡 Инициатор: {safe(display(actor))}'
    )

    return True, 'Роль успешно обновлена.'


# ==================================================
# КЛАВИАТУРЫ
# ==================================================

def player_kb():
    k = types.InlineKeyboardMarkup(row_width=2)

    k.add(
        types.InlineKeyboardButton('👥 Стафф', callback_data='p_staff'),
        types.InlineKeyboardButton('📜 Правила', callback_data='p_rules')
    )

    k.add(
        types.InlineKeyboardButton('⚖️ Апелляция', callback_data='p_appeal'),
        types.InlineKeyboardButton('📚 Команды', callback_data='p_commands')
    )

    return k


def admin_kb(uid):
    k = types.InlineKeyboardMarkup(row_width=2)

    k.add(
        types.InlineKeyboardButton('👥 Персонал', callback_data='a_staff'),
        types.InlineKeyboardButton('📋 Логи', callback_data='a_logs')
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
            '👑' if is_owner(uid) or is_chief(uid)
            else '🛡️' if uid in admins
            else '🖥️' if uid in techs
            else '🔰'
        )

        text = (
            f'⚙️ <b>ЦЕНТР УПРАВЛЕНИЯ</b>\n'
            f'━━━━━━━━━━━━━━━━━━━━\n'
            f'👤 {safe(display(uid))} | {icon} <b>{role}</b>\n'
            f'📊 Уровень: <b>{level(uid)}/5</b>\n'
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
            'Здесь можно посмотреть персонал, правила, '
            'команды бота или подать апелляцию.\n\n'
            'Выберите нужный раздел:',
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
        r'^(ban|mute|kick|unban|unmute|warn|unwarn|warns|promote|demote)\b',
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
# ПОВЫШЕНИЕ И ПОНИЖЕНИЕ
# ==================================================

@bot.message_handler(
    func=lambda m: (
        m.chat.type in ('group', 'supergroup')
        and m.text
        and re.match(r'^(promote|demote)\b', m.text.strip(), re.I)
    )
)
def staff_level_commands(m):
    actor = m.from_user.id
    register(m.from_user)

    if not can_staff(actor):
        return bot.reply_to(
            m,
            '⛔ Повышать и понижать персонал могут только овнер и главный создатель.'
        )

    parts = m.text.strip().split()

    command = parts[0].lower()

    if m.reply_to_message and m.reply_to_message.from_user:
        target = m.reply_to_message.from_user.id
        level_arg_index = 1
    else:
        if len(parts) < 3:
            return bot.reply_to(
                m,
                '📌 Формат:\n'
                '<code>promote @username 2</code>\n'
                '<code>demote @username 1</code>\n\n'
                'Также можно ответить на сообщение:\n'
                '<code>promote 2</code>\n'
                '<code>demote 1</code>',
                parse_mode='HTML'
            )

        target = find_user_id(parts[1])
        level_arg_index = 2

    if target is None:
        return bot.reply_to(
            m,
            '❌ Пользователь не найден. Используйте ID или известный боту @username.'
        )

    if len(parts) <= level_arg_index:
        return bot.reply_to(
            m,
            '❌ Укажите уровень от 0 до 5.'
        )

    try:
        new_level = int(parts[level_arg_index])
    except ValueError:
        return bot.reply_to(m, '❌ Уровень должен быть числом от 0 до 5.')

    if command == 'promote' and new_level == 0:
        return bot.reply_to(
            m,
            '❌ Для снятия роли используйте demote.'
        )

    if command == 'demote' and new_level >= level(target):
        return bot.reply_to(
            m,
            '❌ При понижении новый уровень должен быть ниже текущего.'
        )

    if not 0 <= new_level <= 5:
        return bot.reply_to(
            m,
            '❌ Допустимые уровни: от 0 до 5.'
        )

    old_level = level(target)

    if command == 'promote' and new_level <= old_level:
        return bot.reply_to(
            m,
            f'❌ Текущий уровень пользователя: {old_level}. Для повышения укажите уровень выше.'
        )

    if command == 'demote' and new_level >= old_level:
        return bot.reply_to(
            m,
            f'❌ Текущий уровень пользователя: {old_level}. Для понижения укажите уровень ниже.'
        )

    success, message = change_staff_level(
        actor,
        target,
        new_level
    )

    if not success:
        return bot.reply_to(m, '⛔ ' + message)

    bot.reply_to(
        m,
        f'✅ <b>УРОВЕНЬ ИЗМЕНЁН</b>\n'
        f'👤 Пользователь: {safe(display(target))}\n'
        f'📊 Было: {old_level}/5\n'
        f'📊 Стало: {new_level}/5\n'
        f'🏷 Роль: {safe(get_role(target))}',
        parse_mode='HTML'
    )

    try:
        bot.send_message(
            target,
            f'🔔 Ваша роль была изменена.\n'
            f'Новый уровень: {new_level}/5 — {safe(get_role(target))}',
            parse_mode='HTML'
        )
    except Exception:
        pass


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
        if level(m.from_user.id) < 2:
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

        if cmd == 'unwarn' and level(m.from_user.id) < 2:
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

        if protected(target) and level(m.from_user.id) <= level(target):
            return bot.reply_to(
                m,
                '⛔ Нельзя применять действие к сотруднику равного или более высокого уровня.'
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
        if level(m.from_user.id) < 2:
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

        if protected(target) and level(m.from_user.id) <= level(target):
            return bot.reply_to(
                m,
                '⛔ Нельзя кикать сотрудника равного или более высокого уровня.'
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

        if protected(target) and level(m.from_user.id) <= level(target):
            return bot.reply_to(
                m,
                '⛔ Нельзя наказать сотрудника равного или более высокого уровня.'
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
        if level(m.from_user.id) < 2:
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

        if protected(target) and level(m.from_user.id) <= level(target):
            return bot.reply_to(
                m,
                '⛔ Нельзя выдавать варн сотруднику равного или более высокого уровня.'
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
# УЛУЧШЕННЫЕ ЗАМЕТКИ
# ==================================================

def can_manage_notes(uid):
    return level(uid) >= 2


def send_notes(chatid, uid, page=0, thread=None):
    arr = notes.get(str(uid), [])

    if not arr:
        bot.send_message(
            chatid,
            f'📒 У игрока {safe(display(uid))} заметок нет.',
            message_thread_id=thread
        )
        return

    # Старые записи без ID получают ID автоматически.
    changed = False

    for n in arr:
        if 'id' not in n:
            n['id'] = int(time.time() * 1000000) + random.randint(1, 999)
            changed = True

    if changed:
        save_data()

    page = max(0, min(page, len(arr) - 1))
    n = arr[page]

    k = types.InlineKeyboardMarkup(row_width=2)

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

    if buttons:
        k.row(*buttons)

    k.add(
        types.InlineKeyboardButton(
            '🗑 Удалить эту заметку',
            callback_data=f'n_del_{uid}_{n["id"]}'
        )
    )

    k.add(
        types.InlineKeyboardButton(
            '❌ Удалить все заметки',
            callback_data=f'n_delall_{uid}'
        )
    )

    bot.send_message(
        chatid,
        f'📒 <b>ЗАМЕТКИ ИГРОКА</b>\n'
        f'━━━━━━━━━━━━━━━━━━\n'
        f'👤 Игрок: {safe(display(uid))} (<code>{uid}</code>)\n'
        f'📄 Запись: {page+1}/{len(arr)}\n'
        f'━━━━━━━━━━━━━━━━━━\n'
        f'✍️ Автор: {safe(display(n.get("author", 0)))}\n'
        f'🕒 Дата: {safe(n.get("date", "Неизвестно"))}\n\n'
        f'{safe(n.get("text", ""))}',
        parse_mode='HTML',
        reply_markup=k,
        message_thread_id=thread
    )


@bot.message_handler(
    func=lambda m: (
        m.chat.type in ('group', 'supergroup')
        and m.text
        and m.text.lower().startswith('заметка')
        and not m.text.lower().startswith('заметки')
    )
)
def add_note(m):
    if not can_manage_notes(m.from_user.id):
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

    if not target or target.is_bot:
        return bot.reply_to(m, '❌ Нельзя добавить заметку этому пользователю.')

    note_text = m.text.partition(' ')[2].strip()

    if not note_text:
        return bot.reply_to(
            m,
            'Напишите текст после команды.\n'
            'Пример: <code>заметка Получил предупреждение</code>',
            parse_mode='HTML'
        )

    register(target)

    note = {
        'id': int(time.time() * 1000000),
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
    if not can_manage_notes(m.from_user.id):
        return

    if not m.reply_to_message:
        return bot.reply_to(
            m,
            'Чтобы посмотреть заметки, ответьте на сообщение игрока командой <code>заметки</code>.',
            parse_mode='HTML'
        )

    target = m.reply_to_message.from_user

    if not target:
        return

    send_notes(
        m.chat.id,
        target.id,
        0,
        m.message_thread_id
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
    '<code>ban @user 1 день причина</code> — бан; без срока навсегда\n'
    '<code>unban @user</code> — снять бан\n'
    '<code>mute @user 2 часа причина</code> — мут\n'
    '<code>unmute @user</code> — снять мут\n'
    '<code>kick @user причина</code> — исключить\n'
    '<code>warn @user причина</code> — варн на 30 дней\n'
    '<code>unwarn @user</code> — снять варны\n'
    '<code>warns</code> — свои варны; ответом — варны игрока\n'
    '<code>заметка текст</code> — добавить заметку (ответом)\n'
    '<code>заметки</code> — посмотреть заметки (ответом)\n'
    '<code>статус</code> — статус сервера\n'
    '<code>тест</code> / <code>-тест</code> — тестовый режим\n'
    '<code>/start</code> — открыть меню бота\n'
    '<code>/cancel</code> — отменить текущее действие\n'
    '━━━━━━━━━━━━━━━━━━━━\n'
    '<b>Управление персоналом:</b>\n'
    '<code>promote @user 2</code> — повысить до уровня 2\n'
    '<code>demote @user 1</code> — понизить до уровня 1\n'
    'При ответе на сообщение можно писать только уровень.\n'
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
# ЛИЧНЫЕ СООБЩЕНИЯ И АПЕЛЛЯЦИИ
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

    if full_access(uid) and m.content_type == 'text' and uid in waiting_admin:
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


# ==================================================
# ОБРАБОТКА ВВОДА АДМИНИСТРАЦИИ
# ==================================================

def handle_admin_input(m):
    uid = m.from_user.id
    task = waiting_admin.pop(uid, None)
    text = m.text.strip()

    global server_status

    if task == 'status':
        server_status = text
        bot.send_message(uid, '✅ Статус сервера обновлён.')

    elif task == 'rules':
        # Старые запросы на изменение правил больше не работают.
        bot.send_message(
            uid,
            '⛔ Правила игроков неизменяемы через меню бота.'
        )

    elif task and task.startswith('role_'):
        if not can_staff(uid):
            return bot.send_message(uid, '⛔ Недостаточно прав.')

        action, role = task[5:].split('_', 1)

        target = find_user_id(text)

        if target is None:
            return bot.send_message(
                uid,
                '❌ Пользователь не найден.\n'
                'Он должен хотя бы раз написать боту или появиться в чате.'
            )

        role_levels = {
            'admin': 2,
            'chief': 5,
            'tech': 3
        }

        new_level = role_levels.get(role)

        if action == 'del':
            new_level = max(0, level(target) - 1)

        success, result = change_staff_level(
            uid,
            target,
            new_level
        )

        bot.send_message(
            uid,
            ('✅ ' if success else '⛔ ') + result
        )

    elif task == 'note_search':
        target = find_user_id(text)

        if target:
            send_notes(uid, target, 0)
        else:
            bot.send_message(uid, 'Введите числовой ID или известный @username.')

    else:
        bot.send_message(
            uid,
            'Действие отменено или не распознано.'
        )

    save_data()
    show_home(uid)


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
        if not can_manage_notes(uid):
            return bot.answer_callback_query(
                c.id,
                'Недостаточно прав.',
                show_alert=True
            )

        _, _, target, page = data.split('_')

        send_notes(
            c.message.chat.id,
            int(target),
            int(page),
            c.message.message_thread_id
        )

        return

    # Удаление одной заметки
    if data.startswith('n_del_') and not data.startswith('n_delall_'):
        if not can_manage_notes(uid):
            return bot.answer_callback_query(
                c.id,
                'Недостаточно прав.',
                show_alert=True
            )

        _, _, target, nid = data.split('_', 3)

        target = int(target)
        arr = notes.get(str(target), [])

        old_count = len(arr)

        arr[:] = [
            n for n in arr
            if str(n.get('id')) != nid
        ]

        if not arr:
            notes.pop(str(target), None)

        if len(arr) == old_count:
            return bot.answer_callback_query(
                c.id,
                'Заметка уже удалена.',
                show_alert=True
            )

        save_data()

        add_log(
            'note',
            f'Удалена заметка пользователя {target}',
            uid
        )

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

    # Удаление всех заметок
    if data.startswith('n_delall_'):
        if not can_manage_notes(uid):
            return bot.answer_callback_query(
                c.id,
                'Недостаточно прав.',
                show_alert=True
            )

        target = int(data.split('_')[-1])

        if str(target) not in notes:
            return bot.answer_callback_query(
                c.id,
                'Заметок уже нет.',
                show_alert=True
            )

        notes.pop(str(target), None)
        save_data()

        add_log(
            'note',
            f'Удалены все заметки пользователя {target}',
            uid
        )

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
            '🗑 Все заметки пользователя удалены.'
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
                get_player_rules(),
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
            return bot.answer_callback_query(
                c.id,
                'Управление персоналом доступно овнеру и главному создателю.',
                show_alert=True
            )

        bot.send_message(
            uid,
            '👥 <b>УПРАВЛЕНИЕ ПЕРСОНАЛОМ</b>\n'
            'Здесь можно добавлять и снимать роли.\n\n'
            'Для точного изменения уровня используйте команды '
            '<code>promote</code> и <code>demote</code> в группе.',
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
            return bot.answer_callback_query(
                c.id,
                'Недостаточно прав.',
                show_alert=True
            )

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
        bot.send_message(
            uid,
            '📜 <b>ПРАВИЛА ИГРОКОВ</b>\n\n'
            'Правила неизменяемы через меню бота.',
            parse_mode='HTML'
        )

        bot.send_message(
            uid,
            get_player_rules(),
            parse_mode='HTML'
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
            '❌ <b>Удалить все заметки</b>\n'
            'Используйте кнопку «Удалить все заметки».\n\n'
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
        'Bot started; 5 staff levels enabled; '
        'complaints/questions/ideas removed; '
        'player rules locked; data loaded.'
    )

    bot.infinity_polling(
        timeout=20,
        long_polling_timeout=10,
        skip_pending=True
    )


if __name__ == '__main__':
    main()
