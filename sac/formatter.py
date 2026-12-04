import re
import time
from datetime import datetime
from pathlib import Path
from typing import Iterable, List, Optional, Sequence

from .i18n import T
from .platformtools import display_width, pad


class Style:
    def __init__(self, enabled: Optional[bool] = None) -> None:
        self.enabled = False

    def wrap(self, text: str, *_codes: str) -> str:
        return text

    def heading(self, text: str) -> str:
        return text

    def success(self, text: str) -> str:
        return text

    def warning(self, text: str) -> str:
        return text

    def error(self, text: str) -> str:
        return text

    def muted(self, text: str) -> str:
        return text

    def accent(self, text: str) -> str:
        return text


def format_bytes(size: int) -> str:
    if size <= 0:
        return "0 Б"
    units = ["Б", "КБ", "МБ", "ГБ", "ТБ", "ПБ"]
    value = float(size)
    unit_index = 0
    while value >= 1024.0 and unit_index < len(units) - 1:
        value /= 1024.0
        unit_index += 1
    if unit_index == 0:
        return f"{int(value)} Б"
    return f"{value:.2f} {units[unit_index]}"


_SIZE_MULTIPLIERS = {
    "B": 1,
    "K": 1024,
    "KB": 1024,
    "M": 1024 ** 2,
    "MB": 1024 ** 2,
    "G": 1024 ** 3,
    "GB": 1024 ** 3,
    "T": 1024 ** 4,
    "TB": 1024 ** 4,
    "Б": 1,
    "К": 1024,
    "КБ": 1024,
    "М": 1024 ** 2,
    "МБ": 1024 ** 2,
    "Г": 1024 ** 3,
    "ГБ": 1024 ** 3,
    "Т": 1024 ** 4,
    "ТБ": 1024 ** 4,
}

_SIZE_UNIT_PATTERN = r"(КБ|МБ|ГБ|ТБ|KB|MB|GB|TB|К|М|Г|Т|K|M|G|T|Б|B)?"

_DURATION_DAYS = {
    "d": 1.0, "day": 1.0, "days": 1.0,
    "w": 7.0, "week": 7.0, "weeks": 7.0,
    "m": 30.0, "mo": 30.0, "month": 30.0, "months": 30.0,
    "y": 365.0, "year": 365.0, "years": 365.0,
    "д": 1.0, "день": 1.0, "дня": 1.0, "дней": 1.0,
    "н": 7.0, "неделя": 7.0, "недели": 7.0, "недель": 7.0,
    "мес": 30.0, "месяц": 30.0, "месяца": 30.0, "месяцев": 30.0,
    "г": 365.0, "год": 365.0, "года": 365.0, "лет": 365.0,
}

_DURATION_UNIT_PATTERN = (
    r"(месяцев|месяца|месяц|мес|недель|недели|неделю|дней|дня|день"
    r"|лет|года|год|days|day|weeks|week|months|month|years|year|mo"
    r"|д|н|м|г|d|w|m|y)?"
)


def parse_human_size(text: str) -> int:
    cleaned = text.strip()
    if not cleaned:
        raise ValueError(T.t("parse.size_empty"))
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*" + _SIZE_UNIT_PATTERN, cleaned, re.IGNORECASE)
    if not match:
        raise ValueError(T.t("parse.size_invalid", text=text))
    number = float(match.group(1))
    unit_raw = match.group(2) or "B"
    unit = unit_raw.upper()
    multiplier = _SIZE_MULTIPLIERS.get(unit)
    if multiplier is None:
        raise ValueError(T.t("parse.size_invalid", text=text))
    return int(number * multiplier)


def parse_human_duration_days(text: str) -> float:
    cleaned = text.strip()
    if not cleaned:
        raise ValueError(T.t("parse.duration_empty"))
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*" + _DURATION_UNIT_PATTERN, cleaned, re.IGNORECASE)
    if not match:
        raise ValueError(T.t("parse.duration_invalid", text=text))
    number = float(match.group(1))
    unit_raw = (match.group(2) or "d").lower()
    multiplier = _DURATION_DAYS.get(unit_raw)
    if multiplier is None:
        raise ValueError(T.t("parse.duration_invalid", text=text))
    return number * multiplier


def format_timestamp(ts: float) -> str:
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return T.t("age.unknown_time")


def format_relative_age(ts: float, now: Optional[float] = None) -> str:
    current = time.time() if now is None else now
    delta = current - ts
    if delta < 0:
        return T.t("age.in_future")
    if delta < 60:
        return T.t("age.just_now")
    if delta < 3600:
        return _plural(int(delta // 60), "age.minute")
    if delta < 86400:
        return _plural(int(delta // 3600), "age.hour")
    days = int(delta // 86400)
    if days == 1:
        return T.t("age.yesterday")
    if days < 30:
        return _plural(days, "age.day")
    months = days // 30
    if months < 12:
        return _plural(months, "age.month")
    return _plural(days // 365, "age.year")


def _plural(count: int, base_key: str) -> str:
    n = abs(count) % 100
    if 11 <= n <= 14:
        form = "many"
    else:
        last = n % 10
        if last == 1:
            form = "one"
        elif 2 <= last <= 4:
            form = "few"
        else:
            form = "many"
    return T.t(f"{base_key}_{form}", n=count)


def format_duration(seconds: float) -> str:
    if seconds < 1.0:
        return f"{int(seconds * 1000)} мс"
    if seconds < 60.0:
        return f"{seconds:.2f} с"
    minutes = int(seconds // 60)
    rem = seconds % 60
    return f"{minutes} мин {rem:.1f} с"


def truncate_text(text: str, max_len: int) -> str:
    if max_len <= 3 or display_width(text) <= max_len:
        return text
    return f"{text[: max_len - 3]}..."


def safe_relative_path(path: Path, root: Path) -> str:
    try:
        return str(path.resolve().relative_to(root.resolve()))
    except ValueError:
        return str(path)


def render_table(
    headers: Sequence[str],
    rows: Iterable[Sequence[str]],
    alignments: Optional[Sequence[str]] = None,
) -> str:
    row_list: List[List[str]] = [[str(cell) for cell in row] for row in rows]
    widths = [display_width(h) for h in headers]
    for row in row_list:
        for idx, cell in enumerate(row):
            if idx < len(widths):
                widths[idx] = max(widths[idx], display_width(cell))

    if alignments is None:
        alignments = ["left"] * len(headers)

    def format_row(values: Sequence[str]) -> str:
        parts = []
        for idx, val in enumerate(values):
            width = widths[idx] if idx < len(widths) else display_width(val)
            align = alignments[idx] if idx < len(alignments) else "left"
            parts.append(pad(val, width, align))
        return "  ".join(parts)

    separator = "  ".join("-" * w for w in widths)
    lines = [format_row(headers), separator]
    for row in row_list:
        lines.append(format_row(row))
    return "\n".join(lines)


def render_bar(fraction: float, width: int = 20) -> str:
    clamped = max(0.0, min(1.0, fraction))
    filled = int(round(clamped * width))
    return "[" + ("#" * filled) + ("-" * (width - filled)) + "]"
