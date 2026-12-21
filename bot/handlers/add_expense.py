from aiogram import Router, F
from aiogram.types import Message
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State

import aiosqlite
from datetime import date, datetime, timedelta
from html import escape

from bot.database.db import (
    add_expense,
    get_user_categories,
    add_user_category,
    delete_category_expenses,
    set_default_categories,
    get_user_balance,
    MAX_CATEGORIES,
)
from bot.keyboards.keyboards import (
    keyboard_start,
    keyboard_categories,
    keyboard_add,
    keyboard_return,
    keyboard_delete_categories,
    keyboard_accept,
)
from bot.utils.validators import (
    parse_amount,
    format_amount,
    message_back,
    message_check,
    AmountValidationError,
    parse_date
)
import logging

logger = logging.getLogger(__name__)


router = Router(name='add')


class AddExpenseStates(StatesGroup):
    waiting_for_category = State()
    waiting_for_new_category = State()
    waiting_for_amount = State()
    waiting_for_date = State()
    waiting_delete_category = State()
    waiting_confirm_delete = State()


async def validate_text_or_cancel(message: Message, state: FSMContext) -> str | None:
    """
    Единый валидатор ввода.
    Возвращает None, если ввод пустой или 'отмена' (состояние очищено).
    Возвращает текст сообщения, если всё в порядке.
    """
    if message_check(message.text):
        await message.answer('Неверный формат записи! Отправьте текст.', reply_markup=keyboard_start())
        return None
    if message_back(message.text):
        await state.clear()
        await message.answer('Отмена текущего действия', reply_markup=keyboard_start())
        return None
    return message.text.strip()


## waiting command add
@router.message(F.text.in_({'/add', 'Добавить трату'}))
async def start_add(message: Message, state: FSMContext) -> None:
    await state.clear()

    categories = await get_user_categories(message.from_user.id)
    await set_default_categories(message.from_user.id)

    await message.answer("Выберите категорию траты:",
                         reply_markup=keyboard_categories(categories))
    await state.set_state(AddExpenseStates.waiting_for_category)


## waiting state category
@router.message(AddExpenseStates.waiting_for_category)
async def process_category(message: Message, state: FSMContext) -> None:
    text = await validate_text_or_cancel(message, state)
    if text is None:
        return

    categories = await get_user_categories(message.from_user.id)

    if text == 'Добавить категорию':
        if len(categories) >= MAX_CATEGORIES:
            await message.answer('Вы уже превысили лимит категорий!',
                                 reply_markup=keyboard_categories(categories))
            return
        await message.answer('Введите название новой категории (до 20 символов):',
                             reply_markup=keyboard_return())
        await state.set_state(AddExpenseStates.waiting_for_new_category)
        return

    if text == 'Удалить категорию':
        await message.answer('Какую категорию удалить?',
                             reply_markup=keyboard_delete_categories(categories))
        await state.set_state(AddExpenseStates.waiting_delete_category)
        return

    if text not in categories:
        await message.answer('Пожалуйста, выберите категорию с помощью кнопок ниже 👇',
                             reply_markup=keyboard_categories(categories))
        return

    await state.update_data(category=text.strip().capitalize())
    await message.answer('Введите сумму:',
                         reply_markup=keyboard_return())
    await state.set_state(AddExpenseStates.waiting_for_amount)


## waiting state amount
@router.message(AddExpenseStates.waiting_for_amount)
async def process_amount(message: Message, state: FSMContext) -> None:
    text = await validate_text_or_cancel(message, state)
    if text is None:
        return

    try:
        amount = parse_amount(text)
    except AmountValidationError as exc:
        await message.answer(str(exc), reply_markup=keyboard_return())
        return

    await state.update_data(amount=amount)
    await message.answer('Введите дату траты:',
                         reply_markup=keyboard_add())
    await state.set_state(AddExpenseStates.waiting_for_date)


## waiting state date (saving)
@router.message(AddExpenseStates.waiting_for_date)
async def process_date(message: Message, state: FSMContext) -> None:
    text = await validate_text_or_cancel(message, state)
    if text is None:
        return

    data = await state.get_data()
    category = data.get('category')
    amount = data.get('amount')

    # Защита от пустого state (после рестарта бота)
    if not category or not amount:
        await state.clear()
        await message.answer('Сессия устарела. Начните заново: /add',
                             reply_markup=keyboard_start())
        return

    parsed_date = parse_date(text)
    if parsed_date is None:
        await message.answer(
            '❌ Некорректная дата. Примеры форматов: 07.12.2026, 07 12 2026, 07.12 или 2026-12-07.',
            reply_markup=keyboard_add()
        )
        return

    if parsed_date > date.today():
        await message.answer(
            '❌ Нельзя указать дату из будущего. Введите сегодняшнюю или прошедшую дату:',
            reply_markup=keyboard_add()
        )
        return
    date_str = parsed_date.strftime('%Y-%m-%d')


    try:
        result = await add_expense(
            telegram_id=message.from_user.id,
            date=date_str,
            category_name=category,
            amount=amount
        )
    except (aiosqlite.Error, OverflowError):
        logger.exception('Не удалось сохранить трату user_id=%s', message.from_user.id)
        await message.answer('Не получилось сохранить трату, попробуйте ещё раз позже.',
                             reply_markup=keyboard_return())
        return

    warnings = result.get('warnings') or []
    new_balance = result.get('new_balance')

    await state.clear()
    answer_text = (
        f"Трата {format_amount(amount)} руб. в категории "
        f"{escape(str(category), quote=False)} успешно добавлена!"
    )
    if warnings:
        answer_text += '\n\n' + '\n'.join(
            escape(str(warning), quote=False) for warning in warnings
        )
    if new_balance is not None:
        if new_balance < 0:
            answer_text += (
                '\n\n⚠️ Внимание: баланс ушёл в минус '
                f'(<b>{format_amount(new_balance)} руб.</b>)!'
            )
        else:
            answer_text += (
                '\n\n💳 Остаток баланса: '
                f'<b>{format_amount(new_balance)} руб.</b>'
            )

    await message.answer(answer_text, reply_markup=keyboard_start(), parse_mode='HTML')


## waiting state new category
@router.message(AddExpenseStates.waiting_for_new_category)
async def save_new_category(message: Message, state: FSMContext) -> None:
    text = await validate_text_or_cancel(message, state)
    if text is None:
        return

    if len(text) > 20:
        await message.answer('Название категории больше 20 символов!',
                             reply_markup=keyboard_return())
        return

    res = await add_user_category(message.from_user.id, text)

    if res == 'ok':
        await message.answer(f'Категория {text} успешно добавлена!\n\n Можете добавить трату!',
                             reply_markup=keyboard_return())
        await state.update_data(category=text.strip().capitalize())
        await state.set_state(AddExpenseStates.waiting_for_amount)
    elif res == 'exists':
        await message.answer(f'Категория {text} уже существует!\n\n Можете добавить трату!',
                             reply_markup=keyboard_return())
        await state.update_data(category=text.strip().capitalize())
        await state.set_state(AddExpenseStates.waiting_for_amount)
    elif res == 'limit':
        categories = await get_user_categories(message.from_user.id)
        await state.set_state(AddExpenseStates.waiting_for_category)
        await message.answer('Превышен лимит категорий!',
                             reply_markup=keyboard_categories(categories))
        return


## delete category
@router.message(AddExpenseStates.waiting_for_category, F.text == 'Удалить категорию')
async def process_delete_category(message: Message, state: FSMContext) -> None:
    categories = await get_user_categories(message.from_user.id)
    await message.answer('Какую категорию удалить?',
                         reply_markup=keyboard_delete_categories(categories))
    await state.set_state(AddExpenseStates.waiting_delete_category)


@router.message(AddExpenseStates.waiting_delete_category)
async def delete_category(message: Message, state: FSMContext) -> None:
    text = await validate_text_or_cancel(message, state)
    if text is None:
        return

    categories = await get_user_categories(message.from_user.id)

    if len(categories) <= 1:
        await state.clear()
        await message.answer('Нельзя удалить последнюю категорию! Для начала добавьте еще одну.',
                             reply_markup=keyboard_start())
        return

    if text not in categories:
        await message.answer('Выберите категорию из списка!',
                             reply_markup=keyboard_delete_categories(categories))
        return

    await message.answer('Вы действительно хотите удалить категорию и ВСЕ траты в ней?',
                         reply_markup=keyboard_accept())
    await state.update_data(accept=text.strip().capitalize())
    await state.set_state(AddExpenseStates.waiting_confirm_delete)


@router.message(AddExpenseStates.waiting_confirm_delete)
async def delete(message: Message, state: FSMContext) -> None:
    text = await validate_text_or_cancel(message, state)
    if text is None:
        return

    data = await state.get_data()
    cat_to_delete = data.get('accept')
    if not cat_to_delete:
        await state.clear()
        await message.answer('Не удалось восстановить категорию. Начните заново: /add',
                             reply_markup=keyboard_start())
        return

    if text.strip().capitalize() == 'Да':
        if await delete_category_expenses(message.from_user.id, cat_to_delete) > 0:
            await state.clear()
            answer_text = f'Успешно удалена категория {cat_to_delete} !'
            # Баланс при массовом удалении категории не пересчитывается —
            # предупреждаем пользователя, если учёт баланса включён.
            if await get_user_balance(message.from_user.id) is not None:
                answer_text += '\n\nℹ️ Баланс при удалении категории не пересчитывался.'
            await message.answer(answer_text,
                                 reply_markup=keyboard_start())
            return
        else:
            await state.clear()
            await message.answer('Ошибка!',
                                 reply_markup=keyboard_start())
            return
    elif message_back(text):
        await state.clear()
        await message.answer('Отмена текущего действия',
                             reply_markup=keyboard_start())
    else:
        await message.answer('Нажми на кнопки!',
                             reply_markup=keyboard_accept())
        return
