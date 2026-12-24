"""Контуры карты совпадают со справочником территорий."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SIRIUS = "98"  # федеральная территория, контура в источнике нет


def test_every_region_has_shape():
    shapes = json.loads((ROOT / "frontend" / "regions.geo.json").read_text(encoding="utf-8"))
    names = [f["properties"]["name"] for f in shapes["features"]]
    sql = (ROOT / "sql" / "01_create_tables.sql").read_text(encoding="utf-8")
    regions = set(re.findall(r"\('(\d{2})', 'region',", sql))
    assert len(names) == len(set(names)) == 89
    assert set(names) == regions - {SIRIUS}
    assert all(f["geometry"]["coordinates"] for f in shapes["features"])
