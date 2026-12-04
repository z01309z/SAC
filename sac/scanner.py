import os
import stat as stat_module
import time
from collections import defaultdict
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set

from .categories import LEGACY_RULES_FILENAME, RULES_FILENAME, CategoryResolver
from .i18n import T
from .models import FileEntry, ScanReport

DEFAULT_IGNORE_DIRS: Set[str] = {
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    "node_modules",
    ".venv",
    "venv",
    ".sac_trash",
    ".sfd_trash",
}

DEFAULT_IGNORE_FILES: Set[str] = {
    ".sac_history.json",
    ".sfd_history.json",
    RULES_FILENAME,
    LEGACY_RULES_FILENAME,
    "desktop.ini",
    "thumbs.db",
    ".ds_store",
}


def is_hidden_name(name: str) -> bool:
    return name.startswith(".")


def scan_directory(
    root_dir: Path,
    include_hidden: bool = False,
    ignore_dirs: Optional[Iterable[str]] = None,
    resolver: Optional[CategoryResolver] = None,
    top_n: int = 10,
) -> ScanReport:
    start = time.perf_counter()
    root = Path(root_dir).resolve()
    if not root.exists():
        raise FileNotFoundError(T.t("scan.dir_missing", path=str(root)))
    if not root.is_dir():
        raise NotADirectoryError(T.t("scan.not_directory", path=str(root)))

    active_resolver = resolver or CategoryResolver.load_for_folder(root)
    ignored = set(DEFAULT_IGNORE_DIRS)
    if ignore_dirs:
        ignored.update(ignore_dirs)

    files: List[FileEntry] = []
    empty_dirs: List[Path] = []
    errors: List[str] = []
    category_counts: Dict[str, int] = defaultdict(int)
    category_sizes: Dict[str, int] = defaultdict(int)
    extension_counts: Dict[str, int] = defaultdict(int)

    total_dirs = 0
    total_size = 0
    skipped_items = 0

    def handle_walk_error(exc: OSError) -> None:
        errors.append(T.t("scan.error_walk", path=exc.filename or "", error=exc))

    for current_root, dir_names, file_names in os.walk(
        root,
        followlinks=False,
        onerror=handle_walk_error,
    ):
        current_path = Path(current_root)

        kept_dirs: List[str] = []
        for dname in dir_names:
            if dname in ignored:
                skipped_items += 1
                continue
            if not include_hidden and is_hidden_name(dname):
                skipped_items += 1
                continue
            kept_dirs.append(dname)
        dir_names[:] = kept_dirs

        if current_path != root:
            total_dirs += 1
            if not dir_names and not file_names:
                empty_dirs.append(current_path)

        for fname in file_names:
            lower_name = fname.lower()
            if lower_name in DEFAULT_IGNORE_FILES:
                skipped_items += 1
                continue
            if not include_hidden and is_hidden_name(fname):
                skipped_items += 1
                continue

            file_path = current_path / fname
            try:
                stat = file_path.lstat()
            except OSError as exc:
                errors.append(T.t("scan.error_read", path=str(file_path), error=exc))
                continue

            if stat_module.S_ISLNK(stat.st_mode):
                skipped_items += 1
                continue

            ext = file_path.suffix.lower() if file_path.suffix else "(no ext)"
            category = active_resolver.resolve(file_path.suffix)
            entry = FileEntry(
                path=file_path,
                name=fname,
                extension=ext,
                size=stat.st_size,
                modified_time=stat.st_mtime,
                created_time=stat.st_ctime,
                category=category,
            )
            files.append(entry)
            total_size += stat.st_size
            category_counts[category] += 1
            category_sizes[category] += stat.st_size
            extension_counts[ext] += 1

    largest_files = sorted(files, key=lambda item: item.size, reverse=True)[:top_n]
    oldest_files = sorted(files, key=lambda item: item.modified_time)[:top_n]
    newest_files = sorted(files, key=lambda item: item.modified_time, reverse=True)[:top_n]

    duration = time.perf_counter() - start
    return ScanReport(
        root_dir=root,
        total_files=len(files),
        total_dirs=total_dirs,
        total_size=total_size,
        skipped_items=skipped_items,
        duration_seconds=duration,
        files=files,
        category_counts=dict(category_counts),
        category_sizes=dict(category_sizes),
        extension_counts=dict(extension_counts),
        empty_dirs=sorted(empty_dirs),
        errors=errors,
        largest_files=largest_files,
        oldest_files=oldest_files,
        newest_files=newest_files,
    )
