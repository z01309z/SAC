import hashlib
import json
import shutil
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .i18n import T
from .models import DuplicateGroup, FileEntry

CHUNK_SIZE = 65536
TRASH_DIRNAME = ".sac_trash"

LEGACY_TRASH_DIRNAME = ".sfd_trash"
MANIFEST_FILENAME = "manifest.json"


def _partial_hash(path: Path, size: int) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        if size <= CHUNK_SIZE * 2:
            hasher.update(handle.read())
        else:
            hasher.update(handle.read(CHUNK_SIZE))
            handle.seek(size - CHUNK_SIZE)
            hasher.update(handle.read(CHUNK_SIZE))
    return hasher.hexdigest()


def _full_hash(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(CHUNK_SIZE)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def find_duplicates(
    files: List[FileEntry],
    min_size: int = 1,
) -> Tuple[List[DuplicateGroup], List[str]]:
    errors: List[str] = []
    by_size: Dict[int, List[FileEntry]] = defaultdict(list)
    for entry in files:
        if entry.size >= min_size:
            by_size[entry.size].append(entry)

    size_candidates = [group for group in by_size.values() if len(group) > 1]

    by_partial: Dict[Tuple[int, str], List[FileEntry]] = defaultdict(list)
    for group in size_candidates:
        for entry in group:
            try:
                digest = _partial_hash(entry.path, entry.size)
                by_partial[(entry.size, digest)].append(entry)
            except OSError as exc:
                errors.append(T.t("dup.error_hash", path=str(entry.path), error=exc))

    partial_candidates = [group for group in by_partial.values() if len(group) > 1]

    by_full: Dict[str, List[FileEntry]] = defaultdict(list)
    for group in partial_candidates:
        for entry in group:
            try:
                digest = _full_hash(entry.path)
                by_full[digest].append(entry)
            except OSError as exc:
                errors.append(T.t("dup.error_hash", path=str(entry.path), error=exc))

    duplicate_groups: List[DuplicateGroup] = []
    for digest, entries in by_full.items():
        if len(entries) > 1:
            ordered = sorted(entries, key=lambda item: item.modified_time, reverse=True)
            duplicate_groups.append(
                DuplicateGroup(
                    file_hash=digest,
                    size=ordered[0].size,
                    files=ordered,
                )
            )

    duplicate_groups.sort(key=lambda grp: grp.wasted_bytes, reverse=True)
    return duplicate_groups, errors


def choose_keeper(entries: List[FileEntry], strategy: str) -> FileEntry:
    if strategy == "newest":
        return max(entries, key=lambda item: item.modified_time)
    if strategy == "oldest":
        return min(entries, key=lambda item: item.modified_time)
    if strategy == "shortest_path":
        return min(entries, key=lambda item: (len(str(item.path)), str(item.path)))
    raise ValueError(T.t("dup.unknown_strategy", strategy=strategy))


def _unique_trash_destination(dest: Path) -> Path:
    if not dest.exists():
        return dest
    counter = 1
    while True:
        candidate = dest.with_name(f"{dest.stem}_{counter}{dest.suffix}")
        if not candidate.exists():
            return candidate
        counter += 1


def _is_inside_root(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root)
    except (ValueError, OSError):
        return False
    return True


def _unique_trash_batch_folder(trash_root: Path) -> Path:
    base_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    candidate = trash_root / base_stamp
    counter = 1
    while candidate.exists():
        candidate = trash_root / f"{base_stamp}_{counter}"
        counter += 1
    candidate.mkdir(parents=True, exist_ok=True)
    return candidate


def resolve_duplicates(
    groups: List[DuplicateGroup],
    root_dir: Path,
    keep_strategy: str = "newest",
    permanent: bool = False,
    dry_run: bool = True,
) -> Dict[str, object]:
    root = Path(root_dir).resolve()
    planned_removals: List[Tuple[FileEntry, FileEntry]] = []
    for group in groups:
        keeper = choose_keeper(group.files, keep_strategy)
        for entry in group.files:
            if entry.path != keeper.path:
                planned_removals.append((keeper, entry))

    reclaimed_bytes = sum(item.size for _, item in planned_removals)
    if dry_run:
        return {
            "dry_run": True,
            "removed_count": len(planned_removals),
            "reclaimed_bytes": reclaimed_bytes,
            "planned": [(str(keeper.path), str(dup.path), dup.size) for keeper, dup in planned_removals],
            "errors": [],
            "trash_folder": None,
        }

    trash_folder: Optional[Path] = None
    if not permanent:
        trash_folder = _unique_trash_batch_folder(root / TRASH_DIRNAME)

    removed_count = 0
    actual_reclaimed = 0
    errors: List[str] = []
    manifest_entries: List[Dict[str, object]] = []

    for keeper, dup in planned_removals:
        try:
            if permanent:
                dup.path.unlink()
            else:
                assert trash_folder is not None
                rel = dup.path.relative_to(root) if dup.path.is_relative_to(root) else Path(dup.name)
                dest = _unique_trash_destination(trash_folder / rel)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dup.path), str(dest))
                manifest_entries.append(
                    {
                        "original_path": str(dup.path),
                        "trashed_path": str(dest),
                        "kept_path": str(keeper.path),
                        "size": dup.size,
                    }
                )
            removed_count += 1
            actual_reclaimed += dup.size
        except OSError as exc:
            errors.append(T.t("dup.error_remove", path=str(dup.path), error=exc))

    if trash_folder is not None and manifest_entries:
        manifest_path = trash_folder / MANIFEST_FILENAME
        with manifest_path.open("w", encoding="utf-8") as handle:
            json.dump(
                {
                    "batch_name": trash_folder.name,
                    "created_at": datetime.now().isoformat(timespec="seconds"),
                    "keep_strategy": keep_strategy,
                    "items": manifest_entries,
                },
                handle,
                indent=2,
            )

    return {
        "dry_run": False,
        "removed_count": removed_count,
        "reclaimed_bytes": actual_reclaimed,
        "planned": [],
        "errors": errors,
        "trash_folder": str(trash_folder) if trash_folder else None,
    }


def _trash_roots(root_dir: Path) -> List[Path]:
    root = Path(root_dir).resolve()
    roots = [root / TRASH_DIRNAME]
    legacy = root / LEGACY_TRASH_DIRNAME
    if legacy != roots[0]:
        roots.append(legacy)
    return [p for p in roots if p.exists() and p.is_dir()]


def list_trash_batches(root_dir: Path) -> List[Dict[str, object]]:
    batches: List[Dict[str, object]] = []
    for trash_root in _trash_roots(root_dir):
        batches.extend(_batches_in_trash_root(trash_root))

    batches.sort(key=lambda b: str(b["path"]), reverse=True)
    return batches


def _batches_in_trash_root(trash_root: Path) -> List[Dict[str, object]]:
    batches: List[Dict[str, object]] = []
    for child in sorted(trash_root.iterdir(), reverse=True):
        if not child.is_dir():
            continue
        manifest_path = child / MANIFEST_FILENAME
        if manifest_path.exists():
            try:
                with manifest_path.open("r", encoding="utf-8") as handle:
                    data = json.load(handle)
                items = data.get("items", [])
                total_size = sum(int(item.get("size", 0)) for item in items)
                batches.append(
                    {
                        "batch_name": child.name,
                        "path": str(child),
                        "created_at": data.get("created_at", ""),
                        "file_count": len(items),
                        "total_size": total_size,
                        "items": items,
                    }
                )
                continue
            except (OSError, ValueError):
                pass
        files = [p for p in child.rglob("*") if p.is_file() and p.name != MANIFEST_FILENAME]
        total_size = 0
        for p in files:
            try:
                total_size += p.stat().st_size
            except OSError:
                continue
        batches.append(
            {
                "batch_name": child.name,
                "path": str(child),
                "created_at": "",
                "file_count": len(files),
                "total_size": total_size,
                "items": [],
            }
        )
    return batches


def restore_trash_batch(root_dir: Path, batch_name: Optional[str] = None) -> Dict[str, object]:
    root = Path(root_dir).resolve()
    batches = list_trash_batches(root)
    if not batches:
        return {"found": False, "restored": 0, "errors": [], "batch_name": None}

    target = batches[0]
    if batch_name is not None:
        matched = [b for b in batches if b["batch_name"] == batch_name]
        if not matched:
            return {
                "found": False,
                "restored": 0,
                "errors": [T.t("dup.batch_not_found", batch_name=batch_name)],
                "batch_name": batch_name,
            }
        target = matched[0]

    batch_dir = Path(str(target["path"]))
    items = list(target.get("items", []))
    restored = 0
    errors: List[str] = []
    remaining_items: List[Dict[str, object]] = []

    if not items:
        stray_files = [p for p in batch_dir.rglob("*") if p.is_file() and p.name != MANIFEST_FILENAME]
        if stray_files:
            errors.append(T.t("dup.manifest_missing", batch=str(target["batch_name"])))
            return {"found": True, "restored": 0, "errors": errors, "batch_name": target["batch_name"]}

        shutil.rmtree(batch_dir, ignore_errors=True)
        return {"found": True, "restored": 0, "errors": [], "batch_name": target["batch_name"]}

    for item in items:
        orig = Path(str(item["original_path"]))
        trashed = Path(str(item["trashed_path"]))


        if not _is_inside_root(orig, root):
            errors.append(T.t("dup.error_restore_outside", path=str(orig)))
            remaining_items.append(item)
            continue
        if not trashed.exists():
            errors.append(T.t("dup.error_restore_missing", path=str(trashed)))
            remaining_items.append(item)
            continue
        if orig.exists():
            errors.append(T.t("dup.error_restore_occupied", path=str(orig)))
            remaining_items.append(item)
            continue
        try:
            orig.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(trashed), str(orig))
            restored += 1
        except OSError as exc:
            errors.append(T.t("dup.error_restore", path=str(trashed), error=exc))
            remaining_items.append(item)

    if not remaining_items:
        shutil.rmtree(batch_dir, ignore_errors=True)
        trash_root = batch_dir.parent
        if trash_root.exists() and not any(trash_root.iterdir()):
            try:
                trash_root.rmdir()
            except OSError:
                pass
    else:
        manifest_path = batch_dir / MANIFEST_FILENAME
        try:
            with manifest_path.open("w", encoding="utf-8") as handle:
                json.dump(
                    {
                        "batch_name": target["batch_name"],
                        "created_at": target.get("created_at", ""),
                        "items": remaining_items,
                    },
                    handle,
                    indent=2,
                )
        except OSError as exc:
            errors.append(T.t("dup.error_manifest", error=exc))

    return {
        "found": True,
        "restored": restored,
        "errors": errors,
        "batch_name": target["batch_name"],
    }


def empty_trash(root_dir: Path) -> Tuple[int, int]:
    trash_roots = _trash_roots(root_dir)
    if not trash_roots:
        return 0, 0
    files = [
        p
        for trash_root in trash_roots
        for p in trash_root.rglob("*")
        if p.is_file() and p.name != MANIFEST_FILENAME
    ]
    total_bytes = 0
    for p in files:
        try:
            total_bytes += p.stat().st_size
        except OSError:
            continue
    for trash_root in trash_roots:
        shutil.rmtree(trash_root)
    return len(files), total_bytes
