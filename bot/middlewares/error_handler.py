"""Глобальный обработчик ошибок Dispatcher'а.

Любое необработанное исключение в хендлере попадает сюда вместо тихого
падения в лог. Пользователь всегда получает ответ, а стек уходит в лог.
"""

import logging

from aiogram import Bot, Dispatcher
from aiogram.types import ErrorEvent, Message, CallbackQuery
from aiogram.exceptions import TelegramBadRequest

from bot.keyboards.keyboards import keyboard_start

logger = logging.getLogger(__name__)


async def handle_error(event: ErrorEvent, bot: Bot) -> None:
    """
    Ловит исключения из хендлеров: пишет стек и отвечает пользователю.

    Регистрируется через dp.errors, поэтому работает для всех роутеров
    и не требует try/except в каждом хендлере.
    """
    exception = event.exception
    logger.exception(
        'Необработанная ошибка при обработке update_id=%s: %s',
        event.update.update_id,
        type(exception).__name__,
        exc_info=exception,
    )

    # Достаём сообщение и чат из любого типа апдейта, где они есть.
    message: Message | None = None
    callback: CallbackQuery | None = None

    if event.update.message:
        message = event.update.message
    elif event.update.callback_query and event.update.callback_query.message:
        callback = event.update.callback_query
        message = callback.message

    if message is None:
        return

    try:
        await bot.send_message(
            chat_id=message.chat.id,
            text='Что-то пошло не так. Попробуйте ещё раз или начните заново: /start',
            reply_markup=keyboard_start(),
        )
    except TelegramBadRequest:
        # Чат удалён, бот заблокирован или сообщение слишком старое.
        logger.warning('Не удалось отправить сообщение об ошибке в chat_id=%s', message.chat.id)

    # Для callback обязательно гасим «часики», иначе кнопка висит в ожидании.
    if callback is not None:
        try:
            await callback.answer()
        except TelegramBadRequest:
            pass


def setup_error_handler(dp: Dispatcher) -> None:
    """
    Подключает глобальный перехват исключений к Dispatcher'у.

    Один вызов на всё приложение: обработчик стоит выше роутеров, поэтому
    ловит падения из любого хендлера и не требует try/except в каждом из них.
    """
    dp.errors.register(handle_error)
    logger.debug('Глобальный обработчик ошибок подключён')
