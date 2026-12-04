# -*- coding: utf-8 -*-
"""评测指标。只依赖 numpy —— 报告和单测都要用,不为几个公式拖进 sklearn
(单测里拿 sklearn 对过数,见 tests/test_triage_eval.py)。

- 重要程度是**有序**的 0~3,主指标是二次加权 Cohen's kappa(QWK):
  把「要紧」判成「留意」和判成「噪音」不是同一种错 [Cohen 1968]
- 3 级漏判率(FNR@3):真要紧的被判低了 —— 用户最贵的那种错,单独报
- 分类是名义变量,用 macro-F1:每个类一样重,「广告」的大样本淹不掉小类
- 置信区间一律是按邮件重抽的百分位 bootstrap [Efron & Tibshirani 1993]。
  两个条件比较时**成对**重抽(每次抽同一组邮件),差值的区间才有意义
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import numpy as np

from .store import mailai

LEVELS = 4
NAN = float("nan")


# ── 有序:重要程度

def confusion(y, p, k: int = LEVELS) -> np.ndarray:
    m = np.zeros((k, k), dtype=int)
    if len(y):
        np.add.at(m, (np.asarray(y, int), np.asarray(p, int)), 1)
    return m


def qwk(y, p, k: int = LEVELS) -> float:
    """二次加权 kappa。全落在一个格子里(没有可比的变化)时没有定义,给 NaN。"""
    if len(y) == 0:
        return NAN
    o = confusion(y, p, k).astype(float)
    w = np.subtract.outer(np.arange(k), np.arange(k)) ** 2 / (k - 1) ** 2
    e = np.outer(o.sum(1), o.sum(0)) / o.sum()
    den = (w * e).sum()
    if den == 0:
        return NAN
    return float(1.0 - (w * o).sum() / den)


def accuracy(y, p) -> float:
    y, p = np.asarray(y), np.asarray(p)
    return float((y == p).mean()) if len(y) else NAN


def recall_of(y, p, cls) -> float:
    y, p = np.asarray(y), np.asarray(p)
    m = y == cls
    return float((p[m] == cls).mean()) if m.any() else NAN


def precision_of(y, p, cls) -> float:
    y, p = np.asarray(y), np.asarray(p)
    m = p == cls
    return float((y[m] == cls).mean()) if m.any() else NAN


def fnr3(y, p) -> float:
    """真是 3 级的,被判成 3 级以下的比例。"""
    r = recall_of(y, p, 3)
    return 1.0 - r if r == r else NAN


def severe_miss(y, p) -> float:
    """真是 3 级的,被判成 0/1 的比例 —— 这种在列表里就沉底了。"""
    y, p = np.asarray(y), np.asarray(p)
    m = y == 3
    return float((p[m] <= 1).mean()) if m.any() else NAN


def false_alarm(y, p) -> float:
    """真是 0/1 级的,被判成 3 级的比例 —— 验证码被判成「要紧」就是这种。"""
    y, p = np.asarray(y), np.asarray(p)
    m = y <= 1
    return float((p[m] == 3).mean()) if m.any() else NAN


# ── 名义:分类

def _index(a, b):
    labels = sorted(set(a) | set(b))
    idx = {l: i for i, l in enumerate(labels)}
    return [idx[x] for x in a], [idx[x] for x in b], labels


def cohen_kappa(a, b) -> float:
    if len(a) == 0:
        return NAN
    ia, ib, labels = _index(list(a), list(b))
    o = confusion(ia, ib, len(labels)).astype(float)
    n = o.sum()
    po = np.trace(o) / n
    pe = (o.sum(0) * o.sum(1)).sum() / n ** 2
    return NAN if pe == 1 else float((po - pe) / (1 - pe))


def per_class(y, p) -> dict[str, dict]:
    y, p = list(y), list(p)
    out = {}
    for c in sorted(set(y) | set(p)):
        tp = sum(1 for a, b in zip(y, p) if a == c and b == c)
        fp = sum(1 for a, b in zip(y, p) if a != c and b == c)
        fn = sum(1 for a, b in zip(y, p) if a == c and b != c)
        pr = tp / (tp + fp) if tp + fp else 0.0
        rc = tp / (tp + fn) if tp + fn else 0.0
        out[c] = {"precision": pr, "recall": rc,
                  "f1": 2 * pr * rc / (pr + rc) if pr + rc else 0.0,
                  "support": tp + fn}
    return out


def macro_f1(y, p) -> float:
    """在金标和预测出现过的**所有**类上平均(和 sklearn 的默认一致)——
    模型编出一个金标里没有的类,那个类的 F1 是 0,会被算进去。"""
    if len(y) == 0:
        return NAN
    pc = per_class(y, p)
    return float(np.mean([v["f1"] for v in pc.values()]))


# ── bootstrap

def boot_ci(stat, n: int, b: int = 2000, seed: int = 0,
            alpha: float = 0.05) -> tuple[float, float]:
    """stat(idx) -> float,idx 是一组重抽的下标。返回 (下界, 上界)。

    **同一个 seed 就是同一串重抽** —— 成对比较时两个条件各算一遍、相减,
    和直接把差值当 stat 是一回事;报告里直接把差值当 stat 用。
    重抽出来没有定义的(比如这一抽里没有 3 级的信)跳过;超过一半没有定义,
    说明样本撑不起这个指标,给 NaN 而不是一个假装很窄的区间。
    """
    if n == 0:
        return NAN, NAN
    rng = np.random.default_rng(seed)
    vals = np.array([stat(rng.integers(0, n, n)) for _ in range(b)], dtype=float)
    vals = vals[~np.isnan(vals)]
    if len(vals) < b / 2:
        return NAN, NAN
    lo, hi = np.percentile(vals, [100 * alpha / 2, 100 * (1 - alpha / 2)])
    return float(lo), float(hi)


# ── 日程

def norm_tz(tz) -> str:
    return str(tz or "").strip().upper().replace(".", "").replace(" ", "")


def instant(day: str, clock: str, tz: str, home: str = "PT") -> datetime | None:
    """「日期 + 时刻 + 时区」-> UTC 的绝对时刻。没写时区的按 home 算。

    和应用里的 mailai.tz_to_local 用同一张表、同一条夏令时规则,但换算到
    UTC 而不是本机时区 —— 两个人的电脑时区不一定一样,结果得能复现。
    认不出的时区(比如有歧义的 CST)返回 None:应用里那种也不换算。
    """
    try:
        d = date.fromisoformat(str(day)[:10])
        hh, mm = int(clock[:2]), int(clock[3:5])
    except (TypeError, ValueError):
        return None
    hit = mailai._TZ.get(norm_tz(tz) or norm_tz(home))
    if not hit:
        return None
    base, dst = hit
    if dst is None:
        dst = mailai._us_dst(d) if base < 0 else False
    off = timedelta(hours=base + (1 if dst else 0))
    return datetime(d.year, d.month, d.day, hh, mm,
                    tzinfo=timezone(off)).astimezone(timezone.utc)


def norm_event(e: dict) -> dict | None:
    """模型的原始日程 / 人标的日程 -> 统一形状。日期都认不出的不算一条。"""
    d = mailai._as_day(e.get("date"))
    if d is None:
        return None
    start = mailai._as_clock(e.get("start"))
    end = mailai._as_clock(e.get("end")) if start else ""
    return {"date": d.isoformat(), "start": start, "end": end,
            "tz": norm_tz(e.get("tz")) if start else "",
            "kind": e.get("kind") if e.get("kind") in ("meet", "due", "other") else "other"}


def match_events(gold: list[dict], pred: list[dict]) -> list[tuple[dict, dict]]:
    """按日期配对。同一天有好几条的,优先配开始时刻也一样的。"""
    left = list(pred)
    pairs = []
    for g in gold:
        same = [p for p in left if p["date"] == g["date"]]
        if not same:
            continue
        p = next((x for x in same if x["start"] == g["start"]), same[0])
        left.remove(p)
        pairs.append((g, p))
    return pairs


EVENT_FIELDS = ("date", "start", "end", "tz", "kind", "instant")


def event_counts(gold: list[dict], pred: list[dict], home: str = "PT") -> dict:
    """一封信的日程:每个字段的 (TP, FP, FN)。

    字段级的口径(槽位填充那一套):
      date     配上了就是 TP —— 等于事件级的 P/R
      kind     配上了而且类型对
      start/end/tz  只数**填了**的:两边都填了且一样是 TP;模型填了但不对
               (或者那条根本没配上)是 FP;金标有、模型没给对是 FN。
               两边都没填是真阴性,不进分母
      instant  换算之后的绝对时刻对不对 —— 时区换算单独看的那一项。
               只看有开始时刻的;模型没写时区而原文是东部时间,这里就错
    """
    gold = [g for g in (norm_event(x) for x in gold or []) if g]
    pred = [p for p in (norm_event(x) for x in pred or []) if p]
    pairs = match_events(gold, pred)
    out = {}
    tp = len(pairs)
    out["date"] = (tp, len(pred) - tp, len(gold) - tp)
    tp = sum(1 for g, p in pairs if g["kind"] == p["kind"])
    out["kind"] = (tp, len(pred) - tp, len(gold) - tp)
    for f in ("start", "end", "tz"):
        tp = sum(1 for g, p in pairs if g[f] and g[f] == p[f])
        out[f] = (tp, sum(1 for p in pred if p[f]) - tp,
                  sum(1 for g in gold if g[f]) - tp)
    tp = 0
    for g, p in pairs:
        if g["start"] and p["start"]:
            a = instant(g["date"], g["start"], g["tz"], home)
            b = instant(p["date"], p["start"], p["tz"], home)
            tp += int(a is not None and a == b)
    out["instant"] = (tp, sum(1 for p in pred if p["start"]) - tp,
                      sum(1 for g in gold if g["start"]) - tp)
    out["has_event"] = (int(bool(gold) and bool(pred)), int(bool(pred) and not gold),
                        int(bool(gold) and not pred))
    return out


def prf(tp: float, fp: float, fn: float) -> tuple[float, float, float]:
    p = tp / (tp + fp) if tp + fp else NAN
    r = tp / (tp + fn) if tp + fn else NAN
    f = 2 * p * r / (p + r) if (p == p and r == r and p + r) else NAN
    return p, r, f
