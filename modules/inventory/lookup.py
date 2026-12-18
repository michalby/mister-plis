"""Finding a reagent's containers by its name, formula or number — for the protocol's receipts (the base's
``Hooks.find_reagents``): "fetch #12 NaCl from cabinet G" next to the calculation that needs it.

A name matches a container when it is one of the container's names (English, Polish, PubChem, IUPAC), or a name in
brackets in one of them ("2-(N-Morpholino)ethanesulfonic acid hydrate (MES monohydrate)" is found as "MES
monohydrate"), or when both are the same chemical formula: "NaCl" and the workbook's "ClNa", or "MgCl₂·6H₂O" and
"Cl2H12MgO6", have the same atoms. Case, spaces and punctuation don't count. Containers used up or disposed of are
left out.
"""

from __future__ import annotations

import re
import unicodedata

NAMES = ("name_en", "name_pl", "name_pubchem", "name_iupac")
MAX_FOUND = 4  # containers listed per reagent
SERIES_NO = re.compile(r"[A-Z][1-9]\d*")  # a number in a lettered series: B12 (the inventory's AGENTS.md)

ELEMENTS = set("""H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn Ga Ge As Se Br Kr Rb Sr Y
Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe Cs Ba La Ce Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu Hf Ta W Re Os Ir Pt Au Hg
Tl Pb Bi Po At Rn Fr Ra Ac Th Pa U Np Pu""".split())
SUBSCRIPTS = str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")


def fold(text) -> str:
    """For comparing names: lower case, no accents, letters and digits only."""
    s = unicodedata.normalize("NFKD", str(text or "").translate(SUBSCRIPTS))
    return "".join(c for c in s.lower() if c.isalnum())


def atoms(text) -> tuple | None:
    """A chemical formula's atoms, counted — ("Cl", 1), ("Na", 1) for "NaCl" — or None when the text isn't a formula.
    Brackets and hydrates ("·6H₂O", ".6H2O", "*6H2O") are understood."""
    s = str(text or "").translate(SUBSCRIPTS).strip()
    if not s or len(s) > 60 or not re.fullmatch(r"[A-Za-z0-9()\[\]·.*• ]+", s):
        return None
    total: dict[str, int] = {}
    for part in re.split(r"[·.*•]", s.replace(" ", "")):
        if not part:
            continue
        m = re.match(r"^(\d+)(.*)$", part)
        mult, body = (int(m.group(1)), m.group(2)) if m else (1, part)
        counts = _parse(body)
        if counts is None:
            return None
        for el, n in counts.items():
            total[el] = total.get(el, 0) + n * mult
    if not total or (len(total) == 1 and sum(total.values()) == 1 and len(s) > 2):
        return None  # "Agar" is not one atom of Ag
    return tuple(sorted(total.items()))


def _parse(body: str) -> dict | None:
    stack: list[dict] = [{}]
    i = 0
    while i < len(body):
        c = body[i]
        if c in "([":
            stack.append({})
            i += 1
        elif c in ")]":
            if len(stack) == 1:
                return None
            group = stack.pop()
            m = re.match(r"\d+", body[i + 1:])
            n = int(m.group()) if m else 1
            i += 1 + (len(m.group()) if m else 0)
            for el, k in group.items():
                stack[-1][el] = stack[-1].get(el, 0) + k * n
        else:
            m = re.match(r"([A-Z][a-z]?)(\d*)", body[i:])
            if not m or m.group(1) not in ELEMENTS:
                return None
            stack[-1][m.group(1)] = stack[-1].get(m.group(1), 0) + int(m.group(2) or 1)
            i += len(m.group())
    return stack[0] if len(stack) == 1 else None


def _aliases(row: dict) -> set[str]:
    out = set()
    for key in NAMES:
        name = str(row.get(key) or "")
        if not name.strip():
            continue
        out.add(fold(name))
        for inner in re.findall(r"\(([^()]{2,})\)", name):  # "Sorbitol (D-sorbitol)": both
            out.add(fold(inner))
        out.add(fold(re.sub(r"\s*\([^()]*\)\s*$", "", name)))  # without a trailing bracket
    out.discard("")
    return out


def _place(row: dict) -> str:
    exact = " ".join(str(row.get("storage_exact_location") or "").split())
    if exact:
        return exact
    return ", ".join(p.strip() for p in str(row.get("storage_place") or "").split(";") if p.strip())


def _gone(row: dict) -> bool:
    return row.get("is_disposed") in (True, "true", "TRUE", 1, "1", "yes", "TAK")


def _number(v) -> float | None:
    try:
        x = float(str(v).replace(",", "."))
    except ValueError:
        return None
    return x if 0 < x < float("inf") else None


def reagents(inventory, lang: str = "en") -> list[dict]:
    """Every reagent still here, for a tool to list (the base's ``Hooks.reagents``)."""
    book = inventory.book()
    if book is None:
        return []
    title = inventory.config().get("title") or {}
    keys = [k for k in (title.get(lang), title.get("pl"), *NAMES) if k]
    out = []
    for r in book.rows:
        if _gone(r):
            continue
        no = str(r.get(book.key)).removesuffix(".0")
        name = next((str(r[k]) for k in keys if str(r.get(k) or "").strip()), no)
        purity = _number(r.get("purity_percent"))
        out.append({"no": no, "name": " ".join(name.split())[:120], "molar_mass": _number(r.get("molar_mass_g_mol")),
                    "purity": purity if purity and purity <= 100 else None})
    return out


def find(inventory, queries: list[str]) -> dict:
    """{query: [{"no", "name", "category", "place"}]} for the queries this inventory has."""
    try:
        book = inventory.book()
    except Exception:  # a broken or half-synced workbook must not stop a print
        return {}
    if book is None:
        return {}
    title = inventory.config().get("title") or {}
    title_keys = [k for k in (title.get("en"), title.get("pl")) if k]
    rows = [r for r in book.rows if not _gone(r)]
    by_no = {str(r.get(book.key)).removesuffix(".0"): r for r in rows}

    def entry(r: dict) -> dict:
        name = next((str(r[k]) for k in [*title_keys, *NAMES] if str(r.get(k) or "").strip()), "")
        return {"no": str(r.get(book.key)).removesuffix(".0"), "name": " ".join(name.split())[:120],
                "category": str(r.get("storage_category_primary") or "").strip()[:4], "place": _place(r)[:120]}

    index = [(_aliases(r), atoms(r.get("formula")), r) for r in rows]
    out: dict = {}
    for q in queries:
        text = " ".join(str(q or "").split())
        if not text:
            continue
        num = text.lstrip("#").strip().upper()
        if num.isdigit() or (text.startswith("#") and SERIES_NO.fullmatch(num)):  # a number: 12, #12, #B12
            if num in by_no:
                out[q] = [entry(by_no[num])]
            continue
        want, formula = fold(text), atoms(text)
        own = by_no.get(num) if SERIES_NO.fullmatch(num) else None  # "B12": a stain's number, or vitamin B12 by name
        found = [own] * bool(own) + [r for names, f, r in index if r is not own and (want in names or (formula and f == formula))]
        if found:
            out[q] = [entry(r) for r in found[:MAX_FOUND]]
    return out
