import logging
from telegram import Bot, Update, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.ext import (
    ApplicationBuilder, CommandHandler, CallbackQueryHandler, ContextTypes, MessageHandler, filters
)
from apscheduler.schedulers.background import BackgroundScheduler
import pytz
import os
import json
from datetime import datetime, timedelta
from dotenv import load_dotenv

# Загружаем переменные из .env файла
load_dotenv()

# --- НАСТРОЙКИ ---
TELEGRAM_TOKEN = os.getenv('TELEGRAM_TOKEN')
if not TELEGRAM_TOKEN:
    raise ValueError("TELEGRAM_TOKEN не найден в .env файле! Создайте .env файл с TELEGRAM_TOKEN=ваш_токен")

CHANNEL_ID = int(os.getenv('CHANNEL_ID', '-1003132641614'))  # chat_id вашего канала
MESSAGE = 'Наступило время выгрузить ФИДЫ'
STATS_FILE = 'stats.json'

# --- ЛОГИКА ---
bot = Bot(token=TELEGRAM_TOKEN)
logging.basicConfig(level=logging.INFO)
MOSCOW_TZ = pytz.timezone('Europe/Moscow')
scheduler = BackgroundScheduler(timezone=MOSCOW_TZ)

pending_jobs = {}  # message_id : job (напоминания каждые 5 минут)
miss_jobs = {}     # message_id : job (отметка пропуска через 31 минуту)
# message_id : { 'start_time': datetime, 'confirmed': bool, 'user': str or None }
active_messages = {}
# Глобальная ссылка на application и event loop для доступа из планировщика
app_instance = None
main_event_loop = None

def load_stats():
    if os.path.exists(STATS_FILE):
        with open(STATS_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    else:
        return []

def save_stats(stats):
    with open(STATS_FILE, 'w', encoding='utf-8') as f:
        json.dump(stats, f, ensure_ascii=False, indent=2, default=str)

def add_stat(record):
    stats = load_stats()
    stats.append(record)
    save_stats(stats)

async def send_main_message(context=None):
    try:
        now = datetime.now(MOSCOW_TZ)
        text = (
            "\n\U0001F4CB \u2795 <b><u>Наступило время ВЫГРУЗИТЬ ФИДЫ!</u></b> \u2795\U0001F4CB\n"
            f"\n<b>Дата и время (по МСК):</b> <code>{now.strftime('%d.%m.%Y %H:%M')}</code>"
            "\n\nПосле загрузки отправьте в ответ на это сообщение смайлик ☑️ как подтверждение."
        )
        res = await bot.send_message(
            chat_id=CHANNEL_ID,
            text=text,
            parse_mode='HTML'
        )
        message_id = res.message_id
        active_messages[message_id] = {'start_time': now.isoformat(), 'confirmed': False, 'user': None}
        # Первое напоминание через 30 мин (для теста изменено на 5 минут)
        reminder_time = now + timedelta(minutes=30)
        job = scheduler.add_job(
            send_reminder,
            'date',
            args=[message_id],
            run_date=reminder_time
        )
        pending_jobs[message_id] = job
        logging.info(f'Отправлено основное сообщение, message_id={message_id}, напоминание запланировано на {reminder_time.strftime("%H:%M")}')
        # Отметка как пропущено через 31 минуту (если не подтвердили)
        miss_jobs[message_id] = scheduler.add_job(mark_as_missed, 'date', args=[message_id], run_date=now + timedelta(minutes=31))
    except Exception as e:
        logging.error(f'Ошибка отправки сообщения: {e}')

def send_reminder(original_message_id):
    """Синхронная функция для отправки напоминания через планировщик"""
    logging.info(f'Выполняется send_reminder для message_id={original_message_id}')
    
    if original_message_id not in active_messages:
        logging.warning(f'Message {original_message_id} не найден в active_messages')
        return
    
    if active_messages[original_message_id].get('confirmed'):
        logging.info(f'Message {original_message_id} уже подтвержден, напоминание не требуется')
        return
    
    async def remind():
        try:
            await bot.send_message(
                chat_id=CHANNEL_ID,
                text=f"⚠️ Напоминание! Задача по выгрузке ФИДОВ НЕ подтверждена дежурным!"
            )
            logging.info(f'Напоминание отправлено для message_id={original_message_id}')
            # Следующее напоминание через 5 минут
            if original_message_id in active_messages and not active_messages[original_message_id].get('confirmed'):
                next_reminder_time = datetime.now(MOSCOW_TZ) + timedelta(minutes=5)
                pending_jobs[original_message_id] = scheduler.add_job(
                    send_reminder,
                    'date',
                    args=[original_message_id],
                    run_date=next_reminder_time
                )
                logging.info(f'Следующее напоминание запланировано на {next_reminder_time.strftime("%H:%M")} для message_id={original_message_id}')
        except Exception as e:
            logging.error(f'Remind send fail: {e}', exc_info=True)
    
    # Используем сохраненный event loop для запуска async функции
    import asyncio
    logging.info(f'main_event_loop состояние: {main_event_loop is not None}, is_running: {main_event_loop.is_running() if main_event_loop else False}')
    
    if main_event_loop and main_event_loop.is_running():
        # Используем run_coroutine_threadsafe для запуска в работающем loop
        try:
            future = asyncio.run_coroutine_threadsafe(remind(), main_event_loop)
            future.result(timeout=10)
            logging.info(f'Напоминание успешно отправлено через run_coroutine_threadsafe')
        except Exception as e:
            logging.error(f'Error running reminder coroutine: {e}', exc_info=True)
    else:
        # Fallback: создаем новый loop
        try:
            logging.info('Используется fallback: asyncio.run')
            asyncio.run(remind())
        except RuntimeError as e:
            logging.error(f'Cannot run reminder: {e}', exc_info=True)

def mark_as_missed(message_id):
    info = active_messages.get(message_id)
    if info and not info['confirmed']:
        add_stat({
            'message_id': message_id,
            'start_time': info['start_time'],
            'confirmed': False,
            'missed': True,
            'user': None
        })
        info['missed'] = True
        logging.info(f'Загрузка {message_id} считается пропущенной')

# Вспомогательная команда получения chat_id и статистики
async def get_chat_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"chat_id этого чата: {update.message.chat_id}")

async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    stats = load_stats()
    if not stats:
        await update.message.reply_text('Статистика пуста.')
        return
    total = len(stats)
    ok = [s for s in stats if s.get('confirmed')]
    misses = [s for s in stats if s.get('missed')]
    txt = f'Всего попыток загрузок: {total}\n✅ Подтверждено: {len(ok)}\n❗️ Пропущено: {len(misses)}\n'
    if ok:
        txt += '\nПоследние подтвержденные:\n' + '\n'.join((f"{s['start_time']} — {s.get('user', '')}" for s in ok[-5:]))
    if misses:
        txt += '\nПоследние пропуски:\n' + '\n'.join((s['start_time'] for s in misses[-5:]))
    await update.message.reply_text(txt)

# Обработчик подтверждения: текстовый смайлик или стикер-галочка, строго в reply
async def confirm_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    logging.info(
        f'confirm_handler вызван: message={message is not None}, '
        f'reply_to={message.reply_to_message is not None if message else False}, '
        f'chat_id={update.effective_chat.id if update.effective_chat else None}'
    )
    
    if not message:
        logging.debug('Нет effective_message')
        return
    
    if not message.reply_to_message:
        logging.debug('Нет reply_to_message')
        return
    
    reply_to = message.reply_to_message
    logging.info(f'Получен reply на message_id={reply_to.message_id}, текст: {message.text}')
    
    allowed_emojis = {'☑️', '✅', '☑', '✅️'}
    msg_text = (message.text or '').strip()
    is_text_ok = msg_text in allowed_emojis
    is_sticker_ok = bool(getattr(message, 'sticker', None) and message.sticker.emoji in allowed_emojis)
    
    logging.info(f'Проверка подтверждения: is_text_ok={is_text_ok}, is_sticker_ok={is_sticker_ok}, msg_text="{msg_text}"')
    logging.info(f'active_messages содержит: {list(active_messages.keys())}')
    
    if reply_to.message_id in active_messages:
        logging.info(f'Message {reply_to.message_id} найден в active_messages, confirmed={active_messages[reply_to.message_id].get("confirmed")}')
        
        if not active_messages[reply_to.message_id]['confirmed']:
            if is_text_ok or is_sticker_ok:
                info = active_messages[reply_to.message_id]
                info['confirmed'] = True
                info['user'] = message.from_user.full_name if message.from_user else 'Дежурный'
                logging.info(f'Подтверждение принято для message_id={reply_to.message_id}, пользователь={info["user"]}')
                
                # Остановить все напоминания
                if reply_to.message_id in pending_jobs:
                    try:
                        pending_jobs[reply_to.message_id].remove()
                        logging.info(f'Удалена job напоминания для message_id={reply_to.message_id}')
                    except Exception as e:
                        logging.error(f'Ошибка при удалении job напоминания: {e}')
                    del pending_jobs[reply_to.message_id]
                
                # Остановить будущую отметку "пропущено"
                if reply_to.message_id in miss_jobs:
                    try:
                        miss_jobs[reply_to.message_id].remove()
                        logging.info(f'Удалена job отметки пропуска для message_id={reply_to.message_id}')
                    except Exception as e:
                        logging.error(f'Ошибка при удалении job пропуска: {e}')
                    del miss_jobs[reply_to.message_id]
                
                add_stat({
                    'message_id': reply_to.message_id,
                    'start_time': info['start_time'],
                    'confirmed': True,
                    'missed': False,
                    'user': info['user']
                })
                await bot.send_message(
                    chat_id=CHANNEL_ID,
                    text=f"✅ Загрузка подтверждена: {info['user']}"
                )
                logging.info(f'Подтверждение обработано и сохранено для message_id={reply_to.message_id}')
            else:
                logging.warning(f'Сообщение не содержит разрешенный emoji: text="{msg_text}"')
        else:
            logging.info(f'Message {reply_to.message_id} уже подтвержден ранее')
    else:
        logging.warning(f'Message {reply_to.message_id} не найден в active_messages')

if __name__ == "__main__":
    import asyncio
    import sys
    import threading
    
    application = ApplicationBuilder().token(TELEGRAM_TOKEN).build()
    app_instance = application  # Сохраняем ссылку для доступа к event loop
    
    # Универсальный обработчик для отладки - логирует все сообщения
    async def debug_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
        msg = update.effective_message
        if msg:
            logging.info(
                'DEBUG: Получено сообщение: chat_id=%s, message_id=%s, text="%s", '
                'reply_to=%s, user=%s, message_type=%s',
                msg.chat_id,
                msg.message_id,
                msg.text,
                msg.reply_to_message.message_id if msg.reply_to_message else None,
                msg.from_user.full_name if msg.from_user else None,
                msg.chat.type if msg.chat else None
            )
    
    application.add_handler(CommandHandler('get_chat_id', get_chat_id))
    application.add_handler(CommandHandler('stats', stats_cmd))
    # Хендлер подтверждений: ловим текст или стикер (должен быть после debug_handler)
    application.add_handler(MessageHandler((filters.TEXT | filters.Sticker.ALL), confirm_handler))
    # Debug handler для всех сообщений (в конце, чтобы не перехватывать)
    application.add_handler(MessageHandler(filters.ALL, debug_handler))

    # Функция для запуска async задач из планировщика
    def run_async_in_loop(coro):
        global main_event_loop
        if main_event_loop and main_event_loop.is_running():
            asyncio.run_coroutine_threadsafe(coro, main_event_loop)
        else:
            try:
                loop = asyncio.get_event_loop()
                if loop.is_running():
                    asyncio.run_coroutine_threadsafe(coro, loop)
                else:
                    loop.run_until_complete(coro)
            except RuntimeError:
                asyncio.run(coro)
    
    # Запускаем application в отдельном потоке, чтобы сохранить event loop
    def run_bot():
        global main_event_loop
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        main_event_loop = loop
        logging.info('Event loop создан и установлен')
        application.run_polling()
    
    bot_thread = threading.Thread(target=run_bot, daemon=True)
    bot_thread.start()
    
    # Ждем, чтобы event loop точно запустился
    import time
    for i in range(10):
        if main_event_loop is not None:
            logging.info('Event loop готов к использованию')
            break
        time.sleep(0.5)
    else:
        logging.warning('Event loop не установлен после ожидания')
    
    # Планировщик — строго по расписанию
    for hour, minute in [(23, 10), (9, 10), (13, 10), (17, 10)]:
        scheduler.add_job(
            lambda: run_async_in_loop(send_main_message()),
            'cron',
            hour=hour,
            minute=minute
        )
    
    scheduler.start()
    print('Бот запущен, планировщик активен.')
    
    # Держим основной поток живым
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print('Остановка бота...')
        scheduler.shutdown()
