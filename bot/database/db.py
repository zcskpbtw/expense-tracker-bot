import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

# Абсолютный путь к файлу БД. Раньше здесь был относительный 'expenses.db',
# поэтому запуск из другого каталога (systemd, планировщик, чужой cwd) создавал
# пустую базу рядом с процессом — «все траты исчезли». Путь можно переопределить
# через DB_PATH, иначе берём файл рядом с этим модулем.
BASE_DIR = Path(__file__).resolve().parents[2]
DB_DIR = BASE_DIR / 'data'
DB_PATH = DB_DIR / 'expenses.db'
DB_DIR.mkdir(parents=True, exist_ok=True)
DB_NAME = Path(os.getenv('DB_PATH') or DB_PATH).resolve()

# Лимит категорий на пользователя: правило одно для БД и для клавиатуры.
MAX_CATEGORIES = 9

# Сколько ждать освобождения блокировки, прежде чем отдать «database is locked».
BUSY_TIMEOUT_MS = 5000


@contextmanager
def _get_cursor():
    """
    Открывает соединение, коммитит при успехе и откатывает при ошибке.

    busy_timeout обязателен: без него параллельная запись сразу падает с
    «database is locked» вместо короткого ожидания.
    """
    con = sqlite3.connect(DB_NAME, timeout=BUSY_TIMEOUT_MS / 1000)
    cur = con.cursor()
    cur.execute('PRAGMA foreign_keys = ON;')
    cur.execute(f'PRAGMA busy_timeout = {BUSY_TIMEOUT_MS};')

    try:
        # IMMEDIATE берёт блокировку записи сразу: проверки и INSERT не
        # перемешиваются с параллельной записью. Открываем здесь, на свежем
        # соединении, — внутри запроса SQLite ответит «transaction within a
        # transaction», потому что чтение уже открыло транзакцию.
        cur.execute('BEGIN IMMEDIATE')
        yield cur
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def _get_or_create_user(cur, telegram_id):
    """
    Возвращает внутренний id пользователя, создавая запись при первом визите.

    Вставка идёт через ON CONFLICT DO NOTHING: два одновременных апдейта от
    нового пользователя не должны ломать UNIQUE(telegram_id) исключением.
    """
    cur.execute('''
                        INSERT INTO users (telegram_id)
                        VALUES (?)
                        ON CONFLICT (telegram_id) DO NOTHING
            ''', (telegram_id,))

    cur.execute('''
                        SELECT id
                        FROM users
                        WHERE telegram_id = ?
            ''', (telegram_id,))

    return cur.fetchone()[0]


## add .bd
def init_db():
    with _get_cursor() as cur:
        cur.execute('''
        CREATE TABLE IF NOT EXISTS users 
        (
        id INTEGER PRIMARY KEY AUTOINCREMENT, 
        telegram_id INTEGER UNIQUE NOT NULL 
           );''')

        cur.execute('''
        CREATE TABLE IF NOT EXISTS categories 
        (
        id INTEGER PRIMARY KEY AUTOINCREMENT, 
        user_id INTEGER NOT NULL, 
        name TEXT NOT NULL, 
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE 
           );''')

        cur.execute('''
        CREATE TABLE IF NOT EXISTS expenses 
        (
        id INTEGER PRIMARY KEY AUTOINCREMENT, 
        user_id INTEGER NOT NULL, 
        category_id INTEGER NOT NULL, 
        date TEXT, 
        amount INT, 
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE, 
        FOREIGN KEY (category_id) REFERENCES categories(id) ON DELETE CASCADE 
           );''')

        cur.execute('''
        CREATE TABLE IF NOT EXISTS users_limits 
        (
        id INTEGER PRIMARY KEY AUTOINCREMENT, 
        user_id INTEGER UNIQUE NOT NULL, 
        limit_global INT, 
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE 
               );''')

        cur.execute('''
        CREATE TABLE IF NOT EXISTS users_limits_categories 
        (
        id INTEGER PRIMARY KEY AUTOINCREMENT, 
        user_id INTEGER NOT NULL, 
        category_id INTEGER NOT NULL, 
        limit_category INT, 
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE, 
        FOREIGN KEY (category_id) REFERENCES categories(id) ON DELETE CASCADE, 
        UNIQUE(user_id, category_id)
                   );''')

        _migrate_schema(cur)


def _migrate_schema(cur) -> None:
    """
    Доводит уже существующую БД до актуальной схемы.

    CREATE TABLE IF NOT EXISTS не меняет готовую таблицу, поэтому старый файл
    без UNIQUE(user_id, name) остался бы с возможностью плодить дубли
    категорий. Здесь сначала схлопываем существующие дубли, потом создаём
    уникальный индекс — на подготовленных данных он не упадёт.
    """
    # 1. Схлопываем дубликаты: траты перевешиваем на самую раннюю категорию.
    cur.execute('''
        UPDATE expenses
        SET category_id = (
            SELECT MIN(c2.id) FROM categories c2
            WHERE c2.user_id = (
                SELECT c1.user_id FROM categories c1 WHERE c1.id = expenses.category_id
            )
            AND c2.name = (
                SELECT c1.name FROM categories c1 WHERE c1.id = expenses.category_id
            )
        )
        WHERE category_id NOT IN (
            SELECT MIN(id) FROM categories GROUP BY user_id, name
        )
    ''')
    cur.execute('''
        DELETE FROM categories
        WHERE id NOT IN (SELECT MIN(id) FROM categories GROUP BY user_id, name)
    ''')

    # 2. Теперь уникальность можно зафиксировать на уровне схемы.
    cur.execute('''
        CREATE UNIQUE INDEX IF NOT EXISTS idx_categories_user_name
        ON categories (user_id, name)
    ''')

    # 3. Индексы под фактические запросы: выборки по пользователю и дате.
    cur.execute('CREATE INDEX IF NOT EXISTS idx_expenses_user ON expenses (user_id)')
    cur.execute('CREATE INDEX IF NOT EXISTS idx_expenses_category ON expenses (category_id)')
    cur.execute('CREATE INDEX IF NOT EXISTS idx_expenses_user_date ON expenses (user_id, date)')


## add
def add_expense(telegram_id, date, category_name, amount):
    with _get_cursor() as cur:
        user_id_db = _get_or_create_user(cur, telegram_id)
        category_id_db = _get_or_create_category(cur, user_id_db, category_name)

        cur.execute('''
                        INSERT INTO expenses (user_id,
                                              category_id,
                                              date,
                                              amount)
                        VALUES (?,?,?,?)
        ''', (user_id_db, category_id_db, date, amount))


def _get_or_create_category(cur, user_id_db, name):
    """
    Возвращает id категории, создавая её при отсутствии.

    Вставка через ON CONFLICT защищена уникальным индексом (user_id, name):
    два параллельных апдейта не наплодят дубликатов, а один просто получит
    существующую строку.
    """
    cur.execute('''
                    INSERT INTO categories (user_id, name) 
                    VALUES (?,?) 
                    ON CONFLICT (user_id, name) DO NOTHING
        ''', (user_id_db, name))

    cur.execute('''
                    SELECT id 
                    FROM categories 
                    WHERE user_id = ? 
                    AND name = ?
        ''', (user_id_db, name))

    return cur.fetchone()[0]

def add_user_category(telegram_id, name):
    """
    Добавляет категорию пользователю.

    Проверки и вставка идут атомарно внутри одной транзакции: раньше между
    SELECT COUNT и INSERT другой апдейт мог занять последний слот или создать
    ту же категорию, и в базу попадали дубликаты сверх лимита.
    Возвращает 'ok' | 'exists' | 'limit'.
    """
    with _get_cursor() as cur:
        name = name.strip().capitalize()

        user_id_db = _get_or_create_user(cur, telegram_id)

        # Транзакцию уже открыл _get_cursor() через BEGIN IMMEDIATE: блокировка
        # записи взята до первого запроса, поэтому подсчёт лимита и вставку
        # не может перемешать вторая транзакция.
        cur.execute('''
                        SELECT COUNT(*) 
                        FROM categories 
                        WHERE user_id = ?
        ''', (user_id_db,))

        if cur.fetchone()[0] >= MAX_CATEGORIES:
            return 'limit'

        cur.execute('''
                        INSERT INTO categories (user_id, name) 
                        VALUES (?,?) 
                        ON CONFLICT (user_id, name) DO NOTHING
        ''', (user_id_db, name))

        # rowcount == 0 значит, что строка уже была (сработал UNIQUE-индекс).
        return 'ok' if cur.rowcount else 'exists'

## for keyboard
def get_user_categories(telegram_id):
    with _get_cursor() as cur:
        cur.execute('''
                        SELECT name 
                        FROM categories 
                        WHERE user_id = (SELECT id 
                                         FROM users 
                                         WHERE telegram_id = ?)
        ''',(telegram_id,))

        rows = cur.fetchall()
        row = [row[0] for row in rows ]

        return row


## default categories
def set_default_categories(telegram_id):
    with _get_cursor() as cur:
        user_id_db = _get_or_create_user(cur, telegram_id)

        cur.execute('''
                        SELECT COUNT(*) 
                        FROM categories 
                        WHERE user_id = ? 
        ''', (user_id_db,))

        category_row = cur.fetchone()
        if category_row[0] == 0:

            data = ['Продукты', 'Транспорт', 'Развлечения', 'Кафе', 'Дом']
            rows = [(user_id_db, name) for name in data]
            cur.executemany('''
                            INSERT INTO categories (user_id, name) 
                            VALUES (?,?)
            ''', rows)


## stats
def get_detailed_stats(telegram_id: int, period: str = 'month') -> dict | None:
    """
    Возвращает подробную статистику за выбранный период.
    period: 'today', 'week', 'month', 'all'
    """
    with _get_cursor() as cur:
        # Базовые условия
        user_id = _get_or_create_user(cur, telegram_id)
        base_where = [f"e.user_id = {user_id}", "e.date <= DATE('now', 'localtime')"]

        # Определяем диапазоны дат
        if period == 'today':
            current_where = base_where + ["e.date = DATE('now', 'localtime')"]
            prev_where = base_where + ["e.date = DATE('now', 'localtime', '-1 day')"]
        elif period == 'week':
            current_where = base_where + [
                "e.date >= DATE('now', 'localtime', '-6 days')",
                "e.date <= DATE('now', 'localtime')"
            ]
            prev_where = base_where + [
                "e.date >= DATE('now', 'localtime', '-13 days')",
                "e.date <= DATE('now', 'localtime', '-7 days')"
            ]
        elif period == 'month':
            current_where = base_where + [
                "strftime('%Y-%m', e.date) = strftime('%Y-%m', 'now', 'localtime')"
            ]
            prev_where = base_where + [
                "strftime('%Y-%m', e.date) = strftime('%Y-%m', 'now', 'localtime', 'start of month', '-1 day')"
            ]
        elif period == 'all':
            current_where = base_where.copy()
            prev_where = None
        else:
            return None

        # Текущий период
        cur.execute(f'''
            SELECT 
                SUM(e.amount) as total,
                COUNT(e.id) as count,
                MAX(e.amount) as max_amt,
                c.name as max_cat,
                e.date as max_date
            FROM expenses e
            JOIN categories c ON c.id = e.category_id
            WHERE {" AND ".join(current_where)}
        ''')
        row = cur.fetchone()
        if not row or row[0] is None:
            return None

        total_amount = row[0]
        count = row[1]
        max_amt = row[2]
        max_cat = row[3]
        max_date = row[4]

        # Топ категории
        cur.execute(f'''
            SELECT c.name, SUM(e.amount) as sum_amt
            FROM expenses e
            JOIN categories c ON c.id = e.category_id
            WHERE {" AND ".join(current_where)}
            GROUP BY c.id
            ORDER BY sum_amt DESC
            LIMIT 3
        ''')
        top_categories = cur.fetchall()

        # Прошлый период
        prev_total = None
        if prev_where:
            cur.execute(f'''
                SELECT SUM(e.amount)
                FROM expenses e
                WHERE {" AND ".join(prev_where)}
            ''')
            prev_row = cur.fetchone()
            if prev_row and prev_row[0] is not None:
                prev_total = prev_row[0]

        # Средний расход в день
        if period == 'today':
            avg_per_day = total_amount
        elif period == 'week':
            avg_per_day = total_amount / 7
        elif period == 'month':
            cur.execute("SELECT CAST(strftime('%d', 'now', 'localtime') AS INTEGER)")
            days_in_month = cur.fetchone()[0]
            avg_per_day = total_amount / max(1, days_in_month)
        elif period == 'all':
            cur.execute('''
                SELECT 
                    julianday(DATE('now', 'localtime')) - julianday(MIN(e.date)) + 1
                FROM expenses e
                WHERE e.user_id = ?
            ''', (user_id,))
            days_total = cur.fetchone()[0]
            avg_per_day = total_amount / max(1, days_total)

        return {
            'total_amount': total_amount,
            'count': count,
            'avg_per_day': avg_per_day,
            'max_expense': (max_amt, max_cat, max_date),
            'top_categories': top_categories,
            'prev_total': prev_total
        }


## chart
def get_expenses_for_chart(telegram_id):
    with _get_cursor() as cur:
            cur.execute('''
                        SELECT c.name, 
                            SUM(e.amount) AS sum_amounts 
                        FROM expenses e 
                        JOIN categories c ON c.id = e.category_id 
                        JOIN users u ON u.id = e.user_id 
                        WHERE u.telegram_id =  ? 
                        GROUP BY c.name 
                        ORDER BY sum_amounts DESC ;
            ''', (telegram_id,))
            res = cur.fetchall()

    return res


## list
def get_list_expenses(telegram_id):
    with _get_cursor() as cur:
        cur.execute('''
                        SELECT * FROM (
                            SELECT e.id, 
                            c.name,            
                            e.amount, 
                            e.date 
                            FROM users u 
                            JOIN categories c ON c.user_id = u.id 
                            JOIN expenses e ON e.user_id = u.id 
                            AND e.category_id = c.id
                            WHERE u.telegram_id = ?
                            ORDER BY e.date DESC, e.id DESC
                            LIMIT 10
                        )
                        ORDER BY id ASC;
        ''',(telegram_id,))
        res = cur.fetchall()

        return res


def get_paginated_expenses(telegram_id: int, page: int = 1, per_page: int = 10, period: str = 'all') -> dict:
    """
    Возвращает траты пользователя с пагинацией и фильтром по периоду.

    :param telegram_id: Telegram ID пользователя
    :param page: Номер страницы (начиная с 1)
    :param per_page: Количество записей на странице
    :param period: 'all' или 'month'
    :return: Словарь с данными для пагинации и списком трат
    """
    with _get_cursor() as cur:
        user_id = _get_or_create_user(cur, telegram_id)

        # Базовый запрос для подсчёта
        count_query = '''
            SELECT COUNT(e.id), COALESCE(SUM(e.amount), 0)
            FROM expenses e
            JOIN users u ON e.user_id = u.id
            JOIN categories c ON e.category_id = c.id
            WHERE u.telegram_id = ?
        '''
        params = [telegram_id]

        if period == 'month':
            count_query += " AND strftime('%Y-%m', e.date) = strftime('%Y-%m', 'now', 'localtime')"

        cur.execute(count_query, params)
        total_count, total_sum = cur.fetchone()

        # Запрос для получения страницы
        items_query = '''
            SELECT e.id, c.name, e.amount, e.date
            FROM expenses e
            JOIN users u ON e.user_id = u.id
            JOIN categories c ON e.category_id = c.id
            WHERE u.telegram_id = ?
        '''

        if period == 'month':
            items_query += " AND strftime('%Y-%m', e.date) = strftime('%Y-%m', 'now', 'localtime')"

        items_query += '''
            ORDER BY e.date DESC, e.id DESC
            LIMIT ? OFFSET ?
        '''

        offset = (page - 1) * per_page
        cur.execute(items_query, [telegram_id, per_page, offset])
        items = cur.fetchall()

        total_pages = max(1, (total_count + per_page - 1) // per_page)

        return {
            'items': items,
            'total_count': total_count,
            'total_sum': total_sum,
            'page': page,
            'total_pages': total_pages
        }


## delete
def delete_id_expense(telegram_id: int, expense_id: int) -> bool:
    """
    Удаляет трату пользователя по ID.
    Возвращает True, если строка была удалена, иначе False.
    """
    with _get_cursor() as cur:
        cur.execute('''
                        DELETE FROM expenses 
                        WHERE id = ? 
                        AND user_id = (SELECT id FROM users WHERE telegram_id = ?) 
                        ''',(expense_id, telegram_id))
        return cur.rowcount > 0

def delete_category_expenses(telegram_id, category):
    with _get_cursor() as cur:
        cur.execute('''
                        DELETE FROM categories 
                        WHERE user_id = (SELECT id 
                                         FROM users 
                                         WHERE telegram_id =?) 
                        AND name =?
                            ''', (telegram_id, category))
        res = cur.rowcount

        return res

def delete_all_expenses(telegram_id):
    with _get_cursor() as cur:
        cur.execute('''
                        DELETE FROM expenses 
                        WHERE user_id = (SELECT id 
                                         FROM users 
                                         WHERE telegram_id =?)
        ''',(telegram_id,))
        res = cur.rowcount

        return res