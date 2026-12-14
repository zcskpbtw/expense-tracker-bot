import random
import sqlite3
from datetime import date, timedelta
from pathlib import Path

DB_PATH = Path(__file__).resolve().parents[1] / 'data' / 'expenses.db'


def add_test_expenses(telegram_id: int, count: int = 50) -> None:
    with sqlite3.connect(DB_PATH) as con:
        con.execute('PRAGMA foreign_keys = ON')
        cur = con.cursor()

        # 1. Находим внутренний id пользователя
        cur.execute('SELECT id FROM users WHERE telegram_id = ?', (telegram_id,))
        row = cur.fetchone()
        if row is None:
            print(f'Пользователь с telegram_id={telegram_id} не найден в таблице users!')
            return

        internal_user_id = row[0]

        # 2. Получаем реальные id категорий этого пользователя (до 5 штук)
        cur.execute(
            'SELECT id, name FROM categories WHERE user_id = ? ORDER BY id ASC LIMIT 5',
            (internal_user_id,),
        )
        categories = cur.fetchall()
        if not categories:
            print('У пользователя нет категорий! Сначала нажми /start в боте.')
            return

        category_ids = [cat_id for cat_id, _ in categories]

        # 3. Генерируем траты за последние 45 дней (попадут и в Сегодня, и в Неделю, и в Месяц, и в Прошлый месяц)
        today = date.today()
        sample_amounts = [150, 250, 320, 450, 580, 750, 900, 1200, 1500, 2100, 3400, 4800]

        expenses_to_insert = []
        for i in range(count):
            cat_id = category_ids[i % len(category_ids)]
            # Первые 3 траты ставим на сегодня, остальные распределяем по последним 45 дням
            days_ago = 0 if i < 3 else random.randint(1, 45)
            exp_date = (today - timedelta(days=days_ago)).strftime('%Y-%m-%d')
            amount = random.choice(sample_amounts)
            expenses_to_insert.append((internal_user_id, cat_id, exp_date, amount))

        cur.executemany(
            'INSERT INTO expenses (user_id, category_id, date, amount) VALUES (?, ?, ?, ?)',
            expenses_to_insert,
        )
        con.commit()

    print(
        f'Успешно добавлено {count} тестовых трат для пользователя id={internal_user_id} '
        f'по {len(category_ids)} категориям!'
    )


if __name__ == '__main__':
    add_test_expenses(1677362996, count=50)
