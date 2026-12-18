"""Finding a reagent's containers for a protocol's receipt: by name, by formula, by number."""

from types import SimpleNamespace

from modules.inventory.lookup import atoms, find

ROWS = [
    {"label_no": 71, "name_en": "Sodium Chloride", "name_pl": "Chlorek sodu", "formula": "ClNa", "storage_category_primary": "G",
     "storage_place": "General cabinet", "is_disposed": False},
    {"label_no": 20, "name_en": "2-(N-Morpholino)ethanesulfonic acid hydrate (MES monohydrate)", "formula": "C6H15NO5S",
     "storage_category_primary": "G", "storage_place": "General cabinet", "storage_exact_location": "Shelf 2, box B"},
    {"label_no": 30, "name_en": "Magnesium chloride hexahydrate", "formula": "Cl2H12MgO6", "storage_category_primary": "G"},
    {"label_no": 31, "name_en": "Sodium Chloride", "formula": "ClNa", "is_disposed": True},
    {"label_no": "B12", "name_pl": "błękit toluidyny O"},  # a stain: its own numbering
    {"label_no": 12, "name_en": "Cyanocobalamin (B12)"},
]


def _inventory(rows=ROWS):
    book = SimpleNamespace(rows=rows, key="label_no")
    return SimpleNamespace(book=lambda: book, config=lambda: {"title": {"en": "name_en", "pl": "name_pl"}})


def test_formulas_compare_by_their_atoms():
    assert atoms("NaCl") == atoms("ClNa") and atoms("MgCl₂·6H₂O") == atoms("Cl2H12MgO6")
    assert atoms("(NH4)2SO4") == atoms("H8N2O4S")
    assert atoms("Agar") is None and atoms("Tris base") is None and atoms("HEPES") is None


def test_find_by_name_formula_or_number():
    got = find(_inventory(), ["NaCl", "chlorek sodu", "MES monohydrate", "MgCl₂·6H₂O", "#20", "12345", "Unobtainium"])
    assert [p["no"] for p in got["NaCl"]] == ["71"]  # the disposed container is left out
    assert got["chlorek sodu"] == got["NaCl"]
    assert got["MES monohydrate"][0]["place"] == "Shelf 2, box B"  # the exact place, when the workbook has one
    assert got["MgCl₂·6H₂O"][0] == {"no": "30", "name": "Magnesium chloride hexahydrate", "category": "G", "place": ""}
    assert got["#20"][0]["no"] == "20"
    assert "12345" not in got and "Unobtainium" not in got
    got = find(_inventory(), ["#B12", "#b12", "B12", "12", "#B99"])
    assert [p["no"] for p in got["#B12"]] == ["B12"] and got["#b12"] == got["#B12"]
    assert [p["no"] for p in got["B12"]] == ["B12", "12"] and [p["no"] for p in got["12"]] == ["12"]  # also by name
    assert "#B99" not in got
    assert find(SimpleNamespace(book=lambda: None, config=dict), ["NaCl"]) == {}


def test_every_reagent_for_a_tools_list():
    from modules.inventory.lookup import reagents

    rows = [{**ROWS[0], "molar_mass_g_mol": "58,44", "purity_percent": 150}, {**ROWS[2], "molar_mass_g_mol": 203.3, "purity_percent": 99}, ROWS[3]]
    assert reagents(_inventory(rows), "pl") == [
        {"no": "71", "name": "Chlorek sodu", "molar_mass": 58.44, "purity": None},
        {"no": "30", "name": "Magnesium chloride hexahydrate", "molar_mass": 203.3, "purity": 99.0}]  # the disposed one left out
    assert reagents(SimpleNamespace(book=lambda: None, config=dict)) == []
