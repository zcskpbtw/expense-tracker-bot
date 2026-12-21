import math
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from bot.utils.validators import format_amount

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
        telegram_id INTEGER UNIQUE NOT NULL,
        balance REAL DEFAULT NULL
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
    # 0. Учёт баланса: у старых баз колонки balance ещё нет. NULL означает,
    # что учёт выключен; числовое значение (включая 0 и отрицательное) —
    # активный баланс. ALTER TABLE безопасно сохраняет все существующие данные.
    cur.execute('PRAGMA table_info(users)')
    user_columns = {row[1] for row in cur.fetchall()}
    if 'balance' not in user_columns:
        cur.execute('ALTER TABLE users ADD COLUMN balance REAL DEFAULT NULL')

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


## balance
def _normalize_balance_amount(
    value: float | int,
    *,
    allow_zero: bool,
    error_message: str,
) -> float:
    """Проверяет денежное значение для операций с балансом."""
    if isinstance(value, bool):
        raise ValueError(error_message)
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(error_message) from None
    if not math.isfinite(number):
        raise ValueError(error_message)
    if number < 0 or (number == 0 and not allow_zero):
        raise ValueError(error_message)
    return number


def get_user_balance(telegram_id: int) -> float | None:
    """
    Возвращает текущий баланс пользователя.

    None означает, что учёт баланса не настроен (или пользователя ещё нет).
    Число 0.0 и отрицательные значения — это активный баланс.
    """
    with _get_cursor() as cur:
        cur.execute('SELECT balance FROM users WHERE telegram_id = ?', (telegram_id,))
        row = cur.fetchone()
        if row is None or row[0] is None:
            return None
        return float(row[0])


def set_user_balance(telegram_id: int, amount: float | int) -> float:
    """
    Устанавливает точный баланс пользователя (0 или положительное число).

    Значение округляется до двух знаков после запятой. Возвращает новый баланс.
    """
    value = _normalize_balance_amount(
        amount,
        allow_zero=True,
        error_message='Баланс должен быть неотрицательным числом.',
    )
    with _get_cursor() as cur:
        user_id_db = _get_or_create_user(cur, telegram_id)
        cur.execute('''
                        UPDATE users
                        SET balance = ROUND(?, 2)
                        WHERE id = ?
                        RETURNING balance
        ''', (value, user_id_db))
        row = cur.fetchone()
        if row is None or row[0] is None:
            raise ValueError('Не удалось установить баланс пользователя.')
        new_balance = float(row[0])
        if not math.isfinite(new_balance):
            raise ValueError('Итоговый баланс вне допустимого диапазона.')
        return new_balance


def top_up_user_balance(telegram_id: int, delta: float | int) -> float:
    """
    Пополняет баланс на положительную сумму delta.

    Если баланс ещё не был задан (NULL), он инициализируется значением delta.
    Возвращает новый баланс.
    """
    value = _normalize_balance_amount(
        delta,
        allow_zero=False,
        error_message='Сумма пополнения должна быть больше 0.',
    )
    with _get_cursor() as cur:
        user_id_db = _get_or_create_user(cur, telegram_id)
        cur.execute('''
                        UPDATE users
                        SET balance = ROUND(COALESCE(balance, 0) + ?, 2)
                        WHERE id = ?
                        RETURNING balance
        ''', (value, user_id_db))
        row = cur.fetchone()
        if row is None or row[0] is None:
            raise ValueError('Не удалось пополнить баланс пользователя.')
        new_balance = float(row[0])
        if not math.isfinite(new_balance):
            raise ValueError('Итоговый баланс вне допустимого диапазона.')
        return new_balance


def reset_user_balance(telegram_id: int) -> bool:
    """
    Отключает учёт баланса, сбрасывая его в NULL.

    Возвращает True, если баланс был установлен и сброшен, иначе False.
    """
    with _get_cursor() as cur:
        cur.execute('''
                        UPDATE users
                        SET balance = NULL
                        WHERE telegram_id = ? AND balance IS NOT NULL
        ''', (telegram_id,))
        return cur.rowcount > 0


## add
def add_expense(telegram_id, date, category_name, amount) -> dict:
    """
    Сохраняет трату, проверяет месячные лимиты и списывает сумму с баланса.

    Всё выполняется в одной транзакции. Трата сохраняется всегда, даже если
    лимит превышен или баланс ушёл в минус. Если у пользователя включён баланс
    (balance IS NOT NULL), его значение уменьшается на сумму траты.

    Возвращает словарь:
        {'warnings': список предупреждений о лимитах,
         'new_balance': новый баланс (float) или None, если учёт выключен}.
    """
    warnings: list[str] = []
    new_balance: float | None = None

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

        # Общий месячный лимит пользователя (может отсутствовать).
        cur.execute('''
                        SELECT limit_global
                        FROM users_limits
                        WHERE user_id = ?
        ''', (user_id_db,))
        limit_row = cur.fetchone()
        global_limit = limit_row[0] if limit_row is not None else None

        # Лимит выбранной категории (может отсутствовать).
        cur.execute('''
                        SELECT limit_category
                        FROM users_limits_categories
                        WHERE user_id = ? AND category_id = ?
        ''', (user_id_db, category_id_db))
        limit_row = cur.fetchone()
        category_limit = limit_row[0] if limit_row is not None else None

        if category_limit is not None:
            cur.execute('''
                            SELECT COALESCE(SUM(e.amount), 0)
                            FROM expenses e
                            WHERE e.user_id = ?
                              AND e.category_id = ?
                              AND strftime('%Y-%m', e.date) = strftime('%Y-%m', ?)
            ''', (user_id_db, category_id_db, date))
            category_spent = cur.fetchone()[0]
            warning = _category_limit_warning(category_name, category_spent, category_limit)
            if warning:
                warnings.append(warning)

        if global_limit is not None:
            cur.execute('''
                            SELECT COALESCE(SUM(e.amount), 0)
                            FROM expenses e
                            WHERE e.user_id = ?
                              AND strftime('%Y-%m', e.date) = strftime('%Y-%m', ?)
            ''', (user_id_db, date))
            global_spent = cur.fetchone()[0]
            warning = _global_limit_warning(global_spent, global_limit)
            if warning:
                warnings.append(warning)

        # Баланс списывается в той же транзакции. NULL — учёт выключен,
        # поэтому UPDATE просто не трогает строку и RETURNING ничего не вернёт.
        cur.execute('''
                        UPDATE users
                        SET balance = ROUND(balance - ?, 2)
                        WHERE id = ? AND balance IS NOT NULL
                        RETURNING balance
        ''', (amount, user_id_db))
        balance_row = cur.fetchone()
        if balance_row is not None and balance_row[0] is not None:
            new_balance = float(balance_row[0])

    return {'warnings': warnings, 'new_balance': new_balance}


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


## limits
def set_global_limit(telegram_id: int, amount: float | int) -> None:
    """Устанавливает или обновляет общий месячный лимит пользователя."""
    with _get_cursor() as cur:
        user_id_db = _get_or_create_user(cur, telegram_id)
        cur.execute('''
                        INSERT INTO users_limits (user_id, limit_global)
                        VALUES (?, ?)
                        ON CONFLICT(user_id) DO UPDATE SET limit_global = excluded.limit_global
        ''', (user_id_db, amount))


def increase_global_limit(telegram_id: int, delta: float | int) -> float | None:
    """
    Увеличивает существующий общий лимит на delta.

    Возвращает новое значение лимита или None, если лимит не был установлен.
    """
    with _get_cursor() as cur:
        cur.execute('''
                        SELECT ul.id, ul.limit_global
                        FROM users_limits ul
                        JOIN users u ON u.id = ul.user_id
                        WHERE u.telegram_id = ?
        ''', (telegram_id,))
        row = cur.fetchone()

        if row is None or row[1] is None:
            return None

        new_limit = row[1] + delta
        cur.execute('''
                        UPDATE users_limits
                        SET limit_global = ?
                        WHERE id = ?
        ''', (new_limit, row[0]))
        return new_limit


def delete_global_limit(telegram_id: int) -> bool:
    """Удаляет общий лимит пользователя. Возвращает True, если запись была."""
    with _get_cursor() as cur:
        cur.execute('''
                        DELETE FROM users_limits
                        WHERE user_id = (SELECT id FROM users WHERE telegram_id = ?)
        ''', (telegram_id,))
        return cur.rowcount > 0


def set_category_limit(telegram_id: int, category_name: str, amount: float | int) -> bool:
    """
    Устанавливает или обновляет месячный лимит для категории пользователя.

    Возвращает True при успехе и False, если категория не найдена.
    """
    with _get_cursor() as cur:
        user_id_db = _get_or_create_user(cur, telegram_id)
        cur.execute('''
                        SELECT id
                        FROM categories
                        WHERE user_id = ? AND name = ?
        ''', (user_id_db, category_name))
        category_row = cur.fetchone()

        if category_row is None:
            return False

        cur.execute('''
                        INSERT INTO users_limits_categories (user_id, category_id, limit_category)
                        VALUES (?, ?, ?)
                        ON CONFLICT(user_id, category_id) DO UPDATE SET limit_category = excluded.limit_category
        ''', (user_id_db, category_row[0], amount))
        return True


def increase_category_limit(
    telegram_id: int,
    category_name: str,
    delta: float | int,
) -> float | None:
    """
    Увеличивает лимит выбранной категории на delta.

    Возвращает новое значение лимита или None, если лимит на категорию не был задан.
    """
    with _get_cursor() as cur:
        cur.execute('''
                        SELECT ulc.id, ulc.limit_category
                        FROM users_limits_categories ulc
                        JOIN users u ON u.id = ulc.user_id
                        JOIN categories c ON c.id = ulc.category_id AND c.user_id = ulc.user_id
                        WHERE u.telegram_id = ? AND c.name = ?
        ''', (telegram_id, category_name))
        row = cur.fetchone()

        if row is None or row[1] is None:
            return None

        new_limit = row[1] + delta
        cur.execute('''
                        UPDATE users_limits_categories
                        SET limit_category = ?
                        WHERE id = ?
        ''', (new_limit, row[0]))
        return new_limit


def delete_category_limit(telegram_id: int, category_name: str) -> bool:
    """Удаляет лимит конкретной категории. Возвращает True, если запись была."""
    with _get_cursor() as cur:
        cur.execute('''
                        DELETE FROM users_limits_categories
                        WHERE user_id = (SELECT id FROM users WHERE telegram_id = ?)
                          AND category_id = (
                              SELECT c.id
                              FROM categories c
                              JOIN users u ON u.id = c.user_id
                              WHERE u.telegram_id = ? AND c.name = ?
                          )
        ''', (telegram_id, telegram_id, category_name))
        return cur.rowcount > 0


def get_limits_status(telegram_id: int) -> dict:
    """
    Возвращает статус месячных лимитов и расходов за текущий календарный месяц.

    В одном подключении к БД собирает общий лимит, общую сумму трат и список
    активных лимитов по категориям с суммой трат по каждой из них.
    """
    with _get_cursor() as cur:
        cur.execute('SELECT id FROM users WHERE telegram_id = ?', (telegram_id,))
        user_row = cur.fetchone()

        if user_row is None:
            return {
                'global_limit': None,
                'global_spent': 0,
                'category_limits': [],
            }

        user_id_db = user_row[0]

        cur.execute('''
                        SELECT limit_global
                        FROM users_limits
                        WHERE user_id = ?
        ''', (user_id_db,))
        limit_row = cur.fetchone()
        global_limit = limit_row[0] if limit_row is not None else None

        cur.execute('''
                        SELECT COALESCE(SUM(e.amount), 0)
                        FROM expenses e
                        WHERE e.user_id = ?
                          AND strftime('%Y-%m', e.date) = strftime('%Y-%m', 'now', 'localtime')
                          AND e.date <= DATE('now', 'localtime')
        ''', (user_id_db,))
        global_spent = cur.fetchone()[0]

        cur.execute('''
                        SELECT c.name,
                               ulc.limit_category,
                               COALESCE(SUM(e.amount), 0) AS spent
                        FROM users_limits_categories ulc
                        JOIN categories c
                          ON c.id = ulc.category_id AND c.user_id = ulc.user_id
                        LEFT JOIN expenses e
                          ON e.user_id = ulc.user_id
                         AND e.category_id = ulc.category_id
                         AND strftime('%Y-%m', e.date) = strftime('%Y-%m', 'now', 'localtime')
                         AND e.date <= DATE('now', 'localtime')
                        WHERE ulc.user_id = ?
                          AND ulc.limit_category IS NOT NULL
                        GROUP BY ulc.id, c.name, ulc.limit_category
                        ORDER BY c.name ASC
        ''', (user_id_db,))
        category_limits = [
            {
                'category': category_name,
                'limit': limit_category,
                'spent': spent or 0,
            }
            for category_name, limit_category, spent in cur.fetchall()
        ]

        return {
            'global_limit': global_limit,
            'global_spent': global_spent,
            'category_limits': category_limits,
        }


def _category_limit_warning(
    category_name: str,
    spent: float | int,
    limit: float | int,
) -> str | None:
    """Формирует предупреждение по лимиту категории или возвращает None."""
    if spent > limit:
        percent_text = f' ({spent / limit * 100:.1f}%)' if limit > 0 else ''
        return (
            f'⚠️ Превышен лимит категории «{category_name}»: потрачено '
            f'{format_amount(spent)} из {format_amount(limit)} руб.{percent_text}. '
            f'Перерасход: {format_amount(spent - limit)} руб.'
        )

    if limit > 0 and spent >= limit * 0.8:
        return (
            f'⚠️ Приближение к лимиту категории «{category_name}»: потрачено '
            f'{format_amount(spent)} из {format_amount(limit)} руб. '
            f'({spent / limit * 100:.1f}%). Осталось: {format_amount(limit - spent)} руб.'
        )

    return None


def _global_limit_warning(
    spent: float | int,
    limit: float | int,
) -> str | None:
    """Формирует предупреждение по общему месячному лимиту или возвращает None."""
    if spent > limit:
        percent_text = f' ({spent / limit * 100:.1f}%)' if limit > 0 else ''
        return (
            f'⚠️ Превышен общий месячный лимит: потрачено '
            f'{format_amount(spent)} из {format_amount(limit)} руб.{percent_text}. '
            f'Перерасход: {format_amount(spent - limit)} руб.'
        )

    if limit > 0 and spent >= limit * 0.8:
        return (
            f'⚠️ Приближение к общему месячному лимиту: потрачено '
            f'{format_amount(spent)} из {format_amount(limit)} руб. '
            f'({spent / limit * 100:.1f}%). Осталось: {format_amount(limit - spent)} руб.'
        )

    return None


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
def delete_id_expense(telegram_id: int, expense_id: int) -> tuple[bool, float | None]:
    """
    Удаляет трату пользователя по ID и возвращает её сумму на баланс.

    DELETE ... RETURNING amount выполняется в той же транзакции, что и возврат
    средств: повторный клик по той же кнопке уже не найдёт строку и не вернёт
    деньги второй раз.

    Возвращает (удалена ли трата, новый баланс или None):
    - (False, None) — запись не найдена (или принадлежит другому пользователю);
    - (True, None) — трата удалена, но учёт баланса выключен;
    - (True, float) — трата удалена, сумма возвращена на баланс.
    """
    with _get_cursor() as cur:
        cur.execute('SELECT id, balance FROM users WHERE telegram_id = ?', (telegram_id,))
        user_row = cur.fetchone()
        if user_row is None:
            return False, None
        user_id_db, current_balance = user_row

        cur.execute('''
                        DELETE FROM expenses
                        WHERE id = ? AND user_id = ?
                        RETURNING amount
        ''', (expense_id, user_id_db))
        row = cur.fetchone()
        if row is None:
            return False, None

        deleted_amount = row[0] if row[0] is not None else 0

        if current_balance is None:
            return True, None

        cur.execute('''
                        UPDATE users
                        SET balance = ROUND(balance + ?, 2)
                        WHERE id = ?
                        RETURNING balance
        ''', (deleted_amount, user_id_db))
        balance_row = cur.fetchone()
        if balance_row is None or balance_row[0] is None:
            return True, None
        return True, float(balance_row[0])

def delete_category_expenses(telegram_id, category):
    """Удаляет категорию пользователя вместе с её тратами (баланс не меняется)."""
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
    """Удаляет все траты пользователя (баланс при этом не пересчитывается)."""
    with _get_cursor() as cur:
        cur.execute('''
                        DELETE FROM expenses 
                        WHERE user_id = (SELECT id 
                                         FROM users 
                                         WHERE telegram_id =?)
        ''',(telegram_id,))
        res = cur.rowcount

        return res
