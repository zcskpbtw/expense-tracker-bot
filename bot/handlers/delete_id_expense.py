from aiogram import Router, F, types
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.exceptions import TelegramBadRequest

from bot.database.db import delete_id_expense, get_paginated_expenses
from bot.utils.validators import format_amount
from bot.keyboards.keyboards import keyboard_start, keyboard_delete_expenses

router = Router(name='delete')


async def _render_delete_view(telegram_id: int, page: int = 1) -> tuple[str, InlineKeyboardMarkup | None]:
    """
    Формирует текст и клавиатуру для экрана удаления трат.
    Возвращает кортеж (text, keyboard). Если трат нет — keyboard=None.
    """
    data = get_paginated_expenses(telegram_id, page=page, per_page=5, period='all')

    if data['total_count'] == 0:
        return 'У вас пока что нет трат для удаления.', None

    # Если запрошенная страница вне диапазона — корректируем на последнюю
    if page > data['total_pages']:
        page = data['total_pages']
        data = get_paginated_expenses(telegram_id, page=page, per_page=5, period='all')

    text = (
        f'🗑 <b>Удаление трат</b> (всего: {data["total_count"]})\n'
        'Выберите трату, которую хотите удалить:'
    )
    keyboard = keyboard_delete_expenses(data['items'], data['page'], data['total_pages'])
    return text, keyboard


@router.message(F.text.in_({'/delete', 'Удалить трату'}))
async def start_delete_expense(message: Message, state: FSMContext) -> None:
    """
    Хендлер команды /delete и кнопки 'Удалить трату'.
    Очищает состояние и показывает первый экран удаления.
    """
    await state.clear()
    text, kb = await _render_delete_view(message.from_user.id, page=1)

    if kb is None:
        await message.answer(text, reply_markup=keyboard_start())
        return

    await message.answer(text, reply_markup=kb, parse_mode='HTML')


@router.callback_query(F.data == 'del_exp_noop')
async def delete_noop(callback: CallbackQuery) -> None:
    """Пустая обработка для неактивных кнопок пагинации."""
    await callback.answer()


@router.callback_query(F.data == 'del_exp_close')
async def delete_close(callback: CallbackQuery) -> None:
    """Закрывает интерфейс удаления трат."""
    try:
        await callback.message.delete()
    except TelegramBadRequest:
        pass
    await callback.answer()


@router.callback_query(F.data.startswith('del_exp_page:'))
async def delete_change_page(callback: CallbackQuery) -> None:
    """Перелистывает страницу в интерфейсе удаления трат."""
    page = int(callback.data.split(':', 1)[1])
    text, kb = await _render_delete_view(callback.from_user.id, page=page)

    if kb is not None:
        try:
            await callback.message.edit_text(text, reply_markup=kb, parse_mode='HTML')
        except TelegramBadRequest:
            pass
    else:
        try:
            await callback.message.edit_text(text)
        except TelegramBadRequest:
            pass
    await callback.answer()


@router.callback_query(F.data.startswith('del_exp_item:'))
async def delete_expense_item(callback: CallbackQuery) -> None:
    """Удаляет конкретную трату по ID и перерисовывает список."""
    parts = callback.data.split(':')
    if len(parts) != 3:
        await callback.answer('Ошибка данных.', show_alert=True)
        return

    expense_id = int(parts[1])
    page = int(parts[2])

    deleted = delete_id_expense(callback.from_user.id, expense_id)

    if not deleted:
        await callback.answer('⚠️ Трата уже была удалена.', show_alert=True)
        return

    # Перерисовываем текущую страницу после удаления
    text, kb = await _render_delete_view(callback.from_user.id, page=page)

    if kb is None:
        # Трат больше нет — финальное сообщение без кнопок
        try:
            await callback.message.edit_text('✅ Трата удалена. Больше трат в списке нет.')
        except TelegramBadRequest:
            pass
    else:
        try:
            await callback.message.edit_text(text, reply_markup=kb, parse_mode='HTML')
        except TelegramBadRequest:
            pass

    await callback.answer('✅ Трата удалена')