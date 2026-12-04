import fnmatch
import time
from collections import defaultdict
from pathlib import Path
from typing import List, Optional, Tuple

from .formatter import format_bytes
from .i18n import T, category_display_name
from .models import DuplicateGroup, FileEntry, FolderHealth, FolderInsights, ScanReport

TEMP_EXTENSIONS = {".tmp", ".temp", ".bak", ".old", ".crdownload", ".part", ".download"}


def is_temp_or_junk_file(entry: FileEntry) -> bool:
    if entry.name.startswith("~$"):
        return True
    if entry.extension in TEMP_EXTENSIONS:
        return True
    return False


def filter_files(
    files: List[FileEntry],
    query: Optional[str] = None,
    category: Optional[str] = None,
    extension: Optional[str] = None,
    min_size: Optional[int] = None,
    max_size: Optional[int] = None,
    older_than_days: Optional[float] = None,
    newer_than_days: Optional[float] = None,
    sort_by: str = "size",
    now: Optional[float] = None,
) -> List[FileEntry]:
    current = time.time() if now is None else now
    normalized_cat = category.strip().lower() if category else None
    normalized_ext = None
    if extension:
        cleaned = extension.strip().lower()
        normalized_ext = cleaned if cleaned.startswith(".") else f".{cleaned}"

    results: List[FileEntry] = []
    for entry in files:
        if query:
            q = query.strip().lower()
            if "*" in q or "?" in q:
                if not fnmatch.fnmatch(entry.name.lower(), q):
                    continue
            elif q not in entry.name.lower():
                continue

        if normalized_cat and entry.category.lower() != normalized_cat:
            continue

        if normalized_ext and entry.extension.lower() != normalized_ext:
            continue

        if min_size is not None and entry.size < min_size:
            continue

        if max_size is not None and entry.size > max_size:
            continue

        age_days = max(0.0, (current - entry.modified_time) / 86400.0)
        if older_than_days is not None and age_days < older_than_days:
            continue
        if newer_than_days is not None and age_days > newer_than_days:
            continue

        results.append(entry)

    if sort_by == "size":
        results.sort(key=lambda item: item.size, reverse=True)
    elif sort_by == "oldest":
        results.sort(key=lambda item: item.modified_time)
    elif sort_by == "newest":
        results.sort(key=lambda item: item.modified_time, reverse=True)
    elif sort_by == "name":
        results.sort(key=lambda item: item.name.lower())

    return results


def analyze_insights(
    report: ScanReport,
    duplicate_groups: Optional[List[DuplicateGroup]] = None,
    large_threshold_bytes: int = 50 * 1024 * 1024,
    stale_days: float = 180.0,
    now: Optional[float] = None,
) -> FolderInsights:
    current = time.time() if now is None else now
    top_category: Optional[str] = None
    top_share = 0.0

    if report.category_sizes and report.total_size > 0:
        top_category = max(report.category_sizes, key=lambda cat: report.category_sizes[cat])
        top_share = report.category_sizes[top_category] / report.total_size

    large_files = sorted(
        [f for f in report.files if f.size >= large_threshold_bytes],
        key=lambda item: item.size,
        reverse=True,
    )
    stale_files = sorted(
        [f for f in report.files if ((current - f.modified_time) / 86400.0) >= stale_days],
        key=lambda item: item.modified_time,
    )
    temp_files = sorted(
        [f for f in report.files if is_temp_or_junk_file(f)],
        key=lambda item: item.size,
        reverse=True,
    )

    groups = duplicate_groups if duplicate_groups is not None else (report.duplicate_groups or [])
    reclaimable = sum(group.wasted_bytes for group in groups)

    suggestions: List[str] = []
    if report.total_files == 0:
        suggestions.append(T.t("insight.empty_folder"))
    else:
        if top_category and top_share >= 0.45:
            cat_bytes = report.category_sizes[top_category]
            suggestions.append(
                T.t(
                    "insight.top_category",
                    category=category_display_name(top_category),
                    share=f"{top_share * 100:.1f}%",
                    size=format_bytes(cat_bytes),
                )
            )
        if groups:
            extra_count = sum(len(g.files) - 1 for g in groups)
            suggestions.append(
                T.t("insight.duplicates", count=extra_count, size=format_bytes(reclaimable))
            )
        if large_files:
            large_total = sum(item.size for item in large_files)
            suggestions.append(
                T.t(
                    "insight.large_files",
                    count=len(large_files),
                    threshold=format_bytes(large_threshold_bytes),
                    size=format_bytes(large_total),
                )
            )
        if stale_files:
            stale_total = sum(item.size for item in stale_files)
            suggestions.append(
                T.t(
                    "insight.stale_files",
                    count=len(stale_files),
                    days=int(stale_days),
                    size=format_bytes(stale_total),
                )
            )
        if temp_files:
            temp_total = sum(item.size for item in temp_files)
            suggestions.append(
                T.t("insight.temp_files", count=len(temp_files), size=format_bytes(temp_total))
            )
        if report.empty_dirs:
            suggestions.append(T.t("insight.empty_dirs", count=len(report.empty_dirs)))
        if not suggestions:
            suggestions.append(T.t("insight.healthy"))

    return FolderInsights(
        top_category=top_category,
        top_category_share=top_share,
        large_files=large_files,
        stale_files=stale_files,
        temp_files=temp_files,
        duplicate_group_count=len(groups),
        reclaimable_bytes=reclaimable,
        empty_dir_count=len(report.empty_dirs),
        suggestions=suggestions,
    )


def compute_health_score(
    report: ScanReport,
    insights: Optional[FolderInsights] = None,
    stale_days: float = 180.0,
    now: Optional[float] = None,
) -> FolderHealth:
    current = time.time() if now is None else now
    active_insights = insights if insights is not None else analyze_insights(report, stale_days=stale_days, now=current)

    if report.total_files == 0:
        return FolderHealth(
            score=100,
            grade=T.t("health.grade.excellent"),
            notes=[T.t("health.perfect")],
        )

    score = 100
    notes: List[str] = []

    if active_insights.reclaimable_bytes > 0 and report.total_size > 0:
        ratio = active_insights.reclaimable_bytes / report.total_size
        penalty = min(30, int(round(ratio * 150)))
        score -= penalty
        notes.append(T.t("health.dups", size=format_bytes(active_insights.reclaimable_bytes)))

    if active_insights.temp_files:
        temp_size = sum(item.size for item in active_insights.temp_files)
        penalty = min(15, len(active_insights.temp_files) * 2)
        score -= penalty
        notes.append(
            T.t("health.temp", count=len(active_insights.temp_files), size=format_bytes(temp_size))
        )

    if active_insights.stale_files:
        stale_size = sum(item.size for item in active_insights.stale_files)
        stale_ratio = len(active_insights.stale_files) / report.total_files
        penalty = min(20, int(round(stale_ratio * 100)))
        score -= penalty
        notes.append(
            T.t(
                "health.stale",
                count=len(active_insights.stale_files),
                days=int(stale_days),
                size=format_bytes(stale_size),
            )
        )

    if report.empty_dirs:
        penalty = min(10, len(report.empty_dirs))
        score -= penalty
        notes.append(T.t("health.empty_dirs", count=len(report.empty_dirs)))

    if report.errors:
        penalty = min(5, len(report.errors))
        score -= penalty
        notes.append(T.t("health.errors", count=len(report.errors)))

    score = max(0, min(100, score))
    if not notes:
        notes.append(T.t("health.perfect"))
    if score >= 85:
        grade = T.t("health.grade.excellent")
    elif score >= 70:
        grade = T.t("health.grade.good")
    elif score >= 50:
        grade = T.t("health.grade.fair")
    else:
        grade = T.t("health.grade.messy")

    return FolderHealth(score=score, grade=grade, notes=notes)


def largest_subfolders(
    report: ScanReport,
    top_n: int = 8,
) -> List[Tuple[Path, int, int]]:
    sizes: defaultdict = defaultdict(int)
    counts: defaultdict = defaultdict(int)
    for entry in report.files:
        try:
            rel = entry.path.parent.relative_to(report.root_dir)
        except ValueError:
            continue
        if not rel.parts:
            continue
        top = report.root_dir / rel.parts[0]
        sizes[top] += entry.size
        counts[top] += 1

    ordered = sorted(sizes.items(), key=lambda kv: kv[1], reverse=True)[:top_n]
    return [(path, size, counts[path]) for path, size in ordered]
