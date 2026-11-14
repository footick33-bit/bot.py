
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
        message.date, timezone.utc
    ).astimezone(MOSCOW_TZ).strftime('%d.%m.%Y %H:%M')


def user_info(user):
    return {
        'id': user.id,
        'name': user.first_name or 'Без имени',
        'username': user.username or 'Нет username'
    }


# =================================
# ЛОГИРОВАНИЕ
# Только действия, жалобы и вопросы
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
            file.write(json.dumps(entry, ensure_ascii=False) + '\n')


def log_admin_action(message, action, details=None):
    write_log(
        'admin_action',
        actor=user_info(message.from_user),
        details={
            'action': action,
            **(details or {})
        }
    )


def get_logs(category=None, limit=30, search_id=None):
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

        if category and entry.get('category') != category:
            continue

        if search_id is not None:
            actor_id = entry.get('actor', {}).get('id')
            target_id = entry.get('details', {}).get('target_id')

            if actor_id != search_id and target_id != search_id:
                continue

        result.append(entry)

        if len(result) >= limit:
            break

    return result


def show_logs(user_id, category=None, search_id=None):
    logs = get_logs(category, 30, search_id)

    if not logs:
        bot.send_message(user_id, '📭 Записей пока нет.')
        return

    bot.send_message(
        user_id,
        '<b>📋 ЖУРНАЛ АДМИНИСТРАЦИИ</b>\n'
        '━━━━━━━━━━━━━━━━━━━━\n'
        f'Количество записей: {len(logs)}',
        parse_mode='HTML'
    )

    for entry in logs:
        actor = entry.get('actor', {})
        details = entry.get('details', {})

        name = html.escape(str(actor.get('name', 'Неизвестно')))
        uid = actor.get('id', 'Неизвестно')
        username = html.escape(str(actor.get('username', 'Нет username')))
        date = html.escape(str(entry.get('date', 'Неизвестно')))

        cat = entry.get('category')

        if cat == 'admin_action':
            heading = '⚙️ ДЕЙСТВИЕ АДМИНИСТРАЦИИ'
            description = html.escape(str(details.get('action', 'Действие')))

        elif cat == 'complaint':
            heading = '📝 НОВАЯ ЖАЛОБА'
            description = html.escape(str(details.get('message', 'Медиаобращение')))

        elif cat == 'question':
            heading = '❓ НОВЫЙ ВОПРОС'
            description = html.escape(str(details.get('message', 'Медиаобращение')))

        else:
            continue

        output = (
            f'<b>{heading}</b>\n'
            '━━━━━━━━━━━━━━━━━━━━\n'
            f'👤 Пользователь: {name}\n'
            f'🆔 ID: <code>{uid}</code>\n'
            f'🔗 Username: {username}\n'
            f'📌 Содержание: {description[:1000]}\n'
            f'🕒 Время МСК: {date}'
        )

        bot.send_message(user_id, output, parse_mode='HTML')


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

    chiefs_list.add(OWNER_ID)
    admins_list.update(chiefs_list)

    save_roles()


def save_roles():
    admins_list.update(chiefs_list)

    with open(ADMINS_FILE, 'w', encoding='utf-8') as file:
        json.dump(list(admins_list), file, ensure_ascii=False, indent=4)

    with open(CHIEFS_FILE, 'w', encoding='utf-8') as file:
        json.dump(list(chiefs_list), file, ensure_ascii=False, indent=4)


load_roles()


def is_chief(user_id):
    return user_id in chiefs_list


# =================================
# ВЕСЬ СТАФФ
# =================================

def get_staff_text():
    if not admins_list:
        return 'Пока нет сотрудников.'

    result = []

    for uid in sorted(admins_list):
        if uid in chiefs_list:
            role = '👑 Главный создатель'
        else:
            role = '🛡 Администратор'

        result.append(
            f'{role}\n🆔 ID: <code>{uid}</code>'
        )

    return '\n\n'.join(result)


def show_staff(user_id, admin=False):
    bot.send_message(
        user_id,
        '<b>👥 ВЕСЬ СТАФФ</b>\n'
        '━━━━━━━━━━━━━━━━━━━━\n'
        f'{get_staff_text()}\n'
        '━━━━━━━━━━━━━━━━━━━━\n'
        f'Всего сотрудников: {len(admins_list)}',
        parse_mode='HTML',
        reply_markup=(
            get_admin_keyboard(user_id)
            if admin
            else get_player_keyboard()
        )
    )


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
        markup.add(types.KeyboardButton('🟢 Выключить тех. работы'))
    else:
        markup.add(types.KeyboardButton('🔴 Включить тех. работы'))

    markup.add(
        types.KeyboardButton('📋 Логи действий'),
        types.KeyboardButton('📨 Логи обращений')
    )

    markup.add(
        types.KeyboardButton('🔎 Поиск по ID'),
        types.KeyboardButton('👥 Весь стафф')
    )

    if is_chief(user_id):
        markup.add(
            types.KeyboardButton('➕ Выдать админку'),
            types.KeyboardButton('➖ Снять админку')
        )

        markup.add(
            types.KeyboardButton('👑 Выдать главного'),
            types.KeyboardButton('👑 Снять главного')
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

    markup.add(
        types.KeyboardButton('👥 Весь стафф')
    )

    return markup


def player_menu(user_id):
    bot.send_message(
        user_id,
        '✨ <b>Приёмная администрации</b>\n'
        '━━━━━━━━━━━━━━━━━━━━\n'
        'Выберите тип обращения:\n\n'
        '📝 <b>Жалоба</b> — сообщить о нарушении.\n'
        '❓ <b>Вопрос</b> — задать вопрос администрации.\n'
        '👥 <b>Весь стафф</b> — посмотреть сотрудников.\n\n'
        'После выбора отправьте сообщение.',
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

        status = '🔴 ВКЛЮЧЕНЫ' if maintenance_mode else '🟢 ВЫКЛЮЧЕНЫ'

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

        log_admin_action(message, 'Открыл панель управления')
        return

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
# АДМИНСКАЯ ПАНЕЛЬ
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

    # =================================
    # ОБРАБОТКА ОЖИДАЕМОГО ID
    # =================================

    if user_id in waiting_for_admin_action:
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

        # ПОИСК ПО ID
        if action == 'search':
            show_logs(user_id, search_id=target_id)
            bot.send_message(
                user_id,
                'Поиск завершён.',
                reply_markup=get_admin_keyboard(user_id)
            )
            return

        if not is_chief(user_id):
            return

        # ВЫДАЧА АДМИНКИ
        if action == 'add':
            if target_id in admins_list:
                bot.send_message(
                    user_id,
                    'ℹ️ Пользователь уже является администратором.',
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
                f'✅ Пользователю <code>{target_id}</code> выдана админка.',
                parse_mode='HTML',
                reply_markup=get_admin_keyboard(user_id)
            )

            try:
                bot.send_message(
                    target_id,
                    '🛡 Вам выданы права администратора!\n'
                    'Отправьте /start.'
                )
            except Exception:
                pass

        # СНЯТИЕ АДМИНКИ
        elif action == 'del':
            if target_id == OWNER_ID or target_id in chiefs_list:
                bot.send_message(
                    user_id,
                    '⚠️ Нельзя снять админку у главного создателя.',
                    reply_markup=get_admin_keyboard(user_id)
                )
                return

            if target_id not in admins_list:
                bot.send_message(
                    user_id,
                    'ℹ️ Пользователь не найден.',
                    reply_markup=get_admin_keyboard(user_id)
                )
                return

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
                bot.send_message(target_id, 'Ваши права администратора сняты.')
            except Exception:
                pass

        # ВЫДАЧА ГЛАВНОГО
        elif action == 'chief_add':
            if target_id in chiefs_list:
                bot.send_message(
                    user_id,
                    'ℹ️ Уже является главным создателем.',
                    reply_markup=get_admin_keyboard(user_id)
                )
                return

            chiefs_list.add(target_id)
            admins_list.add(target_id)
            save_roles()

            log_admin_action(
                message,
                'Выдал роль главного создателя',
                {'target_id': target_id}
            )

            bot.send_message(
                user_id,
                f'👑 Пользователь <code>{target_id}</code> теперь главный создатель.',
                parse_mode='HTML',
                reply_markup=get_admin_keyboard(user_id)
            )

            try:
                bot.send_message(
                    target_id,
                    '👑 Вам выдана роль главного создателя!\n'
                    'Отправьте /start.'
                )
            except Exception:
                pass

        # СНЯТИЕ ГЛАВНОГО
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
                f'🛡 Роль главного создателя у <code>{target_id}</code> снята.',
                parse_mode='HTML',
                reply_markup=get_admin_keyboard(user_id)
            )

            try:
                bot.send_message(
                    target_id,
                    'Ваша роль главного создателя снята. '
                    'Вы остались администратором.'
                )
            except Exception:
                pass

        return

    # =================================
    # ТЕХНИЧЕСКИЕ РАБОТЫ
    # =================================

    if text == '🔴 Включить тех. работы':
        maintenance_mode = True
        log_admin_action(message, 'Включил технические работы')

        bot.send_message(
            user_id,
            '🔴 Технические работы активированы.',
            reply_markup=get_admin_keyboard(user_id)
        )
        return

    elif text == '🟢 Выключить тех. работы':
        maintenance_mode = False
        log_admin_action(message, 'Выключил технические работы')

        bot.send_message(
            user_id,
            '🟢 Технические работы отключены.',
            reply_markup=get_admin_keyboard(user_id)
        )
        return

    # =================================
    # ЛОГИ
    # =================================

    elif text == '📋 Логи действий':
        show_logs(user_id, 'admin_action')
        return

    elif text == '📨 Логи обращений':
        show_logs(user_id)
        return

    # =================================
    # ВЕСЬ СТАФФ
    # =================================

    elif text == '👥 Весь стафф':
        show_staff(user_id, admin=True)
        return

    # =================================
    # ПОИСК
    # =================================

    elif text == '🔎 Поиск по ID':
        waiting_for_admin_action[user_id] = 'search'

        bot.send_message(
            user_id,
            '🔎 Отправьте Telegram ID.\n'
            'Будут показаны обращения и действия, связанные с этим ID.\n'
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
            '🛡 Выдача админки.\nОтправьте Telegram ID.\n'
            'Для отмены: отмена',
            reply_markup=types.ReplyKeyboardRemove()
        )
        return

    elif text == '➖ Снять админку' and is_chief(user_id):
        waiting_for_admin_action[user_id] = 'del'

        bot.send_message(
            user_id,
            '🗑 Снятие админки.\nОтправьте Telegram ID.\n'
            'Для отмены: отмена',
            reply_markup=types.ReplyKeyboardRemove()
        )
        return

    elif text == '👑 Выдать главного' and is_chief(user_id):
        waiting_for_admin_action[user_id] = 'chief_add'

        bot.send_message(
            user_id,
            '👑 Передача роли главного создателя.\n'
            'Отправьте Telegram ID.\n'
            'Для отмены: отмена',
            reply_markup=types.ReplyKeyboardRemove()
        )
        return

    elif text == '👑 Снять главного' and is_chief(user_id):
        waiting_for_admin_action[user_id] = 'chief_del'

        bot.send_message(
            user_id,
            '👑 Снятие роли главного создателя.\n'
            'Отправьте Telegram ID.\n'
            'Для отмены: отмена',
            reply_markup=types.ReplyKeyboardRemove()
        )
        return


# =================================
# ОБРАЩЕНИЯ ИГРОКОВ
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

    if user_id in admins_list:
        return

    if maintenance_mode:
        bot.send_message(
            user_id,
            '🛠 Приём обращений временно приостановлен.'
        )
        return

    text = (message.text or '').strip()

    if message.content_type == 'text':

        if text == '👥 Весь стафф':
            show_staff(user_id)
            return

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

    sender_name = html.escape(message.from_user.first_name or 'Игрок')

    username = (
        '@' + html.escape(message.from_user.username)
        if message.from_user.username
        else 'без юзернейма'
    )

    category_icon = '📝' if category == 'ЖАЛОБА' else '❓'
    log_category = 'complaint' if category == 'ЖАЛОБА' else 'question'

    content = (
        message.text
        or message.caption
        or f'[Вложение: {message.content_type}]'
    )

    # Записываем только жалобы и вопросы
    write_log(
        log_category,
        actor=user_info(message.from_user),
        details={
            'message': content[:2000],
            'content_type': message.content_type,
            'message_id': message.message_id
        },
        event_time=message_time(message)
    )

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

    # Отвечать игрокам могут только администраторы
    if message.from_user.id not in admins_list:
        return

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
    print('Администраторы:', admins_list)

    bot.infinity_polling(
        timeout=10,
        long_polling_timeout=5
        )
