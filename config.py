"""
Конфигурация приложения.

Единственное место, где читаются переменные окружения: остальной код получает
готовые объекты (settings, bot, dp) и не зависит от .env напрямую.

PROXY_URL необязателен: без него бот работает напрямую с api.telegram.org.
"""

import logging
import os
from dataclasses import dataclass

from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

DEFAULT_REQUEST_TIMEOUT = 20
DEFAULT_API_BASE = "https://api.telegram.org"
ALLOWED_SCHEMES = ("http://", "https://")


class ConfigError(RuntimeError):
    """Неверная конфигурация: с такими настройками бот стартовать не должен."""


@dataclass(frozen=True)
class Settings:
    """Настройки бота, собранные из окружения один раз при старте."""

    bot_token: str
    api_base: str | None = None  # None -> официальный api.telegram.org
    request_timeout: int = DEFAULT_REQUEST_TIMEOUT

    @classmethod
    def from_env(cls) -> "Settings":
        """Собирает настройки из переменных окружения и проверяет их."""
        token = (os.getenv("BOT_TOKEN") or "").strip()
        if not token:
            raise ConfigError("BOT_TOKEN не найден. Добавьте его в файл .env")

        return cls(
            bot_token=token,
            api_base=_parse_api_base(os.getenv("PROXY_URL")),
            request_timeout=_parse_timeout(os.getenv("REQUEST_TIMEOUT")),
        )


def _parse_api_base(raw: str | None) -> str | None:
    """
    Возвращает базовый URL Telegram API или None для официального сервера.

    Пустое значение — норма: бот пойдёт напрямую. А вот непустое без схемы
    (например "127.0.0.1:8080") лучше отклонить сразу: иначе запросы будут
    падать уже в рантайме с непонятной ошибкой.
    """
    value = (raw or "").strip().rstrip("/")
    if not value:
        return None
    if not value.startswith(ALLOWED_SCHEMES):
        raise ConfigError(
            f"PROXY_URL должен начинаться с http:// или https://, получено: {value!r}"
        )
    return value


def _parse_timeout(raw: str | None) -> int:
    """Таймаут HTTP-запроса в секундах. При мусоре в .env берём значение по умолчанию."""
    if not raw:
        return DEFAULT_REQUEST_TIMEOUT
    try:
        timeout = int(raw)
    except ValueError:
        logger.warning("REQUEST_TIMEOUT=%r не число, использую %s", raw, DEFAULT_REQUEST_TIMEOUT)
        return DEFAULT_REQUEST_TIMEOUT
    if timeout <= 0:
        logger.warning("REQUEST_TIMEOUT=%r должен быть больше 0, использую %s", raw, DEFAULT_REQUEST_TIMEOUT)
        return DEFAULT_REQUEST_TIMEOUT
    return timeout


def build_session(settings: Settings) -> AiohttpSession:
    """Создаёт HTTP-сессию: с кастомным Bot API (прокси/локальный сервер) или без него."""
    if settings.api_base is None:
        return AiohttpSession(timeout=settings.request_timeout)

    api = TelegramAPIServer.from_base(settings.api_base)
    return AiohttpSession(api=api, timeout=settings.request_timeout)


settings = Settings.from_env()
session = build_session(settings)
bot = Bot(token=settings.bot_token, session=session)
dp = Dispatcher()

# Совместимость с прежними именами модуля
token = settings.bot_token
proxy_url = settings.api_base
