"""Учёт баланса пользователя (кошелька): экран, пополнение, установка и сброс."""

import logging
import aiosqlite

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot.database.db import (
    get_user_balance,
    reset_user_balance,
    set_user_balance,
    top_up_user_balance,
)
from bot.keyboards.keyboards import (
    keyboard_balance_main,
    keyboard_return,
    keyboard_start,
)
from bot.utils.validators import (
    AmountValidationError,
    format_amount,
    message_back,
    message_check,
    parse_amount,
)

logger = logging.getLogger(__name__)

router = Router(name='balance')


class BalanceStates(StatesGroup):
    waiting_topup_amount = State()
    waiting_set_amount = State()


def _build_balance_text(balance: float | None) -> str:
    """Формирует HTML-текст экрана баланса для текущего значения."""
    if balance is None:
        return (
            '💳 <b>Баланс</b>\n\n'
            'Учёт баланса пока не включён.\n'
            'Вы можете пополнить баланс или задать стартовую точную сумму — '
            'после этого траты будут автоматически списываться с баланса.'
        )

    text = (
        '💳 <b>Баланс</b>\n\n'
        f'Текущий остаток: <b>{format_amount(balance)} руб.</b>'
    )

    if balance < 0:
        text += (
            '\n\n⚠️ <b>Овердрафт:</b> баланс отрицательный '
            f'(<b>{format_amount(balance)} руб.</b>). '
            'Пополните баланс, чтобы выйти из минуса.'
        )

    return text


async def _edit_or_send(
    callback: CallbackQuery,
    text: str,
    keyboard: InlineKeyboardMarkup,
) -> None:
    """Редактирует сообщение с кнопками, а при невозможности шлёт новое."""
    try:
        await callback.message.edit_text(
            text,
            reply_markup=keyboard,
            parse_mode='HTML',
        )
    except TelegramBadRequest as exc:
        if 'message is not modified' in str(exc).lower():
            return
        await callback.message.answer(
            text,
            reply_markup=keyboard,
            parse_mode='HTML',
        )


async def _show_balance(callback: CallbackQuery) -> None:
    """Перерисовывает экран баланса свежими данными из БД."""
    balance = await get_user_balance(callback.from_user.id)
    await _edit_or_send(
        callback,
        _build_balance_text(balance),
        keyboard_balance_main(balance is not None),
    )


## Главный экран баланса: команда /balance и кнопка «Баланс»
@router.message(Command('balance'))
@router.message(F.text.lower() == 'баланс')
async def cmd_balance(message: Message, state: FSMContext) -> None:
    """Показывает текущий баланс и клавиатуру управления им."""
    await state.clear()

    # Разворачиваем нижнюю Reply-клавиатуру, если она была свёрнута
    await message.answer('💳 Раздел баланса:', reply_markup=keyboard_start())

    balance = await get_user_balance(message.from_user.id)
    await message.answer(
        _build_balance_text(balance),
        reply_markup=keyboard_balance_main(balance is not None),
        parse_mode='HTML',
    )


@router.callback_query(F.data == 'bal_topup')
async def balance_topup_start(callback: CallbackQuery, state: FSMContext) -> None:
    """Запрашивает сумму для пополнения баланса."""
    await state.clear()
    await state.set_state(BalanceStates.waiting_topup_amount)
    await callback.message.answer(
        '➕ <b>Пополнение баланса</b>\n\n'
        'Введите сумму пополнения в рублях (строго больше 0).\n'
        'Можно указать копейки: например, <code>500</code> или <code>500.50</code>.',
        reply_markup=keyboard_return(),
        parse_mode='HTML',
    )
    await callback.answer()


@router.callback_query(F.data == 'bal_set')
async def balance_set_start(callback: CallbackQuery, state: FSMContext) -> None:
    """Запрашивает новое точное значение баланса."""
    await state.clear()
    await state.set_state(BalanceStates.waiting_set_amount)
    await callback.message.answer(
        '✏️ <b>Установка точного баланса</b>\n\n'
        'Введите новую сумму баланса в рублях: 0 или больше.\n'
        'Например: <code>1500</code> или <code>1500.50</code>.',
        reply_markup=keyboard_return(),
        parse_mode='HTML',
    )
    await callback.answer()


@router.callback_query(F.data == 'bal_reset')
async def balance_reset(callback: CallbackQuery, state: FSMContext) -> None:
    """Отключает учёт баланса (сбрасывает его в NULL) и обновляет экран."""
    await state.clear()
    was_reset = await reset_user_balance(callback.from_user.id)
    await _show_balance(callback)
    await callback.answer(
        '✅ Учёт баланса отключён.'
        if was_reset
        else 'Баланс уже не был установлен.'
    )


async def _read_balance_amount(
    message: Message,
    state: FSMContext,
    *,
    allow_zero: bool,
) -> float | None:
    """
    Читает сумму из сообщения для сценариев баланса.

    Поддерживает отмену через кнопку «Отмена»: очищает состояние и возвращает
    главное меню. При ошибке валидации оставляет клавиатуру возврата.
    """
    if message_check(message.text):
        await message.answer(
            'Неверный формат записи! Отправьте число.',
            reply_markup=keyboard_return(),
        )
        return None

    text = message.text or ''
    if message_back(text):
        await state.clear()
        await message.answer(
            'Отмена текущего действия',
            reply_markup=keyboard_start(),
        )
        return None

    try:
        return parse_amount(text, allow_zero=allow_zero)
    except AmountValidationError as exc:
        await message.answer(str(exc), reply_markup=keyboard_return())
        return None


## FSM-ввод сумм
@router.message(BalanceStates.waiting_topup_amount)
async def process_topup_amount(message: Message, state: FSMContext) -> None:
    """Пополняет баланс на введённую положительную сумму."""
    amount = await _read_balance_amount(message, state, allow_zero=False)
    if amount is None:
        return

    try:
        new_balance = await top_up_user_balance(message.from_user.id, amount)
    except (aiosqlite.Error, ValueError, OverflowError):
        logger.exception(
            'Не удалось пополнить баланс user_id=%s', message.from_user.id
        )
        await state.clear()
        await message.answer(
            'Не получилось пополнить баланс, попробуйте ещё раз позже.',
            reply_markup=keyboard_start(),
        )
        return

    await state.clear()
    text = (
        f'✅ Баланс пополнен на <b>{format_amount(amount)} руб.</b>\n'
        f'💳 Текущий баланс: <b>{format_amount(new_balance)} руб.</b>'
    )
    if new_balance < 0:
        text += (
            '\n\n⚠️ Внимание: баланс всё ещё отрицательный '
            f'(<b>{format_amount(new_balance)} руб.</b>).'
        )

    await message.answer(text, reply_markup=keyboard_start(), parse_mode='HTML')


@router.message(BalanceStates.waiting_set_amount)
async def process_set_amount(message: Message, state: FSMContext) -> None:
    """Устанавливает точный баланс (0 или положительное число)."""
    amount = await _read_balance_amount(message, state, allow_zero=True)
    if amount is None:
        return

    try:
        new_balance = await set_user_balance(message.from_user.id, amount)
    except (aiosqlite.Error, ValueError, OverflowError):
        logger.exception(
            'Не удалось установить баланс user_id=%s', message.from_user.id
        )
        await state.clear()
        await message.answer(
            'Не получилось установить баланс, попробуйте ещё раз позже.',
            reply_markup=keyboard_start(),
        )
        return

    await state.clear()
    text = (
        '✅ Точный баланс установлен: '
        f'<b>{format_amount(new_balance)} руб.</b>'
    )
    if new_balance == 0:
        text += '\n\nℹ️ Учёт баланса включён: текущий баланс равен нулю.'

    await message.answer(text, reply_markup=keyboard_start(), parse_mode='HTML')
