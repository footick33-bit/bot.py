
import os
import json
import html
from threading import Thread
from flask import Flask
import telebot
from telebot import types

TOKEN = '9027176899:AAFENGMTAR1RJ2ACZ4CiwuGSc81vJB5mLu4'
OWNER_ID = 5267430956
ADMIN_CHAT_ID = -1003924225569
COMPLAINTS_TOPIC_ID = 214

ADMINS_FILE = 'admins.json'

bot = telebot.TeleBot(TOKEN)
app = Flask('')

maintenance_mode = False
admins_list = {OWNER_ID}
waiting_for_admin_action = {}
waiting_for_player_action = {}


# ==============================
# СОХРАНЕНИЕ АДМИНИСТРАТОРОВ
# ==============================

def load_admins():
    global admins_list

    try:
        with open(ADMINS_FILE, 'r', encoding='utf-8') as file:
            admins_list = set(json.load(file))
    except (FileNotFoundError, json.JSONDecodeError):
        admins_list = {OWNER_ID}

    admins_list.add(OWNER_ID)


def save_admins():
    admins_list.add(OWNER_ID)

    with open(ADMINS_FILE, 'w', encoding='utf-8') as file:
        json.dump(list(admins_list), file, ensure_ascii=False, indent=4)


load_admins()


# ==============================
# FLASK
# ==============================

@app.route('/')
def home():
    return 'Система администрирования работает штатно.'


def run_web():
    port = int(os.environ.get('PORT', 8080))
    app.run(host='0.0.0.0', port=port)


# ==============================
# КЛАВИАТУРЫ
# ==============================

def get_admin_keyboard(user_id):
    markup = types.ReplyKeyboardMarkup(
        resize_keyboard=True,
        row_width=2
    )

    if maintenance_mode:
        markup.add(types.KeyboardButton('🟢 Выключить тех. работы'))
    else:
        markup.add(types.KeyboardButton('🔴 Включить тех. работы'))

    if user_id == OWNER_ID:
        markup.add(
            types.KeyboardButton('➕ Выдать админку'),
            types.KeyboardButton('➖ Снять админку'),
            types.KeyboardButton('👥 Список админов')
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


# ==============================
# START
# ==============================

@bot.message_handler(commands=['start'])
def handle_start(message):
    if message.chat.type != 'private':
        return

    user_id = message.from_user.id

    waiting_for_admin_action.pop(user_id, None)
    waiting_for_player_action.pop(user_id, None)

    if user_id in admins_list:
        role = (
            '👑 Главный владелец'
            if user_id == OWNER_ID
            else '🛡 Администратор'
        )

        status = '🔴 ВКЛЮЧЕНЫ' if maintenance_mode else '🟢 ВЫКЛЮЧЕНЫ'

        bot.send_message(
            user_id,
            '<b>Панель управления системой</b>\n'
            '━━━━━━━━━━━━━━━━━━━━\n'
            f'• Ваш статус: <b>{role}</b>\n'
            f'• Технические работы: <b>{status}</b>\n'
            '━━━━━━━━━━━━━━━━━━━━\n'
            '<i>Используйте кнопки ниже для управления.</i>',
            parse_mode='HTML',
            reply_markup=get_admin_keyboard(user_id)
        )
        return

    if maintenance_mode:
        bot.send_message(
            user_id,
            '🛠 <b>Технические работы</b>\n'
            '━━━━━━━━━━━━━━━━━━━━\n'
            'Приём обращений временно приостановлен.\n'
            'Пожалуйста, повторите попытку позже.',
            parse_mode='HTML'
        )
        return

    player_menu(user_id)


# ==============================
# АДМИНИСТРАТОРЫ
# ==============================

@bot.message_handler(
    chat_types=['private'],
    func=lambda m: m.from_user.id in admins_list,
    content_types=['text', 'photo', 'voice', 'sticker', 'video', 'document']
)
def handle_admin_pm(message):
    global maintenance_mode

    user_id = message.from_user.id
    text = (message.text or '').strip()

    if user_id == OWNER_ID and user_id in waiting_for_admin_action:

        action = waiting_for_admin_action[user_id]

        if text.lower() == 'отмена':
            waiting_for_admin_action.pop(user_id, None)
            bot.send_message(
                OWNER_ID,
                '❌ Действие отменено.',
                reply_markup=get_admin_keyboard(OWNER_ID)
            )
            return

        if message.content_type != 'text' or not text.isdigit():
            bot.send_message(
                OWNER_ID,
                '⚠️ Отправьте цифровой Telegram ID.\n'
                'Для отмены напишите: отмена'
            )
            return

        target_id = int(text)

        waiting_for_admin_action.pop(user_id, None)

        if action == 'add':

            if target_id in admins_list:
                bot.send_message(
                    OWNER_ID,
                    'ℹ️ Этот пользователь уже администратор.',
                    reply_markup=get_admin_keyboard(OWNER_ID)
                )
                return

            admins_list.add(target_id)
            save_admins()

            bot.send_message(
                OWNER_ID,
                f'✅ Пользователю <code>{target_id}</code> '
                'выданы права администратора.\n'
                'Права сохранены постоянно.',
                parse_mode='HTML',
                reply_markup=get_admin_keyboard(OWNER_ID)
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

        elif action == 'del':

            if target_id == OWNER_ID:
                bot.send_message(
                    OWNER_ID,
                    '⚠️ Нельзя снять права главного владельца.',
                    reply_markup=get_admin_keyboard(OWNER_ID)
                )
                return

            if target_id in admins_list:
                admins_list.remove(target_id)
                save_admins()

                bot.send_message(
                    OWNER_ID,
                    f'🗑 Администратор <code>{target_id}</code> удалён.',
                    parse_mode='HTML',
                    reply_markup=get_admin_keyboard(OWNER_ID)
                )
            else:
                bot.send_message(
                    OWNER_ID,
                    'ℹ️ Пользователь не найден.',
                    reply_markup=get_admin_keyboard(OWNER_ID)
                )

        return

    if text == '🔴 Включить тех. работы':
        maintenance_mode = True

        bot.send_message(
            user_id,
            '🔴 <b>Технические работы активированы.</b>',
            parse_mode='HTML',
            reply_markup=get_admin_keyboard(user_id)
        )
        return

    elif text == '🟢 Выключить тех. работы':
        maintenance_mode = False

        bot.send_message(
            user_id,
            '🟢 <b>Технические работы отключены.</b>',
            parse_mode='HTML',
            reply_markup=get_admin_keyboard(user_id)
        )
        return

    elif text == '➕ Выдать админку' and user_id == OWNER_ID:
        waiting_for_admin_action[OWNER_ID] = 'add'

        bot.send_message(
            OWNER_ID,
            '👤 <b>Выдача администраторских прав</b>\n'
            'Отправьте цифровой Telegram ID.\n'
            'Для отмены напишите: отмена',
            parse_mode='HTML',
            reply_markup=types.ReplyKeyboardRemove()
        )
        return

    elif text == '➖ Снять админку' and user_id == OWNER_ID:
        waiting_for_admin_action[OWNER_ID] = 'del'

        bot.send_message(
            OWNER_ID,
            '🗑 <b>Снятие администраторских прав</b>\n'
            'Отправьте ID администратора.\n'
            'Для отмены напишите: отмена',
            parse_mode='HTML',
            reply_markup=types.ReplyKeyboardRemove()
        )
        return

    elif text == '👥 Список админов' and user_id == OWNER_ID:

        formatted_admins = '\n'.join(
            [
                f'• <code>{aid}</code>'
                + (' (Владелец)' if aid == OWNER_ID else '')
                for aid in sorted(admins_list)
            ]
        )

        bot.send_message(
            OWNER_ID,
            '👥 <b>Список администраторов</b>\n'
            '━━━━━━━━━━━━━━━━━━━━\n'
            f'{formatted_admins}',
            parse_mode='HTML',
            reply_markup=get_admin_keyboard(OWNER_ID)
        )
        return


# ==============================
# ОБРАБОТКА ОБРАЩЕНИЙ ИГРОКОВ
# ==============================

@bot.message_handler(
    chat_types=['private'],
    content_types=['text', 'photo', 'voice', 'sticker', 'video', 'document']
)
def handle_player_pm(message):

    user_id = message.from_user.id

    if maintenance_mode:
        bot.send_message(
            user_id,
            '🛠 Приём обращений временно приостановлен.'
        )
        return

    if message.content_type == 'text':

        if message.text == '📝 Подать жалобу':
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

        elif message.text == '❓ Задать вопрос':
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

    if message.content_type == 'text' and message.text == '/cancel':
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
        f'@{html.escape(message.from_user.username)}'
        if message.from_user.username
        else 'без юзернейма'
    )

    footer = (
        '━━━━━━━━━━━━━━━━━━━━\n'
        f'👤 Отправитель: <b>{sender_name}</b>\n'
        f'🔗 Username: {username}\n'
        f'🆔 ID: <code>{user_id}</code>'
    )

    category_icon = '📝' if category == 'ЖАЛОБА' else '❓'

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


# ==============================
# ОТВЕТЫ АДМИНИСТРАЦИИ
# ==============================

@bot.message_handler(
    func=lambda m: m.chat.id == ADMIN_CHAT_ID,
    content_types=['text', 'photo', 'voice', 'sticker', 'video', 'document']
)
def handle_admin_group(message):

    if not message.reply_to_message:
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
            f'❌ <b>Ошибка доставки:</b> <code>{html.escape(str(e))}</code>',
            parse_mode='HTML'
        )


# ==============================
# ЗАПУСК
# ==============================

if __name__ == '__main__':
    Thread(target=run_web).start()
    bot.infinity_polling(
        timeout=10,
        long_polling_timeout=5
    )
