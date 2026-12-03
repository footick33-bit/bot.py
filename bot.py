import os
import re
import json
import html
import time
import logging
import random

from collections import defaultdict, deque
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
    raise RuntimeError('BOT_TOKEN не задан в Render')

OWNER_ID = 5267430956
OWNER_USERNAME = '@BB_narratives'

ADMIN_CHAT_ID = -1004362249784
COMPLAINTS_TOPIC_ID = 936

# ID чата для системы тревоги добавишь позже в Render
ALERT_CHAT_ID = os.getenv('ALERT_CHAT_ID', '').strip()

DATA_FILE = os.getenv('BOT_DATA_FILE', 'bot_data.json')

FORCED_CHIEFS = {6082286875}
FORCED_ADMINS = {2053473368}
FORCED_TECHS = {8309209470}

FORCED_NAMES = {
    6082286875: '@Staucori',
    2053473368: '@LoveHelsinki',
    8309209470: '@CMEPTb_OT_ALKO',
    OWNER_ID: OWNER_USERNAME
}

TZ = ZoneInfo('Europe/Moscow')

OUTAGE_SECONDS = 600
OUTAGE_CHANCE = 0.09

# Настройки системы тревоги
ALERT_DUPLICATE_COUNT = 4
ALERT_MASS_COUNT = 8
ALERT_MASS_SECONDS = 10
ALERT_REPEAT_SECONDS = 60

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

# Временные данные системы тревоги
alert_messages = defaultdict(lambda: deque(maxlen=20))
alert_duplicates = {}
alert_last_sent = {}
alert_counts = defaultdict(int)


# ==================================================
# ПРАВИЛА
# ==================================================

DEFAULT_RULES = '''📜 <b>ПРАВИЛА ДЛЯ ИГРОКОВ</b>

1. 🤝 Уважайте других участников.
2. 🚫 Запрещён спам.
3. 📢 Запрещена реклама без разрешения.
4. 🔞 Запрещён неприемлемый контент.
5. ⚠️ Запрещён обход наказаний.
6. 🛡️ Запрещено выдавать себя за администрацию.
7. 💬 Спорные ситуации решайте через апелляцию.
8. 📌 Незнание правил не освобождает от ответственности.

Администрация может выдавать предупреждения и наказания.'''

ADMIN_RULES = '''🛡️ <b>ПРАВИЛА АДМИНИСТРАЦИИ</b>

1. Будьте справедливы.
2. Проверяйте нарушения перед наказанием.
3. Указывайте причины наказаний.
4. Не злоупотребляйте полномочиями.
5. Не выдавайте наказания без оснований.
6. Не раскрывайте личные данные игроков.
7. Не используйте служебные инструменты в личных целях.
8. Серьёзные ситуации передавайте старшей администрации.
9. Не удаляйте заметки без необходимости.
10. Относитесь к игрокам уважительно.

Злоупотребление полномочиями может привести к снятию роли.'''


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


def full_access(uid):
    return level(uid) >= 2


def can_staff(uid):
    return is_owner(uid) or is_chief(uid)


def can_control_outage(uid):
    return is_owner(uid) or is_chief(uid) or is_tech(uid)


def can_mod(uid):
    return moderation and level(uid) >= 1


def protected(uid):
    return level(uid) >= 2


def display(uid):
    if uid == OWNER_ID:
        return OWNER_USERNAME

    d = users.get(str(uid), {})
    username = d.get('username')

    if username:
        return '@' + username

    return FORCED_NAMES.get(uid) or d.get('name') or str(uid)


def register(u):
    if not u:
        return

    users[str(u.id)] = {
        'name': u.full_name,
        'username': u.username,
        'seen': now()
    }


def get_role(uid):
    # Владелец технически сохраняет уровень 4,
    # но отображается исключительно как Техотдел.
    if uid == OWNER_ID:
        return 'Техотдел'

    roles = {
        5: 'Главный создатель',
        3: 'Техотдел',
        2: 'Администратор',
        1: 'Модератор'
    }

    return roles.get(level(uid), 'Игрок')


# ==================================================
# СИСТЕМА ТРЕВОГИ
# ==================================================

def send_alert(category, m, details):
    if not ALERT_CHAT_ID:
        print(
            f'[ALERT WITHOUT CHAT] {category}: '
            f'{m.from_user.id} — {details}'
        )
        return

    uid = m.from_user.id
    alert_counts[uid] += 1

    try:
        chat_id = int(ALERT_CHAT_ID)

        text = (
            '🚨 <b>СИСТЕМА ТРЕВОГИ</b>\n'
            '━━━━━━━━━━━━━━━━━━\n'
            f'⚠️ Тип: <b>{safe(category)}</b>\n'
            f'👤 Пользователь: {safe(display(uid))}\n'
            f'🆔 ID: <code>{uid}</code>\n'
            f'💬 Чат: <code>{m.chat.id}</code>\n'
            f'📛 Название чата: {safe(getattr(m.chat, "title", "Неизвестно"))}\n'
            f'🕒 Время: {now()}\n'
            f'📊 Тревог от пользователя: {alert_counts[uid]}\n'
            '━━━━━━━━━━━━━━━━━━\n'
            f'📝 Подробности: {safe(details)}\n'
            '🔎 Требуется проверка администрации.'
        )

        bot.send_message(
            chat_id,
            text,
            parse_mode='HTML'
        )

    except Exception as e:
        print('Alert send error:', e)


def alert_allowed(m, category):
    key = (m.chat.id, m.from_user.id, category)
    current = time.time()

    previous = alert_last_sent.get(key, 0)

    if current - previous < ALERT_REPEAT_SECONDS:
        return False

    alert_last_sent[key] = current
    return True


def normalize_message(m):
    if m.text:
        return ' '.join(m.text.lower().split())

    if m.caption:
        return ' '.join(m.caption.lower().split())

    return None


def suspicious_sticker(m):
    sticker = getattr(m, 'sticker', None)

    if not sticker:
        return False, None

    emoji = (getattr(sticker, 'emoji', None) or '').lower()
    set_name = (getattr(sticker, 'set_name', None) or '').lower()

    suspicious_emojis = {
        '🍆', '🍑', '💦', '🔞', '👅', '🫦'
    }

    suspicious_words = (
        '18plus', '18_plus', 'nsfw',
        'adult', 'xxx', 'sex',
        'porn', 'hentai', 'erotic'
    )

    if emoji in suspicious_emojis:
        return True, f'Подозрительный эмодзи стикера: {emoji}'

    if any(word in set_name for word in suspicious_words):
        return True, f'Подозрительное название набора: {set_name}'

    return False, None


def suspicious_link(m):
    content = normalize_message(m) or ''

    urls = re.findall(
        r'(?:https?://|www\.)[^\s]+',
        content,
        flags=re.I
    )

    if not urls:
        return False, None

    suspicious_domains = (
        'bit.ly',
        'tinyurl.com',
        'cutt.ly',
        'is.gd',
        't.co',
        'rb.gy',
        'shorturl.at'
    )

    suspicious_words = (
        'password',
        'verify-account',
        'free-gift',
        'free-nitro',
        'login',
        'wallet-connect',
        'airdrop'
    )

    for url in urls:
        lower_url = url.lower()

        if any(domain in lower_url for domain in suspicious_domains):
            return True, f'Обнаружена сокращённая ссылка: {url}'

        if any(word in lower_url for word in suspicious_words):
            return True, f'Подозрительный адрес: {url}'

    return False, None


def alert_system(m):
    if not m or not m.from_user:
        return

    if m.chat.type not in ('group', 'supergroup'):
        return

    if m.from_user.is_bot:
        return

    if m.chat.id in test_chats:
        return

    register(m.from_user)

    uid = m.from_user.id
    current = time.time()

    # 1. Четыре одинаковых сообщения подряд
    content = normalize_message(m)

    if content:
        previous = alert_duplicates.get(uid)

        if previous and previous.get('text') == content:
            previous['count'] += 1
        else:
            alert_duplicates[uid] = {
                'text': content,
                'count': 1
            }

        duplicate_count = alert_duplicates[uid]['count']

        if duplicate_count == ALERT_DUPLICATE_COUNT:
            if alert_allowed(m, 'duplicate_spam'):
                send_alert(
                    'СПАМ — 4 ОДИНАКОВЫХ СООБЩЕНИЯ',
                    m,
                    f'Пользователь отправил одинаковое сообщение '
                    f'{ALERT_DUPLICATE_COUNT} раза подряд: {content[:300]}'
                )

    # 2. Массовая рассылка
    queue = alert_messages[uid]
    queue.append(current)

    while queue and current - queue[0] > ALERT_MASS_SECONDS:
        queue.popleft()

    if len(queue) >= ALERT_MASS_COUNT:
        if alert_allowed(m, 'mass_spam'):
            send_alert(
                'МАССОВАЯ РАССЫЛКА',
                m,
                f'{len(queue)} сообщений за {ALERT_MASS_SECONDS} секунд.'
            )

    # 3. Подозрительные стикеры
    is_suspicious, sticker_reason = suspicious_sticker(m)

    if is_suspicious and alert_allowed(m, 'adult_sticker'):
        send_alert(
            'ПОДОЗРИТЕЛЬНЫЙ 18+ СТИКЕР',
            m,
            sticker_reason
        )

    # 4. Подозрительные ссылки
    is_suspicious, link_reason = suspicious_link(m)

    if is_suspicious and alert_allowed(m, 'suspicious_link'):
        send_alert(
            'ПОДОЗРИТЕЛЬНАЯ ССЫЛКА',
            m,
            link_reason
        )


@bot.message_handler(
    func=lambda m: True,
    content_types=[
        'text', 'photo', 'video', 'document', 'audio',
        'voice', 'sticker', 'animation', 'video_note',
        'contact', 'location'
    ]
)
def alert_monitor(m):
    try:
        alert_system(m)
    except Exception as e:
        print('Alert monitor error:', e)


# ==================================================
# СОХРАНЕНИЕ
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

        for k, v in legacy.items():
            if k not in d and k in (
                'economy', 'inventory', 'debts',
                'boost', 'vip', 'free_bets',
                'mult', 'actions_old'
            ):
                d[k] = v

        tmp = DATA_FILE + '.tmp'

        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(d, f, ensure_ascii=False)

            os.replace(tmp, DATA_FILE)

        except Exception as e:
            print('Save error:', e)


def load_data():
    global maintenance, sleeping, moderation
    global server_status, legacy
    global outage_until, outage_enabled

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

        save_data()

    except Exception as e:
        print('Load error:', e)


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
# ПЕРСОНАЛ
# ==================================================

def staff_text():
    groups = [
        ('👑 ГЛАВНЫЕ СОЗДАТЕЛИ', chiefs),
        ('🖥 ТЕХОТДЕЛ', techs),
        ('🛡 АДМИНИСТРАТОРЫ', admins),
        ('🔰 МОДЕРАТОРЫ', moderators)
    ]

    result = []

    for title, ids in groups:
        if ids:
            lines = [
                f'• {safe(display(i))} — <code>{i}</code>'
                for i in sorted(ids)
            ]
            result.append(title + '\n' + '\n'.join(lines))

    return (
        '👥 <b>СОСТАВ АДМИНИСТРАЦИИ</b>\n'
        '━━━━━━━━━━━━━━━━━━\n\n' +
        ('\n\n'.join(result) if result else 'Состав пуст.')
    )


def staff_ping(text):
    try:
        bot.send_message(
            ADMIN_CHAT_ID,
            '🔔 <b>УВЕДОМЛЕНИЕ ПЕРСОНАЛУ</b>\n' + text,
            parse_mode='HTML',
            message_thread_id=COMPLAINTS_TOPIC_ID
        )
    except Exception as e:
        print('Staff notification error:', e)


def find_user_id(value):
    value = value.strip()

    if value.isdigit():
        return int(value)

    username = value.lstrip('@').lower()

    for uid, data in users.items():
        if (data.get('username') or '').lower() == username:
            return int(uid)

    if username == OWNER_USERNAME.lstrip('@').lower():
        return OWNER_ID

    return None


def set_level(uid, new_level):
    if uid == OWNER_ID or uid in FORCED_CHIEFS:
        return False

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
    elif new_level == 5:
        chiefs.add(uid)
    elif new_level != 0:
        return False

    return True


def change_staff_level(actor, target, new_level):
    if not can_staff(actor):
        return False, 'Недостаточно прав.'

    if target == OWNER_ID or target in FORCED_CHIEFS:
        return False, 'Эту закреплённую роль изменить нельзя.'

    if level(target) >= level(actor):
        return False, 'Нельзя изменять роль равного или старшего сотрудника.'

    if new_level >= level(actor) or new_level == 4:
        return False, 'Недопустимый уровень.'

    if new_level == 5 and not is_chief(actor):
        return False, 'Назначать главных создателей может только главный создатель.'

    if not set_level(target, new_level):
        return False, 'Не удалось изменить роль.'

    save_data()

    add_log(
        'staff',
        f'{display(target)} ({target}): уровень {new_level}',
        actor
    )

    staff_ping(
        f'👥 Изменение персонала\n'
        f'👤 {safe(display(target))} (<code>{target}</code>)\n'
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
        types.InlineKeyboardButton('👥 Администрация', callback_data='p_staff'),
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
        types.InlineKeyboardButton('👥 Администрация', callback_data='a_staff'),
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


def settings_kb(uid):
    k = types.InlineKeyboardMarkup()

    k.add(types.InlineKeyboardButton(
        '🛠 Техобслуживание: ' + ('ВКЛ' if maintenance else 'ВЫКЛ'),
        callback_data='toggle_maintenance'
    ))

    k.add(types.InlineKeyboardButton(
        '💤 Сон: ' + ('ВКЛ' if sleeping else 'ВЫКЛ'),
        callback_data='toggle_sleep'
    ))

    k.add(types.InlineKeyboardButton(
        '⚖️ Модерация: ' + ('ВКЛ' if moderation else 'ВЫКЛ'),
        callback_data='toggle_mod'
    ))

    if can_control_outage(uid):
        k.add(types.InlineKeyboardButton(
            '💀 Имитация сбоя: ' + ('ВКЛ' if outage_enabled else 'ВЫКЛ'),
            callback_data='toggle_outage'
        ))

    k.add(types.InlineKeyboardButton('⬅️ Назад', callback_data='home'))

    return k


# ==================================================
# ГЛАВНОЕ МЕНЮ
# ==================================================

def show_home(uid):
    if full_access(uid):
        role = get_role(uid)

        icon = (
            '🖥️' if is_owner(uid) or is_tech(uid)
            else '👑' if is_chief(uid)
            else '🛡️' if uid in admins
            else '🔰'
        )

        text = (
            '⚙️ <b>ЦЕНТР УПРАВЛЕНИЯ</b>\n'
            '━━━━━━━━━━━━━━━━━━━━\n'
            f'👤 {safe(display(uid))} | {icon} <b>{role}</b>\n'
            f'📊 Уровень: <b>{level(uid)}/5</b>\n'
            f'🕒 {now()}\n'
            f'📊 Статус: {safe(server_status or "Не установлен")}\n'
            '🟢 Бот: работает штатно\n'
            '━━━━━━━━━━━━━━━━━━━━\n'
            'Выберите нужный раздел:'
        )

        bot.send_message(
            uid, text,
            parse_mode='HTML',
            reply_markup=admin_kb(uid)
        )
    else:
        bot.send_message(
            uid,
            '✨ <b>ПРИЁМНАЯ</b>\n'
            '━━━━━━━━━━━━━━━━━━━━\n'
            'Здесь можно посмотреть персонал, правила, '
            'команды или подать апелляцию.\n\n'
            'Выберите нужный раздел:',
            parse_mode='HTML',
            reply_markup=player_kb()
        )


# ==================================================
# ИМИТАЦИЯ КРИТИЧЕСКОЙ ОШИБКИ
# ==================================================

def make_error():
    return '''[ERR_0x91BC7710]
0x4A03F408 // UNKNOWN_EXCEPTION
CORE_DUMP: FAILED
SYSTEM_THREAD: 0x00FF19A2
CONNECTION_STATE: UNDEFINED
UNKNOWN_EXCEPTION
KERNEL_FAILURE
xE73DCB31::FATAL_001
KERNEL_FAILURE_0x91BC7710
CONNECTION_LOST...'''


def outage_message():
    return '<pre>' + safe(make_error()) + '</pre>'


def interaction_eligible(m):
    if not m:
        return False

    if m.text and m.text.startswith('/'):
        return True

    if m.text and m.text.strip().lower() in (
        'ban', 'mute', 'kick', 'unban', 'unmute',
        'warn', 'unwarn', 'warns',
        'заметка', 'заметки',
        'статус', 'команды', 'help', 'помощь',
        'тест', '-тест', 'админы'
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
                '⏳ Восстановление через: ' +
                duration_text(int(outage_until - time.time())),
                parse_mode='HTML'
            )
        except Exception as e:
            print('Outage reply error:', e)

        return

    if random.random() < OUTAGE_CHANCE:
        outage_until = int(time.time()) + OUTAGE_SECONDS
        save_data()

        try:
            bot.reply_to(
                m,
                outage_message(),
                parse_mode='HTML'
            )
        except Exception as e:
            print('Outage send error:', e)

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
# ДЛИТЕЛЬНОСТЬ
# ==================================================

def parse_duration(text):
    m = re.match(
        r'^\s*(\d+)\s*'
        r'(мин(?:ут(?:а|ы|ов)?)?|м|час(?:а|ов)?|ч|'
        r'д(?:ень|ня|ней|ням)?|нед(?:еля|ели|ель)?|'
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
        return message.reply_to_message.from_user.id

    if not tokens:
        return None

    return find_user_id(tokens[0])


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
        return bot.reply_to(m, '⛔ Недостаточно прав.')

    parts = m.text.strip().split()
    command = parts[0].lower()

    if m.reply_to_message and m.reply_to_message.from_user:
        target = m.reply_to_message.from_user.id
        index = 1
    else:
        if len(parts) < 3:
            return bot.reply_to(
                m,
                '📌 Формат:\n'
                '<code>promote @username 2</code>\n'
                '<code>demote @username 1</code>',
                parse_mode='HTML'
            )

        target = find_user_id(parts[1])
        index = 2

    if target is None:
        return bot.reply_to(m, '❌ Пользователь не найден.')

    if len(parts) <= index:
        return bot.reply_to(m, '❌ Укажите уровень от 0 до 5.')

    try:
        new_level = int(parts[index])
    except ValueError:
        return bot.reply_to(m, '❌ Уровень должен быть числом.')

    if not 0 <= new_level <= 5:
        return bot.reply_to(m, '❌ Допустимые уровни: 0–5.')

    old_level = level(target)

    if command == 'promote' and new_level <= old_level:
        return bot.reply_to(m, '❌ Новый уровень должен быть выше.')

    if command == 'demote' and new_level >= old_level:
        return bot.reply_to(m, '❌ Новый уровень должен быть ниже.')

    success, result = change_staff_level(actor, target, new_level)

    if not success:
        return bot.reply_to(m, '⛔ ' + result)

    bot.reply_to(
        m,
        f'✅ <b>УРОВЕНЬ ИЗМЕНЁН</b>\n'
        f'👤 {safe(display(target))}\n'
        f'📊 Было: {old_level}/5\n'
        f'📊 Стало: {new_level}/5\n'
        f'🏷 Роль: {safe(get_role(target))}',
        parse_mode='HTML'
    )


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

    cmd, rest = (m.text.strip().split(maxsplit=1) + [''])[:2]
    cmd = cmd.lower()
    tokens = rest.split()

    if cmd == 'warns' and not m.reply_to_message and not tokens:
        target = m.from_user.id
    else:
        target = lookup_target(m, tokens)

    if cmd == 'warns':
        if level(m.from_user.id) < 2:
            return bot.reply_to(m, '⛔ Недостаточно прав.')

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
            f'Количество: {len(active)}\n' +
            (
                '\n'.join(
                    f'• {safe(w.get("reason", "Без причины"))} '
                    f'— до {safe(w.get("until_text", ""))}'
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
            return bot.reply_to(m, '⛔ Разбан доступен только уполномоченному техотделу.')

        if cmd == 'unwarn' and level(m.from_user.id) < 2:
            return bot.reply_to(m, '⛔ Недостаточно прав.')

        if cmd == 'unmute' and level(m.from_user.id) < 1:
            return bot.reply_to(m, '⛔ Недостаточно прав.')

        if target is None:
            return bot.reply_to(m, 'Укажите ID/@username или ответьте на сообщение.')

        if protected(target) and level(m.from_user.id) <= level(target):
            return bot.reply_to(m, '⛔ Нельзя изменять наказание сотрудника равного или старшего уровня.')

        try:
            if cmd == 'unban':
                bot.unban_chat_member(m.chat.id, target, only_if_banned=True)
                reply = '✅ Разбан выполнен.'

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
                reply = '✅ Мут снят.'

            else:
                warns.pop(str(target), None)
                reply = '✅ Варны сняты.'

            save_data()
            bot.reply_to(m, reply)

        except Exception as e:
            bot.reply_to(m, '❌ ' + safe(str(e)[:200]), parse_mode='HTML')

        return

    if cmd == 'kick':
        if level(m.from_user.id) < 2:
            return bot.reply_to(m, '⛔ Кик доступен администраторам и выше.')

        if target is None:
            return bot.reply_to(m, 'Формат: kick @user причина или ответом.')

        if protected(target) and level(m.from_user.id) <= level(target):
            return bot.reply_to(m, '⛔ Нельзя кикать старшего сотрудника.')

        reason = ' '.join(tokens[1:]) if not m.reply_to_message else rest
        reason = reason or 'Без причины'

        try:
            bot.ban_chat_member(m.chat.id, target)
            bot.unban_chat_member(m.chat.id, target)

            bot.reply_to(
                m,
                f'👢 Пользователь исключён.\nПричина: {safe(reason)}',
                parse_mode='HTML'
            )

            add_log('moderation', f'KICK {target}: {reason}', m.from_user.id)

        except Exception as e:
            bot.reply_to(m, '❌ ' + safe(str(e)[:200]), parse_mode='HTML')

        return

    if cmd in ('ban', 'mute'):
        if cmd == 'ban' and level(m.from_user.id) < 4:
            return bot.reply_to(m, '⛔ Бан доступен только уполномоченному техотделу.')

        if cmd == 'mute' and level(m.from_user.id) < 1:
            return bot.reply_to(m, '⛔ Недостаточно прав.')

        if target is None:
            return bot.reply_to(
                m,
                f'Формат: <code>{cmd} @user 1 день причина</code>',
                parse_mode='HTML'
            )

        if protected(target) and level(m.from_user.id) <= level(target):
            return bot.reply_to(m, '⛔ Нельзя наказать старшего сотрудника.')

        remaining = rest if m.reply_to_message else ' '.join(tokens[1:])
        duration, reason = parse_duration(remaining)
        reason = reason or 'Без причины'

        try:
            if cmd == 'ban':
                bot.ban_chat_member(
                    m.chat.id,
                    target,
                    until_date=int(time.time() + duration) if duration else 0
                )
                reply = '🔨 <b>ПОЛЬЗОВАТЕЛЬ ЗАБАНЕН</b>'

            else:
                if not duration:
                    return bot.reply_to(
                        m,
                        'Укажите длительность: mute @user 2 часа причина'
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

                reply = '🔇 <b>ПОЛЬЗОВАТЕЛЬ ЗАМУЧЕН</b>'

            bot.reply_to(
                m,
                reply +
                f'\n👤 {safe(display(target))}\n'
                f'⏳ Срок: {duration_text(duration) if duration else "Навсегда"}'
                f'\n📄 Причина: {safe(reason)}',
                parse_mode='HTML'
            )

            add_log('moderation', f'{cmd.upper()} {target}: {reason}', m.from_user.id)
            save_data()

        except Exception as e:
            bot.reply_to(m, '❌ ' + safe(str(e)[:200]), parse_mode='HTML')

        return

    if cmd == 'warn':
        if level(m.from_user.id) < 2:
            return bot.reply_to(m, '⛔ Варны доступны администраторам и выше.')

        if target is None:
            return bot.reply_to(
                m,
                'Формат: warn @user причина или ответом на сообщение.',
                parse_mode='HTML'
            )

        if protected(target) and level(m.from_user.id) <= level(target):
            return bot.reply_to(m, '⛔ Нельзя выдать варн старшему сотруднику.')

        reason = ' '.join(tokens[1:]) if not m.reply_to_message else rest
        reason = reason or 'Без причины'

        until = int(time.time() + 30 * 86400)

        warns.setdefault(str(target), []).append({
            'reason': reason,
            'actor': m.from_user.id,
            'time': now(),
            'until': until,
            'until_text': datetime.fromtimestamp(until, TZ).strftime('%d.%m.%Y')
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

        add_log('moderation', f'WARN {target}: {reason}', m.from_user.id)


# ==================================================
# ЗАМЕТКИ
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
        buttons.append(types.InlineKeyboardButton(
            '⬅️ Назад',
            callback_data=f'n_page_{uid}_{page-1}'
        ))

    if page < len(arr) - 1:
        buttons.append(types.InlineKeyboardButton(
            'Вперёд ➡️',
            callback_data=f'n_page_{uid}_{page+1}'
        ))

    if buttons:
        k.row(*buttons)

    k.add(types.InlineKeyboardButton(
        '🗑 Удалить эту заметку',
        callback_data=f'n_del_{uid}_{n["id"]}'
    ))

    k.add(types.InlineKeyboardButton(
        '❌ Удалить все заметки',
        callback_data=f'n_delall_{uid}'
    ))

    bot.send_message(
        chatid,
        f'📒 <b>ЗАМЕТКИ ИГРОКА</b>\n'
        f'━━━━━━━━━━━━━━━━━━\n'
        f'👤 {safe(display(uid))} (<code>{uid}</code>)\n'
        f'📄 Запись: {page+1}/{len(arr)}\n\n'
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

    if not m.reply_to_message or not m.reply_to_message.from_user:
        return bot.reply_to(m, 'Ответьте на сообщение игрока командой заметка текст.')

    target = m.reply_to_message.from_user

    if target.is_bot:
        return bot.reply_to(m, '❌ Нельзя добавить заметку боту.')

    note_text = m.text.partition(' ')[2].strip()

    if not note_text:
        return bot.reply_to(m, 'Укажите текст заметки.')

    register(target)

    notes.setdefault(str(target.id), []).append({
        'id': int(time.time() * 1000000),
        'text': note_text,
        'author': m.from_user.id,
        'date': now()
    })

    save_data()
    add_log('note', f'Заметка для {target.id}: {note_text}', m.from_user.id)

    bot.reply_to(m, '📒 <b>Заметка сохранена.</b>', parse_mode='HTML')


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

    if not m.reply_to_message or not m.reply_to_message.from_user:
        return bot.reply_to(m, 'Ответьте на сообщение игрока командой заметки.')

    send_notes(
        m.chat.id,
        m.reply_to_message.from_user.id,
        0,
        m.message_thread_id
    )


# ==================================================
# СПИСОК КОМАНД
# ==================================================

COMMANDS_TEXT = '''📚 <b>КОМАНДЫ БОТА</b>
━━━━━━━━━━━━━━━━━━━━

⚖️ <b>МОДЕРАЦИЯ</b>
<code>ban @user 1 день причина</code> — бан
<code>unban @user</code> — разбан
<code>mute @user 2 часа причина</code> — мут
<code>unmute @user</code> — снять мут
<code>kick @user причина</code> — исключить
<code>warn @user причина</code> — предупреждение
<code>unwarn @user</code> — снять варны
<code>warns</code> — посмотреть свои варны
<code>warns @user</code> — посмотреть варны игрока

📒 <b>ЗАМЕТКИ</b>
<code>заметка текст</code> — добавить (ответом)
<code>заметки</code> — посмотреть (ответом)

👥 <b>ПЕРСОНАЛ</b>
<code>promote @user 2</code> — назначить уровень
<code>demote @user 1</code> — понизить уровень
Уровни: 0 — игрок, 1 — модератор,
2 — администратор, 3 — техотдел,
4 — расширенные права техотдела,
5 — главный создатель.

📊 <b>ОБЩИЕ</b>
<code>статус</code> — статус сервера
<code>админы</code> — список персонала
<code>команды</code> — список команд
<code>/start</code> — открыть меню
<code>/help</code> — список команд
<code>/commands</code> — список команд
<code>/cancel</code> — отменить действие
<code>тест</code> — включить тестовый режим
<code>-тест</code> — выключить тестовый режим

━━━━━━━━━━━━━━━━━━━━
Игры, казино и экономика отключены.'''


# ==================================================
# СТАРТ И СПИСКИ
# ==================================================

@bot.message_handler(commands=['start'])
def start(m):
    if m.chat.type != 'private':
        return

    register(m.from_user)

    waiting_player.pop(m.from_user.id, None)
    waiting_admin.pop(m.from_user.id, None)

    show_home(m.from_user.id)


@bot.message_handler(commands=['commands', 'help'])
def help_private(m):
    if m.chat.type == 'private':
        bot.send_message(m.chat.id, COMMANDS_TEXT, parse_mode='HTML')


@bot.message_handler(
    func=lambda m: (
        m.chat.type in ('group', 'supergroup')
        and m.text
        and m.text.lower().strip() in ('команды', 'help', 'помощь')
    )
)
def help_group(m):
    bot.reply_to(m, COMMANDS_TEXT, parse_mode='HTML')


@bot.message_handler(
    func=lambda m: (
        m.chat.type in ('group', 'supergroup')
        and m.text
        and m.text.lower().strip() == 'админы'
    )
)
def group_staff(m):
    bot.reply_to(m, staff_text(), parse_mode='HTML')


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
# АПЕЛЛЯЦИИ И ЛИЧНЫЕ СООБЩЕНИЯ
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
        if not can_control_outage(uid):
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
            '✍️ Напишите причину апелляции и объясните, почему наказание нужно пересмотреть.'
        )
        return

    if category.startswith('appeal_reason:'):
        punishment = category.split(':', 1)[1]
        appeal_id = str(int(time.time() * 1000))

        appeals[appeal_id] = {
            'user': uid,
            'text': 'Наказание: ' + punishment + '\nПричина: ' + content,
            'date': now(),
            'status': 'pending'
        }

        k = types.InlineKeyboardMarkup()
        k.add(
            types.InlineKeyboardButton('✅ Принять', callback_data=f'ap_ok_{appeal_id}'),
            types.InlineKeyboardButton('❌ Отклонить', callback_data=f'ap_no_{appeal_id}')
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

            bot.send_message(uid, '✅ Апелляция отправлена администрации.')

        except Exception as e:
            bot.send_message(uid, '⚠️ Ошибка отправки: ' + safe(str(e)[:150]))

        waiting_player.pop(uid, None)
        save_data()

        staff_ping(f'Новая апелляция от {safe(display(uid))} (<code>{uid}</code>)')


# ==================================================
# ВВОД АДМИНИСТРАЦИИ
# ==================================================

def handle_admin_input(m):
    uid = m.from_user.id
    task = waiting_admin.pop(uid, None)
    text = m.text.strip()

    global server_status

    if task == 'status':
        server_status = text
        bot.send_message(uid, '✅ Статус сервера обновлён.')

    elif task and task.startswith('role_'):
        if not can_staff(uid):
            return bot.send_message(uid, '⛔ Недостаточно прав.')

        action, role = task[5:].split('_', 1)
        target = find_user_id(text)

        if target is None:
            return bot.send_message(uid, '❌ Пользователь не найден.')

        role_levels = {'admin': 2, 'chief': 5, 'tech': 3}
        new_level = role_levels.get(role)

        if action == 'del':
            if level(target) == new_level:
                new_level = 0
            else:
                return bot.send_message(
                    uid,
                    '⚠️ У пользователя другая роль. Используйте promote/demote для изменения уровня.'
                )

        success, result = change_staff_level(uid, target, new_level)

        bot.send_message(uid, ('✅ ' if success else '⛔ ') + result)

    elif task == 'note_search':
        target = find_user_id(text)

        if target:
            send_notes(uid, target)
        else:
            bot.send_message(uid, 'Пользователь не найден.')

    else:
        bot.send_message(uid, 'Действие отменено или не распознано.')

    save_data()
    show_home(uid)


# ==================================================
# КНОПКИ
# ==================================================

@bot.callback_query_handler(func=lambda c: True)
def callbacks(c):
    global maintenance, sleeping, moderation
    global outage_until, outage_enabled

    uid = c.from_user.id
    data = c.data

    register(c.from_user)

    if data == 'toggle_outage':
        if not can_control_outage(uid):
            return bot.answer_callback_query(
                c.id,
                '⛔ Нет доступа.',
                show_alert=True
            )

        outage_enabled = not outage_enabled

        if not outage_enabled:
            outage_until = 0

        save_data()

        bot.answer_callback_query(
            c.id,
            'Режим имитации ' + ('включён.' if outage_enabled else 'выключен.')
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
            '💀 <b>ИМИТАЦИЯ СБОЯ</b>\n\n' +
            (
                '🟢 Включена.\nШанс появления: 9%.\nДлительность: 10 минут.'
                if outage_enabled
                else '🔴 Выключена. Случайные сбои не запускаются.'
            ),
            parse_mode='HTML'
        )
        return

    if outage_enabled and outage_until > time.time():
        if not can_control_outage(uid):
            return bot.answer_callback_query(
                c.id,
                '💀 Бот временно недоступен.',
                show_alert=True
            )

    elif outage_enabled and random.random() < OUTAGE_CHANCE:
        outage_until = int(time.time()) + OUTAGE_SECONDS
        save_data()

        try:
            bot.send_message(
                c.message.chat.id,
                outage_message(),
                parse_mode='HTML'
            )
        except Exception as e:
            print('Outage callback error:', e)

        bot.answer_callback_query(c.id, 'CRITICAL ERROR', show_alert=True)
        return

    try:
        bot.answer_callback_query(c.id)
    except Exception:
        pass

    # АПЕЛЛЯЦИИ
    if data.startswith('ap_'):
        if not full_access(uid):
            return

        _, decision, aid = data.split('_', 2)
        a = appeals.get(aid)

        if not a or a.get('status') != 'pending':
            return bot.answer_callback_query(c.id, 'Уже обработано', show_alert=True)

        a['status'] = 'accepted' if decision == 'ok' else 'rejected'
        a['moderator'] = uid
        a['processed'] = now()

        save_data()

        try:
            bot.send_message(
                a['user'],
                '⚖️ Апелляция ' +
                ('принята.' if decision == 'ok' else 'отклонена.')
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

        add_log('appeal', f'{aid} {a["status"]}', uid)
        return

    # ЗАМЕТКИ: СТРАНИЦЫ
    if data.startswith('n_page_'):
        if not can_manage_notes(uid):
            return bot.answer_callback_query(c.id, 'Недостаточно прав.', show_alert=True)

        _, _, target, page = data.split('_')

        send_notes(
            c.message.chat.id,
            int(target),
            int(page),
            c.message.message_thread_id
        )
        return

    # УДАЛЕНИЕ ЗАМЕТКИ
    if data.startswith('n_del_') and not data.startswith('n_delall_'):
        if not can_manage_notes(uid):
            return bot.answer_callback_query(c.id, 'Недостаточно прав.', show_alert=True)

        _, _, target, nid = data.split('_', 3)
        target = int(target)

        arr = notes.get(str(target), [])
        old_count = len(arr)

        arr[:] = [n for n in arr if str(n.get('id')) != nid]

        if not arr:
            notes.pop(str(target), None)

        if len(arr) == old_count:
            return bot.answer_callback_query(c.id, 'Заметка уже удалена.', show_alert=True)

        save_data()
        add_log('note', f'Удалена заметка пользователя {target}', uid)

        try:
            bot.edit_message_reply_markup(
                c.message.chat.id,
                c.message.message_id,
                reply_markup=None
            )
        except Exception:
            pass

        bot.send_message(c.message.chat.id, '🗑 Заметка удалена.')
        return

    # УДАЛЕНИЕ ВСЕХ ЗАМЕТОК
    if data.startswith('n_delall_'):
        if not can_manage_notes(uid):
            return bot.answer_callback_query(c.id, 'Недостаточно прав.', show_alert=True)

        target = int(data.split('_')[-1])

        if str(target) not in notes:
            return bot.answer_callback_query(c.id, 'Заметок уже нет.', show_alert=True)

        notes.pop(str(target), None)
        save_data()
        add_log('note', f'Удалены все заметки пользователя {target}', uid)

        try:
            bot.edit_message_reply_markup(
                c.message.chat.id,
                c.message.message_id,
                reply_markup=None
            )
        except Exception:
            pass

        bot.send_message(c.message.chat.id, '🗑 Все заметки удалены.')
        return

    # МЕНЮ ИГРОКОВ
    if data.startswith('p_'):
        if data == 'p_staff':
            bot.send_message(uid, staff_text(), parse_mode='HTML')
            return

        if data == 'p_commands':
            bot.send_message(uid, COMMANDS_TEXT, parse_mode='HTML')
            return

        if data == 'p_rules':
            bot.send_message(uid, DEFAULT_RULES, parse_mode='HTML')
            return

        if data == 'p_appeal':
            waiting_player[uid] = 'appeal_type'

            bot.send_message(
                uid,
                '⚖️ <b>АПЕЛЛЯЦИЯ</b>\n\n'
                'Напишите, какое наказание хотите обжаловать.',
                parse_mode='HTML'
            )
            return

        return

    if not full_access(uid):
        return bot.answer_callback_query(c.id, 'Недостаточно прав.', show_alert=True)

    if data == 'home':
        show_home(uid)

    elif data == 'a_staff':
        if not can_staff(uid):
            return bot.answer_callback_query(c.id, 'Нет доступа.', show_alert=True)

        bot.send_message(
            uid,
            '👥 <b>УПРАВЛЕНИЕ ПЕРСОНАЛОМ</b>\n'
            'Добавление, снятие и просмотр ролей.',
            parse_mode='HTML',
            reply_markup=staff_kb()
        )

    elif data == 'staff_show':
        bot.send_message(uid, staff_text(), parse_mode='HTML')

    elif data.startswith('role_'):
        if not can_staff(uid):
            return bot.answer_callback_query(c.id, 'Нет доступа.', show_alert=True)

        waiting_admin[uid] = data

        bot.send_message(
            uid,
            'Отправьте @username или числовой ID пользователя.\n'
            'Пользователь должен быть известен боту.'
        )

    elif data == 'a_logs':
        lines = []

        for x in action_logs[-30:]:
            lines.append(
                f'{safe(x.get("time"))} | '
                f'{safe(x.get("category"))} | '
                f'{safe(x.get("text"))}'
            )

        bot.send_message(
            uid,
            '📋 <b>ПОСЛЕДНИЕ ДЕЙСТВИЯ</b>\n\n' +
            ('\n'.join(lines) or 'Лог пуст.'),
            parse_mode='HTML',
            reply_markup=admin_kb(uid)
        )

    elif data == 'a_restrictions':
        bot.send_message(
            uid,
            '🔇 <b>ОГРАНИЧЕНИЯ</b>\n\n' +
            (
                '\n'.join(
                    f'{safe(key)}: {safe(value)}'
                    for key, value in restrictions.items()
                )
                or 'Нет активных записей.'
            ),
            parse_mode='HTML'
        )

    elif data == 'a_settings':
        bot.send_message(
            uid,
            '🛠 <b>НАСТРОЙКИ БОТА</b>\nВыберите действие:',
            parse_mode='HTML',
            reply_markup=settings_kb(uid)
        )

    elif data == 'toggle_maintenance':
        if not can_control_outage(uid):
            return bot.answer_callback_query(c.id, 'Нет доступа.', show_alert=True)

        maintenance = not maintenance
        save_data()

        bot.send_message(
            uid,
            '🛠 Техобслуживание ' + ('включено.' if maintenance else 'выключено.'),
            reply_markup=settings_kb(uid)
        )

    elif data == 'toggle_sleep':
        if not can_control_outage(uid):
            return bot.answer_callback_query(c.id, 'Нет доступа.', show_alert=True)

        sleeping = not sleeping
        save_data()

        bot.send_message(
            uid,
            '💤 Спящий режим ' + ('включён.' if sleeping else 'выключен.'),
            reply_markup=settings_kb(uid)
        )

    elif data == 'toggle_mod':
        if not can_control_outage(uid):
            return bot.answer_callback_query(c.id, 'Нет доступа.', show_alert=True)

        moderation = not moderation
        save_data()

        bot.send_message(
            uid,
            '⚖️ Модерация ' + ('включена.' if moderation else 'выключена.'),
            reply_markup=settings_kb(uid)
        )

    elif data == 'a_status':
        waiting_admin[uid] = 'status'
        bot.send_message(uid, '📊 Отправьте новый статус сервера.')

    elif data == 'a_rules':
        bot.send_message(uid, DEFAULT_RULES, parse_mode='HTML')

    elif data == 'a_adminrules':
        bot.send_message(uid, ADMIN_RULES, parse_mode='HTML')

    elif data == 'a_commands':
        bot.send_message(uid, COMMANDS_TEXT, parse_mode='HTML')

    elif data == 'a_notes_help':
        bot.send_message(
            uid,
            '📒 <b>ЗАМЕТКИ</b>\n'
            '━━━━━━━━━━━━━━━━━━\n'
            'Добавление: ответьте на сообщение игрока и напишите:\n'
            '<code>заметка текст</code>\n\n'
            'Просмотр: ответьте на сообщение и напишите:\n'
            '<code>заметки</code>\n\n'
            'Удаление выполняется кнопками под списком.\n'
            'Заметки доступны администрации.',
            parse_mode='HTML'
        )


# ==================================================
# ОТМЕНА
# ==================================================

@bot.message_handler(commands=['cancel'])
def cancel(m):
    waiting_admin.pop(m.from_user.id, None)
    waiting_player.pop(m.from_user.id, None)

    bot.reply_to(m, '✅ Текущее действие отменено.')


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
    if not (is_owner(m.from_user.id) or is_tech(m.from_user.id)):
        return

    if m.text.strip().lower() == 'тест':
        test_chats.add(m.chat.id)
        bot.reply_to(m, '🧪 Тестовый режим включён.')
    else:
        test_chats.discard(m.chat.id)
        bot.reply_to(m, '🧪 Тестовый режим выключен.')

    save_data()


# ==================================================
# FLASK / ЗАПУСК
# ==================================================

@app.route('/')
def home():
    return 'Bot is running.'


@app.route('/health')
def health():
    return 'OK', 200


def run_web():
    app.run(
        host='0.0.0.0',
        port=int(os.environ.get('PORT', 8080))
    )


def main():
    load_data()

    logging.getLogger('werkzeug').setLevel(logging.ERROR)

    Thread(target=run_web, daemon=True).start()

    try:
        bot.remove_webhook()
    except Exception as e:
        print('Webhook cleanup warning:', e)

    print(
        'Bot started. '
        'Staff system enabled. '
        'Alert system enabled. '
        'Fake outage system enabled. '
        'Games and economy disabled.'
    )

    if not ALERT_CHAT_ID:
        print('ALERT_CHAT_ID is empty. Alert notifications are not being forwarded.')

    bot.infinity_polling(
        timeout=20,
        long_polling_timeout=10,
        skip_pending=True
    )


if __name__ == '__main__':
    main()
