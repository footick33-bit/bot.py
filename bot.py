import os
import re
import io
import json
import html
import time
import gzip
import shutil
import base64
import logging
import random
import tempfile
import subprocess
import urllib.request
import urllib.error

from collections import defaultdict, deque, OrderedDict
from datetime import datetime
from zoneinfo import ZoneInfo
from threading import Thread, RLock, BoundedSemaphore

import telebot
from telebot import types
from telebot.handler_backends import ContinueHandling
from flask import Flask


# ==================================================
# НАСТРОЙКИ
# ==================================================

TOKEN = os.getenv('BOT_TOKEN')
OPENAI_API_KEY = os.getenv('OPENAI_API_KEY', '').strip()

if not TOKEN:
    raise RuntimeError('BOT_TOKEN не задан в Render')

OWNER_ID = 5267430956
OWNER_USERNAME = '@BB_narratives'

ADMIN_CHAT_ID = -1004362249784
COMPLAINTS_TOPIC_ID = 936

COMMANDS_DOC_URL = (
    'https://docs.google.com/document/d/'
    '1_Juiucm8m_9OKEVMJ4rn7HPgldL112yzwSqD5l_YdYo/edit?usp=drivesdk'
)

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

ALERT_DUPLICATE_COUNT = 4
ALERT_MASS_COUNT = 8
ALERT_MASS_SECONDS = 10
ALERT_REPEAT_SECONDS = 60

REPEATED_WORD_COUNT = 4
REPEATED_CHAR_COUNT = 15
MAX_ALERT_TEXT = 300

OPENAI_MODERATION_URL = 'https://api.openai.com/v1/moderations'
OPENAI_VISION_URL = 'https://api.openai.com/v1/chat/completions'

OPENAI_MODEL = 'omni-moderation-latest'
VISION_MODEL = 'gpt-4o-mini'

IMAGE_MAX_SIZE = 20 * 1024 * 1024
SEXUAL_SCORE_LIMIT = 0.65
VIOLENCE_SCORE_LIMIT = 0.60
GORE_SCORE_LIMIT = 0.55

MAX_ANIMATION_FRAMES = 5
ANIMATION_FRAME_INTERVAL = 0.5

image_semaphore = BoundedSemaphore(3)

PROCESSED_LIMIT = 5000
processed_messages = OrderedDict()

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
requests_data = {}

action_logs = []
message_logs = []

waiting_player = {}
waiting_admin = {}

group_waiting_player = {}

publication_targets = {}
waiting_publish = {}
pending_publications = {}

test_chats = set()

maintenance = False
sleeping = False
moderation = True

server_status = ''

outage_until = 0
outage_enabled = False

legacy = {}

alert_messages = defaultdict(lambda: deque(maxlen=50))
alert_duplicates = {}
alert_last_sent = {}
alert_counts = defaultdict(int)

alert_settings = {
    'enabled': True,
    'image_18plus': True,
    'image_gore': True,
    'antispam': True,
    'duplicate_threshold': ALERT_DUPLICATE_COUNT,
    'mass_threshold': ALERT_MASS_COUNT,
    'mass_seconds': ALERT_MASS_SECONDS,
    'repeat_cooldown': ALERT_REPEAT_SECONDS,
    'notify_chat_id': ADMIN_CHAT_ID,
    'notify_topic_id': COMPLAINTS_TOPIC_ID,
    'auto_warn': False,
}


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


def safe(value):
    return html.escape(str(value or ''), quote=False)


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


def can_publish(uid):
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
    data = users.get(str(uid), {})
    username = data.get('username')
    if username:
        return '@' + username
    return FORCED_NAMES.get(uid) or data.get('name') or str(uid)


def register(user):
    if not user:
        return
    users[str(user.id)] = {
        'name': user.full_name,
        'username': user.username,
        'seen': now()
    }


def get_role(uid):
    if uid == OWNER_ID:
        return 'Техотдел'
    roles = {5: 'Главный создатель', 3: 'Техотдел', 2: 'Администратор', 1: 'Модератор'}
    return roles.get(level(uid), 'Игрок')


def staff_ping(text):
    try:
        bot.send_message(
            get_notify_chat(),
            '🔔 <b>УВЕДОМЛЕНИЕ ПЕРСОНАЛУ</b>\n' + text,
            parse_mode='HTML',
            message_thread_id=get_notify_topic()
        )
    except Exception as error:
        print('Staff notification error:', error)


def send_user_result(message, text, parse_mode=None):
    try:
        if message.chat.type in ('group', 'supergroup'):
            bot.reply_to(message, text, parse_mode=parse_mode)
        else:
            bot.send_message(message.from_user.id, text, parse_mode=parse_mode)
    except Exception as error:
        print('User notification error:', error)


def get_message_link(message):
    try:
        if message.chat.username:
            return f'https://t.me/{message.chat.username}/{message.message_id}'
        chat_id = str(message.chat.id)
        if chat_id.startswith('-100'):
            return f'https://t.me/c/{chat_id[4:]}/{message.message_id}'
    except Exception:
        pass
    return None


def get_notify_chat():
    return int(alert_settings.get('notify_chat_id', ADMIN_CHAT_ID))


def get_notify_topic():
    value = alert_settings.get('notify_topic_id', COMPLAINTS_TOPIC_ID)
    try:
        value = int(value)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def mark_processed(message):
    key = (message.chat.id, message.message_id)
    if key in processed_messages:
        return True
    processed_messages[key] = time.time()
    while len(processed_messages) > PROCESSED_LIMIT:
        processed_messages.popitem(last=False)
    return False


# ==================================================
# СОХРАНЕНИЕ
# ==================================================

def save_data():
    with lock:
        data = {
            'moderators': list(moderators),
            'admins': list(admins),
            'chiefs': list(chiefs),
            'techs': list(techs),
            'users': users,
            'warns': warns,
            'restrictions': restrictions,
            'notes': notes,
            'appeals': appeals,
            'requests': requests_data,
            'actions': action_logs[-500:],
            'messages': message_logs[-500:],
            'test_chats': list(test_chats),
            'maintenance': maintenance,
            'sleep': sleeping,
            'moderation': moderation,
            'status': server_status,
            'outage_until': outage_until,
            'outage_enabled': outage_enabled,
            'publication_targets': publication_targets,
            'alert_settings': alert_settings,
        }
        for key, value in legacy.items():
            if key not in data and key in (
                'economy', 'inventory', 'debts', 'boost', 'vip',
                'free_bets', 'mult', 'actions_old'
            ):
                data[key] = value
        temporary_file = DATA_FILE + '.tmp'
        try:
            with open(temporary_file, 'w', encoding='utf-8') as file:
                json.dump(data, file, ensure_ascii=False, indent=2)
            os.replace(temporary_file, DATA_FILE)
        except Exception as error:
            print('Save error:', error)


def load_data():
    global maintenance, sleeping, moderation
    global server_status, legacy
    global outage_until, outage_enabled
    global publication_targets, alert_settings

    admins.update(FORCED_ADMINS)
    chiefs.update(FORCED_CHIEFS)
    techs.update(FORCED_TECHS)
    techs.add(OWNER_ID)

    if not os.path.exists(DATA_FILE):
        save_data()
        return

    try:
        with open(DATA_FILE, encoding='utf-8') as file:
            data = json.load(file)
        if not isinstance(data, dict):
            raise ValueError('Неверный формат bot_data.json')
        legacy = data.copy()
        moderators.update(map(int, data.get('moderators', [])))
        admins.update(map(int, data.get('admins', [])))
        chiefs.update(map(int, data.get('chiefs', [])))
        techs.update(map(int, data.get('techs', [])))
        admins.update(FORCED_ADMINS)
        chiefs.update(FORCED_CHIEFS)
        techs.update(FORCED_TECHS)
        techs.add(OWNER_ID)
        users.update(data.get('users', {}))
        warns.update(data.get('warns', {}))
        restrictions.update(data.get('restrictions', {}))
        notes.update(data.get('notes', {}))
        appeals.update(data.get('appeals', {}))
        requests_data.update(data.get('requests', {}))
        action_logs.extend(data.get('actions', []))
        message_logs.extend(data.get('messages', []))
        test_chats.update(map(int, data.get('test_chats', [])))
        publication_targets = data.get('publication_targets', {})
        saved_alerts = data.get('alert_settings', {})
        if isinstance(saved_alerts, dict):
            saved_alerts.pop('trusted_users', None)
            saved_alerts.pop('trusted_roles', None)
            alert_settings.update(saved_alerts)
        maintenance = bool(data.get('maintenance', False))
        sleeping = bool(data.get('sleep', False))
        moderation = bool(data.get('moderation', True))
        server_status = data.get('status', '')
        outage_until = int(data.get('outage_until', 0))
        outage_enabled = bool(data.get('outage_enabled', False))
        save_data()
    except Exception as error:
        print('Load error:', error)


def add_log(category, text, actor=None):
    action_logs.append({'time': now(), 'category': category, 'text': str(text), 'actor': actor})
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
            lines = [f'• {safe(display(uid))} — <code>{uid}</code>' for uid in sorted(ids)]
            result.append(title + '\n' + '\n'.join(lines))
    return (
        '👥 <b>СОСТАВ АДМИНИСТРАЦИИ</b>\n'
        '━━━━━━━━━━━━━━━━━━\n\n' +
        ('\n\n'.join(result) if result else 'Состав пуст.')
    )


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
    for uid, name in FORCED_NAMES.items():
        if name.lstrip('@').lower() == username:
            return uid
    return None


def set_level(uid, new_level):
    if new_level not in (0, 1, 2, 3, 5):
        return False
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
    return True


def change_staff_level(actor, target, new_level):
    if not can_staff(actor):
        return False, 'Недостаточно прав.'
    if new_level not in (0, 1, 2, 3, 5):
        return False, 'Допустимые уровни: 0, 1, 2, 3, 5.'
    if target == OWNER_ID or target in FORCED_CHIEFS:
        return False, 'Эту закреплённую роль изменить нельзя.'
    if level(target) >= level(actor):
        return False, 'Нельзя изменять роль равного или старшего сотрудника.'
    if new_level == 5 and not is_chief(actor):
        return False, 'Назначать главных создателей может только главный создатель.'
    if new_level >= level(actor):
        if not (new_level == 5 and is_chief(actor)):
            return False, 'Недопустимый уровень.'
    if not set_level(target, new_level):
        return False, 'Не удалось изменить роль.'
    save_data()
    add_log('staff', f'{display(target)} ({target}): уровень {new_level}', actor)
    staff_ping(
        f'👥 Изменение персонала\n'
        f'👤 {safe(display(target))} (<code>{target}</code>)\n'
        f'📊 Новый уровень: {new_level}\n'
        f'🛡 Инициатор: {safe(display(actor))}'
    )
    return True, 'Роль успешно обновлена.'


# ==================================================
# СИСТЕМА ТРЕВОГИ
# ==================================================

def alert_allowed(message, category):
    key = (message.chat.id, message.from_user.id, category)
    current = time.time()
    cooldown = int(alert_settings.get('repeat_cooldown', ALERT_REPEAT_SECONDS))
    previous = alert_last_sent.get(key, 0)
    if current - previous < cooldown:
        return False
    alert_last_sent[key] = current
    return True


def send_alert(category, message, details, severity='medium'):
    if not alert_settings.get('enabled', True):
        return
    uid = message.from_user.id
    alert_counts[uid] += 1
    try:
        link = get_message_link(message)
        text = (
            '🚨 <b>СИСТЕМА ТРЕВОГИ</b>\n'
            '━━━━━━━━━━━━━━━━━━\n'
            f'⚠️ Тип: <b>{safe(category)}</b>\n'
            f'🔥 Уровень: <b>{safe(severity.upper())}</b>\n'
            f'👤 Пользователь: {safe(display(uid))}\n'
            f'🆔 ID: <code>{uid}</code>\n'
            f'💬 Чат: <code>{message.chat.id}</code>\n'
            f'📛 Название: {safe(getattr(message.chat, "title", "Неизвестно"))}\n'
            f'🕒 Время: {now()}\n'
            f'📊 Тревог пользователя: {alert_counts[uid]}\n'
            '━━━━━━━━━━━━━━━━━━\n'
            f'📝 Подробности: {safe(details)}'
        )
        keyboard = None
        if link:
            keyboard = types.InlineKeyboardMarkup()
            keyboard.add(types.InlineKeyboardButton('🔎 Перейти к сообщению', url=link))
        sent = False
        try:
            bot.send_message(
                get_notify_chat(), text, parse_mode='HTML',
                message_thread_id=get_notify_topic(), reply_markup=keyboard
            )
            sent = True
        except Exception as error:
            print('Alert send with topic failed:', error)
        if not sent:
            try:
                bot.send_message(
                    get_notify_chat(),
                    text + '\n\n⚠️ Тема не найдена — отправлено без темы.',
                    parse_mode='HTML', reply_markup=keyboard
                )
            except Exception as error:
                print('Alert send fallback failed:', error)
        if severity == 'high' and alert_settings.get('auto_warn'):
            try:
                apply_auto_warn(message, category)
            except Exception as error:
                print('Auto-warn error:', error)
    except Exception as error:
        print('Alert send error:', error)


def apply_auto_warn(message, category):
    uid = message.from_user.id
    until = int(time.time() + 30 * 86400)
    warns.setdefault(str(uid), []).append({
        'reason': f'Авто-варн: {category}',
        'actor': 0,
        'time': now(),
        'until': until,
        'until_text': datetime.fromtimestamp(until, TZ).strftime('%d.%m.%Y')
    })
    save_data()


def normalize_message(message):
    content = message.text or message.caption or ''
    content = content.lower().strip().replace('ё', 'е')
    content = re.sub(r'\s+', ' ', content)
    content = re.sub(r'[^\w\s]', '', content)
    return content.strip()


def check_identical_messages(message):
    content = normalize_message(message)
    if not content:
        return
    threshold = int(alert_settings.get('duplicate_threshold', ALERT_DUPLICATE_COUNT))
    key = (message.chat.id, message.from_user.id)
    previous = alert_duplicates.get(key)
    if previous and previous.get('text') == content:
        previous['count'] += 1
    else:
        alert_duplicates[key] = {'text': content, 'count': 1}
    count = alert_duplicates[key]['count']
    if count == threshold:
        if alert_allowed(message, 'duplicate_spam'):
            send_alert(
                f'СПАМ — {threshold} ОДИНАКОВЫХ СООБЩЕНИЙ',
                message,
                f'Одинаковое сообщение отправлено {count} раз подряд: '
                f'{content[:MAX_ALERT_TEXT]}',
                severity='medium'
            )


def check_repeated_words(message):
    content = message.text or message.caption or ''
    words = re.findall(r'[^\W_]+', content.lower(), flags=re.UNICODE)
    if len(words) < REPEATED_WORD_COUNT:
        return
    current_word = None
    count = 0
    for word in words:
        if word == current_word:
            count += 1
        else:
            current_word = word
            count = 1
        if count >= REPEATED_WORD_COUNT:
            if alert_allowed(message, 'repeated_words'):
                send_alert(
                    'СПАМ — ПОВТОРЯЮЩИЕСЯ СЛОВА',
                    message,
                    f'Слово «{word}» повторяется подряд {count} раза.',
                    severity='medium'
                )
            return


def check_mass_spam(message):
    key = (message.chat.id, message.from_user.id)
    current = time.time()
    mass_seconds = int(alert_settings.get('mass_seconds', ALERT_MASS_SECONDS))
    mass_threshold = int(alert_settings.get('mass_threshold', ALERT_MASS_COUNT))
    queue = alert_messages[key]
    queue.append(current)
    while queue and current - queue[0] > mass_seconds:
        queue.popleft()
    if len(queue) >= mass_threshold:
        if alert_allowed(message, 'mass_spam'):
            send_alert(
                'МАССОВАЯ РАССЫЛКА',
                message,
                f'{len(queue)} сообщений за {mass_seconds} секунд.',
                severity='high'
            )


def check_character_spam(message):
    content = message.text or message.caption or ''
    if not content:
        return
    match = re.search(rf'(.)\1{{{REPEATED_CHAR_COUNT - 1},}}', content)
    if match and alert_allowed(message, 'character_spam'):
        send_alert(
            'СПАМ — ПОВТОРЕНИЕ СИМВОЛОВ',
            message,
            f'Повторение символа: {match.group(0)[:50]}',
            severity='medium'
        )


def check_nonsense(message):
    content = message.text or ''
    if len(content) < 20:
        return
    letters = re.findall(r'[a-zA-Zа-яА-ЯёЁ]', content)
    if len(letters) < 15:
        return
    vowels = sum(1 for c in letters if c.lower() in 'аеёиоуыэюяaeiouy')
    vowel_ratio = vowels / len(letters)
    if vowel_ratio < 0.20:
        if alert_allowed(message, 'nonsense'):
            send_alert(
                'СПАМ — БЕССМЫСЛЕННЫЙ НАБОР',
                message,
                f'Доля гласных: {vowel_ratio:.2f}.',
                severity='low'
            )


def check_spaced_letters(message):
    content = message.text or ''
    if len(content) < 15:
        return
    match = re.search(r'(?:\b[а-яa-z]\b\s*){5,}', content.lower())
    if match:
        if alert_allowed(message, 'spaced_letters'):
            send_alert(
                'СПАМ — ОБХОД ЧЕРЕЗ ПРОБЕЛЫ',
                message,
                f'Одиночные буквы через пробел: {match.group(0)[:80]}',
                severity='low'
            )


# ==================================================
# ОСКОРБЛЕНИЯ СЕМЬИ — МАКСИМАЛЬНЫЙ ДЕТЕКТ
# ==================================================

def normalize_family_text(text):
    text = (text or '').lower().replace('ё', 'е')
    replacements = {'0': 'о', '3': 'з', '4': 'ч', '6': 'б', '@': 'а', '$': 'с'}
    for old, new in replacements.items():
        text = text.replace(old, new)
    text = re.sub(r'[^а-яa-z0-9\s]', ' ', text)
    text = re.sub(r'\s+', ' ', text)
    return text.strip()


FAMILY_WORDS = re.compile(
    r'\b(?:'
    # Мать
    r'мать|матерь|матери|матерей|матерям|матерями|матерью|'
    r'мамой|мамою|мама|мамы|маме|маму|мам|мамам|мамами|'
    r'мамка|мамки|мамке|мамку|мамкой|мамкам|мамками|'
    r'мамаша|мамаши|мамаше|мамашу|мамашей|'
    r'маман|мамана|маману|маманом|'
    # Отец
    r'отец|отца|отцу|отцом|отце|отцы|отцов|отцам|отцами|'
    r'папа|папы|папе|папу|папой|папою|папам|папами|'
    r'папка|папки|папке|папку|папкой|'
    r'папаша|папаши|папаше|папашу|папашей|'
    r'батя|бати|бате|батю|батей|батям|батями|'
    r'батюшка|батюшки|батюшке|батюшку|батюшкой|'
    # Сын / дочь
    r'сын|сына|сыну|сыном|сыне|сыны|сыновья|сыновей|'
    r'сыновьям|сыновьями|'
    r'дочь|дочери|дочерью|дочерям|дочерьми|дочкам|дочками|'
    r'дочка|дочки|дочке|дочку|дочкой|'
    r'дочурка|дочурки|дочурке|дочурку|дочуркой|'
    r'доченька|доченьки|доченьке|доченьку|доченькой|'
    # Брат / сестра
    r'сестра|сестры|сестре|сестру|сестрой|сестрою|'
    r'сестрам|сестрами|сестер|сестёр|'
    r'сестренка|сестренки|сестренке|сестренку|сестренкой|'
    r'сестрёнка|сестрёнки|сестрёнке|сестрёнку|сестрёнкой|'
    r'сестричка|сестрички|сестричке|сестричку|сестричкой|'
    r'брат|брата|брату|братом|брате|братья|братьев|'
    r'братьям|братьями|'
    r'братик|братика|братику|братиком|'
    r'братишка|братишки|братишке|братишку|братишкой|'
    # Семья / родня
    r'семья|семьи|семье|семью|семьей|семьею|семей|'
    r'семьям|семьями|семейство|семейства|семействе|семейством|'
    r'родня|родни|родне|родню|родней|родные|родных|родным|родными|'
    r'родственник|родственника|родственнику|родственником|'
    r'родственники|родственников|родственникам|родственниками|'
    r'родственница|родственницы|родственнице|родственницу|'
    r'родитель|родителя|родителю|родителем|'
    r'родители|родителей|родителям|родителями|'
    r'предки|предков|предкам|предками|'
    r'род|рода|роду|родом|роды|родов|родам|родами|'
    # Деды / бабки
    r'дед|деда|деду|дедом|деде|деды|дедов|дедам|дедами|'
    r'бабка|бабки|бабке|бабку|бабкой|бабок|бабкам|бабками|'
    r'баба|бабы|бабе|бабу|бабой|бабам|бабами|'
    r'бабушка|бабушки|бабушке|бабушку|бабушкой|'
    r'дедушка|дедушки|дедушке|дедушку|дедушкой|'
    r'дедуля|дедули|дедуле|дедулю|дедулей|'
    # Внуки
    r'внук|внука|внуку|внуком|внуки|внуков|внукам|внуками|'
    r'внучка|внучки|внучке|внучку|внучкой|'
    r'внученька|внученьки|внученьке|внученьку|'
    # Дядя / тётя
    r'дядя|дяди|дяде|дядю|дядей|дядья|дядьёв|'
    r'тетя|тети|тете|тетю|тетей|тётя|тёти|тёте|тётю|тётей|'
    r'тёть|тёть|'
    # Муж / жена
    r'муж|мужа|мужу|мужем|муже|мужья|мужей|мужьям|мужьями|'
    r'жена|жены|жене|жену|женой|женою|жены|жёны|'
    r'муженек|муженька|муженьку|женишок|женишка|женишку|'
    # Жених / невеста
    r'жених|жениха|жениху|женихом|женихи|женихов|'
    r'невеста|невесты|невесте|невесту|невестой|'
    # Дети
    r'ребенок|ребенка|ребенку|ребенком|дети|детей|детям|детьми|'
    r'деточка|деточки|деточке|деточку|деточкой|'
    r'чадо|чада|чаду|чадом|'
    r'потомки|потомков|потомкам|потомками|потомок|'
    r'близкие|близких|близким|близкими'
    r')\b',
    re.I
)


INSULT_WORDS = re.compile(
    r'\b(?:'
    # Сексуальные
    r'шлюха|шлюхи|шлюхе|шлюху|шлюхой|шлюхам|шлюхами|'
    r'блядь|бляди|блядью|блядей|блядям|блядями|'
    r'блядина|блядины|блядине|блядину|блядиной|'
    r'проститутка|проститутки|проститутке|проститутку|проституткой|'
    r'потаскуха|потаскухи|потаскухе|потаскуху|потаскухой|'
    r'шалава|шалавы|шалаве|шалаву|шалавой|'
    r'шваль|швали|швалью|'
    r'сука|суки|суке|суку|сукой|сучара|сучары|'
    r'сучаре|сучару|сучарой|сукин|сукина|сукину|'
    # Умственные
    r'дура|дуры|дуре|дуру|дурой|дурак|дурака|дураку|'
    r'дураком|дураки|дураков|дурам|дураками|'
    r'идиот|идиота|идиоту|идиотом|идиоты|идиотов|'
    r'идиотка|идиотки|идиотке|идиотку|идиоткой|'
    r'дебил|дебила|дебилу|дебилом|дебилы|дебилов|'
    r'дебилка|дебилки|дебилке|дебилку|дебилкой|'
    r'кретин|кретина|кретину|кретином|кретины|кретинов|'
    r'кретинка|кретинки|кретинке|кретинку|кретинкой|'
    r'придурок|придурка|придурку|придурком|придурки|придурков|'
    r'придурошный|придурошная|придурошного|'
    # Унижения
    r'тварь|твари|тварью|тварей|тварям|тварями|'
    r'мразь|мрази|мразью|мразей|мразям|мразями|'
    r'мразота|мразоты|мразоте|мразоту|мразотой|'
    r'гнида|гниды|гниде|гниду|гнидой|гнид|гнидам|гнидами|'
    r'падла|падлы|падле|падлу|падлой|падл|'
    r'урод|урода|уроду|уродом|уроды|уродов|'
    r'уродина|уродины|уродине|уродину|уродиной|'
    r'уродка|уродки|уродке|уродку|уродкой|'
    r'ублюдок|ублюдка|ублюдку|ублюдком|ублюдки|ублюдков|'
    r'выродок|выродка|выродку|выродком|выродки|выродков|'
    r'отброс|отброса|отбросу|отбросом|отбросы|отбросов|'
    # Маты
    r'хуй|хуя|хую|хуем|хуе|хуи|хуев|хуёв|хуям|хуями|'
    r'хуйня|хуйни|хуйне|хуйню|хуйней|'
    r'хуевый|хуевая|хуевое|хуевые|хуевых|'
    r'пизда|пизды|пизде|пизду|пиздой|пизд|пиздам|пиздами|'
    r'пиздец|пиздеца|пиздецу|пиздецом|'
    r'пиздатый|пиздатая|пиздатое|пиздатые|'
    r'пиздюк|пиздюка|пиздюку|пиздюком|пиздюки|пиздюков|'
    r'ебанутый|ебанутая|ебанутое|ебанутые|ебанутых|'
    r'ебанат|ебаната|ебанату|ебанатом|'
    r'уебан|уебана|уебану|уебаном|уебаны|уебанов|'
    r'уебанка|уебанки|уебанке|уебанку|уебанкой|'
    r'долбоеб|долбоеба|долбоебу|долбоебом|долбоебы|долбоебов|'
    r'долбоебка|долбоебки|долбоебке|долбоебку|долбоебкой|'
    r'долбоёб|долбоёба|долбоёбу|долбоёбом|долбоёбы|долбоёбов|'
    r'долбоёбка|долбоёбки|долбоёбке|долбоёбку|долбоёбкой|'
    # Педофил / насильник
    r'педофил|педофила|педофилу|педофилом|педофилы|педофилов|'
    r'педофилка|педофилки|педофилке|педофилку|педофилкой|'
    r'педофиляга|педофиляги|'
    r'насильник|насильника|насильнику|насильником|насильники|насильников|'
    r'насильница|насильницы|насильнице|насильницу|'
    # Алкаш / наркоман / псих
    r'алкаш|алкаша|алкашу|алкашом|алкаши|алкашей|'
    r'алкашка|алкашки|алкашке|алкашку|алкашкой|'
    r'алкоголик|алкоголика|алкоголику|алкоголиком|'
    r'алкоголичка|алкоголички|алкоголичке|алкоголичку|'
    r'наркоман|наркомана|наркоману|наркоманом|наркоманы|наркоманов|'
    r'наркоманка|наркоманки|наркоманке|наркоманку|наркоманкой|'
    r'псих|психа|психу|психом|психи|психов|'
    r'психичка|психички|психичке|психичку|психичкой|'
    # Прочее
    r'лох|лоха|лоху|лохом|лохи|лохов|лохушка|лохушки|'
    r'чмо|чма|чму|чмом|'
    r'козел|козла|козлу|козлом|козлы|козлов|'
    r'козёл|козла|козлу|козлом|козлы|козлов|'
    r'скотина|скотины|скотине|скотину|скотиной|скотин|'
    r'скот|скота|скоту|скотом|скоты|скотов|'
    r'свинья|свиньи|свинье|свинью|свиньей|свиней|'
    r'свинтус|свинтуса|свинтусу|свинтусом|'
    r'сволочь|сволочью|сволочи|сволочь|'
    r'мерзавец|мерзавцем|мерзавца|мерзавка|мерзавкой|'
    r'негодяй|негодяем|негодяя|негодяйка|негодяйкой|'
    r'имбецил|имбецилом|имбецила|'
    r'олигофрен|олигофреном|олигофрена|'
    # Гомофобные
    r'пидор|пидора|пидору|пидором|пидоры|пидоров|'
    r'пидорас|пидораса|пидорасу|пидорасом|пидорасы|пидорасов|'
    r'пидорка|пидорки|пидорке|пидорку|пидоркой|'
    r'педик|педика|педику|педиком|педики|педиков|'
    r'гомик|гомика|гомику|гомиком|гомики|гомиков|'
    r'гей|гея|гею|геем|геи|геев|'
    r'лесбиянка|лесбиянки|лесбиянке|лесбиянку|лесбиянкой|'
    r'жид|жидом|жида|жиды|жидов|'
    r'чурка|чуркой|чурки|чурок|'
    r'хач|хачом|хача|хачи|хачей|'
    r'фашист|фашиста|фашисту|фашистом|фашисты|фашистов|'
    r'нацист|нациста|нацисту|нацистом|нацисты|нацистов|'
    r'расист|расиста|расисту|расистом|расисты|расистов|'
    # Секс-слова
    r'ебал|ебу|ебешь|ебет|ебем|ебут|ебался|ебусь|ебется|'
    r'выебал|выебу|выебет|выебать|выебался|выебусь|'
    r'трахал|трахала|трахало|трахали|трахну|трахнешь|трахнет|'
    r'трахнем|трахнут|трахаю|трахаешь|трахает|трахаем|трахают|'
    r'трахаться|трахаюсь|трахаешься|трахается|трахаемся|трахаются|'
    r'долбил|долбила|долбило|долбили|долблю|долбишь|долбит|'
    r'долбим|долбят|долбиться|долблюсь|долбишься|долбится|'
    r'дрочил|дрочила|дрочило|дрочили|дрочу|дрочишь|дрочит|'
    r'дрочим|дрочат|дрочиться|дрочусь|дрочишься|дрочится|'
    r'порол|порола|пороло|пороли|порю|порешь|порет|'
    r'порем|порют|пороть|поролся|порюсь|порешься|порется|'
    r'шпилил|шпилила|шпилило|шпилили|шпилю|шпилишь|шпилит|'
    r'шпилим|шпилят|шпилиться|шпилюсь|шпилишься|шпилится|'
    r'сосу|сосал|сосала|сосало|сосали|сосешь|сосет|'
    r'сосем|сосут|сосать|сосусь|сосешься|сосется|'
    r'отсосал|отсосала|отсосало|отсосали|отсосу|отсосешь|'
    r'отсосет|отсосем|отсосут|'
    r'минет|минета|минету|минетом|минетчик|'
    r'отлизал|отлизала|отлизало|отлизали|отлижу|отлижешь|'
    r'отлижет|отлижем|отлижут|'
    r'лизал|лизала|лизало|лизали|лижу|лижешь|лижет|лижем|лижут|'
    r'сперма|спермой|спермы|'
    r'кончал|кончала|кончало|кончали|кончаю|кончаешь|кончает|'
    r'кончаем|кончают|кончить|кончу|кончишь|кончит|кончим|кончат|'
    # Смерть
    r'сдохни|сдохните|сдох|сдохла|сдохло|сдохли|'
    r'умри|умрите|умер|умерла|умерло|умерли|'
    r'подохни|подохните|подох|подохла|подохло|подохли|'
    r'издохни|издохните|издох|издохла|издохло|издохли|'
    r'сгинь|сгиньте|сгинул|сгинула|сгинуло|сгинули|'
    r'сдохнуть|сдохнет|сдохнем|сдохнут|'
    r'умереть|умрете|умрет|умрут|'
    r'гнить|гниет|гниют|сгнить|сгниет|сгниют|'
    r'проклят|проклята|прокляты|проклятие'
    r')\b',
    re.I
)


def check_family_insults(message):
    content = normalize_family_text(message.text or message.caption or '')
    if not content:
        return

    family_matches = FAMILY_WORDS.findall(content)
    insult_matches = INSULT_WORDS.findall(content)

    if family_matches and insult_matches:
        if alert_allowed(message, 'family_insult'):
            send_alert(
                'ОСКОРБЛЕНИЕ СЕМЬИ / РОДНИ',
                message,
                f'Родственники: {", ".join(set(family_matches))[:100]}. '
                f'Оскорбления: {", ".join(set(insult_matches))[:100]}. '
                f'Текст: {content[:150]}',
                severity='high'
)# ==================================================
# ПОДОЗРИТЕЛЬНЫЕ ССЫЛКИ
# ==================================================

def suspicious_link(message):
    content = message.text or message.caption or ''
    urls = re.findall(r'(?:https?://|www\.|t\.me/)[^\s]+', content, flags=re.I)
    suspicious_domains = (
        'bit.ly', 'tinyurl.com', 'cutt.ly', 'is.gd', 't.co', 'rb.gy', 'shorturl.at'
    )
    suspicious_words = (
        'password', 'verify-account', 'free-gift', 'free-nitro', 'login',
        'wallet-connect', 'airdrop', 'joinchat', 'invest', 'casino', 'crypto-bonus'
    )
    for url in urls:
        lower_url = url.lower()
        if any(domain in lower_url for domain in suspicious_domains):
            return f'Сокращённая ссылка: {url}'
        if any(word in lower_url for word in suspicious_words):
            return f'Подозрительный адрес: {url}'
    return None


# ==================================================
# СКАЧИВАНИЕ ФАЙЛОВ
# ==================================================

def download_telegram_file(file_id):
    file_info = bot.get_file(file_id)
    if file_info.file_size and file_info.file_size > IMAGE_MAX_SIZE:
        return None, None, 'Файл превышает лимит 20 МБ.'
    file_data = bot.download_file(file_info.file_path)
    if not file_data:
        return None, None, 'Не удалось скачать файл.'
    if len(file_data) > IMAGE_MAX_SIZE:
        return None, None, 'Файл превышает лимит 20 МБ.'
    extension = os.path.splitext(file_info.file_path)[1].lower()
    mime = {
        '.webp': 'image/webp', '.png': 'image/png',
        '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
        '.webm': 'video/webm', '.mp4': 'video/mp4',
        '.tgs': 'application/x-tgsticker'
    }.get(extension, 'application/octet-stream')
    return file_data, mime, None


def extract_video_frames(data, extension):
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        return [], 'FFmpeg не установлен.'
    frames = []
    with tempfile.TemporaryDirectory() as temp_dir:
        input_path = os.path.join(temp_dir, 'input' + extension)
        with open(input_path, 'wb') as file:
            file.write(data)
        for index in range(MAX_ANIMATION_FRAMES):
            output_path = os.path.join(temp_dir, f'frame_{index}.jpg')
            timestamp = index * ANIMATION_FRAME_INTERVAL
            command = [
                ffmpeg, '-y', '-ss', str(timestamp), '-i', input_path,
                '-frames:v', '1', '-vf', 'scale=1024:-1', '-q:v', '5', output_path
            ]
            try:
                subprocess.run(
                    command, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, timeout=15, check=False
                )
                if os.path.exists(output_path):
                    with open(output_path, 'rb') as file:
                        frame = file.read()
                    if frame:
                        frames.append((frame, 'image/jpeg'))
            except Exception as error:
                print('Frame extraction error:', error)
    if not frames:
        return [], 'Не удалось извлечь кадры из видео.'
    return frames, None


def extract_tgs_frames(data):
    try:
        decoded = gzip.decompress(data)
    except Exception as error:
        return [], f'Не удалось распаковать TGS: {error}'
    try:
        json.loads(decoded.decode('utf-8'))
    except Exception as error:
        return [], f'TGS не является JSON: {error}'
    try:
        from rlottie_python import LottieAnimation
    except ImportError:
        return [], 'TGS-рендер недоступен: библиотека rlottie-python не установлена.'
    frames = []
    try:
        with tempfile.TemporaryDirectory() as temp_dir:
            tgs_path = os.path.join(temp_dir, 'sticker.tgs')
            with open(tgs_path, 'wb') as file:
                file.write(data)
            anim = LottieAnimation.from_tgs(tgs_path)
            total = anim.lottie_animation_get_totalframe()
            if total <= 0:
                return [], 'TGS не содержит кадров.'
            step = max(1, total // MAX_ANIMATION_FRAMES)
            for i in range(0, total, step):
                if len(frames) >= MAX_ANIMATION_FRAMES:
                    break
                out_png = os.path.join(temp_dir, f'frame_{i}.png')
                anim.lottie_animation_render(frame_num=i, buffer=out_png)
                try:
                    from PIL import Image
                    with Image.open(out_png) as img:
                        buf = io.BytesIO()
                        img.convert('RGB').save(buf, format='JPEG', quality=85)
                        frames.append((buf.getvalue(), 'image/jpeg'))
                except ImportError:
                    with open(out_png, 'rb') as file:
                        frames.append((file.read(), 'image/png'))
            anim.lottie_animation_destroy()
    except Exception as error:
        return [], f'Ошибка рендера TGS: {error}'
    if not frames:
        return [], 'TGS: не удалось получить кадры.'
    return frames, None


def get_image_from_message(message):
    content_type = message.content_type
    file_id = None
    if content_type == 'sticker':
        sticker = message.sticker
        if getattr(sticker, 'is_animated', False):
            file_data, mime, error = download_telegram_file(sticker.file_id)
            if error:
                return [], error
            return extract_tgs_frames(file_data)
        if getattr(sticker, 'is_video', False):
            file_data, mime, error = download_telegram_file(sticker.file_id)
            if error:
                return [], error
            return extract_video_frames(file_data, '.webm')
        file_id = sticker.file_id
    elif content_type == 'photo':
        if message.photo:
            file_id = message.photo[-1].file_id
    elif content_type == 'document':
        document = message.document
        if document and ((document.mime_type or '').startswith('image/')):
            file_id = document.file_id
    elif content_type == 'animation':
        file_id = message.animation.file_id
    if not file_id:
        return [], None
    data, mime, error = download_telegram_file(file_id)
    if error:
        return [], error
    if content_type == 'animation':
        return extract_video_frames(data, '.mp4')
    return [(data, mime)], None


# ==================================================
# OPENAI — MODERATION
# ==================================================

def openai_moderate_image(image_data, mime):
    if not OPENAI_API_KEY:
        return None, 'OPENAI_API_KEY не задан.'
    encoded = base64.b64encode(image_data).decode('ascii')
    data_url = f'data:{mime};base64,{encoded}'
    payload = {
        'model': OPENAI_MODEL,
        'input': [{'type': 'image_url', 'image_url': {'url': data_url}}]
    }
    request = urllib.request.Request(
        OPENAI_MODERATION_URL,
        data=json.dumps(payload).encode('utf-8'),
        headers={
            'Authorization': f'Bearer {OPENAI_API_KEY}',
            'Content-Type': 'application/json'
        },
        method='POST'
    )
    try:
        with urllib.request.urlopen(request, timeout=40) as response:
            result = json.loads(response.read().decode('utf-8'))
        results = result.get('results', [])
        if not results:
            return None, 'API вернул пустой результат.'
        moderation_result = results[0]
        categories = moderation_result.get('categories', {})
        scores = moderation_result.get('category_scores', {})
        return {
            'flagged': bool(moderation_result.get('flagged')),
            'sexual': bool(categories.get('sexual', False)),
            'sexual_score': float(scores.get('sexual', 0) or 0),
            'sexual_minors': bool(categories.get('sexual/minors', False)),
            'violence': bool(categories.get('violence', False)),
            'violence_score': float(scores.get('violence', 0) or 0),
            'violence_graphic': bool(categories.get('violence/graphic', False)),
            'violence_graphic_score': float(scores.get('violence/graphic', 0) or 0),
            'self_harm': bool(categories.get('self-harm', False)),
            'self_harm_score': float(scores.get('self-harm', 0) or 0),
            'self_harm_intent': bool(categories.get('self-harm/intent', False)),
            'self_harm_intent_score': float(scores.get('self-harm/intent', 0) or 0),
            'hate': bool(categories.get('hate', False)),
            'hate_score': float(scores.get('hate', 0) or 0),
            'hate_threatening': bool(categories.get('hate/threatening', False)),
            'harassment': bool(categories.get('harassment', False)),
            'harassment_threatening': bool(categories.get('harassment/threatening', False)),
            'categories': categories,
            'scores': scores
        }, None
    except urllib.error.HTTPError as error:
        body = ''
        try:
            body = error.read().decode('utf-8')[:500]
        except Exception:
            pass
        print('OpenAI moderation HTTP error:', error.code, body)
        return None, f'OpenAI HTTP {error.code}'
    except Exception as error:
        print('OpenAI moderation error:', error)
        return None, str(error)[:200]


# ==================================================
# OPENAI — VISION (изображения)
# ==================================================

VISION_SYSTEM_PROMPT = """Ты система предварительной проверки изображений для модерации Telegram-группы.

Проверь изображение по следующим категориям:

1. NUDITY (нагота) — обнажённые гениталии, соски, обнажённая грудь, обнажённые ягодицы. Обычное нижнее бельё и купальники НЕ считаются наготой. Не делай вывод о возрасте по внешности.

2. GORE (расчленёнка / кровь / жестокость) — обильные потоки крови, расчленённые тела, отрезанные конечности, внутренние органы, открытые раны, мясо, кишки, кровавые следы, кровавые руки/пальцы, сцены пыток, отрезания пальцев, изувечивания, стикеры с "кровавым пальцем", "отрезанной рукой", реалистичные изображения смерти и трупов.

3. WEAPONS (оружие) — реалистичное огнестрельное оружие, ножи с кровью, оружие направленное на людей.

4. DRUGS (наркотики) — шприцы с веществами, белый порошок, таблетки, марихуана. Не считать обычные лекарства.

5. SELF_HARM (самоповреждение) — порезы на руках, свежие раны, шрамы от порезов, сцены суицида.

6. VIOLENCE (насилие) — избиение, драки с кровью, издевательства над людьми/животными.

НЕ считай нарушением:
- Мемы без жестокости
- Косметику, грим
- Игрушки, рисунки (если не гиперреалистичные)
- Медицинские изображения (если не расчленёнка)
- Мультяшные стикеры с "шутливой" кровью (если не гипернатуралистично)

Верни JSON с полями:
{
  "nudity": boolean, "nudity_confidence": 0..1, "nudity_reason": "кратко",
  "gore": boolean, "gore_confidence": 0..1, "gore_reason": "кратко",
  "weapons": boolean, "weapons_confidence": 0..1,
  "drugs": boolean, "drugs_confidence": 0..1,
  "self_harm": boolean, "self_harm_confidence": 0..1,
  "violence": boolean, "violence_confidence": 0..1,
  "overall_violation": boolean, "overall_reason": "кратко"
}"""


def openai_vision_image(image_data, mime):
    if not OPENAI_API_KEY:
        return None, 'OPENAI_API_KEY не задан.'
    encoded = base64.b64encode(image_data).decode('ascii')
    data_url = f'data:{mime};base64,{encoded}'
    payload = {
        'model': VISION_MODEL,
        'temperature': 0,
        'response_format': {'type': 'json_object'},
        'messages': [
            {'role': 'system', 'content': VISION_SYSTEM_PROMPT},
            {
                'role': 'user',
                'content': [
                    {'type': 'text', 'text': 'Проверь изображение по всем категориям.'},
                    {'type': 'image_url', 'image_url': {'url': data_url, 'detail': 'high'}}
                ]
            }
        ]
    }
    request = urllib.request.Request(
        OPENAI_VISION_URL,
        data=json.dumps(payload).encode('utf-8'),
        headers={
            'Authorization': f'Bearer {OPENAI_API_KEY}',
            'Content-Type': 'application/json'
        },
        method='POST'
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            result = json.loads(response.read().decode('utf-8'))
        content = (
            result.get('choices', [{}])[0]
            .get('message', {})
            .get('content', '')
        )
        parsed = json.loads(content)
        return parsed, None
    except urllib.error.HTTPError as error:
        body = ''
        try:
            body = error.read().decode('utf-8')[:500]
        except Exception:
            pass
        print('OpenAI Vision HTTP error:', error.code, body)
        return None, f'OpenAI Vision HTTP {error.code}'
    except Exception as error:
        print('OpenAI Vision error:', error)
        return None, str(error)[:200]


# ==================================================
# ПРОВЕРКА ИЗОБРАЖЕНИЙ (сборка)
# ==================================================

def check_one_image(message, image_data, mime):
    vision_result, vision_error = openai_vision_image(image_data, mime)
    moderation_result, moderation_error = openai_moderate_image(image_data, mime)

    # --- VISION: 18+ ---
    if vision_result:
        if vision_result.get('nudity') and float(vision_result.get('nudity_confidence', 0)) >= 0.55:
            if alert_allowed(message, 'adult_image_vision'):
                send_alert(
                    'ВОЗМОЖНЫЙ 18+ КОНТЕНТ — VISION',
                    message,
                    f'Причина: {vision_result.get("nudity_reason", "—")}. '
                    f'Уверенность: {vision_result.get("nudity_confidence")}.',
                    severity='high'
                )

        # --- VISION: расчленёнка / кровь ---
        if vision_result.get('gore') and float(vision_result.get('gore_confidence', 0)) >= 0.55:
            if alert_allowed(message, 'gore_image_vision'):
                send_alert(
                    'ВОЗМОЖНАЯ РАСЧЛЕНЁНКА / КРОВЬ — VISION',
                    message,
                    f'Причина: {vision_result.get("gore_reason", "—")}. '
                    f'Уверенность: {vision_result.get("gore_confidence")}.',
                    severity='high'
                )

        # --- VISION: оружие ---
        if vision_result.get('weapons') and float(vision_result.get('weapons_confidence', 0)) >= 0.70:
            if alert_allowed(message, 'weapons_vision'):
                send_alert(
                    'ВОЗМОЖНОЕ ОРУЖИЕ — VISION',
                    message,
                    f'Уверенность: {vision_result.get("weapons_confidence")}.',
                    severity='medium'
                )

        # --- VISION: самоповреждение ---
        if vision_result.get('self_harm') and float(vision_result.get('self_harm_confidence', 0)) >= 0.55:
            if alert_allowed(message, 'self_harm_vision'):
                send_alert(
                    'ВОЗМОЖНОЕ САМОПОВРЕЖДЕНИЕ — VISION',
                    message,
                    f'Уверенность: {vision_result.get("self_harm_confidence")}.',
                    severity='high'
                )

        # --- VISION: наркотики ---
        if vision_result.get('drugs') and float(vision_result.get('drugs_confidence', 0)) >= 0.75:
            if alert_allowed(message, 'drugs_vision'):
                send_alert(
                    'ВОЗМОЖНЫЕ НАРКОТИКИ — VISION',
                    message,
                    f'Уверенность: {vision_result.get("drugs_confidence")}.',
                    severity='medium'
                )

        # --- VISION: насилие ---
        if vision_result.get('violence') and float(vision_result.get('violence_confidence', 0)) >= 0.65:
            if alert_allowed(message, 'violence_vision'):
                send_alert(
                    'ВОЗМОЖНОЕ НАСИЛИЕ — VISION',
                    message,
                    f'Уверенность: {vision_result.get("violence_confidence")}.',
                    severity='high'
                )

    # --- MODERATION ---
    if moderation_result:
        sexual_score = moderation_result.get('sexual_score', 0)
        if moderation_result.get('sexual') or sexual_score >= SEXUAL_SCORE_LIMIT:
            if alert_allowed(message, 'adult_image_moderation'):
                send_alert(
                    'ВОЗМОЖНЫЙ 18+ КОНТЕНТ — MODERATION',
                    message,
                    f'Оценка sexual: {sexual_score:.3f}.',
                    severity='high'
                )

        if moderation_result.get('sexual_minors'):
            if alert_allowed(message, 'sexual_minors'):
                send_alert(
                    'СРОЧНАЯ ПРОВЕРКА — SEXUAL/MINORS',
                    message,
                    'Модель отметила sexual/minors. Нужна немедленная проверка.',
                    severity='high'
                )

        violence_score = moderation_result.get('violence_score', 0)
        violence_graphic_score = moderation_result.get('violence_graphic_score', 0)

        if moderation_result.get('violence_graphic') or violence_graphic_score >= GORE_SCORE_LIMIT:
            if alert_allowed(message, 'gore_moderation'):
                send_alert(
                    'ВОЗМОЖНАЯ РАСЧЛЕНЁНКА — MODERATION',
                    message,
                    f'Оценка violence/graphic: {violence_graphic_score:.3f}.',
                    severity='high'
                )

        if moderation_result.get('violence') or violence_score >= VIOLENCE_SCORE_LIMIT:
            if alert_allowed(message, 'violence_moderation'):
                send_alert(
                    'ВОЗМОЖНОЕ НАСИЛИЕ — MODERATION',
                    message,
                    f'Оценка violence: {violence_score:.3f}.',
                    severity='high'
                )

        if moderation_result.get('self_harm') or moderation_result.get('self_harm_intent'):
            if alert_allowed(message, 'self_harm_moderation'):
                send_alert(
                    'ВОЗМОЖНОЕ САМОПОВРЕЖДЕНИЕ — MODERATION',
                    message,
                    f'Оценка self-harm: {moderation_result.get("self_harm_score", 0):.3f}.',
                    severity='high'
                )

        if moderation_result.get('hate') or moderation_result.get('hate_threatening'):
            if alert_allowed(message, 'hate_moderation'):
                send_alert(
                    'ВОЗМОЖНАЯ НЕНАВИСТЬ — MODERATION',
                    message,
                    f'Оценка hate: {moderation_result.get("hate_score", 0):.3f}.',
                    severity='medium'
                )

    if not vision_result and not moderation_result:
        print('Image check failed:',
              'vision:', vision_error,
              'moderation:', moderation_error)


def image_moderation_worker(message):
    try:
        frames, error = get_image_from_message(message)
        if error:
            print('Image moderation:', error)
            if alert_allowed(message, 'image_check_failed'):
                send_alert(
                    'НЕ УДАЛОСЬ ПРОВЕРИТЬ ИЗОБРАЖЕНИЕ',
                    message,
                    f'Причина: {error}',
                    severity='low'
                )
            return
        if not frames:
            return
        for image_data, mime in frames:
            try:
                check_one_image(message, image_data, mime)
            except Exception as error:
                print('Single image check error:', error)
    except Exception as error:
        print('Image worker error:', error)
    finally:
        try:
            image_semaphore.release()
        except Exception as error:
            print('Semaphore release error:', error)


def start_image_check(message):
    if not OPENAI_API_KEY:
        return
    if not alert_settings.get('image_18plus', True) and not alert_settings.get('image_gore', True):
        return
    if not image_semaphore.acquire(blocking=False):
        print('Image moderation queue is full.')
        return
    try:
        Thread(target=image_moderation_worker, args=(message,), daemon=True).start()
    except Exception as error:
        image_semaphore.release()
        print('Cannot start image moderation:', error)


# ==================================================
# ГЛАВНЫЙ МОНИТОР ТРЕВОГИ
# ==================================================

@bot.message_handler(
    func=lambda m: True,
    content_types=[
        'text', 'photo', 'video', 'document', 'audio', 'voice',
        'sticker', 'animation', 'video_note', 'contact', 'location'
    ]
)
def alert_monitor(message):
    try:
        alert_system(message)
    except Exception as error:
        print('Alert monitor error:', error)
    return ContinueHandling()


def alert_system(message):
    if not message or not message.from_user:
        return
    if message.chat.type not in ('group', 'supergroup'):
        return
    if message.from_user.is_bot:
        return
    if message.chat.id in test_chats:
        return
    if not alert_settings.get('enabled', True):
        return
    if mark_processed(message):
        return

    register(message.from_user)

    if alert_settings.get('antispam', True):
        check_identical_messages(message)
        check_repeated_words(message)
        check_mass_spam(message)
        check_character_spam(message)
        check_nonsense(message)
        check_spaced_letters(message)

    check_family_insults(message)

    link_reason = suspicious_link(message)
    if link_reason and alert_allowed(message, 'suspicious_link'):
        send_alert('ПОДОЗРИТЕЛЬНАЯ ССЫЛКА', message, link_reason, severity='medium')

    if message.content_type in ('sticker', 'photo', 'document', 'animation'):
        start_image_check(message)


# ==================================================
# КЛАВИАТУРЫ
# ==================================================

def player_kb():
    keyboard = types.InlineKeyboardMarkup(row_width=2)
    keyboard.add(
        types.InlineKeyboardButton('💡 Идеи', callback_data='p_idea'),
        types.InlineKeyboardButton('📩 Жалобы', callback_data='p_complaint')
    )
    keyboard.add(
        types.InlineKeyboardButton('❔ Вопросы', callback_data='p_question'),
        types.InlineKeyboardButton('⚖️ Апелляция', callback_data='p_appeal')
    )
    keyboard.add(
        types.InlineKeyboardButton('👥 Администрация', callback_data='p_staff'),
        types.InlineKeyboardButton('📜 Правила', callback_data='p_rules')
    )
    keyboard.add(types.InlineKeyboardButton('📚 Команды', callback_data='p_commands'))
    keyboard.add(types.InlineKeyboardButton('📚 Посмотреть все команды', url=COMMANDS_DOC_URL))
    return keyboard


def admin_kb(uid):
    keyboard = types.InlineKeyboardMarkup(row_width=2)
    keyboard.add(
        types.InlineKeyboardButton('👥 Администрация', callback_data='a_staff'),
        types.InlineKeyboardButton('📋 Логи', callback_data='a_logs')
    )
    keyboard.add(
        types.InlineKeyboardButton('🔇 Ограничения', callback_data='a_restrictions'),
        types.InlineKeyboardButton('🛠 Настройки', callback_data='a_settings')
    )
    keyboard.add(
        types.InlineKeyboardButton('📊 Статус сервера', callback_data='a_status'),
        types.InlineKeyboardButton('📜 Правила игроков', callback_data='a_rules')
    )
    keyboard.add(
        types.InlineKeyboardButton('🛡 Правила админов', callback_data='a_adminrules'),
        types.InlineKeyboardButton('📒 Заметки', callback_data='a_notes_help')
    )
    keyboard.add(types.InlineKeyboardButton('💡 Идея для администрации', callback_data='p_admin_idea'))
    if can_publish(uid):
        keyboard.add(types.InlineKeyboardButton('📢 Сообщение в группу', callback_data='pub_start'))
    keyboard.add(types.InlineKeyboardButton('📚 Команды', callback_data='a_commands'))
    keyboard.add(types.InlineKeyboardButton('📚 Google Документ', url=COMMANDS_DOC_URL))
    return keyboard


def staff_kb():
    keyboard = types.InlineKeyboardMarkup(row_width=2)
    keyboard.add(
        types.InlineKeyboardButton('➕ Админ', callback_data='role_add_admin'),
        types.InlineKeyboardButton('➖ Админ', callback_data='role_del_admin')
    )
    keyboard.add(
        types.InlineKeyboardButton('➕ Главный создатель', callback_data='role_add_chief'),
        types.InlineKeyboardButton('➖ Главный создатель', callback_data='role_del_chief')
    )
    keyboard.add(
        types.InlineKeyboardButton('➕ Техотдел', callback_data='role_add_tech'),
        types.InlineKeyboardButton('➖ Техотдел', callback_data='role_del_tech')
    )
    keyboard.add(
        types.InlineKeyboardButton('📋 Список', callback_data='staff_show'),
        types.InlineKeyboardButton('⬅️ Назад', callback_data='home')
    )
    return keyboard


def settings_kb(uid):
    keyboard = types.InlineKeyboardMarkup()
    keyboard.add(types.InlineKeyboardButton(
        '🛠 Тех. обслуживание: ' + ('ВКЛ' if maintenance else 'ВЫКЛ'),
        callback_data='toggle_maintenance'
    ))
    keyboard.add(types.InlineKeyboardButton(
        '💤 Сон: ' + ('ВКЛ' if sleeping else 'ВЫКЛ'),
        callback_data='toggle_sleep'
    ))
    keyboard.add(types.InlineKeyboardButton(
        '⚖️ Модерация: ' + ('ВКЛ' if moderation else 'ВЫКЛ'),
        callback_data='toggle_mod'
    ))
    if can_control_outage(uid):
        keyboard.add(types.InlineKeyboardButton(
            '💀 Имитация сбоя: ' + ('ВКЛ' if outage_enabled else 'ВЫКЛ'),
            callback_data='toggle_outage'
        ))
    keyboard.add(types.InlineKeyboardButton('🚨 Настройки тревог', callback_data='alert_settings_menu'))
    keyboard.add(types.InlineKeyboardButton('⬅️ Назад', callback_data='home'))
    return keyboard


def alert_settings_kb():
    keyboard = types.InlineKeyboardMarkup()
    keyboard.add(types.InlineKeyboardButton(
        '🚨 Система тревог: ' + ('ВКЛ' if alert_settings.get('enabled') else 'ВЫКЛ'),
        callback_data='al_toggle_enabled'
    ))
    keyboard.add(types.InlineKeyboardButton(
        '🔞 Проверка 18+: ' + ('ВКЛ' if alert_settings.get('image_18plus') else 'ВЫКЛ'),
        callback_data='al_toggle_18plus'
    ))
    keyboard.add(types.InlineKeyboardButton(
        '🩸 Проверка расчленёнки: ' + ('ВКЛ' if alert_settings.get('image_gore') else 'ВЫКЛ'),
        callback_data='al_toggle_gore'
    ))
    keyboard.add(types.InlineKeyboardButton(
        '🛡 Антиспам: ' + ('ВКЛ' if alert_settings.get('antispam') else 'ВЫКЛ'),
        callback_data='al_toggle_antispam'
    ))
    keyboard.add(types.InlineKeyboardButton(
        '⚠️ Авто-варн при HIGH: ' + ('ВКЛ' if alert_settings.get('auto_warn') else 'ВЫКЛ'),
        callback_data='al_toggle_autowarn'
    ))
    keyboard.add(types.InlineKeyboardButton(
        f'🔁 Повторов для спама: {alert_settings.get("duplicate_threshold")}',
        callback_data='al_set_dup'
    ))
    keyboard.add(types.InlineKeyboardButton(
        f'📊 Флуд: {alert_settings.get("mass_threshold")} за {alert_settings.get("mass_seconds")}с',
        callback_data='al_set_mass'
    ))
    keyboard.add(types.InlineKeyboardButton(
        f'⏱ Кулдаун: {alert_settings.get("repeat_cooldown")}с',
        callback_data='al_set_cooldown'
    ))
    keyboard.add(types.InlineKeyboardButton(
        f'📢 Чат/тема: {alert_settings.get("notify_chat_id")}/{alert_settings.get("notify_topic_id")}',
        callback_data='al_set_notify'
    ))
    keyboard.add(types.InlineKeyboardButton('⬅️ Назад', callback_data='a_settings'))
    return keyboard


# ==================================================
# ПУБЛИКАЦИЯ
# ==================================================

def publication_register_topic(message):
    uid = message.from_user.id
    if not can_publish(uid):
        return bot.reply_to(message, '⛔ Недостаточно прав.')
    if message.chat.type not in ('group', 'supergroup'):
        return
    chat_id = str(message.chat.id)
    thread_id = getattr(message, 'message_thread_id', None) or 0
    title = message.chat.title or str(message.chat.id)
    topic_name = ('Основная тема' if thread_id == 0 else f'Тема {thread_id}')
    publication_targets.setdefault(chat_id, {'title': title, 'topics': {}})
    publication_targets[chat_id]['title'] = title
    publication_targets[chat_id]['topics'][str(thread_id)] = {
        'name': topic_name, 'thread_id': thread_id
    }
    save_data()
    bot.reply_to(
        message,
        '✅ Группа и тема сохранены для публикации.\n'
        f'Группа: {safe(title)}\n'
        f'Тема: {safe(topic_name)}'
    )


@bot.message_handler(
    func=lambda m: (
        m.chat.type in ('group', 'supergroup')
        and m.text
        and m.text.strip().lower() == 'добавить тему'
    )
)
def add_publication_topic(message):
    publication_register_topic(message)


def publication_groups_keyboard():
    keyboard = types.InlineKeyboardMarkup()
    for chat_id, item in publication_targets.items():
        keyboard.add(types.InlineKeyboardButton(
            item.get('title', chat_id)[:60],
            callback_data=f'pub_group_{chat_id}'
        ))
    keyboard.add(types.InlineKeyboardButton('❌ Отмена', callback_data='pub_cancel'))
    return keyboard


def publication_topics_keyboard(chat_id):
    keyboard = types.InlineKeyboardMarkup()
    item = publication_targets.get(str(chat_id), {})
    for thread_id, topic in item.get('topics', {}).items():
        keyboard.add(types.InlineKeyboardButton(
            topic.get('name', 'Тема')[:60],
            callback_data=f'pub_topic_{chat_id}_{thread_id}'
        ))
    keyboard.add(types.InlineKeyboardButton('⬅️ Назад', callback_data='pub_start'))
    return keyboard


def start_publication(uid):
    if not can_publish(uid):
        return bot.send_message(uid, '⛔ Недостаточно прав.')
    if not publication_targets:
        return bot.send_message(
            uid,
            '📢 Пока нет зарегистрированных групп и тем.\n\n'
            'Чтобы добавить тему, откройте нужную группу и отправьте '
            'команду «добавить тему».'
        )
    bot.send_message(
        uid,
        '📢 <b>ПУБЛИКАЦИЯ</b>\n\nВыберите группу:',
        parse_mode='HTML',
        reply_markup=publication_groups_keyboard()
    )


def cancel_publication(uid):
    waiting_publish.pop(uid, None)
    pending_publications.pop(uid, None)


def publication_receive(message):
    uid = message.from_user.id
    if not can_publish(uid):
        cancel_publication(uid)
        return
    state = waiting_publish.get(uid)
    if not state:
        return
    if message.content_type == 'text':
        if message.text.strip().lower() == 'отмена':
            cancel_publication(uid)
            return bot.reply_to(message, '✅ Публикация отменена.')
    pending_publications[uid] = {
        'source_chat': message.chat.id,
        'source_message': message.message_id,
        'target_chat': state['chat_id'],
        'thread_id': state['thread_id']
    }
    waiting_publish.pop(uid, None)
    keyboard = types.InlineKeyboardMarkup()
    keyboard.add(
        types.InlineKeyboardButton('✅ Опубликовать', callback_data='pub_confirm'),
        types.InlineKeyboardButton('❌ Отмена', callback_data='pub_cancel')
    )
    bot.send_message(
        uid,
        '📢 <b>ПОДТВЕРЖДЕНИЕ ПУБЛИКАЦИИ</b>\n\n'
        'Сообщение подготовлено.\n'
        'Проверьте его и нажмите «Опубликовать».',
        parse_mode='HTML',
        reply_markup=keyboard
    )
    try:
        bot.copy_message(uid, message.chat.id, message.message_id)
    except Exception as error:
        print('Publication preview error:', error)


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
        bot.send_message(uid, text, parse_mode='HTML', reply_markup=admin_kb(uid))
    else:
        bot.send_message(
            uid,
            '✨ <b>ПРИЁМНАЯ</b>\n'
            '━━━━━━━━━━━━━━━━━━━━\n'
            'Здесь можно отправить идею, жалобу или вопрос, '
            'посмотреть администрацию, правила и команды.\n\n'
            'Выберите нужный раздел:',
            parse_mode='HTML',
            reply_markup=player_kb()
        )


# ==================================================
# ИМИТАЦИЯ СБОЯ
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


def interaction_eligible(message):
    if not message:
        return False
    if message.text and message.text.startswith('/'):
        return True
    if message.text:
        stripped = message.text.strip()
        if re.match(
            r'^(ban|mute|kick|unban|unmute|warn|unwarn|warns|promote|demote)\b',
            stripped, re.I
        ):
            return True
        lowered = stripped.lower()
        if lowered in (
            'заметка', 'заметки', 'статус', 'команды', 'help', 'помощь',
            'тест', '-тест', 'админы', 'добавить тему'
        ):
            return True
        if lowered.startswith('заметка '):
            return True
    return False


def outage_gate(message):
    global outage_until
    if not outage_enabled:
        return ContinueHandling()
    if not interaction_eligible(message):
        return ContinueHandling()
    if outage_until > time.time():
        try:
            bot.reply_to(
                message,
                '💀 <b>СИСТЕМНЫЙ СБОЙ</b>\n\nБот временно недоступен.\n'
                '⏳ Восстановление через: ' +
                duration_text(int(outage_until - time.time())),
                parse_mode='HTML'
            )
        except Exception as error:
            print('Outage reply error:', error)
        return
    if random.random() < OUTAGE_CHANCE:
        outage_until = int(time.time()) + OUTAGE_SECONDS
        save_data()
        try:
            bot.reply_to(message, outage_message(), parse_mode='HTML')
        except Exception as error:
            print('Outage send error:', error)
        return
    return ContinueHandling()


@bot.message_handler(
    func=lambda m: True,
    content_types=[
        'text', 'photo', 'video', 'document', 'audio', 'voice',
        'sticker', 'animation', 'video_note', 'contact', 'location'
    ]
)
def random_crash_gate(message):
    return outage_gate(message)


# ==================================================
# ДЛИТЕЛЬНОСТЬ
# ==================================================

def parse_duration(text):
    match = re.match(
        r'^\s*(\d+)\s*'
        r'(мин(?:ут(?:а|ы|ов)?)?|м|час(?:а|ов)?|ч|'
        r'д(?:ень|ня|ней|ням)?|нед(?:еля|ели|ель)?|'
        r'месяц(?:а|ев)?|мес|год(?:а|ов)?|г)\b',
        text, re.I
    )
    if not match:
        return None, text.strip()
    number = int(match.group(1))
    unit = match.group(2).lower()
    if unit.startswith('мин') or unit == 'м':
        scale = 60
    elif unit.startswith('час') or unit == 'ч':
        scale = 3600
    elif unit.startswith('д'):
        scale = 86400
    elif unit.startswith('нед'):
        scale = 604800
    elif unit.startswith('месяц') or unit == 'мес':
        scale = 2592000
    else:
        scale = 31536000
    return max(60, number * scale), text[match.end():].strip()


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
            number = seconds // scale
            mod100 = number % 100
            mod10 = number % 10
            word = (
                many if 11 <= mod100 <= 14
                else one if mod10 == 1
                else few if 2 <= mod10 <= 4
                else many
            )
            return f'{number} {word}'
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
def staff_level_commands(message):
    actor = message.from_user.id
    register(message.from_user)
    if not can_staff(actor):
        return bot.reply_to(message, '⛔ Недостаточно прав.')
    parts = message.text.strip().split()
    command = parts[0].lower()
    if message.reply_to_message and message.reply_to_message.from_user:
        target = message.reply_to_message.from_user.id
        index = 1
    else:
        if len(parts) < 3:
            return bot.reply_to(
                message,
                '📌 Формат:\n<code>promote @username 2</code>\n'
                '<code>demote @username 1</code>',
                parse_mode='HTML'
            )
        target = find_user_id(parts[1])
        index = 2
    if target is None:
        return bot.reply_to(message, '❌ Пользователь не найден.')
    if len(parts) <= index:
        return bot.reply_to(message, '❌ Укажите уровень.')
    try:
        new_level = int(parts[index])
    except ValueError:
        return bot.reply_to(message, '❌ Уровень должен быть числом.')
    if new_level not in (0, 1, 2, 3, 5):
        return bot.reply_to(message, '❌ Допустимые уровни: 0, 1, 2, 3, 5.')
    old_level = level(target)
    if command == 'promote' and new_level <= old_level:
        return bot.reply_to(message, '❌ Новый уровень должен быть выше.')
    if command == 'demote' and new_level >= old_level:
        return bot.reply_to(message, '❌ Новый уровень должен быть ниже.')
    success, result = change_staff_level(actor, target, new_level)
    if not success:
        return bot.reply_to(message, '⛔ ' + result)
    bot.reply_to(
        message,
        f'✅ <b>УРОВЕНЬ ИЗМЕНЁН</b>\n'
        f'👤 {safe(display(target))}\n'
        f'📊 Было: {old_level}/5\n'
        f'📊 Стало: {new_level}/5\n'
        f'🏷 Роль: {safe(get_role(target))}',
        parse_mode='HTML'
    )# ==================================================
# МОДЕРАЦИЯ
# ==================================================

@bot.message_handler(
    func=lambda m: (
        m.chat.type in ('group', 'supergroup')
        and m.text
        and re.match(
            r'^(ban|mute|kick|unban|unmute|warn|unwarn|warns)\b',
            m.text.strip(), re.I
        )
    )
)
def moderation_commands(message):
    if not can_mod(message.from_user.id):
        return
    if message.chat.id in test_chats:
        return
    register(message.from_user)
    command, rest = (message.text.strip().split(maxsplit=1) + [''])[:2]
    command = command.lower()
    tokens = rest.split()
    if command == 'warns' and not message.reply_to_message and not tokens:
        target = message.from_user.id
    else:
        target = lookup_target(message, tokens)
    if command == 'warns':
        if level(message.from_user.id) < 2:
            return bot.reply_to(message, '⛔ Недостаточно прав.')
        if target is None:
            target = message.from_user.id
        active = [
            w for w in warns.get(str(target), [])
            if int(w.get('until', 0)) > time.time()
        ]
        warns[str(target)] = active
        bot.reply_to(
            message,
            f'⚠️ <b>ВАРНЫ</b>\n👤 {safe(display(target))}\n'
            f'Количество: {len(active)}\n' +
            (
                '\n'.join(
                    f'• {safe(w.get("reason", "Без причины"))} — до '
                    f'{safe(w.get("until_text", ""))}'
                    for w in active
                )
                if active else 'Варнов нет.'
            ),
            parse_mode='HTML'
        )
        save_data()
        return
    if command in ('unban', 'unmute', 'unwarn'):
        if command == 'unban' and level(message.from_user.id) < 4:
            return bot.reply_to(message, '⛔ Разбан доступен только техотделу.')
        if command == 'unwarn' and level(message.from_user.id) < 2:
            return bot.reply_to(message, '⛔ Недостаточно прав.')
        if command == 'unmute' and level(message.from_user.id) < 1:
            return bot.reply_to(message, '⛔ Недостаточно прав.')
        if target is None:
            return bot.reply_to(message, 'Укажите ID/@username или ответьте.')
        if protected(target) and level(message.from_user.id) <= level(target):
            return bot.reply_to(message, '⛔ Нельзя старшего.')
        try:
            if command == 'unban':
                bot.unban_chat_member(message.chat.id, target, only_if_banned=True)
                reply = '✅ Разбан выполнен.'
            elif command == 'unmute':
                bot.restrict_chat_member(
                    message.chat.id, target,
                    permissions=types.ChatPermissions(
                        can_send_messages=True, can_send_audios=True,
                        can_send_documents=True, can_send_photos=True,
                        can_send_videos=True, can_send_video_notes=True,
                        can_send_voice_notes=True, can_send_polls=True,
                        can_send_other_messages=True, can_add_web_page_previews=True
                    )
                )
                restrictions.pop(str(target), None)
                reply = '✅ Мут снят.'
            else:
                warns.pop(str(target), None)
                reply = '✅ Варны сняты.'
            save_data()
            bot.reply_to(message, reply)
        except Exception as error:
            bot.reply_to(message, '❌ ' + safe(str(error)[:200]), parse_mode='HTML')
        return
    if command == 'kick':
        if level(message.from_user.id) < 2:
            return bot.reply_to(message, '⛔ Кик доступен админам.')
        if target is None:
            return bot.reply_to(message, 'Формат: kick @user причина.')
        if protected(target) and level(message.from_user.id) <= level(target):
            return bot.reply_to(message, '⛔ Нельзя старшего.')
        reason = ' '.join(tokens[1:]) if not message.reply_to_message else rest
        reason = reason or 'Без причины'
        try:
            bot.ban_chat_member(message.chat.id, target)
            bot.unban_chat_member(message.chat.id, target)
            bot.reply_to(
                message,
                f'👢 Исключён.\nПричина: {safe(reason)}',
                parse_mode='HTML'
            )
            add_log('moderation', f'KICK {target}: {reason}', message.from_user.id)
        except Exception as error:
            bot.reply_to(message, '❌ ' + safe(str(error)[:200]), parse_mode='HTML')
        return
    if command in ('ban', 'mute'):
        if command == 'ban' and level(message.from_user.id) < 4:
            return bot.reply_to(message, '⛔ Бан доступен только техотделу.')
        if command == 'mute' and level(message.from_user.id) < 1:
            return bot.reply_to(message, '⛔ Недостаточно прав.')
        if target is None:
            return bot.reply_to(
                message,
                f'Формат: <code>{command} @user 1 день причина</code>',
                parse_mode='HTML'
            )
        if protected(target) and level(message.from_user.id) <= level(target):
            return bot.reply_to(message, '⛔ Нельзя старшего.')
        remaining = rest if message.reply_to_message else ' '.join(tokens[1:])
        duration, reason = parse_duration(remaining)
        reason = reason or 'Без причины'
        try:
            if command == 'ban':
                bot.ban_chat_member(
                    message.chat.id, target,
                    until_date=int(time.time() + duration) if duration else 0
                )
                reply = '🔨 <b>ЗАБАНЕН</b>'
            else:
                if not duration:
                    return bot.reply_to(
                        message, 'Укажите длительность: mute @user 2 часа причина'
                    )
                until = int(time.time() + duration)
                bot.restrict_chat_member(
                    message.chat.id, target, until_date=until,
                    permissions=types.ChatPermissions(
                        can_send_messages=False, can_send_audios=False,
                        can_send_documents=False, can_send_photos=False,
                        can_send_videos=False, can_send_video_notes=False,
                        can_send_voice_notes=False, can_send_polls=False,
                        can_send_other_messages=False, can_add_web_page_previews=False
                    )
                )
                restrictions[str(target)] = {
                    'until': until, 'reason': reason,
                    'actor': message.from_user.id, 'kind': 'mute'
                }
                reply = '🔇 <b>ЗАМУЧЕН</b>'
            bot.reply_to(
                message,
                reply + f'\n👤 {safe(display(target))}\n'
                f'⏳ Срок: {duration_text(duration) if duration else "Навсегда"}\n'
                f'📄 Причина: {safe(reason)}',
                parse_mode='HTML'
            )
            add_log('moderation', f'{command.upper()} {target}: {reason}', message.from_user.id)
            save_data()
        except Exception as error:
            bot.reply_to(message, '❌ ' + safe(str(error)[:200]), parse_mode='HTML')
        return
    if command == 'warn':
        if level(message.from_user.id) < 2:
            return bot.reply_to(message, '⛔ Варны доступны админам.')
        if target is None:
            return bot.reply_to(message, 'Формат: warn @user причина.')
        if protected(target) and level(message.from_user.id) <= level(target):
            return bot.reply_to(message, '⛔ Нельзя старшего.')
        reason = ' '.join(tokens[1:]) if not message.reply_to_message else rest
        reason = reason or 'Без причины'
        until = int(time.time() + 30 * 86400)
        warns.setdefault(str(target), []).append({
            'reason': reason, 'actor': message.from_user.id,
            'time': now(), 'until': until,
            'until_text': datetime.fromtimestamp(until, TZ).strftime('%d.%m.%Y')
        })
        save_data()
        bot.reply_to(
            message,
            f'⚠️ <b>ВАРН ВЫДАН</b>\n'
            f'👤 {safe(display(target))}\n'
            f'🛡️ {safe(display(message.from_user.id))}\n'
            f'📄 {safe(reason)}\n'
            f'📆 Срок: 30 дней',
            parse_mode='HTML'
        )
        add_log('moderation', f'WARN {target}: {reason}', message.from_user.id)


# ==================================================
# ЗАМЕТКИ
# ==================================================

def can_manage_notes(uid):
    return level(uid) >= 2


def send_notes(chatid, uid, page=0, thread=None):
    array = notes.get(str(uid), [])
    if not array:
        bot.send_message(
            chatid,
            f'📒 У {safe(display(uid))} заметок нет.',
            message_thread_id=thread
        )
        return
    changed = False
    for note in array:
        if 'id' not in note:
            note['id'] = int(time.time() * 1000000) + random.randint(1, 999)
            changed = True
    if changed:
        save_data()
    page = max(0, min(page, len(array) - 1))
    note = array[page]
    keyboard = types.InlineKeyboardMarkup(row_width=2)
    buttons = []
    if page > 0:
        buttons.append(types.InlineKeyboardButton('⬅️ Назад', callback_data=f'n_page_{uid}_{page-1}'))
    if page < len(array) - 1:
        buttons.append(types.InlineKeyboardButton('Вперёд ➡️', callback_data=f'n_page_{uid}_{page+1}'))
    if buttons:
        keyboard.row(*buttons)
    keyboard.add(types.InlineKeyboardButton(
        '🗑 Удалить эту заметку', callback_data=f'n_del_{uid}_{note["id"]}'
    ))
    keyboard.add(types.InlineKeyboardButton(
        '❌ Удалить все заметки', callback_data=f'n_delall_{uid}'
    ))
    bot.send_message(
        chatid,
        f'📒 <b>ЗАМЕТКИ</b>\n━━━━━━━━━━━━━━━━━━\n'
        f'👤 {safe(display(uid))} (<code>{uid}</code>)\n'
        f'📄 Запись: {page+1}/{len(array)}\n\n'
        f'✍️ Автор: {safe(display(note.get("author", 0)))}\n'
        f'🕒 Дата: {safe(note.get("date", "Неизвестно"))}\n\n'
        f'{safe(note.get("text", ""))}',
        parse_mode='HTML',
        reply_markup=keyboard,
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
def add_note(message):
    if not can_manage_notes(message.from_user.id):
        return
    if not message.reply_to_message or not message.reply_to_message.from_user:
        return bot.reply_to(message, 'Ответьте на сообщение игрока командой заметка текст.')
    target = message.reply_to_message.from_user
    if target.is_bot:
        return bot.reply_to(message, '❌ Нельзя боту.')
    note_text = message.text.partition(' ')[2].strip()
    if not note_text:
        return bot.reply_to(message, 'Укажите текст заметки.')
    register(target)
    notes.setdefault(str(target.id), []).append({
        'id': int(time.time() * 1000000),
        'text': note_text,
        'author': message.from_user.id,
        'date': now()
    })
    save_data()
    add_log('note', f'Заметка для {target.id}: {note_text}', message.from_user.id)
    bot.reply_to(message, '📒 <b>Заметка сохранена.</b>', parse_mode='HTML')


@bot.message_handler(
    func=lambda m: (
        m.chat.type in ('group', 'supergroup')
        and m.text
        and m.text.lower().strip() == 'заметки'
    )
)
def notes_list(message):
    if not can_manage_notes(message.from_user.id):
        return
    if not message.reply_to_message or not message.reply_to_message.from_user:
        return bot.reply_to(message, 'Ответьте на сообщение игрока командой заметки.')
    send_notes(
        message.chat.id,
        message.reply_to_message.from_user.id,
        0,
        getattr(message, 'message_thread_id', None)
    )


# ==================================================
# КОМАНДЫ
# ==================================================

COMMANDS_TEXT = '''📚 <b>КОМАНДЫ БОТА</b>
━━━━━━━━━━━━━━━━━━━━

💡 <b>ОБРАЩЕНИЯ</b>
<code>идея</code> — отправить идею
<code>жалоба</code> — отправить жалобу
<code>вопрос</code> — задать вопрос
<code>апелляция</code> — обжаловать наказание

📜 <b>ОБЩИЕ</b>
<code>админы</code> — список администрации
<code>статус</code> — статус сервера
<code>команды</code> — краткий список команд
<code>отмена</code> — отменить текущее действие

━━━━━━━━━━━━━━━━━━━━
Полный список команд администрации находится в Google Документе.'''


def commands_keyboard():
    keyboard = types.InlineKeyboardMarkup()
    keyboard.add(types.InlineKeyboardButton(
        '📚 Посмотреть все команды',
        url=COMMANDS_DOC_URL
    ))
    return keyboard


# ==================================================
# ОБРАЩЕНИЯ И АПЕЛЛЯЦИИ
# ==================================================

REQUEST_NAMES = {
    'idea': '💡 ИДЕЯ',
    'admin_idea': '💡 ИДЕЯ ДЛЯ АДМИНИСТРАЦИИ',
    'complaint': '📩 ЖАЛОБА',
    'question': '❔ ВОПРОС'
}


def request_keyboard(request_id):
    keyboard = types.InlineKeyboardMarkup(row_width=2)
    keyboard.add(
        types.InlineKeyboardButton('✅ Принято', callback_data=f'req_done_{request_id}'),
        types.InlineKeyboardButton('❌ Отклонить', callback_data=f'req_reject_{request_id}')
    )
    return keyboard


def submit_player_request(message, category):
    uid = message.from_user.id
    request_id = str(int(time.time() * 1000)) + str(random.randint(10, 99))
    content = message.text or message.caption or '[Вложение]'
    requests_data[request_id] = {
        'user': uid,
        'category': category,
        'text': content,
        'date': now(),
        'status': 'pending',
        'source_chat': message.chat.id
    }
    save_data()
    title = REQUEST_NAMES.get(category, 'ОБРАЩЕНИЕ')
    text = (
        f'{title}\n━━━━━━━━━━━━━━━━━━\n'
        f'🆔 Номер: <code>{request_id}</code>\n'
        f'👤 Автор: {safe(display(uid))}\n'
        f'🆔 ID: <code>{uid}</code>\n'
        f'🕒 Дата: {now()}\n'
        f'📍 Источник: '
        f'{"сервер" if message.chat.type in ("group", "supergroup") else "личные сообщения"}\n\n'
        f'📝 Сообщение:\n{safe(content)}'
    )
    try:
        bot.send_message(
            get_notify_chat(), text, parse_mode='HTML',
            reply_markup=request_keyboard(request_id),
            message_thread_id=get_notify_topic()
        )
        if message.content_type != 'text':
            bot.copy_message(
                get_notify_chat(), message.chat.id, message.message_id,
                message_thread_id=get_notify_topic()
            )
        send_user_result(
            message,
            '✅ <b>Обращение отправлено администрации.</b>\n'
            f'Номер обращения: <code>{request_id}</code>\n'
            'Ожидайте ответа.',
            parse_mode='HTML'
        )
        add_log('request', f'{category} #{request_id} от {uid}', uid)
    except Exception as error:
        print('Request send error:', error)
        send_user_result(
            message,
            '⚠️ Не удалось отправить обращение. Попробуйте позже.'
        )
        requests_data.pop(request_id, None)
        save_data()
        return
    waiting_player.pop(uid, None)
    group_waiting_player.pop(uid, None)


def submit_appeal(message, punishment):
    uid = message.from_user.id
    appeal_id = str(int(time.time() * 1000))
    content = message.text or message.caption or '[Вложение]'
    appeals[appeal_id] = {
        'user': uid,
        'text': f'Наказание: {punishment}\nПричина: {content}',
        'date': now(),
        'status': 'pending'
    }
    keyboard = types.InlineKeyboardMarkup()
    keyboard.add(
        types.InlineKeyboardButton('✅ Принять', callback_data=f'ap_ok_{appeal_id}'),
        types.InlineKeyboardButton('❌ Отклонить', callback_data=f'ap_no_{appeal_id}')
    )
    try:
        bot.send_message(
            get_notify_chat(),
            f'⚖️ <b>АПЕЛЛЯЦИЯ #{appeal_id}</b>\n'
            f'👤 {safe(display(uid))} (<code>{uid}</code>)\n'
            f'🕒 {now()}\n\n'
            f'{safe(appeals[appeal_id]["text"])}',
            parse_mode='HTML', reply_markup=keyboard,
            message_thread_id=get_notify_topic()
        )
        if message.content_type != 'text':
            bot.copy_message(
                get_notify_chat(), message.chat.id, message.message_id,
                message_thread_id=get_notify_topic()
            )
        send_user_result(message, '✅ Апелляция отправлена администрации.')
    except Exception as error:
        print('Appeal send error:', error)
        send_user_result(message, '⚠️ Не удалось отправить апелляцию.')
        appeals.pop(appeal_id, None)
        save_data()
        return
    waiting_player.pop(uid, None)
    group_waiting_player.pop(uid, None)
    save_data()
    staff_ping(f'Новая апелляция от {safe(display(uid))} (<code>{uid}</code>)')


def start_group_request(message, category):
    uid = message.from_user.id
    register(message.from_user)
    group_waiting_player[uid] = {
        'category': category,
        'chat_id': message.chat.id,
        'step': 'message',
        'punishment': None
    }
    prompts = {
        'idea': '💡 Напишите свою идею следующим сообщением.',
        'complaint': '📩 Опишите жалобу следующим сообщением. Укажите участников и приложите доказательства.',
        'question': '❔ Напишите свой вопрос следующим сообщением.'
    }
    if category == 'appeal':
        group_waiting_player[uid]['step'] = 'appeal_type'
        bot.reply_to(
            message,
            '⚖️ <b>АПЕЛЛЯЦИЯ</b>\n\nНапишите, какое наказание хотите обжаловать.',
            parse_mode='HTML'
        )
        return
    bot.reply_to(message, prompts[category])


# ==================================================
# ГРУППОВЫЕ ОБРАЩЕНИЯ
# ==================================================

@bot.message_handler(
    func=lambda m: (
        m.chat.type in ('group', 'supergroup')
        and m.from_user is not None
        and m.from_user.id in group_waiting_player
        and group_waiting_player[m.from_user.id].get('chat_id') == m.chat.id
    ),
    content_types=[
        'text', 'photo', 'video', 'document',
        'audio', 'voice', 'sticker', 'animation',
        'video_note', 'contact', 'location'
    ]
)
def group_request_inbox(message):
    uid = message.from_user.id
    state = group_waiting_player.get(uid)
    if not state:
        return
    content = message.text or message.caption or '[Вложение]'
    if message.content_type == 'text' and content.strip().lower() == 'отмена':
        group_waiting_player.pop(uid, None)
        bot.reply_to(message, '✅ Обращение отменено.')
        return
    category = state.get('category')
    step = state.get('step')
    if category == 'appeal':
        if step == 'appeal_type':
            state['punishment'] = content
            state['step'] = 'appeal_reason'
            bot.reply_to(
                message,
                '✍️ Теперь напишите причину апелляции и объясните, '
                'почему наказание нужно пересмотреть.'
            )
            return
        if step == 'appeal_reason':
            punishment = state.get('punishment') or 'Не указано'
            submit_appeal(message, punishment)
            return
    if category in ('idea', 'complaint', 'question'):
        submit_player_request(message, category)
        return


@bot.message_handler(
    func=lambda m: (
        m.chat.type in ('group', 'supergroup')
        and m.from_user is not None
        and m.text
        and m.text.strip().lower() in ('идея', 'жалоба', 'вопрос', 'апелляция')
    )
)
def group_request_commands(message):
    commands = {
        'идея': 'idea',
        'жалоба': 'complaint',
        'вопрос': 'question',
        'апелляция': 'appeal'
    }
    category = commands.get(message.text.strip().lower())
    if category:
        start_group_request(message, category)


# ==================================================
# СТАРТ И СПИСКИ
# ==================================================

@bot.message_handler(commands=['start'])
def start(message):
    if message.chat.type != 'private':
        return
    register(message.from_user)
    waiting_player.pop(message.from_user.id, None)
    waiting_admin.pop(message.from_user.id, None)
    cancel_publication(message.from_user.id)
    show_home(message.from_user.id)


@bot.message_handler(commands=['commands', 'help'])
def help_private(message):
    if message.chat.type == 'private':
        bot.send_message(
            message.chat.id,
            COMMANDS_TEXT,
            parse_mode='HTML',
            reply_markup=commands_keyboard()
        )


@bot.message_handler(
    func=lambda m: (
        m.chat.type in ('group', 'supergroup')
        and m.text
        and m.text.lower().strip() in ('команды', 'help', 'помощь')
    )
)
def help_group(message):
    bot.reply_to(
        message, COMMANDS_TEXT, parse_mode='HTML',
        reply_markup=commands_keyboard()
    )


@bot.message_handler(
    func=lambda m: (
        m.chat.type in ('group', 'supergroup')
        and m.text
        and m.text.lower().strip() == 'админы'
    )
)
def group_staff(message):
    bot.reply_to(message, staff_text(), parse_mode='HTML')


@bot.message_handler(
    func=lambda m: (
        m.chat.type in ('group', 'supergroup')
        and m.text
        and m.text.lower().strip() == 'статус'
    )
)
def group_status(message):
    bot.reply_to(
        message,
        '📊 ' + safe(server_status or 'Статус не установлен') +
        '\n⚙️ ' + ('Тех. обслуживание' if maintenance else 'Работа') +
        ' | ' + ('Сон' if sleeping else 'Активен')
    )


# ==================================================
# ЛИЧНЫЕ СООБЩЕНИЯ
# ==================================================

@bot.message_handler(
    chat_types=['private'],
    content_types=[
        'text', 'photo', 'video', 'document',
        'audio', 'voice', 'sticker', 'animation',
        'video_note', 'contact', 'location'
    ]
)
def private_inbox(message):
    uid = message.from_user.id
    register(message.from_user)

    if message.content_type == 'text':
        if (message.text or '').strip().lower() == 'отмена':
            waiting_player.pop(uid, None)
            waiting_admin.pop(uid, None)
            cancel_publication(uid)
            bot.reply_to(message, '✅ Текущее действие отменено.')
            return

    if uid in waiting_publish:
        publication_receive(message)
        return

    if outage_enabled and outage_until > time.time():
        if not can_control_outage(uid):
            return

    if full_access(uid) and message.content_type == 'text' and uid in waiting_admin:
        handle_admin_input(message)
        return

    if uid not in waiting_player:
        return

    category = waiting_player[uid]
    content = message.text or message.caption or '[Вложение]'

    if category in ('idea', 'admin_idea', 'complaint', 'question'):
        submit_player_request(message, category)
        return

    if category == 'appeal_type':
        waiting_player[uid] = 'appeal_reason:' + content
        bot.send_message(
            uid,
            '✍️ Напишите причину апелляции и объясните, '
            'почему наказание нужно пересмотреть.'
        )
        return

    if isinstance(category, str) and category.startswith('appeal_reason:'):
        punishment = category.split(':', 1)[1]
        submit_appeal(message, punishment)
        return


# ==================================================
# ВВОД АДМИНИСТРАЦИИ
# ==================================================

def handle_admin_input(message):
    uid = message.from_user.id
    task = waiting_admin.pop(uid, None)
    text = message.text.strip()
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
                    '⚠️ У пользователя другая роль. Используйте promote/demote.'
                )
        success, result = change_staff_level(uid, target, new_level)
        bot.send_message(uid, ('✅ ' if success else '⛔ ') + result)

    elif task == 'note_search':
        target = find_user_id(text)
        if target:
            send_notes(uid, target)
        else:
            bot.send_message(uid, 'Пользователь не найден.')

    elif task and task.startswith('al_set_'):
        field = task[len('al_set_'):]
        if not can_control_outage(uid):
            return bot.send_message(uid, '⛔ Недостаточно прав.')
        try:
            if field == 'notify':
                parts = text.replace(',', ' ').split()
                if len(parts) < 1:
                    raise ValueError('нужно chat_id [topic_id]')
                alert_settings['notify_chat_id'] = int(parts[0])
                if len(parts) > 1:
                    alert_settings['notify_topic_id'] = int(parts[1])
                else:
                    alert_settings['notify_topic_id'] = 0
                bot.send_message(
                    uid,
                    f'✅ Уведомления: чат {alert_settings["notify_chat_id"]}, '
                    f'тема {alert_settings["notify_topic_id"] or "нет"}'
                )
            else:
                if field == 'dup':
                    alert_settings['duplicate_threshold'] = max(2, int(text))
                elif field == 'mass':
                    parts = text.split()
                    if len(parts) != 2:
                        raise ValueError('формат: N секунды')
                    alert_settings['mass_threshold'] = max(2, int(parts[0]))
                    alert_settings['mass_seconds'] = max(2, int(parts[1]))
                elif field == 'cooldown':
                    alert_settings['repeat_cooldown'] = max(5, int(text))
                bot.send_message(uid, f'✅ Параметр {field} обновлён')
            save_data()
        except Exception as error:
            bot.send_message(uid, f'❌ Ошибка: {error}')
        show_alert_settings(uid)
        return

    else:
        bot.send_message(uid, 'Действие отменено.')

    save_data()
    show_home(uid)


def show_alert_settings(uid):
    s = alert_settings
    text = (
        '🚨 <b>НАСТРОЙКИ ТРЕВОГ</b>\n━━━━━━━━━━━━━━━━━━\n'
        f'🚨 Система: {"ВКЛ" if s.get("enabled") else "ВЫКЛ"}\n'
        f'🔞 Проверка 18+: {"ВКЛ" if s.get("image_18plus") else "ВЫКЛ"}\n'
        f'🩸 Расчленёнка: {"ВКЛ" if s.get("image_gore") else "ВЫКЛ"}\n'
        f'🛡 Антиспам: {"ВКЛ" if s.get("antispam") else "ВЫКЛ"}\n'
        f'⚠️ Авто-варн при HIGH: {"ВКЛ" if s.get("auto_warn") else "ВЫКЛ"}\n'
        f'🔁 Порог повторов: {s.get("duplicate_threshold")}\n'
        f'📊 Флуд: {s.get("mass_threshold")} за {s.get("mass_seconds")} сек\n'
        f'⏱ Кулдаун: {s.get("repeat_cooldown")} сек\n'
        f'📢 Чат/тема: {s.get("notify_chat_id")}/{s.get("notify_topic_id")}\n'
    )
    bot.send_message(uid, text, parse_mode='HTML', reply_markup=alert_settings_kb())


# ==================================================
# КНОПКИ
# ==================================================

@bot.callback_query_handler(func=lambda c: True)
def callbacks(call):
    global maintenance, sleeping, moderation, outage_until, outage_enabled
    uid = call.from_user.id
    data = call.data
    register(call.from_user)
    try:
        bot.answer_callback_query(call.id)
    except Exception:
        pass

    # ПУБЛИКАЦИЯ

    if data == 'pub_start':
        if not can_publish(uid):
            return bot.answer_callback_query(call.id, 'Недостаточно прав.', show_alert=True)
        start_publication(uid)
        return

    if data.startswith('pub_group_'):
        if not can_publish(uid):
            return
        chat_id = data[len('pub_group_'):]
        if chat_id not in publication_targets:
            return bot.answer_callback_query(call.id, 'Группа не найдена.', show_alert=True)
        bot.send_message(uid, 'Выберите тему:', reply_markup=publication_topics_keyboard(chat_id))
        return

    if data.startswith('pub_topic_'):
        if not can_publish(uid):
            return
        parts = data.split('_', 3)
        if len(parts) != 4:
            return
        chat_id = parts[2]
        thread_id = parts[3]
        topic = publication_targets.get(chat_id, {}).get('topics', {}).get(thread_id)
        if not topic:
            return bot.answer_callback_query(call.id, 'Тема не найдена.', show_alert=True)
        waiting_publish[uid] = {'chat_id': int(chat_id), 'thread_id': int(thread_id)}
        bot.send_message(
            uid,
            '✍️ Отправьте сообщение для публикации.\n\n'
            'Для отмены напишите «отмена».'
        )
        return

    if data == 'pub_confirm':
        if not can_publish(uid):
            return
        publication = pending_publications.get(uid)
        if not publication:
            return bot.answer_callback_query(call.id, 'Публикация не найдена.', show_alert=True)
        try:
            bot.copy_message(
                publication['target_chat'],
                publication['source_chat'],
                publication['source_message'],
                message_thread_id=publication['thread_id'] if publication['thread_id'] else None
            )
            pending_publications.pop(uid, None)
            add_log(
                'publication',
                f'Публикация в {publication["target_chat"]}, тема {publication["thread_id"]}',
                uid
            )
            bot.send_message(uid, '✅ Сообщение опубликовано.')
        except Exception as error:
            print('Publication error:', error)
            bot.send_message(uid, '❌ Не удалось опубликовать. Проверьте права бота.')
        return

    if data == 'pub_cancel':
        cancel_publication(uid)
        try:
            bot.send_message(uid, '✅ Публикация отменена.')
        except Exception:
            pass
        return

    # ОБРАБОТКА ОБРАЩЕНИЙ

    if data.startswith('req_'):
        if not full_access(uid):
            return bot.answer_callback_query(call.id, 'Недостаточно прав.', show_alert=True)
        parts = data.split('_', 2)
        if len(parts) != 3:
            return
        action = parts[1]
        request_id = parts[2]
        request = requests_data.get(request_id)
        if not request:
            return bot.answer_callback_query(call.id, 'Не найдено.', show_alert=True)
        if request.get('status') != 'pending':
            return bot.answer_callback_query(call.id, 'Уже обработано.', show_alert=True)
        request['status'] = 'accepted' if action == 'done' else 'rejected'
        request['moderator'] = uid
        request['processed'] = now()
        save_data()
        try:
            bot.send_message(
                request['user'],
                '📩 Ваше обращение #' + request_id + ' ' +
                ('принято.' if action == 'done' else 'отклонено.')
            )
        except Exception:
            pass
        try:
            bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
        except Exception:
            pass
        add_log('request', f'Обращение #{request_id}: {request["status"]}', uid)
        return

    # АПЕЛЛЯЦИИ

    if data.startswith('ap_'):
        if not full_access(uid):
            return bot.answer_callback_query(call.id, 'Недостаточно прав.', show_alert=True)
        _, decision, appeal_id = data.split('_', 2)
        appeal = appeals.get(appeal_id)
        if not appeal or appeal.get('status') != 'pending':
            return bot.answer_callback_query(call.id, 'Уже обработано.', show_alert=True)
        appeal['status'] = 'accepted' if decision == 'ok' else 'rejected'
        appeal['moderator'] = uid
        appeal['processed'] = now()
        save_data()
        try:
            bot.send_message(
                appeal['user'],
                '⚖️ Апелляция ' + ('принята.' if decision == 'ok' else 'отклонена.')
            )
        except Exception:
            pass
        try:
            bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
        except Exception:
            pass
        add_log('appeal', f'{appeal_id} {appeal["status"]}', uid)
        return

    # ЗАМЕТКИ

    if data.startswith('n_page_'):
        if not can_manage_notes(uid):
            return bot.answer_callback_query(call.id, 'Недостаточно прав.', show_alert=True)
        _, _, target, page = data.split('_')
        send_notes(
            call.message.chat.id, int(target), int(page),
            getattr(call.message, 'message_thread_id', None)
        )
        return

    if data.startswith('n_del_') and not data.startswith('n_delall_'):
        if not can_manage_notes(uid):
            return bot.answer_callback_query(call.id, 'Недостаточно прав.', show_alert=True)
        _, _, target, note_id = data.split('_', 3)
        target = int(target)
        array = notes.get(str(target), [])
        old_count = len(array)
        array[:] = [n for n in array if str(n.get('id')) != note_id]
        if not array:
            notes.pop(str(target), None)
        if len(array) == old_count:
            return bot.answer_callback_query(call.id, 'Уже удалена.', show_alert=True)
        save_data()
        add_log('note', f'Удалена заметка пользователя {target}', uid)
        try:
            bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
        except Exception:
            pass
        bot.send_message(call.message.chat.id, '🗑 Заметка удалена.')
        return

    if data.startswith('n_delall_'):
        if not can_manage_notes(uid):
            return bot.answer_callback_query(call.id, 'Недостаточно прав.', show_alert=True)
        target = int(data.split('_')[-1])
        if str(target) not in notes:
            return bot.answer_callback_query(call.id, 'Заметок нет.', show_alert=True)
        notes.pop(str(target), None)
        save_data()
        add_log('note', f'Удалены все заметки пользователя {target}', uid)
        try:
            bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
        except Exception:
            pass
        bot.send_message(call.message.chat.id, '🗑 Все заметки удалены.')
        return

    # МЕНЮ ИГРОКОВ

    if data.startswith('p_'):
        if data == 'p_staff':
            bot.send_message(uid, staff_text(), parse_mode='HTML')
            return
        if data == 'p_commands':
            bot.send_message(uid, COMMANDS_TEXT, parse_mode='HTML', reply_markup=commands_keyboard())
            return
        if data == 'p_rules':
            bot.send_message(uid, DEFAULT_RULES, parse_mode='HTML')
            return
        if data == 'p_admin_idea':
            if not full_access(uid):
                return bot.answer_callback_query(call.id, 'Только для администрации.', show_alert=True)
            waiting_player[uid] = 'admin_idea'
            bot.send_message(
                uid,
                '💡 <b>ИДЕЯ ДЛЯ АДМИНИСТРАЦИИ</b>\n\nОпишите предложение одним сообщением.',
                parse_mode='HTML'
            )
            return
        if data in ('p_idea', 'p_complaint', 'p_question'):
            category = data.replace('p_', '')
            waiting_player[uid] = category
            prompts = {
                'idea': '💡 <b>НОВАЯ ИДЕЯ</b>\n\nОпишите идею одним сообщением.',
                'complaint': '📩 <b>НОВАЯ ЖАЛОБА</b>\n\nОпишите ситуацию и приложите доказательства.',
                'question': '❔ <b>НОВЫЙ ВОПРОС</b>\n\nНапишите свой вопрос.'
            }
            bot.send_message(uid, prompts[category], parse_mode='HTML')
            return
        if data == 'p_appeal':
            waiting_player[uid] = 'appeal_type'
            bot.send_message(
                uid,
                '⚖️ <b>АПЕЛЛЯЦИЯ</b>\n\nНапишите, какое наказание хотите обжаловать.',
                parse_mode='HTML'
            )
            return
        return

    # АДМИНКА

    if not full_access(uid):
        return bot.answer_callback_query(call.id, 'Недостаточно прав.', show_alert=True)

    if outage_enabled and outage_until > time.time():
        if not can_control_outage(uid):
            return bot.answer_callback_query(call.id, 'Бот недоступен.', show_alert=True)

    if data == 'home':
        show_home(uid)

    elif data == 'a_staff':
        if not can_staff(uid):
            return bot.answer_callback_query(call.id, 'Нет доступа.', show_alert=True)
        bot.send_message(
            uid,
            '👥 <b>УПРАВЛЕНИЕ ПЕРСОНАЛОМ</b>',
            parse_mode='HTML', reply_markup=staff_kb()
        )

    elif data == 'staff_show':
        bot.send_message(uid, staff_text(), parse_mode='HTML')

    elif data.startswith('role_'):
        if not can_staff(uid):
            return bot.answer_callback_query(call.id, 'Нет доступа.', show_alert=True)
        waiting_admin[uid] = data
        bot.send_message(uid, 'Отправьте @username или ID пользователя.')

    elif data == 'a_logs':
        lines = [
            f'{safe(i.get("time"))} | {safe(i.get("category"))} | {safe(i.get("text"))}'
            for i in action_logs[-30:]
        ]
        bot.send_message(
            uid,
            '📋 <b>ПОСЛЕДНИЕ ДЕЙСТВИЯ</b>\n\n' + ('\n'.join(lines) or 'Лог пуст.'),
            parse_mode='HTML', reply_markup=admin_kb(uid)
        )

    elif data == 'a_restrictions':
        bot.send_message(
            uid,
            '🔇 <b>ОГРАНИЧЕНИЯ</b>\n\n' +
            ('\n'.join(f'{safe(k)}: {safe(v)}' for k, v in restrictions.items())
             or 'Нет записей.'),
            parse_mode='HTML'
        )

    elif data == 'a_settings':
        bot.send_message(
            uid, '🛠 <b>НАСТРОЙКИ</b>', parse_mode='HTML',
            reply_markup=settings_kb(uid)
        )

    elif data == 'alert_settings_menu':
        if not can_control_outage(uid):
            return bot.answer_callback_query(call.id, 'Нет доступа.', show_alert=True)
        show_alert_settings(uid)

    elif data == 'al_toggle_enabled':
        if not can_control_outage(uid):
            return
        alert_settings['enabled'] = not alert_settings.get('enabled', True)
        save_data()
        show_alert_settings(uid)

    elif data == 'al_toggle_18plus':
        if not can_control_outage(uid):
            return
        alert_settings['image_18plus'] = not alert_settings.get('image_18plus', True)
        save_data()
        show_alert_settings(uid)

    elif data == 'al_toggle_gore':
        if not can_control_outage(uid):
            return
        alert_settings['image_gore'] = not alert_settings.get('image_gore', True)
        save_data()
        show_alert_settings(uid)

    elif data == 'al_toggle_antispam':
        if not can_control_outage(uid):
            return
        alert_settings['antispam'] = not alert_settings.get('antispam', True)
        save_data()
        show_alert_settings(uid)

    elif data == 'al_toggle_autowarn':
        if not can_control_outage(uid):
            return
        alert_settings['auto_warn'] = not alert_settings.get('auto_warn', False)
        save_data()
        show_alert_settings(uid)

    elif data == 'al_set_dup':
        if not can_control_outage(uid):
            return
        waiting_admin[uid] = 'al_set_dup'
        bot.send_message(uid, 'Отправьте новое число повторений (минимум 2).')

    elif data == 'al_set_mass':
        if not can_control_outage(uid):
            return
        waiting_admin[uid] = 'al_set_mass'
        bot.send_message(uid, 'Отправьте: N секунды (например: 8 10)')

    elif data == 'al_set_cooldown':
        if not can_control_outage(uid):
            return
        waiting_admin[uid] = 'al_set_cooldown'
        bot.send_message(uid, 'Отправьте кулдаун в секундах (минимум 5).')

    elif data == 'al_set_notify':
        if not can_control_outage(uid):
            return
        waiting_admin[uid] = 'al_set_notify'
        bot.send_message(
            uid,
            'Отправьте: chat_id [topic_id]\n'
            'Например: -1004362249784 936\n'
            'Если тема не нужна: -1004362249784'
        )

    elif data == 'toggle_maintenance':
        if not can_control_outage(uid):
            return bot.answer_callback_query(call.id, 'Нет доступа.', show_alert=True)
        maintenance = not maintenance
        save_data()
        bot.send_message(
            uid,
            '🛠 Тех. обслуживание ' + ('включено.' if maintenance else 'выключено.'),
            reply_markup=settings_kb(uid)
        )

    elif data == 'toggle_sleep':
        if not can_control_outage(uid):
            return bot.answer_callback_query(call.id, 'Нет доступа.', show_alert=True)
        sleeping = not sleeping
        save_data()
        bot.send_message(
            uid,
            '💤 Спящий режим ' + ('включён.' if sleeping else 'выключен.'),
            reply_markup=settings_kb(uid)
        )

    elif data == 'toggle_mod':
        if not can_control_outage(uid):
            return bot.answer_callback_query(call.id, 'Нет доступа.', show_alert=True)
        moderation = not moderation
        save_data()
        bot.send_message(
            uid,
            '⚖️ Модерация ' + ('включена.' if moderation else 'выключена.'),
            reply_markup=settings_kb(uid)
        )

    elif data == 'toggle_outage':
        if not can_control_outage(uid):
            return bot.answer_callback_query(call.id, 'Нет доступа.', show_alert=True)
        outage_enabled = not outage_enabled
        if not outage_enabled:
            outage_until = 0
        save_data()
        bot.send_message(
            uid,
            '💀 <b>ИМИТАЦИЯ СБОЯ</b>\n\n' +
            ('🟢 Включена.\nШанс появления: 9%.\nДлительность: 10 минут.'
             if outage_enabled
             else '🔴 Выключена.'),
            parse_mode='HTML', reply_markup=settings_kb(uid)
        )

    elif data == 'a_status':
        waiting_admin[uid] = 'status'
        bot.send_message(uid, '📊 Отправьте новый статус сервера.')

    elif data == 'a_rules':
        bot.send_message(uid, DEFAULT_RULES, parse_mode='HTML')

    elif data == 'a_adminrules':
        bot.send_message(uid, ADMIN_RULES, parse_mode='HTML')

    elif data == 'a_commands':
        bot.send_message(
            uid, COMMANDS_TEXT, parse_mode='HTML',
            reply_markup=commands_keyboard()
        )

    elif data == 'a_notes_help':
        bot.send_message(
            uid,
            '📒 <b>ЗАМЕТКИ</b>\n━━━━━━━━━━━━━━━━━━\n'
            'Добавление: ответьте на сообщение игрока и напишите:\n'
            '<code>заметка текст</code>\n\n'
            'Просмотр: ответьте на сообщение и напишите:\n'
            '<code>заметки</code>\n\n'
            'Удаление выполняется кнопками под списком.',
            parse_mode='HTML'
        )


# ==================================================
# ОТМЕНА
# ==================================================

@bot.message_handler(commands=['cancel'])
def cancel(message):
    uid = message.from_user.id
    waiting_admin.pop(uid, None)
    waiting_player.pop(uid, None)
    group_waiting_player.pop(uid, None)
    cancel_publication(uid)
    bot.reply_to(message, '✅ Текущее действие отменено.')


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
def test_mode_cmd(message):
    if not (is_owner(message.from_user.id) or is_tech(message.from_user.id)):
        return
    if message.text.strip().lower() == 'тест':
        test_chats.add(message.chat.id)
        bot.reply_to(message, '🧪 Тестовый режим включён.')
    else:
        test_chats.discard(message.chat.id)
        bot.reply_to(message, '🧪 Тестовый режим выключен.')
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


def _tgs_available():
    try:
        from rlottie_python import LottieAnimation  # noqa
        return True
    except ImportError:
        return False


def main():
    load_data()

    logging.getLogger('werkzeug').setLevel(logging.ERROR)

    Thread(target=run_web, daemon=True).start()

    try:
        bot.remove_webhook()
    except Exception as error:
        print('Webhook cleanup warning:', error)

    print('====================================')
    print('BOT STARTED')
    print('Staff system enabled.')
    print('Moderation enabled.')
    print('Group and private requests enabled.')
    print('Appeals enabled.')
    print('Admin ideas enabled.')
    print('Google Docs commands enabled.')
    print('Alert system enabled.')
    print('Family insult detection enabled (extended).')
    print('Anti-spam enabled.')
    print('Vision image check:', bool(OPENAI_API_KEY))
    print('TGS support:', _tgs_available())
    print('GIF/WEBM frame extraction:', bool(shutil.which('ffmpeg')))
    print('Publication system enabled.')
    print('Fake outage system:', outage_enabled)
    print('Alert settings:', alert_settings)
    print('====================================')

    if not OPENAI_API_KEY:
        print('WARNING: OPENAI_API_KEY is empty. Image moderation disabled.')

    print('All requests and alerts go to the complaints topic.')

    bot.infinity_polling(
        timeout=20,
        long_polling_timeout=10,
        skip_pending=True
    )


if __name__ == '__main__':
    main()
