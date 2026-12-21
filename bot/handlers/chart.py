from aiogram import Router, F
from aiogram.types import Message, BufferedInputFile
from aiogram.fsm.context import FSMContext

from bot.database.db import get_expenses_for_chart
from bot.services.charts import create_pie_chart
from bot.keyboards.keyboards import keyboard_start

import asyncio


router = Router(name='chart')

## waiting command chart
@router.message(F.text.in_({'/chart', 'График'}))
async def send_chart(message: Message, state: FSMContext):

    await state.clear()

    data = await get_expenses_for_chart(message.from_user.id)

    if not data:
        await message.answer('У вас пока нет трат для построения графика.',
                             reply_markup=keyboard_start())
        return

    loading_msg = await message.answer('⏳ Строю график...')

    chart_buffer = await asyncio.to_thread(create_pie_chart, data)

    if chart_buffer:

        photo = BufferedInputFile(chart_buffer.getvalue(), filename="chart.png")

        await message.answer_photo(
            photo=photo,
            caption="📊 Ваши траты по категориям",
            reply_markup=keyboard_start(),
        )

        await loading_msg.delete()
    else:
        await loading_msg.edit_text('Не удалось построить график.',
                                    reply_markup=keyboard_start())
