#!/usr/bin/env python3
"""Decide whether a scheduled run of the daily report should build it.

The report is due every day from 05:30 Uruguay time until the branch holds a report generated
at or after 05:30 that day. The generation time is the "Generado:" line generate_html.py writes.

Usage:
    python3 report_due.py docs/index.html

Prints "true" or "false" on stdout and the reason on stderr.
"""
from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

UY_TZ = ZoneInfo("America/Montevideo")
NOT_BEFORE = dt.time(5, 30)
GENERATED = re.compile(r"Generado: (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) \(hora de Uruguay\)")


def generated_at(html: str) -> dt.datetime:
    match = GENERATED.search(html)
    if not match:
        raise ValueError("the report has no 'Generado: YYYY-MM-DD HH:MM (hora de Uruguay)' line")
    return dt.datetime.strptime(match.group(1), "%Y-%m-%d %H:%M").replace(tzinfo=UY_TZ)


def report_due(now: dt.datetime, last_report: dt.datetime | None,
               not_before: dt.time = NOT_BEFORE) -> tuple[bool, str]:
    local_now = now.astimezone(UY_TZ)
    window_start = dt.datetime.combine(local_now.date(), not_before, tzinfo=UY_TZ)
    if local_now < window_start:
        return False, f"{local_now:%Y-%m-%d %H:%M} Uruguay is before today's {not_before:%H:%M}"
    if last_report is None:
        return True, "no report on the branch"
    local_last = last_report.astimezone(UY_TZ)
    if local_last >= window_start:
        return False, f"today's report is already in, generated {local_last:%Y-%m-%d %H:%M} Uruguay"
    return True, f"latest report was generated {local_last:%Y-%m-%d %H:%M} Uruguay"


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("report", type=Path, help="The published report, docs/index.html")
    ap.add_argument("--now", help="Current time (ISO 8601 with offset); defaults to the clock")
    args = ap.parse_args(argv)

    try:
        now = (dt.datetime.fromisoformat(args.now.replace("Z", "+00:00")) if args.now
               else dt.datetime.now(dt.timezone.utc))
        if now.tzinfo is None:
            raise ValueError(f"--now has no UTC offset: {args.now}")
        last = generated_at(args.report.read_text(encoding="utf-8")) if args.report.exists() else None
    except ValueError as err:
        ap.error(str(err))
    due, reason = report_due(now, last)
    print(reason, file=sys.stderr)
    print("true" if due else "false")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
