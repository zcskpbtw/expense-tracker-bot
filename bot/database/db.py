import math
import os
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite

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
# Единая точка подключения: DB_PATH учитывает переопределение через окружение.
DB_PATH = DB_NAME

# Лимит активных категорий на пользователя: правило одно для БД и клавиатуры.
MAX_CATEGORIES = 9

# Сколько ждать освобождения блокировки, прежде чем отдать «database is locked».
BUSY_TIMEOUT_MS = 30000


@asynccontextmanager
async def _get_cursor():
    """
    Открывает асинхронное соединение, коммитит при успехе и откатывает при ошибке.

    timeout и busy_timeout обязательны: без них параллельная запись сразу падает
    с «database is locked» вместо короткого ожидания.
    """
    DB_DIR.mkdir(parents=True, exist_ok=True)
    async with aiosqlite.connect(DB_PATH, timeout=30.0) as conn:
        await conn.execute('PRAGMA foreign_keys = ON')
        await conn.execute(f'PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}')

        try:
            await conn.execute('BEGIN IMMEDIATE')
            async with conn.cursor() as cur:
                yield cur
            await conn.commit()
        except Exception:
            await conn.rollback()
            raise


async def _get_or_create_user(cur, telegram_id):
    """
    Возвращает внутренний id пользователя, создавая запись при первом визите.

    Вставка идёт через ON CONFLICT DO NOTHING: два одновременных апдейта от
    нового пользователя не должны ломать UNIQUE(telegram_id) исключением.
    """
    await cur.execute('''
                        INSERT INTO users (telegram_id)
                        VALUES (?)
                        ON CONFLICT (telegram_id) DO NOTHING
            ''', (telegram_id,))

    cursor = await cur.execute('''
                        SELECT id
                        FROM users
                        WHERE telegram_id = ?
            ''', (telegram_id,))

    row = await cursor.fetchone()
    return row[0]


## add .bd
async def init_db():
    async with _get_cursor() as cur:
        await cur.execute('''
        CREATE TABLE IF NOT EXISTS users 
        (
        id INTEGER PRIMARY KEY AUTOINCREMENT, 
        telegram_id INTEGER UNIQUE NOT NULL,
        balance REAL DEFAULT NULL
           );''')

        await cur.execute('''
        CREATE TABLE IF NOT EXISTS categories 
        (
        id INTEGER PRIMARY KEY AUTOINCREMENT, 
        user_id INTEGER NOT NULL, 
        name TEXT NOT NULL, 
        is_archived INTEGER NOT NULL DEFAULT 0,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE 
           );''')

        await cur.execute('''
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

        await cur.execute('''
        CREATE TABLE IF NOT EXISTS users_limits 
        (
        id INTEGER PRIMARY KEY AUTOINCREMENT, 
        user_id INTEGER UNIQUE NOT NULL, 
        limit_global INT, 
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE 
               );''')

        await cur.execute('''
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

        await _migrate_schema(cur)


async def _migrate_schema(cur) -> None:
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
    cursor = await cur.execute('PRAGMA table_info(users)')
    user_columns = {row[1] for row in await cursor.fetchall()}
    if 'balance' not in user_columns:
        await cur.execute('ALTER TABLE users ADD COLUMN balance REAL DEFAULT NULL')

    # 0.1. Мягкое архивирование категорий: у старых баз колонки is_archived
    # ещё нет. Все существующие категории после миграции остаются активными.
    cursor = await cur.execute('PRAGMA table_info(categories)')
    category_columns = {row[1] for row in await cursor.fetchall()}
    if 'is_archived' not in category_columns:
        await cur.execute(
            'ALTER TABLE categories '
            'ADD COLUMN is_archived INTEGER NOT NULL DEFAULT 0'
        )

    # 1. Схлопываем дубликаты: траты перевешиваем на самую раннюю категорию.
    await cur.execute('''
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
    await cur.execute('''
        DELETE FROM categories
        WHERE id NOT IN (SELECT MIN(id) FROM categories GROUP BY user_id, name)
    ''')

    # 2. Теперь уникальность можно зафиксировать на уровне схемы.
    await cur.execute('''
        CREATE UNIQUE INDEX IF NOT EXISTS idx_categories_user_name
        ON categories (user_id, name)
    ''')

    # 3. Индексы под фактические запросы: выборки по пользователю и дате.
    await cur.execute('CREATE INDEX IF NOT EXISTS idx_expenses_user ON expenses (user_id)')
    await cur.execute('CREATE INDEX IF NOT EXISTS idx_expenses_category ON expenses (category_id)')
    await cur.execute('CREATE INDEX IF NOT EXISTS idx_expenses_user_date ON expenses (user_id, date)')
    await cur.execute('''
        CREATE INDEX IF NOT EXISTS idx_categories_user_archived
        ON categories (user_id, is_archived)
    ''')


## balance
async def _normalize_balance_amount(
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


async def get_user_balance(telegram_id: int) -> float | None:
    """
    Возвращает текущий баланс пользователя.

    None означает, что учёт баланса не настроен (или пользователя ещё нет).
    Число 0.0 и отрицательные значения — это активный баланс.
    """
    async with _get_cursor() as cur:
        cursor = await cur.execute('SELECT balance FROM users WHERE telegram_id = ?', (telegram_id,))
        row = await cursor.fetchone()
        if row is None or row[0] is None:
            return None
        return float(row[0])


async def set_user_balance(telegram_id: int, amount: float | int) -> float:
    """
    Устанавливает точный баланс пользователя (0 или положительное число).

    Значение округляется до двух знаков после запятой. Возвращает новый баланс.
    """
    value = await _normalize_balance_amount(
        amount,
        allow_zero=True,
        error_message='Баланс должен быть неотрицательным числом.',
    )
    async with _get_cursor() as cur:
        user_id_db = await _get_or_create_user(cur, telegram_id)
        cursor = await cur.execute('''
                        UPDATE users
                        SET balance = ROUND(?, 2)
                        WHERE id = ?
                        RETURNING balance
        ''', (value, user_id_db))
        row = await cursor.fetchone()
        if row is None or row[0] is None:
            raise ValueError('Не удалось установить баланс пользователя.')
        new_balance = float(row[0])
        if not math.isfinite(new_balance):
            raise ValueError('Итоговый баланс вне допустимого диапазона.')
        return new_balance


async def top_up_user_balance(telegram_id: int, delta: float | int) -> float:
    """
    Пополняет баланс на положительную сумму delta.

    Если баланс ещё не был задан (NULL), он инициализируется значением delta.
    Возвращает новый баланс.
    """
    value = await _normalize_balance_amount(
        delta,
        allow_zero=False,
        error_message='Сумма пополнения должна быть больше 0.',
    )
    async with _get_cursor() as cur:
        user_id_db = await _get_or_create_user(cur, telegram_id)
        cursor = await cur.execute('''
                        UPDATE users
                        SET balance = ROUND(COALESCE(balance, 0) + ?, 2)
                        WHERE id = ?
                        RETURNING balance
        ''', (value, user_id_db))
        row = await cursor.fetchone()
        if row is None or row[0] is None:
            raise ValueError('Не удалось пополнить баланс пользователя.')
        new_balance = float(row[0])
        if not math.isfinite(new_balance):
            raise ValueError('Итоговый баланс вне допустимого диапазона.')
        return new_balance


async def reset_user_balance(telegram_id: int) -> bool:
    """
    Отключает учёт баланса, сбрасывая его в NULL.

    Возвращает True, если баланс был установлен и сброшен, иначе False.
    """
    async with _get_cursor() as cur:
        cursor = await cur.execute('''
                        UPDATE users
                        SET balance = NULL
                        WHERE telegram_id = ? AND balance IS NOT NULL
        ''', (telegram_id,))
        return cursor.rowcount > 0


## add
async def add_expense(telegram_id, date, category_name, amount) -> dict:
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

    async with _get_cursor() as cur:
        user_id_db = await _get_or_create_user(cur, telegram_id)
        category_id_db = await _get_or_create_category(cur, user_id_db, category_name)

        await cur.execute('''
                        INSERT INTO expenses (user_id,
                                              category_id,
                                              date,
                                              amount)
                        VALUES (?,?,?,?)
        ''', (user_id_db, category_id_db, date, amount))

        # Общий месячный лимит пользователя (может отсутствовать).
        cursor = await cur.execute('''
                        SELECT limit_global
                        FROM users_limits
                        WHERE user_id = ?
        ''', (user_id_db,))
        limit_row = await cursor.fetchone()
        global_limit = limit_row[0] if limit_row is not None else None

        # Лимит выбранной категории (может отсутствовать).
        cursor = await cur.execute('''
                        SELECT limit_category
                        FROM users_limits_categories
                        WHERE user_id = ? AND category_id = ?
        ''', (user_id_db, category_id_db))
        limit_row = await cursor.fetchone()
        category_limit = limit_row[0] if limit_row is not None else None

        if category_limit is not None:
            cursor = await cur.execute('''
                            SELECT COALESCE(SUM(e.amount), 0)
                            FROM expenses e
                            WHERE e.user_id = ?
                              AND e.category_id = ?
                              AND strftime('%Y-%m', e.date) = strftime('%Y-%m', ?)
            ''', (user_id_db, category_id_db, date))
            category_spent = (await cursor.fetchone())[0]
            warning = await _category_limit_warning(category_name, category_spent, category_limit)
            if warning:
                warnings.append(warning)

        if global_limit is not None:
            cursor = await cur.execute('''
                            SELECT COALESCE(SUM(e.amount), 0)
                            FROM expenses e
                            WHERE e.user_id = ?
                              AND strftime('%Y-%m', e.date) = strftime('%Y-%m', ?)
            ''', (user_id_db, date))
            global_spent = (await cursor.fetchone())[0]
            warning = await _global_limit_warning(global_spent, global_limit)
            if warning:
                warnings.append(warning)

        # Баланс списывается в той же транзакции. NULL — учёт выключен,
        # поэтому UPDATE просто не трогает строку и RETURNING ничего не вернёт.
        cursor = await cur.execute('''
                        UPDATE users
                        SET balance = ROUND(balance - ?, 2)
                        WHERE id = ? AND balance IS NOT NULL
                        RETURNING balance
        ''', (amount, user_id_db))
        balance_row = await cursor.fetchone()
        if balance_row is not None and balance_row[0] is not None:
            new_balance = float(balance_row[0])

    return {'warnings': warnings, 'new_balance': new_balance}


async def _get_or_create_category(cur, user_id_db, name):
    """
    Возвращает id категории, создавая её при отсутствии.

    Вставка через ON CONFLICT защищена уникальным индексом (user_id, name):
    два параллельных апдейта не наплодят дубликатов, а один просто получит
    существующую строку.
    """
    await cur.execute('''
                    INSERT INTO categories (user_id, name) 
                    VALUES (?,?) 
                    ON CONFLICT (user_id, name) DO NOTHING
        ''', (user_id_db, name))

    cursor = await cur.execute('''
                    SELECT id 
                    FROM categories 
                    WHERE user_id = ? 
                    AND name = ?
        ''', (user_id_db, name))

    row = await cursor.fetchone()
    return row[0]


async def add_user_category(telegram_id, name):
    """
    Добавляет категорию пользователю или восстанавливает её из архива.

    Проверки и вставка идут атомарно внутри одной транзакции: раньше между
    SELECT COUNT и INSERT другой апдейт мог занять последний слот или создать
    ту же категорию, и в базу попадали дубликаты сверх лимита.

    Лимит MAX_CATEGORIES считается только по активным категориям
    (is_archived = 0). Если среди архивных уже есть категория с таким же
    названием (без учёта регистра), дубликат не создаётся: категория
    восстанавливается, а все её прежние траты остаются привязанными к ней.

    Возвращает 'ok' | 'exists' | 'limit' | 'restored'.
    """
    async with _get_cursor() as cur:
        name = name.strip().capitalize()
        lookup_name = name.lower()

        user_id_db = await _get_or_create_user(cur, telegram_id)

        # Транзакцию уже открыл _get_cursor() через BEGIN IMMEDIATE: блокировка
        # записи взята до первого запроса, поэтому подсчёт лимита, поиск
        # архивной категории и вставку не может перемешать вторая транзакция.
        cursor = await cur.execute('''
                        SELECT id, name, is_archived
                        FROM categories
                        WHERE user_id = ?
                        ORDER BY id ASC
        ''', (user_id_db,))
        category_rows = await cursor.fetchall()

        # Активная категория с тем же названием (без учёта регистра) —
        # это дубликат, как и раньше.
        active_match = next(
            (
                row
                for row in category_rows
                if not row[2] and row[1].lower() == lookup_name
            ),
            None,
        )
        if active_match is not None:
            return 'exists'

        cursor = await cur.execute('''
                        SELECT COUNT(*)
                        FROM categories
                        WHERE user_id = ? AND is_archived = 0
        ''', (user_id_db,))
        count_row = await cursor.fetchone()
        if count_row[0] >= MAX_CATEGORIES:
            return 'limit'

        # Архивная категория с тем же названием: не плодим дубликат,
        # а возвращаем её в активные. Траты и история остаются на месте.
        archived_match = next(
            (
                row
                for row in category_rows
                if row[2] and row[1].lower() == lookup_name
            ),
            None,
        )
        if archived_match is not None:
            await cur.execute('''
                            UPDATE categories
                            SET is_archived = 0
                            WHERE id = ?
            ''', (archived_match[0],))
            return 'restored'

        cursor = await cur.execute('''
                        INSERT INTO categories (user_id, name) 
                        VALUES (?,?) 
                        ON CONFLICT (user_id, name) DO NOTHING
        ''', (user_id_db, name))

        # rowcount == 0 значит, что строка уже была (сработал UNIQUE-индекс).
        return 'ok' if cursor.rowcount else 'exists'


## for keyboard
async def get_user_categories(telegram_id):
    """Возвращает названия только активных категорий пользователя."""
    async with _get_cursor() as cur:
        cursor = await cur.execute('''
                        SELECT c.name
                        FROM categories c
                        JOIN users u ON u.id = c.user_id
                        WHERE u.telegram_id = ? AND c.is_archived = 0
                        ORDER BY c.id ASC
        ''', (telegram_id,))

        rows = await cursor.fetchall()
        row = [row[0] for row in rows]

        return row


async def get_user_categories_with_ids(telegram_id: int) -> list[tuple[int, str]]:
    """Возвращает пары (id, название) только активных категорий пользователя."""
    async with _get_cursor() as cur:
        cursor = await cur.execute('''
                        SELECT c.id, c.name
                        FROM categories c
                        JOIN users u ON u.id = c.user_id
                        WHERE u.telegram_id = ? AND c.is_archived = 0
                        ORDER BY c.id ASC
        ''', (telegram_id,))

        rows = await cursor.fetchall()
        return [(row[0], row[1]) for row in rows]


## default categories
async def set_default_categories(telegram_id):
    async with _get_cursor() as cur:
        user_id_db = await _get_or_create_user(cur, telegram_id)

        cursor = await cur.execute('''
                        SELECT COUNT(*) 
                        FROM categories 
                        WHERE user_id = ?
        ''', (user_id_db,))

        category_row = await cursor.fetchone()
        if category_row[0] == 0:

            data = ['Продукты', 'Транспорт', 'Развлечения', 'Кафе', 'Дом']
            rows = [(user_id_db, name) for name in data]
            await cur.executemany('''
                            INSERT INTO categories (user_id, name) 
                            VALUES (?,?)
            ''', rows)


## limits
async def set_global_limit(telegram_id: int, amount: float | int) -> None:
    """Устанавливает или обновляет общий месячный лимит пользователя."""
    async with _get_cursor() as cur:
        user_id_db = await _get_or_create_user(cur, telegram_id)
        await cur.execute('''
                        INSERT INTO users_limits (user_id, limit_global)
                        VALUES (?, ?)
                        ON CONFLICT(user_id) DO UPDATE SET limit_global = excluded.limit_global
        ''', (user_id_db, amount))


async def increase_global_limit(telegram_id: int, delta: float | int) -> float | None:
    """
    Увеличивает существующий общий лимит на delta.

    Возвращает новое значение лимита или None, если лимит не был установлен.
    """
    async with _get_cursor() as cur:
        cursor = await cur.execute('''
                        SELECT ul.id, ul.limit_global
                        FROM users_limits ul
                        JOIN users u ON u.id = ul.user_id
                        WHERE u.telegram_id = ?
        ''', (telegram_id,))
        row = await cursor.fetchone()

        if row is None or row[1] is None:
            return None

        new_limit = row[1] + delta
        await cur.execute('''
                        UPDATE users_limits
                        SET limit_global = ?
                        WHERE id = ?
        ''', (new_limit, row[0]))
        return new_limit


async def delete_global_limit(telegram_id: int) -> bool:
    """Удаляет общий лимит пользователя. Возвращает True, если запись была."""
    async with _get_cursor() as cur:
        cursor = await cur.execute('''
                        DELETE FROM users_limits
                        WHERE user_id = (SELECT id FROM users WHERE telegram_id = ?)
        ''', (telegram_id,))
        return cursor.rowcount > 0


async def set_category_limit(telegram_id: int, category_name: str, amount: float | int) -> bool:
    """
    Устанавливает или обновляет месячный лимит для категории пользователя.

    Возвращает True при успехе и False, если категория не найдена.
    """
    async with _get_cursor() as cur:
        user_id_db = await _get_or_create_user(cur, telegram_id)
        cursor = await cur.execute('''
                        SELECT id
                        FROM categories
                        WHERE user_id = ? AND name = ?
        ''', (user_id_db, category_name))
        category_row = await cursor.fetchone()

        if category_row is None:
            return False

        await cur.execute('''
                        INSERT INTO users_limits_categories (user_id, category_id, limit_category)
                        VALUES (?, ?, ?)
                        ON CONFLICT(user_id, category_id) DO UPDATE SET limit_category = excluded.limit_category
        ''', (user_id_db, category_row[0], amount))
        return True


async def increase_category_limit(
    telegram_id: int,
    category_name: str,
    delta: float | int,
) -> float | None:
    """
    Увеличивает лимит выбранной категории на delta.

    Возвращает новое значение лимита или None, если лимит на категорию не был задан.
    """
    async with _get_cursor() as cur:
        cursor = await cur.execute('''
                        SELECT ulc.id, ulc.limit_category
                        FROM users_limits_categories ulc
                        JOIN users u ON u.id = ulc.user_id
                        JOIN categories c ON c.id = ulc.category_id AND c.user_id = ulc.user_id
                        WHERE u.telegram_id = ? AND c.name = ?
        ''', (telegram_id, category_name))
        row = await cursor.fetchone()

        if row is None or row[1] is None:
            return None

        new_limit = row[1] + delta
        await cur.execute('''
                        UPDATE users_limits_categories
                        SET limit_category = ?
                        WHERE id = ?
        ''', (new_limit, row[0]))
        return new_limit


async def delete_category_limit(telegram_id: int, category_name: str) -> bool:
    """Удаляет лимит конкретной категории. Возвращает True, если запись была."""
    async with _get_cursor() as cur:
        cursor = await cur.execute('''
                        DELETE FROM users_limits_categories
                        WHERE user_id = (SELECT id FROM users WHERE telegram_id = ?)
                          AND category_id = (
                              SELECT c.id
                              FROM categories c
                              JOIN users u ON u.id = c.user_id
                              WHERE u.telegram_id = ? AND c.name = ?
                          )
        ''', (telegram_id, telegram_id, category_name))
        return cursor.rowcount > 0


async def archive_user_category(telegram_id: int, category_name: str) -> bool:
    """
    Мягко архивирует активную категорию пользователя.

    Категория и все её траты остаются в базе, поэтому история, статистика и
    графики продолжают их учитывать. Месячный лимит архивной категории
    удаляется, чтобы не отображаться среди активных лимитов. Восстановить
    категорию можно, снова добавив категорию с тем же названием.

    Возвращает True, если активная категория была найдена и архивирована,
    иначе False.
    """
    async with _get_cursor() as cur:
        cursor = await cur.execute('''
                        SELECT c.id
                        FROM categories c
                        JOIN users u ON u.id = c.user_id
                        WHERE u.telegram_id = ?
                          AND c.name = ?
                          AND c.is_archived = 0
        ''', (telegram_id, category_name))
        category_row = await cursor.fetchone()
        if category_row is None:
            return False

        category_id = category_row[0]
        await cur.execute('''
                        UPDATE categories
                        SET is_archived = 1
                        WHERE user_id = (SELECT id FROM users WHERE telegram_id = ?)
                          AND name = ?
                          AND is_archived = 0
        ''', (telegram_id, category_name))

        # Архивная категория не должна висеть в активных лимитах.
        await cur.execute('''
                        DELETE FROM users_limits_categories
                        WHERE user_id = (SELECT id FROM users WHERE telegram_id = ?)
                          AND category_id = ?
        ''', (telegram_id, category_id))
        return True


async def get_category_expenses_count(telegram_id: int, category_name: str) -> int:
    """
    Возвращает количество трат, привязанных к категории пользователя.

    Учитываются и активные, и архивные категории: предупреждение перед
    безвозвратным удалением должно показывать реальное число записей.
    """
    async with _get_cursor() as cur:
        cursor = await cur.execute('''
                        SELECT COUNT(e.id)
                        FROM expenses e
                        JOIN categories c
                          ON c.id = e.category_id AND c.user_id = e.user_id
                        JOIN users u ON u.id = c.user_id
                        WHERE u.telegram_id = ? AND c.name = ?
        ''', (telegram_id, category_name))
        row = await cursor.fetchone()
        return int(row[0]) if row is not None and row[0] is not None else 0


async def get_limits_status(telegram_id: int) -> dict:
    """
    Возвращает статус месячных лимитов и расходов за текущий календарный месяц.

    В одном подключении к БД собирает общий лимит, общую сумму трат и список
    активных лимитов по категориям с суммой трат по каждой из них.
    """
    async with _get_cursor() as cur:
        cursor = await cur.execute('SELECT id FROM users WHERE telegram_id = ?', (telegram_id,))
        user_row = await cursor.fetchone()

        if user_row is None:
            return {
                'global_limit': None,
                'global_spent': 0,
                'category_limits': [],
            }

        user_id_db = user_row[0]

        cursor = await cur.execute('''
                        SELECT limit_global
                        FROM users_limits
                        WHERE user_id = ?
        ''', (user_id_db,))
        limit_row = await cursor.fetchone()
        global_limit = limit_row[0] if limit_row is not None else None

        cursor = await cur.execute('''
                        SELECT COALESCE(SUM(e.amount), 0)
                        FROM expenses e
                        WHERE e.user_id = ?
                          AND strftime('%Y-%m', e.date) = strftime('%Y-%m', 'now', 'localtime')
                          AND e.date <= DATE('now', 'localtime')
        ''', (user_id_db,))
        global_spent = (await cursor.fetchone())[0]

        cursor = await cur.execute('''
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
            for category_name, limit_category, spent in await cursor.fetchall()
        ]

        return {
            'global_limit': global_limit,
            'global_spent': global_spent,
            'category_limits': category_limits,
        }


async def _category_limit_warning(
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


async def _global_limit_warning(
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
async def get_detailed_stats(telegram_id: int, period: str = 'month') -> dict | None:
    """
    Возвращает подробную статистику за выбранный период.
    period: 'today', 'week', 'month', 'all'

    Архивные категории специально не отфильтровываются: их траты остаются
    частью истории, статистики и графиков.
    """
    async with _get_cursor() as cur:
        # Базовые условия
        user_id = await _get_or_create_user(cur, telegram_id)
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
        cursor = await cur.execute(f'''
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
        row = await cursor.fetchone()
        if not row or row[0] is None:
            return None

        total_amount = row[0]
        count = row[1]
        max_amt = row[2]
        max_cat = row[3]
        max_date = row[4]

        # Топ категории
        cursor = await cur.execute(f'''
            SELECT c.name, SUM(e.amount) as sum_amt
            FROM expenses e
            JOIN categories c ON c.id = e.category_id
            WHERE {" AND ".join(current_where)}
            GROUP BY c.id
            ORDER BY sum_amt DESC
            LIMIT 3
        ''')
        top_categories = await cursor.fetchall()

        # Прошлый период
        prev_total = None
        if prev_where:
            cursor = await cur.execute(f'''
                SELECT SUM(e.amount)
                FROM expenses e
                WHERE {" AND ".join(prev_where)}
            ''')
            prev_row = await cursor.fetchone()
            if prev_row and prev_row[0] is not None:
                prev_total = prev_row[0]

        # Средний расход в день
        if period == 'today':
            avg_per_day = total_amount
        elif period == 'week':
            avg_per_day = total_amount / 7
        elif period == 'month':
            cursor = await cur.execute("SELECT CAST(strftime('%d', 'now', 'localtime') AS INTEGER)")
            days_in_month = (await cursor.fetchone())[0]
            avg_per_day = total_amount / max(1, days_in_month)
        elif period == 'all':
            cursor = await cur.execute('''
                SELECT 
                    julianday(DATE('now', 'localtime')) - julianday(MIN(e.date)) + 1
                FROM expenses e
                WHERE e.user_id = ?
            ''', (user_id,))
            days_total = (await cursor.fetchone())[0]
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
async def get_expenses_for_chart(telegram_id):
    """Возвращает суммы по категориям для графика, включая архивные."""
    async with _get_cursor() as cur:
        cursor = await cur.execute('''
                        SELECT c.name, 
                            SUM(e.amount) AS sum_amounts 
                        FROM expenses e 
                        JOIN categories c ON c.id = e.category_id 
                        JOIN users u ON u.id = e.user_id 
                        WHERE u.telegram_id =  ? 
                        GROUP BY c.name 
                        ORDER BY sum_amounts DESC ;
            ''', (telegram_id,))
        res = await cursor.fetchall()

    return res


## list
async def get_list_expenses(telegram_id):
    """Возвращает последние траты, включая траты архивных категорий."""
    async with _get_cursor() as cur:
        cursor = await cur.execute('''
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
        ''', (telegram_id,))
        res = await cursor.fetchall()

        return res


async def get_paginated_expenses(telegram_id: int, page: int = 1, per_page: int = 10, period: str = 'all') -> dict:
    """
    Возвращает траты пользователя с пагинацией и фильтром по периоду.

    :param telegram_id: Telegram ID пользователя
    :param page: Номер страницы (начиная с 1)
    :param per_page: Количество записей на странице
    :param period: 'all' или 'month'
    :return: Словарь с данными для пагинации и списком трат

    Архивные категории не исключаются: пользователь видит всю историю.
    """
    async with _get_cursor() as cur:
        user_id = await _get_or_create_user(cur, telegram_id)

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

        cursor = await cur.execute(count_query, params)
        total_count, total_sum = await cursor.fetchone()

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
        cursor = await cur.execute(items_query, [telegram_id, per_page, offset])
        items = await cursor.fetchall()

        total_pages = max(1, (total_count + per_page - 1) // per_page)

        return {
            'items': items,
            'total_count': total_count,
            'total_sum': total_sum,
            'page': page,
            'total_pages': total_pages
        }


## delete
async def delete_id_expense(telegram_id: int, expense_id: int) -> tuple[bool, float | None]:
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
    async with _get_cursor() as cur:
        cursor = await cur.execute('SELECT id, balance FROM users WHERE telegram_id = ?', (telegram_id,))
        user_row = await cursor.fetchone()
        if user_row is None:
            return False, None
        user_id_db, current_balance = user_row

        cursor = await cur.execute('''
                        DELETE FROM expenses
                        WHERE id = ? AND user_id = ?
                        RETURNING amount
        ''', (expense_id, user_id_db))
        row = await cursor.fetchone()
        if row is None:
            return False, None

        deleted_amount = row[0] if row[0] is not None else 0

        if current_balance is None:
            return True, None

        cursor = await cur.execute('''
                        UPDATE users
                        SET balance = ROUND(balance + ?, 2)
                        WHERE id = ?
                        RETURNING balance
        ''', (deleted_amount, user_id_db))
        balance_row = await cursor.fetchone()
        if balance_row is None or balance_row[0] is None:
            return True, None
        return True, float(balance_row[0])


async def delete_category_expenses(telegram_id, category):
    """
    Безвозвратно удаляет категорию пользователя вместе с её тратами.

    Траты удаляются каскадно через FOREIGN KEY ... ON DELETE CASCADE.
    Баланс при массовом удалении не пересчитывается. Возвращает количество
    удалённых строк категорий: 1 — категория найдена и удалена, 0 — не найдена.
    """
    async with _get_cursor() as cur:
        cursor = await cur.execute('''
                        DELETE FROM categories 
                        WHERE user_id = (SELECT id 
                                         FROM users 
                                         WHERE telegram_id =?) 
                        AND name = ?
                            ''', (telegram_id, category))
        res = cursor.rowcount

        return res


async def delete_all_expenses(telegram_id):
    """Удаляет все траты пользователя (баланс при этом не пересчитывается)."""
    async with _get_cursor() as cur:
        cursor = await cur.execute('''
                        DELETE FROM expenses 
                        WHERE user_id = (SELECT id 
                                         FROM users 
                                         WHERE telegram_id =?)
        ''', (telegram_id,))
        res = cursor.rowcount

        return res
