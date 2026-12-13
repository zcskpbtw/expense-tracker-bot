from aiogram import types
from aiogram.types import KeyboardButton
from aiogram.utils.keyboard import ReplyKeyboardBuilder
from database import MAX_CATEGORIES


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
    kb = [[types.KeyboardButton(text=label)] for label in MAIN_MENU_BUTTONS]
    keyboard = types.ReplyKeyboardMarkup(
        keyboard=kb,
        resize_keyboard=True,
        input_field_placeholder='Выберите действие:'
    )
    return keyboard

def keyboard_return():
    kb = [
        [types.KeyboardButton(text='Отмена')]
    ]
    keyboard = types.ReplyKeyboardMarkup(
        keyboard=kb,
        resize_keyboard=True
    )
    return keyboard

def keyboard_accept():
    kb = [
        [types.KeyboardButton(text='Да')],
        [types.KeyboardButton(text='Отмена')]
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
        builder.row(btn1,btn2)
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