from aiogram import Router
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from bot.keyboards.keyboards import keyboard_start


router = Router(name='fallback')


@router.message()
async def any_message(message: Message, state: FSMContext) -> None:
    """
    Последний рубеж: сообщение не совпало ни с одним хендлером.

    Сюда же приходят нажатия кнопок от клавиатуры, которая осталась на экране
    после сброса состояния (например, после рестарта бота). Поэтому состояние
    очищаем и всегда возвращаем главное меню — иначе кнопки «залипают».
    """
    await state.clear()
    await message.answer('Я тебя не понимаю. Напиши /help',
                         reply_markup=keyboard_start())