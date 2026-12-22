from html import escape

from aiogram import Router, F
from aiogram.types import Message, CallbackQuery
from aiogram.fsm.context import FSMContext

from bot.database.db import get_detailed_stats, get_user_balance
from bot.keyboards.keyboards import keyboard_stats_period, keyboard_start
from bot.utils.validators import format_amount

router = Router(name='stats')


def _build_stats_text(
    stats: dict | None,
    period: str,
    balance: float | None = None,
) -> str:
    """
    Формирует текст сообщения со статистикой.

    Если учёт баланса включён (balance is not None), вверху сводки выводится
    текущий баланс пользователя. Названия категорий экранируются для HTML.
    """
    period_titles = {
        'today': '📊 <b>Статистика за сегодня:</b>',
        'week': '📊 <b>Статистика за последние 7 дней:</b>',
        'month': '📊 <b>Статистика за текущий месяц:</b>',
        'all': '📊 <b>Статистика за всё время:</b>',
    }

    title = period_titles.get(period, '📊 <b>Статистика:</b>')
    balance_line = (
        f'💳 Текущий баланс: <b>{format_amount(balance)} руб.</b>'
        if balance is not None
        else ''
    )

    if not stats:
        parts = [title]
        if balance_line:
            parts.append(balance_line)
        parts.append('За этот период трат пока нет.')
        return '\n\n'.join(parts)

    total = stats['total_amount']
    count = stats['count']
    avg_per_day = stats['avg_per_day']
    max_amt, max_cat, max_date = stats['max_expense']
    top_categories = stats['top_categories']
    prev_total = stats['prev_total']

    text = title
    if balance_line:
        text += f"\n\n{balance_line}"
    text += f"\n\n💰 Потрачено: <b>{format_amount(total)} руб.</b>"

    if prev_total is not None and prev_total > 0:
        diff_pct = round(((total - prev_total) / prev_total) * 100)
        if diff_pct > 0:
            text += f"\n📈 На <b>{diff_pct}% больше</b>, чем за прошлый период ({format_amount(prev_total)} руб.)"
        elif diff_pct < 0:
            text += f"\n📉 На <b>{abs(diff_pct)}% меньше</b>, чем за прошлый период ({format_amount(prev_total)} руб.)"
        else:
            text += f"\n➖ Столько же, сколько за прошлый период"

    safe_max_cat = escape(str(max_cat), quote=False)
    safe_max_date = escape(str(max_date), quote=False)
    text += f"\n🧾 Количество трат: <b>{count}</b>"
    text += f"\n📅 В среднем в день: <b>{format_amount(avg_per_day)} руб.</b>"
    text += f"\n🔥 Максимальная трата: <b>{format_amount(max_amt)} руб.</b> — {safe_max_cat} ({safe_max_date})"

    text += "\n\n🏆 <b>Топ категории:</b>"
    for cat_name, cat_sum in top_categories:
        safe_cat_name = escape(str(cat_name), quote=False)
        pct = (cat_sum / total) * 100 if total > 0 else 0
        bar_filled = max(1, round(pct / 12.5)) if cat_sum > 0 else 0  # 8 символов = 100%
        bar = '▓' * bar_filled + '░' * (8 - bar_filled)
        text += f"\n{safe_cat_name} — {format_amount(cat_sum)} руб. ({pct:.1f}%) {bar}"

    return text


## waiting command stats
@router.message(F.text.in_({'/stats', 'Статистика'}))
async def stats(message: Message, state: FSMContext):
    await state.clear()

    await message.answer('Раздел статистики:', reply_markup=keyboard_start())

    stats_data = await get_detailed_stats(message.from_user.id, period='month')
    balance = await get_user_balance(message.from_user.id)
    text = _build_stats_text(stats_data, 'month', balance)

    await message.answer(
        text,
        reply_markup=keyboard_stats_period('month'),
        parse_mode='HTML'
    )


## Inline buttons for period selection
@router.callback_query(F.data.startswith('stats_period:'))
async def stats_period(callback: CallbackQuery):
    period = callback.data.split(':', 1)[1]

    if period not in {'today', 'week', 'month', 'all'}:
        await callback.answer('Некорректный период.', show_alert=True)
        return

    stats_data = await get_detailed_stats(callback.from_user.id, period=period)
    balance = await get_user_balance(callback.from_user.id)
    text = _build_stats_text(stats_data, period, balance)

    try:
        await callback.message.edit_text(
            text,
            reply_markup=keyboard_stats_period(period),
            parse_mode='HTML'
        )
    except Exception:
        # Если сообщение не удалось отредактировать (например, оно слишком старое),
        # просто игнорируем ошибку, чтобы не падать.
        pass

    await callback.answer()
