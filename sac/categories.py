import json
from pathlib import Path
from typing import Dict, Iterable, Optional, Set

from .i18n import T

RULES_FILENAME = ".sac_rules.json"
LEGACY_RULES_FILENAME = ".sfd_rules.json"

DEFAULT_CATEGORIES: Dict[str, Set[str]] = {
    "Documents": {
        ".pdf", ".doc", ".docx", ".txt", ".rtf", ".odt", ".md", ".markdown",
        ".tex", ".epub", ".pages", ".wps", ".xps", ".djvu",
    },
    "Spreadsheets": {
        ".xls", ".xlsx", ".xlsm", ".csv", ".tsv", ".ods", ".numbers",
    },
    "Presentations": {
        ".ppt", ".pptx", ".odp", ".key",
    },
    "Images": {
        ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".svg", ".ico",
        ".tiff", ".tif", ".heic", ".heif", ".raw", ".cr2", ".nef", ".avif",
    },
    "Videos": {
        ".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v",
        ".mpg", ".mpeg", ".3gp", ".ts",
    },
    "Audio": {
        ".mp3", ".wav", ".flac", ".aac", ".ogg", ".wma", ".m4a", ".opus",
        ".aiff", ".mid", ".midi",
    },
    "Archives": {
        ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".zst",
        ".iso", ".cab", ".dmg",
    },
    "Code": {
        ".py", ".cpp", ".c", ".h", ".hpp", ".cs", ".java", ".js", ".ts",
        ".jsx", ".tsx", ".html", ".css", ".scss", ".php", ".rb", ".go",
        ".rs", ".swift", ".kt", ".sh", ".ps1", ".bat", ".cmd", ".sql",
        ".r", ".lua", ".pl", ".dart", ".vue", ".svelte",
    },
    "Data": {
        ".json", ".yaml", ".yml", ".xml", ".toml", ".ini", ".cfg", ".conf",
        ".db", ".sqlite", ".sqlite3", ".parquet", ".pkl", ".env", ".log",
    },
    "Executables": {
        ".exe", ".msi", ".msix", ".appx", ".dll", ".sys", ".bin", ".apk",
        ".deb", ".rpm", ".appimage",
    },
    "Design": {
        ".psd", ".ai", ".xd", ".fig", ".sketch", ".blend", ".obj", ".fbx",
        ".stl", ".dwg", ".dxf",
    },
    "Fonts": {
        ".ttf", ".otf", ".woff", ".woff2", ".eot",
    },
}


def normalize_extension(ext: str) -> str:
    cleaned = ext.strip().lower()
    if not cleaned:
        return ""
    return cleaned if cleaned.startswith(".") else f".{cleaned}"


_FORBIDDEN_IN_CATEGORY_NAME = ("/", "\\", ":")


class CategoryResolver:
    def __init__(self, custom_rules: Optional[Dict[str, Iterable[str]]] = None) -> None:
        self._categories: Dict[str, Set[str]] = {
            name: {normalize_extension(ext) for ext in exts if normalize_extension(ext)}
            for name, exts in DEFAULT_CATEGORIES.items()
        }
        self._custom_only: Dict[str, Set[str]] = {}
        if custom_rules:
            for name, exts in custom_rules.items():
                self.add_rule(name, exts)
        self._rebuild_lookup()

    def _rebuild_lookup(self) -> None:
        self._ext_to_category: Dict[str, str] = {}
        for category, extensions in self._categories.items():
            for ext in extensions:
                self._ext_to_category[ext] = category

    def add_rule(self, category_name: str, extensions: Iterable[str]) -> None:
        clean_name = category_name.strip()
        if not clean_name:
            raise ValueError(T.t("category.empty_name"))
        if any(sep in clean_name for sep in _FORBIDDEN_IN_CATEGORY_NAME) or clean_name in {".", ".."}:
            raise ValueError(T.t("category.invalid_name", name=clean_name))
        normalized = {normalize_extension(ext) for ext in extensions if normalize_extension(ext)}
        if not normalized:
            raise ValueError(T.t("category.need_extension"))
        for existing_cat, existing_exts in self._categories.items():
            if existing_cat != clean_name:
                existing_exts.difference_update(normalized)
        if clean_name in self._categories:
            self._categories[clean_name].update(normalized)
        else:
            self._categories[clean_name] = set(normalized)
        if clean_name in self._custom_only:
            self._custom_only[clean_name].update(normalized)
        else:
            self._custom_only[clean_name] = set(normalized)
        self._rebuild_lookup()

    def resolve(self, extension: str) -> str:
        normalized = normalize_extension(extension)
        if not normalized:
            return "Other"
        return self._ext_to_category.get(normalized, "Other")

    def categories(self) -> Dict[str, Set[str]]:
        return {name: set(exts) for name, exts in self._categories.items()}

    def custom_rules(self) -> Dict[str, Set[str]]:
        return {name: set(exts) for name, exts in self._custom_only.items()}

    @classmethod
    def from_config_file(cls, config_path: Path) -> "CategoryResolver":
        if not config_path.exists():
            return cls()
        with config_path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            raise ValueError(T.t("category.invalid_config"))
        return cls(custom_rules=data)

    @classmethod
    def load_for_folder(cls, folder: Path, explicit_config: Optional[Path] = None) -> "CategoryResolver":
        if explicit_config is not None:
            return cls.from_config_file(explicit_config)
        root = Path(folder).resolve()
        local_rules = root / RULES_FILENAME
        if not local_rules.exists():
            legacy_rules = root / LEGACY_RULES_FILENAME
            if legacy_rules.exists():
                local_rules = legacy_rules
        if local_rules.exists():
            return cls.from_config_file(local_rules)
        return cls()

    def save_custom_rules(self, config_path: Path) -> None:
        serializable = {
            name: sorted(exts) for name, exts in sorted(self._custom_only.items()) if exts
        }
        config_path.parent.mkdir(parents=True, exist_ok=True)
        with config_path.open("w", encoding="utf-8") as handle:
            json.dump(serializable, handle, indent=2)

    def save_all_rules(self, config_path: Path) -> None:
        serializable = {
            name: sorted(exts) for name, exts in sorted(self._categories.items()) if exts
        }
        config_path.parent.mkdir(parents=True, exist_ok=True)
        with config_path.open("w", encoding="utf-8") as handle:
            json.dump(serializable, handle, indent=2)
