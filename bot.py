
import os
import json
import html
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from threading import Thread, Lock

from flask import Flask
import telebot
from telebot import types

# =================================
# НАСТРОЙКИ
# =================================

TOKEN = '9027176899:AAFENGMTAR1RJ2ACZ4CiwuGSc81vJB5mLu4'

OWNER_ID = 5267430956
ADMIN_CHAT_ID = -1003924225569
COMPLAINTS_TOPIC_ID = 214

MOSCOW_TZ = ZoneInfo("Europe/Moscow")

ADMINS_FILE = 'admins.json'
CHIEFS_FILE = 'chiefs.json'
LOGS_FILE = 'logs.jsonl'

bot = telebot.TeleBot(TOKEN)
app = Flask('')

maintenance_mode = False

admins_list = set()
chiefs_list = set()

waiting_for_admin_action = {}
waiting_for_player_action = {}

log_lock = Lock()


# =================================
# ВРЕМЯ И ИНФОРМАЦИЯ
# =================================

def current_time():
    return datetime.now(MOSCOW_TZ).strftime('%d.%m.%Y %H:%M')


def message_time(message):
    return datetime.fromtimestamp(
        message.date,
        timezone.utc
    ).astimezone(MOSCOW_TZ).strftime('%d.%m.%Y %H:%M')


def user_info(user):
    return {
        'id': user.id,
        'name': user.first_name or 'Без имени',
        'username': user.username or 'Нет username'
    }


# =================================
# СИСТЕМА ЛОГОВ
# =================================

def write_log(category, actor=None, details=None, event_time=None):

    entry = {
        'category': category,
        'date': event_time or current_time(),
        'actor': actor or {},
        'details': details or {}
    }

    with log_lock:
        with open(LOGS_FILE, 'a', encoding='utf-8') as file:
            file.write(
                json.dumps(entry, ensure_ascii=False) + '\n'
            )


def log_player_message(message):

    user = user_info(message.from_user)

    content = (
        message.text
        or message.caption
        or '[Сообщение без текста]'
    )

    details = {
        'username': user['username'],
        'content_type': message.content_type,
        'message': content[:2000],
        'message_id': message.message_id
    }

    write_log(
        'player_message',
        actor=user,
        details=details,
        event_time=message_time(message)
    )


def log_admin_action(message, action, details=None):

    write_log(
        'admin_action',
        actor=user_info(message.from_user),
        details={
            'action': action,
            **(details or {})
        }
    )


def get_logs(category, limit=20, search_id=None):

    if not os.path.exists(LOGS_FILE):
        return []

    result = []

    with log_lock:
        with open(LOGS_FILE, 'r', encoding='utf-8') as file:
            lines = file.readlines()

    for line in reversed(lines):

        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue

        if entry.get('category') != category:
            continue

        if search_id is not None:

            actor_id = entry.get('actor', {}).get('id')

            if actor_id != search_id:
                continue

        result.append(entry)

        if len(result) >= limit:
            break

    return result


def show_logs(user_id, category, search_id=None):

    logs = get_logs(category, limit=20, search_id=search_id)

    if not logs:
        bot.send_message(user_id, '📭 Записей пока нет.')
        return

    if category == 'admin_action':
        heading = '📋 ЖУРНАЛ ДЕЙСТВИЙ АДМИНИСТРАЦИИ'
    else:
        heading = '📨 ЖУРНАЛ СООБЩЕНИЙ ИГРОКОВ'

    bot.send_message(
        user_id,
        f'<b>{heading}</b>\n'
        '━━━━━━━━━━━━━━━━━━━━\n'
        f'Показано последних записей: {len(logs)}',
        parse_mode='HTML'
    )

    for entry in logs:

        actor = entry.get('actor', {})
        details = entry.get('details', {})

        name = html.escape(str(actor.get('name', 'Неизвестно')))
        uid = actor.get('id', 'Неизвестно')
        username = html.escape(str(actor.get('username', 'Нет username')))
        date = html.escape(str(entry.get('date', 'Неизвестно')))

        if category == 'admin_action':

            action = html.escape(str(details.get('action', 'Действие')))
            extra = html.escape(
                json.dumps(
                    {
                        k: v for k, v in details.items()
                        if k != 'action'
                    },
                    ensure_ascii=False
                )[:700]
            )

            output = (
                '📋 <b>ДЕЙСТВИЕ</b>\n'
                '━━━━━━━━━━━━━━━━━━━━\n'
                f'👤 Кто: {name}\n'
                f'🆔 ID: <code>{uid}</code>\n'
                f'🔗 Username: @{username if username != "Нет username" else username}\n'
                f'⚙️ Действие: {action}\n'
                f'📌 Подробности: {extra}\n'
                f'🕒 Время МСК: {date}'
            )

        else:

            content = html.escape(
                str(details.get('message', ''))
            )

            content_type = html.escape(
                str(details.get('content_type', 'unknown'))
            )

            output = (
                '📨 <b>СООБЩЕНИЕ ИГРОКА</b>\n'
                '━━━━━━━━━━━━━━━━━━━━\n'
                f'👤 Игрок: {name}\n'
                f'🆔 ID: <code>{uid}</code>\n'
                f'🔗 Username: {username}\n'
                f'💬 Тип: {content_type}\n'
                f'📝 Текст: {content[:900]}\n'
                f'🕒 Время МСК: {date}'
            )

        bot.send_message(
            user_id,
            output,
            parse_mode='HTML'
        )


# =================================
# СОХРАНЕНИЕ РОЛЕЙ
# =================================

def load_roles():

    global admins_list, chiefs_list

    try:
        with open(ADMINS_FILE, 'r', encoding='utf-8') as file:
            admins_list = set(json.load(file))
    except (FileNotFoundError, json.JSONDecodeError):
        admins_list = set()

    try:
        with open(CHIEFS_FILE, 'r', encoding='utf-8') as file:
            chiefs_list = set(json.load(file))
    except (FileNotFoundError, json.JSONDecodeError):
        chiefs_list = set()

    # Главный создатель, указанный в настройках,
    # всегда сохраняет высшую роль.
    chiefs_list.add(OWNER_ID)
    admins_list.update(chiefs_list)

    save_roles()


def save_roles():

    admins_list.update(chiefs_list)

    with open(ADMINS_FILE, 'w', encoding='utf-8') as file:
        json.dump(
            list(admins_list),
            file,
            ensure_ascii=False,
            indent=4
        )

    with open(CHIEFS_FILE, 'w', encoding='utf-8') as file:
        json.dump(
            list(chiefs_list),
            file,
            ensure_ascii=False,
            indent=4
        )


load_roles()


def is_chief(user_id):
    return user_id in chiefs_list


# =================================
# FLASK
# =================================

@app.route('/')
def home():
    return 'Система администрирования работает штатно.'


def run_web():
    port = int(os.environ.get('PORT', 8080))
    app.run(host='0.0.0.0', port=port)


# =================================
# КЛАВИАТУРЫ
# =================================

def get_admin_keyboard(user_id):

    markup = types.ReplyKeyboardMarkup(
        resize_keyboard=True,
        row_width=2
    )

    if maintenance_mode:
        markup.add(
            types.KeyboardButton('🟢 Выключить тех. работы')
        )
    else:
        markup.add(
            types.KeyboardButton('🔴 Включить тех. работы')
        )

    markup.add(
        types.KeyboardButton('📋 Логи действий'),
        types.KeyboardButton('📨 Логи игроков')
    )

    markup.add(
        types.KeyboardButton('🔎 Поиск по ID')
    )

    if is_chief(user_id):

        markup.add(
            types.KeyboardButton('➕ Выдать админку'),
            types.KeyboardButton('➖ Снять админку'),
            types.KeyboardButton('👥 Список админов')
        )

        markup.add(
            types.KeyboardButton('👑 Выдать главного'),
            types.KeyboardButton('👑 Снять главного'),
            types.KeyboardButton('👑 Главные создатели')
        )

    return markup


def get_player_keyboard():

    markup = types.ReplyKeyboardMarkup(
        resize_keyboard=True,
        row_width=2
    )

    markup.add(
        types.KeyboardButton('📝 Подать жалобу'),
        types.KeyboardButton('❓ Задать вопрос')
    )

    return markup


def player_menu(user_id):

    bot.send_message(
        user_id,
        '✨ <b>Приёмная администрации</b>\n'
        '━━━━━━━━━━━━━━━━━━━━\n'
        'Выберите тип обращения:\n\n'
        '📝 <b>Жалоба</b> — сообщить о нарушении или проблеме.\n'
        '❓ <b>Вопрос</b> — задать вопрос администрации.\n\n'
        'После выбора отправьте своё сообщение.',
        parse_mode='HTML',
        reply_markup=get_player_keyboard()
    )


# =================================
# START
# =================================

@bot.message_handler(commands=['start'])
def handle_start(message):

    if message.chat.type != 'private':
        return

    user_id = message.from_user.id

    waiting_for_admin_action.pop(user_id, None)
    waiting_for_player_action.pop(user_id, None)

    if user_id in admins_list:

        role = (
            '👑 Главный создатель'
            if is_chief(user_id)
            else '🛡 Администратор'
        )

        status = (
            '🔴 ВКЛЮЧЕНЫ'
            if maintenance_mode
            else '🟢 ВЫКЛЮЧЕНЫ'
        )

        bot.send_message(
            user_id,
            '<b>ПАНЕЛЬ УПРАВЛЕНИЯ</b>\n'
            '━━━━━━━━━━━━━━━━━━━━\n'
            f'• Ваш статус: <b>{role}</b>\n'
            f'• Технические работы: <b>{status}</b>\n'
            f'• Время: <b>{current_time()} МСК</b>\n'
            '━━━━━━━━━━━━━━━━━━━━\n'
            'Используйте кнопки ниже.',
            parse_mode='HTML',
            reply_markup=get_admin_keyboard(user_id)
        )

        write_log(
            'admin_action',
            actor=user_info(message.from_user),
            details={'action': 'Открыл панель управления'},
            event_time=message_time(message)
        )
        return

    log_player_message(message)

    if maintenance_mode:

        bot.send_message(
            user_id,
            '🛠 <b>Технические работы</b>\n'
            '━━━━━━━━━━━━━━━━━━━━\n'
            'Приём обращений временно приостановлен.',
            parse_mode='HTML'
        )
        return

    player_menu(user_id)


# =================================
# УПРАВЛЕНИЕ АДМИНАМИ И СОЗДАТЕЛЯМИ
# =================================

@bot.message_handler(
    chat_types=['private'],
    func=lambda m: m.from_user.id in admins_list,
    content_types=[
        'text', 'photo', 'voice', 'sticker',
        'video', 'document', 'audio', 'animation',
        'video_note', 'contact', 'location'
    ]
)
def handle_admin_pm(message):

    global maintenance_mode

    user_id = message.from_user.id
    text = (message.text or '').strip()

    if message.content_type == 'text':
        log_admin_action(
            message,
            'Сообщение или команда в личном чате бота',
            {'message': text[:500]}
        )

    # =================================
    # ОБРАБОТКА ВВОДА ID
    # =================================

    if user_id in waiting_for_admin_action:

        if not is_chief(user_id):
            waiting_for_admin_action.pop(user_id, None)
            return

        action = waiting_for_admin_action[user_id]

        if text.lower() == 'отмена':

            waiting_for_admin_action.pop(user_id, None)

            bot.send_message(
                user_id,
                '❌ Действие отменено.',
                reply_markup=get_admin_keyboard(user_id)
            )
            return

        if message.content_type != 'text' or not text.isdigit():

            bot.send_message(
                user_id,
                '⚠️ Отправьте цифровой Telegram ID.\n'
                'Для отмены напишите: отмена'
            )
            return

        target_id = int(text)

        waiting_for_admin_action.pop(user_id, None)

        # ВЫДАЧА АДМИНКИ
        if action == 'add':

            if target_id in admins_list:

                bot.send_message(
                    user_id,
                    'ℹ️ Пользователь уже имеет права администратора.',
                    reply_markup=get_admin_keyboard(user_id)
                )
                return

            admins_list.add(target_id)
            save_roles()

            log_admin_action(
                message,
                'Выдал права администратора',
                {'target_id': target_id}
            )

            bot.send_message(
                user_id,
                f'✅ Пользователю <code>{target_id}</code> '
                'выданы права администратора.',
                parse_mode='HTML',
                reply_markup=get_admin_keyboard(user_id)
            )

            try:
                bot.send_message(
                    target_id,
                    '🛡 <b>Вам выданы права администратора!</b>\n'
                    'Отправьте /start для открытия панели.',
                    parse_mode='HTML'
                )
            except Exception:
                pass

        # СНЯТИЕ АДМИНКИ
        elif action == 'del':

            if target_id == OWNER_ID or target_id in chiefs_list:

                bot.send_message(
                    user_id,
                    '⚠️ Сначала необходимо снять роль главного создателя '
                    '(кроме первоначального владельца).',
                    reply_markup=get_admin_keyboard(user_id)
                )
                return

            if target_id in admins_list:

                admins_list.remove(target_id)
                save_roles()

                log_admin_action(
                    message,
                    'Снял права администратора',
                    {'target_id': target_id}
                )

                bot.send_message(
                    user_id,
                    f'🗑 Администратор <code>{target_id}</code> удалён.',
                    parse_mode='HTML',
                    reply_markup=get_admin_keyboard(user_id)
                )

                try:
                    bot.send_message(
                        target_id,
                        'Ваши права администратора сняты.'
                    )
                except Exception:
                    pass

            else:

                bot.send_message(
                    user_id,
                    'ℹ️ Пользователь не найден.',
                    reply_markup=get_admin_keyboard(user_id)
                )

        # ВЫДАЧА РОЛИ ГЛАВНОГО
        elif action == 'chief_add':

            if target_id in chiefs_list:

                bot.send_message(
                    user_id,
                    'ℹ️ Этот пользователь уже главный создатель.',
                    reply_markup=get_admin_keyboard(user_id)
                )
                return

            chiefs_list.add(target_id)
            admins_list.add(target_id)
            save_roles()

            log_admin_action(
                message,
                'Передал роль главного создателя',
                {'target_id': target_id}
            )

            bot.send_message(
                user_id,
                f'👑 Пользователь <code>{target_id}</code> '
                'теперь главный создатель!',
                parse_mode='HTML',
                reply_markup=get_admin_keyboard(user_id)
            )

            try:
                bot.send_message(
                    target_id,
                    '👑 <b>Вам передана роль главного создателя!</b>\n'
                    'Отправьте /start для открытия панели.',
                    parse_mode='HTML'
                )
            except Exception:
                pass

        # СНЯТИЕ РОЛИ ГЛАВНОГО
        elif action == 'chief_del':

            if target_id == OWNER_ID:

                bot.send_message(
                    user_id,
                    '⚠️ Нельзя снять роль первоначального владельца.',
                    reply_markup=get_admin_keyboard(user_id)
                )
                return

            if target_id not in chiefs_list:

                bot.send_message(
                    user_id,
                    'ℹ️ Пользователь не является главным создателем.',
                    reply_markup=get_admin_keyboard(user_id)
                )
                return

            if len(chiefs_list) <= 1:

                bot.send_message(
                    user_id,
                    '⚠️ Нельзя удалить последнего главного создателя.',
                    reply_markup=get_admin_keyboard(user_id)
                )
                return

            chiefs_list.remove(target_id)
            save_roles()

            log_admin_action(
                message,
                'Снял роль главного создателя',
                {'target_id': target_id}
            )

            bot.send_message(
                user_id,
                f'🛡 Роль главного создателя у '
                f'<code>{target_id}</code> снята.\n'
                'Права обычного администратора сохранены.',
                parse_mode='HTML',
                reply_markup=get_admin_keyboard(user_id)
            )

            try:
                bot.send_message(
                    target_id,
                    'Ваша роль главного создателя снята. '
                    'Вы остались обычным администратором.'
                )
            except Exception:
                pass

        return

    # =================================
    # ТЕХНИЧЕСКИЕ РАБОТЫ
    # =================================

    if text == '🔴 Включить тех. работы':

        maintenance_mode = True

        log_admin_action(
            message,
            'Включил технические работы'
        )

        bot.send_message(
            user_id,
            '🔴 <b>Технические работы активированы.</b>',
            parse_mode='HTML',
            reply_markup=get_admin_keyboard(user_id)
        )
        return

    elif text == '🟢 Выключить тех. работы':

        maintenance_mode = False

        log_admin_action(
            message,
            'Выключил технические работы'
        )

        bot.send_message(
            user_id,
            '🟢 <b>Технические работы отключены.</b>',
            parse_mode='HTML',
            reply_markup=get_admin_keyboard(user_id)
        )
        return

    # =================================
    # ПРОСМОТР ЛОГОВ
    # =================================

    elif text == '📋 Логи действий':

        show_logs(user_id, 'admin_action')
        return

    elif text == '📨 Логи игроков':

        show_logs(user_id, 'player_message')
        return

    # =================================
    # ПОИСК ПО ID
    # =================================

    elif text == '🔎 Поиск по ID':

        waiting_for_admin_action[user_id] = 'search'

        bot.send_message(
            user_id,
            '🔎 Отправьте Telegram ID игрока.\n'
            'Я покажу последние сообщения этого пользователя.\n'
            'Для отмены напишите: отмена',
            reply_markup=types.ReplyKeyboardRemove()
        )
        return

    # =================================
    # УПРАВЛЕНИЕ АДМИНАМИ
    # =================================

    elif text == '➕ Выдать админку' and is_chief(user_id):

        waiting_for_admin_action[user_id] = 'add'

        bot.send_message(
            user_id,
            '🛡 <b>Выдача админки</b>\n'
            'Отправьте Telegram ID.\n'
            'Для отмены: отмена',
            parse_mode='HTML',
            reply_markup=types.ReplyKeyboardRemove()
        )
        return

    elif text == '➖ Снять админку' and is_chief(user_id):

        waiting_for_admin_action[user_id] = 'del'

        bot.send_message(
            user_id,
            '🗑 <b>Снятие админки</b>\n'
            'Отправьте Telegram ID.\n'
            'Для отмены: отмена',
            parse_mode='HTML',
            reply_markup=types.ReplyKeyboardRemove()
        )
        return

    elif text == '👥 Список админов' and is_chief(user_id):

        formatted_admins = '\n'.join(
            f'• <code>{aid}</code>'
            + (' 👑 Главный создатель' if aid in chiefs_list else '')
            for aid in sorted(admins_list)
        )

        bot.send_message(
            user_id,
            '<b>👥 СПИСОК АДМИНИСТРАТОРОВ</b>\n'
            '━━━━━━━━━━━━━━━━━━━━\n'
            f'{formatted_admins}',
            parse_mode='HTML',
            reply_markup=get_admin_keyboard(user_id)
        )
        return

    # =================================
    # УПРАВЛЕНИЕ ГЛАВНЫМИ СОЗДАТЕЛЯМИ
    # =================================

    elif text == '👑 Выдать главного' and is_chief(user_id):

        waiting_for_admin_action[user_id] = 'chief_add'

        bot.send_message(
            user_id,
            '👑 <b>ПЕРЕДАЧА РОЛИ ГЛАВНОГО СОЗДАТЕЛЯ</b>\n'
            '━━━━━━━━━━━━━━━━━━━━\n'
            'Отправьте Telegram ID пользователя.\n'
            'Он получит полный доступ к управлению ботом.\n\n'
            'Для отмены: отмена',
            parse_mode='HTML',
            reply_markup=types.ReplyKeyboardRemove()
        )
        return

    elif text == '👑 Снять главного' and is_chief(user_id):

        waiting_for_admin_action[user_id] = 'chief_del'

        bot.send_message(
            user_id,
            '👑 <b>СНЯТИЕ РОЛИ ГЛАВНОГО СОЗДАТЕЛЯ</b>\n'
            'Отправьте Telegram ID.\n'
            'Для отмены: отмена',
            parse_mode='HTML',
            reply_markup=types.ReplyKeyboardRemove()
        )
        return

    elif text == '👑 Главные создатели' and is_chief(user_id):

        formatted_chiefs = '\n'.join(
            f'👑 <code>{cid}</code>'
            for cid in sorted(chiefs_list)
        )

        bot.send_message(
            user_id,
            '<b>👑 ГЛАВНЫЕ СОЗДАТЕЛИ</b>\n'
            '━━━━━━━━━━━━━━━━━━━━\n'
            f'{formatted_chiefs}',
            parse_mode='HTML',
            reply_markup=get_admin_keyboard(user_id)
        )
        return


# =================================
# ОБРАБОТКА ПОИСКА ПО ID
# =================================

# Поиск обрабатывается отдельной проверкой перед обычной
# обработкой административных команд.


# =================================
# ОБРАБОТКА ОБРАЩЕНИЙ ИГРОКОВ
# =================================

@bot.message_handler(
    chat_types=['private'],
    content_types=[
        'text', 'photo', 'voice', 'sticker',
        'video', 'document', 'audio', 'animation',
        'video_note', 'contact', 'location'
    ]
)
def handle_player_pm(message):

    user_id = message.from_user.id

    # Администраторы здесь не обрабатываются
    if user_id in admins_list:
        return

    # Каждое входящее сообщение игрока записывается
    log_player_message(message)

    if maintenance_mode:

        bot.send_message(
            user_id,
            '🛠 Приём обращений временно приостановлен.'
        )
        return

    text = (message.text or '').strip()

    if message.content_type == 'text':

        if text == '📝 Подать жалобу':

            waiting_for_player_action[user_id] = 'ЖАЛОБА'

            bot.send_message(
                user_id,
                '📝 <b>Подача жалобы</b>\n'
                '━━━━━━━━━━━━━━━━━━━━\n'
                'Опишите ситуацию и отправьте сообщение.\n'
                'Можно прикрепить фото, видео или документ.\n'
                'Для отмены напишите /cancel.',
                parse_mode='HTML'
            )
            return

        elif text == '❓ Задать вопрос':

            waiting_for_player_action[user_id] = 'ВОПРОС'

            bot.send_message(
                user_id,
                '❓ <b>Задать вопрос администрации</b>\n'
                '━━━━━━━━━━━━━━━━━━━━\n'
                'Напишите свой вопрос и отправьте его.\n'
                'Для отмены напишите /cancel.',
                parse_mode='HTML'
            )
            return

    if text == '/cancel':

        waiting_for_player_action.pop(user_id, None)
        player_menu(user_id)
        return

    category = waiting_for_player_action.get(user_id)

    if not category:

        bot.send_message(
            user_id,
            'Сначала выберите тип обращения в панели ниже.',
            reply_markup=get_player_keyboard()
        )
        return

    waiting_for_player_action.pop(user_id, None)

    sender_name = html.escape(
        message.from_user.first_name or 'Игрок'
    )

    username = (
        '@' + html.escape(message.from_user.username)
        if message.from_user.username
        else 'без юзернейма'
    )

    category_icon = '📝' if category == 'ЖАЛОБА' else '❓'

    footer = (
        '━━━━━━━━━━━━━━━━━━━━\n'
        f'👤 Отправитель: <b>{sender_name}</b>\n'
        f'🔗 Username: {username}\n'
        f'🆔 ID: <code>{user_id}</code>\n'
        f'🕒 Время МСК: <b>{message_time(message)}</b>'
    )

    if message.content_type == 'text':

        formatted_msg = (
            f'{category_icon} <b>НОВОЕ ОБРАЩЕНИЕ: {category}</b>\n'
            '━━━━━━━━━━━━━━━━━━━━\n'
            f'{html.escape(message.text)}\n\n'
            f'{footer}'
        )

        bot.send_message(
            ADMIN_CHAT_ID,
            formatted_msg,
            parse_mode='HTML',
            message_thread_id=COMPLAINTS_TOPIC_ID
        )

    else:

        bot.forward_message(
            ADMIN_CHAT_ID,
            message.chat.id,
            message.message_id,
            message_thread_id=COMPLAINTS_TOPIC_ID
        )

        bot.send_message(
            ADMIN_CHAT_ID,
            f'{category_icon} <b>НОВОЕ ОБРАЩЕНИЕ: {category}</b>\n'
            f'{footer}',
            parse_mode='HTML',
            message_thread_id=COMPLAINTS_TOPIC_ID
        )

    bot.send_message(
        user_id,
        '✅ <b>Обращение зарегистрировано!</b>\n'
        '━━━━━━━━━━━━━━━━━━━━\n'
        f'Тип: <b>{category}</b>\n'
        'Сообщение передано администрации.\n'
        'Ожидайте ответа в этом диалоге.',
        parse_mode='HTML',
        reply_markup=get_player_keyboard()
    )


# =================================
# ОТВЕТЫ АДМИНИСТРАЦИИ
# =================================

@bot.message_handler(
    func=lambda m: m.chat.id == ADMIN_CHAT_ID,
    content_types=[
        'text', 'photo', 'voice', 'sticker',
        'video', 'document', 'audio', 'animation'
    ]
)
def handle_admin_group(message):

    if not message.reply_to_message:
        return

    if not message.from_user:
        return

    # Фиксируем действия администраторов в группе
    if message.from_user.id in admins_list:

        write_log(
            'admin_action',
            actor=user_info(message.from_user),
            details={
                'action': 'Написал сообщение в административной группе',
                'message': (
                    message.text or message.caption or
                    '[Медиа]'
                )[:500]
            }
        )

    if message.reply_to_message.from_user.id != bot.get_me().id:
        return

    original_text = (
        message.reply_to_message.text
        or message.reply_to_message.caption
        or ''
    )

    if 'ID:' not in original_text:
        return

    try:

        user_id = int(
            original_text.split('ID:')[-1].split()[0]
            .replace('<code>', '')
            .replace('</code>', '')
        )

        bot.copy_message(
            user_id,
            message.chat.id,
            message.message_id
        )

        bot.reply_to(
            message,
            '✉️ Ответ успешно доставлен игроку от имени бота.'
        )

        write_log(
            'admin_action',
            actor=user_info(message.from_user),
            details={
                'action': 'Ответил игроку',
                'target_id': user_id
            }
        )

    except Exception as e:

        bot.reply_to(
            message,
            f'❌ <b>Ошибка доставки:</b> '
            f'<code>{html.escape(str(e))}</code>',
            parse_mode='HTML'
        )


# =================================
# ЗАПУСК
# =================================

if __name__ == '__main__':

    Thread(target=run_web, daemon=True).start()

    print('Бот запущен.')
    print('Время логов: Москва (UTC+3)')
    print('Главные создатели:', chiefs_list)

    bot.infinity_polling(
        timeout=10,
        long_polling_timeout=5
    )

