import json
import os
import threading
from pathlib import Path
from typing import Any, Dict, Optional

from .locales import DISPLAY_NAMES, TRANSLATIONS

DEFAULT_LANGUAGE = "ru"
SETTINGS_FILENAME = ".sac_settings.json"
_SETTINGS_ENV_VAR = "SAC_SETTINGS"


class Translator:
    def __init__(self, language: str = DEFAULT_LANGUAGE) -> None:
        self._lock = threading.RLock()
        self._language = normalize_language(language)

    @property
    def language(self) -> str:
        return self._language

    @property
    def display_name(self) -> str:
        return DISPLAY_NAMES.get(self._language, self._language)

    def set_language(self, language: str) -> None:
        normalized = normalize_language(language)
        with self._lock:
            self._language = normalized

    def t(self, key: str, **kwargs: Any) -> str:
        with self._lock:
            lang = self._language
        catalog = TRANSLATIONS.get(lang) or TRANSLATIONS[DEFAULT_LANGUAGE]
        text = catalog.get(key)
        if text is None:
            text = TRANSLATIONS[DEFAULT_LANGUAGE].get(key, key)
        if kwargs:
            try:
                return text.format(**kwargs)
            except (KeyError, IndexError, ValueError):
                return text
        return text


    __call__ = t


def normalize_language(language: Optional[str]) -> str:
    return DEFAULT_LANGUAGE


def settings_path() -> Path:
    for var in ("SAC_SETTINGS", "SFD_SETTINGS"):
        custom = os.environ.get(var)
        if custom:
            return Path(custom)
    return Path.home() / SETTINGS_FILENAME


def load_settings() -> Dict[str, Any]:
    path = settings_path()


    if not path.exists():
        legacy = path.with_name(".sfd_settings.json")
        if legacy.exists():
            path = legacy
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_setting(key: str, value: Any) -> None:
    data = load_settings()
    data[key] = value
    try:
        path = settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
    except OSError:
        pass


def detect_system_language() -> str:
    return DEFAULT_LANGUAGE


T = Translator(detect_system_language())


def get_translator() -> Translator:
    return T


def set_language(language: str, persist: bool = False) -> str:
    normalized = normalize_language(language)
    T.set_language(normalized)
    if persist:
        save_setting("language", normalized)
    return normalized


def category_display_name(category: str) -> str:
    return T.t(f"category.{category}") if f"category.{category}" in TRANSLATIONS[T.language] else category


def display_to_internal_category(display: str) -> str:
    lang = T.language
    for key in TRANSLATIONS.get(lang, {}):
        if key.startswith("category.") and TRANSLATIONS[lang][key] == display:
            return key.split(".", 1)[1]
    for key in TRANSLATIONS[DEFAULT_LANGUAGE]:
        if key.startswith("category.") and TRANSLATIONS[DEFAULT_LANGUAGE][key] == display:
            return key.split(".", 1)[1]
    return display
