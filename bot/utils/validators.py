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
    """
    rounded = round(float(value), 2)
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


def parse_amount(raw: str | None) -> int:
    """
    Разбирает сумму траты из текста сообщения и проверяет её границы.

    Принимает целое число рублей, в том числе с пробелами внутри («1 000»).
    Возвращает int. Если ввод пустой, не число, не положительный или больше
    MAX_EXPENSE_AMOUNT — бросает AmountValidationError с готовым текстом ответа.
    """
    if raw is None or not raw.strip():
        raise AmountValidationError('Неверный формат записи! Отправьте число.')

    # Пробелы и неразрывные пробелы пользователи ставят как разделитель тысяч.
    cleaned = raw.strip().replace(' ', '').replace('\u00a0', '')

    # int() в Python принимает «1_000», «+5», а также юникод-цифры вроде «١٢٣».
    # Для денежного ввода это лишняя вольность: разрешаем только ASCII-цифры.
    if not cleaned or any(ch not in DIGITS for ch in cleaned):
        raise AmountValidationError(
            'Ошибка! Введите целое число рублей, например 450.'
        )

    # Отсекаем «1e20» и строки без шансов влезть в лимит ещё до int():
    # заведомо больше MAX_EXPENSE_AMOUNT ругать надо как «слишком много», а не как «не число».
    if len(cleaned) > MAX_AMOUNT_DIGITS:
        raise AmountValidationError(
            f'Слишком большая сумма. Максимум — {MAX_EXPENSE_AMOUNT} руб. за одну трату.'
        )

    amount = int(cleaned)

    if amount <= 0:
        raise AmountValidationError('Трата должна быть больше 0!')

    if amount > MAX_EXPENSE_AMOUNT:
        raise AmountValidationError(
            f'Слишком большая сумма. Максимум — {MAX_EXPENSE_AMOUNT} руб. за одну трату.'
        )

    return amount
