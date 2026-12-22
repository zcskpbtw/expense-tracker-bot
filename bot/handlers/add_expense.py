from aiogram import Router, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, Message
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State

import aiosqlite
from datetime import date
from html import escape
import logging

from bot.database.db import (
    add_expense,
    get_user_categories,
    get_user_categories_with_ids,
    add_user_category,
    archive_user_category,
    get_category_expenses_count,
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
    keyboard_category_manage_action,
    CATEGORY_MANAGE_ARCHIVE_PREFIX,
    CATEGORY_MANAGE_DELETE_PREFIX,
    CATEGORY_MANAGE_CANCEL_DATA,
)
from bot.utils.validators import (
    parse_amount,
    format_amount,
    message_back,
    message_check,
    AmountValidationError,
    parse_date
)

logger = logging.getLogger(__name__)


router = Router(name='add')


class AddExpenseStates(StatesGroup):
    waiting_for_category = State()
    waiting_for_new_category = State()
    waiting_for_amount = State()
    waiting_for_date = State()
    waiting_delete_category = State()
    waiting_manage_category_action = State()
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


async def _find_active_category(
    telegram_id: int,
    payload: str,
) -> tuple[int, str] | None:
    """
    Находит активную категорию пользователя по id или названию.

    В callback_data клавиатуры попадает короткий id (или название при
    вызове клавиатуры без id). Если название было обрезано под лимит
    callback_data, допускается однозначное совпадение по префиксу.
    Владелец категории всегда проверяется по telegram_id, поэтому
    подставить чужой id нельзя.
    """
    categories = await get_user_categories_with_ids(telegram_id)
    payload = payload or ''

    if payload.isdigit():
        for category_id, category_name in categories:
            if str(category_id) == payload:
                return category_id, category_name

    lookup = payload.casefold()
    if not lookup:
        return None

    for category_id, category_name in categories:
        if category_name.casefold() == lookup:
            return category_id, category_name

    prefix_matches = [
        (category_id, category_name)
        for category_id, category_name in categories
        if category_name.casefold().startswith(lookup)
    ]
    if len(prefix_matches) == 1:
        return prefix_matches[0]

    return None


async def _edit_callback_message(message: Message, text: str) -> None:
    """Заменяет текст сообщения с inline-кнопками, игнорируя устаревшее сообщение."""
    try:
        await message.edit_text(text, parse_mode='HTML')
    except TelegramBadRequest:
        try:
            await message.answer(text, parse_mode='HTML')
        except TelegramBadRequest:
            pass


## waiting command add
@router.message(F.text.in_({'/add', 'Добавить трату'}))
async def start_add(message: Message, state: FSMContext) -> None:
    await state.clear()

    # Сначала создаём дефолтные категории, и только потом читаем активные:
    # иначе самый первый /add показал бы пустую клавиатуру.
    await set_default_categories(message.from_user.id)
    categories = await get_user_categories(message.from_user.id)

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
            await message.answer(
                f'Достигнут лимит активных категорий ({MAX_CATEGORIES})! '
                'Чтобы добавить новую, нажмите «Удалить категорию» и выберите категорию: '
                'её можно убрать в архив (траты сохранятся) или удалить навсегда.',
                reply_markup=keyboard_categories(categories),
            )
            return
        await state.update_data(manage_category=None, manage_category_id=None)
        await message.answer('Введите название новой категории (до 20 символов):',
                             reply_markup=keyboard_return())
        await state.set_state(AddExpenseStates.waiting_for_new_category)
        return

    if text == 'Удалить категорию':
        if len(categories) <= 1:
            await message.answer('Нельзя удалить последнюю категорию! Для начала добавьте еще одну.',
                                 reply_markup=keyboard_categories(categories))
            return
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
    normalized_name = text.strip().capitalize()
    safe_name = escape(normalized_name, quote=False)

    if res == 'restored':
        # Категория уже была в архиве: дубликат не создан, прежние траты
        # остались привязанными к ней. Сразу переходим к вводу суммы.
        await message.answer(
            f'♻️ Категория «{safe_name}» '
            'восстановлена из архива (прежние траты сохранены)!',
            reply_markup=keyboard_return(),
            parse_mode='HTML',
        )
        await state.update_data(
            category=normalized_name,
            manage_category=None,
            manage_category_id=None,
            accept=None,
        )
        await state.set_state(AddExpenseStates.waiting_for_amount)
    elif res == 'ok':
        await message.answer(
            f'Категория «{safe_name}» успешно добавлена!\n\n Можете добавить трату!',
            reply_markup=keyboard_return(),
            parse_mode='HTML',
        )
        await state.update_data(
            category=normalized_name,
            manage_category=None,
            manage_category_id=None,
            accept=None,
        )
        await state.set_state(AddExpenseStates.waiting_for_amount)
    elif res == 'exists':
        await message.answer(
            f'Категория «{safe_name}» уже существует!\n\n Можете добавить трату!',
            reply_markup=keyboard_return(),
            parse_mode='HTML',
        )
        await state.update_data(
            category=normalized_name,
            manage_category=None,
            manage_category_id=None,
            accept=None,
        )
        await state.set_state(AddExpenseStates.waiting_for_amount)
    elif res == 'limit':
        categories = await get_user_categories(message.from_user.id)
        await state.set_state(AddExpenseStates.waiting_for_category)
        await message.answer(
            f'Достигнут лимит активных категорий ({MAX_CATEGORIES})! '
            'Нажмите «Удалить категорию», чтобы убрать одну в архив '
            '(траты сохранятся) или удалить навсегда, а затем добавьте новую.',
            reply_markup=keyboard_categories(categories),
        )
        return


## delete category
@router.message(AddExpenseStates.waiting_for_category, F.text == 'Удалить категорию')
async def process_delete_category(message: Message, state: FSMContext) -> None:
    categories = await get_user_categories(message.from_user.id)
    if len(categories) <= 1:
        await message.answer('Нельзя удалить последнюю категорию! Для начала добавьте еще одну.',
                             reply_markup=keyboard_categories(categories))
        return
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

    matched = next(
        (
            (category_id, category_name)
            for category_id, category_name in await get_user_categories_with_ids(
                message.from_user.id
            )
            if category_name == text
        ),
        None,
    )
    if matched is None:
        await message.answer('Выберите категорию из списка!',
                             reply_markup=keyboard_delete_categories(categories))
        return

    category_id, category_name = matched
    await state.update_data(
        manage_category=category_name,
        manage_category_id=category_id,
        accept=None,
    )
    await message.answer(
        f'Выберите действие с категорией «{escape(category_name, quote=False)}»:',
        reply_markup=keyboard_category_manage_action(category_name, category_id),
        parse_mode='HTML',
    )
    await state.set_state(AddExpenseStates.waiting_manage_category_action)


@router.message(AddExpenseStates.waiting_manage_category_action)
async def process_manage_category_action(message: Message, state: FSMContext) -> None:
    """Позволяет передумать и выбрать другую категорию или нажать «Отмена»."""
    text = await validate_text_or_cancel(message, state)
    if text is None:
        return

    categories = await get_user_categories_with_ids(message.from_user.id)
    lookup = text.casefold()
    matched = next(
        (
            (category_id, category_name)
            for category_id, category_name in categories
            if category_name.casefold() == lookup
        ),
        None,
    )
    if matched is None:
        await message.answer(
            'Выберите категорию из списка или нажмите кнопку действия под сообщением.',
            reply_markup=keyboard_delete_categories([name for _, name in categories]),
        )
        return

    category_id, category_name = matched
    await state.update_data(
        manage_category=category_name,
        manage_category_id=category_id,
    )
    await message.answer(
        f'Выберите действие с категорией «{escape(category_name, quote=False)}»:',
        reply_markup=keyboard_category_manage_action(category_name, category_id),
        parse_mode='HTML',
    )


## inline category management: archive / permanent delete / cancel
@router.callback_query(F.data == CATEGORY_MANAGE_CANCEL_DATA)
async def manage_category_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    """Отменяет управление категорией и возвращает главное меню."""
    await state.clear()
    await _edit_callback_message(callback.message, 'Управление категорией отменено.')
    await callback.message.answer('Отмена текущего действия', reply_markup=keyboard_start())
    await callback.answer()


@router.callback_query(F.data.startswith(CATEGORY_MANAGE_ARCHIVE_PREFIX))
async def manage_category_archive(callback: CallbackQuery, state: FSMContext) -> None:
    """Мягко архивирует категорию, сообщает результат и возвращает выбор категории."""
    payload = (callback.data or '')[len(CATEGORY_MANAGE_ARCHIVE_PREFIX):]
    found = await _find_active_category(callback.from_user.id, payload)
    if found is None:
        await callback.answer('Категория не найдена или уже изменена.', show_alert=True)
        return

    category_id, category_name = found
    active_categories = await get_user_categories_with_ids(callback.from_user.id)
    if len(active_categories) <= 1:
        await callback.answer(
            'Нельзя архивировать последнюю активную категорию. Сначала добавьте ещё одну.',
            show_alert=True,
        )
        return

    archived = await archive_user_category(callback.from_user.id, category_name)
    if not archived:
        await callback.answer('Не удалось архивировать категорию: она уже изменена.', show_alert=True)
        return

    await state.update_data(
        manage_category=None,
        manage_category_id=None,
        accept=None,
        category=None,
        amount=None,
    )
    await state.set_state(AddExpenseStates.waiting_for_category)

    archive_text = (
        f'📦 Категория «{escape(category_name, quote=False)}» убрана в архив.\n\n'
        'История трат сохранена. Восстановить категорию вместе с прежними тратами '
        'можно, снова создав категорию с таким же названием.'
    )
    await _edit_callback_message(callback.message, archive_text)

    # Не принуждаем сразу создавать новую категорию: возвращаем пользователя
    # к обычному выбору категории для следующей траты.
    categories = await get_user_categories(callback.from_user.id)
    await callback.message.answer(
        'Выберите категорию траты:',
        reply_markup=keyboard_categories(categories),
    )
    await callback.answer('📦 Категория убрана в архив.')


@router.callback_query(F.data.startswith(CATEGORY_MANAGE_DELETE_PREFIX))
async def manage_category_delete_forever(callback: CallbackQuery, state: FSMContext) -> None:
    """Показывает число трат и запрашивает подтверждение безвозвратного удаления."""
    payload = (callback.data or '')[len(CATEGORY_MANAGE_DELETE_PREFIX):]
    found = await _find_active_category(callback.from_user.id, payload)
    if found is None:
        await callback.answer('Категория не найдена или уже изменена.', show_alert=True)
        return

    category_id, category_name = found
    active_categories = await get_user_categories_with_ids(callback.from_user.id)
    if len(active_categories) <= 1:
        await callback.answer(
            'Нельзя удалить последнюю активную категорию. Сначала добавьте ещё одну.',
            show_alert=True,
        )
        return

    expenses_count = await get_category_expenses_count(callback.from_user.id, category_name)
    balance = await get_user_balance(callback.from_user.id)

    await state.update_data(
        accept=category_name,
        manage_category=category_name,
        manage_category_id=category_id,
        category=None,
        amount=None,
    )
    await state.set_state(AddExpenseStates.waiting_confirm_delete)

    safe_name = escape(category_name, quote=False)
    confirm_text = (
        f'⚠️ Удалить категорию «{safe_name}» навсегда?\n\n'
        f'Количество связанных трат: <b>{expenses_count}</b>.\n'
        'Категория и все её траты будут удалены без возможности восстановления.'
    )
    if balance is not None:
        confirm_text += (
            '\n\nℹ️ Баланс при массовом удалении категории не пересчитывался.'
        )
    confirm_text += '\n\nНажмите «Да» для подтверждения или «Отмена» для выхода.'

    await _edit_callback_message(
        callback.message,
        f'🗑 Категория «{safe_name}»: удаление навсегда.\n\n'
        'Подтвердите действие в сообщении ниже.',
    )
    await callback.message.answer(
        confirm_text,
        reply_markup=keyboard_accept(),
        parse_mode='HTML',
    )
    await callback.answer()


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
            answer_text = (
                f'🗑 Категория «{escape(str(cat_to_delete), quote=False)}» '
                'и все её траты удалены безвозвратно.'
            )
            # Баланс при массовом удалении категории не пересчитывается —
            # предупреждаем пользователя, если учёт баланса включён.
            if await get_user_balance(message.from_user.id) is not None:
                answer_text += (
                    '\n\nℹ️ Баланс при массовом удалении категории не пересчитывался.'
                )
            await state.update_data(
                accept=None,
                manage_category=None,
                manage_category_id=None,
                category=None,
                amount=None,
            )
            await state.set_state(AddExpenseStates.waiting_for_category)
            categories = await get_user_categories(message.from_user.id)
            answer_text += '\n\nВыберите категорию траты:'
            await message.answer(
                answer_text,
                reply_markup=keyboard_categories(categories),
                parse_mode='HTML',
            )
            return
        else:
            await state.clear()
            await message.answer('Ошибка! Категория не найдена или уже была удалена.',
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
