import os
from threading import Thread
from flask import Flask
import telebot
from telebot import types

TOKEN = '9027176899:AAFENGMTAR1RJ2ACZ4CiwuGSc81vJB5mLu4'
OWNER_ID = 5267430956
ADMIN_CHAT_ID = -1003924225569
COMPLAINTS_TOPIC_ID = 214

bot = telebot.TeleBot(TOKEN)
app = Flask('')

maintenance_mode = False
admins_list = {OWNER_ID}
waiting_for_admin_action = {}


@app.route('/')
def home():
  return 'Система администрирования работает штатно.'


def run_web():
  port = int(os.environ.get('PORT', 8080))
  app.run(host='0.0.0.0', port=port)


def get_admin_keyboard(user_id):
  markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
  if maintenance_mode:
    btn_tech = types.KeyboardButton('🟢 Выключить тех. работы')
  else:
    btn_tech = types.KeyboardButton('🔴 Включить тех. работы')

  markup.add(btn_tech)

  if user_id == OWNER_ID:
    btn_add = types.KeyboardButton('➕ Выдать админку')
    btn_del = types.KeyboardButton('➖ Снять админку')
    btn_list = types.KeyboardButton('👥 Список админов')
    markup.add(btn_add, btn_del, btn_list)

  return markup


@bot.message_handler(commands=['start'])
def handle_start(message):
  if message.chat.type != 'private':
    return

  user_id = message.from_user.id
  waiting_for_admin_action.pop(user_id, None)

  if user_id in admins_list:
    role = '👑 Главный владелец' if user_id == OWNER_ID else '🛡 Администратор'
    status = '🔴 ВКЛЮЧЕНЫ' if maintenance_mode else '🟢 ВЫКЛЮЧЕНЫ'
    text = (
        f'<b>Панель управления системой</b>\n'
        f'━━━━━━━━━━━━━━━━━━━━\n'
        f'• Ваш статус: <b>{role}</b>\n'
        f'• Технические работы: <b>{status}</b>\n'
        f'━━━━━━━━━━━━━━━━━━━━\n'
        f'<i>Используйте кнопки ниже для управления. Обычные сообщения в этот чат ботом игнорируются.</i>'
    )
    bot.send_message(
        user_id,
        text,
        parse_mode='HTML',
        reply_markup=get_admin_keyboard(user_id),
    )
    return

  if maintenance_mode:
    bot.send_message(
        user_id,
        '🛠 <b>Технические работы</b>\n'
        '━━━━━━━━━━━━━━━━━━━━\n'
        'В данный момент проводится плановое обслуживание системы.\n'
        '<i>Пожалуйста, повторите попытку немного позже.</i>',
        parse_mode='HTML',
    )
  else:
    bot.send_message(
        user_id,
        '✨ <b>Приёмная администрации</b>\n'
        '━━━━━━━━━━━━━━━━━━━━\n'
        'Здравствуйте! Отправьте сюда вашу жалобу или обращение.\n'
        '<i>Сообщение будет мгновенно передано дежурному составу администрации.</i>',
        parse_mode='HTML',
    )


@bot.message_handler(
    chat_types=['private'],
    func=lambda m: m.from_user.id in admins_list,
    content_types=['text', 'photo', 'voice', 'sticker', 'video', 'document'],
)
def handle_admin_pm(message):
  user_id = message.from_user.id
  text = (message.text or '').strip()

  if user_id == OWNER_ID and user_id in waiting_for_admin_action:
    action = waiting_for_admin_action.pop(user_id)
    if text.lower() == 'отмена':
      bot.send_message(
          OWNER_ID,
          '❌ Действие отменено.',
          reply_markup=get_admin_keyboard(OWNER_ID),
      )
      return

    if not text.isdigit():
      bot.send_message(
          OWNER_ID,
          '⚠️ <b>Некорректный формат</b>\n'
          'ID должен состоять только из цифр (узнать можно через @userinfobot).\n'
          '<i>Операция отменена.</i>',
          parse_mode='HTML',
          reply_markup=get_admin_keyboard(OWNER_ID),
      )
      return

    target_id = int(text)
    if action == 'add':
      admins_list.add(target_id)
      bot.send_message(
          OWNER_ID,
          f'✅ Пользователю с ID <code>{target_id}</code> <b>выданы права администратора</b>.\n'
          f'Теперь при вводе /start у него откроется панель управления.',
          parse_mode='HTML',
          reply_markup=get_admin_keyboard(OWNER_ID),
      )
      try:
        bot.send_message(
            target_id,
            '🛡 <b>Вам выданы права администратора!</b>\n'
            '━━━━━━━━━━━━━━━━━━━━\n'
            'Отправьте команду /start, чтобы открыть панель управления.',
            parse_mode='HTML',
        )
      except Exception:
        pass
    elif action == 'del':
      if target_id == OWNER_ID:
        bot.send_message(
            OWNER_ID,
            '⚠️ Нельзя снять права с самого себя.',
            reply_markup=get_admin_keyboard(OWNER_ID),
        )
      elif target_id in admins_list:
        admins_list.remove(target_id)
        bot.send_message(
            OWNER_ID,
            f'🗑 Пользователь с ID <code>{target_id}</code> <b>снят с поста администратора</b>.',
            parse_mode='HTML',
            reply_markup=get_admin_keyboard(OWNER_ID),
        )
      else:
        bot.send_message(
            OWNER_ID,
            f'ℹ️ Пользователь с ID <code>{target_id}</code> не найден в списке.',
            parse_mode='HTML',
            reply_markup=get_admin_keyboard(OWNER_ID),
        )
    return

  global maintenance_mode
  if text == '🔴 Включить тех. работы':
    maintenance_mode = True
    bot.send_message(
        user_id,
        '🔴 <b>Режим технических работ АКТИВИРОВАН</b>\n'
        'Приём обращений от игроков временно приостановлен.',
        parse_mode='HTML',
        reply_markup=get_admin_keyboard(user_id),
    )
    return

  elif text == '🟢 Выключить тех. работы':
    maintenance_mode = False
    bot.send_message(
        user_id,
        '🟢 <b>Режим технических работ ОТКЛЮЧЁН</b>\n'
        'Система работает в штатном режиме и принимает обращения.',
        parse_mode='HTML',
        reply_markup=get_admin_keyboard(user_id),
    )
    return

  elif text == '➕ Выдать админку' and user_id == OWNER_ID:
    waiting_for_admin_action[OWNER_ID] = 'add'
    bot.send_message(
        OWNER_ID,
        '👤 <b>Выдача прав администратора</b>\n'
        '━━━━━━━━━━━━━━━━━━━━\n'
        'Отправьте цифровой <b>ID игрока</b> (узнать можно через @userinfobot).\n'
        '<i>Для отмены напишите слово: отмена</i>',
        parse_mode='HTML',
        reply_markup=types.ReplyKeyboardRemove(),
    )
    return

  elif text == '➖ Снять админку' and user_id == OWNER_ID:
    waiting_for_admin_action[OWNER_ID] = 'del'
    bot.send_message(
        OWNER_ID,
        '🗑 <b>Снятие прав администратора</b>\n'
        '━━━━━━━━━━━━━━━━━━━━\n'
        'Отправьте цифровой <b>ID админа</b>, которого нужно удалить.\n'
        '<i>Для отмены напишите слово: отмена</i>',
        parse_mode='HTML',
        reply_markup=types.ReplyKeyboardRemove(),
    )
    return

  elif text == '👥 Список админов' and user_id == OWNER_ID:
    formatted_admins = '\n'.join([
        f'• <code>{aid}</code>'
        + (' <i>(Владелец)</i>' if aid == OWNER_ID else '')
        for aid in admins_list
    ])
    bot.send_message(
        OWNER_ID,
        f'👥 <b>Действующий состав админов:</b>\n━━━━━━━━━━━━━━━━━━━━\n{formatted_admins}',
        parse_mode='HTML',
        reply_markup=get_admin_keyboard(OWNER_ID),
    )
    return

  return


@bot.message_handler(
    chat_types=['private'],
    content_types=['text', 'photo', 'voice', 'sticker', 'video', 'document'],
)
def handle_player_pm(message):
  if maintenance_mode:
    bot.send_message(
        message.chat.id,
        '🛠 <b>Технические работы</b>\n'
        '━━━━━━━━━━━━━━━━━━━━\n'
        'Приём обращений временно приостановлен. Пожалуйста, подождите!',
        parse_mode='HTML',
    )
    return

  sender_name = message.from_user.first_name
  username = (
      f'@{message.from_user.username}'
      if message.from_user.username
      else 'без юзернейма'
  )
  footer = (
      f'━━━━━━━━━━━━━━━━━━━━\n'
      f'👤 Отправитель: <b>{sender_name}</b> ({username})\n'
      f'🆔 ID:{message.from_user.id}'
  )

  if message.content_type == 'text':
    formatted_msg = (
        f'📨 <b>Новое обращение в приёмную</b>\n'
        f'━━━━━━━━━━━━━━━━━━━━\n'
        f'{message.text}\n\n'
        f'{footer}'
    )
    bot.send_message(
        ADMIN_CHAT_ID,
        formatted_msg,
        parse_mode='HTML',
        message_thread_id=COMPLAINTS_TOPIC_ID,
    )
  else:
    bot.forward_message(
        ADMIN_CHAT_ID,
        message.chat.id,
        message.message_id,
        message_thread_id=COMPLAINTS_TOPIC_ID,
    )
    bot.send_message(
        ADMIN_CHAT_ID,
        f'📎 <b>Вложение к обращению выше</b> (ответьте свайпом на это окно):\n{footer}',
        parse_mode='HTML',
        message_thread_id=COMPLAINTS_TOPIC_ID,
    )

  bot.send_message(
      message.chat.id,
      '✅ <b>Обращение зарегистрировано</b>\n'
      '━━━━━━━━━━━━━━━━━━━━\n'
      'Ваше сообщение передано администрации. Ожидайте ответа в этом диалоге.',
      parse_mode='HTML',
  )


@bot.message_handler(
    func=lambda m: m.chat.id == ADMIN_CHAT_ID,
    content_types=['text', 'photo', 'voice', 'sticker', 'video', 'document'],
)
def handle_admin_group(message):
  if (
      message.reply_to_message
      and message.reply_to_message.from_user.id == bot.get_me().id
  ):
    original_text = (
        message.reply_to_message.text or message.reply_to_message.caption or ''
    )
    if 'ID:' in original_text:
      try:
        user_id = int(original_text.split('ID:')[-1].split()[0])
        bot.copy_message(user_id, message.chat.id, message.message_id)
        bot.reply_to(
            message, '✉️ Ответ успешно доставлен игроку от имени бота.'
        )
      except Exception as e:
        bot.reply_to(
            message,
            f'❌ <b>Ошибка доставки:</b> <code>{e}</code>',
            parse_mode='HTML',
        )


if __name__ == '__main__':
  Thread(target=run_web).start()
  bot.infinity_polling(timeout=10, long_polling_timeout=5)
