from datetime import date, datetime, timedelta

"""
Вспомогательные функции для проверки пользовательского ввода.

Здесь живут правила валидации, не привязанные к Telegram: их можно
переиспользовать в других хендлерах и покрывать тестами без бота.
"""

# Верхняя граница одной траты в рублях. SQLite спокойно хранит до 2**63-1,
# но для личного учёта такие суммы бессмысленны, а int() из текста легко
# даёт число, которое не влезает в INTEGER и роняет вставку с OverflowError.

MAX_EXPENSE_AMOUNT = 1_000_000_000

# Допустимые символы суммы: только ASCII-цифры. isdigit() здесь не подходит —
# он пропускает «١٢٣» и другие юникод-цифры, которые int() тоже принимает.

DIGITS = frozenset('0123456789')

# Строку длины MAX_AMOUNT_DIGITS нельзя перевести в int без риска упереться
# в лимит памяти, поэтому сначала сравниваем по длине, потом по значению.

MAX_AMOUNT_DIGITS = len(str(MAX_EXPENSE_AMOUNT))


class AmountValidationError(ValueError):
    """Сумма не прошла проверку; str(exc) можно сразу показать пользователю."""


def format_amount(value: float | int) -> str:
    """
    Форматирует число для вывода пользователю.

    - Округляет до 2 знаков после запятой.
    - Убирает дробную часть, если она равна нулю (1500.0 -> '1 500').
    - Разделяет тысячи пробелом (1500 -> '1 500').
    - Нормализует отрицательный ноль: -0.0 после округления выводится как '0'.
    """
    rounded = round(float(value), 2)
    if rounded == 0:
        rounded = 0.0
    if rounded.is_integer():
        return f"{int(rounded):,}".replace(",", " ")
    return f"{rounded:,.2f}".replace(",", " ")


def parse_date(raw_text: str) -> date | None:
    """
    Парсит дату из строки в различных форматах.
    Возвращает объект date или None, если формат не распознан или дата невалидна.
    Поддерживаемые форматы:
    - ДД.ММ.ГГГГ, ДД ММ ГГГГ, ДД-ММ-ГГГГ, ДД/ММ/ГГГГ
    - ГГГГ-ММ-ДД, ГГГГ.ММ.ДД, ГГГГ/ММ/ДД, ГГГГ ММ ДД
    - ДД.ММ, ДД ММ, ДД-ММ, ДД/ММ (год подставляется текущий)
    """
    if not raw_text or not raw_text.strip():
        return None

    # Очистка: удаление лишних пробелов и неразрывных пробелов
    cleaned = ' '.join(raw_text.strip().split()).lower()

    # Ключевые слова для относительных дат
    if cleaned == 'сегодня':
        return date.today()
    if cleaned == 'вчера':
        return date.today() - timedelta(days=1)

    formats_to_try = [
        # Полные форматы (день-месяц-год)
        '%d.%m.%Y', '%d %m %Y', '%d-%m-%Y', '%d/%m/%Y',
        # ISO-форматы (год-месяц-день)
        '%Y-%m-%d', '%Y.%m.%d', '%Y/%m/%d', '%Y %m %d',
        # Короткие форматы (день-месяц, без года)
        '%d.%m', '%d %m', '%d-%m', '%d/%m',
    ]

    for fmt in formats_to_try:
        try:
            parsed = datetime.strptime(cleaned, fmt)
            # Если в формате нет года, подставляем текущий
            if '%Y' not in fmt:
                parsed = parsed.replace(year=date.today().year)
            return parsed.date()
        except ValueError:
            continue

    return None


def message_check(text):
    if not text or not text.strip():
        return True


def message_back(text):
    if text.lower() == 'отмена':
        return True


def parse_amount(raw_text: str, allow_zero: bool = False) -> float:
    """
    Разбирает сумму из текста сообщения и проверяет её границы.

    Принимает целое число рублей или дробную сумму с точкой/запятой
    (не более двух знаков после разделителя), в том числе с пробелами
    внутри («1 000», «1 000,50»). Возвращает float.

    Если ввод пустой, не число, отрицательный или больше MAX_EXPENSE_AMOUNT —
    бросает AmountValidationError с готовым текстом ответа. Ноль запрещён по
    умолчанию (траты и пополнения строго > 0); allow_zero=True разрешает 0
    для установки точного баланса.
    """
    if raw_text is None or not raw_text.strip():
        raise AmountValidationError('Неверный формат записи! Отправьте число.')

    # Пробелы (включая неразрывные и табуляцию) пользователи ставят как
    # разделитель тысяч. Убираем все пробельные символы.
    cleaned = ''.join(raw_text.split())

    # Десятичный разделитель — точка или запятая. Одновременно два разных
    # разделителя (например, «1,000.50») считаем ошибкой формата.
    if ',' in cleaned and '.' in cleaned:
        raise AmountValidationError(
            'Ошибка! Введите сумму числом, например 450 или 450.50.'
        )
    normalized = cleaned.replace(',', '.')

    if normalized.count('.') > 1:
        raise AmountValidationError(
            'Ошибка! Введите сумму числом, например 450 или 450.50.'
        )

    integer_part, separator, fractional_part = normalized.partition('.')

    # Разрешаем только ASCII-цифры: int()/float() принимают «+5», «1_000»
    # и юникод-цифры, которые для денежного ввода недопустимы.
    if not integer_part or any(ch not in DIGITS for ch in integer_part):
        raise AmountValidationError(
            'Ошибка! Введите сумму числом, например 450 или 450.50.'
        )
    if separator and (
        not fractional_part or any(ch not in DIGITS for ch in fractional_part)
    ):
        raise AmountValidationError(
            'Ошибка! Введите сумму числом, например 450 или 450.50.'
        )

    if len(fractional_part) > 2:
        raise AmountValidationError(
            'Ошибка! Укажите не более двух знаков после запятой.'
        )

    # Отсекаем заведомо огромные числа по длине до преобразования во float.
    # Ведущие нули не увеличивают значение: «0000000000450» — это 450.
    significant_integer = integer_part.lstrip('0') or '0'
    if len(significant_integer) > MAX_AMOUNT_DIGITS:
        raise AmountValidationError(
            f'Слишком большая сумма. Максимум — {MAX_EXPENSE_AMOUNT} руб. за одну трату.'
        )

    number_text = significant_integer
    if fractional_part:
        number_text += '.' + fractional_part
    amount = float(number_text)

    if amount > MAX_EXPENSE_AMOUNT:
        raise AmountValidationError(
            f'Слишком большая сумма. Максимум — {MAX_EXPENSE_AMOUNT} руб. за одну трату.'
        )

    if amount == 0:
        if allow_zero:
            return 0.0
        raise AmountValidationError('Сумма должна быть больше 0!')

    return amount
