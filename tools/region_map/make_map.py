"""Контуры субъектов РФ для карты дашборда.

Источник – Natural Earth, ne_10m_admin_1_states_provinces.geojson (общественное достояние),
https://github.com/nvkelso/natural-earth-vector. Запуск:

    python tools/region_map/make_map.py путь/к/ne_10m_admin_1_states_provinces.geojson

Результат – frontend/regions.geo.json. Координаты переведены в равновеликую проекцию Альберса (км),
поэтому Чукотка не разрывается на 180-м меридиане. Общие границы упрощаются один раз для обоих соседей,
щелей между субъектами не остаётся.
"""
from __future__ import annotations

import json
import math
import sys
from collections import defaultdict
from pathlib import Path

TOLERANCE_KM = 2.5
MIN_ISLAND_KM2 = 120
# Код территории системы для каждого контура Natural Earth. У Москвы и области коды источника перепутаны,
# сопоставление сделано по контуру
CODES = {
    "RU-AD": "01", "RU-BA": "02", "RU-BU": "03", "RU-AL": "04", "RU-DA": "05", "RU-IN": "06", "RU-KB": "07", "RU-KL": "08",
    "RU-KC": "09", "RU-KR": "10", "RU-KO": "11", "RU-ME": "12", "RU-MO": "13", "RU-SA": "14", "RU-SE": "15", "RU-TA": "16",
    "RU-TY": "17", "RU-UD": "18", "RU-KK": "19", "RU-CE": "20", "RU-CU": "21", "RU-ALT": "22", "RU-KDA": "23", "RU-KYA": "24",
    "RU-PRI": "25", "RU-STA": "26", "RU-KHA": "27", "RU-AMU": "28", "RU-ARK": "29", "RU-AST": "30", "RU-BEL": "31", "RU-BRY": "32",
    "RU-VLA": "33", "RU-VGG": "34", "RU-VLG": "35", "RU-VOR": "36", "RU-IVA": "37", "RU-IRK": "38", "RU-KGD": "39", "RU-KLU": "40",
    "RU-KAM": "41", "RU-KEM": "42", "RU-KIR": "43", "RU-KOS": "44", "RU-KGN": "45", "RU-KRS": "46", "RU-LEN": "47", "RU-LIP": "48",
    "RU-MAG": "49", "RU-MOW": "50", "RU-MUR": "51", "RU-NIZ": "52", "RU-NGR": "53", "RU-NVS": "54", "RU-OMS": "55", "RU-ORE": "56",
    "RU-ORL": "57", "RU-PNZ": "58", "RU-PER": "59", "RU-PSK": "60", "RU-ROS": "61", "RU-RYA": "62", "RU-SAM": "63", "RU-SAR": "64",
    "RU-SAK": "65", "RU-SVE": "66", "RU-SMO": "67", "RU-TAM": "68", "RU-TVE": "69", "RU-TOM": "70", "RU-TUL": "71", "RU-TYU": "72",
    "RU-ULY": "73", "RU-CHE": "74", "RU-ZAB": "75", "RU-YAR": "76", "RU-MOS": "77", "RU-SPE": "78", "RU-YEV": "79", "RU-NEN": "83",
    "RU-KHM": "86", "RU-CHU": "87", "RU-YAN": "89", "UA-43": "91", "UA-40": "92",
    "UA-23": "90", "UA-14": "93", "UA-09": "94", "UA-65": "95",
}


def project(lon: float, lat: float) -> tuple[float, float]:
    """Проекция Альберса, стандартные параллели 52 и 64, центральный меридиан 100."""
    p1, p2, p0 = math.radians(52), math.radians(64), math.radians(56)
    n = (math.sin(p1) + math.sin(p2)) / 2
    c = math.cos(p1) ** 2 + 2 * n * math.sin(p1)
    rho = lambda p: 6371 * math.sqrt(c - 2 * n * math.sin(p)) / n  # noqa: E731
    theta = n * math.radians(lon - 100)
    r = rho(math.radians(lat))
    return r * math.sin(theta), rho(p0) - r * math.cos(theta)


def join_halves(polygons: list) -> list:
    """Сшивает полигоны, разрезанные источником по 180-му меридиану."""
    whole, chains = [], []
    for polygon in polygons:
        ring = polygon[0]
        cut = [p[0] == 180 for p in ring]
        seam = [i for i in range(len(ring)) if cut[i] and cut[(i + 1) % len(ring)]]
        if not seam:
            whole.append(polygon)
            continue
        # участки контура между отрезками разреза
        for a, b in zip(seam, seam[1:] + [seam[0] + len(ring)]):
            chain = [ring[i % len(ring)] for i in range(a + 1, b + 1)]
            if len(chain) > 1:
                chains.append(chain)
    while chains:
        ring = chains.pop(0)
        while ring[0] != ring[-1]:
            following = min(chains, key=lambda c: abs(c[0][1] - ring[-1][1]), default=None)
            if following is None or abs(following[0][1] - ring[-1][1]) > abs(ring[0][1] - ring[-1][1]):
                break
            chains.remove(following)
            ring = ring + following[1 if following[0] == ring[-1] else 0:]
        whole.append([ring[:-1] if ring[0] == ring[-1] else ring])
    return whole


def area(ring: list) -> float:
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:] + ring[:1]))) / 2


def simplify(points: list, tolerance: float) -> list:
    """Дуглас – Пекер без рекурсии, концы сохраняются."""
    keep = {0, len(points) - 1}
    stack = [(0, len(points) - 1)]
    while stack:
        a, b = stack.pop()
        (x1, y1), (x2, y2) = points[a], points[b]
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy)
        best, index = tolerance, None
        for i in range(a + 1, b):
            x, y = points[i]
            d = abs(dy * (x - x1) - dx * (y - y1)) / length if length else math.hypot(x - x1, y - y1)
            if d > best:
                best, index = d, i
        if index is not None:
            keep.add(index)
            stack += [(a, index), (index, b)]
    return [points[i] for i in sorted(keep)]


def build(features: list) -> dict:
    shapes: dict[str, list] = {}
    for f in features:
        code = CODES.get(f["properties"]["iso_3166_2"])
        if code is None:
            continue
        g = f["geometry"]
        polygons = [g["coordinates"]] if g["type"] == "Polygon" else g["coordinates"]
        shapes[code] = join_halves([[[(round(x + 360 if x < -90 else x, 5), round(y, 5)) for x, y in ring[:-1]]
                                     for ring in polygon] for polygon in polygons])
    missing = set(CODES.values()) - set(shapes)
    if missing:
        raise SystemExit(f"Нет контуров для кодов {sorted(missing)}")

    # Точка, где сходятся три границы и больше, делит контур на участки
    near: dict[tuple, set] = defaultdict(set)
    for polygons in shapes.values():
        for polygon in polygons:
            for ring in polygon:
                for i, p in enumerate(ring):
                    near[p] |= {ring[i - 1], ring[(i + 1) % len(ring)]}
    nodes = {p for p, around in near.items() if len(around) > 2}

    def reduce_ring(ring: list) -> list:
        cuts = [i for i, p in enumerate(ring) if p in nodes]
        if len(cuts) < 2:  # остров или анклав, начало и дальняя точка одинаковы для обоих соседей
            start = cuts[0] if cuts else ring.index(min(ring))
            far = max(ring, key=lambda p: ((p[0] - ring[start][0]) ** 2 + (p[1] - ring[start][1]) ** 2, p))
            cuts = sorted({start, ring.index(far)})
        out = []
        for a, b in zip(cuts, cuts[1:] + [cuts[0] + len(ring)]):
            arc = [ring[i % len(ring)] for i in range(a, b + 1)]
            backwards = (arc[0], arc[1]) > (arc[-1], arc[-2])
            line = simplify([project(*p) for p in (reversed(arc) if backwards else arc)], TOLERANCE_KM)
            out += (line[::-1] if backwards else line)[:-1]
        return [[round(x), round(y)] for x, y in out]

    result = []
    for code, polygons in sorted(shapes.items()):
        reduced = []
        largest = max(area([project(*p) for p in polygon[0]]) for polygon in polygons)
        for polygon in polygons:
            size = area([project(*p) for p in polygon[0]])
            if size < MIN_ISLAND_KM2 and size < largest:
                continue
            rings = [r for r in map(reduce_ring, polygon) if len(r) > 2]
            if rings:
                reduced.append([r + [r[0]] for r in rings])
        result.append({"type": "Feature", "properties": {"name": code}, "geometry": {"type": "MultiPolygon", "coordinates": reduced}})
    return {"type": "FeatureCollection", "source": "Natural Earth, 1:10m, public domain", "features": result}


if __name__ == "__main__":
    collection = build(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["features"])
    target = Path(__file__).resolve().parents[2] / "frontend" / "regions.geo.json"
    target.write_text(json.dumps(collection, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Контуров {len(collection['features'])}, {target.stat().st_size // 1024} КБ")
