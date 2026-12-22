"""Тесты валидаторов, HTML-экранирования и лимита callback_data."""

import unittest
from datetime import date, timedelta

from bot.handlers.limits import _build_limits_text, _resolve_category_name
from bot.handlers.list_expenses import _build_expenses_list_text
from bot.handlers.stats import _build_stats_text
from bot.keyboards.keyboards import (
    keyboard_balance_main,
    keyboard_category_limit_actions,
    keyboard_category_manage_action,
    keyboard_delete_expenses,
    keyboard_delete_menu,
    keyboard_expenses_list,
    keyboard_global_limit_actions,
    keyboard_increase_target,
    keyboard_limits_categories,
    keyboard_limits_main,
    keyboard_stats_period,
)
from bot.utils.validators import AmountValidationError, parse_amount, parse_date

# 20 эмодзи — допустимая длина названия категории (20 символов), но 80 байт UTF-8.
LONG_CATEGORY = '😀' * 20
DANGEROUS_CATEGORIES = (
    '<script>alert(1)</script>',
    'Кофе & чай',
)


def _callback_datas(keyboard):
    """Возвращает все непустые callback_data inline-клавиатуры."""
    for row in keyboard.inline_keyboard:
        for button in row:
            if button.callback_data is not None:
                yield button.callback_data


class ParseAmountTests(unittest.IsolatedAsyncioTestCase):
    async def test_accepts_integers_and_fractions(self) -> None:
        self.assertEqual(parse_amount('450'), 450.0)
        self.assertEqual(parse_amount(' 1 000 '), 1000.0)
        self.assertEqual(parse_amount('12.5'), 12.5)
        self.assertEqual(parse_amount('12,50'), 12.5)

    async def test_allow_zero(self) -> None:
        self.assertEqual(parse_amount('0', allow_zero=True), 0.0)
        with self.assertRaises(AmountValidationError):
            parse_amount('0', allow_zero=False)
        with self.assertRaises(AmountValidationError):
            parse_amount('0')

    async def test_rejects_negative_nan_inf_and_extra_digits(self) -> None:
        invalid_values = [
            '-1',
            '-0.01',
            'NaN',
            'nan',
            'Inf',
            'inf',
            '-Inf',
            '12.345',
            '12,345',
            '1,000.50',
            '',
            'abc',
        ]
        for value in invalid_values:
            with self.subTest(value=value):
                with self.assertRaises(AmountValidationError):
                    parse_amount(value)


class ParseDateTests(unittest.IsolatedAsyncioTestCase):
    async def test_relative_dates(self) -> None:
        self.assertEqual(parse_date('сегодня'), date.today())
        self.assertEqual(parse_date('вчера'), date.today() - timedelta(days=1))

    async def test_absolute_dates(self) -> None:
        expected = date(2026, 12, 7)
        self.assertEqual(parse_date('07.12.2026'), expected)
        self.assertEqual(parse_date('07 12 2026'), expected)
        self.assertEqual(
            parse_date('07.12'),
            date(date.today().year, 12, 7),
        )
        self.assertIsNone(parse_date('32.13.2026'))


class HtmlEscapingTests(unittest.IsolatedAsyncioTestCase):
    async def test_expenses_list_escapes_category_names(self) -> None:
        data = {
            'total_count': 2,
            'total_sum': 250.0,
            'page': 1,
            'items': [
                (1, DANGEROUS_CATEGORIES[0], 100.0, '2026-12-07'),
                (2, DANGEROUS_CATEGORIES[1], 150.0, '2026-12-07'),
            ],
        }
        text = _build_expenses_list_text(data, 'all')
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', text)
        self.assertNotIn('<script>', text)
        self.assertIn('Кофе &amp; чай', text)

    async def test_stats_escapes_category_names(self) -> None:
        stats = {
            'total_amount': 200.0,
            'count': 2,
            'avg_per_day': 100.0,
            'max_expense': (150.0, DANGEROUS_CATEGORIES[0], '2026-12-07'),
            'top_categories': [
                (DANGEROUS_CATEGORIES[0], 100.0),
                (DANGEROUS_CATEGORIES[1], 100.0),
            ],
            'prev_total': None,
        }
        text = _build_stats_text(stats, 'month')
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', text)
        self.assertNotIn('<script>', text)
        self.assertIn('Кофе &amp; чай', text)

    async def test_limits_escapes_category_names(self) -> None:
        status = {
            'global_limit': None,
            'global_spent': 0,
            'category_limits': [
                {
                    'category': DANGEROUS_CATEGORIES[0],
                    'limit': 1000,
                    'spent': 100,
                },
                {
                    'category': DANGEROUS_CATEGORIES[1],
                    'limit': 500,
                    'spent': 50,
                },
            ],
        }
        text = _build_limits_text(status)
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', text)
        self.assertNotIn('<script>', text)
        self.assertIn('Кофе &amp; чай', text)


class CallbackDataSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def test_truncated_callback_resolves_unique_category(self) -> None:
        keyboard = keyboard_category_limit_actions(LONG_CATEGORY, has_limit=True)
        data = next(_callback_datas(keyboard))
        payload = data.split(':', 1)[1]
        self.assertEqual(
            _resolve_category_name(payload, [LONG_CATEGORY]),
            LONG_CATEGORY,
        )
        self.assertIsNone(
            _resolve_category_name('Общ', ['Общий', 'Общепит'])
        )

    async def test_category_manage_action_prefers_category_id(self) -> None:
        keyboard = keyboard_category_manage_action(LONG_CATEGORY, category_id=42)
        datas = list(_callback_datas(keyboard))
        self.assertIn('cma:42', datas)
        self.assertIn('cmd:42', datas)
        self.assertIn('cmc', datas)

    async def test_all_callback_data_fits_64_utf8_bytes(self) -> None:
        keyboards = [
            keyboard_category_manage_action(LONG_CATEGORY),
            keyboard_category_manage_action(LONG_CATEGORY, category_id=42),
            keyboard_limits_categories(
                [LONG_CATEGORY, *DANGEROUS_CATEGORIES], 'lim_cat_pick'
            ),
            keyboard_category_limit_actions(LONG_CATEGORY, has_limit=True),
            keyboard_category_limit_actions(
                DANGEROUS_CATEGORIES[1], has_limit=False
            ),
            keyboard_increase_target(
                True, [LONG_CATEGORY, *DANGEROUS_CATEGORIES]
            ),
            keyboard_delete_expenses(
                [(42, LONG_CATEGORY, 123.45, '2026-12-07')],
                page=1,
                total_pages=2,
            ),
            keyboard_stats_period('month'),
            keyboard_expenses_list(page=2, total_pages=3, period='all'),
            keyboard_limits_main(True, True),
            keyboard_global_limit_actions(True),
            keyboard_delete_menu(),
            keyboard_balance_main(True),
        ]

        for keyboard in keyboards:
            for data in _callback_datas(keyboard):
                with self.subTest(data=data):
                    self.assertLessEqual(len(data.encode('utf-8')), 64)
                    # Обрезка не должна ломать многобайтовые символы UTF-8.
                    self.assertEqual(
                        data.encode('utf-8').decode('utf-8'), data
                    )


if __name__ == '__main__':
    unittest.main()
