"""spot_maps.py — Satellite map of each spot for its card, with its ideal wind and swell.

Each card shows assets/maps/<slug>.webp (Esri World Imagery, zoom 15, north up, about 4 km a
side, made by render_maps.py from references/maps.json) under an SVG overlay:

  - an inner ring with the spot's viento_optimo and an outer ring with its swell_optimo, one
    22.5° sector per direction, in the meteorological convention (where they come FROM);
  - two live arrows, wind and swell, for the hour picked on the dial under the map or on the
    station's Windguru table. Each arrow starts on its ring at the direction the wind or swell
    comes from and points where it goes, like the table's arrows;
  - a small label with that hour's wind speed and direction, wave height, period and direction,
    and whether each falls in the ideal sector ("ideal"), one step away ("cerca", the ±1 step
    the score half-rewards) or outside it ("fuera").

The dial is a ruler of one tick per hour of the station's table, a taller tick every 3 h and a
labelled one at each day's first hour, under a fixed centre line; it scrolls with native
scroll-snap, so a swipe carries on and settles on a tick. Its hours, wind and waves are read
from the table's hour headers (data-wd, data-wk, data-sd, data-sm, data-sp), the same columns
the table draws, with the waves of wave_station when the spot has one.

With nothing picked, each map shows the middle hour of its card's best slot for the selected
period (Hoy, Mañana or Semana): the moment the card's score talks about. Hovering a column of
the table (desktop) shows that hour on every map of the station while the pointer is on it;
clicking or tapping a column, turning a dial or clicking a score in a card picks that hour for
every map of the station until the period changes.
"""

import filecmp
import json
import math
import os
import shutil
from pathlib import Path
from typing import Any

SKILL = Path(__file__).resolve().parent.parent
MAPS_JSON = SKILL / "references" / "maps.json"
MAPS_ASSETS = SKILL / "assets" / "maps"
MAPS_DIR = "maps"  # the images' folder, next to the HTML page

CARDINALS_ES = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
                "S", "SSO", "SO", "OSO", "O", "ONO", "NO", "NNO"]
ALIASES = {"SSW": "SSO", "SW": "SO", "WSW": "OSO", "W": "O", "WNW": "ONO", "NW": "NO", "NNW": "NNO"}

WIND_RING = (350, 392)
SWELL_RING = (404, 446)
COMPASS_R = 330
ATTRIBUTION = "Imágenes: Esri, Maxar, Earthstar Geographics y la comunidad de usuarios de GIS"


def load_maps(path: Path = MAPS_JSON) -> dict:
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def card_index(card: str) -> int | None:
    c = (card or "").strip().upper()
    c = ALIASES.get(c, c)
    return CARDINALS_ES.index(c) if c in CARDINALS_ES else None


def cardinal_es(degrees: float) -> str:
    return CARDINALS_ES[int(float(degrees) % 360 / 22.5 + 0.5) % 16]


def _pt(r: float, a: float) -> tuple[float, float]:
    t = math.radians(a)
    return 500 + r * math.sin(t), 500 - r * math.cos(t)


def _sector(r0: float, r1: float, a0: float, a1: float) -> str:
    x0, y0 = _pt(r1, a0)
    x1, y1 = _pt(r1, a1)
    x2, y2 = _pt(r0, a1)
    x3, y3 = _pt(r0, a0)
    return (f"M{x0:.1f} {y0:.1f}A{r1} {r1} 0 0 1 {x1:.1f} {y1:.1f}"
            f"L{x2:.1f} {y2:.1f}A{r0} {r0} 0 0 0 {x3:.1f} {y3:.1f}Z")


def ideal_indices(cards: list[str] | None) -> list[int]:
    out = []
    for c in cards or []:
        i = card_index(c)
        if i is not None and i not in out:
            out.append(i)
    return out


def _ring(kind: str, ring: tuple[int, int], indices: list[int]) -> str:
    r0, r1 = ring
    mid = (r0 + r1) / 2
    parts = [f'<circle class="rb" cx="500" cy="500" r="{mid:g}" stroke-width="{r1 - r0}"/>']
    for i in indices:
        a = i * 22.5
        parts.append(f'<path class="sec {kind}" data-i="{i}" d="{_sector(r0, r1, a - 10.6, a + 10.6)}"/>')
    return "".join(parts)


def _compass() -> str:
    parts = [f'<circle class="cmp" cx="500" cy="500" r="{COMPASS_R}"/>']
    for i, c in enumerate(CARDINALS_ES):
        a = i * 22.5
        card, main = i % 4 == 0, i % 2 == 0
        x0, y0 = _pt(COMPASS_R, a)
        x1, y1 = _pt(COMPASS_R - (24 if card else 15 if main else 9), a)
        parts.append(f'<line class="tk" x1="{x0:.1f}" y1="{y0:.1f}" x2="{x1:.1f}" y2="{y1:.1f}"/>')
        if card or main:
            x, y = _pt(COMPASS_R - (52 if card else 42), a)
            parts.append(f'<text class="{"c4" if card else "c8"}" x="{x:.1f}" y="{y:.1f}">{c}</text>')
    return "".join(parts)


def _live(kind: str, tail: float, head: float, width: float) -> str:
    """An arrow for a wind or swell from the north: tail on its ring, head toward the spot.
    The page rotates the group to the hour's direction."""
    hy = 500 - head
    ty = 500 - tail
    w = width * 1.9
    body = (f'<line x1="500" y1="{ty:g}" x2="500" y2="{hy - w * 1.1:.1f}"/>'
            f'<path d="M500 {hy:g}L{500 - w:.1f} {hy - w * 1.6:.1f}L{500 + w:.1f} {hy - w * 1.6:.1f}Z"/>'
            f'<circle cx="500" cy="{ty:g}" r="{width * .9:.1f}"/>')
    return (f'<g class="live {kind}" hidden><g class="lo">{body}</g><g class="li">{body}</g></g>')


def scale_bar(meta: dict) -> str:
    mpp = meta.get("m_per_px")
    size = meta.get("size") or 1024
    if not mpp:
        return ""
    units = 1000 * 500 / (size * mpp)
    return (f'<g class="scale"><rect x="{970 - units:.1f}" y="952" width="{units:.1f}" height="9"/>'
            f'<text x="970" y="938">500 m</text></g>')


def render_map(spot: dict, meta: dict | None, name: str) -> str:
    """The card's map figure, or "" when the spot has no map in maps.json."""
    if not meta:
        return ""
    slug = spot.get("slug") or ""
    wind = ideal_indices(spot.get("viento_optimo"))
    swell = ideal_indices(spot.get("swell_optimo"))
    svg = (f'<svg class="ov" viewBox="0 0 1000 1000" aria-hidden="true">'
           f'{_ring("wd", WIND_RING, wind)}{_ring("sw", SWELL_RING, swell)}{_compass()}'
           f'{_live("sw", SWELL_RING[0] + 21, 150, 13)}{_live("wd", WIND_RING[0] + 21, 92, 8)}'
           f'<circle class="me" cx="500" cy="500" r="11"/>{scale_bar(meta)}</svg>')
    approx = str(meta.get("src") or "").startswith("aproximada")
    where = f' title="Punto del mapa: {_attr(meta.get("src"))}"' if meta.get("src") else ""
    note = '<span class="approx">Ubicación aproximada.</span> ' if approx else ""
    return (
        f'<div class="spotmap" data-wind="{" ".join(map(str, wind))}" '
        f'data-swell="{" ".join(map(str, swell))}">'
        f'<figure class="sat"{where}>'
        f'<img src="{MAPS_DIR}/{_attr(slug)}.webp" width="800" height="800" loading="lazy" '
        f'decoding="async" alt="Vista satelital de {_attr(name)}, con el norte arriba">{svg}'
        f'<p class="mapnow" aria-live="polite"></p>'
        f'<span class="credit">Esri</span></figure>'
        f'<div class="dial" hidden><p class="dial-at"></p>'
        f'<div class="dial-track" role="slider" tabindex="0" aria-label="Hora del mapa de {_attr(name)}">'
        f'<div class="dial-ticks"></div></div></div>'
        f'<p class="map-key"><span><i class="k wd"></i>Viento ideal</span>'
        f'<span><i class="k sw"></i>Swell ideal</span>'
        f'<span class="conv">{note}Sectores: de dónde vienen. Flechas: hacia dónde van.</span></p>'
        f'</div>'
    )


def _attr(s: Any) -> str:
    return (str(s if s is not None else "").replace("&", "&amp;").replace('"', "&quot;")
            .replace("<", "&lt;").replace(">", "&gt;"))


def hour_attrs(h: dict) -> str:
    """Data attributes of a table hour header: wind dir/kt, swell dir/height/period."""
    out = []
    for key, attr, nd in (("wind_dir", "wd", 0), ("wind_kt", "wk", 0), ("swell_dir", "sd", 0),
                          ("swell_m", "sm", 1), ("swell_period_s", "sp", 0)):
        v = h.get(key)
        if v is None:
            continue
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        scale = 10 ** nd  # halves up, like the table's cells (fmt_num)
        out.append(f' data-{attr}="{math.floor(f * scale + 0.5) / scale:g}"')
    return "".join(out)


def copy_maps(out_html: str, slugs: list[str], assets: Path = MAPS_ASSETS) -> None:
    """Put each spot's image in the maps/ folder next to the page, rewriting only changed files."""
    target = Path(os.path.dirname(os.path.abspath(out_html))) / MAPS_DIR
    for slug in slugs:
        src = assets / f"{slug}.webp"
        if not src.exists():
            continue
        dst = target / src.name
        if dst.exists() and filecmp.cmp(src, dst, shallow=False):
            continue
        target.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)


MAP_CSS = """
/* spot map */
.spotmap { margin: 4px 0 12px; --wd: #2ee6d6; --sw: #ffb020; }
.spotmap .sat { position: relative; margin: 0; aspect-ratio: 1 / 1; border-radius: 12px; overflow: hidden;
                background: #0b1622; }
.spotmap .sat img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; display: block; }
.spotmap svg.ov { position: absolute; inset: 0; width: 100%; height: 100%; display: block; overflow: visible;
                  font-family: inherit; }
svg.ov .rb { fill: none; stroke: rgba(6,12,22,.38); }
svg.ov .sec { fill-opacity: .92; stroke: rgba(6,12,22,.7); stroke-width: 2; transition: fill-opacity .2s; }
svg.ov .sec.wd { fill: var(--wd); } svg.ov .sec.sw { fill: var(--sw); }
svg.ov .cmp { fill: none; stroke: rgba(255,255,255,.75); stroke-width: 2.5; }
svg.ov .tk { stroke: #fff; stroke-width: 3; }
svg.ov text { fill: #fff; text-anchor: middle; dominant-baseline: central; paint-order: stroke;
              stroke: rgba(0,0,0,.75); stroke-width: 7px; stroke-linejoin: round; }
svg.ov .c4 { font-size: 46px; font-weight: 800; } svg.ov .c8 { font-size: 28px; font-weight: 700; }
svg.ov .me { fill: #fff; stroke: #0b1020; stroke-width: 5; }
svg.ov .scale rect { fill: #fff; stroke: #0b1020; stroke-width: 2; }
svg.ov .scale text { font-size: 26px; font-weight: 700; text-anchor: end; }
svg.ov .live[hidden] { display: none; }
svg.ov .live { transform-origin: 500px 500px; transition: transform .35s cubic-bezier(.3,.7,.3,1); }
svg.ov .live .lo { stroke: rgba(4,8,16,.85); fill: rgba(4,8,16,.85); stroke-linejoin: round; }
svg.ov .live .li { stroke-linejoin: round; }
svg.ov .live.wd .lo { stroke-width: 15; } svg.ov .live.wd .li { stroke-width: 8; }
svg.ov .live.sw .lo { stroke-width: 21; } svg.ov .live.sw .li { stroke-width: 13; }
svg.ov .live.wd .li { stroke: var(--wd); fill: var(--wd); } svg.ov .live.sw .li { stroke: var(--sw); fill: var(--sw); }
svg.ov .live line { stroke-linecap: round; }
svg.ov .live.out .li line { stroke-dasharray: 2 26; }
svg.ov .live.out .li { opacity: .9; }
svg.ov .live.in .lo { stroke: #fff; fill: #fff; }
.spotmap .mapnow { position: absolute; left: 8px; bottom: 8px; margin: 0; max-width: calc(100% - 70px);
                   display: grid; gap: 1px; padding: 5px 8px; border-radius: 8px; font-size: 11px; line-height: 1.35;
                   font-weight: 650; color: #fff; background: rgba(6,12,22,.72); pointer-events: none; }
.spotmap .mapnow:empty { display: none; }
.spotmap .mapnow span { display: flex; align-items: center; gap: 5px; white-space: nowrap; }
.spotmap .mapnow em { font-style: normal; font-weight: 700; font-size: 10px; letter-spacing: .03em;
                      padding: 0 5px; border-radius: 999px; background: rgba(255,255,255,.16); }
.spotmap .mapnow em.in { background: #fff; color: #06101c; }
.spotmap .mapnow i, .spotmap .map-key i { display: inline-block; width: 12px; height: 4px; border-radius: 2px; flex: none; }
.spotmap i.wd { background: var(--wd); } .spotmap i.sw { background: var(--sw); height: 6px; }
.spotmap .credit { position: absolute; right: 6px; top: 5px; font-size: 9px; color: rgba(255,255,255,.8);
                   text-shadow: 0 0 3px #000; pointer-events: none; }
.spotmap .map-key { margin: 6px 2px 0; display: flex; flex-wrap: wrap; gap: 2px 12px; font-size: 11.5px;
                    color: var(--muted); align-items: center; }
.spotmap .map-key span { display: inline-flex; align-items: center; gap: 5px; }
.spotmap .map-key .conv { display: inline; }
.spotmap .approx { color: var(--mid-fg); font-weight: 600; }

/* hour dial: a ruler of one tick per hour that snaps under a fixed centre line */
.dial { position: relative; margin: 8px 0 0; color: var(--text); --tick: 12px; }
.dial-at { margin: 0 0 2px; text-align: center; font-size: 12.5px; font-weight: 700; letter-spacing: .01em;
           font-variant-numeric: tabular-nums; }
.dial-at small { font-weight: 600; color: var(--muted); }
.dial-track { position: relative; height: 40px; overflow-x: auto; overflow-y: hidden; cursor: grab;
              scroll-snap-type: x mandatory; overscroll-behavior-x: contain; scrollbar-width: none;
              touch-action: pan-x; border-radius: 8px;
              -webkit-mask: linear-gradient(90deg, transparent, #000 28%, #000 72%, transparent);
              mask: linear-gradient(90deg, transparent, #000 28%, #000 72%, transparent); }
.dial-track::-webkit-scrollbar { display: none; }
.dial-track.drag { cursor: grabbing; scroll-snap-type: none; }
.dial-track:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.dial-ticks { display: flex; height: 100%; width: max-content; padding: 0 calc(50% - var(--tick) / 2); }
.dial-ticks i { position: relative; flex: none; width: var(--tick); height: 100%; scroll-snap-align: center; }
.dial-ticks i::before { content: ""; position: absolute; left: 50%; top: 9px; width: 1px; height: 9px;
                        background: currentColor; opacity: .45; }
.dial-ticks i.m3::before { height: 15px; top: 6px; opacity: .8; width: 1.5px; }
.dial-ticks i.n::before { opacity: .22; }
.dial-ticks i.n.m3::before { opacity: .4; }
.dial-ticks i.day::before { height: 22px; top: 2px; width: 2px; opacity: 1; }
.dial-ticks i b { position: absolute; left: 50%; bottom: 0; font-size: 9.5px; font-weight: 700; font-style: normal;
                  line-height: 1; white-space: nowrap; color: var(--muted); }
.dial::after { content: ""; position: absolute; left: 50%; bottom: 12px; width: 2px; height: 28px;
               margin-left: -1px; border-radius: 1px; background: var(--accent); pointer-events: none; }
table.wg .cur { box-shadow: inset 0 0 0 999px color-mix(in srgb, var(--text) 12%, transparent); }
table.wg thead tr:nth-child(2) th.cur { color: var(--bg); background: var(--text); box-shadow: none; }
table.wg[data-maps] thead tr:nth-child(2) th[data-d], table.wg[data-maps] tbody td { cursor: pointer; }
"""

MAP_JS = r"""
(function () {
  var WD = ['Dom', 'Lun', 'Mar', 'Mié', 'Jue', 'Vie', 'Sáb'];
  var WDL = ['Domingo', 'Lunes', 'Martes', 'Miércoles', 'Jueves', 'Viernes', 'Sábado'];
  var CARD = ['N', 'NNE', 'NE', 'ENE', 'E', 'ESE', 'SE', 'SSE', 'S', 'SSO', 'SO', 'OSO', 'O', 'ONO', 'NO', 'NNO'];
  var STATUS = {in: 'ideal', near: 'cerca', out: 'fuera'};
  function num(el, k) { var v = el.getAttribute('data-' + k); return v === null || v === '' ? null : +v; }
  function each(list, fn) { Array.prototype.forEach.call(list, fn); }
  function cardOf(deg) { return Math.round(((deg % 360) + 360) % 360 / 22.5) % 16; }
  function fmt(v, d) { return (Math.round(v * Math.pow(10, d)) / Math.pow(10, d)).toFixed(d); }
  function judge(deg, ideal) {
    if (deg === null || !ideal.length) return null;
    var c = cardOf(deg), best = 9;
    ideal.forEach(function (i) { var d = Math.abs(c - i); best = Math.min(best, Math.min(d, 16 - d)); });
    return best === 0 ? 'in' : best === 1 ? 'near' : 'out';
  }
  function dayParts(date) {
    var p = date.split('-'), d = new Date(+p[0], p[1] - 1, +p[2]);
    return {short: WD[d.getDay()] + ' ' + (+p[2]), long: WDL[d.getDay()] + ' ' + (+p[2])};
  }

  function Station(section) {
    var table = section.querySelector('table.wg');
    this.section = section;
    this.table = table;
    this.hours = [];
    this.maps = [];
    this.pinned = null;
    this.hover = null;
    if (!table) return;
    var heads = table.tHead.rows[1].cells, self = this;
    for (var i = 1; i < heads.length; i++) {
      var th = heads[i], date = th.getAttribute('data-d');
      this.hours.push({col: i, date: date, h: +th.textContent, s: th.getAttribute('data-s'),
        night: th.classList.contains('n'), wd: num(th, 'wd'), wk: num(th, 'wk'), sd: num(th, 'sd'),
        sm: num(th, 'sm'), sp: num(th, 'sp'), day: dayParts(date)});
    }
    if (!this.hours.length) return;
    table.setAttribute('data-maps', '');
    each(section.querySelectorAll('.spotmap'), function (el) { self.maps.push(new SpotMap(el, self)); });
    if (!this.maps.length) return;
    function colOf(target) {
      var cell = target.closest && target.closest('td, th');
      if (!cell || !table.contains(cell)) return null;
      var row = cell.parentNode;
      if (row.parentNode.tagName === 'THEAD' && row !== table.tHead.rows[1]) return null;
      if (row.classList.contains('slot-row')) return null;
      return cell.cellIndex >= 1 ? cell.cellIndex - 1 : null;
    }
    table.addEventListener('pointerover', function (e) {
      if (e.pointerType !== 'mouse') return;
      var i = colOf(e.target);
      if (i !== null && i !== self.hover) { self.hover = i; self.render(); }
    });
    table.addEventListener('pointerleave', function (e) {
      if (e.pointerType !== 'mouse' || self.hover === null) return;
      self.hover = null; self.render();
    });
    table.addEventListener('click', function (e) {
      var i = colOf(e.target);
      if (i === null) return;
      self.hover = null; self.pin(i, null);
    });
  }
  Station.prototype.slotMiddle = function (date, slot) {
    var cols = [];
    this.hours.forEach(function (h, i) { if (h.date === date && h.s === slot) cols.push(i); });
    return cols.length ? cols[Math.floor((cols.length - 1) / 2)] : null;
  };
  Station.prototype.pin = function (i, from) {
    this.pinned = i;
    this.render(from);
    if (from) this.reveal(i);
  };
  Station.prototype.reveal = function (i) {
    var wrap = this.table.parentNode, th = this.table.tHead.rows[1].cells[i + 1];
    var lbl = this.table.tHead.rows[1].cells[0].offsetWidth;
    var left = th.offsetLeft, right = left + th.offsetWidth;
    if (left - lbl < wrap.scrollLeft || right > wrap.scrollLeft + wrap.clientWidth) {
      wrap.scrollLeft = Math.max(0, left - lbl - (wrap.clientWidth - lbl) / 2);
    }
  };
  Station.prototype.render = function (from) {
    var picked = this.hover !== null ? this.hover : this.pinned, self = this;
    this.maps.forEach(function (m) {
      var i = picked !== null ? picked : m.fallback();
      m.show(i, picked === null && i !== null, m.dial !== from);
    });
    each(this.table.querySelectorAll('.cur'), function (c) { c.classList.remove('cur'); });
    if (picked === null) return;
    each(this.table.rows, function (row, r) {
      if (r === 0 || row.classList.contains('slot-row')) return;
      var cell = row.cells[picked + 1];
      if (cell) cell.classList.add('cur');
    });
  };

  function SpotMap(el, station) {
    var self = this;
    this.el = el;
    this.station = station;
    this.card = el.closest('.spot');
    this.ideal = {
      wd: (el.getAttribute('data-wind') || '').split(' ').filter(Boolean).map(Number),
      sw: (el.getAttribute('data-swell') || '').split(' ').filter(Boolean).map(Number)
    };
    this.arrows = {wd: el.querySelector('.live.wd'), sw: el.querySelector('.live.sw')};
    this.angle = {wd: null, sw: null};
    this.now = el.querySelector('.mapnow');
    this.at = el.querySelector('.dial-at');
    this.track = el.querySelector('.dial-track');
    this.ticks = el.querySelector('.dial-ticks');
    this.idx = null;
    this.built = false;
    this.dial = this.track;
    el.querySelector('.dial').hidden = false;
    this.track.setAttribute('aria-valuemin', 0);
    this.track.setAttribute('aria-valuemax', station.hours.length - 1);
    if ('IntersectionObserver' in window) {
      new IntersectionObserver(function (entries) {
        entries.forEach(function (en) { if (en.isIntersecting) self.build(); });
      }, {rootMargin: '200px'}).observe(this.track);
    } else {
      this.build();
    }
  }
  SpotMap.prototype.fallback = function () {
    var view = document.documentElement.getAttribute('data-view');
    var btn = this.card && this.card.querySelector('td.best-' + view + ' button.go');
    if (!btn) return null;
    return this.station.slotMiddle(btn.getAttribute('data-go-d'), btn.getAttribute('data-go-s'));
  };
  SpotMap.prototype.build = function () {
    if (this.built) { this.center(); return; }
    this.built = true;
    var html = [], self = this, tw;
    this.station.hours.forEach(function (h, i) {
      var first = i === 0 || self.station.hours[i - 1].date !== h.date;
      var cls = (first ? 'day ' : '') + (h.h % 3 === 0 ? 'm3 ' : '') + (h.night ? 'n' : '');
      html.push('<i class="' + cls.trim() + '">' + (first ? '<b>' + h.day.short + '</b>' : '') + '</i>');
    });
    this.ticks.innerHTML = html.join('');
    tw = function () { return self.ticks.firstChild ? self.ticks.firstChild.offsetWidth || 12 : 12; };
    this.tw = tw;
    var raf = null, drag = null;
    this.track.addEventListener('scroll', function () {
      if (raf) return;
      raf = requestAnimationFrame(function () {
        raf = null;
        if (self.quiet) { self.quiet = false; return; }
        var i = Math.max(0, Math.min(self.station.hours.length - 1, Math.round(self.track.scrollLeft / tw())));
        if (i !== self.idx || self.station.pinned !== i) {
          self.station.hover = null;
          self.station.pin(i, self.track);
        }
      });
    }, {passive: true});
    this.track.addEventListener('pointerdown', function (e) {
      self.mouse = e.pointerType === 'mouse';
      if (!self.mouse || e.button !== 0) return;
      drag = {x: e.clientX, left: self.track.scrollLeft, moved: false};
      self.track.setPointerCapture(e.pointerId);
    });
    this.track.addEventListener('pointermove', function (e) {
      if (!drag) return;
      var dx = e.clientX - drag.x;
      if (Math.abs(dx) > 3) { drag.moved = true; self.track.classList.add('drag'); }
      self.track.scrollLeft = drag.left - dx;
    });
    function end(e) {
      if (!drag) return;
      var moved = drag.moved;
      drag = null;
      self.track.classList.remove('drag');
      if (moved) {
        self.go(Math.round(self.track.scrollLeft / tw()), true);
      } else {
        var r = self.track.getBoundingClientRect();
        var i = self.idx + Math.round((e.clientX - (r.left + r.width / 2)) / tw());
        self.go(i, true);
      }
    }
    this.track.addEventListener('pointerup', end);
    this.track.addEventListener('click', function (e) {
      if (self.mouse) return;
      var r = self.track.getBoundingClientRect();
      self.go(self.idx + Math.round((e.clientX - (r.left + r.width / 2)) / tw()), true);
    });
    this.track.addEventListener('pointercancel', end);
    this.track.addEventListener('keydown', function (e) {
      var step = {ArrowLeft: -1, ArrowRight: 1, ArrowDown: -1, ArrowUp: 1, PageDown: -24, PageUp: 24}[e.key];
      var n = self.station.hours.length, i = self.idx === null ? 0 : self.idx;
      if (e.key === 'Home') i = 0; else if (e.key === 'End') i = n - 1;
      else if (step) i += step * (e.shiftKey && Math.abs(step) === 1 ? 3 : 1); else return;
      e.preventDefault();
      self.go(i, false);
    });
    this.center();
  };
  SpotMap.prototype.go = function (i, smooth) {
    i = Math.max(0, Math.min(this.station.hours.length - 1, i));
    this.station.hover = null;
    this.station.pin(i, this.track);
    this.track.scrollTo({left: i * this.tw(), behavior: smooth ? 'smooth' : 'auto'});
  };
  SpotMap.prototype.center = function () {
    if (!this.built || this.idx === null || !this.track.clientWidth) return;
    var left = this.idx * this.tw();
    if (Math.abs(this.track.scrollLeft - left) > 1) { this.quiet = true; this.track.scrollLeft = left; }
  };
  SpotMap.prototype.turn = function (kind, deg) {
    var g = this.arrows[kind];
    if (deg === null) { g.setAttribute('hidden', ''); return; }
    var prev = this.angle[kind], a = deg;
    if (prev !== null) a = prev + ((((deg - prev) % 360) + 540) % 360 - 180);
    this.angle[kind] = a;
    g.removeAttribute('hidden');
    g.style.transform = 'rotate(' + a + 'deg)';
  };
  SpotMap.prototype.show = function (i, isDefault, moveDial) {
    var h = i === null ? null : this.station.hours[i], self = this;
    this.idx = i;
    each(this.el.querySelectorAll('.sec.hit'), function (s) { s.classList.remove('hit'); });
    if (!h) {
      this.turn('wd', null); this.turn('sw', null);
      this.now.textContent = ''; this.at.textContent = '';
      return;
    }
    var lines = [];
    [['wd', h.wd, h.wk !== null ? fmt(h.wk, 0) + ' kt' : '', 'Viento'],
     ['sw', h.sd, h.sm !== null ? fmt(h.sm, 1) + ' m' + (h.sp !== null ? ' · ' + fmt(h.sp, 0) + ' s' : '') : '', 'Ola']
    ].forEach(function (k) {
      var kind = k[0], deg = k[1], st = judge(deg, self.ideal[kind]), g = self.arrows[kind];
      self.turn(kind, deg);
      g.classList.remove('in', 'near', 'out');
      if (st) g.classList.add(st);
      if (deg === null) {
        lines.push('<span><i class="' + kind + '"></i>' + k[3] + ': sin datos</span>');
        return;
      }
      if (st === 'in') {
        var hit = self.el.querySelector('.sec.' + kind + '[data-i="' + cardOf(deg) + '"]');
        if (hit) hit.classList.add('hit');
      }
      lines.push('<span><i class="' + kind + '"></i>' + k[3] + ' ' + CARD[cardOf(deg)] + ' ' + k[2] +
                 (st ? ' <em class="' + st + '">' + STATUS[st] + '</em>' : '') + '</span>');
    });
    this.now.innerHTML = lines.join('');
    this.at.innerHTML = h.day.short + ' · ' + h.h + ' h' + (isDefault ? ' <small>· mejor momento</small>' : '');
    this.track.setAttribute('aria-valuenow', i);
    this.track.setAttribute('aria-valuetext', h.day.long + ', ' + h.h + ' h');
    if (moveDial) this.center();
  };

  var stations = [];
  each(document.querySelectorAll('.station'), function (s) {
    var st = new Station(s);
    if (st.maps.length) { stations.push(st); st.render(); }
  });
  document.addEventListener('click', function (e) {
    var btn = e.target.closest && e.target.closest('button.go');
    if (!btn) return;
    stations.forEach(function (st) {
      if (!st.section.contains(btn)) return;
      var i = st.slotMiddle(btn.getAttribute('data-go-d'), btn.getAttribute('data-go-s'));
      if (i !== null) { st.hover = null; st.pin(i, null); }
    });
  });
  new MutationObserver(function () {
    stations.forEach(function (st) { st.pinned = null; st.hover = null; st.render(); });
  }).observe(document.documentElement, {attributes: true, attributeFilter: ['data-view']});
  window.addEventListener('resize', function () {
    stations.forEach(function (st) { st.maps.forEach(function (m) { m.center(); }); });
  });
})();
"""
