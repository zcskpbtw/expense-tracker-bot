from aiogram import Router, F
from aiogram.types import Message
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext

from bot.keyboards.keyboards import keyboard_start
from bot.database.db import set_default_categories

HELP_TEXT = (
    '<b>Справка по боту</b>\n\n'
    '<b>Основные разделы:</b>\n'
    '• <b>Добавить трату</b> (/add) — выбрать категорию, ввести сумму и дату.\n'
    '• <b>Баланс</b> (/balance) — учёт остатка средств: пополнение, установка точной суммы и отключение.\n'
    '• <b>Список трат</b> (/list) — история расходов с переключением «Все / За месяц».\n'
    '• <b>Статистика</b> (/stats) — аналитика за день, неделю, месяц или всё время + Топ-3 категории.\n'
    '• <b>Лимиты</b> (/limits) — общий бюджет на месяц, лимиты по категориям и уведомления при 80% / 100%.\n'
    '• <b>График</b> (/chart) — наглядная диаграмма трат по категориям.\n'
    '• <b>Удаление</b> (/delete) — удаление конкретной траты или полная очистка истории.\n\n'
    '<b>Быстрый ввод:</b>\n'
    '• <b>Даты:</b> кнопки «Сегодня» / «Вчера» или текстом (<code>15.12.2026</code>, <code>15 12</code>, <code>вчера</code>).\n'
    '• <b>Категории:</b> до 9 штук (свои можно добавить или удалить прямо при записи траты).'
)

router = Router(name='start')

## waiting command start
@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:

    await state.clear()

    await set_default_categories(message.from_user.id)

    await message.answer('Привет! Я твой бот для учета трат, что-бы добавить трату или посмотреть статистику, жми на кнопки!\n\n'
                         'Для помощи: /help',
                         reply_markup=keyboard_start())

## waiting command help
@router.message(F.text.in_({'/help', 'Помощь'}))
async def cmd_help(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(
        HELP_TEXT,
        reply_markup=keyboard_start(),
        parse_mode='HTML',
    )
