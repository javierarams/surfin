"""Tests for the surf-forecast-uruguay pipeline (parse → score → HTML) on captured Windguru data.

Run from the repository root:
    python3 -m unittest discover -s tests

The fetch_windguru.py tests need Playwright importable (run them with the skill's venv python,
see scripts/setup.sh); they are skipped otherwise. They never open a browser.
"""

import copy
import datetime as dt
import html as html_lib
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "skills" / "surf-forecast-uruguay"
SCRIPTS = SKILL / "scripts"
FIXTURE = ROOT / "tests" / "fixtures" / "windguru_raw.json"

sys.path.insert(0, str(SCRIPTS))
import generate_html  # noqa: E402
import parse_windguru  # noqa: E402
import score_spots  # noqa: E402
import spot_maps  # noqa: E402

HAS_PLAYWRIGHT = importlib.util.find_spec("playwright") is not None
if HAS_PLAYWRIGHT:
    import fetch_windguru  # noqa: E402


def load_fixture() -> dict:
    with open(FIXTURE) as f:
        return json.load(f)


def spots_for(*ids: str, wave_station: str | None = "313168") -> list[dict]:
    """Spots of these stations. The fixture has no Parque del Plata (212902), so a spot that
    takes its waves from another station takes them from wave_station (None: no wave station)."""
    with open(SKILL / "references" / "spots.json") as f:
        spots = json.load(f)
    picked = [s for s in spots if s["windguru_id"] in ids]
    for spot in picked:
        if spot.get("wave_station"):
            if wave_station:
                spot["wave_station"] = wave_station
            else:
                for key in ("wave_station", "wave_station_name", "wave_station_url"):
                    del spot[key]
    return picked


def report(spots: list[dict], raw: dict | None = None) -> tuple[subprocess.CompletedProcess, ...]:
    """Run parse → score → HTML on the fixture (or raw); returns the score run and the HTML."""
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        (t / "raw.json").write_text(json.dumps(raw or load_fixture()))
        (t / "spots.json").write_text(json.dumps(spots))
        normalized = run("parse_windguru.py", str(t / "raw.json"))
        assert normalized.returncode == 0, normalized.stderr
        (t / "normalized.json").write_text(normalized.stdout)
        scored = run("score_spots.py", str(t / "normalized.json"), str(t / "spots.json"),
                     "--top", "0")
        if scored.returncode != 0:
            return scored, None
        (t / "scored.json").write_text(scored.stdout)
        html_run = run("generate_html.py", str(t / "scored.json"), str(t / "normalized.json"),
                       str(t / "spots.json"), "--out", str(t / "out.html"))
        assert html_run.returncode == 0, html_run.stderr
        return scored, (t / "out.html").read_text(encoding="utf-8")


def run(script: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPTS / script), *args],
                          capture_output=True, text=True)


class ParseTest(unittest.TestCase):
    def setUp(self):
        self.raw = load_fixture()

    def test_wave_rows_come_from_the_paired_wave_model(self):
        station = self.raw["stations"]["313168"]
        out = parse_windguru.normalize_station("313168", station, "America/Montevideo")
        wave = station["models"]["83"]["fcst"]
        first = out["days"][0]["hours"][0]
        self.assertEqual(out["wave_model_name"], "GFS-Wave 25 km")
        self.assertEqual(first["swell_m"], wave["HTSGW"][0])
        self.assertEqual(first["swell_period_s"], wave["PERPW"][0])
        self.assertEqual(first["swell_dir"], wave["DIRPW"][0])
        self.assertEqual(first["wind_dir"], station["models"]["3"]["fcst"]["WINDDIR"][0])

    def test_wave_hours_align_by_utc_time_when_runs_differ(self):
        station = copy.deepcopy(self.raw["stations"]["313168"])
        wave = station["models"]["83"]["fcst"]
        wave["initstamp"] -= 6 * 3600
        wave["hours"] = [h + 6 for h in wave["hours"]]
        shifted = parse_windguru.normalize_station("313168", station, "America/Montevideo")
        same = parse_windguru.normalize_station("313168", self.raw["stations"]["313168"],
                                                "America/Montevideo")
        self.assertEqual(shifted["days"], same["days"])

    def test_station_without_wave_model_has_no_swell(self):
        out = parse_windguru.normalize_station("259217", self.raw["stations"]["259217"],
                                               "America/Montevideo")
        self.assertIsNone(out["wave_model_name"])
        hours = [h for d in out["days"] for h in d["hours"]]
        self.assertTrue(hours)
        self.assertTrue(all(h["swell_m"] is None for h in hours))
        self.assertTrue(all(h["wind_kt"] is not None for h in hours))

    def test_sun_times_are_converted_to_local_time(self):
        station = copy.deepcopy(self.raw["stations"]["313168"])
        local = parse_windguru.normalize_station("313168", station, "America/Montevideo")
        station["tz"] = "Etc/GMT"
        for model in station["models"].values():
            model["sunrise"], model["sunset"] = "08:58", "21:58"
        utc = parse_windguru.normalize_station("313168", station, "America/Montevideo")
        self.assertEqual((local["sunrise"], local["sunset"]), ("05:58", "18:58"))
        self.assertEqual((utc["sunrise"], utc["sunset"]), ("05:58", "18:58"))

    def test_missing_model_fails_naming_the_station(self):
        raw = copy.deepcopy(self.raw)
        del raw["stations"]["313168"]["models"]["83"]
        with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
            json.dump(raw, f)
            f.flush()
            res = run("parse_windguru.py", f.name)
        self.assertEqual(res.returncode, 1)
        self.assertIn("station 313168", res.stderr)
        self.assertIn("id_model 83", res.stderr)
        self.assertEqual(res.stdout, "")


class ScoreTest(unittest.TestCase):
    def test_spanish_compound_directions(self):
        self.assertEqual(score_spots.norm_card("ONO"), "WNW")
        self.assertEqual(score_spots.norm_card("OSO"), "WSW")
        self.assertEqual(score_spots.card_distance("ONO", "WNW"), 0)

    def hour(self, local: str, wind_card: str = "N", swell: bool = True) -> dict:
        return {"local": local, "wind_kt": 8, "wind_dir": 0, "wind_card": wind_card,
                "swell_m": 1.2 if swell else None, "swell_period_s": 11 if swell else None,
                "swell_dir": 180 if swell else None, "swell_card": "S" if swell else None}

    def test_slots_are_cut_to_daylight(self):
        self.assertIsNone(score_spots.slot_of("05:00", "05:30", "19:40"))
        self.assertIsNone(score_spots.slot_of("06:00", "07:50", "17:40"))
        self.assertEqual(score_spots.slot_of("08:00", "07:50", "17:40"), "manana")
        self.assertEqual(score_spots.slot_of("12:00", "07:50", "17:40"), "tarde")
        self.assertIsNone(score_spots.slot_of("18:00", "07:50", "17:40"))
        self.assertIsNone(score_spots.slot_of("21:00", "05:30", "21:30"))

    def test_each_slot_is_scored_and_the_day_keeps_the_best(self):
        spot = {"slug": "x", "name": "X", "viento_optimo": ["N"], "swell_optimo": ["S"]}
        day = {"hours": [self.hour("03:00"), self.hour("07:00", "S"), self.hour("10:00", "S"),
                         self.hour("13:00"), self.hour("16:00", "NNE"), self.hour("22:00")]}
        row = score_spots.score_spot_day(spot, day, "05:30", "19:40")
        self.assertEqual(row["slots"]["manana"]["components"], {"wind": -20, "swell_dir": 30, "wave": 30})
        self.assertEqual(row["slots"]["tarde"]["components"], {"wind": 30, "swell_dir": 30, "wave": 30})
        self.assertEqual(row["slot"], "tarde")
        self.assertEqual(row["score"], 90)
        self.assertEqual((row["slots"]["tarde"]["from"], row["slots"]["tarde"]["to"]),
                         ("12:00", "19:40"))

    def test_an_hour_without_waves_counts_for_the_wind_only(self):
        spot = {"slug": "x", "viento_optimo": ["N"], "swell_optimo": ["S"]}
        day = {"hours": [self.hour("07:00"), self.hour("08:00", swell=False)]}
        row = score_spots.score_spot_day(spot, day, "05:30", "19:40")
        self.assertEqual(row["components"], {"wind": 40, "swell_dir": 30, "wave": 30})

    def test_a_night_only_day_has_no_score(self):
        spot = {"slug": "x", "viento_optimo": ["N"], "swell_optimo": ["S"]}
        self.assertIsNone(score_spots.score_spot_day(spot, {"hours": [self.hour("22:00")]},
                                                     "05:30", "19:40"))

    def test_spot_without_its_station_fails_instead_of_borrowing_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw = load_fixture()
            del raw["stations"]["259217"]
            Path(tmp, "raw.json").write_text(json.dumps(raw))
            normalized = run("parse_windguru.py", str(Path(tmp, "raw.json")))
            self.assertEqual(normalized.returncode, 0, normalized.stderr)
            Path(tmp, "normalized.json").write_text(normalized.stdout)
            Path(tmp, "spots.json").write_text(json.dumps(spots_for("313168", "259217")))
            res = run("score_spots.py", str(Path(tmp, "normalized.json")),
                      str(Path(tmp, "spots.json")))
        self.assertEqual(res.returncode, 1)
        self.assertIn("atlantida: station 259217", res.stderr)


# Playa Honda (Windguru 1911), Wednesday 30/12/2026, tarde (12:00 to sunset 19:57): a southerly
# storm's chop that people surfed (Lineup camera 17:54: 1.8 m 8 s S, wind 51 km/h S). Wind S
# 18.7 kt mean (max 20.6), waves up to 1.92 m at 6-8 s from SSE, as Windguru forecast them.
HONDA_30_12_TARDE = [
    # local, wind kt, wind deg, wave m, period s, wave deg
    ("12:00", 18.0, 174, 1.52, 6.2, 167),
    ("13:00", 19.8, 171, 1.68, 6.8, 166),
    ("14:00", 20.6, 175, 1.79, 7.2, 166),
    ("15:00", 18.2, 171, 1.83, 7.4, 165),
    ("16:00", 19.1, 175, 1.88, 7.9, 164),
    ("17:00", 19.0, 177, 1.92, 8.1, 165),
    ("18:00", 19.3, 179, 1.89, 8.1, 165),
    ("19:00", 15.6, 176, 1.84, 7.9, 166),
]


def storm_day(rows=HONDA_30_12_TARDE) -> dict:
    return {"date": "2026-12-30", "weekday": "wednesday", "hours": [
        {"local": local, "wind_kt": kt, "wind_dir": wdir,
         "wind_card": parse_windguru.deg_to_cardinal(wdir), "swell_m": m,
         "swell_period_s": per, "swell_dir": sdir,
         "swell_card": parse_windguru.deg_to_cardinal(sdir)}
        for local, kt, wdir, m, per, sdir in rows]}


def all_spots() -> list[dict]:
    with open(SKILL / "references" / "spots.json") as f:
        return json.load(f)


def spot(slug: str) -> dict:
    return next(s for s in all_spots() if s["slug"] == slug)


class PicadoTest(unittest.TestCase):
    """A spot with a "picado" setting surfs a southerly storm's chop: in those hours the onshore
    wind does not subtract and the waves score by height, whatever their period."""

    def score(self, spot: dict, day: dict | None = None) -> dict:
        return score_spots.score_spot_day(spot, day or storm_day(), "05:39", "19:57")["slots"]["tarde"]

    def test_playa_honda_30_12_afternoon_is_surfable_picado(self):
        honda = spot("playa-honda")
        before = self.score({k: v for k, v in honda.items() if k != "picado"})
        self.assertEqual(before["components"], {"wind": -20, "swell_dir": 30, "wave": 4})
        self.assertEqual((before["score"], before["surfable"]), (14, False))
        self.assertEqual(before["wind"], "S 18.7kt (max 20.6kt)")
        self.assertEqual(before["swell"], "1.92m / 8.1s SSE")

        after = self.score(honda)
        self.assertEqual(after["components"], {"wind": 0, "swell_dir": 30, "wave": 30})
        self.assertEqual((after["score"], after["rating"], after["surfable"]), (60, "mid", True))
        self.assertEqual(after["flags"], [score_spots.PICADO_FLAG])

    def test_a_spot_without_the_setting_is_unchanged(self):
        pocitos = spot("playa-pocitos")
        self.assertNotIn("picado", pocitos)
        slot = self.score(pocitos)
        self.assertEqual(slot["components"], {"wind": -20, "swell_dir": 30, "wave": 4})
        self.assertEqual((slot["score"], slot["flags"]), (14, []))
        honda = spot("playa-honda")
        self.assertEqual([s["slug"] for s in all_spots() if "picado" in s], ["playa-honda"])
        self.assertEqual((honda["viento_optimo"], honda["swell_optimo"]),
                         (["O", "SO", "N", "NO"], ["SSE", "E"]))

    def test_below_the_thresholds_scoring_is_unchanged(self):
        honda = spot("playa-honda")
        plain = {k: v for k, v in honda.items() if k != "picado"}
        calm = [(t, 14.9, w, m, p, d) for t, _, w, m, p, d in HONDA_30_12_TARDE]
        small = [(t, k, w, 1.49, p, d) for t, k, w, _, p, d in HONDA_30_12_TARDE]
        offdir = [(t, k, 112, m, p, d) for t, k, _, m, p, d in HONDA_30_12_TARDE]
        for rows in (calm, small, offdir):
            day = storm_day(rows)
            self.assertEqual(self.score(honda, day), self.score(plain, day))
            self.assertEqual(self.score(honda, day)["flags"], [])

    def test_picado_never_lowers_a_score(self):
        honda = spot("playa-honda")
        # SSO is one step from the optimal SO (+20) and 13 s is a real swell (+30).
        rows = [(t, 22, 202, 1.8, 13, 165) for t, *_ in HONDA_30_12_TARDE]
        slot = self.score(honda, storm_day(rows))
        self.assertEqual(slot["components"], {"wind": 20, "swell_dir": 30, "wave": 30})
        self.assertNotIn(score_spots.PICADO_FLAG, slot["flags"])

    def test_card_says_the_score_comes_from_picado(self):
        honda = spot("playa-honda")
        row = score_spots.score_spot_day(honda, storm_day(), "05:39", "19:57")
        scored = {"by_day": [{"date": "2026-12-30", "weekday": "wednesday", "best": [row]}]}
        html = generate_html.render_html(scored, {"stations": {}}, {honda["slug"]: honda},
                                         "2026-12-30 06:00", 7)
        card = html[html.index('id="spot-playa-honda"'):]
        card = card[:card.index("</article>")]
        self.assertIn('<p class="flags">🌊 picado</p>', card)
        self.assertIn("tarde (12:00–19:57): 60 · picado", card)
        self.assertIn('<p class="opt">Picado: viento <strong>SSE, S, SSO</strong> desde 15 kt '
                      'con ola desde 1.5 m</p>', card)


class WaveStationTest(unittest.TestCase):
    """Atlántida (259217) has no wave forecast on Windguru and takes its waves from wave_station."""

    def test_atlantida_takes_its_waves_from_parque_del_plata(self):
        with open(SKILL / "references" / "spots.json") as f:
            atlantida = next(s for s in json.load(f) if s["slug"] == "atlantida")
        self.assertEqual(atlantida["windguru_id"], "259217")
        self.assertEqual(atlantida["wave_station"], "212902")
        self.assertEqual(atlantida["wave_station_name"], "Parque del Plata")

    def test_wind_from_own_station_and_waves_from_the_wave_station(self):
        wind_day = {"date": "d", "hours": [
            {"local": "09:00", "wind_kt": 8, "wind_dir": 0, "wind_card": "N",
             "swell_m": None, "swell_period_s": None, "swell_dir": None, "swell_card": None},
            {"local": "10:00", "wind_kt": 9, "wind_dir": 0, "wind_card": "N",
             "swell_m": None, "swell_period_s": None, "swell_dir": None, "swell_card": None}]}
        wave_day = {"hours": [
            {"local": "09:00", "wind_kt": 30, "wind_dir": 180, "wind_card": "S",
             "swell_m": 1.2, "swell_period_s": 11, "swell_dir": 90, "swell_card": "E"}]}
        merged = score_spots.with_waves_from(wind_day, wave_day)["hours"]
        self.assertEqual([h["wind_card"] for h in merged], ["N", "N"])
        self.assertEqual([h["wind_kt"] for h in merged], [8, 9])
        self.assertEqual((merged[0]["swell_m"], merged[0]["swell_card"]), (1.2, "E"))
        self.assertIsNone(merged[1]["swell_m"])

    def test_spot_is_scored_on_the_wave_stations_swell(self):
        scored, html = report(spots_for("313168", "259217"))
        self.assertEqual(scored.returncode, 0, scored.stderr)
        rows = [r for d in json.loads(scored.stdout)["by_day"] for r in d["best"]
                if r["slug"] == "atlantida"]
        self.assertTrue(rows)
        self.assertTrue(all(r["station_id"] == "259217" and r["wave_station_id"] == "313168"
                            for r in rows))
        self.assertTrue(any(r["components"]["wave"] or r["components"]["swell_dir"] for r in rows))
        self.assertFalse(any("no publica oleaje" in r["swell"] for r in rows))
        atlantida = html[html.index('id="st-canelones-259217"'):]
        atlantida = atlantida[:atlantida.index("</section>")]
        self.assertIn('Esta estación no publica oleaje: las olas salen de '
                      '<a href="https://www.windguru.cz/212902" target="_blank" rel="noopener">'
                      'Parque del Plata</a> (Windguru 313168).', atlantida)
        self.assertNotIn("el puntaje solo usa el viento", atlantida)
        self.assertIn('href="https://www.windguru.cz/259217"', atlantida)

    def test_station_chart_shows_the_wave_stations_waves_and_its_own_wind(self):
        _, html = report(spots_for("313168", "259217"))

        def rows(station_id: str) -> dict[str, list[str]]:
            section = html[html.index(f'id="st-canelones-{station_id}"'):]
            section = section[:section.index("</section>")]
            body = section[section.index('<table class="wg">'):]
            body = body[body.index("<tbody>"):body.index("</tbody>")]
            return {re.sub(r"<[^>]+>", "", m.group(1)): re.findall(r"<td[^>]*>(.*?)</td>", m.group(2))
                    for m in re.finditer(r'<tr><th scope="row" class="lbl">(.*?)</th>(.*?)</tr>', body)}

        atlantida, waves = rows("259217"), rows("313168")
        for label in ("Olam", "Períodos", "Dir. ola"):
            self.assertEqual(atlantida[label], waves[label], label)
            self.assertTrue(any(atlantida[label]), label)
        self.assertNotEqual(atlantida["Vientokt"], waves["Vientokt"])

    def test_wind_still_comes_from_the_spots_own_station(self):
        scored, _ = report(spots_for("313168", "259217"))
        without, _ = report(spots_for("313168", "259217", wave_station=None))
        def winds(out):
            return [(d["date"], key, slot["wind"]) for d in json.loads(out.stdout)["by_day"]
                    for r in d["best"] if r["slug"] == "atlantida"
                    for key, slot in r["slots"].items()]
        self.assertEqual(winds(scored), winds(without))

    def test_without_wave_station_the_spot_is_scored_on_wind_only(self):
        scored, html = report(spots_for("313168", "259217", wave_station=None))
        rows = [r for d in json.loads(scored.stdout)["by_day"] for r in d["best"]
                if r["slug"] == "atlantida"]
        self.assertTrue(all(r["components"]["wave"] == 0 and r["components"]["swell_dir"] == 0
                            for r in rows))
        self.assertTrue(all(r["swell"] == "Windguru no publica oleaje para esta estación"
                            for r in rows))
        self.assertIn("el puntaje solo usa el viento", html)

    def test_missing_wave_station_fails_naming_it(self):
        scored, _ = report(spots_for("313168", "259217", wave_station="212902"))
        self.assertEqual(scored.returncode, 1)
        self.assertIn("atlantida: wave station 212902", scored.stderr)


class WavePeriodTest(unittest.TestCase):
    """A spot with "ola_periodo_min_s" scores the +15 of the wave size rule from that period."""

    # La Aguada (119340) on 31/12/2026, 06-12, GFS 13 km + GFS-Wave 25 km of 06 UTC: Lineup's
    # camera page showed 0.8-1.1 m at the spot (1.6 m, 8 s, S offshore) and a terral wind.
    AGUADA_MORNING = [("06:00", "SW", 1.87, 8.1), ("07:00", "SW", 1.8, 8.0),
                      ("08:00", "SW", 1.72, 7.9), ("09:00", "WSW", 1.67, 7.9),
                      ("10:00", "SW", 1.64, 7.8), ("11:00", "SW", 1.62, 7.8)]

    def aguada(self) -> dict:
        with open(SKILL / "references" / "spots.json") as f:
            return next(s for s in json.load(f) if s["slug"] == "la-aguada")

    def test_shorter_period_gets_the_minimum_wave_points(self):
        self.assertEqual(score_spots.score_wave(1.8, 7.9), (0, []))
        self.assertEqual(score_spots.score_wave(1.8, 7.9, 7), (15, []))
        self.assertEqual(score_spots.score_wave(1.8, 7.0, 7), (0, []))
        self.assertEqual(score_spots.score_wave(0.5, 7.9, 7), (0, []))

    def test_the_larger_wave_rules_keep_their_periods(self):
        self.assertEqual(score_spots.score_wave(1.2, 9.5, 7), (15, []))
        self.assertEqual(score_spots.score_wave(1.6, 11.5, 7), (30, []))
        self.assertEqual(score_spots.score_wave(1.6, 12.5, 7), (30, ["🔥 potente"]))

    def test_la_aguada_needs_7_s(self):
        self.assertEqual(self.aguada()["ola_periodo_min_s"], 7)

    def test_la_aguada_morning_of_31_12_scores_its_waves(self):
        hours = [{"local": t, "wind_kt": 12.5, "wind_dir": 225, "wind_card": wind,
                  "swell_m": m, "swell_period_s": s, "swell_dir": 163, "swell_card": "SSE"}
                 for t, wind, m, s in self.AGUADA_MORNING]
        spot = self.aguada()
        del spot["swell_grande"]  # its swell direction is SwellGrandeTest's
        row = score_spots.score_spot_day(spot, {"hours": hours}, "05:29", "19:49")
        self.assertEqual(row["components"], {"wind": 37, "swell_dir": 0, "wave": 15})
        self.assertEqual((row["score"], row["rating"], row["surfable"]), (52, "mid", True))
        del spot["ola_periodo_min_s"]
        row = score_spots.score_spot_day(spot, {"hours": hours}, "05:29", "19:49")
        self.assertEqual(row["components"], {"wind": 37, "swell_dir": 0, "wave": 3})


class SwellGrandeTest(unittest.TestCase):
    """A spot with "swell_grande" scores a big swell from those directions as optimal."""

    def aguada(self) -> dict:
        with open(SKILL / "references" / "spots.json") as f:
            return next(s for s in json.load(f) if s["slug"] == "la-aguada")

    def hours(self, rows: list[tuple]) -> list[dict]:
        return [{"local": t, "wind_kt": 12, "wind_dir": 225, "wind_card": wind, "swell_m": m,
                 "swell_period_s": s, "swell_dir": 163, "swell_card": card}
                for t, wind, m, s, card in rows]

    def slot(self, spot: dict, rows: list[tuple]) -> dict:
        return score_spots.score_spot_day(spot, {"hours": self.hours(rows)}, "05:29", "19:49")

    def test_la_aguada_takes_a_big_swell_from_se_to_sso(self):
        spot = self.aguada()
        self.assertEqual(spot["swell_optimo"], ["E", "ESE"])
        self.assertEqual(spot["swell_grande"], {"swell": ["SE", "SSE", "S", "SSO"], "ola_min_m": 1.5})

    def test_la_aguada_morning_of_31_12_uses_it(self):
        rows = [(t, w, m, s, "SSE") for t, w, m, s in WavePeriodTest.AGUADA_MORNING]
        row = self.slot(self.aguada(), rows)
        self.assertEqual(row["components"], {"wind": 37, "swell_dir": 30, "wave": 15})
        self.assertEqual((row["score"], row["rating"]), (82, "good"))
        self.assertEqual(row["flags"], ["🧭 swell grande"])

    def test_below_its_height_the_directions_score_as_usual(self):
        # 31/12 16-19 h: 1.47-1.34 m of SSE
        rows = [("16:00", "SSW", 1.47, 7.4, "SSE"), ("17:00", "SSW", 1.43, 7.4, "SSE"),
                ("18:00", "SSW", 1.39, 7.4, "SSE"), ("19:00", "SSE", 1.34, 7.4, "SSE")]
        row = self.slot(self.aguada(), rows)
        self.assertEqual(row["components"]["swell_dir"], 0)
        self.assertEqual(row["flags"], [])

    def test_only_its_own_directions_and_never_lower(self):
        spot = self.aguada()
        self.assertEqual(self.slot(spot, [("09:00", "SW", 1.8, 9, "SW")])["components"]["swell_dir"], 0)
        row = self.slot(spot, [("09:00", "SW", 1.8, 9, "ESE")])
        self.assertEqual((row["components"]["swell_dir"], row["flags"]), (30, []))

    def test_spots_without_it_are_unchanged(self):
        spot = self.aguada()
        del spot["swell_grande"]
        rows = [(t, w, m, s, "SSE") for t, w, m, s in WavePeriodTest.AGUADA_MORNING]
        row = self.slot(spot, rows)
        self.assertEqual((row["components"]["swell_dir"], row["score"], row["flags"]), (0, 52, []))

    def test_card_names_the_directions_and_the_slot_that_used_it(self):
        spots = {s["slug"]: s for s in [self.aguada()]}
        slot = {"score": 82, "rating": "good", "surfable": True, "from": "06:00", "to": "12:00",
                "components": {"wind": 37, "swell_dir": 30, "wave": 15}, "wind": "SW 12.7kt",
                "swell": "1.87m / 8.1s SSE", "flags": ["🧭 swell grande"]}
        scored = {"by_day": [{"date": "2026-12-31", "weekday": "thursday", "best": [
            {"slug": "la-aguada", "slot": "manana", **slot, "slots": {"manana": slot}}]}]}
        html = generate_html.render_html(scored, {"stations": {}}, spots, "2026-12-31 06:00", 7)
        card = html[html.index('id="spot-la-aguada"'):]
        self.assertIn("swell <strong>E, ESE</strong> (con ola desde 1.5 m, también "
                      "<strong>SE, SSE, S, SSO</strong>)", card)
        self.assertIn('<p class="flags">🧭 swell grande</p>', card)


class EndToEndTest(unittest.TestCase):
    def test_report_from_captured_windguru_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / "spots.json").write_text(json.dumps(spots_for("313168", "259217")))
            normalized = run("parse_windguru.py", str(FIXTURE))
            self.assertEqual(normalized.returncode, 0, normalized.stderr)
            (t / "normalized.json").write_text(normalized.stdout)
            scored = run("score_spots.py", str(t / "normalized.json"), str(t / "spots.json"),
                         "--top", "0")
            self.assertEqual(scored.returncode, 0, scored.stderr)
            (t / "scored.json").write_text(scored.stdout)
            html_run = run("generate_html.py", str(t / "scored.json"), str(t / "normalized.json"),
                           str(t / "spots.json"), "--out", str(t / "out.html"))
            self.assertEqual(html_run.returncode, 0, html_run.stderr)
            html = (t / "out.html").read_text(encoding="utf-8")
            source = json.loads(scored.stdout)["source"]

        self.assertEqual(source["model"], "GFS 13 km + GFS-Wave 25 km")
        self.assertIn("Arroyo Pando", html)
        self.assertIn("Windguru: Desemb. Arroyo Pando (Canelones) (GFS 13 km + GFS-Wave 25 km)",
                      html)
        self.assertIn("Windguru: Brava, Atlántida, Costa de Oro "
                      "(GFS 13 km; olas: GFS-Wave 25 km de id 313168) · id 259217", html)
        self.assertIn("Esta estación no publica oleaje: las olas salen de", html)
        self.assertRegex(html, r"Generado: \d{4}-\d{2}-\d{2} \d{2}:\d{2} \(hora de Uruguay\)")
        self.assertIn('Fuente: <a href="https://www.windguru.cz"', html)
        self.assertEqual(re.findall(r'role="tab" id="tab-(\w+)"', html),
                         ["montevideo", "canelones", "maldonado", "rocha"])
        self.assertIn('id="panel-montevideo" aria-labelledby="tab-montevideo" tabindex="0">',
                      html)
        self.assertIn('id="panel-rocha" aria-labelledby="tab-rocha" tabindex="0" hidden', html)
        canelones = html[html.index('id="panel-canelones"'):html.index('id="panel-maldonado"')]
        self.assertIn('id="spot-arroyo-pando"', canelones)
        self.assertIn('id="spot-atlantida"', canelones)
        self.assertEqual(canelones.count('<table class="wg">'), 2)
        self.assertNotIn("Compartida por", canelones)
        self.assertIn('<th scope="colgroup"', canelones)
        self.assertIn('class="sl sl-manana"', canelones)
        rows = [r for d in json.loads(scored.stdout)["by_day"] for r in d["best"]]
        self.assertTrue(rows)
        self.assertTrue(all(set(r["slots"]) <= {"manana", "tarde"} and r["slots"] for r in rows))


class MapTest(unittest.TestCase):
    """Each card shows its spot's satellite map with the ideal wind and swell sectors, and the
    station table's hour headers carry the wind and waves the map's live arrows draw."""

    @classmethod
    def setUpClass(cls):
        cls.spots = spots_for("313168", "259217")
        with open(SKILL / "references" / "spots.json") as f:
            cls.all_spots = json.load(f)
        with open(SKILL / "references" / "maps.json") as f:
            cls.maps = json.load(f)
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / "raw.json").write_text(json.dumps(load_fixture()))
            (t / "spots.json").write_text(json.dumps(cls.spots))
            normalized = run("parse_windguru.py", str(t / "raw.json"))
            (t / "normalized.json").write_text(normalized.stdout)
            cls.normalized = json.loads(normalized.stdout)
            scored = run("score_spots.py", str(t / "normalized.json"), str(t / "spots.json"),
                         "--top", "0")
            (t / "scored.json").write_text(scored.stdout)
            (t / "site").mkdir()
            html_run = run("generate_html.py", str(t / "scored.json"), str(t / "normalized.json"),
                           str(t / "spots.json"), "--out", str(t / "site" / "index.html"))
            assert html_run.returncode == 0, html_run.stderr
            cls.html = (t / "site" / "index.html").read_text(encoding="utf-8")
            cls.copied = sorted(p.name for p in (t / "site" / "maps").iterdir())

    def card(self, slug: str) -> str:
        card = self.html[self.html.index(f'id="spot-{slug}"'):]
        return card[:card.index("</article>")]

    def section(self, station_id: str) -> str:
        start = self.html.index(f'id="st-canelones-{station_id}"')
        return self.html[start:self.html.index("</section>", start)]

    def test_every_spot_has_a_map_image(self):
        self.assertEqual(sorted(self.maps), sorted(s["slug"] for s in self.all_spots))
        for slug, entry in self.maps.items():
            self.assertTrue(-36 < entry["lat"] < -33 and -59 < entry["lon"] < -53, slug)
            self.assertTrue(entry["src"], slug)
            self.assertEqual((entry["z"], entry["size"]), (15, 1024), slug)
            self.assertTrue(3.5 < entry["m_per_px"] < 4.1, slug)
            image = SKILL / "assets" / "maps" / f"{slug}.webp"
            self.assertTrue(image.exists(), slug)
            data = image.read_bytes()
            self.assertEqual((data[:4], data[8:12]), (b"RIFF", b"WEBP"), slug)
            self.assertLess(len(data), 200_000, slug)

    def test_card_shows_its_map_lazily_with_north_up_and_the_attribution(self):
        for spot in self.spots:
            card = self.card(spot["slug"])
            self.assertIn(f'<img src="maps/{spot["slug"]}.webp" width="800" height="800" '
                          'loading="lazy" decoding="async"', card)
            self.assertIn("con el norte arriba", card)
            self.assertIn("Sectores: de dónde vienen. Flechas: hacia dónde van.", card)
            self.assertLess(card.index('class="spotmap"'), card.index('class="slots"'))
        self.assertIn("Imágenes: Esri, Maxar, Earthstar Geographics y la comunidad de usuarios "
                      "de GIS", self.html)
        self.assertEqual(self.copied, sorted(f'{s["slug"]}.webp' for s in self.spots))

    def test_ideal_sectors_are_the_spots_viento_and_swell_optimo(self):
        def indices(cards):
            return [spot_maps.card_index(c) for c in cards]
        for spot in self.spots:
            card = self.card(spot["slug"])
            wind = [int(i) for i in re.findall(r'class="sec wd" data-i="(\d+)"', card)]
            swell = [int(i) for i in re.findall(r'class="sec sw" data-i="(\d+)"', card)]
            self.assertEqual(wind, indices(spot["viento_optimo"]), spot["slug"])
            self.assertEqual(swell, indices(spot["swell_optimo"]), spot["slug"])
            self.assertIn(f'data-wind="{" ".join(map(str, wind))}"', card)
            self.assertIn(f'data-swell="{" ".join(map(str, swell))}"', card)
        self.assertEqual(indices(["N", "SO", "O", "NO", "ONO", "SSE"]), [0, 10, 12, 14, 13, 7])

    def test_hour_headers_carry_the_hours_wind_and_waves(self):
        for sid, wave_sid in (("313168", "313168"), ("259217", "313168")):
            section = self.section(sid)
            heads = re.findall(r'<th scope="col"(?: class="n")? data-d="([^"]+)"(?: data-s="[^"]+")?'
                               r'((?: data-(?:wd|wk|sd|sm|sp)="[^"]*")*)>(\d\d)</th>', section)
            self.assertTrue(heads, sid)
            wind = {(d["date"], h["local"][:2]): h
                    for d in self.normalized["stations"][sid]["days"] for h in d["hours"]}
            waves = {(d["date"], h["local"][:2]): h
                     for d in self.normalized["stations"][wave_sid]["days"] for h in d["hours"]}
            checked = 0
            for date, attrs, hour in heads:
                got = dict(re.findall(r'data-(\w+)="([^"]*)"', attrs))
                w, s = wind[(date, hour)], waves.get((date, hour), {})
                self.assertLessEqual(abs(float(got["wd"]) - w["wind_dir"]), .5, (sid, date, hour))
                self.assertEqual(got["wk"], generate_html.fmt_num(w["wind_kt"], 0))
                if s.get("swell_dir") is not None:
                    self.assertLessEqual(abs(float(got["sd"]) - s["swell_dir"]), .5, (sid, date, hour))
                    self.assertEqual(float(got["sm"]), float(generate_html.fmt_num(s["swell_m"], 1)))
                    self.assertEqual(float(got["sp"]), float(generate_html.fmt_num(s["swell_period_s"], 0)))
                    checked += 1
            self.assertTrue(checked, sid)

    def test_page_script_drives_the_maps_from_the_table_and_the_dial(self):
        self.assertEqual(self.html.count('class="dial-track" role="slider"'), len(self.spots))
        for hook in ("table.addEventListener('pointerover'", "table.addEventListener('click'",
                     "closest('button.go')", "td.best-' + view + ' button.go'",
                     "attributeFilter: ['data-view']", "scroll-snap-type: x mandatory"):
            self.assertIn(hook, self.html)

    def test_spot_without_a_map_has_no_figure(self):
        spot = dict(self.spots[0], slug="sin-mapa")
        self.assertEqual(spot_maps.render_map(spot, None, "Sin mapa"), "")


class DepartmentTest(unittest.TestCase):
    def setUp(self):
        with open(SKILL / "references" / "spots.json") as f:
            self.spots_by_slug = {s["slug"]: s for s in json.load(f)}

    def scored_with(self, *slugs: str) -> dict:
        return {"by_day": [{"date": "2026-10-20", "weekday": "tuesday",
                            "best": [{"slug": slug, "score": 60} for slug in slugs]}]}

    def test_every_spot_falls_in_one_of_the_four_departments(self):
        by_department = generate_html.split_by_department(
            self.scored_with(*self.spots_by_slug), self.spots_by_slug)
        self.assertEqual(list(by_department),
                         ["Montevideo", "Canelones", "Maldonado", "Rocha"])
        counts = {dep: len(scored["by_day"][0]["best"]) for dep, scored in by_department.items()}
        self.assertEqual(counts, {"Montevideo": 5, "Canelones": 7, "Maldonado": 19, "Rocha": 23})

    def test_costa_de_oro_spots_go_to_canelones(self):
        by_department = generate_html.split_by_department(
            self.scored_with("atlantida", "playa-pocitos"), self.spots_by_slug)
        self.assertEqual([r["slug"] for r in by_department["Canelones"]["by_day"][0]["best"]],
                         ["atlantida"])
        self.assertEqual([r["slug"] for r in by_department["Montevideo"]["by_day"][0]["best"]],
                         ["playa-pocitos"])
        self.assertEqual(by_department["Rocha"]["by_day"][0]["best"], [])

    def test_region_without_department_is_rejected(self):
        spots = {"x": {"slug": "x", "region": "Colonia"}}
        with self.assertRaisesRegex(ValueError, "Colonia"):
            generate_html.split_by_department(self.scored_with("x"), spots)


class ScoreToHoursTest(unittest.TestCase):
    """Each day/slot score in a card points at the hour columns of its station's table that the
    score averages: the hour headers carry their date and slot, the score button the same pair."""

    @classmethod
    def setUpClass(cls):
        spots = spots_for("313168", "259217")
        mate = copy.deepcopy(next(s for s in spots if s["windguru_id"] == "313168"))
        mate.update(slug="test-station-mate", nombre="Test Mate")
        cls.spots = spots + [mate]
        scored, cls.html = report(cls.spots)
        assert scored.returncode == 0, scored.stderr
        cls.rows = {(r["slug"], d["date"], key): slot
                    for d in json.loads(scored.stdout)["by_day"] for r in d["best"]
                    for key, slot in (r.get("slots") or {}).items()}

    def section(self, station_id: str) -> str:
        start = self.html.index(f'id="st-canelones-{station_id}"')
        return self.html[start:self.html.index("</section>", start)]

    def hour_heads(self, section: str) -> list[tuple[str, str | None, str]]:
        return [(m.group(1), m.group(3), m.group(4)) for m in re.finditer(
            r'<th scope="col"(?: class="n")? data-d="([^"]+)"( data-s="([^"]+)")?'
            r'(?: data-(?:wd|wk|sd|sm|sp)="[^"]*")*>(\d\d)</th>',
            section)]

    def test_every_hour_column_names_its_date_and_slot(self):
        for sid in ("313168", "259217"):
            section = self.section(sid)
            heads = self.hour_heads(section)
            body = section[section.index("<table class=\"wg\">"):]
            body = body[body.index("<tbody>"):]
            first_row = re.search(r"<tr>(.*?)</tr>", body).group(1)
            self.assertEqual(len(heads), len(re.findall(r"<td", first_row)), sid)
            self.assertTrue(any(s for _, s, _ in heads), sid)

    def test_each_score_links_to_the_hours_it_averages(self):
        for spot in self.spots:
            sid = spot["windguru_id"]
            section = self.section(sid)
            card = section[section.index(f'id="spot-{spot["slug"]}"'):]
            card = card[:card.index("</article>")]
            buttons = re.findall(r'<button type="button" class="go" data-go-d="([^"]+)" '
                                 r'data-go-s="([^"]+)" aria-label="[^"]*"><b>(\d+)</b>', card)
            self.assertTrue(buttons, spot["slug"])
            heads = self.hour_heads(section)
            for date, key, score in buttons:
                slot = self.rows[(spot["slug"], date, key)]
                self.assertEqual(int(score), slot["score"])
                linked = [h for d, s, h in heads if d == date and s == key]
                expected = [h for d, _, h in heads
                            if d == date and slot["from"] <= f"{h}:00" < slot["to"]]
                self.assertTrue(linked, (spot["slug"], date, key))
                self.assertEqual(linked, expected, (spot["slug"], date, key))

    def test_spots_sharing_a_station_link_to_the_same_table(self):
        section = self.section("313168")
        self.assertEqual(section.count('<table class="wg">'), 1)
        for slug in ("test-station-mate",
                     next(s["slug"] for s in self.spots if s["windguru_id"] == "313168"
                          and s["slug"] != "test-station-mate")):
            card = section[section.index(f'id="spot-{slug}"'):]
            self.assertIn('class="go"', card[:card.index("</article>")])

    def test_score_buttons_are_handled_by_the_page_script(self):
        self.assertIn("closest('button.go')", self.html)
        self.assertIn("table.wg .hl::after", self.html)


class PanelTest(unittest.TestCase):
    def setUp(self):
        with open(SKILL / "references" / "spots.json") as f:
            self.spots_by_slug = {s["slug"]: s for s in json.load(f)}
        def row(slug: str, score: int, slot: str) -> dict:
            return {"slug": slug, "score": score, "slot": slot,
                    "slots": {slot: {"score": score, "from": "12:00", "to": "19:30"}}}

        scored = {"by_day": [
            {"date": "2026-10-20", "weekday": "tuesday",
             "best": [row(slug, 60, "manana") for slug in self.spots_by_slug]},
            {"date": "2026-10-21", "weekday": "wednesday",
             "best": [row(slug, 80 if slug == "la-moza-sta-teresa" else 40, "tarde")
                      for slug in self.spots_by_slug]},
        ]}
        self.html = generate_html.render_html(scored, {"stations": {}}, self.spots_by_slug,
                                              "2026-10-20 06:00", 7)

    def panel(self, dep_id: str) -> str:
        start = self.html.index(f'id="panel-{dep_id}"')
        end = self.html.find('role="tabpanel"', start + 1)
        return self.html[start:end if end >= 0 else len(self.html)]

    def test_every_spot_is_shown_in_its_department_tab(self):
        for spot in self.spots_by_slug.values():
            dep_id = generate_html.department_id(generate_html.department_of(spot))
            self.assertEqual(self.panel(dep_id).count(f'id="spot-{spot["slug"]}"'), 1, spot["slug"])
        self.assertEqual(self.html.count('<article class="spot"'), len(self.spots_by_slug))

    def test_a_shared_station_is_drawn_once_and_names_its_spots(self):
        montevideo = self.panel("montevideo")
        self.assertEqual(montevideo.count('id="st-montevideo-1911"'), 1)
        block = montevideo[montevideo.index('id="st-montevideo-1911"'):]
        block = block[:block.index("</section>")]
        self.assertIn("Compartida por 3 playas", block)
        for slug in ("la-pantalla", "playa-honda", "playa-carrasco"):
            self.assertIn(f'id="spot-{slug}"', block)
        self.assertIn("la misma para", block)

    def test_a_station_shared_across_departments_names_the_other_tab(self):
        canelones = self.panel("canelones")
        block = canelones[canelones.index('id="st-canelones-32742"'):]
        block = block[:block.index("</section>")]
        self.assertIn("Compartida por 2 playas", block)
        self.assertIn('<a href="#spot-solis">Solís (Maldonado)</a>', block)

    def test_single_spot_station_is_not_labelled_shared(self):
        canelones = self.panel("canelones")
        block = canelones[canelones.index('id="st-canelones-313168"'):]
        block = block[:block.index("</section>")]
        self.assertNotIn("Compartida", block)
        self.assertIn("usada por", block)

    def test_lineup_link_only_for_spots_that_have_one(self):
        cuchilla = self.spots_by_slug["cuchilla-alta"]["lineup_url"]
        self.assertIn(f'href="{cuchilla}"', self.html)
        solis = self.html[self.html.index('id="spot-solis"'):]
        solis = solis[:solis.index("</article>")]
        self.assertNotIn("lineup", solis)

    def test_windy_maps_fold_out_under_the_station_chart_and_load_on_open(self):
        html = generate_html.render_html({"by_day": []}, {"stations": {"1911": {"lat": -34.89, "lon": -56.1}}},
                                         self.spots_by_slug, "2026-10-20 06:00", 7)
        block = html[html.index('id="st-montevideo-1911"'):]
        block = block[:block.index("</section>")]
        self.assertLess(block.index('class="chart"'), block.index('<details class="windy">'))
        self.assertIn("olas y viento en La Pantalla, Playa Honda y Playa Carrasco", block)
        card = block[block.index('id="spot-playa-honda"'):]
        self.assertNotIn('class="windy"', card[:card.index("</article>")])
        frames = re.findall(r"<iframe ([^>]*)>", block)
        self.assertEqual(len(frames), 2)
        for frame, overlay in zip(frames, ("waves", "wind")):
            self.assertNotIn(" src=", frame)
            src = html_lib.unescape(re.search(r'data-src="([^"]*)"', frame).group(1))
            query = parse_qs(urlparse(src).query)
            self.assertEqual(query["overlay"], [overlay])
            self.assertIn(f'data-overlay="{overlay}"', frame)
            self.assertEqual(query["zoom"], [str(generate_html.WINDY_MAX_ZOOM)])
            self.assertEqual(query["embedMake"], ["true"])
            self.assertEqual((query["detailLat"], query["detailLon"]), (["-34.89"], ["-56.1"]))
        other = html[html.index('id="st-canelones-313168"'):]
        self.assertNotIn('class="windy"', other[:other.index("</section>")])
        self.assertNotIn('class="timeline"', block)

    def test_windy_timeline_offers_every_daytime_hour_of_each_forecast_day_and_reloads_both_maps_at_one(self):
        station = {"lat": -34.89, "lon": -56.1, "sunrise": "06:00", "sunset": "20:00", "days": [
            {"date": "2026-10-20", "hours": [{"local": "03:00"}, {"local": "05:00"}, {"local": "09:00"},
                                             {"local": "20:00"}, {"local": "21:00"}]},
            {"date": "2026-10-21", "hours": [{"local": "00:00"}, {"local": "04:00"}, {"local": "23:00"}]},
            {"date": "2026-10-22", "hours": [{"local": "06:00"}]},
            {"date": "2026-10-23", "hours": [{"local": "12:00"}]},
        ]}
        html = generate_html.render_html({"by_day": []}, {"stations": {"1911": station}},
                                         self.spots_by_slug, "2026-10-20 06:00", 3)
        block = html[html.index('id="st-montevideo-1911"'):]
        block = block[:block.index("</section>")]
        windy = block[block.index('<details class="windy">'):]
        self.assertLess(windy.index('<div class="timeline"'), windy.index('<div class="maps">'))
        self.assertIn('<button type="button" class="timeline-now" aria-pressed="true">Ahora</button>', windy)
        self.assertIn('Hora de los mapas: <strong aria-live="polite">ahora</strong>', windy)

        def utc(day: int, hour: int) -> str:
            return str(int(dt.datetime(2026, 10, day, hour, tzinfo=dt.timezone.utc).timestamp()))

        def daytime(day: int) -> str:
            return " ".join(utc(day, hour) for hour in range(8, 24))

        self.assertEqual(re.findall(r'data-day="([^"]*)" data-t="([^"]*)">([^<]*)<', windy), [
            ("Martes 20/10", daytime(20), "Ma 20"),
            ("Jueves 22/10", daytime(22), "Ju 22"),
        ])
        self.assertIn("url += '&calendar=in&forecast=' + ((frame.windyTime - Date.now()) / 36e5)", html)
        self.assertIn("timeZone: 'America/Montevideo'", html)
        self.assertIn("frame.windyTries = 0;\n        windyLoad(frame);", html)
        self.assertIn("frame.windyTries = tries + 1;\n      windyLoad(frame);", html)

    def test_card_names_its_balneario_and_department(self):
        card = self.html[self.html.index('id="spot-bikini"'):]
        card = card[:card.index("</article>")]
        self.assertIn("<span>Manantiales, Maldonado</span>", card)

    def test_period_switch_offers_today_tomorrow_and_week(self):
        self.assertEqual(re.findall(r'data-view-btn="(\w+)"', self.html), ["hoy", "manana", "semana"])
        self.assertIn('<html lang="es" data-view="semana">', self.html)
        self.assertIn('data-view-btn="semana" aria-pressed="true"', self.html)
        self.assertIn("Hoy<small>Ma 20</small>", self.html)
        self.assertIn("Mañana<small>Mi 21</small>", self.html)

    def test_each_period_ranks_and_scores_on_its_own_days(self):
        rocha = self.panel("rocha")
        tomorrow = rocha[rocha.index('<ol data-v="manana">'):]
        tomorrow = tomorrow[:tomorrow.index("</ol>")]
        today = rocha[rocha.index('<ol data-v="hoy">'):]
        today = today[:today.index("</ol>")]
        self.assertIn('<span class="pill rt-good">80</span><span class="name"><span>La Moza', tomorrow)
        self.assertNotIn(">80<", today)
        self.assertIn('Mejor mañana: <a href="#spot-la-moza-sta-teresa">', rocha)
        self.assertIn('data-o-manana="0"', rocha[rocha.index('id="spot-la-moza-sta-teresa"') - 200:
                                                 rocha.index('id="spot-la-moza-sta-teresa"') + 300])
        self.assertIn('<span class="tab-score rt-good" data-v="manana">80</span>', self.html)
        card = rocha[rocha.index('id="spot-la-moza-sta-teresa"'):]
        card = card[:card.index("</article>")]
        self.assertIn('data-v="semana" aria-label="Mejor puntaje de la semana: 80 de 100"', card)
        self.assertIn('data-v="hoy" aria-label="Mejor puntaje de hoy: 60 de 100"', card)
        self.assertIn("best-manana best-semana", card)

    def test_selected_period_and_department_are_kept(self):
        self.assertIn("params.set('vista'", self.html)
        self.assertIn("localStorage.setItem(key, value)", self.html)
        self.assertIn("'surf-uy:vista'", self.html)
        self.assertIn("'surf-uy:departamento'", self.html)

    def test_balneario_row_lists_the_department_balnearios_sorted_with_todos_first(self):
        row = self.html[self.html.index('id="bal-rocha"'):]
        row = row[:row.index("</div>")]
        self.assertIn('aria-label="Balnearios de Rocha" hidden', row)
        rocha = sorted({s["balneario"] for s in self.spots_by_slug.values()
                        if s["region"] == "Rocha"})
        self.assertIn("La Paloma", rocha)
        self.assertEqual(re.findall(r'data-bal-btn="([^"]*)"', row),
                         [""] + [generate_html.balneario_id(b) for b in rocha])
        self.assertIn('data-bal-btn="" aria-pressed="true">Todos</button>', row)
        self.assertNotIn('aria-pressed="true">La Paloma', row)
        montevideo = self.html[self.html.index('id="bal-montevideo"'):]
        montevideo = montevideo[:montevideo.index("</div>")]
        self.assertNotIn("hidden", montevideo)
        self.assertIn('data-bal-btn="malvin" aria-pressed="false">Malvín</button>', montevideo)
        self.assertEqual(self.html.count('class="balnearios"'), 4)

    def test_ranking_items_and_cards_carry_their_balneario(self):
        rocha = self.panel("rocha")
        paloma = [s["slug"] for s in self.spots_by_slug.values() if s["balneario"] == "La Paloma"]
        self.assertTrue(paloma)
        for slug in paloma:
            self.assertIn(f'<article class="spot" id="spot-{slug}" data-b="la-paloma"', rocha)
            self.assertIn(f'<li data-b="la-paloma"><a href="#spot-{slug}">', rocha)
        self.assertEqual(rocha.count('data-b="la-paloma"'), len(paloma) * 4)  # 3 rankings + card

    def test_selected_balneario_is_kept_in_url_and_storage(self):
        self.assertIn("params.set('balneario', balneario)", self.html)
        self.assertIn("params.delete('balneario')", self.html)
        self.assertIn("'surf-uy:balneario'", self.html)

    def test_balneario_id(self):
        self.assertEqual(generate_html.balneario_id("La Paloma"), "la-paloma")
        self.assertEqual(generate_html.balneario_id("Santa Lucía del Este"), "santa-lucia-del-este")
        self.assertEqual(generate_html.balnearios_of(
            [{"balneario": "Solís"}, {"balneario": "La Barra"}, {"balneario": "Solís"}, {}]),
            ["La Barra", "Solís"])


class SpotsTest(unittest.TestCase):
    def test_lineup_urls_point_at_lineup_spot_pages(self):
        with open(SKILL / "references" / "spots.json") as f:
            urls = [s["lineup_url"] for s in json.load(f) if "lineup_url" in s]
        self.assertTrue(urls)
        self.assertEqual(len(urls), len(set(urls)))
        for url in urls:
            self.assertRegex(url, r"^https://lineup\.surf/es/spots/uruguay/[a-z0-9/-]+-\d+$")

    def test_every_spot_has_a_balneario_matching_lineup(self):
        with open(SKILL / "references" / "spots.json") as f:
            spots = json.load(f)
        for spot in spots:
            self.assertTrue(spot.get("balneario"), spot["slug"])
            if spot.get("lineup_url"):
                plain = unicodedata.normalize("NFKD", spot["balneario"]).encode("ascii", "ignore")
                self.assertEqual(plain.decode().lower().replace(" ", "-"),
                                 spot["lineup_url"].split("/")[-2], spot["slug"])


class FormatTest(unittest.TestCase):
    def test_cells_round_halves_up_like_windguru(self):
        self.assertEqual(generate_html.fmt_num(1.45, 1), "1.5")
        self.assertEqual(generate_html.fmt_num(10.5, 0), "11")
        self.assertEqual(generate_html.fmt_num(8.5, 0), "9")
        self.assertEqual(generate_html.fmt_num(2.0, 1), "2")
        self.assertEqual(generate_html.fmt_num(None, 1), "")


class FakeResponse:
    def __init__(self, body, status=200, content_type="application/json; charset=utf-8"):
        self.body = body
        self.status = status
        self.headers = {"content-type": content_type}

    def json(self):
        return self.body


@unittest.skipUnless(HAS_PLAYWRIGHT, "playwright not installed (use the skill's venv python)")
class CaptureTest(unittest.TestCase):
    def setUp(self):
        self.raw = load_fixture()["stations"]["313168"]
        self.spot_page = {
            "tabs": [{"id_model": 100, "id_model_wave": 83}, {"id_model": 3, "id_model_wave": 83},
                     {"id_model": 83}, {"id_model": 117, "id_model_wave": 118}],
            "spots": {"313168": {"spotname": "Desemb. Arroyo Pando (Canelones) ",
                                 "country": "Uruguay", "lat": -34.8, "lon": -55.87,
                                 "models": [100, 3, 83, 117, 118]}},
        }
        self.uruguay = fetch_windguru.Bbox("-35.2,-30.0,-58.6,-53.0")

    def test_keeps_forecasts_of_this_spot_only(self):
        cap = fetch_windguru.Capture("313168")
        cap.on_response(FakeResponse(self.raw["models"]["3"]))
        other = dict(self.raw["models"]["83"], id_spot=999)
        cap.on_response(FakeResponse(other))
        cap.on_response(FakeResponse("<html>", content_type="text/html"))
        self.assertEqual(sorted(cap.models), ["3"])

    def test_wave_model_is_the_one_the_page_pairs_with_the_wind_model(self):
        cap = fetch_windguru.Capture("313168")
        cap.on_response(FakeResponse(self.spot_page))
        self.assertEqual(cap.required_models("3", self.uruguay), ("3", "83"))
        self.assertEqual(cap.required_models("117", self.uruguay), ("117", "118"))

    def test_spot_outside_the_box_is_rejected(self):
        page = copy.deepcopy(self.spot_page)
        page["spots"]["313168"].update(lat=28.95, lon=-13.59, country="Spain")
        cap = fetch_windguru.Capture("313168")
        cap.on_response(FakeResponse(page))
        with self.assertRaises(fetch_windguru.StationError) as err:
            cap.required_models("3", self.uruguay)
        self.assertFalse(err.exception.retry)
        self.assertIn("Spain", str(err.exception))

    def test_unknown_spot_and_unoffered_model(self):
        cap = fetch_windguru.Capture("313168")
        cap.on_response(FakeResponse({"tabs": [], "spots": [{"id_spot": 0}]}))
        self.assertTrue(cap.unknown_spot)
        cap = fetch_windguru.Capture("313168")
        cap.on_response(FakeResponse(self.spot_page))
        with self.assertRaises(fetch_windguru.StationError):
            cap.required_models("45", None)

    def test_api_error_is_recorded(self):
        cap = fetch_windguru.Capture("313168")
        cap.on_response(FakeResponse({"return": "error", "message": "Unauthorized!"}, status=401))
        self.assertEqual(cap.api_errors, ["HTTP 401 Unauthorized!"])

    def test_cache_requires_matching_model_and_box(self):
        with tempfile.TemporaryDirectory() as tmp:
            fetch_windguru.write_json_atomic(fetch_windguru.cache_file(Path(tmp), "313168"),
                                             self.raw)
            load = fetch_windguru.load_cached
            self.assertIsNotNone(load(Path(tmp), "313168", "3", self.uruguay, 90))
            self.assertIsNone(load(Path(tmp), "313168", "117", self.uruguay, 90))
            self.assertIsNone(load(Path(tmp), "313168", "3",
                                   fetch_windguru.Bbox("0,1,0,1"), 90))
            self.assertIsNone(load(Path(tmp), "313168", "3", self.uruguay, 0))

    def test_stations_from_spots_lists_each_station_once(self):
        ids, labels = fetch_windguru.stations_from_spots(SKILL / "references" / "spots.json")
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn("Playa Los Botes", labels["37673"])
        self.assertIn("Parque del Plata", labels["212902"])


if __name__ == "__main__":
    unittest.main()
