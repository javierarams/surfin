#!/usr/bin/env python3
"""score_spots.py — Score every spot in spots.json against the normalized Windguru forecast.

Usage:
    python3 score_spots.py <normalized.json> <spots.json>
    python3 score_spots.py <normalized.json> <spots.json> --region "Maldonado"

Input:
    normalized.json: output of parse_windguru.py (stations → days → hours)
    spots.json:      references/spots.json

Output (stdout): JSON
    {
      "by_day": [
        {
          "date": "2026-05-22",
          "weekday": "friday",
          "best": [
            {"spot": "Montoya", "slug": "montoya", "region": "Maldonado",
             "slot": "tarde", "score": 78, "rating": "good", "surfable": true,
             "components": {"wind": 40, "swell_dir": 15, "wave": 23},
             "wind": "...", "swell": "...", "flags": ["🔥 potente"],
             "slots": {"manana": {"score": 41, ..., "from": "06:00", "to": "12:00"},
                       "tarde":  {"score": 78, ..., "from": "12:00", "to": "19:42"}}},
            ...
          ]
        }
      ]
    }

Every day is scored per slot: Mañana 06-12 and Tarde 12-21 (local time), each cut to the
station's daylight (sunrise to sunset). Night hours are not scored. Each daylight hour of a
slot is scored with the rules below and the slot takes the mean of every component over its
hours (an hour without wave data counts for the wind only). The day's row carries the best
slot's numbers, so "best" is ranked by the best slot of each spot.

Scoring (per spot, per hour):
  Wind match (40 pts):    direction matches viento_optimo +40, ±1 step +20, onshore -20
  Swell direction (30):   matches swell_optimo +30, ±1 step +15
  Wave size (30):         >0.5m & >8s +15, >1.0m & >10s +30, >1.5m & >12s +30 + "🔥 potente"

Picado (opt-in per spot, "picado" in spots.json): an hour whose wind comes from one of
picado.viento at >= picado.viento_min_kt and whose waves are >= picado.ola_min_m is storm
wind chop (for Playa Honda, a southerly storm's), which the spot surfs. In that hour the wind
scores at least 0 (no onshore penalty) and the waves score by height alone (>0.5m +15, >1.0m
+30), never below the rules above; a slot with such an hour carries the flag "🌊 picado".
Spots without the setting and hours below its thresholds score as above.

Threshold: slot score ≥ 50 AND the slot's max swell > 0.3 m
Rating: ✅ good ≥70   ⚠️ mid 50–69   ❌ bad <50

A spot whose beach makes surfable waves of a shorter swell may set "ola_periodo_min_s" in
spots.json (only La Aguada for now): the period its waves need for the +15 of the wave size
rule, in place of 8 s. The +30 and "🔥 potente" rules keep their periods.

Swell grande (opt-in per spot, "swell_grande" in spots.json, only La Aguada for now): a spot
that also works with a big swell from directions outside swell_optimo lists them in
swell_grande.swell. An hour whose swell comes from one of them and is >= swell_grande.ola_min_m
scores the swell direction as if it were optimal (+30); a slot with such an hour carries the flag "🧭 swell grande". Below that height those
directions score as above.

Every spot is scored against the station in its own windguru_id. A spot whose station has no
wave forecast may name another station in "wave_station": its hours then take the swell fields
from that station's hour at the same local time, while wind stays with windguru_id. If
normalized.json has no forecast for one of these stations, the script names the spots and exits
with status 1.
"""

import argparse
import json
import math
import sys

from parse_windguru import circular_mean, deg_to_cardinal

CARDINALS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
             "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]

# Map Spanish abbreviations (used in spots.json) to English equivalents
NORMALIZE_CARD = {"SO": "SW", "O": "W", "NO": "NW",
                  "SSO": "SSW", "OSO": "WSW", "ONO": "WNW", "NNO": "NNW"}


def norm_card(c: str | None) -> str | None:
    if not c:
        return None
    c = c.upper()
    return NORMALIZE_CARD.get(c, c)


def card_index(c: str | None) -> int | None:
    c = norm_card(c)
    return CARDINALS.index(c) if c in CARDINALS else None


def card_distance(a: str, b: str) -> int | None:
    """Circular distance between two cardinals (0–8)."""
    ia, ib = card_index(a), card_index(b)
    if ia is None or ib is None:
        return None
    d = abs(ia - ib)
    return min(d, 16 - d)


def is_opposite(a: str, b: str) -> bool:
    d = card_distance(a, b)
    return d is not None and d >= 7  # 7 or 8 cardinals apart = ~opposite


def score_wind(forecast_card: str | None, optimal: list[str]) -> int:
    if not forecast_card or not optimal:
        return 0
    for o in optimal:
        if card_distance(forecast_card, o) == 0:
            return 40
    for o in optimal:
        d = card_distance(forecast_card, o)
        if d is not None and d == 1:
            return 20
    # Onshore penalty: opposite of any optimal direction
    for o in optimal:
        if is_opposite(forecast_card, o):
            return -20
    return 0


def score_swell_dir(forecast_card: str | None, optimal: list[str]) -> int:
    if not forecast_card or not optimal:
        return 0
    for o in optimal:
        if card_distance(forecast_card, o) == 0:
            return 30
    for o in optimal:
        d = card_distance(forecast_card, o)
        if d is not None and d == 1:
            return 15
    return 0


MIN_PERIOD_S = 8


def score_wave(height_m: float | None, period_s: float | None,
               min_period_s: float = MIN_PERIOD_S) -> tuple[int, list[str]]:
    """Wave size points and flags; min_period_s is the period the +15 needs (see
    "ola_periodo_min_s")."""
    flags: list[str] = []
    if height_m is None or period_s is None:
        return 0, flags
    if height_m > 1.5 and period_s > 12:
        flags.append("🔥 potente")
        return 30, flags
    if height_m > 1.0 and period_s > 10:
        return 30, flags
    if height_m > 0.5 and period_s > min_period_s:
        return 15, flags
    return 0, flags


PICADO_FLAG = "🌊 picado"


def score_wave_height(height_m: float) -> int:
    """Wave size by height alone, for picado: storm chop is short-period by nature."""
    if height_m > 1.0:
        return 30
    if height_m > 0.5:
        return 15
    return 0


def is_picado(picado: dict | None, hour: dict) -> bool:
    """Whether the hour meets the spot's picado setting: wind from one of its directions at
    or above its speed, and waves at or above its height."""
    if not picado:
        return False
    kt, card, height = hour.get("wind_kt"), hour.get("wind_card"), hour.get("swell_m")
    if kt is None or card is None or height is None:
        return False
    return (any(card_distance(card, d) == 0 for d in picado.get("viento", []))
            and kt >= picado["viento_min_kt"] and height >= picado["ola_min_m"])


def rate(score: int) -> str:
    if score >= 70:
        return "good"
    if score >= 50:
        return "mid"
    return "bad"


SLOTS = (("manana", "Mañana", "06:00", "12:00"),
         ("tarde", "Tarde", "12:00", "21:00"))


def slot_window(start: str, end: str, sunrise: str | None, sunset: str | None) -> tuple[str, str]:
    return max(start, sunrise or start), min(end, sunset or end)


def slot_of(local: str, sunrise: str | None, sunset: str | None) -> str | None:
    """Slot key of an hour ("HH:MM", local time), or None at night or outside every slot."""
    for key, _, start, end in SLOTS:
        lo, hi = slot_window(start, end, sunrise, sunset)
        if lo <= local < hi:
            return key
    return None


def half_up(value: float) -> int:
    return math.floor(value + 0.5)


def mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def score_hour(spot: dict, hour: dict) -> dict:
    """Components for one forecast hour; None where the hour lacks the data."""
    wave = None
    potente = False
    if hour.get("swell_m") is not None and hour.get("swell_period_s") is not None:
        wave, flags = score_wave(hour["swell_m"], hour["swell_period_s"],
                                 spot.get("ola_periodo_min_s", MIN_PERIOD_S))
        potente = bool(flags)
    wind = (score_wind(hour["wind_card"], spot.get("viento_optimo", []))
            if hour.get("wind_card") else None)
    picado = False
    if is_picado(spot.get("picado"), hour):
        picado_wind = max(wind, 0)
        picado_wave = max(wave or 0, score_wave_height(hour["swell_m"]))
        picado = (picado_wind, picado_wave) != (wind, wave)
        wind, wave = picado_wind, picado_wave
    return {
        "wind": wind,
        "swell_dir": (score_swell_dir(hour["swell_card"], spot.get("swell_optimo", []))
                      if hour.get("swell_card") else None),
        "wave": wave,
        "potente": potente,
        "picado": picado,
    }


SWELL_GRANDE_FLAG = "🧭 swell grande"


def with_swell_grande(spot: dict, hour: dict, components: dict) -> dict:
    """The hour's components with the spot's "swell_grande" applied: a swell from one of
    swell_grande.swell and at least swell_grande.ola_min_m scores its direction +30.
    "swell_grande" says whether that raised the score."""
    setting, card, height = spot.get("swell_grande"), hour.get("swell_card"), hour.get("swell_m")
    if (setting and card and height is not None and height >= setting["ola_min_m"]
            and any(card_distance(card, d) == 0 for d in setting["swell"])
            and (components["swell_dir"] or 0) < 30):
        return {**components, "swell_dir": 30, "swell_grande": True}
    return {**components, "swell_grande": False}


def score_spot_slot(spot: dict, hours: list[dict], window: tuple[str, str]) -> dict:
    per_hour = [with_swell_grande(spot, h, score_hour(spot, h)) for h in hours]
    components = {}
    for key in ("wind", "swell_dir", "wave"):
        avg = mean([c[key] for c in per_hour if c[key] is not None])
        components[key] = half_up(avg) if avg is not None else 0
    total = sum(components.values())

    winds = [h["wind_kt"] for h in hours if h.get("wind_kt") is not None]
    wind_dirs = [h["wind_dir"] for h in hours if h.get("wind_dir") is not None]
    swells = [h["swell_m"] for h in hours if h.get("swell_m") is not None]
    periods = [h["swell_period_s"] for h in hours if h.get("swell_period_s") is not None]
    swell_dirs = [h["swell_dir"] for h in hours if h.get("swell_dir") is not None]
    wind_card = deg_to_cardinal(circular_mean(wind_dirs))
    swell_card = deg_to_cardinal(circular_mean(swell_dirs))
    swell_max = round(max(swells), 2) if swells else None
    period_max = round(max(periods), 1) if periods else None
    wind_avg = round(sum(winds) / len(winds), 1) if winds else None
    wind_max = round(max(winds), 1) if winds else None

    slot = {
        "score": total,
        "rating": rate(total),
        "surfable": total >= 50 and (swell_max or 0) > 0.3,
        "components": components,
        "wind": f"{wind_card or '?'} {wind_avg if wind_avg is not None else '?'}kt"
                f" (max {wind_max if wind_max is not None else '?'}kt)",
        "swell": (f"{swell_max}m / {period_max}s {swell_card or '?'}"
                  if swell_max is not None else "sin datos de oleaje"),
        "flags": (["🔥 potente"] if any(c["potente"] for c in per_hour) else [])
                 + ([PICADO_FLAG] if any(c["picado"] for c in per_hour) else []),
        "from": window[0],
        "to": window[1],
    }
    if any(c["swell_grande"] for c in per_hour):
        slot["flags"].append(SWELL_GRANDE_FLAG)
    return slot


def score_spot_day(spot: dict, day: dict, sunrise: str | None, sunset: str | None) -> dict | None:
    """Score every slot of the day from its daylight hours. The day's row carries the
    best slot's numbers (the earlier slot wins a tie) and every slot under "slots";
    None when no daylight hour of the day falls in a slot."""
    by_slot: dict[str, list[dict]] = {}
    for hour in day.get("hours", []):
        key = slot_of(hour.get("local", ""), sunrise, sunset)
        if key:
            by_slot.setdefault(key, []).append(hour)
    slots = {key: score_spot_slot(spot, by_slot[key], slot_window(start, end, sunrise, sunset))
             for key, _, start, end in SLOTS if key in by_slot}
    if not slots:
        return None
    best = max(slots, key=lambda k: slots[k]["score"])
    row = slots[best]
    return {
        "spot": spot.get("name"),
        "slug": spot.get("slug"),
        "region": spot.get("region"),
        "slot": best,
        **{k: row[k] for k in ("score", "rating", "surfable", "components", "wind", "swell",
                               "flags")},
        "slots": slots,
        "windguru_id": spot.get("windguru_id"),
    }


SWELL_FIELDS = ("swell_m", "swell_period_s", "swell_dir", "swell_card")


def with_waves_from(day: dict, wave_day: dict | None) -> dict:
    """The day's hours with the swell fields of the wave station's hour at the same local time
    (None where that station has no such hour)."""
    waves = {h.get("local"): h for h in (wave_day or {}).get("hours", [])}
    hours = []
    for hour in day.get("hours", []):
        wave = waves.get(hour.get("local"), {})
        hours.append({**hour, **{k: wave.get(k) for k in SWELL_FIELDS}})
    return {**day, "hours": hours}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("normalized", help="Path to normalized.json from parse_windguru.py")
    ap.add_argument("spots", help="Path to spots.json")
    ap.add_argument("--region", help="Filter to spots in this region")
    ap.add_argument("--min-score", type=int,
                    help="Drop spots whose best slot of the day scores below this (default: keep all)")
    ap.add_argument("--top", type=int, default=10,
                    help="Top N spots per day, 0 for all (default: 10)")
    args = ap.parse_args(argv)

    with open(args.normalized) as f:
        normalized = json.load(f)
    with open(args.spots) as f:
        spots = json.load(f)

    if args.region:
        spots = [s for s in spots if (s.get("region") or "").lower() == args.region.lower()]
        if not spots:
            sys.exit(f"no spots in region {args.region!r}")

    stations = normalized.get("stations", {})
    if not stations:
        sys.exit("no stations in normalized input")

    missing = [f"  {s.get('slug')}: {label} {s.get(key)}" for s in spots
               for key, label in (("windguru_id", "station"), ("wave_station", "wave station"))
               if (key == "windguru_id" or s.get(key))
               and not stations.get(str(s.get(key) or ""), {}).get("days")]
    if missing:
        print("no Windguru forecast for these spots' stations:", *missing, sep="\n",
              file=sys.stderr)
        return 1

    days_by_station = {sid: {d["date"]: d for d in st["days"]} for sid, st in stations.items()}
    all_dates = sorted({date for days in days_by_station.values() for date in days})

    by_day = []
    for date_key in all_dates:
        scored = []
        weekday = None
        for spot in spots:
            sid = str(spot["windguru_id"])
            day = days_by_station[sid].get(date_key)
            if day is None:
                continue
            weekday = day["weekday"]
            wave_sid = str(spot.get("wave_station") or "")
            if wave_sid:
                day = with_waves_from(day, days_by_station[wave_sid].get(date_key))
            row = score_spot_day(spot, day, stations[sid].get("sunrise"),
                                 stations[sid].get("sunset"))
            if row is None:
                continue
            row["station_id"] = sid
            if wave_sid:
                row["wave_station_id"] = wave_sid
            elif not stations[sid].get("wave_model_name"):
                for scored_slot in (row, *row["slots"].values()):
                    scored_slot["swell"] = "Windguru no publica oleaje para esta estación"
            scored.append(row)
        if not scored:
            continue
        if args.min_score is not None:
            scored = [s for s in scored if s["score"] >= args.min_score]
        scored.sort(key=lambda x: x["score"], reverse=True)
        by_day.append({
            "date": date_key,
            "weekday": weekday,
            "best": scored[: args.top] if args.top > 0 else scored,
        })

    used = sorted({str(s[k]) for s in spots for k in ("windguru_id", "wave_station")
                   if s.get(k)}, key=int)
    first = stations[used[0]]
    wind_names = sorted({stations[i].get("model_name") for i in used} - {None})
    wave_names = sorted({stations[i].get("wave_model_name") for i in used} - {None})
    model = " + ".join(", ".join(names) for names in (wind_names, wave_names) if names)
    json.dump({
        "by_day": by_day,
        "source": {
            "stations_used": used,
            "model": model or first.get("model"),
            "initdate_utc": first.get("initdate_utc"),
            "wave_initdate_utc": first.get("wave_initdate_utc"),
        }
    }, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
