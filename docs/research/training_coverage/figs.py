"""Рисунки статьи. Запуск после calc.py: python figs.py. Холст равен размеру в документе, поэтому шрифт в печати равен указанному.
Значения подписаны числами, группы различаются и формой знака, поэтому рисунки читаются в чёрно-белой печати."""
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.lines import Line2D
from matplotlib.patches import Rectangle

HERE = Path(__file__).parent
OUT = HERE / "img"; OUT.mkdir(exist_ok=True)
CM = 1 / 2.54
INK, GREY, GRID = "#1a1a1a", "#6b7075", "#dfe2e6"
plt.rcParams.update({"font.family": "Times New Roman", "font.size": 12, "axes.edgecolor": GREY, "axes.labelcolor": INK, "text.color": INK, "xtick.color": INK, "ytick.color": INK,
                     "axes.spines.top": False, "axes.spines.right": False, "mathtext.fontset": "stix", "hatch.linewidth": 0.6})
R = pd.read_csv(HERE / "result_Q.csv", sep=";", encoding="utf-8-sig", dtype={"r": str}).set_index("r")

MAP = """
. . . . . 51 . . . . . . . . . . . 87
. . . . 10 29 83 . 89 . . . . 14 . 49 41 .
. . 78 47 53 35 11 . 86 . . . . . . . . .
39 . 60 69 76 44 43 59 66 72 70 24 38 28 27 . 65 .
. . 67 40 50 33 37 12 18 45 55 42 19 03 75 79 25 .
. . 32 57 77 62 52 21 16 02 74 54 22 17 . . . .
. . 46 71 48 68 13 73 63 56 . . 04 . . . . .
. . 31 36 58 64 . . . . . . . . . . . .
95 90 93 94 61 34 30 . . . . . . . . . . .
91 92 01 23 26 08 . . . . . . . . . . . .
. . . 09 07 15 06 20 05 . . . . . . . . .
"""
ABBR = pd.read_csv(HERE / "данные" / "субъекты.csv", sep=";", encoding="utf-8-sig", dtype={"r": str}).dropna(subset=["abbr"]).set_index("r").abbr.to_dict()   # расшифровка в приложении
COLORS, BOUNDS = ["#b2442f", "#e0936b", "#f8dfcc", "#d5e4f0", "#86b1d6", "#2f6fb3"], [-2, -1, 0, 1, 2]


def num(v, k=1):
    s = f"{v:.{k}f}".rstrip("0").rstrip(".").replace(".", ",").replace("-", "−")
    return "0" if s in ("−0", "") else s


def tilemap():
    cells = [(c, x, y) for y, line in enumerate(MAP.strip().splitlines()) for x, c in enumerate(line.split()) if c != "."]
    assert len(cells) == len({c for c, _, _ in cells}) == 89 == len(ABBR) and set(R.index) <= set(ABBR)
    w, h = 16.9, 16.9 * 11.65 / 18.5                     # поля вокруг карты оставлены под рамку рисунка
    fig = plt.figure(figsize=(w * CM, h * CM)); ax = fig.add_axes([0, 0, 1, 1]); ax.set_xlim(-0.25, 18.25); ax.set_ylim(-10.45, 1.2); ax.axis("off"); rend, unit = fig.canvas.get_renderer(), w / 18.5 * CM * fig.dpi
    for c, x, y in cells:
        known = c in R.index; v = R.y.get(c); k = sum(v >= b for b in BOUNDS) if known else None; ink = "white" if k in (0, 5) else INK
        ax.add_patch(Rectangle((x + 0.03, -y + 0.03), 0.94, 0.94, facecolor=COLORS[k] if known else "white", edgecolor="none" if known else "#9aa3a9", hatch=None if known else "////", lw=0.6))
        t = ax.text(x + 0.5, -y + (0.73 if known else 0.5), ABBR[c], ha="center", va="center", fontsize=8.75, color=ink, bbox=None if known else dict(facecolor="white", edgecolor="none", pad=0.3))
        while t.get_window_extent(rend).width > 0.93 * unit:
            t.set_fontsize(t.get_fontsize() - 0.25)
        if t.get_fontsize() < 8.75: print("уменьшено", ABBR[c], t.get_fontsize())
        if known:
            ax.text(x + 0.5, -y + 0.31, num(v), ha="center", va="center", fontsize=11, color=ink, fontweight="bold" if R.bh[c] else "normal")
    x0, y0, s, b = 10.0, -8.3, 1.25, 0.5
    for i, col in enumerate(COLORS):
        ax.add_patch(Rectangle((x0 + i * s, y0), s, b, facecolor=col, lw=0))
    for i, (up, dn) in enumerate(zip(("−2", "−1", "0", "1", "2"), ("1/4", "1/2", "1", "2", "4")), 1):
        ax.plot([x0 + i * s] * 2, [y0 - 0.12, y0 + b + 0.12], color="black", lw=1); ax.text(x0 + i * s, y0 + b + 0.2, up, ha="center", va="bottom", fontsize=11); ax.text(x0 + i * s, y0 - 0.2, dn, ha="center", va="top", fontsize=11)
    ax.text(x0 + 3 * s, y0 + b + 0.85, "Обеспеченность $y^{*}$", ha="center", va="bottom", fontsize=11.5); ax.text(x0 + 3 * s, y0 - 0.8, "Отношение к типичному субъекту", ha="center", va="top", fontsize=11.5)
    ax.add_patch(Rectangle((x0 + 0.9, y0 - 1.93), 0.75, 0.45, facecolor="white", edgecolor="#9aa3a9", hatch="////", lw=0.6)); ax.text(x0 + 1.85, y0 - 1.7, "показатель не рассчитан", va="center", fontsize=11.5)
    fig.savefig(OUT / "fig1_map_q.png", dpi=300, facecolor="white"); plt.close(fig)


def two_sources():
    """Распределение субъектов по числу обученных на 100 работников: четыре обследования работодателей и своды 1-ПК."""
    rd = lambda f: pd.read_csv(HERE / "данные" / f, sep=";", encoding="utf-8-sig", dtype={"r": str})
    T, E, K = (x[x.s == "Q"] for x in (rd("обучение_1пк.csv"), rd("численность_58699.csv"), rd("доля_обученных_1-кадры.csv")))
    regs = sorted(T[T.year == 2025].r.unique()); tr, em = T.pivot_table(index="r", columns="year", values="trained", aggfunc="sum").reindex(regs).fillna(0), E.pivot(index="r", columns="year", values="E").reindex(regs)
    last = [2023, 2024, 2025]
    rows = [(str(y), K[K.year == y].set_index("r").share.reindex(regs).dropna(), "job") for y in (2010, 2013, 2016, 2020)] + [("2020", 100 * tr[2020] / em[2020], "loc"), ("2023-2025", 100 * tr[last].mean(axis=1) / em[last].mean(axis=1), "loc")]
    BL, OR = "#1f5fa8", "#c4570c"; ypos = [6.4, 5.4, 4.4, 3.4, 1.7, 0.7]; fig, ax = plt.subplots(figsize=(16.9 * CM, 8.9 * CM), layout="constrained"); fig.get_layout_engine().set(w_pad=0.08, h_pad=0.07); rng = np.random.default_rng(4)
    for (name, v, kind), y in zip(rows, ypos):
        col = BL if kind == "job" else OR; q1, q2, q3 = v.quantile([0.25, 0.5, 0.75])
        ax.add_patch(Rectangle((q1, y - 0.37), q3 - q1, 0.74, facecolor=col, alpha=0.18, lw=0, zorder=1)); ax.plot([q2, q2], [y - 0.37, y + 0.37], color=col, lw=2.2, zorder=4)
        ax.scatter(v, y + rng.uniform(-0.27, 0.27, len(v)), s=17, marker="o" if kind == "job" else "^", facecolor=col, edgecolor="white", lw=0.4, alpha=0.85, zorder=3)
        ax.text(121, y, f"{num(q1)}-{num(q3)}", ha="left", va="center", fontsize=12)
    ax.text(121, 7.35, "Половина\nсубъектов", ha="left", va="center", fontsize=12, linespacing=0.95)
    ax.text(0, 7.25, "По отчётам работодателей", color=BL, fontsize=12.5, fontweight="bold", va="center", bbox=dict(facecolor="white", edgecolor="none", pad=1.5)); ax.text(0, 2.55, "По данным обучающих организаций", color=OR, fontsize=12.5, fontweight="bold", va="center", bbox=dict(facecolor="white", edgecolor="none", pad=1.5))
    ax.set_yticks(ypos, [r[0] for r in rows]); ax.tick_params(axis="y", length=0); ax.set_ylim(0.15, 7.85); ax.set_xlim(-2, 142); ax.set_xticks(range(0, 121, 20)); ax.spines["bottom"].set_bounds(0, 120); ax.spines["left"].set_visible(False)
    for g in range(0, 121, 20): ax.plot([g, g], [0.15, 6.9], color=GRID, lw=0.8, zorder=0)
    ax.set_xlabel("Обучено на 100 работников отрасли", x=0.42); print("наибольшее значение", {r[0] + r[2]: round(r[1].max(), 1) for r in rows})
    fig.savefig(OUT / "fig2_two_sources.png", dpi=300, facecolor="white"); plt.close(fig)


def typology(names=True, out="fig3_typology.png"):
    """Типология субъектов: частота обучения работников (главный признак) и объём местного обучения, обе величины относительно медианы.
    Подписаны только субъекты с редким обучением, состав остальных групп дан в таблице. Знак без заливки: число обученных за 2023-2025 годы менялось больше чем вчетверо."""
    t = pd.read_csv(HERE / "typology.csv", sep=";", encoding="utf-8-sig", dtype={"r": str}).set_index("r"); BL, OR, GR, NG = "#1f5fa8", "#c4570c", "#2a9d6f", "#8f969e"    # тройка различима при дальтонизме
    fig, ax = plt.subplots(figsize=(16.9 * CM, 8.2 * CM), layout="constrained"); fig.get_layout_engine().set(w_pad=0.08, h_pad=0.07); ax.set_xscale("log", base=2)
    low, top, rare, few, many, x0, x1 = 34, 155, 75, 0.5, 2, 2 ** -5.35, 2 ** 3.3
    for a, b, c, d, col in ((x0, few, rare, top, BL), (few, many, rare, top, NG), (many, x1, rare, top, GR), (x0, x1, low, rare, OR)): ax.add_patch(Rectangle((a, c), b - a, d - c, facecolor=col, alpha=0.1, lw=0, zorder=0))
    for v in (few, many): ax.plot([v, v], [rare, top], color="white", lw=2.5, zorder=1)
    ax.plot([x0, x1], [rare, rare], color="white", lw=2.5, zorder=1)
    for g, col, mk, s in (("обычно", NG, "o", 20), ("мало", BL, "o", 40), ("много", GR, "s", 38), ("редко", OR, "v", 70)):
        for shaky in (False, True):
            x = t[(t.group == g) & (t.shaky == shaky)]; ax.scatter(x.local, 100 * x.job, s=s, marker=mk, facecolor="white" if shaky else col, edgecolor=col if shaky else "white", lw=1.4 if shaky else 0.5, zorder=3)
    for x, y, s, col in (((x0 * few) ** 0.5, 147, "Мало", BL), ((few * many) ** 0.5, 147, "Обычно", "#5b6168"), ((many * x1) ** 0.5, 147, "Много", "#1d7a55"), ((many * x1) ** 0.5, 45, "Редко", OR)):
        ax.text(x, y, s, color=col, fontsize=13.5, fontweight="bold", ha="center", va="center", zorder=2)
    lab = {"06": ("Ингушетия", 10, 0, "left"), "20": ("Чеченская Республика", 10, 0, "left"), "07": ("Кабардино-Балкария", 10, 0, "left"), "09": ("Карачаево-Черкесия", -10, -7, "right"), "05": ("Дагестан", -10, -2, "right")}
    assert set(lab) == set(t.index[t.group == "редко"]) and (100 * t.job[t.group != "редко"] > rare).all() and (100 * t.job[t.group == "редко"] <= rare).all()
    for r, (s, dx, dy, ha) in lab.items() if names else (): ax.annotate(s, (t.local[r], 100 * t.job[r]), xytext=(dx, dy), textcoords="offset points", fontsize=12, ha=ha, va="center", zorder=2.5)
    ax.set_xlim(x0, x1); ax.set_ylim(low, top); ax.set_xticks([1 / 32, 1 / 8, 1 / 2, 1, 2, 8], ["1/32", "1/8", "1/2", "1", "2", "8"]); ax.minorticks_off(); ax.set_yticks([50, 75, 100, 125])
    ax.set_xlabel("Объём местного обучения, отношение к медиане"); ax.set_ylabel("Частота обучения\nработников, % медианы"); fig.savefig(OUT / out, dpi=300, facecolor="white"); plt.close(fig)


if __name__ == "__main__":
    tilemap(); two_sources(); typology(); print("готово")
