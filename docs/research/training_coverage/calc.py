"""Все числа статьи об обеспеченности местным обучением. Запуск: python calc.py. Данные в папке «данные», итог в numbers.json, result_Q.csv, result_P.csv и typology.csv.

Обозначения: r субъект, s раздел ОКВЭД, T обученные (1-ПК), V вакантные места (57768), E численность (58699),
P вакансии портала, D вакансии с требованием ДПО, d = D/P, y* = log2(T/(V d)) относительно медианы субъектов раздела.
Обучение и вакантные места берутся средними за 2023-2025 годы, доля d за 19.09-18.12.2026.
"""
import json
import sys
from itertools import combinations
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import chi2, f as fdist, mannwhitneyu, spearmanr, t as tdist

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).parent
YEARS = [2023, 2024, 2025]
LN2 = np.log(2)
MIN_D, MIN_REGIONS = 30, 5
OUT = {}


def read(name, **kw):
    return pd.read_csv(HERE / "данные" / name, sep=";", encoding="utf-8-sig", dtype={"r": str}, **kw)


def rho(a, b):
    j = pd.concat([a, b], axis=1).dropna()
    return float(spearmanr(j.iloc[:, 0], j.iloc[:, 1])[0])


regions = read("субъекты.csv").set_index("r"); NAME, FD = regions.name.to_dict(), regions.fd.to_dict()
pk = read("обучение_1пк.csv"); T_all = pk.pivot_table(index=["r", "s"], columns="year", values="trained", aggfunc="sum").fillna(0)
PK_REG = sorted(pk[pk.year == 2025].r.unique())                       # субъекты со сводами 1-ПК
vj = read("вакантные_места_57768.csv"); vj["year"] = vj.q.str[:4].astype(int); VQ = vj.pivot(index=["r", "s"], columns="q", values="V")
VY = vj.groupby(["r", "s", "year"]).V.mean().unstack("year")
EY = read("численность_58699.csv").pivot(index=["r", "s"], columns="year", values="E")
vac = read("вакансии_19.09-18.12.2026.csv")
T, V, E = T_all[YEARS].mean(axis=1), VY[YEARS].mean(axis=1), EY[YEARS].mean(axis=1)


def portal(col="D", base="P", data=None):
    """P, D и относительная ошибка доли D/P с группировкой вакансий по работодателям и без неё."""
    x = (vac if data is None else data); x = x[x.s != "-"]
    g = x.groupby(["r", "s"]).agg(P=(base, "sum"), D=(col, "sum"), m=("emp", "size"))
    y = x.join(g[["P", "D"]].rename(columns={"P": "gp", "D": "gd"}), on=["r", "s"]); u = ((y[col] - y.gd / y.gp * y[base]) ** 2).groupby([y.r, y.s]).sum()
    g["cv"] = np.sqrt(u * g.m / (g.m - 1).clip(lower=1)) / g.D; g["cv_ind"] = np.sqrt((1 / g.D - 1 / g.P).clip(lower=0)); return g


S = portal(); d = S.D / S.P
ok = pd.concat([T.rename("T"), V.rename("V"), S.D], axis=1).dropna(); ok = ok[(ok.D >= MIN_D) & (ok["T"] > 0) & (ok.V > 0) & ok.index.get_level_values(0).isin(PK_REG)]
n_reg = ok.groupby("s").size(); SECT = n_reg[n_reg >= MIN_REGIONS].to_dict()


def y_star(sec, t=T, v=V, share=d, idx=None):
    i = [(r, sec) for r in (idx if idx is not None else ok.xs(sec, level="s").index)]
    q = (t.reindex(i) / (v.reindex(i) * share.reindex(i))).droplevel("s"); q = q[np.isfinite(q) & (q > 0)]; return np.log2(q / q.median())


def bh(p, a=0.05):
    o = np.argsort(p.values); k = np.flatnonzero(p.values[o] <= a * np.arange(1, len(p) + 1) / len(p)); r = np.zeros(len(p), bool); r[o[: k.max() + 1 if len(k) else 0]] = True; return pd.Series(r, p.index)


def errors(sec, y, base=VY, share=True):
    """Ошибка отношения T/V по трём годам, доли d по работодателям и медианы (в единицах log2), критерий Стьюдента.
    При base=EY, share=False то же для обученных на одного работника: доли d в этом отношении нет."""
    i = [(r, sec) for r in y.index]; t, v = T_all.loc[i, YEARS].droplevel("s"), base.loc[i, YEARS].droplevel("s"); ratio = t.sum(axis=1) / v.sum(axis=1); n = len(YEARS)
    e = pd.DataFrame({"se_tv": np.sqrt(((t - v.mul(ratio, axis=0)) ** 2).sum(axis=1) / (n - 1) / n) / t.mean(axis=1) / LN2, "se_d": S.loc[i].cv.droplevel("s") / LN2 * share, "m": S.loc[i].m.droplevel("s")})
    sim = y.values + np.random.default_rng(1).normal(size=(4000, len(y))) * np.hypot(e.se_tv, e.se_d).values; se_m = np.median(sim, axis=1).std()
    e["se"] = np.sqrt(e.se_tv ** 2 + e.se_d ** 2 + se_m ** 2); e["df"] = e.se ** 4 / (e.se_tv ** 4 / (n - 1) + e.se_d ** 4 / (e.m - 1)); e["p"] = 2 * tdist.sf((y / e.se).abs(), e.df); e["bh"] = bh(e.p); return e, float(se_m)


# ---------------------------------------------------------------- исходные данные
w = vac[vac.r.isin(PK_REG)]
OUT["данные"] = {"вакансий": int(w.P.sum()), "с ДПО": int(w.D.sum()), "без раздела, %": round(100 * w[w.s == "-"].P.sum() / w.P.sum(), 1), "доля ДПО, %": round(100 * w.D.sum() / w.P.sum(), 1),
                 "обучено в год, млн": round(T.sum() / 1e6, 2), "вакантных мест в среднем, млн": round(V[V.index.get_level_values(0).isin(PK_REG)].sum() / 1e6, 2),
                 "численность Q, млн": round(E.xs("Q", level="s").sum() / 1e6, 2), "обучено Q": T_all.xs("Q", level="s")[YEARS].sum().to_dict(), "субъектов по разделам": SECT}
c = read("состав_слушателей_Q_РФ.csv"); q25 = c[c.year == 2025].groupby("col_no").value.sum()
OUT["состав Q 2025"] = {"всего": float(q25[4]), "работники организаций, %": round(100 * q25[5] / q25[4], 1), "студенты, %": round(100 * (q25[16] + q25[17]) / q25[4], 1), "служба занятости": float(q25[14]), "ПК, %": round(100 * c[(c.year == 2025) & (c.col_no == 4) & (c.section_code.astype(str) == "2.3.1")].value.sum() / q25[4], 1)}

# ---------------------------------------------------------------- индекс несоответствия
Dr = S.D[S.index.get_level_values(0).isin(PK_REG)]; t_s = T.groupby("s").sum(); v_s = Dr.groupby("s").sum().reindex(t_s.index).fillna(0); ts, vs = t_s / t_s.sum(), v_s / v_s.sum(); gap = vs - ts
index = lambda a, b: float(0.5 * (a / a.sum() - b / b.sum()).abs().sum())
def VAR_I(col): a = portal(col).D; a = a[a.index.get_level_values(0).isin(PK_REG)].groupby("s").sum().reindex(t_s.index).fillna(0); return [round(index(a, t_s), 3), round(a["Q"] / a.sum(), 3)]
M = pd.concat([T.rename("T"), Dr.rename("D")], axis=1).fillna(0).reset_index(); M = M[M.r.isin(PK_REG)]; M["g"] = M.D / M.groupby("r").D.transform("sum") - M["T"] / M.groupby("r")["T"].transform("sum")
tot = M.groupby("r").D.sum(); big = tot[tot >= 100].index; contrib = (M[M.s == "Q"].set_index("r").g / M[M.g > 0].groupby("r").g.sum()).reindex(big)
rng = np.random.default_rng(7); sim = {}
for sd in (0.5, 1, 2):
    z = np.exp(rng.normal(0, sd, (400000, len(v_s)))) * v_s.values; sim[sd] = np.percentile(0.5 * np.abs(z / z.sum(1, keepdims=True) - ts.values).sum(1), [5, 95]).round(4).tolist()
OUT["индекс"] = {"I": round(index(v_s, t_s), 3), "Q спрос": round(vs["Q"], 3), "Q обучение": round(ts["Q"], 3), "P спрос": round(vs["P"], 3), "P обучение": round(ts["P"], 3), "Q в сумме положительных": round(gap["Q"] / gap[gap > 0].sum(), 3),
                 "только из текста": VAR_I("D_text"), "без аккредитации": VAR_I("D_narrow"), "без Q": round(index(v_s.drop("Q"), t_s.drop("Q")), 3), "без Q и P": round(index(v_s.drop(["Q", "P"]), t_s.drop(["Q", "P"])), 3), "субъектов >=100": len(big), "медианный вклад Q": round(contrib.median(), 3), "сценарии 5-95%": sim}

# ---------------------------------------------------------------- охват портала
last4 = ["2025-07-01", "2025-10-01", "2026-01-01", "2026-04-01"]
def coverage(v, p=S.P):
    m = pd.concat([p.rename("P"), v.rename("V")], axis=1).dropna().reset_index(); m = m[(m.P >= 30) & (m.V >= 30) & m.r.isin(PK_REG)].reset_index(drop=True); y = np.log2(m.P / m.V).values; wt = (1 / (1 / m.P + 1 / m.V)).values; wt = wt / wt.mean(); k = np.sqrt(wt)
    def rss(x): b, *_ = np.linalg.lstsq(x * k[:, None], y * k, rcond=None); return b, float((wt * (y - x @ b) ** 2).sum()), np.linalg.matrix_rank(x * k[:, None])
    a, b = pd.get_dummies(m.s).astype(float), pd.get_dummies(m.r).astype(float); _, s1, k1 = rss(a.values); co, s2, k2 = rss(np.hstack([a.values, b.values])); st = float((wt * (y - np.average(y, weights=wt)) ** 2).sum()); n = len(m)
    F = ((s1 - s2) / (k2 - k1)) / (s2 / (n - k2)); br = pd.Series(co[a.shape[1]:], b.columns); br -= br.median(); as_ = pd.Series(co[: a.shape[1]], a.columns)
    return br, {"пар": n, "субъектов": m.r.nunique(), "R2 разделы": round(1 - s1 / st, 2), "R2 +субъекты": round(1 - s2 / st, 2), "F": round(F, 1), "df": [k2 - k1, n - k2], "p": float(fdist.sf(F, k2 - k1, n - k2)), "SD разделов": round(as_.std(), 2), "SD субъектов": round(br.std(), 2), "раз": round(2 ** br.std(), 2)}
one_ = pd.concat([S.P, VQ[last4].mean(axis=1).rename("V")], axis=1).dropna(); one_ = one_[(one_.P >= 30) & (one_.V >= 30) & one_.index.get_level_values(0).isin(PK_REG)]
br, OUT["охват"] = coverage(VQ[last4].mean(axis=1)); OUT["охват"]["крайние"] = {NAME[r]: round(x, 2) for r, x in pd.concat([br.nsmallest(5), br.nlargest(3)]).items()}
OUT["охват"]["отношение больше единицы"] = int((one_.P > one_.V).sum()); lev = pd.concat([S.P.groupby("r").sum(), VQ[last4].mean(axis=1).groupby("r").sum().rename("V")], axis=1).reindex(PK_REG); OUT["охват"]["корреляция Пирсона по субъектам"] = round(lev.P.corr(lev.V), 2)

# ---------------------------------------------------------------- обеспеченность
res = {}
for sec in SECT:
    y = y_star(sec); e, se_m = errors(sec, y); raw = (T / S.D).xs(sec, level="s").reindex(y.index); raw = np.log2(raw / raw.median()); tv = (T / V).xs(sec, level="s").reindex(y.index); sig = e.p < 0.05; res[sec] = e.assign(y=y)
    OUT[f"обеспеченность {sec}"] = {"n": len(y), "квартили": y.quantile([0.25, 0.75]).round(2).tolist(), "размах, раз": round(2 ** (y.max() - y.min())), "медиана ошибки": round(e.se.median(), 2), "ошибка медианы": round(se_m, 3), "ошибка доли: независимо / по работодателям": [round((S.cv_ind.xs(sec, level="s").reindex(y.index) / LN2).median(), 2), round(e.se_d.median(), 2)],
        "значимо": int(sig.sum()), "ниже": int((sig & (y < 0)).sum()), "выше": int((sig & (y > 0)).sum()), "с поправкой BH": int(e.bh.sum()), "BH ниже, выше": [int((e.bh & (y < 0)).sum()), int((e.bh & (y > 0)).sum())], "без поправки y": {NAME[r]: round(raw[r], 2) for r in ("77", "50") if r in raw.index}, "rho y и y*": round(rho(raw, y), 2), "rho с T/V": round(rho(tv, y), 2),
        "доля d, квартили": d.xs(sec, level="s").reindex(y.index).quantile([0.25, 0.5, 0.75]).round(3).tolist(), "крайние": {NAME[r]: round(x, 2) for r, x in pd.concat([y.nsmallest(5), y.nlargest(5)[::-1]]).items()}}
y = res["Q"].y
OUT["нет в расчёте Q"] = [NAME[r] for r in PK_REG if r not in y.index]
span = T_all.xs("Q", level="s").loc[y.index, YEARS]; span = span.max(axis=1) / span.min(axis=1).clip(lower=1); OUT["обучение менялось больше чем вчетверо"] = {NAME[r]: round(x, 1) for r, x in span[span > 4].items()}

# ---------------------------------------------------------------- устойчивость
other = read("вакансии_другие_окна.csv").set_index(["window", "r", "s"]); yr, cut = other.xs("год"), other.xs("срез"); emp = read("вакансии_раздел_по_работодателю.csv").set_index(["r", "s"])
kind = lambda k: pk[pk.k == k].pivot_table(index=["r", "s"], columns="year", values="trained", aggfunc="sum").fillna(0)[YEARS].mean(axis=1)
one = d * 0 + 1; share = lambda col, base="P": (lambda g: g.D / g.P)(portal(col, base))
VARIANTS = {"доля ДПО за год (19.12.2025-18.12.2026)": (T, V, yr.D / yr.P), "доля ДПО за 10.2025-06.2026": (T, V, cut.D / cut.P), "требование названо в тексте": (T, V, share("D_text")), "без аккредитации": (T, V, share("D_narrow")), "по числу рабочих мест": (T, V, share("places_dpo", "places")),
            "раздел по работодателю": (T, V, emp.D / emp.P), "места IV кв. 2025 - II кв. 2026": (T, VQ[last4[1:]].mean(axis=1), d), "обучение и места за 2025 год": (T_all[2025], VY[2025], d), "только переподготовка": (kind("ПП"), V, d), "без портала": (T, V, one), "на 100 работников": (T, E, one)}
OUT["устойчивость"] = {}
for sec in SECT:
    base = y_star(sec); OUT["устойчивость"][sec] = {}
    for name, (a, b_, c_) in VARIANTS.items():
        z = y_star(sec, a, b_, c_, base.index); b0 = base.reindex(z.index); b0 = b0 - b0.median(); OUT["устойчивость"][sec][name] = {"n": len(z), "rho": round(rho(b0, z), 2), "знак, %": round(100 * float((np.sign(b0) != np.sign(z)).mean())), "сдвиг": round(float((b0 - z).abs().median()), 2)}
j = pd.concat([d.xs("Q", level="s"), (cut.D / cut.P).xs("Q", level="s")], axis=1).reindex(y.index); OUT["доля d в двух окнах, rho"] = round(rho(j.iloc[:, 0], j.iloc[:, 1]), 2)
mm = vac[(vac.s == "Q") & (vac.med > 0) & vac.r.isin(y.index)]; g = mm.groupby("r")[["med", "med_text"]].sum(); p_r = g.med_text / g.med; p0 = g.med_text.sum() / g.med.sum(); u = mm.join(p_r.rename("p"), on="r"); u = ((u.med_text - u.p * u.med) ** 2).groupby(u.r).sum(); m_ = mm.groupby("r").size(); se = np.sqrt(u * m_ / (m_ - 1)) / g.med; stat = (((p_r - p0) / se) ** 2).sum()
OUT["склонность писать требование"] = {"медицинских должностей": int(g.med.sum()), "названо в тексте, %": round(100 * p0, 1), "мин": [NAME[p_r.idxmin()], round(100 * p_r.min(), 1)], "макс": [NAME[p_r.idxmax()], round(100 * p_r.max(), 1)], "p однородности": float(chi2.sf(stat, len(g) - 1)), "у кого не меньше 100: число, мин, макс": (lambda b: [len(b), NAME[b.idxmin()], round(100 * b.min(), 1), NAME[b.idxmax()], round(100 * b.max(), 1)])(p_r[g.med >= 100]), "квартили, %": (100 * p_r).quantile([0.25, 0.75]).round(1).tolist(), "медицинские среди ДПО Q, %": round(100 * vac[(vac.s == "Q") & vac.r.isin(PK_REG)].med.sum() / vac[(vac.s == "Q") & vac.r.isin(PK_REG)].D.sum(), 1), "rho доли медицинских с d": round(rho(g.med / S.P.xs("Q", level="s"), d.xs("Q", level="s").reindex(y.index)), 2), "только по должности, % вакансий с ДПО в Q": round(100 * (1 - vac[(vac.s == "Q") & vac.r.isin(PK_REG)].D_text.sum() / vac[(vac.s == "Q") & vac.r.isin(PK_REG)].D.sum()), 1)}

# ---------------------------------------------------------------- место учёта слушателей
k1 = read("обучение_работодатели_61486.csv"); by_job = k1[k1.pos == "Всего"].set_index(["r", "s"]).x
share_job = read("доля_обученных_1-кадры.csv").pivot(index="r", columns=["s", "year"], values="share"); SURVEYS = [2010, 2013, 2016, 2020]   # доля обученных работников, % (ЕМИСС 40573, 57977, 61491)
def two(sec):
    z = pd.DataFrame({"pk": T_all[2020].xs(sec, level="s"), "emp": by_job.xs(sec, level="s"), "E": EY[2020].xs(sec, level="s")}).reindex(PK_REG); z["pk100"], z["emp100"] = 100 * z.pk / z.E, share_job[sec][2020].reindex(PK_REG); return z
OUT["место учёта"] = {}
for sec in ("Q", "P"):
    z = two(sec); OUT["место учёта"][sec] = {"n": int(z.emp100.notna().sum()), "обследования, квартили": {q: share_job[sec][q].reindex(PK_REG).quantile([0.25, 0.5, 0.75]).round(1).tolist() for q in SURVEYS}, "rho с 1-ПК 2023-2025": {q: round(rho(share_job[sec][q], (100 * T / E).xs(sec, level="s").reindex(PK_REG)), 2) for q in SURVEYS}, "1-ПК на 100, квартили": z.pk100.quantile([0.25, 0.5, 0.75]).round(1).tolist(), "работодатели на 100, квартили": z.emp100.quantile([0.25, 0.5, 0.75]).round(1).tolist(), "rho": round(rho(z.pk100, z.emp100), 2)}
Z = two("Q"); R = res["Q"].join(Z[["pk100", "emp100"]]).join((100 * T / E).xs("Q", level="s").rename("t100")).join((np.log2((T / E).xs("Q", level="s").reindex(y.index) / (T / E).xs("Q", level="s").reindex(y.index).median())).rename("y_e"))
R["vac100"] = (100 * V / E).xs("Q", level="s"); vuz = read("вузы_минздрава_1286-р.csv"); R["vuz"] = R.index.isin(vuz.r);   # вузы и институты усовершенствования врачей
R = R.join(share_job["Q"].rename(columns=lambda q: f"emp_{q}")); R["name"] = [NAME[r] for r in R.index]; R["fd"] = [FD[r] for r in R.index]
R["group"] = np.where(R.y <= -1, "низкая", np.where(R.y >= 1, "высокая", "средняя")); from scipy.stats import spearmanr as sp
r_, p_ = sp(R.y, R.emp100); mu = np.log2((Z.pk / Z.emp).replace(0, np.nan)).reindex(R.index)
OUT["место учёта"].update({"rho y* с отчётами работодателей": [round(r_, 2), round(p_, 2)], "rho y* с отношением 1-ПК/работодатели 2020": round(rho(R.y, mu), 2), "примеры 2020 (1-ПК, работодатели)": {NAME[r]: [round(Z.pk100[r], 1), round(Z.emp100[r], 1)] for r in ("77", "50", "33", "44", "58", "78", "47", "89")},
    "группы": R.groupby("group").agg(n=("y", "size"), pk_2325=("t100", "median"), pk_2020=("pk100", "median"), emp_2010=("emp_2010", "median"), emp_2013=("emp_2013", "median"), emp_2016=("emp_2016", "median"), emp_2020=("emp_2020", "median"), vac100=("vac100", "median"), vuz=("vuz", "sum")).round(3).T.to_dict()})
a, b_ = R.y[R.vuz], R.y[~R.vuz]; o = R.sort_values("y"); OUT["вузы Минздрава"] = {"с вузом": len(a), "без": len(b_), "медианы": [round(a.median(), 2), round(b_.median(), 2)], "раз": round(2 ** (a.median() - b_.median()), 1), "p": float(mannwhitneyu(a, b_).pvalue), "в верхней десятке": int(o.vuz.tail(10).sum()), "в нижней десятке": int(o.vuz.head(10).sum())}
x_ = np.column_stack([np.ones(len(R)), R.vuz.astype(float), np.log2(E.xs("Q", level="s").reindex(R.index))]); co_ = np.linalg.lstsq(x_, R.y.values, rcond=None)[0]; se_ = np.sqrt(np.diag(((R.y.values - x_ @ co_) ** 2).sum() / (len(R) - 3) * np.linalg.inv(x_.T @ x_)))
OUT["вузы Минздрава"]["различие с поправкой на размер отрасли"] = [round(co_[1], 2), round(se_[1], 2), float(2 * tdist.sf(abs(co_[1] / se_[1]), len(R) - 3))]
e_, _ = errors("Q", R.y_e, EY, False); R["se_e"], R["p_e"], R["bh_e"] = e_.se, e_.p, e_.bh   # отличие от типичного субъекта по числу обученных на одного работника
lo, hi = R[(R.y <= -1) & (R.y_e <= -1)].sort_values("y"), R[(R.y >= 1) & (R.y_e >= 1)].sort_values("y"); firm = lo[lo.bh & (span.reindex(lo.index) <= 4)]
OUT["две базы"] = {"rho": round(rho(R.y, R.y_e), 2), "низкие": {n_: [round(p, 2), round(q, 1), round(k_, 1)] for n_, p, q, k_ in zip(lo.name, lo.y, lo.t100, lo.emp100)}, "высокие": {n_: [round(p, 2), round(q, 1), round(k_, 1)] for n_, p, q, k_ in zip(hi.name, hi.y, hi.t100, hi.emp100)}, "надёжные низкие": {n_: [round(p, 2), round(q, 3), round(k_, 1)] for n_, p, q, k_ in zip(firm.name, firm.y, firm.t100, firm.emp100)},
    "надёжные низкие по численности": {"наибольшее значение": round(firm.y_e.max(), 2), "значимо": int((firm.p_e < 0.05).sum()), "с поправкой BH": int(firm.bh_e.sum()), "без поправки только": {n_: round(p, 3) for n_, p, b in zip(firm.name, firm.p_e, firm.bh_e) if not b}}, "с вузом среди низких": int(lo.vuz.sum()), "с вузом среди высоких": int(hi.vuz.sum()), "медиана на 100": round(R.t100.median(), 1)}

# Разложение y* = log2(t/e) + log2 e - log2(V/E) - log2 d + const: t местное обучение на 100 работников за 2023-2025 годы, e доля обученных по отчётам работодателей
def parts(year, m=None):
    m = R[f"emp_{year}"] if m is None else m; q = pd.DataFrame({"y": R.y, "расхождение источников": np.log2(R.t100 / m), "обучение работников": np.log2(m), "вакантные места": -np.log2(R.vac100), "доля ДПО": -np.log2(d.xs("Q", level="s").reindex(R.index))}).dropna(); w_ = q.iloc[:, 1:].sum(axis=1) - q.y
    assert w_.max() - w_.min() < 1e-6; share_ = lambda z: 100 * ((z - z.mean(0)) * (z[:, :1] - z[:, 0].mean())).sum(0)[1:] / ((z[:, 0] - z[:, 0].mean()) ** 2).sum()
    g_ = np.random.default_rng(1); z = q.values; b = np.percentile([share_(z[g_.integers(0, len(z), len(z))]) for _ in range(4000)], [2.5, 97.5], axis=0); return {"n": len(q), **{k: [round(v), round(l), round(h)] for k, v, l, h in zip(q.columns[1:], share_(z), *b)}}
OUT["вклад в дисперсию y*, %"] = {q: parts(q) for q in SURVEYS}
OUT["вклад за 2020 год, если обученных отнести ко всем работникам отрасли, %"] = parts(2020, (100 * Z.emp / Z.E).reindex(R.index))   # в доле 61491 нет малых предприятий, в численности 58699 они есть
short = (Z.emp - Z.pk).clip(lower=0); OUT["место учёта"]["обучено местными меньше, чем сообщили"] = {"субъектов": int((Z.pk < Z.emp).sum()), "человек, тыс.": round(short.sum() / 1e3), "% обученных по отчётам": round(100 * short.sum() / Z.emp.sum()), "1-ПК РФ, млн": round(Z.pk.sum() / 1e6, 2)}
k_pk = Z.pk.sum() / Z.emp.sum(); short_ = (Z.emp - Z.pk / k_pk).clip(lower=0); OUT["место учёта"]["то же при равных итогах двух источников"] = {"1-ПК к отчётам, раз": round(k_pk, 2), "субъектов": int((Z.pk / k_pk < Z.emp).sum()), "% обученных по отчётам": round(100 * short_.sum() / Z.emp.sum(), 1)}

# ---------------------------------------------------------------- устойчивость расхождения источников и абсолютный уровень
l100 = lambda y_: (100 * T_all[y_] / EY[y_]).xs("Q", level="s").reindex(PK_REG); OUT["порядок субъектов по местному обучению, rho"] = {f"{a_}-{b_}": round(rho(l100(a_), l100(b_)), 2) for a_, b_ in ((2020, 2025), (2024, 2025))}
OUT["вузы Минздрава"]["доля разброса расхождения источников, %"] = {q: round(100 * np.corrcoef(*(lambda v: (v, R.vuz.reindex(v.index).astype(float)))(np.log2(R.t100 / R[f"emp_{q}"]).dropna()))[0, 1] ** 2) for q in SURVEYS}
level = (T / (V * d)).xs("Q", level="s").reindex(y.index); OUT["обучено на единицу спроса Q"] = {"медиана": round(level.median(), 1), "меньше одного": {NAME[r]: round(x, 2) for r, x in level[level < 1].sort_values().items()}}
OUT["состав Q 2025"]["работники образовательных организаций, %"] = round(100 * q25[7] / q25[4], 1); far = read("дистанционное_обучение_2025.csv").set_index("r"); fs = (far.distance_only / far.trained).reindex(y.index); r_, p_ = sp(fs, y)
OUT["дистанционное обучение 2025"] = {"только дистанционно, млн": round(far.distance_only.sum() / 1e6, 2), "% слушателей": round(100 * far.distance_only.sum() / far.trained.sum(), 1), "rho с y*": round(r_, 2), "p": round(p_, 2)}

# ---------------------------------------------------------------- типология по двум признакам, 85 субъектов, вакансии не нужны
t85 = (100 * T / E).xs("Q", level="s").reindex(PK_REG); rel = share_job["Q"][SURVEYS].reindex(PK_REG); rel = rel / rel.median()   # доля обученных в каждом обследовании относительно медианы
TY = pd.DataFrame({"name": [NAME[r] for r in PK_REG], "fd": [FD[r] for r in PK_REG], "t100": t85, "local": t85 / t85.median(), "job": rel.mean(axis=1), "below": (rel < 1).sum(axis=1), "surveys": rel.notna().sum(axis=1), "vac100": (100 * V / E).xs("Q", level="s"), "y": R.y}, index=PK_REG).join(share_job["Q"].rename(columns=lambda q: f"emp_{q}")); TY["vuz"] = TY.index.isin(vuz.r)
def types(few=0.5, many=2, rare=0.75):
    """Главный признак – частота обучения работников. Порог 0,75 медианы проходит по разрыву между Дагестаном (72%) и следующим субъектом (78%)."""
    return pd.Series(np.select([TY.job <= rare, TY.local <= few, TY.local >= many], ["редко", "мало", "много"], "обычно"), TY.index)
q3 = T_all.xs("Q", level="s").reindex(PK_REG)[YEARS]; TY["span"] = q3.max(axis=1) / q3.min(axis=1).clip(lower=1); TY["shaky"] = TY.span > 4      # объём обучения за три года менялся больше чем вчетверо
TY["firm"] = TY.index.isin(firm.index); TY["group"] = types(); g_ = TY.groupby("group"); ten, rare_ = TY[TY.firm], TY[TY.group == "редко"].sort_values("job")
sets = [list(c) for k in range(1, 5) for c in combinations(SURVEYS, k)]; hits = pd.DataFrame({str(c): rel[c].mean(axis=1) <= 0.75 for c in sets}).sum(axis=1); pairs = rel.corr(method="spearman").values[np.triu_indices(len(SURVEYS), 1)]
OUT["типология"] = {"субъектов": g_.size().to_dict(), "состав": {k: x.sort_values("local").name.tolist() for k, x in g_ if k != "обычно"}, "с вузом": g_.vuz.sum().to_dict(), "с вузом в группах «редко» и «мало»": TY.name[TY.vuz & TY.group.isin(["редко", "мало"])].tolist(), "объём менялся больше чем вчетверо": {k: x.name[x.shaky].tolist() for k, x in g_},
    "местное обучение на 100, от и до": {k: [round(x.t100.min(), 1), round(x.t100.max(), 1)] for k, x in g_}, "частота, % медианы, от и до": {k: [round(100 * x.job.min()), round(100 * x.job.max())] for k, x in g_}, "редкое обучение, % медианы": {n_: round(100 * j_) for n_, j_ in zip(rare_.name, rare_.job)},
    "следующий субъект": [TY.name[TY.job[TY.group != "редко"].idxmin()], round(100 * TY.job[TY.group != "редко"].min())], "сочетаний обследований": len(sets), "ниже порога в стольких сочетаниях": {n_: int(hits[r]) for r, n_ in rare_.name.items()}, "наибольшее число сочетаний у остальных": int(hits[TY.group != "редко"].max()),
    "rho между обследованиями, от и до": [round(pairs.min(), 2), round(pairs.max(), 2)], "мало местного обучения среди «редко»": rare_.name[rare_.local <= 0.5].tolist(), "десять надёжных, % медианы": [round(100 * ten.job.min()), round(100 * ten.job.max())], "десять надёжных в группе «мало»": int((ten.group == "мало").sum()),
    "обучено 2023, 2024, 2025": {NAME[r]: q3.loc[r].astype(int).tolist() for r in ("06", "09")}, "медиана вакантных мест на 100": round(TY.vac100.median(), 1), "Дагестан: обучение и вакантные места на 100, y*": [round(TY.t100["05"], 1), round(TY.vac100["05"], 1), round(TY.y["05"], 2)], "rho признаков": round(rho(TY.local, TY.job), 2),
    "2020 год: места пяти республик с конца": sorted(int(v) for v in TY.emp_2020.rank(method="min")[rare_.index]), "2020 год: % медианы, от и до": [round(100 * rel[2020][rare_.index].min()), round(100 * rel[2020][rare_.index].max())], "2020 год: субъектов": int(TY.emp_2020.notna().sum()), "Кабардино-Балкария: обучение на 100": round(TY.t100["07"], 1)}

low_ = lambda p: set(TY.name[types(rare=p) == "редко"]); rest = TY[TY.group != "редко"]; times = lambda x: round(float(x.max() / x.min()), 2)
OUT["типология"] |= {"порог 70%: выходят": sorted(low_(0.75) - low_(0.7)), "порог 80%: входят": sorted(low_(0.8) - low_(0.75)), "вне «редко» различаются, раз": {"частота": times(rest.job), "объём": times(rest.t100), "объём без звёздочек": times(rest.t100[~rest.shaky])}}

# ---------------------------------------------------------------- объединённые территории
lvl = np.log2((T / (V * d)).xs("Q", level="s").reindex(y.index).median())
def joint(rs): i = [(r, "Q") for r in rs]; dd = S.reindex(i); return float(np.log2(T.reindex(i).sum() / (V.reindex(i) * dd.D / dd.P).sum()) - lvl)
fd_y = {f: joint([r for r in PK_REG if FD[r] == f and (r, "Q") in S.index]) for f in sorted({FD[r] for r in PK_REG})}
z = two("Q"); z["f"] = [FD[r] for r in z.index]; gf = z.groupby("f")[["pk", "emp", "E"]].sum(); te = pd.DataFrame({"T": T.xs("Q", level="s"), "E": E.xs("Q", level="s")}).reindex(PK_REG); te["f"] = [FD[r] for r in te.index]; te = te.groupby("f").sum(); span_ = lambda x: round(float(x.max() / x.min()), 1)
OUT["территории"] = {"Москва и область": round(joint(["77", "50"]), 2), "Санкт-Петербург и область": round(joint(["78", "47"]), 2), "Крым и Севастополь": round(joint(["91", "92"]), 2), "округа": {k: round(x, 2) for k, x in fd_y.items()}, "размах округов, раз": round(2 ** (max(fd_y.values()) - min(fd_y.values())), 1), "на 100 работников по округам: 1-ПК 2023-2025, 1-ПК 2020, работодатели 2020": [span_(te["T"] / te.E), span_(gf.pk / gf.E), span_(gf.emp / gf.E)]}

# ---------------------------------------------------------------- скачки сводов 1-ПК
x = T_all[T_all.index.get_level_values(0).isin(PK_REG)]; x = x[(x[2024] >= 50) & (x[2025] >= 50)]; l = np.log2(x[2025] / x[2024]).abs(); lq = l.xs("Q", level="s"); OUT["скачки 1-ПК 2024-2025"] = {"ячеек": len(l), "медиана": round(l.median(), 2), "больше чем вдвое, %": round(100 * (l > 1).mean()), "Q ячеек": len(lq), "Q медиана": round(lq.median(), 2), "Q больше чем вдвое, %": round(100 * (lq > 1).mean())}
OUT["разное"] = {"обучено Q 2020 к 2019, раз": round(T_all[2020].xs("Q", level="s").sum() / T_all[2019].xs("Q", level="s").sum(), 1), "переподготовка в Q, %": round(100 * kind("ПП").xs("Q", level="s").sum() / T.xs("Q", level="s").sum(), 1), "исключённые субъекты, % обученных Q": round(100 * T.xs("Q", level="s").reindex([r for r in PK_REG if r not in y.index]).sum() / T.xs("Q", level="s").reindex(PK_REG).sum(), 1),
    "руководители и специалисты Q, %": round(100 * k1[(k1.s == "Q") & k1.pos.isin(["Руководители", "Специалисты"])].x.sum() / k1[(k1.s == "Q") & (k1.pos == "Всего")].x.sum()), "обучено по отчётам работодателей Q, млн": round(k1[(k1.s == "Q") & (k1.pos == "Всего")].x.sum() / 1e6, 2), "Мурманская 2024, 2025": T_all.loc[("51", "Q"), [2024, 2025]].tolist(), "организации Мурманская 2024, 2025": read("организации_1пк_Мурманская.csv").set_index("year").organizations.loc[[2024, 2025]].tolist()}

# ---------------------------------------------------------------- качество словаря, 280 размеченных вакансий того же периода (одна с меткой «Неясно» не учтена)
q = read("проверка_словаря.csv"); q["w"] = q.population / q.groupby("stratum").population.transform("size")
def quality(x): w_, a_, b_1 = x.w, x.label_dpo.astype(bool), x.dictionary_dpo.astype(bool); tp = w_[a_ & b_1].sum(); return tp / w_[b_1].sum(), tp / w_[a_].sum()
rng = np.random.default_rng(1); parts_ = [x for _, x in q.groupby("stratum", sort=False)]; boot = np.array([quality(pd.concat([x.iloc[rng.integers(0, len(x), len(x))] for x in parts_])) for _ in range(2000)]); ci = np.percentile(boot, [2.5, 97.5], axis=0)
OUT["словарь"] = {"размечено": len(q) + 1, "точность, %": round(100 * quality(q)[0], 1), "интервал точности": (100 * ci[:, 0]).round(1).tolist(), "полнота, %": round(100 * quality(q)[1], 1), "интервал полноты": (100 * ci[:, 1]).round(1).tolist()}

if __name__ == "__main__":
    R["T"], R["V"], R["E"] = T.xs("Q", level="s"), V.xs("Q", level="s"), E.xs("Q", level="s"); R["P"], R["D"] = S.P.xs("Q", level="s"), S.D.xs("Q", level="s"); R["d"] = R.D / R.P
    R.reset_index().rename(columns={"index": "r"}).to_csv(HERE / "result_Q.csv", sep=";", index=False, encoding="utf-8-sig"); res["P"].assign(name=[NAME[r] for r in res["P"].index]).to_csv(HERE / "result_P.csv", sep=";", encoding="utf-8-sig"); TY.rename_axis("r").to_csv(HERE / "typology.csv", sep=";", encoding="utf-8-sig")
    (HERE / "numbers.json").write_text(json.dumps(OUT, ensure_ascii=False, indent=1, default=float), encoding="utf-8"); print(json.dumps(OUT, ensure_ascii=False, indent=1, default=float))
