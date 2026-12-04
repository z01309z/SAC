import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from sac.categories import RULES_FILENAME, CategoryResolver
from sac.cli import main as cli_main
from sac.duplicates import (
    MANIFEST_FILENAME,
    empty_trash,
    find_duplicates,
    list_trash_batches,
    resolve_duplicates,
    restore_trash_batch,
)
from sac.exporter import export_csv, export_html, export_json
from sac.finder import analyze_insights, compute_health_score, filter_files, largest_subfolders
from sac.formatter import (
    format_bytes,
    format_relative_age,
    parse_human_duration_days,
    parse_human_size,
    render_table,
)
from sac.i18n import T, Translator, normalize_language, set_language
from sac.organizer import (
    clean_empty_directories,
    execute_organization,
    list_history,
    plan_batch_rename,
    plan_organization,
    undo_last_organization,
)
from sac.scanner import scan_directory


class TestSmartFileOrganizer(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _create_file(self, rel_path: str, content: bytes, mtime: float | None = None) -> Path:
        target = self.root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        if mtime is not None:
            os.utime(target, (mtime, mtime))
        return target

    def test_category_resolver_and_folder_rules(self) -> None:
        resolver = CategoryResolver()
        self.assertEqual(resolver.resolve(".pdf"), "Documents")
        self.assertEqual(resolver.resolve("PNG"), "Images")
        self.assertEqual(resolver.resolve(".unknownext"), "Other")

        resolver.add_rule("3DPrint", [".gcode", "stl"])
        resolver.save_custom_rules(self.root / RULES_FILENAME)
        loaded = CategoryResolver.load_for_folder(self.root)
        self.assertEqual(loaded.resolve(".gcode"), "3DPrint")
        self.assertEqual(loaded.resolve(".stl"), "3DPrint")

    def test_human_parsing_and_formatting(self) -> None:
        self.assertEqual(format_bytes(512), "512 Б")
        self.assertEqual(format_bytes(2048), "2.00 КБ")
        self.assertEqual(parse_human_size("10MB"), 10 * 1024 * 1024)
        self.assertEqual(parse_human_size("1.5 KB"), 1536)
        self.assertEqual(parse_human_size("10МБ"), 10 * 1024 * 1024)
        self.assertEqual(parse_human_duration_days("2w"), 14.0)
        self.assertEqual(parse_human_duration_days("6m"), 180.0)
        self.assertEqual(parse_human_duration_days("2н"), 14.0)
        now = 1_700_000_000.0
        self.assertEqual(format_relative_age(now - 3600, now=now), "1 час назад")
        self.assertEqual(format_relative_age(now - 86400 * 5, now=now), "5 дней назад")
        table = render_table(["Name", "Size"], [["a.txt", "10 Б"]], ["left", "right"])
        self.assertIn("a.txt", table)

    def test_scanner_counts_and_empty_dirs(self) -> None:
        self._create_file("notes.txt", b"hello world")
        self._create_file("sub/photo.jpg", b"1234567890")
        self._create_file(".hidden_file", b"secret")
        (self.root / "empty_folder" / "nested_empty").mkdir(parents=True)

        report = scan_directory(self.root)
        self.assertEqual(report.total_files, 2)
        self.assertEqual(report.total_size, 21)
        self.assertEqual(report.category_counts["Documents"], 1)
        self.assertEqual(report.category_counts["Images"], 1)
        self.assertIn(self.root / "empty_folder" / "nested_empty", report.empty_dirs)

        report_with_hidden = scan_directory(self.root, include_hidden=True)
        self.assertEqual(report_with_hidden.total_files, 3)

    def test_finder_filters_and_insights(self) -> None:
        now = time.time()
        self._create_file("report_final.pdf", b"A" * 2048, mtime=now - 200 * 86400)
        self._create_file("draft.tmp", b"B" * 100, mtime=now - 2 * 86400)
        self._create_file("photo.png", b"C" * 512, mtime=now - 10 * 86400)

        report = scan_directory(self.root)
        pdfs = filter_files(report.files, query="*.pdf", min_size=1024, older_than_days=100)
        self.assertEqual(len(pdfs), 1)
        self.assertEqual(pdfs[0].name, "report_final.pdf")

        insights = analyze_insights(report, large_threshold_bytes=1024, stale_days=180, now=now)
        self.assertEqual(len(insights.large_files), 1)
        self.assertEqual(len(insights.stale_files), 1)
        self.assertEqual(len(insights.temp_files), 1)
        self.assertTrue(len(insights.suggestions) >= 2)

    def test_duplicate_detection_trash_and_restore(self) -> None:
        payload = b"A" * 200000
        self._create_file("a/report.pdf", payload, mtime=1000.0)
        self._create_file("b/report_copy.pdf", payload, mtime=2000.0)
        self._create_file("c/unique.pdf", b"B" * 200000, mtime=1500.0)

        report = scan_directory(self.root)
        groups, errors = find_duplicates(report.files)
        self.assertEqual(errors, [])
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0].wasted_bytes, 200000)

        res = resolve_duplicates(groups, self.root, keep_strategy="newest", permanent=False, dry_run=False)
        self.assertEqual(res["removed_count"], 1)
        self.assertTrue((self.root / "b/report_copy.pdf").exists())
        self.assertFalse((self.root / "a/report.pdf").exists())

        batches = list_trash_batches(self.root)
        self.assertEqual(len(batches), 1)
        restored = restore_trash_batch(self.root)
        self.assertEqual(restored["restored"], 1)
        self.assertTrue((self.root / "a/report.pdf").exists())

        resolve_duplicates(groups, self.root, keep_strategy="newest", permanent=False, dry_run=False)
        count, freed = empty_trash(self.root)
        self.assertEqual(count, 1)
        self.assertEqual(freed, 200000)

    def test_organize_nested_date_dirs_and_undo(self) -> None:
        fixed_ts = 1_700_000_000.0
        self._create_file("one/sample.txt", b"first", mtime=fixed_ts)
        self._create_file("two/sample.txt", b"second", mtime=fixed_ts)
        self._create_file("pic.png", b"img", mtime=fixed_ts)

        report = scan_directory(self.root)
        planned, skipped = plan_organization(report.files, self.root, strategy="date", conflict_policy="rename")
        self.assertEqual(skipped, [])
        self.assertEqual(len(planned), 3)

        batch, errors = execute_organization(planned, self.root, strategy="date")
        self.assertEqual(errors, [])
        self.assertEqual(len(batch.operations), 3)

        undo_res = undo_last_organization(self.root)
        self.assertTrue(undo_res["found"])
        self.assertEqual(undo_res["restored"], 3)
        self.assertEqual(undo_res["errors"], [])
        self.assertTrue((self.root / "one/sample.txt").exists())
        self.assertTrue((self.root / "two/sample.txt").exists())
        self.assertTrue((self.root / "pic.png").exists())
        self.assertFalse((self.root / "2023").exists())

    def test_batch_rename_and_undo(self) -> None:
        self._create_file("Copy of my_photo__01 (1).jpg", b"123")
        self._create_file("another.draft_file.txt", b"456")

        report = scan_directory(self.root)
        planned, skipped = plan_batch_rename(report.files, mode="clean")
        self.assertEqual(skipped, [])
        self.assertEqual(len(planned), 2)

        batch, errors = execute_organization(planned, self.root, strategy="rename:clean")
        self.assertEqual(errors, [])
        self.assertTrue((self.root / "my photo 01.jpg").exists())
        self.assertTrue((self.root / "another draft file.txt").exists())

        undo_res = undo_last_organization(self.root, batch_id=batch.batch_id)
        self.assertEqual(undo_res["restored"], 2)
        self.assertTrue((self.root / "Copy of my_photo__01 (1).jpg").exists())
        self.assertTrue((self.root / "another.draft_file.txt").exists())

    def test_clean_empty_and_exporters(self) -> None:
        (self.root / "a" / "b").mkdir(parents=True)
        self._create_file("keep/file.py", b"print('ok')")

        report = scan_directory(self.root)
        removed, errors = clean_empty_directories(report.empty_dirs, dry_run=False)
        self.assertEqual(errors, [])
        self.assertEqual(removed, 1)
        self.assertFalse((self.root / "a" / "b").exists())

        json_path = export_json(report, self.root / "out" / "report.json")
        csv_path = export_csv(report, self.root / "out" / "report.csv")
        html_path = export_html(report, self.root / "out" / "report.html")

        self.assertTrue(json_path.exists())
        self.assertTrue(csv_path.exists())
        self.assertTrue(html_path.exists())
        parsed = json.loads(json_path.read_text(encoding="utf-8"))
        self.assertEqual(parsed["total_files"], 1)
        self.assertIn("insights", parsed)

    def test_cli_subcommands_end_to_end(self) -> None:
        self._create_file("doc_one (1).pdf", b"pdf-data")
        self.assertEqual(cli_main(["scan", str(self.root), "--insights"]), 0)
        self.assertEqual(cli_main(["insights", str(self.root)]), 0)
        self.assertEqual(cli_main(["find", str(self.root), "--ext", "pdf"]), 0)
        self.assertEqual(cli_main(["rules", str(self.root), "--add-category", "Receipts", "--extensions", ".rcpt"]), 0)
        self.assertEqual(cli_main(["rename", str(self.root), "--mode", "clean", "--apply"]), 0)
        self.assertTrue((self.root / "doc one.pdf").exists())
        self.assertEqual(cli_main(["organize", str(self.root), "--strategy", "category", "--apply"]), 0)
        self.assertTrue((self.root / "Документы" / "doc one.pdf").exists())
        self.assertEqual(len(list_history(self.root)), 2)
        self.assertEqual(cli_main(["undo", str(self.root)]), 0)
        self.assertEqual(cli_main(["undo", str(self.root)]), 0)
        self.assertTrue((self.root / "doc_one (1).pdf").exists())

    def test_gui_subcommand_removed(self) -> None:
        from sac.cli import build_parser

        with self.assertRaises(SystemExit):
            build_parser().parse_args(["gui", "/tmp"])

        with self.assertRaises(ModuleNotFoundError):
            __import__("sac.gui")

    def test_interactive_flow_russian(self) -> None:
        import io
        from contextlib import redirect_stdout
        from unittest import mock

        from sac.cli import _run_interactive
        from sac.formatter import Style

        self._create_file("doc.pdf", b"hello")
        inputs = iter([str(self.root), "1", "0"])
        buffer = io.StringIO()
        with mock.patch("builtins.input", lambda *a, **k: next(inputs)), redirect_stdout(buffer):
            code = _run_interactive(Style(enabled=False))
        out = buffer.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("Спокойный помощник для порядка в папках", out)
        self.assertIn("Разработчик: z01309z", out)
        self.assertIn("Обзор папки", out)
        self.assertIn("Готово! Хорошего дня.", out)


class TestI18nAndParsing(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.settings_dir = tempfile.TemporaryDirectory()
        os.environ["SAC_SETTINGS"] = str(Path(self.settings_dir.name) / "settings.json")
        set_language("ru")

    def tearDown(self) -> None:
        set_language("ru")
        os.environ.pop("SAC_SETTINGS", None)
        self.temp_dir.cleanup()
        self.settings_dir.cleanup()

    def test_translator_basics_and_fallback(self) -> None:
        tr = Translator("ru")
        self.assertEqual(tr.t("stat.total_files"), "Всего файлов")

        legacy = Translator("en")
        self.assertEqual(legacy.language, "ru")
        self.assertEqual(legacy.t("stat.total_files"), "Всего файлов")
        self.assertEqual(legacy.t("nonexistent.key"), "nonexistent.key")
        fallback = Translator("xx")
        self.assertEqual(fallback.language, "ru")
        self.assertEqual(tr.t("cli.export.done", path="/x"), "Отчёт готов: /x")

    def test_normalize_language_aliases(self) -> None:
        self.assertEqual(normalize_language("RU"), "ru")
        self.assertEqual(normalize_language("ru_RU"), "ru")
        self.assertEqual(normalize_language("fr"), "ru")
        self.assertEqual(normalize_language("zh"), "ru")
        self.assertEqual(normalize_language(""), "ru")

    def test_size_and_duration_parsing(self) -> None:
        self.assertEqual(parse_human_size("10MB"), 10 * 1024 * 1024)
        self.assertEqual(parse_human_duration_days("2w"), 14.0)

    def test_relative_age_and_errors(self) -> None:
        now = 1_700_000_000.0
        self.assertEqual(format_relative_age(now - 120, now=now), "2 минуты назад")
        self.assertEqual(format_relative_age(now - 86400, now=now), "вчера")
        self.assertEqual(format_relative_age(now - 86400 * 21, now=now), "21 день назад")
        self.assertEqual(format_relative_age(now - 86400 * 11, now=now), "11 дней назад")
        with self.assertRaises(ValueError):
            parse_human_size("xyz")

    def test_display_width_and_table_alignment(self) -> None:
        from sac.platformtools import display_width

        self.assertEqual(display_width("abc"), 3)
        self.assertEqual(display_width("日本"), 4)
        self.assertEqual(display_width("cafe\u0301"), 4)
        table = render_table(["Name", "Size"], [["a.txt", "10 B"], ["日本.png", "2 B"]], ["left", "right"])
        lines = table.splitlines()
        self.assertEqual(len(lines[0]), len(lines[1]))
        self.assertEqual(len(lines[1]), len(lines[2]))

    def test_insights_localized(self) -> None:
        root = Path(self.temp_dir.name)
        (root / "a.txt").write_bytes(b"x" * 2048)
        report = scan_directory(root)
        insights_ru = analyze_insights(report)
        self.assertTrue(any("всего места" in s for s in insights_ru.suggestions))

    def test_trash_restore_without_manifest_is_safe(self) -> None:
        root = Path(self.temp_dir.name)
        payload = Path("payload.bin")
        (root / payload).write_bytes(b"important data")
        batch_dir = root / ".sac_trash" / "20260101_000000"
        batch_dir.mkdir(parents=True)
        trashed_file = batch_dir / payload
        trashed_file.write_bytes(b"important data")


        res = restore_trash_batch(root)
        self.assertEqual(res["restored"], 0)
        self.assertTrue(trashed_file.exists(), "trashed file was deleted without a manifest!")
        self.assertTrue(any("манифест" in err.lower() for err in res["errors"]))


        (batch_dir / MANIFEST_FILENAME).write_text("{ not valid json", encoding="utf-8")
        res = restore_trash_batch(root)
        self.assertEqual(res["restored"], 0)
        self.assertTrue(trashed_file.exists())
        self.assertTrue(trashed_file.read_bytes() == b"important data")

    def test_exports_russian_and_unicode_names(self) -> None:
        root = Path(self.temp_dir.name)
        (root / "doc.pdf").write_bytes(b"pdf")

        (root / "café résumé.pdf").write_bytes(b"pdf2")
        report = scan_directory(root)

        html_path = export_html(report, root / "report.html")
        html_text = html_path.read_text(encoding="utf-8")
        self.assertIn('dir="ltr"', html_text)
        self.assertIn('lang="ru"', html_text)
        self.assertIn("Всего файлов", html_text)
        self.assertIn("Документы", html_text)
        self.assertIn("café résumé.pdf", html_text)

        csv_path = export_csv(report, root / "report.csv")
        csv_text = csv_path.read_text(encoding="utf-8-sig")
        self.assertIn("Категория", csv_text)
        self.assertIn("café résumé.pdf", csv_text)

        json_path = export_json(report, root / "report.json")
        data = json.loads(json_path.read_text(encoding="utf-8"))
        self.assertEqual(data["category_breakdown"][0]["category"], "Documents")
        self.assertEqual(data["category_breakdown"][0]["category_display"], "Документы")


class TestCliDisplay(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.settings_dir = tempfile.TemporaryDirectory()
        os.environ["SAC_SETTINGS"] = str(Path(self.settings_dir.name) / "settings.json")
        set_language("ru")

    def tearDown(self) -> None:
        set_language("ru")
        os.environ.pop("SAC_SETTINGS", None)
        self.temp_dir.cleanup()
        self.settings_dir.cleanup()

    def test_startup_banner_and_menu_credits(self) -> None:
        import io
        from contextlib import redirect_stdout
        from unittest import mock

        from sac.cli import _run_interactive
        from sac.formatter import Style

        root = Path(self.temp_dir.name)
        (root / "note.txt").write_bytes(b"hi")
        inputs = iter([str(root), "0"])
        buffer = io.StringIO()
        with mock.patch("builtins.input", lambda *a, **k: next(inputs)), redirect_stdout(buffer):
            code = _run_interactive(Style(enabled=False))
        out = buffer.getvalue()
        self.assertEqual(code, 0)

        self.assertIn("z01309z", out)
        self.assertIn("Разработчик: z01309z", out)

    def test_banner_removed(self) -> None:
        from sac import cli

        self.assertFalse(hasattr(cli, "_print_banner"))

    def test_doctor_command(self) -> None:
        import io
        from contextlib import redirect_stdout

        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = cli_main(["doctor"])
        out = buffer.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("Проверка окружения", out)
        self.assertIn("Python:", out)
        self.assertIn("Терминал:", out)
        self.assertIn("Образец (латиница):", out)
        self.assertNotIn("Arabic", out)

    def test_version_flag_shows_credits(self) -> None:
        import io
        from contextlib import redirect_stdout

        buffer = io.StringIO()
        with self.assertRaises(SystemExit) as exited, redirect_stdout(buffer):
            cli_main(["--version"])
        self.assertEqual(exited.exception.code, 0)
        self.assertIn("z01309z", buffer.getvalue())
        self.assertIn("1.0", buffer.getvalue())


class TestSecurityHardening(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.settings_dir = tempfile.TemporaryDirectory()
        os.environ["SAC_SETTINGS"] = str(Path(self.settings_dir.name) / "settings.json")
        self.root = Path(self.temp_dir.name)

    def tearDown(self) -> None:
        os.environ.pop("SAC_SETTINGS", None)
        self.temp_dir.cleanup()
        self.settings_dir.cleanup()

    def _create_file(self, rel_path: str, content: bytes) -> Path:
        target = self.root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        return target

    def test_style_is_always_plain_text(self) -> None:
        from sac.formatter import Style

        style = Style()
        self.assertFalse(style.enabled)
        for text in ["hello", "· fancy · ╔═╗"]:
            self.assertEqual(style.heading(text), text)
            self.assertEqual(style.success(text), text)
            self.assertEqual(style.error(text), text)
            self.assertEqual(style.warning(text), text)
            self.assertEqual(style.muted(text), text)
            self.assertEqual(style.accent(text), text)

    def test_interactive_output_has_no_ansi_escapes(self) -> None:
        import io
        from contextlib import redirect_stdout
        from unittest import mock

        from sac.cli import _run_interactive
        from sac.formatter import Style

        self._create_file("note.txt", b"hi")
        inputs = iter([str(self.root), "1", "0"])
        buffer = io.StringIO()
        with mock.patch("builtins.input", lambda *a, **k: next(inputs)), redirect_stdout(buffer):
            code = _run_interactive(Style())
        self.assertEqual(code, 0)
        out = buffer.getvalue()
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\033", out)

    def test_csv_formula_injection_is_neutralized(self) -> None:
        self._create_file("=SUM(A1).txt", b"x")
        self._create_file("+SUM(A1).txt", b"x")
        self._create_file("@cmd.txt", b"x")
        self._create_file("normal name.txt", b"x")
        self._create_file("2+2 = fun.txt", b"x")
        report = scan_directory(self.root)
        csv_path = export_csv(report, self.root / "report.csv")
        text = csv_path.read_text(encoding="utf-8-sig")
        self.assertIn("'=SUM(A1).txt", text)
        self.assertIn("'+SUM(A1).txt", text)
        self.assertIn("'@cmd.txt", text)
        self.assertNotIn('"=SUM', text)
        self.assertIn("normal name.txt", text)
        self.assertIn("2+2 = fun.txt", text)

    def test_restore_refuses_paths_outside_root(self) -> None:
        outside = Path(self.temp_dir.name + "_outside")
        outside_file = outside / "stolen.txt"
        outside.mkdir(exist_ok=True)

        batch = self.root / ".sac_trash" / "20260101_000000"
        batch.mkdir(parents=True)
        payload = batch / "payload.bin"
        payload.write_bytes(b"data")
        manifest = {
            "batch_name": "20260101_000000",
            "items": [{"original_path": str(outside_file), "trashed_path": str(payload)}],
        }
        (batch / MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")

        res = restore_trash_batch(self.root)
        self.assertEqual(res["restored"], 0)
        self.assertTrue(payload.exists(), "trashed payload must stay put")
        self.assertFalse(outside_file.exists(), "no file may land outside the working folder")
        self.assertTrue(any("outside" in err.lower() for err in res["errors"]))
        outside.rmdir()

    def test_undo_refuses_paths_outside_root(self) -> None:
        outside = Path(self.temp_dir.name + "_outside2")
        outside.mkdir(exist_ok=True)
        self._create_file("doc.txt", b"moved content")

        history = [
            {
                "batch_id": "badbatch01",
                "timestamp": "2026-01-01T00:00:00",
                "root_dir": str(self.root),
                "strategy": "category",
                "created_dirs": [str(outside / "empty_child")],
                "operations": [
                    {"source": str(outside / "sneaky.bin"), "destination": str(self.root / "doc.txt"), "size": 12}
                ],
            }
        ]
        (self.root / ".sac_history.json").write_text(json.dumps(history), encoding="utf-8")

        res = undo_last_organization(self.root)
        self.assertEqual(res["restored"], 0)
        self.assertTrue((self.root / "doc.txt").exists(), "file must stay inside the folder")
        self.assertFalse((outside / "sneaky.bin").exists())
        self.assertTrue(any("outside" in err.lower() for err in res["errors"]))
        outside.rmdir()

    def test_category_name_rejects_path_tricks(self) -> None:
        resolver = CategoryResolver()
        for bad in ["../evil", "a/b", "a\\b", "c:drive", "..", "."]:
            with self.assertRaises(ValueError):
                resolver.add_rule(bad, [".x"])

        rules = self.root / RULES_FILENAME
        rules.write_text(json.dumps({"../escape": [".weird"]}), encoding="utf-8")
        with self.assertRaises(ValueError):
            CategoryResolver.load_for_folder(self.root)

        resolver.add_rule("Invoices", [".inv"])
        self.assertEqual(resolver.resolve(".inv"), "Invoices")


class TestSacV2Features(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.settings_dir = tempfile.TemporaryDirectory()
        os.environ["SAC_SETTINGS"] = str(Path(self.settings_dir.name) / "settings.json")
        self.root = Path(self.temp_dir.name)

    def tearDown(self) -> None:
        os.environ.pop("SAC_SETTINGS", None)
        self.temp_dir.cleanup()
        self.settings_dir.cleanup()

    def _create_file(self, rel_path: str, content: bytes) -> Path:
        target = self.root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        return target


    def test_legacy_history_is_loaded_and_migrated(self) -> None:
        moved = self._create_file("moved/deep.txt", b"content")
        legacy_history = [
            {
                "batch_id": "legacyabc1",
                "timestamp": "2026-01-01T00:00:00",
                "root_dir": str(self.root),
                "strategy": "category",
                "created_dirs": [str(moved.parent)],
                "operations": [
                    {"source": str(self.root / "deep.txt"), "destination": str(moved), "size": 7}
                ],
            }
        ]
        (self.root / ".sfd_history.json").write_text(json.dumps(legacy_history), encoding="utf-8")

        res = undo_last_organization(self.root)
        self.assertEqual(res["restored"], 1)
        self.assertTrue((self.root / "deep.txt").exists())
        self.assertFalse(moved.exists())

        self.assertFalse((self.root / ".sfd_history.json").exists())
        self.assertTrue((self.root / ".sac_history.json").exists())
        self.assertEqual(list_history(self.root), [])

    def test_legacy_trash_is_listed_restored_and_emptied(self) -> None:
        payload = self.root / ".sfd_trash" / "20260101_000000" / "thing.txt"
        payload.parent.mkdir(parents=True)
        payload.write_bytes(b"trash data")
        manifest = {
            "batch_name": "20260101_000000",
            "items": [
                {"original_path": str(self.root / "thing.txt"), "trashed_path": str(payload), "size": 10}
            ],
        }
        (payload.parent / MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")

        batches = list_trash_batches(self.root)
        self.assertEqual(len(batches), 1, "legacy .sfd_trash must still be listed")
        res = restore_trash_batch(self.root)
        self.assertEqual(res["restored"], 1)
        self.assertTrue((self.root / "thing.txt").exists())


        again = self.root / ".sfd_trash" / "b2" / "x.bin"
        again.parent.mkdir(parents=True)
        again.write_bytes(b"y")
        count, freed = empty_trash(self.root)
        self.assertEqual(count, 1)
        self.assertFalse(self.root.joinpath(".sfd_trash").exists())

    def test_legacy_rules_are_loaded(self) -> None:
        (self.root / ".sfd_rules.json").write_text(json.dumps({"Invoices": [".inv"]}), encoding="utf-8")
        resolver = CategoryResolver.load_for_folder(self.root)
        self.assertEqual(resolver.resolve(".inv"), "Invoices")


    def _scan_with_duplicates(self) -> "ScanReport":
        from sac.models import ScanReport as _SR

        report = scan_directory(self.root)
        groups, _ = find_duplicates(report.files)
        report.duplicate_groups = groups
        return report

    def test_healthy_folder_scores_high(self) -> None:
        self._create_file("report.txt", b"fresh content")
        report = self._scan_with_duplicates()
        health = compute_health_score(report)
        self.assertGreaterEqual(health.score, 85)
        self.assertEqual(health.grade, "отличное")
        self.assertTrue(any("отлично" in note for note in health.notes))

    def test_clutter_lower_the_score(self) -> None:
        for name in ("a.bin", "b.bin", "c.bin"):
            self._create_file(name, b"identical payload")
        self._create_file("leftover.tmp", b"junk")
        (self.root / "empty_one").mkdir()
        report = self._scan_with_duplicates()
        health = compute_health_score(report)
        self.assertLess(health.score, 85, "clutter must lower the score")
        self.assertGreater(len(health.notes), 1)
        joined = " ".join(health.notes).lower()
        self.assertIn("дубликаты", joined)
        self.assertIn("временных", joined)
        self.assertIn("пустых папок", joined)


    def test_largest_subfolders_order_and_attribution(self) -> None:
        self._create_file("small/one.txt", b"a")
        self._create_file("big/a.txt", b"x" * 10)
        self._create_file("big/b.txt", b"y" * 10)
        self._create_file("rootfile.txt", b"z")
        report = scan_directory(self.root)
        subs = largest_subfolders(report)
        self.assertEqual(len(subs), 2)
        first_path, first_size, first_count = subs[0]
        self.assertEqual(first_path, self.root / "big")
        self.assertEqual(first_size, 20)
        self.assertEqual(first_count, 2)
        self.assertEqual(subs[1][2], 1)

    def test_overview_and_exports_show_the_new_sections(self) -> None:
        import io
        from contextlib import redirect_stdout

        from sac.cli import _print_scan_summary
        from sac.formatter import Style
        from sac.exporter import export_html, export_json

        self._create_file("stuff/one.txt", b"data")
        report = scan_directory(self.root)
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            _print_scan_summary(report, Style(), top_n=5)
        out = buffer.getvalue()
        self.assertIn("Здоровье папки:", out)
        self.assertIn("Самые большие подпапки", out)


        data = json.loads(export_json(report, self.root / "r.json").read_text(encoding="utf-8"))
        self.assertIn("health", data)
        self.assertIn("largest_subfolders", data)
        self.assertEqual(data["health"]["grade"], "отличное")


        html_path = export_html(report, self.root / "r.html")
        html_text = html_path.read_text(encoding="utf-8")
        self.assertIn("Здоровье папки", html_text)
        self.assertIn("Самые большие подпапки", html_text)


if __name__ == "__main__":
    unittest.main()
