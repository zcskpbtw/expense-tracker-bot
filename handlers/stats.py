from aiogram import Router, F
from aiogram.types import Message
from aiogram.fsm.context import FSMContext

from database import get_all_expenses, get_max_expense, get_avg_expenses, get_list_expenses
from keyboards import keyboard_start
from utils import format_amount


router = Router(name='stats')

## waiting command stats
@router.message(F.text.in_({'/stats', 'Статистика'}))
async def stats(message: Message, state: FSMContext):

    await state.clear()

    if not get_list_expenses(message.from_user.id):
        await message.answer('У вас пока что не трат', reply_markup=keyboard_start())
        return

    text = ''

    for amount, days in get_all_expenses(message.from_user.id):
        text += f'Всего за период ({days}), было потрачено: {format_amount(amount)} руб.\n\n'

    for date, category, amount in get_max_expense(message.from_user.id):
        text += f'Максимальная трата \nДата: {date} | {category} - {format_amount(amount)} руб. \n\n'

    for amounts, days in get_avg_expenses(message.from_user.id):
        try:
            text += f'За эти дни в среднем было потрачено: {format_amount(amounts/days)} руб.'
        except ZeroDivisionError:
            await message.answer('Нет трат!', reply_markup=keyboard_start())
            return

    # Клавиатура возвращается всегда: в диалог пользователь мог попасть из меню,
    # и без явного reply_markup он остался бы с кнопками несуществующего шага.
    await message.answer(text, reply_markup=keyboard_start())



