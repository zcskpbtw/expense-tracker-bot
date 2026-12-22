"""Система месячных лимитов: общий лимит и лимиты по категориям."""

from datetime import date
from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot.database.db import (
    delete_category_limit,
    delete_global_limit,
    get_limits_status,
    get_user_categories,
    increase_category_limit,
    increase_global_limit,
    set_category_limit,
    set_global_limit,
)
from bot.keyboards.keyboards import (
    keyboard_category_limit_actions,
    keyboard_global_limit_actions,
    keyboard_increase_target,
    keyboard_limits_categories,
    keyboard_limits_main,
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

router = Router(name='limits')

MONTH_NAMES: tuple[str, ...] = (
    'январь',
    'февраль',
    'март',
    'апрель',
    'май',
    'июнь',
    'июль',
    'август',
    'сентябрь',
    'октябрь',
    'ноябрь',
    'декабрь',
)

PROGRESS_BAR_LENGTH = 10


class LimitsStates(StatesGroup):
    waiting_global_amount = State()
    waiting_category_amount = State()
    waiting_increase_amount = State()


def _limit_percent(spent: float | int, limit: float | int | None) -> float | None:
    """Возвращает процент расхода от лимита или None, если лимит не положительный."""
    if limit is None or limit <= 0:
        return None
    return spent / limit * 100


def _progress_bar(percent: float) -> str:
    """Строит визуальную полосу прогресса из '▓' и '░'."""
    clamped = max(0.0, min(percent, 100.0))
    filled = round(clamped / 100 * PROGRESS_BAR_LENGTH)
    return '▓' * filled + '░' * (PROGRESS_BAR_LENGTH - filled)


def _render_limit_progress(spent: float | int, limit: float | int) -> str:
    """Формирует HTML-блок прогресса по одному лимиту."""
    spent = spent or 0
    percent = _limit_percent(spent, limit)
    bar_percent = percent if percent is not None else (100.0 if spent > limit else 0.0)
    percent_text = f'{percent:.1f}%' if percent is not None else '—'

    lines = [
        f'Потрачено: <b>{format_amount(spent)}</b> из <b>{format_amount(limit)}</b> руб.',
        f'Прогресс: {_progress_bar(bar_percent)} {percent_text}',
    ]

    if spent > limit:
        lines.append(f'❌ Перерасход: <b>{format_amount(spent - limit)} руб.</b>')
    else:
        lines.append(f'✅ Осталось: <b>{format_amount(limit - spent)} руб.</b>')

    return '\n'.join(lines)


def _build_limits_text(status: dict) -> str:
    """Формирует текст главного экрана лимитов за текущий месяц."""
    today = date.today()
    month_title = f'{MONTH_NAMES[today.month - 1]} {today.year}'

    lines = [f'📊 <b>Лимиты на {month_title}</b>', '']

    lines.append('💰 <b>Общий месячный лимит</b>')
    global_limit = status.get('global_limit')
    global_spent = status.get('global_spent', 0) or 0
    if global_limit is None:
        lines.append('Не установлен.')
    else:
        lines.append(_render_limit_progress(global_spent, global_limit))

    lines.extend(['', '📂 <b>Лимиты по категориям</b>'])
    category_limits = status.get('category_limits') or []
    if not category_limits:
        lines.append('Пока не установлены.')
    else:
        for item in category_limits:
            category_name = escape(str(item.get('category', '')), quote=False)
            limit = item.get('limit')
            spent = item.get('spent', 0) or 0
            lines.append('')
            lines.append(f'📌 <b>{category_name}</b>')
            if limit is None:
                lines.append('Не установлен.')
            else:
                lines.append(_render_limit_progress(spent, limit))

    return '\n'.join(lines)


def _main_keyboard(status: dict) -> InlineKeyboardMarkup:
    """Строит клавиатуру главного экрана по данным статуса лимитов."""
    return keyboard_limits_main(
        status.get('global_limit') is not None,
        bool(status.get('category_limits')),
    )


def _resolve_category_name(payload: str, categories: list[str]) -> str | None:
    """
    Находит категорию по значению из callback_data.

    Сначала ищется точное совпадение. Если название в callback_data было
    обрезано по границе символа UTF-8 под лимит 64 байта, ищется категория,
    название которой начинается с payload. Неоднозначный префикс отклоняется.
    """
    if not payload:
        return None
    if payload in categories:
        return payload

    prefix_matches = [name for name in categories if name.startswith(payload)]
    if len(prefix_matches) == 1:
        return prefix_matches[0]
    return None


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


async def _show_main(callback: CallbackQuery) -> None:
    """Перерисовывает главный экран лимитов свежими данными из БД."""
    status = await get_limits_status(callback.from_user.id)
    await _edit_or_send(callback, _build_limits_text(status), _main_keyboard(status))


async def _read_limit_amount(message: Message, state: FSMContext) -> int | None:
    """
    Читает сумму лимита из сообщения.

    Поддерживает отмену через кнопку 'Отмена': очищает состояние и возвращает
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
        return parse_amount(text)
    except AmountValidationError as exc:
        await message.answer(str(exc), reply_markup=keyboard_return())
        return None


## Главный экран лимитов: команда /limits и кнопка 'Лимиты'
@router.message(Command('limits'))
@router.message(F.text == 'Лимиты')
async def cmd_limits(message: Message, state: FSMContext) -> None:
    """Показывает статус месячных лимитов и прогресс расходов."""
    await state.clear()

    # Разворачиваем нижнюю Reply-клавиатуру, если она была свёрнута
    await message.answer('🎯 Раздел лимитов:', reply_markup=keyboard_start())

    status = await get_limits_status(message.from_user.id)
    await message.answer(
        _build_limits_text(status),
        reply_markup=_main_keyboard(status),
        parse_mode='HTML',
    )


@router.callback_query(F.data == 'lim_back')
async def limits_back(callback: CallbackQuery, state: FSMContext) -> None:
    """Возвращает пользователя на главный экран лимитов."""
    await state.clear()
    await _show_main(callback)
    await callback.answer()


## Общий лимит
@router.callback_query(F.data == 'lim_global_menu')
async def global_limit_menu(callback: CallbackQuery, state: FSMContext) -> None:
    """Показывает экран управления общим месячным лимитом."""
    await state.clear()
    status = await get_limits_status(callback.from_user.id)
    global_limit = status.get('global_limit')

    if global_limit is None:
        text = '💰 <b>Общий месячный лимит</b>\n\nЛимит не установлен.'
    else:
        global_spent = status.get('global_spent', 0) or 0
        text = (
            '💰 <b>Общий месячный лимит</b>\n\n'
            + _render_limit_progress(global_spent, global_limit)
        )

    await _edit_or_send(
        callback,
        text,
        keyboard_global_limit_actions(global_limit is not None),
    )
    await callback.answer()


@router.callback_query(F.data == 'lim_global_set')
async def global_limit_set(callback: CallbackQuery, state: FSMContext) -> None:
    """Запрашивает сумму нового общего месячного лимита."""
    await state.clear()
    await state.set_state(LimitsStates.waiting_global_amount)
    await callback.message.answer(
        'Введите сумму общего месячного лимита в рублях (целое число):',
        reply_markup=keyboard_return(),
    )
    await callback.answer()


@router.callback_query(F.data == 'lim_global_del')
async def global_limit_delete(callback: CallbackQuery, state: FSMContext) -> None:
    """Удаляет общий месячный лимит и обновляет экран."""
    await state.clear()
    deleted = await delete_global_limit(callback.from_user.id)
    await _show_main(callback)
    await callback.answer(
        '✅ Общий лимит сброшен.' if deleted else 'Общий лимит не был установлен.'
    )


## Лимиты по категориям
@router.callback_query(F.data == 'lim_cat_select')
async def category_limit_select(callback: CallbackQuery, state: FSMContext) -> None:
    """Показывает список категорий для выбора лимита."""
    await state.clear()
    categories = await get_user_categories(callback.from_user.id)

    if categories:
        text = '📂 <b>Лимит на категорию</b>\n\nВыберите категорию:'
    else:
        text = (
            '📂 <b>Лимит на категорию</b>\n\n'
            'У вас пока нет категорий. Добавьте категорию через «Добавить трату».'
        )

    await _edit_or_send(
        callback,
        text,
        keyboard_limits_categories(categories, 'lim_cat_pick'),
    )
    await callback.answer()


@router.callback_query(F.data.startswith('lim_cat_pick:'))
async def category_limit_pick(callback: CallbackQuery, state: FSMContext) -> None:
    """Показывает экран управления лимитом выбранной категории."""
    await state.clear()
    payload = callback.data.split(':', 1)[1]

    categories = await get_user_categories(callback.from_user.id)
    category_name = _resolve_category_name(payload, categories)
    if category_name is None:
        await callback.answer('Категория не найдена.', show_alert=True)
        return

    status = await get_limits_status(callback.from_user.id)
    item = next(
        (
            limit_item
            for limit_item in status.get('category_limits', [])
            if limit_item.get('category') == category_name
        ),
        None,
    )

    title = f'📂 <b>{escape(category_name, quote=False)}</b>'
    if item is None:
        text = f'{title}\n\nЛимит не установлен.'
        has_limit = False
    else:
        text = f'{title}\n\n{_render_limit_progress(item["spent"], item["limit"])}'
        has_limit = True

    await _edit_or_send(
        callback,
        text,
        keyboard_category_limit_actions(category_name, has_limit),
    )
    await callback.answer()


@router.callback_query(F.data.startswith('lim_cat_set:'))
async def category_limit_set(callback: CallbackQuery, state: FSMContext) -> None:
    """Запрашивает сумму месячного лимита для выбранной категории."""
    await state.clear()
    payload = callback.data.split(':', 1)[1]

    categories = await get_user_categories(callback.from_user.id)
    category_name = _resolve_category_name(payload, categories)
    if category_name is None:
        await callback.answer('Категория не найдена.', show_alert=True)
        return

    await state.update_data(category=category_name)
    await state.set_state(LimitsStates.waiting_category_amount)
    await callback.message.answer(
        f'Введите сумму месячного лимита для категории '
        f'«{escape(category_name, quote=False)}» в рублях (целое число):',
        reply_markup=keyboard_return(),
        parse_mode='HTML',
    )
    await callback.answer()


@router.callback_query(F.data.startswith('lim_cat_del:'))
async def category_limit_delete(callback: CallbackQuery, state: FSMContext) -> None:
    """Удаляет лимит конкретной категории и обновляет экран."""
    await state.clear()
    payload = callback.data.split(':', 1)[1]

    categories = await get_user_categories(callback.from_user.id)
    category_name = _resolve_category_name(payload, categories)
    if category_name is None:
        await callback.answer('Категория не найдена.', show_alert=True)
        return

    deleted = await delete_category_limit(callback.from_user.id, category_name)
    await _show_main(callback)
    await callback.answer(
        '✅ Лимит категории сброшен.'
        if deleted
        else 'Лимит категории не был установлен.'
    )


## Увеличение лимита / возврат
@router.callback_query(F.data == 'lim_inc_menu')
async def increase_limit_menu(callback: CallbackQuery, state: FSMContext) -> None:
    """Показывает выбор лимита для увеличения."""
    await state.clear()
    status = await get_limits_status(callback.from_user.id)
    has_global = status.get('global_limit') is not None
    limited_categories = [
        item['category'] for item in status.get('category_limits', [])
    ]

    if has_global or limited_categories:
        text = (
            '➕ <b>Увеличить лимит / Возврат</b>\n\n'
            'Выберите лимит, который хотите увеличить:'
        )
    else:
        text = (
            '➕ <b>Увеличить лимит / Возврат</b>\n\n'
            'Установленных лимитов пока нет.'
        )

    await _edit_or_send(
        callback,
        text,
        keyboard_increase_target(has_global, limited_categories),
    )
    await callback.answer()


@router.callback_query(F.data == 'lim_inc_global')
async def global_limit_increase_start(callback: CallbackQuery, state: FSMContext) -> None:
    """Запрашивает сумму увеличения общего лимита."""
    await state.clear()
    status = await get_limits_status(callback.from_user.id)
    current_limit = status.get('global_limit')

    if current_limit is None:
        await callback.answer(
            'Общий лимит не установлен. Сначала задайте его.',
            show_alert=True,
        )
        return

    await state.update_data(
        increase_target='global',
        increase_category=None,
    )
    await state.set_state(LimitsStates.waiting_increase_amount)
    await callback.message.answer(
        'На сколько рублей увеличить общий лимит?\n'
        f'Текущий лимит: {format_amount(current_limit)} руб.\n\n'
        'Введите сумму прибавки или возврата:',
        reply_markup=keyboard_return(),
    )
    await callback.answer()


@router.callback_query(F.data.startswith('lim_inc_cat:'))
async def category_limit_increase_start(callback: CallbackQuery, state: FSMContext) -> None:
    """Запрашивает сумму увеличения лимита выбранной категории."""
    await state.clear()
    payload = callback.data.split(':', 1)[1]
    status = await get_limits_status(callback.from_user.id)
    category_limits = status.get('category_limits', [])
    limited_categories = [item['category'] for item in category_limits]
    category_name = _resolve_category_name(payload, limited_categories)
    item = next(
        (
            limit_item
            for limit_item in category_limits
            if limit_item.get('category') == category_name
        ),
        None,
    )

    if category_name is None or item is None:
        await callback.answer(
            'Лимит на эту категорию не установлен.',
            show_alert=True,
        )
        return

    await state.update_data(
        increase_target='category',
        increase_category=category_name,
    )
    await state.set_state(LimitsStates.waiting_increase_amount)
    await callback.message.answer(
        f'На сколько рублей увеличить лимит категории '
        f'«{escape(category_name, quote=False)}»?\n'
        f'Текущий лимит: {format_amount(item["limit"])} руб.\n\n'
        'Введите сумму прибавки или возврата:',
        reply_markup=keyboard_return(),
        parse_mode='HTML',
    )
    await callback.answer()


## FSM-ввод сумм
@router.message(LimitsStates.waiting_global_amount)
async def process_global_amount(message: Message, state: FSMContext) -> None:
    """Сохраняет новый общий месячный лимит."""
    amount = await _read_limit_amount(message, state)
    if amount is None:
        return

    await set_global_limit(message.from_user.id, amount)
    await state.clear()
    await message.answer(
        f'✅ Общий месячный лимит установлен: <b>{format_amount(amount)} руб.</b>',
        reply_markup=keyboard_start(),
        parse_mode='HTML',
    )


@router.message(LimitsStates.waiting_category_amount)
async def process_category_amount(message: Message, state: FSMContext) -> None:
    """Сохраняет месячный лимит для выбранной категории."""
    data = await state.get_data()
    category_name = data.get('category')

    if not category_name:
        await state.clear()
        await message.answer(
            'Сессия устарела. Откройте раздел «Лимиты» заново: /limits',
            reply_markup=keyboard_start(),
        )
        return

    amount = await _read_limit_amount(message, state)
    if amount is None:
        return

    if not await set_category_limit(message.from_user.id, category_name, amount):
        await state.clear()
        await message.answer(
            f'Не удалось установить лимит: категория '
            f'«{escape(str(category_name), quote=False)}» не найдена.',
            reply_markup=keyboard_start(),
            parse_mode='HTML',
        )
        return

    await state.clear()
    await message.answer(
        f'✅ Лимит по категории «{escape(str(category_name), quote=False)}» установлен: '
        f'<b>{format_amount(amount)} руб.</b>',
        reply_markup=keyboard_start(),
        parse_mode='HTML',
    )


@router.message(LimitsStates.waiting_increase_amount)
async def process_increase_amount(message: Message, state: FSMContext) -> None:
    """Увеличивает выбранный лимит на введённую сумму прибавки/возврата."""
    data = await state.get_data()
    target = data.get('increase_target')
    category_name = data.get('increase_category')

    if target not in {'global', 'category'} or (target == 'category' and not category_name):
        await state.clear()
        await message.answer(
            'Сессия устарела. Откройте раздел «Лимиты» заново: /limits',
            reply_markup=keyboard_start(),
        )
        return

    amount = await _read_limit_amount(message, state)
    if amount is None:
        return

    telegram_id = message.from_user.id

    if target == 'global':
        new_limit = await increase_global_limit(telegram_id, amount)
        if new_limit is None:
            await state.clear()
            await message.answer(
                'Не удалось увеличить общий лимит: он не установлен '
                '(возможно, был сброшен).',
                reply_markup=keyboard_start(),
            )
            return

        await state.clear()
        await message.answer(
            f'✅ Общий месячный лимит увеличен на <b>{format_amount(amount)} руб.</b>\n'
            f'Новый общий лимит: <b>{format_amount(new_limit)} руб.</b>',
            reply_markup=keyboard_start(),
            parse_mode='HTML',
        )
        return

    new_limit = await increase_category_limit(telegram_id, category_name, amount)
    if new_limit is None:
        await state.clear()
        await message.answer(
            f'Не удалось увеличить лимит категории '
            f'«{escape(str(category_name), quote=False)}»: '
            'он не установлен (возможно, был сброшен).',
            reply_markup=keyboard_start(),
            parse_mode='HTML',
        )
        return

    await state.clear()
    await message.answer(
        f'✅ Лимит категории «{escape(str(category_name), quote=False)}» увеличен на '
        f'<b>{format_amount(amount)} руб.</b>\n'
        f'Новый лимит: <b>{format_amount(new_limit)} руб.</b>',
        reply_markup=keyboard_start(),
        parse_mode='HTML',
    )
