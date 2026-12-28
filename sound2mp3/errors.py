"""Очікувані винятки, які перетворюються на зрозумілі стани інтерфейсу."""

from __future__ import annotations


class UserError(Exception):
    """Помилка, після якої користувач може спробувати ще раз."""

    def __init__(self, message: str, *, title: str = "Не вдалося", details: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.title = title
        self.details = details


class Notice(Exception):
    """Тупикова гілка: посилання зрозуміле, але MP3 із нього не буде."""

    def __init__(self, title: str, message: str) -> None:
        super().__init__(message)
        self.title = title
        self.message = message


class Cancelled(Exception):
    """Користувач натиснув «Скасувати»."""
