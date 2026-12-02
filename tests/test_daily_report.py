"""Tests for the gate that decides which hourly run builds the day's report."""
from __future__ import annotations

import datetime as dt
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GATE = ROOT / ".github" / "scripts" / "report_due.py"

sys.path.insert(0, str(GATE.parent))
import report_due  # noqa: E402


def utc(text: str) -> dt.datetime:
    return dt.datetime.fromisoformat(text).replace(tzinfo=dt.timezone.utc)


def uy(text: str) -> dt.datetime:
    return dt.datetime.fromisoformat(text).replace(tzinfo=report_due.UY_TZ)


def report(generated: str) -> str:
    return f"<ul class=\"meta\">\n      <li>Generado: {generated} (hora de Uruguay)</li>\n</ul>"


def gate(html: str | None, now: str) -> subprocess.CompletedProcess:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "index.html"
        if html is not None:
            path.write_text(html, encoding="utf-8")
        return subprocess.run([sys.executable, str(GATE), str(path), "--now", now],
                              capture_output=True, text=True)


class ReportDueTest(unittest.TestCase):
    def test_not_due_before_half_past_five_in_uruguay(self):
        due, _ = report_due.report_due(utc("2026-12-02T08:29"), uy("2026-12-01T08:56"))
        self.assertFalse(due)

    def test_due_from_half_past_five_when_the_latest_report_is_from_yesterday(self):
        due, _ = report_due.report_due(utc("2026-12-02T08:30"), uy("2026-12-01T08:56"))
        self.assertTrue(due)

    def test_due_when_the_branch_has_no_report(self):
        due, _ = report_due.report_due(utc("2026-12-02T09:00"), None)
        self.assertTrue(due)

    def test_a_report_generated_before_half_past_five_today_is_rebuilt(self):
        due, _ = report_due.report_due(utc("2026-12-02T09:00"), uy("2026-12-02T03:10"))
        self.assertTrue(due)

    def test_later_runs_skip_once_todays_report_is_in(self):
        built = uy("2026-12-02T05:47")
        for hour in ("09:41", "14:41", "23:41"):
            with self.subTest(hour=hour):
                due, reason = report_due.report_due(utc(f"2026-12-02T{hour}"), built)
                self.assertFalse(due)
                self.assertIn("05:47", reason)

    def test_the_uruguay_day_decides_not_the_utc_day(self):
        built = uy("2026-12-02T05:47")
        due, _ = report_due.report_due(utc("2026-12-03T02:41"), built)
        self.assertFalse(due)
        due, _ = report_due.report_due(utc("2026-12-03T08:41"), built)
        self.assertTrue(due)


class GateCliTest(unittest.TestCase):
    def test_reads_the_generation_time_of_the_published_report(self):
        html = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
        generated = report_due.generated_at(html)
        self.assertEqual(generated.tzinfo, report_due.UY_TZ)
        self.assertIn(f"Generado: {generated:%Y-%m-%d %H:%M} (hora de Uruguay)", html)

    def test_skips_when_todays_report_is_in(self):
        result = gate(report("2026-12-02 08:56"), "2026-12-02T19:05:00Z")
        self.assertEqual((result.returncode, result.stdout), (0, "false\n"))
        self.assertIn("already in", result.stderr)

    def test_builds_when_the_report_is_from_yesterday(self):
        result = gate(report("2026-12-02 08:56"), "2026-12-03T08:41:00Z")
        self.assertEqual((result.returncode, result.stdout), (0, "true\n"))

    def test_builds_when_there_is_no_report(self):
        result = gate(None, "2026-12-03T08:41:00Z")
        self.assertEqual((result.returncode, result.stdout), (0, "true\n"))

    def test_fails_when_the_report_has_no_generation_time(self):
        result = gate("<html></html>", "2026-12-03T08:41:00Z")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("Generado", result.stderr)

    def test_fails_on_a_time_without_offset(self):
        result = gate(report("2026-12-02 08:56"), "2026-12-03T08:41:00")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("UTC offset", result.stderr)


if __name__ == "__main__":
    unittest.main()
