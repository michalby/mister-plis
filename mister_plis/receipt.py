"""The protocol on a thermal receipt printer: a short strip of paper to take to the balance, instead of an A4 sheet.

The printer is any driverless IPP printer for receipts — made for an ESP32-driven 58 mm printer that speaks IPP over
the network and over a USB cable (the same IPP messages, framed on the serial line: "IPP <length>", chunks of the size
"GO <n>" names, each acknowledged with "+", then "IPPR <length>" and the answer). Nothing is installed on the computer.

The receipt is drawn here, one pixel per printer dot (384 dots = 48 mm on 58 mm paper, 576 on 80 mm, 203 dpi), and sent
as a single page of PWG raster (``black_1``) exactly as long as its content. It has:

- the protocol's title, the date and the person;
- "To fetch": every container the protocol needs, with its inventory number and storage place (when a module knows
  them: ``Hooks.find_reagents``), each with a tick box;
- each result: its number and heading, the container next to it, the main numbers large (the metrics a tool marks as
  highlighted), the recipe sentence, warnings; "everything" adds the other numbers and the tables.

The printer's settings are lab-wide (Settings → Exports & printing, or ``[receipt_printer]`` in the lab file), kept in
``<data>/receipt_printer.json``.
"""

from __future__ import annotations

import glob
import http.client
import io
import json
import os
import re
import struct
import threading
import time
from dataclasses import asdict, dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

from PIL import Image, ImageDraw

from .errors import ToolError
from .fileio import write_json_atomic
from .labels import _bold, _fonts, _runs

DPI = 203
PAPER = {58: 384, 80: 576}  # paper width (mm) → printable dots
CONNECTIONS = ("", "network", "usb")
SPEEDS = {1: 2500, 2: 5000, 3: 8000}  # the IPP print-speed of each level, hundredths of mm/s
MAX_HEIGHT = 12000  # dots (1.5 m at 203 dpi): longer is surely a mistake, and printers stop a page at 2 m
BUSY_WAIT = 120  # seconds to keep trying while the printer prints another job (one receipt takes ~40 s at 9600 baud)
USB_BAUD = 115200

# --- what is printed -----------------------------------------------------------------------------------------------


@dataclass
class Place:
    no: str = ""
    name: str = ""
    category: str = ""
    place: str = ""

    @classmethod
    def from_dict(cls, d: dict) -> "Place":
        return cls(**{k: " ".join(str(d.get(k) or "").split())[:120] for k in ("no", "name", "category", "place")})


@dataclass
class Section:
    heading: str
    tool: str = ""
    places: list[Place] = field(default_factory=list)
    big: list[tuple[str, str]] = field(default_factory=list)  # (label, value with unit)
    text: list[list[tuple[str, bool]]] = field(default_factory=list)  # paragraphs of (text, bold) runs
    small: list[tuple[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    tables: list["Grid"] = field(default_factory=list)


@dataclass
class Grid:
    """A table a tool marked for receipts (``outputs.Table(receipt=...)``): a row per sample, with a tick box."""
    title: str
    headers: list[str]
    rows: list[list[str]]
    numeric: list[bool]


def _cell_text(v, decimal: str) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "✓" if v else ""
    if isinstance(v, (int, float)):
        t = f"{v:g}" if isinstance(v, float) else str(v)
        return t.replace(".", ",") if decimal == "," else t
    return " ".join(str(v).split())[:80]


def grid_from(o: dict, decimal: str = ".") -> Grid | None:
    spec = o.get("receipt")
    if not isinstance(spec, list):
        return None
    cols = [c for c in spec if isinstance(c, dict) and isinstance(c.get("index"), int)][:8]
    columns, numeric = o.get("columns") or [], o.get("numeric") or []
    cols = [c for c in cols if 0 <= c["index"] < len(columns)]
    if not cols:
        return None
    raw = [[r[c["index"]] if c["index"] < len(r) else None for c in cols] for r in (o.get("rows") or [])[:200] if isinstance(r, list)]
    places = []  # each column's numbers with as many decimals as its most precise one (16.0 under 14.5), at most 4
    for j in range(len(cols)):
        nums = [v for v in (row[j] for row in raw) if isinstance(v, (int, float)) and not isinstance(v, bool)]
        places.append(min(4, max((len(f"{v:g}".partition(".")[2]) for v in nums if "e" not in f"{v:g}"), default=0)))
    rows = [[(f"{v:.{places[j]}f}".replace(".", "," if decimal == "," else ".")
              if isinstance(v, (int, float)) and not isinstance(v, bool) else _cell_text(v, decimal)) for j, v in enumerate(row)]
            for row in raw]
    return Grid(" ".join(str(o.get("title") or "").split())[:120],
                [" ".join(str(c.get("label") or columns[c["index"]]).split())[:60] for c in cols], rows,
                [bool(numeric[c["index"]]) if c["index"] < len(numeric) else False for c in cols])


@dataclass
class Receipt:
    title: str
    when: str = ""
    person: str = ""
    sections: list[Section] = field(default_factory=list)
    fetch: bool = True  # the "To fetch" list at the top
    fetch_title: str = "To fetch"
    single: bool = False  # one result's receipt (its result page), not a protocol's

    def fetch_list(self) -> list[Place]:
        seen, out = set(), []
        for s in self.sections:
            for p in s.places:
                key = p.no or p.name
                if key and key not in seen:
                    seen.add(key)
                    out.append(p)
        return out


class _Runs(HTMLParser):
    """The small HTML a tool's Markdown makes → paragraphs of (text, bold) runs."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.paras: list[list[tuple[str, bool]]] = []
        self.cur: list[tuple[str, bool]] = []
        self.bold = 0

    def _end(self):
        if any(t.strip() for t, _ in self.cur):
            self.paras.append(self.cur)
        self.cur = []

    def handle_starttag(self, tag, attrs):
        if tag in ("strong", "b"):
            self.bold += 1
        elif tag in ("p", "li", "br", "tr", "h1", "h2", "h3", "h4"):
            self._end()
            if tag == "li":
                self.cur.append(("• ", False))

    def handle_endtag(self, tag):
        if tag in ("strong", "b"):
            self.bold = max(0, self.bold - 1)
        elif tag in ("p", "li", "tr", "h1", "h2", "h3", "h4", "ul", "ol"):
            self._end()

    def handle_data(self, data):
        text = re.sub(r"\s+", " ", data)
        if text:
            self.cur.append((text, self.bold > 0))

    def done(self):
        self.close()
        self._end()
        return self.paras


def html_runs(html: str) -> list[list[tuple[str, bool]]]:
    p = _Runs()
    p.feed(html or "")
    return p.done()


def _value(o: dict, decimal: str = ".") -> str:
    unit = str(o.get("unit") or "").strip()
    value = str(o.get("value", ""))
    if isinstance(o.get("raw"), (int, float)) and not isinstance(o.get("raw"), bool):  # as the screen shows it
        value = value.replace(".", ",") if decimal == "," else value.replace(",", ".")
    return f"{value} {unit}".strip()


def section_from(heading: str, tool: str, outputs: list, places: list[Place], everything: bool,
                 decimal: str = ".") -> Section:
    """One protocol result as a receipt section: the main numbers, the recipe, warnings, the tables the tool marked for
    receipts (and with ``everything``, the other numbers and tables)."""
    s = Section(" ".join(heading.split())[:160], tool, places)
    for o in outputs or []:
        if not isinstance(o, dict):
            continue
        kind = o.get("kind")
        if kind == "table" and o.get("receipt"):
            grid = grid_from(o, decimal)
            if grid:
                s.tables.append(grid)
                continue
        if kind == "metric":
            row = (" ".join(str(o.get("label") or "").split()), _value(o, decimal))
            if o.get("receipt", o.get("highlight")):
                s.big.append(row)
            elif everything:
                s.small.append(row)
        elif kind == "html":
            s.text += html_runs(str(o.get("html") or ""))
        elif kind == "alert" and o.get("level") in ("warning", "error"):
            s.warnings += [" ".join("".join(t for t, _ in p).split()) for p in html_runs(str(o.get("html") or ""))]
        elif kind == "text" and everything:
            title = o.get("title")
            lines = [ln for ln in str(o.get("text") or "").splitlines() if ln.strip()]
            if title:
                s.text.append([(str(title), True)])
            s.text += [[(ln, False)] for ln in lines[:60]]
        elif kind == "table" and (everything or not s.big):
            cols = [str(c) for c in o.get("columns") or []]
            if o.get("title"):
                s.text.append([(str(o["title"]), True)])
            for r in (o.get("rows") or [])[:40]:
                cells = ["" if v is None else str(v) for v in r]
                if not cells:
                    continue
                run = [(cells[0], True)]
                rest = [f"{c}: {v}" if c else v for c, v in zip(cols[1:], cells[1:]) if v != ""]
                if rest:
                    run.append(("  " + " · ".join(rest), False))
                s.text.append(run)
    if not s.big and not s.text and not s.tables and not everything:  # nothing marked as the main thing: everything
        return section_from(heading, tool, outputs, places, True, decimal)
    return s


def build(body: dict, registry, tr) -> Receipt:
    """The receipt the protocol's "Receipt" window asks for: ``{title, person, date, fetch, everything, items: [{tool_id,
    params, outputs, heading, places: [{no, name, category, place}]}]}`` (the outputs as the browser keeps them)."""
    if not isinstance(body, dict):
        raise ToolError("The protocol is empty")
    raw = [it for it in body.get("items") or [] if isinstance(it, dict)][:100]
    if not raw:
        raise ToolError("The protocol is empty")
    line = lambda v, n: " ".join(str(v or "").split())[:n]  # noqa: E731
    everything = bool(body.get("everything"))
    sections = []
    for it in raw:
        tool = registry.get(str(it.get("tool_id") or "")) if registry else None
        params = it.get("params") if isinstance(it.get("params"), dict) else {}
        try:
            heading = tr(tool.heading(params)) if tool else line(it.get("heading"), 160)
        except Exception:  # a tool whose settings changed since: what the browser kept
            heading = line(it.get("heading"), 160)
        name = tr(tool.name) if tool else ""
        places = [Place.from_dict(p) for p in (it.get("places") or [])[:6] if isinstance(p, dict)]
        sections.append(section_from(heading or tr("Result"), name if name != heading else "",
                                     [o for o in it.get("outputs") or [] if isinstance(o, dict)][:200],
                                     [p for p in places if p.no or p.name], everything,
                                     "," if body.get("decimal") == "comma" else "."))
    return Receipt(line(body.get("title"), 120) or tr("Protocol"), line(body.get("date"), 30), line(body.get("person"), 60),
                   sections, fetch=body.get("fetch") is not False, fetch_title=tr("To fetch"),
                   single=bool(body.get("single")) and len(sections) == 1)


def reagent_queries(it: dict, registry) -> list[str]:
    """What to look up in the lab's inventory for one protocol item: a number typed in the window ("71"), else the
    name its label would have (the compound a solution is made of)."""
    typed = " ".join(str(it.get("reagent") or "").split())
    if typed:
        return [q.strip() for q in typed.split(",") if q.strip()][:4]
    tool = registry.get(str(it.get("tool_id") or "")) if registry else None
    if not tool or not getattr(tool, "labeler", None):
        return []
    try:
        params = tool.parse(it.get("params") or {}, lambda _id: None)
        name = str((tool.labeler(params) or {}).get("name") or "").strip()
    except Exception:  # a tool that can't make the label: no lookup
        return []
    return [name] if name else []


# --- drawing -------------------------------------------------------------------------------------------------------


class _Canvas:
    """A strip of paper that grows as things are drawn on it."""

    def __init__(self, width: int):
        self.w = width
        self.img = Image.new("L", (width, 4000), 255)
        self.d = ImageDraw.Draw(self.img)
        self.y = 0
        self.m = 4  # side margin, dots

    def need(self, h: int) -> None:
        if self.y + h > MAX_HEIGHT:
            raise ToolError("The receipt would be longer than 1.5 m — print fewer results at once.")
        if self.y + h > self.img.height:
            bigger = Image.new("L", (self.w, max(self.img.height * 2, self.y + h + 500)), 255)
            bigger.paste(self.img, (0, 0))
            self.img, self.d = bigger, ImageDraw.Draw(bigger)

    @staticmethod
    def fonts(size: int, bold: bool) -> list:
        regular = _fonts(size)
        return [_bold(size), *regular[1:]] if bold else regular

    def width(self, text: str, size: int, bold: bool = False) -> int:
        return round(sum(f.getlength(t) for t, f in _runs(text, self.fonts(size, bold))))

    def text(self, x: float, y: float, text: str, size: int, bold: bool = False, fill: int = 0) -> None:
        fonts = self.fonts(size, bold)
        ascent = fonts[0].getmetrics()[0]
        for t, f in _runs(text, fonts):
            self.d.text((x, y + ascent), t, font=f, fill=fill, anchor="ls")
            x += f.getlength(t)

    def wrap(self, runs: list[tuple[str, bool]], size: int, x0: int, right: int | None = None) -> list[list[tuple[str, bool]]]:
        """Word-wrap runs of (text, bold) into lines that fit between x0 and the right margin. A word may be made of
        several runs ("**150 mM**." stays together)."""
        limit = (right if right is not None else self.w - self.m) - x0
        words: list[list[tuple[str, bool]]] = [[]]
        for t, b in runs:
            t = re.sub(r"(\d) (?=[A-Za-zµ°%‰])", "\\1\u00a0", t)  # a number stays with its unit
            for piece in re.findall(r"[^ \t\n]+[ \t\n]*|[ \t\n]+", t):
                if piece[0].isspace() and words[-1]:
                    words[-1].append((piece, b))  # the space after a word
                    words.append([])
                    continue
                words[-1].append((piece, b))
                if piece[-1].isspace():
                    words.append([])
        width = lambda parts: sum(self.width(t, size, b) for t, b in parts)  # noqa: E731
        lines: list[list[tuple[str, bool]]] = []
        cur: list[tuple[str, bool]] = []
        for word in (w for w in words if w):
            bare = word[:-1] + [(word[-1][0].rstrip(), word[-1][1])]
            if cur and width(cur) + width(bare) > limit:
                lines.append(cur)
                cur = []
            if not cur:
                word = [(word[0][0].lstrip(), word[0][1]), *word[1:]]
                while width([(t.rstrip(), b) for t, b in word]) > limit and sum(len(t) for t, _ in word) > 1:
                    t, b = "".join(t for t, _ in word), word[0][1]  # one word longer than the line: cut it
                    cut = len(t)
                    while cut > 1 and self.width(t[:cut], size, b) > limit:
                        cut -= 1
                    lines.append([(t[:cut], b)])
                    word = [(t[cut:], b)]
            cur += word
        if cur:
            lines.append(cur)
        return lines

    def para(self, runs: list[tuple[str, bool]], size: int, x0: int | None = None, gap: int = 2, right: int | None = None) -> None:
        x0 = self.m if x0 is None else x0
        line_h = round(size * 1.22)
        for line in self.wrap(runs, size, x0, right):
            self.need(line_h)
            x = x0
            for t, b in line:
                self.text(x, self.y, t, size, b)
                x += self.width(t, size, b)
            self.y += line_h
        self.y += gap

    def rule(self, dashed: bool = False, weight: int = 2) -> None:
        self.need(weight + 12)
        self.y += 6
        if dashed:
            for x in range(self.m, self.w - self.m, 12):
                self.d.rectangle((x, self.y, min(x + 6, self.w - self.m), self.y + weight - 1), fill=0)
        else:
            self.d.rectangle((self.m, self.y, self.w - self.m, self.y + weight - 1), fill=0)
        self.y += weight + 6

    def chip(self, x: int, y: int, text: str, size: int, h: int) -> int:
        """White text in a black rounded box; returns its width."""
        w = self.width(text, size, True) + 2 * round(size * 0.35)
        self.d.rounded_rectangle((x, y, x + w, y + h), radius=round(h * 0.25), fill=0)
        self.text(x + round(size * 0.35), y + (h - round(size * 1.2)) / 2, text, size, True, fill=255)
        return w

    def place_line(self, p: Place, size: int, x0: int, with_name: bool) -> None:
        h = round(size * 1.35)
        self.need(h + 4)
        x = x0
        if p.no:
            x += self.chip(x, self.y, f"#{p.no}", size, h) + 6
        if p.category:
            x += self.chip(x, self.y, p.category, size, h) + 6 if not with_name else 0
        start = self.y
        runs = []
        if with_name and p.name:
            runs.append((p.name, True))
        where = " · ".join(t for t in ((p.category if with_name else ""), p.place) if t)
        if where:
            runs.append((("  " if runs else "") + where, False))
        if runs:
            lines = self.wrap(runs, size - 2, x)
            for line in lines:
                self.need(h)
                xx = x
                for t, b in line:
                    self.text(xx, self.y + 1, t, size - 2, b)
                    xx += self.width(t, size - 2, b)
                self.y += round((size - 2) * 1.22)
            self.y = max(self.y, start + h)
        else:
            self.y += h
        self.y += 4

    def box(self, x: int, y: int, side: int) -> None:
        self.d.rectangle((x, y, x + side, y + side), outline=0, width=2)

    def done(self) -> Image.Image:
        return self.img.crop((0, 0, self.w, max(1, self.y)))


def _grid(c: "_Canvas", g: Grid, size) -> None:
    """A table as columns: the first one (the sample) wraps, the others are right-aligned numbers; a tick box per row,
    to cross off as each sample is pipetted. Too many columns for the paper: each row as a small block instead."""
    c.y += size(6)
    if g.title:
        c.para([(g.title.upper(), True)], size(17), gap=4)
    left, right = c.m, c.w - c.m
    for fs, boxes in ((size(21), True), (size(19), True), (size(18), False), (size(16), False)):
        hs = fs - 3
        box = round(fs * 0.85) + 8 if boxes else 0
        widths = []
        for j in range(1, len(g.headers)):
            word = max((c.width(w, hs, True) for w in g.headers[j].split()), default=0)
            cells = max((c.width(r[j], fs, True) for r in g.rows if j < len(r)), default=0)
            widths.append(max(word, cells) + 12)
        name_w = right - left - box - sum(widths)
        if name_w >= 70:
            break
    else:  # doesn't fit as columns
        for r in g.rows:
            c.para([(r[0] if r else "", True)], size(20), gap=0)
            c.para([("  " + " · ".join(f"{h}: {v}" for h, v in zip(g.headers[1:], r[1:]) if v), False)], size(18), gap=4)
        return
    x_name = left + box
    edges = [x_name + name_w]
    for w in widths:
        edges.append(edges[-1] + w)  # right edge of each number column
    # the headings: each wrapped in its column, bottom-aligned
    heads = [c.wrap([(g.headers[0], True)], hs, x_name, x_name + name_w - 6)]
    heads += [c.wrap([(g.headers[j], True)], hs, 0, widths[j - 1] - 8) for j in range(1, len(g.headers))]
    line_h = round(hs * 1.18)
    rows_h = max(len(h) for h in heads) * line_h
    c.need(rows_h + 6)
    top = c.y
    for j, lines in enumerate(heads):
        y = top + rows_h - len(lines) * line_h
        for line in lines:
            t = "".join(p for p, _ in line).strip()
            if j == 0:
                c.text(x_name, y, t, hs, True)
            else:
                c.text(edges[j] - 4 - c.width(t, hs, True), y, t, hs, True)
            y += line_h
    c.y = top + rows_h + 2
    c.d.rectangle((left, c.y, right, c.y + 1), fill=0)
    c.y += 6
    row_h = round(fs * 1.2)
    for n, r in enumerate(g.rows):
        name_lines = c.wrap([(r[0] if r else "", False)], fs, x_name, x_name + name_w - 6)
        h = max(1, len(name_lines)) * row_h
        c.need(h + 8)
        y0 = c.y
        if boxes:
            side = round(fs * 0.85)
            c.box(left, y0 + round((row_h - side) / 2), side)
        for k, line in enumerate(name_lines):
            c.text(x_name, y0 + k * row_h, "".join(p for p, _ in line).strip(), fs)
        for j in range(1, len(g.headers)):
            v = r[j] if j < len(r) else ""
            c.text(edges[j] - 4 - c.width(v, fs, True), y0, v, fs, True)
        c.y = y0 + h + 3
        if n < len(g.rows) - 1:
            for x in range(left, right, 6):
                c.d.point((x, c.y), fill=0)
            c.y += 4
    c.y += 6


def _body(c: "_Canvas", s: Section, size) -> None:
    """A section's main numbers, recipe, tables, warnings and other numbers."""
    for label, value in s.big:
        c.para([(label, False)], size(19), gap=0)
        c.para([(value, True)], size(42), gap=4)
    for para in s.text:
        c.para(para, size(21), gap=4)
    for g in s.tables:
        _grid(c, g, size)
    for w in s.warnings:
        top = c.y
        c.para([("! " + w, True)], size(19), x0=c.m + 10, gap=2)
        c.d.rectangle((c.m, top, c.m + 4, c.y - 2), fill=0)
    if s.small:
        col = c.w - c.m
        for label, value in s.small:
            vw = c.width(value, size(19), True)
            lines = c.wrap([(label, False)], size(19), c.m, col - vw - 10)
            line_h = round(size(19) * 1.22)
            c.need(line_h * len(lines))
            c.text(col - vw, c.y, value, size(19), True)
            for line in lines:
                c.text(c.m, c.y, "".join(t for t, _ in line), size(19))
                c.y += line_h
        c.y += 2


def render(r: Receipt, dots: int = 384) -> Image.Image:
    """The receipt as it prints: one pixel per dot, black on white (mode "1")."""
    c = _Canvas(dots)
    k = dots / 384  # 80 mm paper: everything a bit larger
    size = lambda n: max(10, round(n * k))  # noqa: E731
    c.para([(r.title or "Protocol", True)], size(30), gap=0)
    meta = " · ".join(t for t in (r.when, r.person) if t)
    if meta:
        c.para([(meta, False)], size(19), gap=0)
    c.rule()

    fetch = r.fetch_list() if r.fetch else []
    if fetch:
        c.para([(r.fetch_title.upper(), True)], size(19), gap=4)
        side = size(18)
        for p in fetch:
            c.need(side + 6)
            c.box(c.m, c.y + 3, side)
            c.place_line(p, size(22), c.m + side + 10, with_name=True)
        c.rule()

    for n, s in enumerate(r.sections, 1):
        if n > 1:
            c.rule(dashed=True)
        if len(r.sections) == 1 and r.single:  # one result's receipt: under its own title, without a number
            sub = " · ".join(t for t in (s.heading if s.heading != r.title else "", s.tool) if t)
            if sub:
                c.para([(sub, False)], size(17), gap=4)
            for p in s.places:
                c.place_line(p, size(20), c.m, with_name=True)
            _body(c, s, size)
            continue
        badge = size(30)
        c.need(badge + 4)
        top = c.y
        c.d.ellipse((c.m, top, c.m + badge, top + badge), fill=0)
        num = str(n)
        c.text(c.m + (badge - c.width(num, size(20), True)) / 2, top + (badge - size(20) * 1.2) / 2, num, size(20), True, fill=255)
        c.para([(s.heading, True)], size(26), x0=c.m + badge + 8, gap=0)
        c.y = max(c.y, top + badge + 2)
        if s.tool:
            c.para([(s.tool, False)], size(17), x0=c.m + badge + 8, gap=2)
        for p in s.places:
            c.place_line(p, size(20), c.m + badge + 8, with_name=False)
        c.y += 4
        _body(c, s, size)
    c.y += size(8)
    img = c.done()
    return img.point(lambda v: 0 if v < 140 else 255).convert("1", dither=Image.NONE)


def preview_png(img: Image.Image, scale: int = 2) -> bytes:
    """The receipt enlarged (each dot visible), with a hint of the paper's edges."""
    big = img.convert("L").resize((img.width * scale, img.height * scale), Image.NEAREST)
    pad = 6 * scale
    out = Image.new("L", (big.width + 2 * pad, big.height + 2 * pad), 255)
    out.paste(big, (pad, pad))
    buf = io.BytesIO()
    out.save(buf, "PNG", optimize=True)
    return buf.getvalue()


# --- PWG raster ----------------------------------------------------------------------------------------------------


def _pack_line(row: bytes) -> bytes:
    """One line, compressed (PWG: repeated bytes as a count and the byte, other bytes as literal runs)."""
    out = bytearray()
    i, n = 0, len(row)
    while i < n:
        j = i + 1
        while j < n and j - i < 128 and row[j] == row[i]:
            j += 1
        if j - i >= 2 or j == n:
            out += bytes((j - i - 1, row[i]))
            i = j
            continue
        j = i + 1
        while j < n and j - i < 128 and not (j + 1 < n and row[j] == row[j + 1]):
            j += 1
        if j - i == 1:
            out += bytes((0, row[i]))
        else:
            out.append(257 - (j - i))
            out += row[i:j]
        i = j
    return bytes(out)


def encode_pwg(img: Image.Image, dpi: int = DPI) -> bytes:
    """A black-and-white picture → one page of image/pwg-raster, 1 bit per dot (black_1: 1 = black)."""
    bw = img.convert("1", dither=Image.NONE)
    w, h = bw.size
    bpl = (w + 7) // 8
    data = bytes(255 - b for b in bw.tobytes())  # PIL "1": 1 = white; black_1: 1 = black
    rows = [data[y * bpl:(y + 1) * bpl] for y in range(h)]
    hdr = bytearray(1796)
    hdr[0:9] = b"PwgRaster"
    struct.pack_into(">II", hdr, 276, dpi, dpi)  # HWResolution
    struct.pack_into(">I", hdr, 340, 1)  # NumCopies
    struct.pack_into(">II", hdr, 352, round(w * 72 / dpi), round(h * 72 / dpi))  # PageSize, points
    struct.pack_into(">IIIIIIIII", hdr, 372, w, h, 0, 1, 1, bpl, 0, 3, 0)  # width, height, …, bits, bytes/line, black
    struct.pack_into(">I", hdr, 420, 1)  # cupsNumColors
    struct.pack_into(">I", hdr, 452, 1)  # TotalPageCount
    out = bytearray(b"RaS2" + bytes(hdr))
    i = 0
    while i < h:
        j = i + 1
        while j < h and j - i < 256 and rows[j] == rows[i]:
            j += 1
        out.append(j - i - 1)
        out += _pack_line(rows[i])
        i = j
    return bytes(out)


# --- IPP -----------------------------------------------------------------------------------------------------------

_TAGS = {"integer": 0x21, "enum": 0x23, "name": 0x42, "keyword": 0x44, "uri": 0x45, "charset": 0x47, "language": 0x48,
         "mime": 0x49}


def ipp_request(op: int, attrs: list[tuple[str, str, object]], job: list | None = None, request_id: int = 1) -> bytes:
    out = bytearray(struct.pack(">BBHI", 2, 0, op, request_id))

    def put(tag: str, name: str, value) -> None:
        raw = struct.pack(">i", int(value)) if tag in ("integer", "enum") else str(value).encode("utf-8")[:1023]
        out.extend(struct.pack(">BH", _TAGS[tag], len(name)) + name.encode() + struct.pack(">H", len(raw)) + raw)

    out.append(0x01)
    put("charset", "attributes-charset", "utf-8")
    put("language", "attributes-natural-language", "en")
    for a in attrs:
        put(*a)
    if job:
        out.append(0x02)
        for a in job:
            put(*a)
    out.append(0x03)
    return bytes(out)


def ipp_parse(data: bytes) -> tuple[int, dict]:
    """An IPP response → (status, {name: [values]}); members of collections are skipped."""
    if len(data) < 9:
        raise ToolError("The printer sent an answer this app doesn't understand.")
    status = struct.unpack(">H", data[2:4])[0]
    attrs: dict = {}
    i, name, depth = 8, "", 0
    try:
        while i < len(data):
            tag = data[i]
            i += 1
            if tag == 0x03:
                break
            if tag < 0x10:
                continue
            nl = struct.unpack(">H", data[i:i + 2])[0]
            n = data[i + 2:i + 2 + nl].decode("utf-8", "replace")
            i += 2 + nl
            vl = struct.unpack(">H", data[i:i + 2])[0]
            raw = data[i + 2:i + 2 + vl]
            i += 2 + vl
            if tag == 0x34:
                depth += 1
            elif tag == 0x37:
                depth -= 1
                continue
            if depth or tag == 0x4A:
                continue
            if nl:
                name = n
            v = struct.unpack(">i", raw)[0] if tag in (0x21, 0x23) and vl == 4 else (
                raw != b"\x00" if tag == 0x22 else raw.decode("utf-8", "replace"))
            attrs.setdefault(name, []).append(v)
    except struct.error:
        raise ToolError("The printer sent an answer this app doesn't understand.") from None
    return status, attrs


class Network:
    def __init__(self, address: str):
        a = address.strip()
        u = urlparse(a if "://" in a else f"ipp://{a}")
        if not u.hostname:
            raise ToolError("Type the receipt printer's address, e.g. thermal-printer.local or 192.168.1.60.")
        self.host, self.port = u.hostname, u.port or 631
        self.path = u.path if u.path not in ("", "/") else "/ipp/print"
        self.uri = f"ipp://{self.host}:{self.port}{self.path}"

    def request(self, body: bytes, timeout: float = 60) -> bytes:
        c = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        try:
            c.request("POST", self.path, body=body, headers={"Content-Type": "application/ipp"})
            r = c.getresponse()
            data = r.read()
        except OSError as e:
            raise ToolError(f"Can't reach the receipt printer at {self.host} ({getattr(e, 'strerror', None) or e}). "
                            "Is it on and on the same network?") from None
        finally:
            c.close()
        if r.status != 200:
            raise ToolError(f"The receipt printer answered HTTP {r.status}.")
        return data


def usb_ports() -> list[str]:
    try:
        from serial.tools import list_ports  # type: ignore

        found = [p.device for p in list_ports.comports() if p.vid]
        if found:
            return found
    except ImportError:
        pass
    pats = ["/dev/cu.usbserial*", "/dev/cu.SLAB_USBtoUART*", "/dev/cu.wchusbserial*", "/dev/cu.usbmodem*",
            "/dev/ttyUSB*", "/dev/ttyACM*"]
    return sorted(p for pat in pats for p in glob.glob(pat))


class _Serial:
    """A serial port, raw, 115200 8N1: pyserial when installed, else termios (macOS, Linux)."""

    def __init__(self, path: str):
        self._buf = bytearray()
        try:
            import serial  # type: ignore

            s = serial.Serial()
            s.port, s.baudrate, s.timeout = path, USB_BAUD, 0.05
            s.dtr = s.rts = False
            s.open()
            self._s, self._fd = s, None
            return
        except ImportError:
            pass
        import termios

        self._s = None
        self._fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        a = termios.tcgetattr(self._fd)
        a[0] = a[1] = a[3] = 0
        a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
        a[4] = a[5] = termios.B115200
        a[6][termios.VMIN], a[6][termios.VTIME] = 0, 0
        termios.tcsetattr(self._fd, termios.TCSANOW, a)
        termios.tcflush(self._fd, termios.TCIOFLUSH)

    def close(self) -> None:
        try:
            self._s.close() if self._s is not None else os.close(self._fd)
        except OSError:
            pass

    def write(self, data: bytes) -> None:
        if self._s is not None:
            self._s.write(data)
            self._s.flush()
            return
        view = memoryview(data)
        end = time.monotonic() + 30
        while view:
            try:
                view = view[os.write(self._fd, view):]
            except BlockingIOError:
                if time.monotonic() > end:
                    raise TimeoutError("the USB line is stuck") from None
                time.sleep(0.002)

    def _fill(self, timeout: float) -> None:
        if self._s is not None:
            self._buf += self._s.read(4096)
            return
        import select

        r, _, _ = select.select([self._fd], [], [], max(0.0, timeout))
        if r:
            self._buf += os.read(self._fd, 4096)

    def readline(self, timeout: float) -> str | None:
        end = time.monotonic() + timeout
        while b"\n" not in self._buf:
            if time.monotonic() > end:
                return None
            self._fill(min(0.05, end - time.monotonic()))
        line, _, rest = bytes(self._buf).partition(b"\n")
        self._buf = bytearray(rest)
        return line.decode("utf-8", "replace").strip()

    def read_exact(self, n: int, timeout: float) -> bytes:
        end = time.monotonic() + timeout
        while len(self._buf) < n:
            if time.monotonic() > end:
                raise TimeoutError("the printer stopped answering")
            self._fill(0.05)
        data, self._buf = bytes(self._buf[:n]), self._buf[n:]
        return data


class Usb:
    """The printer on a USB cable: IPP tunnelled over its serial line. A port is opened for one request."""

    uri = "ipp://localhost/ipp/print"

    def __init__(self, port: str):
        self.port = port or "auto"

    @staticmethod
    def _hello(s: _Serial, timeout: float) -> str | None:
        end = time.monotonic() + timeout  # opening the port may restart the ESP32: skip its boot text
        while time.monotonic() < end:
            s.write(b"\nPING\n")
            t = time.monotonic() + 0.6
            while time.monotonic() < t:
                line = s.readline(0.15)
                if line and line.startswith("PONG"):
                    s.readline(0.1)
                    return line
        return None

    def _open(self) -> _Serial:
        ports = usb_ports() if self.port == "auto" else [self.port]
        if not ports:
            raise ToolError("No receipt printer is plugged in by USB (no USB serial port found).")
        for p in ports:
            try:
                s = _Serial(p)
            except OSError:
                continue
            if self._hello(s, 4 if self.port != "auto" else 2.5):
                return s
            s.close()
        raise ToolError("The receipt printer doesn't answer on USB" + (f" ({self.port})." if self.port != "auto" else "."))

    def request(self, body: bytes, timeout: float = 60) -> bytes:
        s = self._open()
        try:
            s.write(f"IPP {len(body)}\n".encode())
            chunk = int(self._expect(s, "GO", 5).split()[1])
            for off in range(0, len(body), chunk):
                s.write(body[off:off + chunk])
                self._expect(s, "+", timeout)
            n = int(self._expect(s, "IPPR", timeout).split()[1])
            return s.read_exact(n, 10)
        except (TimeoutError, OSError, ValueError, IndexError) as e:
            raise ToolError(f"The receipt printer stopped answering on USB ({e}).") from None
        finally:
            s.close()

    @staticmethod
    def _expect(s: _Serial, word: str, timeout: float) -> str:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            line = s.readline(end - time.monotonic())
            if line is None:
                break
            if line == word or line.startswith(word + " "):
                return line
            if line.startswith("ERR"):
                raise OSError(line[3:].strip())
        raise TimeoutError(f"no {word}")


# --- settings and printing -----------------------------------------------------------------------------------------


@dataclass
class ReceiptSettings:
    connection: str = ""  # "": none, "network", "usb"
    address: str = ""  # network: host name or IP (optionally :port or a whole ipp:// address)
    usb_port: str = "auto"  # usb: a serial port, or "auto" (the first that answers)
    paper_mm: int = 58
    darkness: int = 0  # −50…50, added to the printer's own darkness
    speed: int = 0  # 0: the printer's own; 1 slow … 3 fast

    @property
    def dots(self) -> int:
        return PAPER.get(self.paper_mm, 384)


def _apply(s: ReceiptSettings, changes: dict) -> None:
    if "connection" in changes:
        v = str(changes["connection"] or "")
        if v not in CONNECTIONS:
            raise ToolError("Choose how the receipt printer is connected.")
        s.connection = v
    if "address" in changes:
        a = " ".join(str(changes["address"] or "").split())
        if len(a) > 200 or " " in a or any(c in a for c in "\\@\"'<>"):
            raise ToolError("Type just the receipt printer's address, e.g. thermal-printer.local or 192.168.1.60.")
        s.address = a
    if "usb_port" in changes:
        p = str(changes["usb_port"] or "").strip() or "auto"
        if p != "auto" and not re.fullmatch(r"(/dev/[\w.\-]+|COM\d{1,3})", p):
            raise ToolError("The USB port should be “auto” or a serial port such as /dev/cu.usbserial-0001.")
        s.usb_port = p
    for key, lo, hi in (("paper_mm", None, None), ("darkness", -50, 50), ("speed", 0, 3)):
        if key not in changes:
            continue
        try:
            v = int(changes[key])
        except (TypeError, ValueError):
            raise ToolError("Not a whole number.") from None
        if key == "paper_mm" and v not in PAPER:
            raise ToolError("Pick a paper width: 58 or 80 mm.")
        if lo is not None and not lo <= v <= hi:
            raise ToolError(f"Should be between {lo} and {hi}.")
        setattr(s, key, v)


class ReceiptPrinter:
    def __init__(self, data_path: Path):
        self.file = data_path / "receipt_printer.json"
        self._lock = threading.Lock()

    def settings(self) -> ReceiptSettings:
        s = ReceiptSettings()
        try:
            d = json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return s
        if isinstance(d, dict):
            for k in asdict(s):
                if k in d:
                    try:
                        _apply(s, {k: d[k]})
                    except ToolError:
                        pass  # a value this version doesn't take: its default
        return s

    def update(self, changes: dict) -> ReceiptSettings:
        s = self.settings()
        _apply(s, changes)
        write_json_atomic(self.file, asdict(s))
        return s

    def info(self) -> dict:
        s = self.settings()
        return asdict(s) | {"configured": self.configured(s), "paper_choices": list(PAPER), "dots": s.dots}

    @staticmethod
    def configured(s: ReceiptSettings) -> bool:
        return s.connection == "usb" or (s.connection == "network" and bool(s.address))

    def _transport(self, s: ReceiptSettings):
        if s.connection == "network" and s.address:
            return Network(s.address)
        if s.connection == "usb":
            return Usb(s.usb_port)
        raise ToolError("No receipt printer is set up — add it in Settings → Exports & printing.")

    def check(self) -> str:
        s = self.settings()
        t = self._transport(s)
        with self._lock:
            status, a = ipp_parse(t.request(ipp_request(0x000B, [("uri", "printer-uri", t.uri)])))
        if status > 0xFF:
            raise ToolError(f"The receipt printer refused the question (IPP status 0x{status:04x}).")
        name = (a.get("printer-name") or ["?"])[0]
        reasons = [r for r in a.get("printer-state-reasons", []) if r != "none"]
        if any(r.startswith("media-empty") or r.startswith("media-needed") for r in reasons):
            return f"{name}: out of paper"
        state = {3: "ready", 4: "printing", 5: "stopped"}.get((a.get("printer-state") or [0])[0], "?")
        return f"{name}: {state}" + (f" ({', '.join(reasons)})" if reasons else "")

    def print(self, img: Image.Image, title: str, person: str = "") -> str:
        s = self.settings()
        t = self._transport(s)
        job = []
        if s.darkness:
            job.append(("integer", "print-darkness", s.darkness))
        if s.speed in SPEEDS:
            job.append(("integer", "print-speed", SPEEDS[s.speed]))
        body = ipp_request(0x0002, [("uri", "printer-uri", t.uri), ("name", "requesting-user-name", person or "MISTER PLIS"),
                                    ("name", "job-name", (title or "Protocol")[:120]), ("mime", "document-format", "image/pwg-raster")],
                           job=job) + encode_pwg(img)
        with self._lock:
            give_up = time.monotonic() + BUSY_WAIT  # busy with another job: answered at once, so try again shortly
            while True:
                status, a = ipp_parse(t.request(body, timeout=120))
                if status != 0x0507 or time.monotonic() >= give_up:
                    break
                time.sleep(3)
        if status == 0x0507:
            raise ToolError("The receipt printer is still busy with another print — try again in a moment.")
        if status > 0xFF:
            msg = (a.get("status-message") or [""])[0]
            raise ToolError(f"The receipt printer refused the print ({msg or f'IPP status 0x{status:04x}'}).")
        return "Sent to the receipt printer."
