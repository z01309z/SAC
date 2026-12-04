import json
import re
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .i18n import T, category_display_name
from .models import FileEntry, MoveOperation, OrganizationBatch

HISTORY_FILENAME = ".sac_history.json"

LEGACY_HISTORY_FILENAME = ".sfd_history.json"

HISTORY_MAX_BATCHES = 200


def _safe_fromtimestamp(ts: float) -> datetime:
    try:
        return datetime.fromtimestamp(ts)
    except (OSError, OverflowError, ValueError):
        return datetime.now()


_MONTH_NAMES = ("Январь", "Февраль", "Март", "Апрель", "Май", "Июнь", "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь")


def _destination_for_entry(
    entry: FileEntry,
    root_dir: Path,
    strategy: str,
) -> Path:
    if strategy == "category":
        return root_dir / category_display_name(entry.category) / entry.name
    if strategy == "extension":
        ext_folder = entry.extension.lstrip(".") if entry.extension != "(no ext)" else "БЕЗ_РАСШИРЕНИЯ"
        return root_dir / ext_folder.upper() / entry.name
    if strategy == "date":
        dt = _safe_fromtimestamp(entry.modified_time)
        return root_dir / f"{dt.year}" / f"{dt.month:02d}-{_MONTH_NAMES[dt.month - 1]}" / entry.name
    if strategy == "category_date":
        dt = _safe_fromtimestamp(entry.modified_time)
        return root_dir / category_display_name(entry.category) / f"{dt.year}-{dt.month:02d}" / entry.name
    raise ValueError(T.t("org.unsupported_strategy", value=strategy))


def _unique_destination(dest: Path, reserved: set[Path]) -> Path:
    if not dest.exists() and dest not in reserved:
        return dest
    stem = dest.stem
    suffix = dest.suffix
    parent = dest.parent
    counter = 1
    while True:
        candidate = parent / f"{stem} ({counter}){suffix}"
        if not candidate.exists() and candidate not in reserved:
            return candidate
        counter += 1


def plan_organization(
    files: List[FileEntry],
    root_dir: Path,
    strategy: str = "category",
    conflict_policy: str = "rename",
    top_level_only: bool = False,
) -> Tuple[List[MoveOperation], List[Path]]:
    root = Path(root_dir).resolve()
    planned: List[MoveOperation] = []
    skipped: List[Path] = []
    reserved_targets: set[Path] = set()

    for entry in files:
        if top_level_only and entry.path.parent.resolve() != root:
            continue

        target = _destination_for_entry(entry, root, strategy)
        if target.resolve() == entry.path.resolve():
            continue

        if target in reserved_targets:
            if conflict_policy in {"skip", "overwrite"}:
                skipped.append(entry.path)
                continue
            if conflict_policy == "rename":
                target = _unique_destination(target, reserved_targets)
            else:
                raise ValueError(T.t("org.unsupported_conflict", value=conflict_policy))
        elif target.exists():
            if conflict_policy == "skip":
                skipped.append(entry.path)
                continue
            if conflict_policy == "rename":
                target = _unique_destination(target, reserved_targets)
            elif conflict_policy == "overwrite":
                pass
            else:
                raise ValueError(T.t("org.unsupported_conflict", value=conflict_policy))

        reserved_targets.add(target)
        planned.append(
            MoveOperation(
                source=str(entry.path),
                destination=str(target),
                size=entry.size,
            )
        )

    return planned, skipped


def _clean_filename_stem(stem: str) -> str:
    cleaned = re.sub(r"\s*\(\d+\)$", "", stem)
    cleaned = re.sub(r"^copy of\s+", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"[_\.]+", " ", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" -_")
    return cleaned if cleaned else stem


def plan_batch_rename(
    files: List[FileEntry],
    mode: str = "clean",
    prefix: str = "",
    suffix: str = "",
    find_text: str = "",
    replace_text: str = "",
    sequence_base: str = "Item",
) -> Tuple[List[MoveOperation], List[Path]]:
    planned: List[MoveOperation] = []
    skipped: List[Path] = []
    reserved_targets: set[Path] = set()
    ordered = sorted(files, key=lambda item: (str(item.path.parent), item.name.lower()))

    for idx, entry in enumerate(ordered, start=1):
        stem = entry.path.stem
        ext = entry.path.suffix

        if mode == "clean":
            new_stem = _clean_filename_stem(stem)
        elif mode == "lowercase":
            new_stem = stem.lower().replace(" ", "_")
            ext = ext.lower()
        elif mode == "title":
            new_stem = _clean_filename_stem(stem).title()
        elif mode == "replace":
            if not find_text:
                raise ValueError(T.t("org.rename_find_required"))
            new_stem = stem.replace(find_text, replace_text)
        elif mode == "affix":
            new_stem = f"{prefix}{stem}{suffix}"
        elif mode == "sequence":
            width = max(3, len(str(len(ordered))))
            new_stem = f"{sequence_base} {idx:0{width}d}"
        else:
            raise ValueError(T.t("org.unsupported_rename", value=mode))

        if not new_stem.strip():
            skipped.append(entry.path)
            continue

        candidate = entry.path.with_name(f"{new_stem}{ext}")
        if candidate == entry.path:
            continue

        if candidate.exists() or candidate in reserved_targets:
            candidate = _unique_destination(candidate, reserved_targets)

        reserved_targets.add(candidate)
        planned.append(
            MoveOperation(
                source=str(entry.path),
                destination=str(candidate),
                size=entry.size,
            )
        )

    return planned, skipped


def _collect_missing_ancestors(target_dir: Path, stop_root: Path) -> List[Path]:
    missing: List[Path] = []
    current = target_dir
    resolved_root = stop_root.resolve()
    while current != resolved_root and current.is_relative_to(resolved_root):
        if not current.exists():
            missing.append(current)
        current = current.parent
    return sorted(missing, key=lambda p: len(p.parts))


def _is_inside_root(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root)
    except (ValueError, OSError):
        return False
    return True


def _load_history(history_path: Path) -> List[Dict[str, object]]:
    if not history_path.exists():
        return []
    with history_path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, list):
        return []
    return data


def _save_history(history_path: Path, batches: List[Dict[str, object]]) -> None:
    with history_path.open("w", encoding="utf-8") as handle:
        json.dump(batches, handle, indent=2)


def _history_candidates(root: Path) -> List[Path]:
    paths = [root / HISTORY_FILENAME]
    legacy = root / LEGACY_HISTORY_FILENAME
    if legacy != paths[0]:
        paths.append(legacy)
    return paths


def load_history_for_root(root: Path) -> Tuple[List[Dict[str, object]], Path]:
    for candidate in _history_candidates(root):
        if candidate.exists():
            return _load_history(candidate), candidate
    return [], root / HISTORY_FILENAME


def save_history_for_root(root: Path, batches: List[Dict[str, object]], loaded_from: Path) -> None:
    target = root / HISTORY_FILENAME
    _save_history(target, batches)
    if loaded_from != target and loaded_from.exists():
        try:
            loaded_from.unlink()
        except OSError:
            pass


def execute_organization(
    planned: List[MoveOperation],
    root_dir: Path,
    strategy: str,
) -> Tuple[OrganizationBatch, List[str]]:
    root = Path(root_dir).resolve()
    created_dirs: List[str] = []
    created_seen: set[str] = set()
    executed_ops: List[MoveOperation] = []
    errors: List[str] = []

    for op in planned:
        src = Path(op.source)
        dst = Path(op.destination)
        try:
            for missing_dir in _collect_missing_ancestors(dst.parent, root):
                missing_str = str(missing_dir)
                if missing_str not in created_seen:
                    created_dirs.append(missing_str)
                    created_seen.add(missing_str)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
            executed_ops.append(op)
        except OSError as exc:
            errors.append(T.t("org.error_move", src=str(src), dst=str(dst), error=exc))

    batch = OrganizationBatch(
        batch_id=uuid.uuid4().hex[:10],
        timestamp=datetime.now().isoformat(timespec="seconds"),
        root_dir=str(root),
        strategy=strategy,
        operations=executed_ops,
        created_dirs=created_dirs,
    )

    if executed_ops:
        history, loaded_from = load_history_for_root(root)
        history.append(
            {
                "batch_id": batch.batch_id,
                "timestamp": batch.timestamp,
                "root_dir": batch.root_dir,
                "strategy": batch.strategy,
                "created_dirs": batch.created_dirs,
                "operations": [
                    {
                        "source": item.source,
                        "destination": item.destination,
                        "size": item.size,
                    }
                    for item in batch.operations
                ],
            }
        )

        if len(history) > HISTORY_MAX_BATCHES:
            history = history[-HISTORY_MAX_BATCHES:]
        save_history_for_root(root, history, loaded_from)

    return batch, errors


def list_history(root_dir: Path) -> List[Dict[str, object]]:
    root = Path(root_dir).resolve()
    history, _ = load_history_for_root(root)
    return history


def undo_last_organization(
    root_dir: Path,
    batch_id: Optional[str] = None,
) -> Dict[str, object]:
    root = Path(root_dir).resolve()
    history, loaded_from = load_history_for_root(root)
    if not history:
        return {
            "found": False,
            "restored": 0,
            "removed_dirs": 0,
            "errors": [],
            "batch_id": None,
        }

    target_index = len(history) - 1
    if batch_id is not None:
        matched = [idx for idx, item in enumerate(history) if item.get("batch_id") == batch_id]
        if not matched:
            return {
                "found": False,
                "restored": 0,
                "removed_dirs": 0,
                "errors": [T.t("undo.batch_not_found", batch_id=batch_id)],
                "batch_id": batch_id,
            }
        target_index = matched[-1]

    batch = history[target_index]
    operations = list(batch.get("operations", []))
    restored = 0
    errors: List[str] = []
    remaining_ops: List[Dict[str, object]] = []

    for op in reversed(operations):
        src = Path(str(op["source"]))
        dst = Path(str(op["destination"]))


        if not _is_inside_root(src, root) or not _is_inside_root(dst, root):
            errors.append(T.t("org.error_undo_outside", path=str(src)))
            remaining_ops.append(op)
            continue
        try:
            if not dst.exists():
                errors.append(T.t("org.error_undo_missing", dst=str(dst)))
                remaining_ops.append(op)
                continue
            if src.exists():
                errors.append(T.t("org.error_undo_occupied", src=str(src)))
                remaining_ops.append(op)
                continue
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dst), str(src))
            restored += 1
        except OSError as exc:
            errors.append(T.t("org.error_undo_move", dst=str(dst), src=str(src), error=exc))
            remaining_ops.append(op)

    removed_dirs = 0
    candidate_dirs = sorted(
        {Path(str(d)) for d in batch.get("created_dirs", [])},
        key=lambda p: len(p.parts),
        reverse=True,
    )
    for folder in candidate_dirs:
        if not _is_inside_root(folder, root):
            continue
        try:
            if folder.exists() and folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
                removed_dirs += 1
        except OSError:
            pass

    if not remaining_ops:
        history.pop(target_index)
    else:
        batch["operations"] = list(reversed(remaining_ops))
        history[target_index] = batch
    save_history_for_root(root, history, loaded_from)

    return {
        "found": True,
        "restored": restored,
        "removed_dirs": removed_dirs,
        "errors": errors,
        "batch_id": batch.get("batch_id"),
    }


def clean_empty_directories(
    empty_dirs: List[Path],
    dry_run: bool = True,
) -> Tuple[int, List[str]]:
    ordered = sorted(empty_dirs, key=lambda p: len(p.parts), reverse=True)
    if dry_run:
        return len(ordered), []

    removed = 0
    errors: List[str] = []
    for folder in ordered:
        try:
            if folder.exists() and folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
                removed += 1
        except OSError as exc:
            errors.append(T.t("org.error_remove", folder=str(folder), error=exc))
    return removed, errors
