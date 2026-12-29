"""Контуры карты совпадают со справочником территорий, карта не искажается в окне любого размера."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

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


def test_country_size_matches_shapes():
    """Пропорции карты считаются по размеру страны, он записан в region_map.js."""
    points = []

    def walk(item):
        if isinstance(item[0], (int, float)):
            points.append(item)
        else:
            for part in item:
                walk(part)

    for feature in json.loads((ROOT / "frontend" / "regions.geo.json").read_text(encoding="utf-8"))["features"]:
        walk(feature["geometry"]["coordinates"])
    xs, ys = zip(*(p[:2] for p in points))
    size = re.search(r"const COUNTRY = \[(\d+), (\d+)\]", (ROOT / "frontend" / "region_map.js").read_text(encoding="utf-8"))
    assert [int(v) for v in size.groups()] == [max(xs) - min(xs), max(ys) - min(ys)]


@pytest.mark.skipif(shutil.which("node") is None, reason="нужен Node.js")
def test_map_keeps_proportions():
    source = (ROOT / "frontend" / "region_map.js").read_text(encoding="utf-8")
    code = re.search(r"const COUNTRY = .*?\n}\n", source, re.S).group(0).replace("export ", "")
    windows = [(1600, 700), (866, 600), (866, 460), (350, 300), (300, 900), (0, 0)]
    script = f"{code}; console.log(JSON.stringify({json.dumps(windows)}.map((s) => mapBox(...s))))"
    done = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stderr[-800:]
    for (width, height), box in zip(windows, json.loads(done.stdout)):
        assert box["width"] / box["height"] == pytest.approx(8230 / 4410)
        assert box["zoom"] > 1
        if width:
            assert box["left"] >= 8 and box["left"] + box["width"] <= width - 8 + 1e-6
            assert box["top"] >= 8 and box["top"] + box["height"] <= height - 40 + 1e-6  # ниже шкала
            assert min(width - 16 - box["width"], height - 48 - box["height"]) == pytest.approx(0, abs=1e-6)  # занято всё, что можно
