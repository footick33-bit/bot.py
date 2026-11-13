import os
from threading import Thread
from flask import Flask
import telebot
from telebot import types

# 1. Вставьте ваш токен от @BotFather внутри кавычек
TOKEN = '9027176899:AAFENGMTAR1RJ2ACZ4CiwuGSc81vJB5mLu4'

# 2. Ваш личный цифровой ID (владельца)
OWNER_ID = 5267430956

# 3. Вставьте сюда ID вашего админ-чата (обязательно со знаком минус, например -1001234567890)
ADMIN_CHAT_ID = -1003924225569

bot = telebot.TeleBot(TOKEN)
app = Flask('')

# Переменная состояния тех. работ (по умолчанию выключены)
maintenance_mode = False


# Мини-сервер для хостинга Render
@app.route('/')
def home():
  return 'Бот работает!'


def run_web():
  port = int(os.environ.get('PORT', 8080))
  app.run(host='0.0.0.0', port=port)


# Клавиатура управления для владельца в ЛС
def owner_keyboard():
  markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
  if maintenance_mode:
    markup.add(types.KeyboardButton('🟢 Выключить тех. работы'))
  else:
    markup.add(types.KeyboardButton('🔴 Включить тех. работы'))
  return markup


# Обработка команды /start
@bot.message_handler(commands=['start'])
def send_welcome(message):
  # Если пишете вы (владелец) в ЛС — показываем кнопку управления
  if message.chat.type == 'private' and message.from_user.id == OWNER_ID:
    status = 'ВКЛЮЧЕНЫ 🔴' if maintenance_mode else 'ВЫКЛЮЧЕНЫ 🟢'
    bot.send_message(
        OWNER_ID,
        f'Панель владельца активна.\nСтатус тех. работ: <b>{status}</b>',
        parse_mode='HTML',
        reply_markup=owner_keyboard(),
    )
    return

  # Если пишет игрок в ЛС
  if message.chat.type == 'private':
    if maintenance_mode:
      bot.send_message(
          message.chat.id,
          '🛠 В боте сейчас проводятся технические работы. Пожалуйста,'
          ' подождите немного!',
      )
    else:
      bot.send_message(
          message.chat.id,
          'Привет! Напиши сюда своё сообщение, жалобу или анкету — оно сразу'
          ' отправится администрации.',
      )


# Управление кнопкой тех. работ в ЛС от владельца
@bot.message_handler(
    chat_types=['private'], func=lambda m: m.from_user.id == OWNER_ID
)
def owner_controls(message):
  global maintenance_mode
  if message.text == '🔴 Включить тех. работы':
    maintenance_mode = True
    bot.send_message(
        OWNER_ID,
        '🔴 <b>Технические работы ВКЛЮЧЕНЫ.</b>\nВсе команды и сообщения от'
        ' игроков временно заблокированы.',
        parse_mode='HTML',
        reply_markup=owner_keyboard(),
    )
  elif message.text == '🟢 Выключить тех. работы':
    maintenance_mode = False
    bot.send_message(
        OWNER_ID,
        '🟢 <b>Технические работы ВЫКЛЮЧЕНЫ.</b>\nБот снова принимает'
        ' сообщения от игроков.',
        parse_mode='HTML',
        reply_markup=owner_keyboard(),
    )
  else:
    bot.send_message(
        OWNER_ID,
        'ℹ️ Используйте кнопку ниже для управления режимом тех. работ.\nА'
        ' отвечать игрокам теперь нужно в <b>админ-чате</b> через свайп!',
        parse_mode='HTML',
        reply_markup=owner_keyboard(),
    )


# Приём сообщений от игроков в ЛС и пересылка в админ-чат
@bot.message_handler(
    chat_types=['private'],
    content_types=['text', 'photo', 'voice', 'sticker', 'video', 'document'],
)
def player_to_admins(message):
  # Если включены тех. работы — блокируем любое сообщение игрока
  if maintenance_mode:
    bot.send_message(
        message.chat.id,
        '🛠 В боте сейчас проводятся технические работы. Пожалуйста, подождите'
        ' немного!',
    )
    return

  sender_name = message.from_user.first_name
  username = (
      f'@{message.from_user.username}'
      if message.from_user.username
      else 'без юзернейма'
  )
  header = f'📩 <b>{sender_name}</b> ({username})\nID:{message.from_user.id}'

  if message.content_type == 'text':
    bot.send_message(
        ADMIN_CHAT_ID, f'{message.text}\n\n{header}', parse_mode='HTML'
    )
  else:
    bot.forward_message(ADMIN_CHAT_ID, message.chat.id, message.message_id)
    bot.send_message(
        ADMIN_CHAT_ID,
        f'👆 Ответьте свайпом на это сообщение:\n{header}',
        parse_mode='HTML',
    )

  bot.send_message(message.chat.id, '✉️ Сообщение доставлено администрации!')


# Ответы админов из админ-чата игрокам по свайпу
@bot.message_handler(
    func=lambda m: m.chat.id == ADMIN_CHAT_ID,
    content_types=['text', 'photo', 'voice', 'sticker', 'video', 'document'],
)
def admin_reply_to_player(message):
  # Реагируем ТОЛЬКО если админ сделал свайп (Ответить) на сообщение бота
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
        bot.reply_to(message, '✅ Ответ отправлен игроку от имени бота.')
      except Exception as e:
        bot.reply_to(message, f'❌ Не удалось отправить игроку: {e}')


if __name__ == '__main__':
  Thread(target=run_web).start()
  bot.infinity_polling(timeout=10, long_polling_timeout=5)
