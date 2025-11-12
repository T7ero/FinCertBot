from telegram.ext import ApplicationBuilder, MessageHandler, filters
import logging
import os
from dotenv import load_dotenv

load_dotenv()

# Впиши сюда токен своего бота
TELEGRAM_TOKEN = os.getenv('TELEGRAM_TOKEN')

logging.basicConfig(level=logging.INFO)

async def log_all_updates(update, context):
    print(update)  # или logging.info(update)
    # Для удобства также можно отправлять update пользователю (но осторожно с длинным текстом):
    # if update.message:
    #     await update.message.reply_text(str(update))

if __name__ == "__main__":
    app = ApplicationBuilder().token(TELEGRAM_TOKEN).build()
    app.add_handler(MessageHandler(filters.ALL, log_all_updates))
    print("Логгер запущен")
    app.run_polling()