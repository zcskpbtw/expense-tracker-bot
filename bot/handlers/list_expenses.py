from html import escape

from aiogram import Router, F
from aiogram.fsm.context import FSMContext
from aiogram.types import Message
from aiogram.exceptions import TelegramBadRequest

from bot.database.db import get_paginated_expenses
from bot.keyboards.keyboards import keyboard_start, keyboard_expenses_list
from bot.utils.validators import format_amount

router = Router(name='list')

VALID_PERIODS = {'all', 'month'}


def _build_expenses_list_text(data: dict, period: str) -> str:
    """
    Формирует текст сообщения со списком трат.

    Названия категорий и даты приходят из пользовательских данных, поэтому
    экранируются перед вставкой в HTML-разметку Telegram.
    """
    if period == 'all':
        header = '📋 <b>Все траты:</b>'
    else:
        header = '📋 <b>Траты за текущий месяц:</b>'

    if data['total_count'] == 0:
        return f"{header}\n\nЗа этот период трат пока нет."

    text = f"{header}\n\n"
    text += f"Всего записей: <b>{data['total_count']}</b> на сумму <b>{format_amount(data['total_sum'])} руб.</b>\n\n"

    start_idx = (data['page'] - 1) * 10 + 1
    for idx, (exp_id, category, amount, date) in enumerate(data['items'], start=start_idx):
        safe_category = escape(str(category), quote=False)
        safe_date = escape(str(date), quote=False)
        text += (
            f"{idx}. <b>{safe_category}</b> — {format_amount(amount)} руб. "
            f"<i>({safe_date})</i>\n"
        )

    return text


@router.message(F.text.in_({'/list', 'Список трат'}))
async def get_expenses(message: Message, state: FSMContext):
    await state.clear()

    await message.answer('Раздел списка трат:', reply_markup=keyboard_start())

    data = await get_paginated_expenses(telegram_id=message.from_user.id, page=1, period='all')
    text = _build_expenses_list_text(data, period='all')
    reply_markup = keyboard_expenses_list(page=data['page'], total_pages=data['total_pages'], period='all')

    await message.answer(text, reply_markup=reply_markup, parse_mode='HTML')


@router.callback_query(F.data == 'list_noop')
async def handle_list_noop(callback):
    await callback.answer()


@router.callback_query(F.data.startswith('list_page:'))
async def handle_list_page(callback):
    try:
        _, period, page_str = callback.data.split(':')
        page = max(1, int(page_str))
    except (ValueError, IndexError, AttributeError):
        await callback.answer()
        return

    if period not in VALID_PERIODS:
        period = 'all'

    data = await get_paginated_expenses(telegram_id=callback.from_user.id, page=page, period=period)

    # Если запрошенная страница больше доступных (например, после удаления трат), показываем последнюю
    if page > data['total_pages']:
        data = await get_paginated_expenses(telegram_id=callback.from_user.id, page=data['total_pages'], period=period)

    text = _build_expenses_list_text(data, period=period)
    reply_markup = keyboard_expenses_list(page=data['page'], total_pages=data['total_pages'], period=period)

    try:
        await callback.message.edit_text(text, reply_markup=reply_markup, parse_mode='HTML')
    except TelegramBadRequest:
        # Сообщение могло быть изменено или удалено, игнорируем ошибку
        pass

    await callback.answer()
