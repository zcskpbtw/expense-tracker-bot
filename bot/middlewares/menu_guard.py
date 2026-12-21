from aiogram import BaseMiddleware
from aiogram.types import Message, CallbackQuery

from bot.keyboards.keyboards import MAIN_MENU_BUTTONS

# Команды, которые принудительно сбрасывают FSM и raw_state
RESET_COMMANDS = {'/start', '/help', '/add', '/stats', '/limits', '/chart', '/list', '/delete', '/delete_all', '/balance'}


class MenuGuardMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler,
        event: Message | CallbackQuery,
        data: dict,
    ):
        # Сбрасываем FSM и raw_state при нажатии кнопок главного меню
        # или при вводе команд из списка RESET_COMMANDS
        if isinstance(event, Message):
            if event.text in MAIN_MENU_BUTTONS or event.text in RESET_COMMANDS:
                state = data['state']
                await state.clear()
                data['raw_state'] = None

        return await handler(event, data)
