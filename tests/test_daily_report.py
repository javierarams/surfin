"""Tests for the daily report's schedule and the gate that decides which run builds it."""
from __future__ import annotations

import datetime as dt
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GATE = ROOT / ".github" / "scripts" / "report_due.py"
WORKFLOW = ROOT / ".github" / "workflows" / "daily-report.yml"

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


def cron_field(field: str, low: int, high: int) -> set[int]:
    values: set[int] = set()
    for part in field.split(","):
        spec, _, step = part.partition("/")
        if spec == "*":
            start, end = low, high
        elif "-" in spec:
            start, end = (int(n) for n in spec.split("-"))
        else:
            start = end = int(spec)
        values.update(range(start, end + 1, int(step or 1)))
    return values


def scheduled_minutes_utc() -> set[int]:
    """Minutes of the UTC day on which the workflow's daily schedule fires."""
    crons = re.findall(r'^\s*- cron: "([^"]+)"', WORKFLOW.read_text(encoding="utf-8"), re.M)
    minutes: set[int] = set()
    for cron in crons:
        minute, hour, day, month, weekday = cron.split()
        if (day, month, weekday) != ("*", "*", "*"):
            raise AssertionError(f"not a daily schedule: {cron}")
        minutes.update(h * 60 + m for h in cron_field(hour, 0, 23) for m in cron_field(minute, 0, 59))
    return minutes


class ScheduleTest(unittest.TestCase):
    def setUp(self):
        self.minutes = scheduled_minutes_utc()

    def test_fires_at_least_every_ten_minutes_from_half_past_five_to_noon_in_uruguay(self):
        day = dt.date(2026, 12, 5)
        start = dt.datetime.combine(day, report_due.NOT_BEFORE, tzinfo=report_due.UY_TZ)
        end = dt.datetime.combine(day, dt.time(12, 0), tzinfo=report_due.UY_TZ)
        fires = sorted(t for t in (dt.datetime.combine(day, dt.time(), tzinfo=dt.timezone.utc)
                                   + dt.timedelta(minutes=m) for m in self.minutes)
                       if start <= t <= end)
        self.assertTrue(fires)
        gaps = [b - a for a, b in zip([start, *fires], [*fires, end])]
        self.assertLessEqual(max(gaps), dt.timedelta(minutes=10))

    def test_fires_every_hour_of_the_day(self):
        self.assertEqual({m // 60 for m in self.minutes}, set(range(24)))

    def test_avoids_the_top_of_the_hour(self):
        self.assertFalse({m for m in self.minutes if m % 60 in (0, 59, 1)})


if __name__ == "__main__":
    unittest.main()
