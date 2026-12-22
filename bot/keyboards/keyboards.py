from aiogram import types
from aiogram.types import KeyboardButton, InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import ReplyKeyboardBuilder, InlineKeyboardBuilder
from bot.database.db import MAX_CATEGORIES
from bot.utils.validators import format_amount

# Кнопки главного меню. Один источник истины: по этому кортежу строится
# клавиатура и проверяет MenuGuardMiddleware, поэтому список не разъедется.
MAIN_MENU_BUTTONS: tuple[str, ...] = (
    'Добавить трату',
    'Баланс',
    'Список трат',
    'Статистика',
    'Лимиты',
    'График',
    'Удаление',
    'Помощь',
)

# Telegram ограничивает callback_data 64 байтами UTF-8. Название категории
# может быть длиннее (например, 20 эмодзи — это до 80 байт), поэтому все
# callback-данные с названиями строятся через fit_callback_data().
MAX_CALLBACK_DATA_BYTES = 64

# Короткие callback-префиксы управления категорией. В обработчике
# поддерживаются и id категории, и название (для обратной совместимости).
CATEGORY_MANAGE_ARCHIVE_PREFIX = 'cma:'
CATEGORY_MANAGE_DELETE_PREFIX = 'cmd:'
CATEGORY_MANAGE_CANCEL_DATA = 'cmc'


def truncate_utf8(text: str, max_bytes: int) -> str:
    """Обрезает строку до max_bytes байт UTF-8, не разрывая символ."""
    if max_bytes <= 0:
        return ''
    encoded = text.encode('utf-8')
    if len(encoded) <= max_bytes:
        return text
    # errors='ignore' отбрасывает неполный многобайтовый символ на границе.
    return encoded[:max_bytes].decode('utf-8', errors='ignore')


def fit_callback_data(prefix: str, payload: str) -> str:
    """
    Склеивает префикс и payload, гарантированно укладываясь в 64 байта UTF-8.

    Если данных слишком много, обрезается только payload по границе символа.
    Префикс должен быть коротким и не обрезается.
    """
    prefix_bytes = len(prefix.encode('utf-8'))
    available = MAX_CALLBACK_DATA_BYTES - prefix_bytes
    if available <= 0:
        raise ValueError('Префикс callback_data не может занимать 64 байта и более.')
    return prefix + truncate_utf8(str(payload), available)


def keyboard_start():
    buttons = [KeyboardButton(text=label) for label in MAIN_MENU_BUTTONS[:8]]
    kb = [
        [buttons[0], buttons[1]],
        [buttons[2], buttons[3]],
        [buttons[4], buttons[5]],
        [buttons[6], buttons[7]],
    ]
    keyboard = types.ReplyKeyboardMarkup(
        keyboard=kb,
        resize_keyboard=True,
        input_field_placeholder='Выберите действие:',
    )
    return keyboard


def keyboard_add():
    kb = [
        [
            types.KeyboardButton(text='Сегодня'),
            types.KeyboardButton(text='Вчера'),
        ],
        [types.KeyboardButton(text='Отмена')],
    ]
    keyboard = types.ReplyKeyboardMarkup(
        keyboard=kb,
        resize_keyboard=True,
        input_field_placeholder='Введите дату:',
    )
    return keyboard


def keyboard_return():
    kb = [
        [KeyboardButton(text='Отмена')],
    ]
    keyboard = types.ReplyKeyboardMarkup(
        keyboard=kb,
        resize_keyboard=True,
    )
    return keyboard


def keyboard_accept():
    kb = [
        [KeyboardButton(text='Да')],
        [KeyboardButton(text='Отмена')],
    ]
    keyboard = types.ReplyKeyboardMarkup(
        keyboard=kb,
        resize_keyboard=True,
    )
    return keyboard


def keyboard_categories(categories: list[str]):
    builder = ReplyKeyboardBuilder()

    for category in categories:
        builder.button(text=category)

    builder.adjust(3)

    btn1 = KeyboardButton(text='Добавить категорию')
    btn2 = KeyboardButton(text='Удалить категорию')

    if len(categories) < MAX_CATEGORIES:
        builder.row(btn1, btn2)
    else:
        builder.row(btn2)

    builder.row(KeyboardButton(text='Отмена'))

    return builder.as_markup(resize_keyboard=True)


def keyboard_delete_categories(categories: list[str]):
    builder = ReplyKeyboardBuilder()

    for category in categories:
        builder.button(text=category)

    builder.adjust(3)

    builder.row(KeyboardButton(text='Отмена'))

    return builder.as_markup(resize_keyboard=True)


def keyboard_category_manage_action(
    category_name: str,
    category_id: int | None = None,
) -> InlineKeyboardMarkup:
    """
    Inline-выбор действия с категорией при добавлении траты.

    Если передан category_id, в callback_data кладётся именно он — это самый
    короткий и однозначный вариант. Без id используется название, безопасно
    обрезанное по границе символа UTF-8 под лимит Telegram в 64 байта.
    """
    payload = str(category_id) if category_id is not None else category_name
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text='📦 В архив (сохранить траты)',
                callback_data=fit_callback_data(
                    CATEGORY_MANAGE_ARCHIVE_PREFIX, payload
                ),
            )
        ],
        [
            InlineKeyboardButton(
                text='🗑 Удалить навсегда (с тратами)',
                callback_data=fit_callback_data(
                    CATEGORY_MANAGE_DELETE_PREFIX, payload
                ),
            )
        ],
        [
            InlineKeyboardButton(
                text='⬅️ Отмена',
                callback_data=CATEGORY_MANAGE_CANCEL_DATA,
            )
        ],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def keyboard_stats_period(active_period: str = 'month') -> InlineKeyboardMarkup:
    """
    Inline-клавиатура для переключения периода статистики.
    active_period: 'today', 'week', 'month', 'all'
    """
    builder = InlineKeyboardBuilder()

    buttons = [
        ('today', 'Сегодня'),
        ('week', 'Неделя'),
        ('month', 'Месяц'),
        ('all', 'Всё время'),
    ]

    for key, title in buttons:
        display_title = f'• {title} •' if key == active_period else title
        builder.button(
            text=display_title,
            callback_data=f'stats_period:{key}',
        )

    builder.adjust(2)
    return builder.as_markup()


def keyboard_expenses_list(page: int, total_pages: int, period: str = 'all') -> InlineKeyboardMarkup:
    """
    Inline-клавиатура для списка трат с пагинацией и фильтром периода.
    """
    builder = InlineKeyboardBuilder()

    # Первый ряд: навигация по страницам (только если страниц больше одной)
    if total_pages > 1:
        # Кнопка назад
        if page > 1:
            builder.button(text='⬅️', callback_data=f'list_page:{period}:{page - 1}')
        else:
            builder.button(text='·', callback_data='list_noop')

        # Индикатор страницы
        builder.button(text=f'Стр. {page}/{total_pages}', callback_data='list_noop')

        # Кнопка вперёд
        if page < total_pages:
            builder.button(text='➡️', callback_data=f'list_page:{period}:{page + 1}')
        else:
            builder.button(text='·', callback_data='list_noop')

        builder.adjust(3)

    # Второй ряд: переключение фильтра периода
    all_text = '• Все •' if period == 'all' else 'Все'
    month_text = '• За месяц •' if period == 'month' else 'За месяц'

    builder.button(text=all_text, callback_data='list_page:all:1')
    builder.button(text=month_text, callback_data='list_page:month:1')

    builder.adjust(2)
    return builder.as_markup()


def keyboard_delete_expenses(items: list[tuple], page: int, total_pages: int) -> InlineKeyboardMarkup:
    """
    Inline-клавиатура для выбора траты к удалению с пагинацией.
    items: список кортежей (expense_id, category_name, amount, date_str)
    """
    rows: list[list[InlineKeyboardButton]] = []

    # Каждая трата — отдельный ряд
    for expense_id, category_name, amount, date_str in items:
        short_date = date_str.split('-')[2] + '.' + date_str.split('-')[1]

        if len(category_name) > 16:
            display_cat = category_name[:15] + '…'
        else:
            display_cat = category_name

        button_text = f' {display_cat} — {format_amount(amount)} руб. ({short_date})'
        rows.append([
            InlineKeyboardButton(
                text=button_text,
                callback_data=f'del_exp_item:{expense_id}:{page}',
            )
        ])

    # Ряд пагинации
    if total_pages > 1:
        if page > 1:
            prev_btn = InlineKeyboardButton(text='⬅️', callback_data=f'del_exp_page:{page - 1}')
        else:
            prev_btn = InlineKeyboardButton(text='·', callback_data='del_exp_noop')

        page_btn = InlineKeyboardButton(text=f'Стр. {page}/{total_pages}', callback_data='del_exp_noop')

        if page < total_pages:
            next_btn = InlineKeyboardButton(text='➡️', callback_data=f'del_exp_page:{page + 1}')
        else:
            next_btn = InlineKeyboardButton(text='·', callback_data='del_exp_noop')

        rows.append([prev_btn, page_btn, next_btn])

    # Кнопка закрытия
    rows.append([
        InlineKeyboardButton(text='❌ Закрыть', callback_data='del_exp_close'),
    ])

    return InlineKeyboardMarkup(inline_keyboard=rows)


def keyboard_limits_main(has_global: bool, has_categories_limits: bool) -> InlineKeyboardMarkup:
    """Inline-клавиатура главного экрана системы месячных лимитов."""
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text='💰 Общий лимит', callback_data='lim_global_menu')],
        [InlineKeyboardButton(text='📂 Лимит на категорию', callback_data='lim_cat_select')],
    ]

    if has_global or has_categories_limits:
        rows.append([
            InlineKeyboardButton(
                text='➕ Увеличить лимит / Возврат',
                callback_data='lim_inc_menu',
            )
        ])

    return InlineKeyboardMarkup(inline_keyboard=rows)


def keyboard_global_limit_actions(has_global: bool) -> InlineKeyboardMarkup:
    """Inline-клавиатура действий с общим месячным лимитом."""
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text='✏️ Задать / изменить', callback_data='lim_global_set')],
    ]

    if has_global:
        rows.append([
            InlineKeyboardButton(
                text='🗑 Сбросить общий лимит',
                callback_data='lim_global_del',
            )
        ])

    rows.append([InlineKeyboardButton(text='⬅️ Назад', callback_data='lim_back')])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def keyboard_limits_categories(categories: list[str], action_prefix: str) -> InlineKeyboardMarkup:
    """
    Inline-клавиатура выбора категории: по две кнопки в ряд.

    Название в callback_data обрезается по границе символа UTF-8, чтобы
    данные не превышали 64 байта даже для длинных эмодзи-названий.
    Обработчик находит категорию по полному имени или однозначному префиксу.
    """
    rows: list[list[InlineKeyboardButton]] = []

    for index in range(0, len(categories), 2):
        pair = categories[index:index + 2]
        rows.append([
            InlineKeyboardButton(
                text=category_name,
                callback_data=fit_callback_data(
                    f'{action_prefix}:', category_name
                ),
            )
            for category_name in pair
        ])

    rows.append([InlineKeyboardButton(text='⬅️ Назад', callback_data='lim_back')])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def keyboard_category_limit_actions(
    category_name: str,
    has_limit: bool,
) -> InlineKeyboardMarkup:
    """Inline-клавиатура действий с лимитом конкретной категории."""
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text='✏️ Задать / изменить',
                callback_data=fit_callback_data('lim_cat_set:', category_name),
            )
        ],
    ]

    if has_limit:
        rows.append([
            InlineKeyboardButton(
                text='🗑 Сбросить лимит',
                callback_data=fit_callback_data('lim_cat_del:', category_name),
            )
        ])

    rows.append([InlineKeyboardButton(text='⬅️ Назад', callback_data='lim_cat_select')])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def keyboard_increase_target(
    has_global: bool,
    limited_categories: list[str],
) -> InlineKeyboardMarkup:
    """Inline-клавиатура выбора лимита для увеличения."""
    rows: list[list[InlineKeyboardButton]] = []

    if has_global:
        rows.append([
            InlineKeyboardButton(text='💰 Общий лимит', callback_data='lim_inc_global'),
        ])

    for index in range(0, len(limited_categories), 2):
        pair = limited_categories[index:index + 2]
        rows.append([
            InlineKeyboardButton(
                text=category_name,
                callback_data=fit_callback_data('lim_inc_cat:', category_name),
            )
            for category_name in pair
        ])

    rows.append([InlineKeyboardButton(text='⬅️ Назад', callback_data='lim_back')])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def keyboard_delete_menu() -> InlineKeyboardMarkup:
    """Inline-клавиатура выбора режима удаления."""
    builder = InlineKeyboardBuilder()

    builder.button(
        text='Удалить конкретную трату',
        callback_data='del_menu:single',
    )
    builder.button(
        text='Очистить все траты',
        callback_data='del_menu:all',
    )
    builder.button(
        text='❌ Закрыть',
        callback_data='del_menu:close',
    )

    builder.adjust(1)
    return builder.as_markup()


def keyboard_balance_main(has_balance: bool) -> InlineKeyboardMarkup:
    """
    Inline-клавиатура главного экрана баланса.

    Кнопка сброса показывается только при активном учёте баланса.
    """
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text='➕ Пополнить баланс',
                callback_data='bal_topup',
            )
        ],
        [
            InlineKeyboardButton(
                text='✏️ Установить точный баланс',
                callback_data='bal_set',
            )
        ],
    ]

    if has_balance:
        rows.append([
            InlineKeyboardButton(
                text='🗑 Отключить / сбросить баланс',
                callback_data='bal_reset',
            )
        ])

    return InlineKeyboardMarkup(inline_keyboard=rows)
