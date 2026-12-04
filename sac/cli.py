import argparse
import os
import platform
import sys
import webbrowser
from pathlib import Path
from typing import List, Optional

from . import __version__
from .categories import RULES_FILENAME, CategoryResolver
from .duplicates import (
    empty_trash,
    find_duplicates,
    list_trash_batches,
    resolve_duplicates,
    restore_trash_batch,
)
from .exporter import export_csv, export_html, export_json
from .finder import analyze_insights, compute_health_score, filter_files, largest_subfolders
from .formatter import (
    Style,
    format_bytes,
    format_duration,
    format_relative_age,
    format_timestamp,
    parse_human_duration_days,
    parse_human_size,
    render_bar,
    render_table,
    safe_relative_path,
    truncate_text,
    display_width,
)
from .i18n import T
from .locales import TRANSLATIONS
from .models import DuplicateGroup, FileEntry, FolderInsights, ScanReport
from .organizer import (
    clean_empty_directories,
    execute_organization,
    list_history,
    plan_batch_rename,
    plan_organization,
    undo_last_organization,
)
from .scanner import scan_directory

_YES_ANSWERS = {"д", "да", "y", "yes"}
_NO_ANSWERS = {"н", "нет", "n", "no"}


def _cli_input(prompt: str) -> str:
    print(prompt, end="")
    sys.stdout.flush()
    return input()


def _ask_yes_no(prompt: str, default: bool = False) -> bool:
    hint = T.t("cli.prompt.yes_no_hint_yes") if default else T.t("cli.prompt.yes_no_hint_no")
    answer = _cli_input(f"{prompt} {hint}: ").strip().lower()
    if not answer:
        return default
    if answer in _YES_ANSWERS:
        return True
    if answer in _NO_ANSWERS:
        return False
    return default


def _prompt_path(default_path: Path, label: Optional[str] = None) -> Path:
    label_text = label or T.t("cli.prompt.path")
    raw = _cli_input(f"{label_text} [{default_path}]: ").strip().strip('"').strip("'")
    if not raw:
        return default_path.resolve()
    return Path(raw).expanduser().resolve()


def _prompt_choice(prompt: str, options: List[str], default_idx: int = 1) -> int:
    for idx, label in enumerate(options, start=1):
        print(f"  {idx}. {label}")
    while True:
        raw = _cli_input(f"{prompt} [{default_idx}]: ").strip()
        if not raw:
            return default_idx
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            return int(raw)
        print(T.t("cli.choice.invalid"))


def _category_display(cat: str) -> str:
    translated = T.t(f"category.{cat}")

    if translated == f"category.{cat}":
        return cat
    return translated


def _print_scan_summary(report: ScanReport, style: Style, top_n: int = 10) -> None:
    print()
    print(style.heading(T.t("cli.summary.folder_title", path=str(report.root_dir))))
    print(
        T.t(
            "cli.summary.files",
            files=report.total_files,
            dirs=report.total_dirs,
            size=format_bytes(report.total_size),
            empty=len(report.empty_dirs),
            duration=format_duration(report.duration_seconds),
        )
    )

    if report.category_counts:
        print()
        print(style.accent(T.t("cli.summary.space_title")))
        rows = []
        ordered_cats = sorted(
            report.category_counts.keys(),
            key=lambda c: report.category_sizes[c],
            reverse=True,
        )
        for cat in ordered_cats:
            count = report.category_counts[cat]
            size = report.category_sizes[cat]
            share = (size / report.total_size) if report.total_size > 0 else 0.0
            rows.append(
                [
                    _category_display(cat),
                    str(count),
                    format_bytes(size),
                    f"{share * 100:5.1f}%",
                    render_bar(share, width=16),
                ]
            )
        print(
            render_table(
                [T.t("head.category"), T.t("head.files"), T.t("head.size"), T.t("head.share"), T.t("head.distribution")],
                rows,
                alignments=["left", "right", "right", "right", "left"],
            )
        )


    health = compute_health_score(report)
    print()
    print(style.accent(T.t("health.title", score=health.score, grade=health.grade)))
    for note in health.notes:
        print(f"  - {note}")

    subfolders = largest_subfolders(report)
    if subfolders:
        print()
        print(style.accent(T.t("cli.folders.title", count=len(subfolders))))
        rows = [
            [
                truncate_text(str(path.relative_to(report.root_dir)), 40),
                str(count),
                format_bytes(size),
            ]
            for path, size, count in subfolders
        ]
        print(
            render_table(
                [T.t("head.subfolder"), T.t("head.files"), T.t("head.size")],
                rows,
                alignments=["left", "right", "right"],
            )
        )

    if report.largest_files:
        print()
        print(style.accent(T.t("cli.summary.largest_title", count=min(top_n, len(report.largest_files)))))
        rows = []
        for entry in report.largest_files[:top_n]:
            rows.append(
                [
                    truncate_text(entry.name, 34),
                    _category_display(entry.category),
                    format_bytes(entry.size),
                    format_relative_age(entry.modified_time),
                ]
            )
        print(
            render_table(
                [T.t("head.file_name"), T.t("head.category"), T.t("head.size"), T.t("head.last_touched")],
                rows,
                alignments=["left", "left", "right", "left"],
            )
        )

    if report.errors:
        print()
        print(style.warning(T.t("cli.summary.errors_title", count=len(report.errors))))
        for err in report.errors[:5]:
            print(f"  - {err}")


def _print_insights(insights: FolderInsights, style: Style) -> None:
    print()
    print(style.heading(T.t("insights.title")))
    for suggestion in insights.suggestions:
        print(f"  - {suggestion}")

    if insights.temp_files:
        print()
        print(style.accent(T.t("cli.insights.temp_title")))
        rows = [
            [truncate_text(item.name, 36), format_bytes(item.size), format_relative_age(item.modified_time)]
            for item in insights.temp_files[:10]
        ]
        print(render_table([T.t("head.file_name"), T.t("head.size"), T.t("head.last_touched")], rows, ["left", "right", "left"]))


def _print_file_matches(matches: List[FileEntry], root: Path, style: Style, limit: int = 30) -> None:
    print()
    if not matches:
        print(style.warning(T.t("cli.find.no_matches")))
        return
    total_bytes = sum(item.size for item in matches)
    print(style.heading(T.t("cli.find.found", count=len(matches), size=format_bytes(total_bytes))))
    rows = [
        [
            truncate_text(item.name, 30),
            _category_display(item.category),
            format_bytes(item.size),
            format_relative_age(item.modified_time),
            truncate_text(safe_relative_path(item.path, root), 42),
        ]
        for item in matches[:limit]
    ]
    print(
        render_table(
            [T.t("head.file_name"), T.t("head.category"), T.t("head.size"), T.t("head.last_touched"), T.t("head.location")],
            rows,
            alignments=["left", "left", "right", "left", "left"],
        )
    )
    if len(matches) > limit:
        print(style.muted(T.t("cli.find.more", limit=limit, count=len(matches))))


def _print_duplicates_summary(
    groups: List[DuplicateGroup],
    style: Style,
    limit: int = 20,
) -> None:
    print()
    if not groups:
        print(style.success(T.t("cli.dup.none")))
        return

    total_wasted = sum(g.wasted_bytes for g in groups)
    total_extra_files = sum(len(g.files) - 1 for g in groups)
    print(
        style.heading(
            T.t("cli.dup.found", count=len(groups), extra=total_extra_files, size=format_bytes(total_wasted))
        )
    )
    for idx, group in enumerate(groups[:limit], start=1):
        print()
        print(
            style.accent(
                T.t(
                    "cli.dup.group",
                    n=idx,
                    copies=len(group.files),
                    size=format_bytes(group.size),
                    wasted=format_bytes(group.wasted_bytes),
                )
            )
        )
        for entry in group.files:
            print(
                f"  - {entry.path}  "
                f"({format_timestamp(entry.modified_time)}, {format_relative_age(entry.modified_time)})"
            )
    if len(groups) > limit:
        print()
        print(style.muted(T.t("cli.dup.more", count=len(groups) - limit)))


def _handle_scan(args: argparse.Namespace, style: Style) -> int:
    root = Path(args.path).resolve()
    config = Path(args.config) if args.config else None
    resolver = CategoryResolver.load_for_folder(root, explicit_config=config)
    report = scan_directory(
        root,
        include_hidden=args.hidden,
        resolver=resolver,
        top_n=args.top,
    )
    if args.with_duplicates or args.insights:
        groups, dup_errors = find_duplicates(report.files)
        report.duplicate_groups = groups
        report.errors.extend(dup_errors)

    _print_scan_summary(report, style, top_n=args.top)
    if args.insights:
        _print_insights(analyze_insights(report), style)
    if report.duplicate_groups is not None and args.with_duplicates:
        _print_duplicates_summary(report.duplicate_groups, style)

    if args.export_json:
        out = export_json(report, Path(args.export_json))
        print(style.success(T.t("cli.export.saved_json", path=str(out))))
    if args.export_csv:
        out = export_csv(report, Path(args.export_csv))
        print(style.success(T.t("cli.export.saved_csv", path=str(out))))
    if args.export_html:
        out = export_html(report, Path(args.export_html))
        print(style.success(T.t("cli.export.saved_html", path=str(out))))
    return 0


def _handle_insights(args: argparse.Namespace, style: Style) -> int:
    root = Path(args.path).resolve()
    report = scan_directory(root, include_hidden=args.hidden)
    groups, dup_errors = find_duplicates(report.files)
    report.duplicate_groups = groups
    report.errors.extend(dup_errors)
    large_bytes = parse_human_size(args.large_size)
    stale_days = parse_human_duration_days(args.stale_age)
    insights = analyze_insights(report, large_threshold_bytes=large_bytes, stale_days=stale_days)
    _print_scan_summary(report, style, top_n=5)
    _print_insights(insights, style)
    return 0


def _handle_find(args: argparse.Namespace, style: Style) -> int:
    root = Path(args.path).resolve()
    report = scan_directory(root, include_hidden=args.hidden)
    min_size = parse_human_size(args.min_size) if args.min_size else None
    max_size = parse_human_size(args.max_size) if args.max_size else None
    older_days = parse_human_duration_days(args.older_than) if args.older_than else None
    newer_days = parse_human_duration_days(args.newer_than) if args.newer_than else None

    matches = filter_files(
        report.files,
        query=args.query,
        category=args.category,
        extension=args.ext,
        min_size=min_size,
        max_size=max_size,
        older_than_days=older_days,
        newer_than_days=newer_days,
        sort_by=args.sort,
    )
    _print_file_matches(matches, root, style, limit=args.limit)
    return 0


def _handle_duplicates(args: argparse.Namespace, style: Style) -> int:
    root = Path(args.path).resolve()
    report = scan_directory(root, include_hidden=args.hidden)
    min_bytes = parse_human_size(args.min_size) if args.min_size else 1
    groups, dup_errors = find_duplicates(report.files, min_size=min_bytes)
    report.errors.extend(dup_errors)
    _print_duplicates_summary(groups, style)

    if not groups or not args.resolve:
        return 0

    preview = resolve_duplicates(
        groups,
        root_dir=root,
        keep_strategy=args.keep,
        permanent=args.permanent,
        dry_run=True,
    )
    print()
    action_label = T.t("cli.dup.action_delete") if args.permanent else T.t("cli.dup.action_trash")
    print(
        style.warning(
            T.t(
                "cli.dup.ready",
                action=action_label,
                count=preview["removed_count"],
                size=format_bytes(int(preview["reclaimed_bytes"])),
            )
        )
    )

    if not args.yes and not _ask_yes_no(T.t("cli.prompt.dup_confirm").strip(), default=False):
        print(T.t("cli.dup.cancelled"))
        return 0

    result = resolve_duplicates(
        groups,
        root_dir=root,
        keep_strategy=args.keep,
        permanent=args.permanent,
        dry_run=False,
    )
    print(
        style.success(T.t("cli.dup.done", count=result["removed_count"], size=format_bytes(int(result["reclaimed_bytes"]))))
    )
    if result["trash_folder"]:
        print(T.t("cli.dup.moved_to", path=str(result["trash_folder"])))
    for err in result["errors"]:
        print(style.error(T.t("cli.error_prefix", error=err)))
    return 0


def _handle_organize(args: argparse.Namespace, style: Style) -> int:
    root = Path(args.path).resolve()
    config = Path(args.config) if args.config else None
    resolver = CategoryResolver.load_for_folder(root, explicit_config=config)
    report = scan_directory(root, include_hidden=args.hidden, resolver=resolver)
    planned, skipped = plan_organization(
        report.files,
        root_dir=root,
        strategy=args.strategy,
        conflict_policy=args.conflict,
        top_level_only=args.top_level,
    )

    print()
    if not planned:
        print(style.success(T.t("cli.org.none")))
        return 0

    print(style.heading(T.t("cli.org.plan_title", strategy=args.strategy, count=len(planned))))
    preview_rows = []
    for op in planned[:20]:
        src_rel = safe_relative_path(Path(op.source), root)
        dst_rel = safe_relative_path(Path(op.destination), root)
        preview_rows.append([truncate_text(src_rel, 38), "->", truncate_text(dst_rel, 38)])
    print(render_table([T.t("cli.org.from"), "", T.t("cli.org.to")], preview_rows))
    if len(planned) > 20:
        print(style.muted(T.t("cli.org.more", count=len(planned) - 20)))
    if skipped:
        print(style.muted(T.t("cli.org.skipped", count=len(skipped), policy=args.conflict)))

    if not args.apply:
        print()
        print(style.warning(T.t("cli.org.preview_only")))
        return 0

    batch, errors = execute_organization(planned, root_dir=root, strategy=args.strategy)
    print()
    print(style.success(T.t("cli.org.done", count=len(batch.operations), batch=batch.batch_id)))
    for err in errors:
        print(style.error(T.t("cli.error_prefix", error=err)))
    return 0


def _handle_rename(args: argparse.Namespace, style: Style) -> int:
    root = Path(args.path).resolve()
    report = scan_directory(root, include_hidden=args.hidden)
    candidates = filter_files(
        report.files,
        query=args.query,
        category=args.category,
        extension=args.ext,
        sort_by="name",
    )
    if args.top_level:
        candidates = [entry for entry in candidates if entry.path.parent.resolve() == root]

    planned, skipped = plan_batch_rename(
        candidates,
        mode=args.mode,
        prefix=args.prefix,
        suffix=args.suffix,
        find_text=args.find,
        replace_text=args.replace,
        sequence_base=args.base_name,
    )

    print()
    if not planned:
        print(style.success(T.t("cli.rename.none")))
        return 0

    print(style.heading(T.t("cli.rename.plan_title", mode=args.mode, count=len(planned))))
    rows = [
        [
            truncate_text(Path(op.source).name, 36),
            "->",
            truncate_text(Path(op.destination).name, 36),
        ]
        for op in planned[:25]
    ]
    print(render_table([T.t("cli.rename.current"), "", T.t("cli.rename.new")], rows))
    if len(planned) > 25:
        print(style.muted(T.t("cli.rename.more", count=len(planned) - 25)))
    if skipped:
        print(style.muted(T.t("cli.rename.skipped_empty", count=len(skipped))))

    if not args.apply:
        print()
        print(style.warning(T.t("cli.rename.preview_only")))
        return 0

    batch, errors = execute_organization(planned, root_dir=root, strategy=f"rename:{args.mode}")
    print()
    print(style.success(T.t("cli.rename.done", count=len(batch.operations), batch=batch.batch_id)))
    for err in errors:
        print(style.error(T.t("cli.error_prefix", error=err)))
    return 0


def _handle_undo(args: argparse.Namespace, style: Style) -> int:
    root = Path(args.path).resolve()
    if args.list:
        batches = list_history(root)
        if not batches:
            print(T.t("cli.history.none"))
            return 0
        rows = [
            [
                str(item.get("batch_id", "")),
                str(item.get("timestamp", "")),
                str(item.get("strategy", "")),
                str(len(item.get("operations", []))),
            ]
            for item in batches
        ]
        print(
            render_table(
                [T.t("cli.history.batch_id"), T.t("cli.history.timestamp"), T.t("cli.history.action"), T.t("head.files")],
                rows,
                ["left", "left", "left", "right"],
            )
        )
        return 0

    result = undo_last_organization(root, batch_id=args.batch_id)
    if not result["found"]:
        if result["errors"]:
            for err in result["errors"]:
                print(style.error(err))
            return 1
        print(T.t("cli.history.none"))
        return 0

    print(
        style.success(
            T.t(
                "cli.history.done",
                restored=result["restored"],
                removed=result["removed_dirs"],
            )
        )
    )
    for err in result["errors"]:
        print(style.error(T.t("cli.error_prefix", error=err)))
    return 0 if not result["errors"] else 1


def _handle_trash(args: argparse.Namespace, style: Style) -> int:
    root = Path(args.path).resolve()
    if args.action == "list":
        batches = list_trash_batches(root)
        if not batches:
            print(T.t("cli.trash.none"))
            return 0
        rows = [
            [
                str(b["batch_name"]),
                str(b["created_at"] or "-"),
                str(b["file_count"]),
                format_bytes(int(b["total_size"])),
            ]
            for b in batches
        ]
        print(
            render_table(
                [T.t("cli.trash.batch"), T.t("cli.trash.created"), T.t("head.files"), T.t("head.size")],
                rows,
                ["left", "left", "right", "right"],
            )
        )
        return 0

    if args.action == "restore":
        res = restore_trash_batch(root, batch_name=args.batch)
        if not res["found"]:
            for err in res["errors"]:
                print(style.error(err))
            if not res["errors"]:
                print(T.t("cli.trash.none_restore"))
            return 1 if res["errors"] else 0
        print(style.success(T.t("cli.trash.restored", count=res["restored"], batch=res["batch_name"])))
        for err in res["errors"]:
            print(style.error(T.t("cli.error_prefix", error=err)))
        return 0 if not res["errors"] else 1

    if args.action == "empty":
        batches = list_trash_batches(root)
        if not batches:
            print(T.t("dialog.trash_empty_purge_body"))
            return 0
        if not args.yes and not _ask_yes_no(T.t("cli.prompt.trash_purge").strip(), default=False):
            print(T.t("cli.dup.cancelled"))
            return 0
        count, freed = empty_trash(root)
        print(style.success(T.t("cli.trash.empty_done", count=count, size=format_bytes(freed))))
        return 0

    return 1


def _handle_clean_empty(args: argparse.Namespace, style: Style) -> int:
    root = Path(args.path).resolve()
    report = scan_directory(root, include_hidden=args.hidden)
    if not report.empty_dirs:
        print(style.success(T.t("cli.empty.none")))
        return 0

    print(style.heading(T.t("cli.empty.found", count=len(report.empty_dirs))))
    for folder in report.empty_dirs[:25]:
        print(f"  - {folder}")
    if len(report.empty_dirs) > 25:
        print(style.muted(T.t("cli.empty.more", count=len(report.empty_dirs) - 25)))

    if not args.apply:
        print()
        print(style.warning(T.t("cli.empty.preview_only")))
        return 0

    removed, errors = clean_empty_directories(report.empty_dirs, dry_run=False)
    print(style.success(T.t("cli.empty.done", count=removed)))
    for err in errors:
        print(style.error(T.t("cli.error_prefix", error=err)))
    return 0


def _handle_rules(args: argparse.Namespace, style: Style) -> int:
    root = Path(args.path).resolve()
    rules_path = root / RULES_FILENAME
    resolver = CategoryResolver.load_for_folder(root)

    if args.add_category and args.extensions:
        resolver.add_rule(args.add_category, args.extensions)
        resolver.save_custom_rules(rules_path)
        print(style.success(T.t("cli.rules.saved", name=args.add_category, path=str(rules_path))))
        return 0

    cats = resolver.categories()
    rows = [
        [_category_display(name) if name in _BUILTIN_CATEGORIES else name, str(len(exts)), truncate_text(", ".join(sorted(exts)), 55)]
        for name, exts in sorted(cats.items())
    ]
    print(render_table([T.t("head.category"), T.t("cli.rules.types"), T.t("cli.rules.extensions")], rows, ["left", "right", "left"]))
    return 0


_BUILTIN_CATEGORIES = {
    "Documents", "Spreadsheets", "Presentations", "Images", "Videos", "Audio",
    "Archives", "Code", "Data", "Executables", "Design", "Fonts", "Other",
}


def _interactive_insights(target: Path, style: Style) -> ScanReport:
    report = scan_directory(target)
    groups, dup_errors = find_duplicates(report.files)
    report.duplicate_groups = groups
    report.errors.extend(dup_errors)
    _print_scan_summary(report, style)
    _print_insights(analyze_insights(report), style)
    return report


def _interactive_find(target: Path, style: Style) -> None:
    report = scan_directory(target)
    query = _cli_input(T.t("cli.prompt.find_query")).strip() or None
    cat_raw = _cli_input(T.t("cli.prompt.find_category")).strip() or None

    cat = _display_to_internal_category(cat_raw) if cat_raw else None
    min_raw = _cli_input(T.t("cli.prompt.find_min_size")).strip()
    older_raw = _cli_input(T.t("cli.prompt.find_older")).strip()
    min_size = parse_human_size(min_raw) if min_raw else None
    older_days = parse_human_duration_days(older_raw) if older_raw else None
    matches = filter_files(
        report.files,
        query=query,
        category=cat,
        min_size=min_size,
        older_than_days=older_days,
    )
    _print_file_matches(matches, target, style)


def _display_to_internal_category(display: str) -> str:
    display_clean = display.strip()
    for key in TRANSLATIONS[T.language]:
        if key.startswith("category.") and TRANSLATIONS[T.language][key] == display_clean:
            return key.split(".", 1)[1]
    return display_clean


def _interactive_duplicates(target: Path, style: Style) -> ScanReport:
    report = scan_directory(target)
    groups, dup_errors = find_duplicates(report.files)
    report.duplicate_groups = groups
    report.errors.extend(dup_errors)
    _print_duplicates_summary(groups, style)
    if groups and _ask_yes_no(T.t("cli.prompt.dup_confirm").strip(), default=False):
        strat_idx = _prompt_choice(
            T.t("cli.prompt.dup_keep"),
            [T.t("cli.dup_keep.newest"), T.t("cli.dup_keep.oldest"), T.t("cli.dup_keep.shortest_path")],
            default_idx=1,
        )
        strat_map = {1: "newest", 2: "oldest", 3: "shortest_path"}
        result = resolve_duplicates(
            groups,
            root_dir=target,
            keep_strategy=strat_map[strat_idx],
            permanent=False,
            dry_run=False,
        )
        print(
            style.success(
                T.t(
                    "status.dups_moved",
                    count=result["removed_count"],
                    size=format_bytes(int(result["reclaimed_bytes"])),
                )
            )
        )
    return report


def _interactive_organize(target: Path, style: Style) -> None:
    strat_idx = _prompt_choice(
        T.t("cli.prompt.org_strategy"),
        [
            T.t("cli.org_strategy.category"),
            T.t("cli.org_strategy.extension"),
            T.t("cli.org_strategy.date"),
            T.t("cli.org_strategy.category_date"),
        ],
        default_idx=1,
    )
    strat_map = {1: "category", 2: "extension", 3: "date", 4: "category_date"}
    strategy = strat_map[strat_idx]
    top_only = _ask_yes_no(T.t("cli.prompt.top_only").strip(), default=True)

    report = scan_directory(target)
    planned, _ = plan_organization(
        report.files,
        root_dir=target,
        strategy=strategy,
        conflict_policy="rename",
        top_level_only=top_only,
    )
    if not planned:
        print(style.success(T.t("cli.org.none")))
        return

    print()
    print(style.accent(T.t("cli.org.plan_title", strategy=strategy, count=len(planned))))
    rows = [
        [
            truncate_text(safe_relative_path(Path(op.source), target), 36),
            "->",
            truncate_text(safe_relative_path(Path(op.destination), target), 36),
        ]
        for op in planned[:15]
    ]
    print(render_table([T.t("cli.org.from"), "", T.t("cli.org.to")], rows))
    if len(planned) > 15:
        print(style.muted(T.t("cli.org.more", count=len(planned) - 15)))

    if _ask_yes_no(T.t("cli.prompt.org_confirm").strip(), default=False):
        batch, errors = execute_organization(planned, root_dir=target, strategy=strategy)
        print(style.success(T.t("cli.org.done", count=len(batch.operations), batch=batch.batch_id)))
        for err in errors:
            print(style.error(T.t("cli.error_prefix", error=err)))
    else:
        print(T.t("cli.dup.cancelled"))


def _interactive_rename(target: Path, style: Style) -> None:
    mode_idx = _prompt_choice(
        T.t("cli.prompt.rename_mode"),
        [
            T.t("cli.rename_mode.clean"),
            T.t("cli.rename_mode.title"),
            T.t("cli.rename_mode.lowercase"),
            T.t("cli.rename_mode.replace"),
            T.t("cli.rename_mode.affix"),
            T.t("cli.rename_mode.sequence"),
        ],
        default_idx=1,
    )
    mode_map = {1: "clean", 2: "title", 3: "lowercase", 4: "replace", 5: "affix", 6: "sequence"}
    mode = mode_map[mode_idx]

    prefix = suffix = find_text = replace_text = ""
    base_name = "Файл"
    if mode == "replace":
        find_text = _cli_input(T.t("cli.prompt.rename_find"))
        replace_text = _cli_input(T.t("cli.prompt.rename_replace"))
    elif mode == "affix":
        prefix = _cli_input(T.t("cli.prompt.rename_prefix"))
        suffix = _cli_input(T.t("cli.prompt.rename_suffix"))
    elif mode == "sequence":
        base_name = _cli_input(T.t("cli.prompt.rename_base")).strip() or "Файл"

    top_only = _ask_yes_no(T.t("cli.prompt.rename_top_only").strip(), default=True)
    report = scan_directory(target)
    candidates = [e for e in report.files if not top_only or e.path.parent.resolve() == target]

    planned, _ = plan_batch_rename(
        candidates,
        mode=mode,
        prefix=prefix,
        suffix=suffix,
        find_text=find_text,
        replace_text=replace_text,
        sequence_base=base_name,
    )
    if not planned:
        print(style.success(T.t("cli.rename.none")))
        return

    print()
    print(style.accent(T.t("cli.rename.plan_title", mode=mode, count=len(planned))))
    rows = [
        [truncate_text(Path(op.source).name, 36), "->", truncate_text(Path(op.destination).name, 36)]
        for op in planned[:15]
    ]
    print(render_table([T.t("cli.rename.current"), "", T.t("cli.rename.new")], rows))
    if len(planned) > 15:
        print(style.muted(T.t("cli.rename.more", count=len(planned) - 15)))

    if _ask_yes_no(T.t("cli.prompt.rename_confirm").strip(), default=False):
        batch, errors = execute_organization(planned, root_dir=target, strategy=f"rename:{mode}")
        print(style.success(T.t("cli.rename.done", count=len(batch.operations), batch=batch.batch_id)))
        for err in errors:
            print(style.error(T.t("cli.error_prefix", error=err)))
    else:
        print(T.t("cli.dup.cancelled"))


def _interactive_trash(target: Path, style: Style) -> None:
    batches = list_trash_batches(target)
    if not batches:
        print(T.t("cli.trash.none"))
        return
    rows = [
        [str(b["batch_name"]), str(b["created_at"] or "-"), str(b["file_count"]), format_bytes(int(b["total_size"]))]
        for b in batches
    ]
    print(render_table([T.t("cli.trash.batch"), T.t("cli.trash.created"), T.t("head.files"), T.t("head.size")], rows, ["left", "left", "right", "right"]))
    action = _prompt_choice(
        T.t("cli.prompt.trash_action"),
        [T.t("cli.trash_action.restore"), T.t("cli.trash_action.empty"), T.t("cli.trash_action.back")],
        3,
    )
    if action == 1:
        res = restore_trash_batch(target)
        print(style.success(T.t("cli.trash.restored", count=res["restored"], batch=res["batch_name"])))
        for err in res["errors"]:
            print(style.error(T.t("cli.error_prefix", error=err)))
    elif action == 2 and _ask_yes_no(T.t("cli.prompt.trash_purge").strip(), default=False):
        count, freed = empty_trash(target)
        print(style.success(T.t("cli.trash.empty_done", count=count, size=format_bytes(freed))))


def _interactive_rules(target: Path, style: Style) -> None:
    rules_path = target / RULES_FILENAME
    resolver = CategoryResolver.load_for_folder(target)
    cats = resolver.categories()
    rows = [
        [_category_display(name) if name in _BUILTIN_CATEGORIES else name, str(len(exts)), truncate_text(", ".join(sorted(exts)), 50)]
        for name, exts in sorted(cats.items())
    ]
    print(render_table([T.t("head.category"), T.t("cli.rules.types"), T.t("cli.rules.extensions")], rows, ["left", "right", "left"]))
    if _ask_yes_no(T.t("cli.prompt.rules_add").strip(), default=False):
        cat_name = _cli_input(T.t("cli.prompt.rules_name")).strip()
        raw_exts = _cli_input(T.t("cli.prompt.rules_exts")).strip()
        ext_list = [part.strip() for part in raw_exts.split(",") if part.strip()]
        resolver.add_rule(cat_name, ext_list)
        resolver.save_custom_rules(rules_path)
        print(style.success(T.t("cli.rules.saved_generic", path=str(rules_path))))


_DEVELOPER = "z01309z"


def _run_interactive(style: Style) -> int:
    print(style.heading(T.t("cli.title", version=__version__)))
    print(T.t("app.tagline"))
    print()

    target = _prompt_path(Path.cwd())
    while not target.exists() or not target.is_dir():
        print(style.error(T.t("cli.folder_not_found", path=str(target))))
        target = _prompt_path(Path.cwd())

    last_report: Optional[ScanReport] = None

    while True:
        print()
        print(style.heading(T.t("cli.menu.working_folder", path=str(target))))
        print(style.muted(T.t("cli.menu.credits", dev=_DEVELOPER)))
        print(f" 1 > {T.t('cli.menu.overview')}")
        print(f" 2 > {T.t('cli.menu.find')}")
        print(f" 3 > {T.t('cli.menu.duplicates')}")
        print(f" 4 > {T.t('cli.menu.organize')}")
        print(f" 5 > {T.t('cli.menu.rename')}")
        print(f" 6 > {T.t('cli.menu.undo')}")
        print(f" 7 > {T.t('cli.menu.trash')}")
        print(f" 8 > {T.t('cli.menu.clean_empty')}")
        print(f" 9 > {T.t('cli.menu.rules')}")
        print(f" 10 > {T.t('cli.menu.export')}")
        print(f" 11 > {T.t('cli.menu.switch')}")
        print(f" 0 > {T.t('cli.menu.exit')}")

        choice = _cli_input(T.t("cli.menu.prompt")).strip() or "1"

        try:
            if choice == "0":
                print(T.t("cli.exit"))
                return 0
            if choice == "1":
                last_report = _interactive_insights(target, style)
            elif choice == "2":
                _interactive_find(target, style)
            elif choice == "3":
                last_report = _interactive_duplicates(target, style)
            elif choice == "4":
                _interactive_organize(target, style)
                last_report = None
            elif choice == "5":
                _interactive_rename(target, style)
                last_report = None
            elif choice == "6":
                batches = list_history(target)
                if not batches:
                    print(T.t("cli.history.none"))
                    continue
                rows = [
                    [str(b.get("batch_id", "")), str(b.get("timestamp", "")), str(b.get("strategy", "")), str(len(b.get("operations", [])))]
                    for b in batches
                ]
                print(render_table(
                    [T.t("cli.history.batch_id"), T.t("cli.history.timestamp"), T.t("cli.history.action"), T.t("head.files")],
                    rows,
                    ["left", "left", "left", "right"],
                ))
                if _ask_yes_no(T.t("cli.history.undo_confirm").strip(), default=False):
                    res = undo_last_organization(target)
                    print(style.success(T.t("cli.history.done", restored=res["restored"], removed=res["removed_dirs"])))
                    last_report = None
            elif choice == "7":
                _interactive_trash(target, style)
                last_report = None
            elif choice == "8":
                report = scan_directory(target)
                if not report.empty_dirs:
                    print(style.success(T.t("cli.empty.none")))
                    continue
                print(style.accent(T.t("cli.empty.found", count=len(report.empty_dirs))))
                for folder in report.empty_dirs[:20]:
                    print(f"  - {folder}")
                if _ask_yes_no(T.t("cli.empty.confirm"), default=False):
                    removed, errors = clean_empty_directories(report.empty_dirs, dry_run=False)
                    print(style.success(T.t("cli.empty.done", count=removed)))
                    for err in errors:
                        print(style.error(T.t("cli.error_prefix", error=err)))
            elif choice == "9":
                _interactive_rules(target, style)
            elif choice == "10":
                if last_report is None or last_report.root_dir != target:
                    last_report = scan_directory(target)
                    groups, dup_errors = find_duplicates(last_report.files)
                    last_report.duplicate_groups = groups
                    last_report.errors.extend(dup_errors)
                fmt_idx = _prompt_choice(
                    T.t("cli.prompt.export_format"),
                    [T.t("cli.export_format.html"), T.t("cli.export_format.json"), T.t("cli.export_format.csv")],
                    1,
                )
                default_names = {1: "sac_report.html", 2: "sac_report.json", 3: "sac_report.csv"}
                out_raw = _cli_input(T.t("cli.prompt.export_path", default=str(target / default_names[fmt_idx]))).strip()
                out_path = Path(out_raw) if out_raw else target / default_names[fmt_idx]
                if fmt_idx == 1:
                    saved = export_html(last_report, out_path)
                elif fmt_idx == 2:
                    saved = export_json(last_report, out_path)
                else:
                    saved = export_csv(last_report, out_path)
                print(style.success(T.t("cli.export.done", path=str(saved))))
                if fmt_idx == 1 and _ask_yes_no(T.t("cli.export.open_prompt"), default=True):
                    webbrowser.open(saved.as_uri())
                    print(style.muted(T.t("cli.export.opened")))
            elif choice == "11":
                new_target = _prompt_path(target, T.t("cli.prompt.new_path"))
                if new_target.exists() and new_target.is_dir():
                    target = new_target
                    last_report = None
                else:
                    print(style.error(T.t("cli.folder_not_found", path=str(new_target))))
            else:
                print(style.warning(T.t("cli.menu.invalid")))
        except Exception as exc:
            print(style.error(T.t("cli.something_wrong", error=exc)))


def _terminal_name() -> str:
    if os.environ.get("WT_SESSION"):
        return "Windows Terminal"
    program = os.environ.get("TERM_PROGRAM", "")
    if program == "mintty":
        return "mintty (Git Bash)"
    if program == "vscode":
        return "VS Code integrated terminal"
    if program:
        return program
    if os.environ.get("ConEmuANSI"):
        return "ConEmu"
    if os.name == "nt":
        return "Windows console (conhost)"
    return os.environ.get("TERM", "POSIX terminal")


def _handle_doctor(args: argparse.Namespace, style: Style) -> int:
    tty = False
    try:
        tty = bool(sys.stdout.isatty())
    except Exception:
        tty = False
    encoding = getattr(sys.stdout, "encoding", "") or "?"

    print(style.heading(T.t("doctor.title")))
    print(f"  {T.t('doctor.python', version=platform.python_version())}")
    print(f"  {T.t('doctor.platform', platform=platform.platform())}")
    print(f"  {T.t('doctor.terminal', terminal=_terminal_name())}")
    print(f"  {T.t('doctor.interactive', value=T.t('doctor.yes') if tty else T.t('doctor.no'))}")
    print(f"  {T.t('doctor.encoding', encoding=encoding)}")
    print()
    print(f"  {T.t('doctor.sample_ltr')}")
    print()
    print(style.muted(T.t("doctor.hint")))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sac",
        description=T.t("cli.arg.description"),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"sac {__version__} — Разработчик: {_DEVELOPER}",
    )

    subparsers = parser.add_subparsers(dest="command")

    scan_p = subparsers.add_parser("scan", help=T.t("cli.arg.scan"))
    scan_p.add_argument("path", help=T.t("cli.arg.path"))
    scan_p.add_argument("--hidden", action="store_true", help=T.t("cli.arg.hidden"))
    scan_p.add_argument("--top", type=int, default=10, help="Сколько крупнейших файлов показать")
    scan_p.add_argument("--with-duplicates", action="store_true", help="Заодно найти дубликаты")
    scan_p.add_argument("--insights", action="store_true", help="Показать наблюдения о папке")
    scan_p.add_argument("--config", help="Необязательный JSON-файл со своими категориями")
    scan_p.add_argument("--export-json", help="Сохранить JSON-отчёт по пути")
    scan_p.add_argument("--export-csv", help="Сохранить список файлов (CSV) по пути")
    scan_p.add_argument("--export-html", help="Сохранить HTML-отчёт по пути")

    ins_p = subparsers.add_parser("insights", help=T.t("cli.arg.insights"))
    ins_p.add_argument("path", help=T.t("cli.arg.path"))
    ins_p.add_argument("--hidden", action="store_true", help=T.t("cli.arg.hidden"))
    ins_p.add_argument("--large-size", default="50MB", help="Порог крупного файла (например 50МБ, 1ГБ)")
    ins_p.add_argument("--stale-age", default="180d", help="Порог давно не тронутых файлов (например 90д, 6мес, 1г)")

    find_p = subparsers.add_parser("find", help=T.t("cli.arg.find"))
    find_p.add_argument("path", help=T.t("cli.arg.path"))
    find_p.add_argument("--query", help="Часть имени файла или шаблон (например *.pdf)")
    find_p.add_argument("--category", help="Фильтр по категории (например Документы, Изображения)")
    find_p.add_argument("--ext", help="Фильтр по расширению (например .pdf или pdf)")
    find_p.add_argument("--min-size", help="Минимальный размер (например 500КБ, 10МБ)")
    find_p.add_argument("--max-size", help="Максимальный размер (например 50МБ, 1ГБ)")
    find_p.add_argument("--older-than", help="Изменён не позже чем (например 30д, 6мес)")
    find_p.add_argument("--newer-than", help="Изменён не раньше чем (например 7д, 2н)")
    find_p.add_argument("--sort", choices=["size", "newest", "oldest", "name"], default="size")
    find_p.add_argument("--limit", type=int, default=30)
    find_p.add_argument("--hidden", action="store_true")

    dup_p = subparsers.add_parser("duplicates", help=T.t("cli.arg.duplicates"))
    dup_p.add_argument("path", help=T.t("cli.arg.path"))
    dup_p.add_argument("--hidden", action="store_true", help=T.t("cli.arg.hidden"))
    dup_p.add_argument("--min-size", default="1B", help="Минимальный размер файла (например 1КБ, 1МБ)")
    dup_p.add_argument("--resolve", action="store_true", help="Убрать лишние копии")
    dup_p.add_argument("--keep", choices=["newest", "oldest", "shortest_path"], default="newest")
    dup_p.add_argument("--permanent", action="store_true", help="Удалить навсегда вместо перемещения в .sac_trash")
    dup_p.add_argument("--yes", action="store_true", help="Без запроса подтверждения")

    org_p = subparsers.add_parser("organize", help=T.t("cli.arg.organize"))
    org_p.add_argument("path", help=T.t("cli.arg.path"))
    org_p.add_argument("--strategy", choices=["category", "extension", "date", "category_date"], default="category")
    org_p.add_argument("--conflict", choices=["rename", "skip", "overwrite"], default="rename")
    org_p.add_argument("--top-level", action="store_true", help="Раскладывать только файлы в самой папке (без вложенных)")
    org_p.add_argument("--hidden", action="store_true", help=T.t("cli.arg.hidden"))
    org_p.add_argument("--config", help="Необязательный JSON-файл со своими категориями")
    org_p.add_argument("--apply", action="store_true", help=T.t("cli.arg.apply"))

    ren_p = subparsers.add_parser("rename", help=T.t("cli.arg.rename"))
    ren_p.add_argument("path", help=T.t("cli.arg.path"))
    ren_p.add_argument("--mode", choices=["clean", "title", "lowercase", "replace", "affix", "sequence"], default="clean")
    ren_p.add_argument("--query", help="Переименовывать только подходящие имена")
    ren_p.add_argument("--category", help="Переименовывать только файлы этой категории")
    ren_p.add_argument("--ext", help="Переименовывать только файлы с этим расширением")
    ren_p.add_argument("--prefix", default="", help="Приставка в режиме «приставка/окончание»")
    ren_p.add_argument("--suffix", default="", help="Окончание в режиме «приставка/окончание»")
    ren_p.add_argument("--find", default="", help="Текст поиска для режима «замена»")
    ren_p.add_argument("--replace", default="", help="Текст замены для режима «замена»")
    ren_p.add_argument("--base-name", default="Файл", help="Базовое имя для нумерации")
    ren_p.add_argument("--top-level", action="store_true", help="Переименовывать только файлы верхнего уровня")
    ren_p.add_argument("--hidden", action="store_true")
    ren_p.add_argument("--apply", action="store_true", help=T.t("cli.arg.apply_rename"))

    undo_p = subparsers.add_parser("undo", help=T.t("cli.arg.undo"))
    undo_p.add_argument("path", help=T.t("cli.arg.path"))
    undo_p.add_argument("--batch-id", help="ID конкретной операции для отмены")
    undo_p.add_argument("--list", action="store_true", help="Показать список операций")

    trash_p = subparsers.add_parser("trash", help=T.t("cli.arg.trash"))
    trash_p.add_argument("path", help=T.t("cli.arg.path"))
    trash_p.add_argument("action", choices=["list", "restore", "empty"], help="Действие с корзиной")
    trash_p.add_argument("--batch", help="Имя конкретной группы корзины для восстановления")
    trash_p.add_argument("--yes", action="store_true", help="Не спрашивать подтверждение при очистке")

    empty_p = subparsers.add_parser("clean-empty", help=T.t("cli.arg.clean_empty"))
    empty_p.add_argument("path", help=T.t("cli.arg.path"))
    empty_p.add_argument("--hidden", action="store_true", help=T.t("cli.arg.hidden"))
    empty_p.add_argument("--apply", action="store_true", help=T.t("cli.arg.apply_empty"))

    rules_p = subparsers.add_parser("rules", help=T.t("cli.arg.rules"))
    rules_p.add_argument("path", help=T.t("cli.arg.path"))
    rules_p.add_argument("--add-category", help="Имя категории для добавления или обновления")
    rules_p.add_argument("--extensions", nargs="+", help="Расширения для этой категории")

    subparsers.add_parser("interactive", help=T.t("cli.arg.interactive"))
    subparsers.add_parser("doctor", help=T.t("cli.arg.doctor"))
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    style = Style()

    try:
        if args.command is None or args.command == "interactive":
            return _run_interactive(style)


        if args.command == "doctor":
            return _handle_doctor(args, style)
        if args.command == "scan":
            return _handle_scan(args, style)
        if args.command == "insights":
            return _handle_insights(args, style)
        if args.command == "find":
            return _handle_find(args, style)
        if args.command == "duplicates":
            return _handle_duplicates(args, style)
        if args.command == "organize":
            return _handle_organize(args, style)
        if args.command == "rename":
            return _handle_rename(args, style)
        if args.command == "undo":
            return _handle_undo(args, style)
        if args.command == "trash":
            return _handle_trash(args, style)
        if args.command == "clean-empty":
            return _handle_clean_empty(args, style)
        if args.command == "rules":
            return _handle_rules(args, style)
        parser.print_help()
        return 1
    except KeyboardInterrupt:
        print(T.t("cli.interrupted"))
        return 130
    except Exception as exc:
        print(style.error(T.t("cli.error_prefix", error=exc)), file=sys.stderr)
        return 1
