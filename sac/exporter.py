import csv
import html
import json
from pathlib import Path
from typing import Any, Dict, List

from .finder import analyze_insights, compute_health_score, largest_subfolders
from .formatter import format_bytes, format_duration, format_relative_age, format_timestamp
from .i18n import T, category_display_name
from .models import ScanReport


_CSV_RISK_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(value: Any) -> Any:
    if isinstance(value, str) and value.startswith(_CSV_RISK_PREFIXES):
        return "'" + value
    return value


def report_to_dict(report: ScanReport) -> Dict[str, Any]:
    insights = analyze_insights(report)
    health = compute_health_score(report, insights)
    subfolders = [
        {
            "path": str(path),
            "size_bytes": size,
            "size_human": format_bytes(size),
            "files": count,
        }
        for path, size, count in largest_subfolders(report)
    ]
    duplicates_payload: List[Dict[str, Any]] = []
    if report.duplicate_groups:
        for group in report.duplicate_groups:
            duplicates_payload.append(
                {
                    "sha256": group.file_hash,
                    "size_bytes": group.size,
                    "size_human": format_bytes(group.size),
                    "wasted_bytes": group.wasted_bytes,
                    "wasted_human": format_bytes(group.wasted_bytes),
                    "files": [str(item.path) for item in group.files],
                }
            )

    return {
        "root_dir": str(report.root_dir),
        "total_files": report.total_files,
        "total_dirs": report.total_dirs,
        "total_size_bytes": report.total_size,
        "total_size_human": format_bytes(report.total_size),
        "skipped_items": report.skipped_items,
        "duration_seconds": round(report.duration_seconds, 4),
        "insights": insights.suggestions,
        "health": {"score": health.score, "grade": health.grade, "notes": health.notes},
        "largest_subfolders": subfolders,
        "category_breakdown": [
            {
                "category": cat,
                "category_display": category_display_name(cat),
                "count": report.category_counts[cat],
                "size_bytes": report.category_sizes[cat],
                "size_human": format_bytes(report.category_sizes[cat]),
            }
            for cat in sorted(
                report.category_counts,
                key=lambda k: report.category_sizes[k],
                reverse=True,
            )
        ],
        "largest_files": [
            {
                "path": str(item.path),
                "size_bytes": item.size,
                "size_human": format_bytes(item.size),
                "category": item.category,
                "modified": format_timestamp(item.modified_time),
                "age": format_relative_age(item.modified_time),
            }
            for item in report.largest_files
        ],
        "empty_dirs": [str(p) for p in report.empty_dirs],
        "duplicates": duplicates_payload,
        "errors": report.errors,
    }


def export_json(report: ScanReport, output_path: Path) -> Path:
    dest = Path(output_path).resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("w", encoding="utf-8") as handle:
        json.dump(report_to_dict(report), handle, indent=2, ensure_ascii=False)
    return dest


def export_csv(report: ScanReport, output_path: Path) -> Path:
    dest = Path(output_path).resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    headers = [
        T.t("head.file_name"),
        T.t("head.category"),
        T.t("csv.extension"),
        T.t("csv.size_bytes"),
        T.t("head.size"),
        T.t("csv.modified"),
        T.t("head.last_touched"),
        T.t("head.location"),
    ]
    with dest.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(headers)
        for entry in sorted(report.files, key=lambda item: item.size, reverse=True):
            writer.writerow(
                [
                    _csv_safe(entry.name),
                    _csv_safe(category_display_name(entry.category)),
                    _csv_safe(entry.extension),
                    entry.size,
                    format_bytes(entry.size),
                    format_timestamp(entry.modified_time),
                    format_relative_age(entry.modified_time),
                    _csv_safe(str(entry.path)),
                ]
            )
    return dest


def export_html(report: ScanReport, output_path: Path) -> Path:
    dest = Path(output_path).resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    insights = analyze_insights(report)
    health = compute_health_score(report, insights)

    category_rows = []
    for cat in sorted(report.category_counts, key=lambda k: report.category_sizes[k], reverse=True):
        count = report.category_counts[cat]
        size = report.category_sizes[cat]
        pct = (size / report.total_size * 100.0) if report.total_size > 0 else 0.0
        category_rows.append(
            f"<tr><td>{html.escape(category_display_name(cat))}</td><td>{count}</td><td>{format_bytes(size)}</td>"
            f"<td><div class='bar-wrap'><div class='bar-fill' style='width:{pct:.1f}%'></div></div> {pct:.1f}%</td></tr>"
        )

    all_file_rows = []
    for entry in sorted(report.files, key=lambda item: item.size, reverse=True)[:250]:
        all_file_rows.append(
            f"<tr class='file-row'><td>{html.escape(entry.name)}</td><td>{html.escape(category_display_name(entry.category))}</td>"
            f"<td>{format_bytes(entry.size)}</td><td>{html.escape(format_relative_age(entry.modified_time))}</td>"
            f"<td class='path'>{html.escape(str(entry.path))}</td></tr>"
        )

    insight_items = "".join(
        f"<li>{html.escape(tip)}</li>"
        for tip in [f"{T.t('health.title', score=health.score, grade=health.grade)}"] + health.notes + insights.suggestions
    )

    subfolder_rows = []
    for path, size, count in largest_subfolders(report):
        share = (size / report.total_size * 100.0) if report.total_size > 0 else 0.0
        subfolder_rows.append(
            f"<tr><td class='path'>{html.escape(str(path.relative_to(report.root_dir)))}</td>"
            f"<td>{count}</td><td>{format_bytes(size)}</td>"
            f"<td><div class='bar-wrap'><div class='bar-fill' style='width:{share:.1f}%'></div></div> {share:.1f}%</td></tr>"
        )
    subfolder_section = ""
    if subfolder_rows:
        subfolder_section = f"""
  <section>
    <h2>{T.t('cli.folders.title', count=len(subfolder_rows))}</h2>
    <table>
      <thead><tr><th>{T.t('head.subfolder')}</th><th>{T.t('head.files')}</th><th>{T.t('head.size')}</th><th>{T.t('head.share')}</th></tr></thead>
      <tbody>{''.join(subfolder_rows)}</tbody>
    </table>
  </section>
"""

    dup_section = ""
    if report.duplicate_groups is not None:
        total_wasted = sum(g.wasted_bytes for g in report.duplicate_groups)
        dup_rows = []
        for idx, group in enumerate(report.duplicate_groups[:50], start=1):
            paths_html = "<br>".join(html.escape(str(f.path)) for f in group.files)
            dup_rows.append(
                f"<tr><td>{idx}</td><td>{len(group.files)}</td><td>{format_bytes(group.size)}</td>"
                f"<td>{format_bytes(group.wasted_bytes)}</td><td class='path'>{paths_html}</td></tr>"
            )
        dup_section = f"""
        <section>
            <h2>{T.t('html.dup_title', count=len(report.duplicate_groups), size=format_bytes(total_wasted))}</h2>
            <table>
                <thead><tr><th>#</th><th>{T.t('head.copies')}</th><th>{T.t('head.file_size')}</th><th>{T.t('html.wasted')}</th><th>{T.t('html.locations')}</th></tr></thead>
                <tbody>{''.join(dup_rows) or f'<tr><td colspan="5">{T.t("html.no_duplicates")}</td></tr>'}</tbody>
            </table>
        </section>
        """

    document = f"""<!DOCTYPE html>
<html lang="ru" dir="ltr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{T.t('html.title')} - {html.escape(str(report.root_dir))}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Tahoma, Roboto, sans-serif; margin: 0; padding: 32px; background: #f6f8fa; color: #1f2328; }}
  .container {{ max-width: 1120px; margin: 0 auto; }}
  h1 {{ margin: 0 0 6px 0; font-size: 24px; }}
  .subtitle {{ color: #59636e; margin-bottom: 24px; font-size: 14px; }}
  .cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 14px; margin-bottom: 24px; }}
  .card {{ background: #ffffff; border: 1px solid #d0d7de; border-radius: 8px; padding: 16px; }}
  .card .label {{ font-size: 12px; text-transform: uppercase; color: #59636e; letter-spacing: 0.04em; }}
  .card .value {{ font-size: 22px; font-weight: 600; margin-top: 6px; }}
  section {{ background: #ffffff; border: 1px solid #d0d7de; border-radius: 8px; padding: 20px; margin-bottom: 22px; }}
  h2 {{ margin: 0 0 14px 0; font-size: 18px; }}
  ul {{ margin: 0; padding-left: 20px; line-height: 1.7; }}
  .search-box {{ width: 100%; max-width: 380px; padding: 8px 12px; border: 1px solid #d0d7de; border-radius: 6px; font-size: 14px; margin-bottom: 14px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
  th, td {{ text-align: left; padding: 10px 12px; border-bottom: 1px solid #eaeef2; vertical-align: top; }}
  th {{ font-weight: 600; color: #59636e; background: #f6f8fa; }}
  .path {{ font-family: Consolas, Menlo, monospace; font-size: 12px; word-break: break-all; direction: ltr; text-align: left; }}
  .bar-wrap {{ display: inline-block; width: 110px; height: 8px; background: #eaeef2; border-radius: 4px; overflow: hidden; vertical-align: middle; margin-right: 8px; }}
  .bar-fill {{ height: 100%; background: #0969da; }}
</style>
</head>
<body>
<div class="container">
  <h1>{T.t('html.title')}</h1>
  <div class="subtitle">{T.t('html.folder')}: {html.escape(str(report.root_dir))} | {T.t('html.scanned_in', duration=format_duration(report.duration_seconds))}</div>
  <div class="cards">
    <div class="card"><div class="label">{T.t('stat.total_files')}</div><div class="value">{report.total_files}</div></div>
    <div class="card"><div class="label">{T.t('html.subfolders')}</div><div class="value">{report.total_dirs}</div></div>
    <div class="card"><div class="label">{T.t('stat.total_size')}</div><div class="value">{format_bytes(report.total_size)}</div></div>
    <div class="card"><div class="label">{T.t('stat.empty_folders')}</div><div class="value">{len(report.empty_dirs)}</div></div>
    <div class="card"><div class="label">{T.t('stat.health')}</div><div class="value">{health.score}/100</div></div>
  </div>
  <section>
    <h2>{T.t('html.folder_insights')}</h2>
    <ul>{insight_items}</ul>
  </section>
  <section>
    <h2>{T.t('section.storage_by_category')}</h2>
    <table>
      <thead><tr><th>{T.t('head.category')}</th><th>{T.t('head.files')}</th><th>{T.t('head.size')}</th><th>{T.t('head.share')}</th></tr></thead>
      <tbody>{''.join(category_rows) or f'<tr><td colspan="4">{T.t("html.no_files")}</td></tr>'}</tbody>
    </table>
  </section>
  {subfolder_section}
  <section>
    <h2>{T.t('html.files_overview', count=min(250, len(report.files)))}</h2>
    <input type="text" id="fileFilter" class="search-box" placeholder="{T.t('html.filter_placeholder')}">
    <table>
      <thead><tr><th>{T.t('head.file_name')}</th><th>{T.t('head.category')}</th><th>{T.t('head.size')}</th><th>{T.t('head.last_touched')}</th><th>{T.t('head.location')}</th></tr></thead>
      <tbody id="fileRows">{''.join(all_file_rows) or f'<tr><td colspan="5">{T.t("html.no_files")}</td></tr>'}</tbody>
    </table>
  </section>
  {dup_section}
</div>
<script>
  const input = document.getElementById("fileFilter");
  const rows = document.querySelectorAll("#fileRows .file-row");
  if (input) {{
    input.addEventListener("input", () => {{
      const q = input.value.trim().toLowerCase();
      rows.forEach((row) => {{
        row.style.display = row.textContent.toLowerCase().includes(q) ? "" : "none";
      }});
    }});
  }}
</script>
</body>
</html>
"""
    with dest.open("w", encoding="utf-8") as handle:
        handle.write(document)
    return dest
