from . import ru

TRANSLATIONS: dict[str, dict[str, str]] = {
    "ru": ru.MESSAGES,
}

DISPLAY_NAMES: dict[str, str] = {
    "ru": "Русский",
}

__all__ = ["TRANSLATIONS", "DISPLAY_NAMES"]
