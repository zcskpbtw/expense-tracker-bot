from aiogram import Router, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot.database.db import delete_id_expense, get_paginated_expenses
from bot.handlers.delete_all_expenses import Delete
from bot.keyboards.keyboards import (
    keyboard_accept,
    keyboard_delete_expenses,
    keyboard_delete_menu,
    keyboard_start,
)
from bot.utils.validators import format_amount

router = Router(name='delete_id_expense')


async def _render_delete_view(
    telegram_id: int, page: int = 1
) -> tuple[str, InlineKeyboardMarkup | None]:
    data = await get_paginated_expenses(telegram_id, page=page, per_page=5, period='all')
    if data['total_count'] == 0:
        return 'У вас пока что нет трат для удаления.', None

    if page > data['total_pages']:
        data = await get_paginated_expenses(
            telegram_id, page=data['total_pages'], per_page=5, period='all'
        )

    text = (
        f'🗑 <b>Удаление трат</b> (всего: {data["total_count"]})\n'
        'Выберите трату, которую хотите удалить:'
    )
    kb = keyboard_delete_expenses(data['items'], data['page'], data['total_pages'])
    return text, kb


@router.message(F.text == 'Удаление')
async def open_delete_menu(message: Message, state: FSMContext) -> None:
    await state.clear()

    await message.answer(
        '🧹 <b>Управление удалением трат</b>\nВыберите нужное действие:',
        reply_markup=keyboard_delete_menu(),
        parse_mode='HTML',
    )


@router.message(F.text.in_({'/delete', 'Удалить трату'}))
async def start_delete_expense(message: Message, state: FSMContext) -> None:
    await state.clear()
    text, kb = await _render_delete_view(message.from_user.id, page=1)
    if kb is None:
        await message.answer(text, reply_markup=keyboard_start())
        return
    await message.answer(text, reply_markup=kb, parse_mode='HTML')


@router.callback_query(F.data == 'del_menu:single')
async def delete_menu_single(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    text, kb = await _render_delete_view(callback.from_user.id, page=1)
    if kb is None:
        try:
            await callback.message.edit_text(text)
        except TelegramBadRequest:
            pass
        await callback.answer()
        return

    try:
        await callback.message.edit_text(text, reply_markup=kb, parse_mode='HTML')
    except TelegramBadRequest:
        pass
    await callback.answer()


@router.callback_query(F.data == 'del_menu:all')
async def delete_menu_all(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(Delete.waiting_accept)
    try:
        await callback.message.delete()
    except TelegramBadRequest:
        pass
    await callback.message.answer(
        '⚠️ Вы уверены, что хотите удалить все траты без возможности восстановления?',
        reply_markup=keyboard_accept(),
    )
    await callback.answer()


@router.callback_query(F.data == 'del_menu:close')
async def delete_menu_close(callback: CallbackQuery) -> None:
    try:
        await callback.message.delete()
    except TelegramBadRequest:
        pass
    await callback.answer()


@router.callback_query(F.data == 'del_exp_noop')
async def delete_expense_noop(callback: CallbackQuery) -> None:
    await callback.answer()


@router.callback_query(F.data == 'del_exp_close')
async def delete_expense_close(callback: CallbackQuery) -> None:
    try:
        await callback.message.edit_text(
            '🧹 <b>Управление удалением трат</b>\nВыберите нужное действие:',
            reply_markup=keyboard_delete_menu(),
            parse_mode='HTML',
        )
    except TelegramBadRequest:
        pass
    await callback.answer()


@router.callback_query(F.data.startswith('del_exp_page:'))
async def delete_expense_page(callback: CallbackQuery) -> None:
    try:
        page = max(1, int(callback.data.split(':', 1)[1]))
    except (IndexError, ValueError):
        await callback.answer()
        return

    text, kb = await _render_delete_view(callback.from_user.id, page=page)
    if kb is None:
        try:
            await callback.message.edit_text(text)
        except TelegramBadRequest:
            pass
        await callback.answer()
        return

    try:
        await callback.message.edit_text(text, reply_markup=kb, parse_mode='HTML')
    except TelegramBadRequest:
        pass
    await callback.answer()


@router.callback_query(F.data.startswith('del_exp_item:'))
async def delete_expense_item(callback: CallbackQuery) -> None:
    parts = callback.data.split(':')
    if len(parts) != 3:
        await callback.answer()
        return

    try:
        expense_id = int(parts[1])
        page = max(1, int(parts[2]))
    except ValueError:
        await callback.answer()
        return

    deleted, new_balance = await delete_id_expense(callback.from_user.id, expense_id)
    if not deleted:
        await callback.answer('⚠️ Трата уже была удалена.', show_alert=True)
        return

    if new_balance is not None:
        success_toast = (
            '✅ Трата удалена. Сумма возвращена на баланс. '
            f'Текущий остаток составляет {format_amount(new_balance)} руб.'
        )
        balance_note = (
            '\n\n💰 Сумма возвращена на баланс. '
            f'Текущий остаток составляет <b>{format_amount(new_balance)} руб.</b>'
        )
    else:
        success_toast = '✅ Трата удалена'
        balance_note = ''

    text, kb = await _render_delete_view(callback.from_user.id, page=page)
    if kb is None:
        final_text = '✅ Трата удалена. Больше трат в списке нет.' + balance_note
        try:
            await callback.message.edit_text(final_text, parse_mode='HTML')
        except TelegramBadRequest:
            pass
        await callback.answer(success_toast)
        return

    try:
        await callback.message.edit_text(
            text + balance_note,
            reply_markup=kb,
            parse_mode='HTML',
        )
    except TelegramBadRequest:
        pass
    await callback.answer(success_toast)
