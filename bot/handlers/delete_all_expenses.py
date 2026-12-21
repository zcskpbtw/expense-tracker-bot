from aiogram import Router, F
from aiogram.filters import Command
from aiogram.types import Message
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State

from bot.database.db import delete_all_expenses, get_user_balance
from bot.keyboards.keyboards import keyboard_start, keyboard_accept


router = Router(name='delete_all')

class Delete(StatesGroup):
    waiting_accept = State()

## waiting command delete_all
@router.message(Command('delete_all'))
async def get_expenses(message: Message, state: FSMContext) -> None:

    await state.clear()

    await message.answer('Вы уверены что хотите удалить все траты?',
                         reply_markup=keyboard_accept())
    await state.set_state(Delete.waiting_accept)

## waiting state accept
@router.message(Delete.waiting_accept)
async def delete_all(message: Message, state: FSMContext):

    if not message.text or not message.text.strip():
        await state.clear()
        await message.answer('Неверный формат записи! Отправьте текст.',
                             reply_markup=keyboard_start())
        return

    if message.text.lower() == 'отмена':
        await message.answer('Отмена текущего действия',
                             reply_markup=keyboard_start())

    elif message.text.lower() == 'да':
        if await delete_all_expenses(message.from_user.id) > 0:
            answer_text = 'Траты успешно удалены!'
            # Полная очистка истории не пересчитывает баланс — предупреждаем,
            # если учёт баланса у пользователя включён.
            if await get_user_balance(message.from_user.id) is not None:
                answer_text += (
                    '\n\nℹ️ Текущий баланс при очистке истории не пересчитывался.'
                )
            await message.answer(answer_text,
                                 reply_markup=keyboard_start())
        else:
            await message.answer('Таблица трат пуста!',
                                 reply_markup=keyboard_start())

    else:
        await message.answer('Я тебя не понимаю',
                             reply_markup=keyboard_start())
    await state.clear()
