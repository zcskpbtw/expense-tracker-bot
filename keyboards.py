from aiogram import types
from aiogram.types import KeyboardButton, InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import ReplyKeyboardBuilder, InlineKeyboardBuilder
from database import MAX_CATEGORIES

# Кнопки главного меню. Один источник истины: по этому кортежу строится
# клавиатура и проверяет MenuGuardMiddleware, поэтому список не разъедется.
MAIN_MENU_BUTTONS: tuple[str, ...] = (
    'Добавить трату',
    'Статистика',
    'График',
    'Список трат',
    'Удалить трату',
)


def keyboard_start():
    kb = [[KeyboardButton(text=label)] for label in MAIN_MENU_BUTTONS]
    keyboard = types.ReplyKeyboardMarkup(
        keyboard=kb,
        resize_keyboard=True,
        input_field_placeholder='Выберите действие:'
    )
    return keyboard


def keyboard_add():
    kb = [
        [types.KeyboardButton(text='Сегодня')],
        [types.KeyboardButton(text='Отмена')]
    ]
    keyboard = types.ReplyKeyboardMarkup(
        keyboard=kb,
        resize_keyboard=True,
        input_field_placeholder='Введите дату:'
    )
    return keyboard


def keyboard_return():
    kb = [
        [KeyboardButton(text='Отмена')]
    ]
    keyboard = types.ReplyKeyboardMarkup(
        keyboard=kb,
        resize_keyboard=True
    )
    return keyboard


def keyboard_accept():
    kb = [
        [KeyboardButton(text='Да')],
        [KeyboardButton(text='Отмена')]
    ]
    keyboard = types.ReplyKeyboardMarkup(
        keyboard=kb,
        resize_keyboard=True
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
        ('all', 'Всё время')
    ]

    for key, title in buttons:
        display_title = f'• {title} •' if key == active_period else title
        builder.button(
            text=display_title,
            callback_data=f'stats_period:{key}'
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