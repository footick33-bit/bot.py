import os
from threading import Thread
from flask import Flask
import telebot

# 1. Вставьте ваш токен от @BotFather внутри кавычек
TOKEN = '9027176899:AAFENGMTAR1RJ2ACZ4CiwuGSc81vJB5mLu4'

# 2. Ваш цифровой ID
ADMIN_ID = 5267430956

bot = telebot.TeleBot(TOKEN)
app = Flask('')


# Мини-сервер для хостинга Render
@app.route('/')
def home():
  return 'Бот работает!'


def run_web():
  port = int(os.environ.get('PORT', 8080))
  app.run(host='0.0.0.0', port=port)


# Приветствие при нажатии кнопки Старт
@bot.message_handler(commands=['start'])
def send_welcome(message):
  if message.chat.type == 'private' and message.from_user.id != ADMIN_ID:
    bot.send_message(
        message.chat.id,
        'Привет! Напиши сюда своё сообщение, и оно отправится владельцу бота.',
    )


# Пересылка сообщений в ЛС и ответ от имени бота
@bot.message_handler(
    chat_types=['private'],
    content_types=['text', 'photo', 'voice', 'sticker', 'video', 'document'],
)
def private_chat(message):
  # ЕСЛИ ПИШЕТЕ ВЫ (АДМИН)
  if message.from_user.id == ADMIN_ID:
    if message.reply_to_message:
      original_text = (
          message.reply_to_message.text
          or message.reply_to_message.caption
          or ''
      )
      if 'ID:' in original_text:
        try:
          # Извлекаем ID игрока из подписи
          user_id = int(original_text.split('ID:')[-1].split()[0])
          # Отправляем ваш ответ от имени бота
          bot.copy_message(user_id, message.chat.id, message.message_id)
          bot.send_message(ADMIN_ID, '✅ Отправлено от имени бота.')
        except Exception as e:
          bot.send_message(ADMIN_ID, f'❌ Ошибка при отправке: {e}')
      else:
        bot.send_message(
            ADMIN_ID,
            '⚠️ Сделайте свайп (Ответить) именно на сообщение с подписью ID.',
        )
    else:
      bot.send_message(
          ADMIN_ID,
          'ℹ️ Чтобы ответить человеку, сделайте свайп влево (Ответить) по его'
          ' сообщению.',
      )

  # ЕСЛИ ПИШЕТ ИГРОК БОТУ
  else:
    sender_name = message.from_user.first_name
    username = (
        f'@{message.from_user.username}'
        if message.from_user.username
        else 'без юзернейма'
    )
    header = f'📩 <b>{sender_name}</b> ({username})\nID:{message.from_user.id}'

    # Текстовое сообщение
    if message.content_type == 'text':
      bot.send_message(
          ADMIN_ID, f'{message.text}\n\n{header}', parse_mode='HTML'
      )
    # Фото, видео, голосовое, стикер или документ
    else:
      bot.forward_message(ADMIN_ID, message.chat.id, message.message_id)
      bot.send_message(
          ADMIN_ID,
          f'👆 Ответьте свайпом на это сообщение:\n{header}',
          parse_mode='HTML',
      )

    bot.send_message(message.chat.id, '✉️ Доставлено!')


if __name__ == '__main__':
  Thread(target=run_web).start()
  bot.infinity_polling(timeout=10, long_polling_timeout=5)

