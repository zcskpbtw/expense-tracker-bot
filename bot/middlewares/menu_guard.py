"""Позволяет выйти из любого FSM-диалога через главное меню.

Проблема, которую решает middleware: пока пользователь в состоянии AddExpense.*,
его сообщение сначала попадает в хендлер состояния. Поэтому нажатие «Статистика»
или команда /stats воспринимались как неверная категория, и выйти из диалога
можно было только через «Отмена».

Правило простое: сообщение, которое является кнопкой меню или командой,
сбрасывает состояние до фильтров, после чего обрабатывается обычным хендлером.
"""

from collections.abc import Container
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.fsm.context import FSMContext
from aiogram.types import Message, TelegramObject, Update

from bot.keyboards.keyboards import MAIN_MENU_BUTTONS

# Команды, которые тоже означают «начать заново», а не «продолжить ввод».
RESET_COMMANDS: frozenset[str] = frozenset({
    '/start', '/help', '/add', '/stats', '/limits', '/chart', '/list', '/delete', '/delete_all',
})


class MenuGuardMiddleware(BaseMiddleware):
    """
    Сбрасывает FSM-состояние перед обработкой кнопок меню и команд навигации.

    Подключается как outer middleware на dp.update, поэтому срабатывает раньше
    фильтров роутеров и не зависит от того, в каком модуле объявлен хендлер.
    """

    def __init__(
        self,
        menu_buttons: Container[str] = MAIN_MENU_BUTTONS,
        reset_commands: Container[str] = RESET_COMMANDS,
    ) -> None:
        self.menu_buttons = menu_buttons
        self.reset_commands = reset_commands

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        # Outer-middleware на dp.message получает уже Message, а не Update.
        # Update приходит только при регистрации на dp.update, поэтому умеем оба.
        message = event.message if isinstance(event, Update) else event

        # Диалог есть, но сообщение не про выход из него — не вмешиваемся.
        if not isinstance(message, Message) or not self._is_reset_trigger(message.text):
            return await handler(event, data)

        state: FSMContext | None = data.get('state')
        if state is not None:
            await state.clear()

        # Ключевая строка: State-фильтры читают именно raw_state. Без сброса
        # хендлер состояния всё равно совпал бы и снова перехватил сообщение.
        data['raw_state'] = None

        return await handler(event, data)

    def _is_reset_trigger(self, text: str | None) -> bool:
        """Кнопка меню или команда навигации (с учётом суффикса @botname)."""
        if not text:
            return False
        stripped = text.strip()
        if stripped in self.menu_buttons:
            return True
        command = stripped.split(maxsplit=1)[0].split('@', maxsplit=1)[0].lower()
        return command in self.reset_commands
