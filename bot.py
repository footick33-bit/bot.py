import os
from threading import Thread
import telebot
from flask import Flask

# ==================================================
# НАСТРОЙКИ
# ==================================================

TOKEN = os.getenv("BOT_TOKEN")
bot = telebot.TeleBot(TOKEN)
app = Flask(__name__)

# Список всех команд, которые сейчас есть у бота
# (включая те, что с аргументами)
known_commands = [
    # Игры и Экономика
    "казино", "угадай", "число", "магазин", "баланс", "монеты", "лидеры",
    "выдать", "отобрать", "передать",
    # Модерация
    "warn", "unwarn", "warns", "my warns", "mute", "unmute", "кик", "бан", "разбан",
    # Инфо
    "команды", "статус", "myrole", "start"
]

# ==================================================
# FLASK (Нужен для Render)
# ==================================================

@app.route("/")
def home(): return "Bot is running."

def run_web(): app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))

# ==================================================
# ОБРАБОТЧИК СООБЩЕНИЙ
# ==================================================

@bot.message_handler(func=lambda message: True)
def handle_all_messages(message):
    if not message.text:
        return  # Игнорируем стикеры, фото и т.д.

    text = message.text.lower().strip()
    
    # Проверяем, начинается ли сообщение с одной из известных команд
    # (например, "казино 100" начинается с "казино")
    is_command = False
    for cmd in known_commands:
        if text == cmd or text.startswith(cmd + " ") or text.startswith("/" + cmd):
            is_command = True
            break
            
    # Если это команда — отвечаем
    if is_command:
        bot.reply_to(message, "⛔Бот на полной перекодировке.")
    # Если это просто болтовня — игнорируем (бот молчит)

# ==================================================
# ЗАПУСК
# ==================================================

if __name__ == "__main__":
    if not TOKEN: 
        print("ОШИБКА: BOT_TOKEN не задан!")
    else:
        Thread(target=run_web, daemon=True).start()
        bot.infinity_polling(timeout=10, long_polling_timeout=5, skip_pending=True)
