"""
Точка входа бота: подготовка БД и роутеров, запуск long polling.

Polling перезапускается только после сетевых сбоев. Всё остальное (неверный
токен, второй экземпляр бота, ошибка конфигурации) прокидывается наружу:
лучше упасть заметно, чем бесконечно крутить ретрай и молчать в чате.
"""

import asyncio
import logging
import sys

from aiogram import F
from aiogram.exceptions import TelegramNetworkError

from config import bot, dp, settings
from bot.database.db import init_db
from bot.handlers import (
    add_expense,
    balance,
    chart,
    delete_all_expenses,
    delete_id_expense,
    fallback,
    limits,
    list_expenses,
    start,
    stats,
)

from bot.utils.logger import setup_logger
from bot.middlewares.error_handler import setup_error_handler
from bot.middlewares.menu_guard import MenuGuardMiddleware

logger = logging.getLogger(__name__)

POLLING_TIMEOUT = 10
# Паузы между перезапусками polling после сетевых ошибок (последняя повторяется).
RESTART_DELAYS = (1, 2, 5, 10, 30)


def setup_chat_filters() -> None:
    """
    Обрабатывает сообщения и нажатия кнопок только в личных чатах.

    Фильтр стоит на самом диспетчере, поэтому апдейты из групп и каналов
    отсекаются до роутеров, FSM и обращения к базе данных. Для callback_query
    чат берётся из сообщения, к которому прикреплена inline-кнопка.
    """
    dp.message.filter(F.chat.type == 'private')
    dp.callback_query.filter(F.message.chat.type == 'private')


def setup_middlewares() -> None:
    """
    Подключает сквозные перехватчики.

    MenuGuardMiddleware ставится outer-middleware: он обязан сработать до
    фильтров хендлеров, иначе сообщение перехватит текущее FSM-состояние.
    """
    dp.message.outer_middleware(
        MenuGuardMiddleware()
    )


def register_routers() -> None:
    """
    Подключает роутеры в порядке приоритета.
    """
    dp.include_routers(
        start.router,
        add_expense.router,
        stats.router,
        chart.router,
        list_expenses.router,
        delete_id_expense.router,
        delete_all_expenses.router,
        limits.router,
        balance.router,
        fallback.router,
    )


async def start_polling_with_retry() -> None:
    """
    Запускает polling и перезапускает его только после сетевых ошибок.

    aiogram сам переподключается при обрывах внутри long polling, поэтому эта
    ветка — страховка на случай, когда сеть отвалилась до установки соединения.
    """
    attempt = 0

    while True:
        try:
            await dp.start_polling(bot, polling_timeout=POLLING_TIMEOUT, close_bot_session=False)
            return
        except TelegramNetworkError as exc:
            delay = RESTART_DELAYS[min(attempt, len(RESTART_DELAYS) - 1)]
            attempt += 1
            logger.warning(
                'Сетевая ошибка polling (%s): %s. Перезапуск через %s с (попытка %s).',
                type(exc).__name__, exc, delay, attempt,
            )
            await asyncio.sleep(delay)


async def main() -> None:
    """Готовит окружение и держит бота запущенным до остановки."""
    setup_logger()

    logger.info('Telegram API: %s', settings.api_base or 'api.telegram.org (напрямую)')

    await init_db()
    setup_error_handler(dp)
    setup_middlewares()
    register_routers()

    logger.info('Запуск бота...')

    try:
        await start_polling_with_retry()
    finally:
        await bot.session.close()
        logger.info('Бот остановлен, сессия закрыта')


# Фильтр личных чатов применяется сразу при импорте main.py, чтобы диспетчер
# был настроен до регистрации роутеров и запуска polling.
setup_chat_filters()


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info('Остановка по команде пользователя')
    except Exception:
        # Фатальные ошибки не глотаем: пишем стек и выходим с ненулевым кодом.
        logger.critical('Бот остановлен из-за необработанной ошибки', exc_info=True)
        sys.exit(1)
