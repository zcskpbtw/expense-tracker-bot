"""Тесты слоя БД: миграция, архив категорий, баланс и месячные лимиты."""

import asyncio
import contextlib
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

from bot.database import db


class TemporaryDatabaseTestCase(unittest.IsolatedAsyncioTestCase):
    """Изолирует каждый тест собственной временной базой SQLite."""

    async def asyncSetUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory(prefix='expense-bot-test-')
        self.tmp_path = Path(self._tmpdir.name)
        self.db_file = self.tmp_path / 'expenses.db'
        self._old_db_path = db.DB_PATH
        self._old_db_dir = db.DB_DIR
        db.DB_DIR = self.tmp_path
        db.DB_PATH = self.db_file

    async def asyncTearDown(self) -> None:
        db.DB_PATH = self._old_db_path
        db.DB_DIR = self._old_db_dir
        # Даём aiosqlite завершить фоновые задачи и только потом удаляем каталог:
        # на Windows незакрытый файл не удалить (PermissionError).
        await asyncio.sleep(0)
        self._tmpdir.cleanup()

    def sql_query(self, query: str, params: tuple = ()) -> list[tuple]:
        """Выполняет служебный SQL-запрос через отдельное соединение."""
        with contextlib.closing(sqlite3.connect(self.db_file)) as connection:
            try:
                return connection.execute(query, params).fetchall()
            finally:
                connection.commit()


class DbFeaturesTests(TemporaryDatabaseTestCase):
    async def test_migration_of_old_schema(self) -> None:
        """Старая схема получает balance и is_archived, данные сохраняются."""
        with contextlib.closing(sqlite3.connect(self.db_file)) as connection:
            connection.executescript(
                '''
                CREATE TABLE users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    telegram_id INTEGER UNIQUE NOT NULL
                );
                CREATE TABLE categories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                );
                CREATE TABLE expenses (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    category_id INTEGER NOT NULL,
                    date TEXT,
                    amount INT,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
                    FOREIGN KEY (category_id) REFERENCES categories(id) ON DELETE CASCADE
                );
                '''
            )
            connection.execute(
                'INSERT INTO users (telegram_id) VALUES (?)', (101,)
            )
            connection.execute(
                'INSERT INTO categories (user_id, name) VALUES (1, ?)',
                ('Старая категория',),
            )
            connection.execute(
                'INSERT INTO expenses (user_id, category_id, date, amount) '
                'VALUES (1, 1, ?, ?)',
                (date.today().isoformat(), 123.45),
            )
            connection.commit()

        await db.init_db()
        # Повторный запуск миграции на уже обновлённой БД должен быть безопасным.
        await db.init_db()

        users_columns = {
            row[1] for row in self.sql_query('PRAGMA table_info(users)')
        }
        categories_columns = {
            row[1] for row in self.sql_query('PRAGMA table_info(categories)')
        }
        self.assertIn('balance', users_columns)
        self.assertIn('is_archived', categories_columns)

        # Старые данные сохранены, существующие категории остались активными.
        self.assertEqual(
            self.sql_query('SELECT balance FROM users WHERE telegram_id = 101'),
            [(None,)],
        )
        self.assertEqual(
            self.sql_query('SELECT name, is_archived FROM categories'),
            [('Старая категория', 0)],
        )
        self.assertEqual(
            self.sql_query('SELECT amount FROM expenses'),
            [(123.45,)],
        )

        tables = {
            row[0]
            for row in self.sql_query(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        self.assertIn('users_limits', tables)
        self.assertIn('users_limits_categories', tables)
        self.assertEqual(
            await db.get_user_categories(101), ['Старая категория']
        )

    async def test_archive_keeps_stats_and_restores_same_category(self) -> None:
        """Архив скрывает категорию, но сохраняет траты, статистику и id."""
        await db.init_db()
        telegram_id = 202
        await db.set_default_categories(telegram_id)
        self.assertEqual(await db.add_user_category(telegram_id, 'Хобби'), 'ok')

        categories = await db.get_user_categories_with_ids(telegram_id)
        hobby_id = dict((name, cid) for cid, name in categories)['Хобби']
        await db.add_expense(
            telegram_id, date.today().isoformat(), 'Хобби', 300
        )
        self.assertTrue(
            await db.set_category_limit(telegram_id, 'Хобби', 1000)
        )

        self.assertTrue(
            await db.archive_user_category(telegram_id, 'Хобби')
        )

        # В активных категориях и активных лимитах категории больше нет.
        self.assertNotIn('Хобби', await db.get_user_categories(telegram_id))
        status = await db.get_limits_status(telegram_id)
        self.assertNotIn(
            'Хобби',
            [item['category'] for item in status['category_limits']],
        )

        # История, статистика и график по-прежнему учитывают трату.
        stats = await db.get_detailed_stats(telegram_id, 'all')
        self.assertIsNotNone(stats)
        self.assertAlmostEqual(float(stats['total_amount']), 300.0)
        chart_data = dict(await db.get_expenses_for_chart(telegram_id))
        self.assertAlmostEqual(float(chart_data['Хобби']), 300.0)
        page = await db.get_paginated_expenses(
            telegram_id, page=1, period='all'
        )
        self.assertEqual(page['total_count'], 1)
        self.assertEqual(page['items'][0][1], 'Хобби')

        # Повторное создание с другим регистром восстанавливает ту же запись.
        self.assertEqual(
            await db.add_user_category(telegram_id, 'хобби'), 'restored'
        )
        restored = await db.get_user_categories_with_ids(telegram_id)
        restored_ids = dict((name, cid) for cid, name in restored)
        self.assertEqual(restored_ids['Хобби'], hobby_id)

        page_after = await db.get_paginated_expenses(
            telegram_id, page=1, period='all'
        )
        self.assertEqual(page_after['total_count'], 1)
        self.assertEqual(page_after['items'][0][1], 'Хобби')

    async def test_balance_debit_negative_and_refund_on_delete(self) -> None:
        """Трата списывает баланс (в том числе в минус), удаление возвращает."""
        await db.init_db()
        telegram_id = 303
        await db.set_default_categories(telegram_id)
        await db.set_user_balance(telegram_id, 100)

        result = await db.add_expense(
            telegram_id, date.today().isoformat(), 'Кафе', 150
        )
        self.assertEqual(result['new_balance'], -50.0)
        self.assertEqual(await db.get_user_balance(telegram_id), -50.0)

        page = await db.get_paginated_expenses(
            telegram_id, page=1, period='all'
        )
        expense_id = page['items'][0][0]

        deleted, new_balance = await db.delete_id_expense(
            telegram_id, expense_id
        )
        self.assertTrue(deleted)
        self.assertEqual(new_balance, 100.0)
        self.assertEqual(await db.get_user_balance(telegram_id), 100.0)

        # Повторное удаление не возвращает сумму второй раз.
        self.assertEqual(
            await db.delete_id_expense(telegram_id, expense_id),
            (False, None),
        )
        self.assertEqual(await db.get_user_balance(telegram_id), 100.0)

    async def test_limit_warnings_at_80_and_over_100_percent(self) -> None:
        """Лимиты предупреждают на 80% и при превышении, траты сохраняются."""
        await db.init_db()
        telegram_id = 404
        today = date.today().isoformat()
        await db.set_default_categories(telegram_id)
        await db.set_global_limit(telegram_id, 1000)
        self.assertTrue(
            await db.set_category_limit(telegram_id, 'Продукты', 500)
        )

        # Ровно 80% лимита категории: 400 из 500.
        first = await db.add_expense(telegram_id, today, 'Продукты', 400)
        self.assertTrue(
            any(
                'Приближение к лимиту категории' in warning
                for warning in first['warnings']
            )
        )

        # Больше 100% лимита категории: 501 из 500.
        second = await db.add_expense(telegram_id, today, 'Продукты', 101)
        self.assertTrue(
            any(
                'Превышен лимит категории' in warning
                for warning in second['warnings']
            )
        )
        self.assertFalse(
            any('Превышен общий' in warning for warning in second['warnings'])
        )

        # Общий лимит достигает 80%: 801 из 1000.
        third = await db.add_expense(telegram_id, today, 'Продукты', 300)
        self.assertTrue(
            any(
                'Приближение к общему месячному лимиту' in warning
                for warning in third['warnings']
            )
        )

        # Общий лимит превышен: 1001 из 1000.
        fourth = await db.add_expense(telegram_id, today, 'Продукты', 200)
        self.assertTrue(
            any(
                'Превышен общий месячный лимит' in warning
                for warning in fourth['warnings']
            )
        )

        # Трата при превышении лимита всё равно сохранена.
        page = await db.get_paginated_expenses(
            telegram_id, page=1, per_page=10, period='all'
        )
        self.assertEqual(page['total_count'], 4)
        self.assertAlmostEqual(float(page['total_sum']), 1001.0)


if __name__ == '__main__':
    unittest.main()
