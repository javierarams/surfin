# surfin

The `surf-forecast-uruguay` skill: reads the Windguru forecast for the Uruguayan surf spots in
`skills/surf-forecast-uruguay/references/spots.json`, scores each spot against its ideal wind and
swell, and writes an HTML report with every spot, its scores and its Windguru station's hourly
forecast.

```bash
bash skills/surf-forecast-uruguay/scripts/run_surf_html.sh --out /tmp/surf_forecast.html
```

The first run installs Playwright into `~/.cache/surf-forecast-uruguay/venv` (override with
`SURF_FORECAST_HOME`). `skills/surf-forecast-uruguay/SKILL.md` is the guide for agents using the
skill; `docs/windguru-fetching.md` explains how and why Windguru is read through a browser.

## Web page

https://javierarams.github.io/surfin/ is `docs/index.html` on `main`, served by GitHub Pages from
that folder (Pages source: "Deploy from a branch", branch `main`, folder `/docs`).

The workflow `.github/workflows/daily-report.yml` regenerates it every day from 5:30 Uruguay time.
GitHub starts this repository's scheduled runs hours late (4 to 12 hours in Oct-Nov 2026) and
creates only some of them (about 4 of 32 hourly slots in Dec 2026), so the workflow is scheduled
every 10 minutes from 05:03 to 11:53 Uruguay time (cron `3,13,23,33,43,53 8-14 * * *`, in UTC) and
every hour the rest of the day (cron `23 0-7,15-23 * * *`), and each run first asks
`.github/scripts/report_due.py` whether the day's report is due: it is from 05:30 Uruguay time
until the `docs/index.html` on `main` says it was generated at or after 05:30 that day. The first run past
that time builds; the others stop after that check, and a failed build is retried by the next run.
A build runs the tests, builds the report with `--no-cache`, commits `docs/index.html` and
`docs/maps/` to `main` when they changed, and asks Pages to rebuild, because a push made with the
workflow's `GITHUB_TOKEN` does not start the Pages build on its own.

To refresh the page now, run the workflow by hand from the Actions tab ("Daily report", "Run
workflow") or with the GitHub CLI. A manual run always builds, unless `if_due` is set, which makes
it check like a scheduled run:

```bash
gh workflow run daily-report.yml --ref main
gh workflow run daily-report.yml --ref main -f if_due=true
```

A run started on another branch commits the report to that branch, and Pages keeps serving `main`.

To build and publish it locally instead, from the repository root on an up-to-date `main`:

```bash
bash skills/surf-forecast-uruguay/scripts/run_surf_html.sh --no-cache --out docs/index.html
git add docs/index.html docs/maps
git commit -m "chore: refresh surf report"
git push
```

The cards' satellite maps are served from `docs/maps/`, which the build fills from
`skills/surf-forecast-uruguay/assets/maps/` (it rewrites only changed images), so commit that folder
too when a spot's map is added or changed (`scripts/render_maps.py` draws it from
`references/maps.json`).

`--no-cache` reads every station fresh from Windguru. If any station cannot be read, the script
exits non-zero, names each station and the cause, and leaves `docs/index.html` untouched, so the
site keeps the last complete report. The page shows when it was generated, in Uruguay time, and
links to Windguru as the data source.

Tests (stdlib `unittest`; the fetcher tests run when Playwright is importable):

```bash
python3 -m unittest discover -s tests
```
