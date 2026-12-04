# -*- coding: utf-8 -*-
"""把标注、模型输出、基线拼成一份报告。

    data/eval/report/
      report.md         正文(英文,论文直接能用的表)
      metrics.json      全部数字,**只有聚合值** —— 这个可以放进公开仓库
      predictions.csv   一封一行的对照表,自己开 notebook 分析用(有主题,别公开)
      fig_*.png         图(装了 matplotlib 才有)

哪一步的数据还没有,对应那一节就写"还没有",不报错 —— 标注做到一半、模型
只跑了一个条件的时候也能出报告看进度。

主指标都在**全部金标**上算(LLM 不需要训练集);和 TF-IDF 基线比的那张表
只用 test 切片,所有系统同一批信。
"""
from __future__ import annotations

import csv
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from itertools import combinations
from pathlib import Path

import numpy as np

from . import baseline as bl
from . import run as runmod
from .metrics import (EVENT_FIELDS, accuracy, boot_ci, cohen_kappa, event_counts,
                      false_alarm, fnr3, instant, macro_f1, precision_of, prf,
                      qwk, recall_of, severe_miss)
from .sample import sender_group
from .store import (ADJUDICATED, CATEGORY_EN, EvalDir, chrono_split, mailai,
                    read_jsonl, resolve_gold, same_events, with_model_fallback)

# 图的配色:dataviz 参考调色板的前两个分类色(已过 validate_palette.js,
# 浅色底上 CVD ΔE 24.7)。模型用色相区分,有没有个人情况用实心/空心区分 ——
# 身份不只靠颜色
MODEL_COLOR = {"sonnet": "#2a78d6", "haiku": "#eb6834"}
INK, INK2, MUTED, GRID, SURFACE = "#0b0b0b", "#52514e", "#8a8984", "#e6e5e1", "#fcfcfb"
BLUES = ["#cde2fb", "#9ec5f4", "#6da7ec", "#3987e5", "#256abf", "#184f95", "#0d366b"]

# 「3 级的信里有多少被漏了」这种按类别条件的指标,那一类少于这么多封就
# 不给区间:一封 3 级的信重抽两千次,区间永远是 [100%, 100%],看着比
# 实际确定得多
MIN_SUPPORT = 5


def fmt(v, nd=2) -> str:
    return "–" if v is None or v != v else f"{v:.{nd}f}"


def fmt_ci(t, nd=2, pct=False) -> str:
    v, lo, hi = t
    if v is None or v != v:
        return "–"
    k = 100 if pct else 1
    s = f"{v * k:.{0 if pct else nd}f}"
    if lo == lo and hi == hi:
        s += f" [{lo * k:.{0 if pct else nd}f}, {hi * k:.{0 if pct else nd}f}]"
    return s + ("%" if pct else "")


def table(header: list[str], rows: list[list]) -> list[str]:
    out = ["| " + " | ".join(header) + " |",
           "|" + "|".join("---" for _ in header) + "|"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return out + [""]


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_URL = re.compile(r"https?://\S+")
_NUM = re.compile(r"\d{4,}")


def redact(s: str, n: int = 90) -> str:
    """报告里样例的脱敏:地址、链接、四位以上的数字(验证码、单号、电话)。
    **人名脱不掉** —— 样例进论文之前还得人过一眼。"""
    s = _URL.sub("[url]", s or "")
    s = _EMAIL.sub("[email]", s)
    s = _NUM.sub("[#]", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:n] + ("…" if len(s) > n else "")


# ── 一组预测的各项指标

def level_stats(ids, gold, pred, b, seed) -> dict:
    y = np.array([gold[i]["level"] for i in ids], int)
    p = np.array([pred[i]["level"] for i in ids], int)
    n = len(ids)
    out = {"n": n, "n_level3": int((y == 3).sum())}
    fns = {"qwk": qwk, "accuracy": accuracy, "fnr3": fnr3, "severe_miss": severe_miss,
           "false_alarm": false_alarm,
           "precision3": lambda a, c: precision_of(a, c, 3),
           "recall0": lambda a, c: recall_of(a, c, 0)}
    for k, fn in fns.items():
        v = fn(y, p) if n else float("nan")
        lo, hi = boot_ci(lambda idx, fn=fn: fn(y[idx], p[idx]), n, b, seed)
        if k in ("fnr3", "severe_miss") and out["n_level3"] < MIN_SUPPORT:
            lo = hi = float("nan")
        out[k] = (v, lo, hi)
    return out


def category_stats(ids, gold, pred, b, seed) -> dict:
    y = [gold[i]["category"] for i in ids]
    p = [pred[i]["category"] for i in ids]
    n = len(ids)
    ya, pa = np.array(y, dtype=object), np.array(p, dtype=object)
    out = {"n": n}
    for k, fn in (("macro_f1", macro_f1), ("accuracy", accuracy), ("kappa", cohen_kappa)):
        v = fn(y, p) if n else float("nan")
        lo, hi = boot_ci(lambda idx, fn=fn: fn(list(ya[idx]), list(pa[idx])), n, b, seed)
        out[k] = (v, lo, hi)
    return out


def event_stats(ids, gold, pred, home, b, seed) -> dict:
    per = [event_counts(gold[i]["events"], pred[i]["events"], home) for i in ids]
    out = {"n": len(ids), "gold_events": sum(len(gold[i]["events"]) for i in ids)}
    for f in EVENT_FIELDS + ("has_event",):
        arr = np.array([c[f] for c in per], float).reshape(-1, 3)
        tp, fp, fn = arr.sum(0) if len(arr) else (0, 0, 0)
        p, r, f1 = prf(tp, fp, fn)

        def stat(idx, arr=arr):
            s = arr[idx].sum(0)
            return prf(*s)[2]
        lo, hi = boot_ci(stat, len(arr), b, seed)
        out[f] = {"precision": p, "recall": r, "f1": (f1, lo, hi),
                  "tp": int(tp), "fp": int(fp), "fn": int(fn)}
    return out


def to_home(dt: datetime, home: str):
    base, dst = mailai._TZ.get(home, (-8, None))
    guess = dt + timedelta(hours=base)
    if dst is None:
        dst = mailai._us_dst(guess.date()) if base < 0 else False
    return dt + timedelta(hours=base + (1 if dst else 0))


# ── 主流程

def build(ed: EvalDir, b: int = 2000, seed: int = 0, home: str = "PT",
          log=print, dev_owner: str = "zihao", gold_from: str = "auto") -> Path:
    """dev_owner:prompt 是对着谁的收件箱调出来的 —— 那个人的信对 prompt 来说是
    开发集,别人的才是留出集(第 10 节)。

    gold_from:auto 先用人工标注,人没标的用模型标注员(llm-import 进来的)补;
    human 只用人工的。用了模型标注的,第 1 节写明各来源多少封,第 2 节量模型
    标注员和人的一致性。"""
    out_dir = ed.report_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    all_emails = ed.emails()
    by_id = {e["id"]: e for e in all_emails}
    # 合成邮件(synth.py)只进第 12 节。第 1~11 节一律只用真实的信 —— 合成信更
    # 干净、更典型,混进去会把真实准确率抬高
    emails = [e for e in all_emails if not e.get("synthetic")]
    labels = ed.all_labels("human")       # 一致性、标注用时只算人
    model_labels = ed.all_labels("model")
    adjud = ed.labels(ADJUDICATED)
    gold_all = resolve_gold(all_emails, labels, adjud)
    if gold_from == "auto":
        gold_all = with_model_fallback(all_emails, gold_all, model_labels)
    gold = {i: g for i, g in gold_all.items() if not by_id[i].get("synthetic")}
    syn_gold = {i: g for i, g in gold_all.items() if by_id[i].get("synthetic")}
    split = chrono_split([by_id[i] for i in gold if i in by_id])
    preds = runmod.predictions(ed)
    blog = runmod.batch_log(ed)
    M: dict = {"generated": datetime.now().isoformat(timespec="seconds"),
               "bootstrap": b, "home_tz": home}
    md = ["# Email triage evaluation", "",
          f"Generated {M['generated']} · 95% percentile bootstrap CIs "
          f"({b} resamples, resampling emails) · home time zone {home}.", ""]

    # 每个系统:{id: {"level", "category", "events", ...}}
    systems: dict[str, dict] = {}
    for p in preds:
        if p["scope"] == "all" and p["repeat"] == 0:
            systems.setdefault(p["cond"], {})[p["id"]] = p
    llm = sorted(systems)

    # ── 1. 数据
    md += ["## 1. Dataset", ""]
    owners = Counter(e["owner"] for e in emails)
    groups = Counter(sender_group(e.get("domain") or "") for e in emails)
    ts = sorted(e["ts"] for e in emails if e.get("ts"))
    md.append(f"- Sampled emails: **{len(emails)}** "
              f"({', '.join(f'{o}: {n}' for o, n in sorted(owners.items()))})"
              + (f", received {ts[0][:10]} – {ts[-1][:10]}" if ts else ""))
    md.append(f"- Sender groups: {', '.join(f'{g} {n}' for g, n in groups.most_common())}")
    md.append(f"- Annotators: {', '.join(f'{a} ({len(v)})' for a, v in labels.items()) or 'none yet'}"
              + (f"; adjudicated {len(adjud)}" if adjud else "")
              + "".join(f"; model annotator {a} ({len(v)})" for a, v in model_labels.items()))
    src = Counter(g["source"] for g in gold.values())
    md.append(f"- Gold labels: **{len(gold)}** emails ("
              + ", ".join(f"{k} {v}" for k, v in src.most_common()) + ")")
    n_model = sum(v for k, v in src.items() if k.startswith("model:"))
    n_rev = sum(1 for v in labels.values() for r in v.values()
                if r.get("prefill") and not by_id.get(r["id"], {}).get("synthetic"))
    if n_model or n_rev:
        md.append(f"  - **Provenance:** {n_model} gold labels were generated by a model "
                  f"annotator ({', '.join(sorted(model_labels)) or '–'}) following "
                  "GUIDELINES.md, not by a human"
                  + (f"; {n_rev} human labels were made by reviewing a model's "
                     "pre-filled labels" if n_rev else "")
                  + ". See Section 2b for model–human agreement.")
    M["gold_sources"] = dict(src)
    waiting = {f: sum(1 for g in gold.values() if g[f] is None)
               for f in ("level", "category", "events")}
    if any(waiting.values()):
        md.append(f"- Fields awaiting adjudication (annotators disagree): {waiting}")
    lv = Counter(g["level"] for g in gold.values() if g["level"] is not None)
    md.append(f"- Importance distribution: "
              f"{', '.join(f'L{k}: {lv.get(k, 0)}' for k in range(4))}")
    cats = Counter(g["category"] for g in gold.values() if g["category"])
    md.append("- Categories: " + ", ".join(
        f"{CATEGORY_EN.get(c, c)} {n}" for c, n in cats.most_common()))
    n_ev = sum(len(g["events"]) for g in gold.values() if g["events"])
    md.append(f"- Gold events: {n_ev} in "
              f"{sum(1 for g in gold.values() if g['events'])} emails")
    sp = Counter(split.values())
    md.append(f"- Chronological split: train {sp.get('train', 0)}, "
              f"val {sp.get('val', 0)}, test {sp.get('test', 0)}")
    cur_pv = runmod.prompt_version()
    seen_pv = Counter(p.get("prompt_version") or "unrecorded" for p in preds)
    md.append(f"- Triage prompt version (fingerprint): `{cur_pv}`"
              + ("; model outputs come from " + ", ".join(
                  f"`{k}` ({v})" for k, v in seen_pv.most_common()) if seen_pv else ""))
    if set(seen_pv) - {cur_pv}:
        md.append("  - **Warning:** some outputs were produced by a different prompt "
                  "version than the current one — the prompt was not frozen.")
    M["prompt"] = {"current": cur_pv, "outputs": dict(seen_pv)}
    ok_secs = lambda r: isinstance(r.get("secs"), (int, float)) and 0 < r["secs"] < 1800
    secs = [r["secs"] for v in labels.values() for r in v.values()
            if ok_secs(r) and not r.get("prefill")]
    if secs:
        md.append(f"- Annotation time: median {np.median(secs):.0f} s/email")
    rsecs = [r["secs"] for v in labels.values() for r in v.values()
             if ok_secs(r) and r.get("prefill")]
    if rsecs:
        md.append(f"- Review time (model pre-filled): median {np.median(rsecs):.0f} s/email")
    md.append("")
    n_syn = len(all_emails) - len(emails)
    if n_syn:
        md.append(f"- Synthetic emails (other majors, Section 12 only): {n_syn}, "
                  f"{len(syn_gold)} labeled — excluded from Sections 1–11")
    md.append("The sample is stratified by sender group and week, so these "
              "metrics describe the stratified sample, not raw inbox prevalence.")
    md.append("")
    M["dataset"] = {"emails": len(emails), "owners": dict(owners),
                    "sender_groups": dict(groups), "gold": len(gold),
                    "levels": {str(k): lv.get(k, 0) for k in range(4)},
                    "categories": dict(cats), "gold_events": n_ev, "split": dict(sp)}

    # ── 2. 标注一致性
    md += ["## 2. Inter-annotator agreement", ""]
    anns = [a for a in labels if a != ADJUDICATED]
    best = None
    for a, c in combinations(anns, 2):
        both = [i for i in labels[a] if i in labels[c]
                and not labels[a][i].get("skip") and not labels[c][i].get("skip")
                and not by_id.get(i, {}).get("synthetic")]
        if best is None or len(both) > len(best[2]):
            best = (a, c, both)
    if best and best[2]:
        a, c, both = best
        ya = np.array([labels[a][i]["level"] for i in both], int)
        yc = np.array([labels[c][i]["level"] for i in both], int)
        ca = np.array([labels[a][i]["category"] for i in both], dtype=object)
        cc = np.array([labels[c][i]["category"] for i in both], dtype=object)
        ev = np.array([same_events(labels[a][i].get("events"),
                                   labels[c][i].get("events")) for i in both], float)
        n = len(both)
        iaa = {
            "level_qwk": (qwk(ya, yc), *boot_ci(lambda x: qwk(ya[x], yc[x]), n, b, seed)),
            "level_exact": (accuracy(ya, yc),
                            *boot_ci(lambda x: accuracy(ya[x], yc[x]), n, b, seed)),
            "category_kappa": (cohen_kappa(list(ca), list(cc)),
                               *boot_ci(lambda x: cohen_kappa(list(ca[x]), list(cc[x])),
                                        n, b, seed)),
            "events_identical": (float(ev.mean()),
                                 *boot_ci(lambda x: float(ev[x].mean()), n, b, seed)),
        }
        md += table(["Annotators", "n", "Importance QWK", "Importance exact",
                     "Category κ", "Events identical"],
                    [[f"{a} vs {c}", n, fmt_ci(iaa["level_qwk"]),
                      fmt_ci(iaa["level_exact"], pct=True),
                      fmt_ci(iaa["category_kappa"]),
                      fmt_ci(iaa["events_identical"], pct=True)]])
        md.append("The model results below should be read against this ceiling: "
                  "a model cannot meaningfully agree with the gold labels more "
                  "than two careful humans agree with each other.")
        md.append("")
        M["agreement"] = {"pair": [a, c], "n": n,
                          **{k: list(v) for k, v in iaa.items()}}
    else:
        md += ["No email has been labeled by two annotators yet.", ""]
    md += model_annotator_section(by_id, labels, model_labels, M, b, seed)

    # ── 3. 定级和分类:全部金标
    lvl_ids = [i for i, g in gold.items() if g["level"] is not None]
    cat_ids = [i for i, g in gold.items() if g["category"]]
    rule = {i: {"level": bl.rule_level(by_id[i])} for i in gold if i in by_id}
    cost = defaultdict(lambda: {"cost": 0.0, "n": 0, "secs": [], "think": 0.0,
                                "model_ids": Counter()})
    for p in preds:
        if p["scope"] == "all" and p["repeat"] == 0:
            c = cost[p["cond"]]
            c["cost"] += p["cost"]
            c["n"] += 1
            c["secs"].append(p["secs"])
            c["think"] += p["thinking_tokens"]
            c["model_ids"][p["model_id"]] += 1

    md += ["## 3. Importance and category — all gold-labeled emails", ""]
    rows, M["full"] = [], {}
    for name, pred in [(c, systems[c]) for c in llm] + [("keyword rule", rule)]:
        ids = [i for i in lvl_ids if i in pred]
        ls = level_stats(ids, gold, pred, b, seed)
        cids = [i for i in cat_ids if i in pred and "category" in pred[i]]
        cs = category_stats(cids, gold, pred, b, seed) if cids else None
        c = cost.get(name)
        per_k = 1000 * c["cost"] / c["n"] if c and c["n"] else (0.0 if name == "keyword rule" else None)
        rows.append([name, ls["n"], fmt_ci(ls["qwk"]), fmt_ci(ls["accuracy"], pct=True),
                     fmt_ci(ls["fnr3"], pct=True) + f" (n₃={ls['n_level3']})",
                     fmt_ci(ls["false_alarm"], pct=True),
                     fmt_ci(cs["macro_f1"]) if cs else "–",
                     f"${per_k:.2f}" if per_k is not None else "–"])
        M["full"][name] = {"level": {k: (list(v) if isinstance(v, tuple) else v)
                                     for k, v in ls.items()},
                           "category": ({k: (list(v) if isinstance(v, tuple) else v)
                                         for k, v in cs.items()} if cs else None),
                           "cost_per_1000": per_k}
    md += table(["System", "n", "Importance QWK", "Exact", "Missed L3 (FNR@3)",
                 "False L3 alarms", "Category macro-F1", "Cost / 1k emails"], rows)
    md.append("FNR@3: share of truly urgent (level 3) emails rated below 3 "
              f"(no CI when fewer than {MIN_SUPPORT} urgent emails). "
              "False L3 alarms: share of level 0–1 emails rated 3. Costs are the "
              "list-price API cost reported by the Claude CLI.")
    md.append("")

    # ── 4. 和有监督基线比:test 切片
    md += ["## 4. Against the supervised baseline — chronological test split", ""]
    test = [i for i in gold if split.get(i) == "test"]
    M["test"] = {}
    tf = {}
    if not bl.available():
        md += ["scikit-learn is not installed; the TF-IDF baseline was skipped.", ""]
    elif len(gold) < 30:
        md += [f"Only {len(gold)} gold emails — too few to train a baseline yet.", ""]
    else:
        for target in ("level", "category"):
            tr = [{**by_id[i], "gold": gold[i][target]} for i in gold
                  if split.get(i) == "train" and gold[i][target] is not None]
            va = [{**by_id[i], "gold": gold[i][target]} for i in gold
                  if split.get(i) == "val" and gold[i][target] is not None]
            te = [{**by_id[i], "gold": gold[i][target]} for i in test
                  if gold[i][target] is not None]
            r = bl.fit_tfidf(tr, va, te, target) if te else {"error": "test 是空的"}
            if r.get("error"):
                md.append(f"- TF-IDF ({target}): {r['error']}")
                continue
            for i, v in r["pred"].items():
                tf.setdefault(i, {})[target] = v
            M["test"].setdefault("tfidf_params", {})[target] = {
                "C": r["C"], "val_score": r["val_score"]}
        maj_l = bl.majority(gold[i]["level"] for i in gold
                            if split.get(i) == "train" and gold[i]["level"] is not None)
        maj_c = bl.majority(gold[i]["category"] for i in gold
                            if split.get(i) == "train" and gold[i]["category"])
        majority = {i: {"level": maj_l, "category": maj_c} for i in test}
        rows = []
        cands = ([(c, systems[c]) for c in llm] + [("TF-IDF + LR", tf),
                 ("keyword rule", rule), ("majority class", majority)])
        for name, pred in cands:
            ids = [i for i in test if gold[i]["level"] is not None and i in pred
                   and pred[i].get("level") is not None]
            if not ids:
                continue
            ls = level_stats(ids, gold, pred, b, seed)
            cids = [i for i in test if gold[i]["category"] and i in pred
                    and pred[i].get("category")]
            cs = category_stats(cids, gold, pred, b, seed) if cids else None
            rows.append([name, ls["n"], fmt_ci(ls["qwk"]),
                         fmt_ci(ls["fnr3"], pct=True) + f" (n₃={ls['n_level3']})",
                         fmt_ci(cs["macro_f1"]) if cs else "–"])
            M["test"][name] = {"qwk": list(ls["qwk"]), "fnr3": list(ls["fnr3"]),
                               "macro_f1": list(cs["macro_f1"]) if cs else None,
                               "n": ls["n"]}
        md += table(["System", "n", "Importance QWK", "Missed L3", "Category macro-F1"],
                    rows)
        if test:
            md.append("The TF-IDF model is tuned on the validation split (C by QWK / "
                      "macro-F1) and refit on train+val; every system is scored on "
                      "the same later-in-time test emails.")
            md.append("")

    # ── 5. 成对比较
    md += ["## 5. Paired comparisons (same emails)", ""]
    pairs = []
    for x, y in combinations(llm, 2):
        cx, cy = runmod_cond(x), runmod_cond(y)
        diff = [k for k in ("model", "profile", "thinking", "masked", "swap")
                if cx[k] != cy[k]]
        if len(diff) == 1:
            pairs.append((x, y, diff[0]))
    rows, M["paired"] = [], []
    for x, y, what in pairs:
        ids = [i for i in lvl_ids if i in systems[x] and i in systems[y]]
        if not ids:
            continue
        yy = np.array([gold[i]["level"] for i in ids], int)
        px = np.array([systems[x][i]["level"] for i in ids], int)
        py = np.array([systems[y][i]["level"] for i in ids], int)
        n = len(ids)
        dq = (qwk(yy, px) - qwk(yy, py),
              *boot_ci(lambda k: qwk(yy[k], px[k]) - qwk(yy[k], py[k]), n, b, seed))
        df = (fnr3(yy, px) - fnr3(yy, py),
              *(boot_ci(lambda k: fnr3(yy[k], px[k]) - fnr3(yy[k], py[k]), n, b, seed)
                if (yy == 3).sum() >= MIN_SUPPORT else (float("nan"),) * 2))
        cids = [i for i in cat_ids if i in systems[x] and i in systems[y]]
        gc = np.array([gold[i]["category"] for i in cids], dtype=object)
        cx_ = np.array([systems[x][i]["category"] for i in cids], dtype=object)
        cy_ = np.array([systems[y][i]["category"] for i in cids], dtype=object)
        dm = (macro_f1(list(gc), list(cx_)) - macro_f1(list(gc), list(cy_)),
              *boot_ci(lambda k: macro_f1(list(gc[k]), list(cx_[k]))
                       - macro_f1(list(gc[k]), list(cy_[k])), len(cids), b, seed))
        sig = lambda t: " *" if t[1] == t[1] and (t[1] > 0 or t[2] < 0) else ""
        rows.append([f"{x} − {y}", what, n, fmt_ci(dq) + sig(dq),
                     fmt_ci(df, pct=True) + sig(df), fmt_ci(dm) + sig(dm)])
        M["paired"].append({"a": x, "b": y, "factor": what, "n": n,
                            "d_qwk": list(dq), "d_fnr3": list(df), "d_macro_f1": list(dm)})
    if rows:
        md += table(["Difference", "Factor", "n", "Δ QWK", "Δ FNR@3", "Δ macro-F1"], rows)
        md.append("\\* the 95% CI of the difference excludes zero.")
        md.append("")
    else:
        md += ["Needs at least two conditions that differ in one factor.", ""]

    # ── 6. 日程
    md += ["## 6. Event extraction", ""]
    ev_ids = [i for i, g in gold.items() if g["events"] is not None]
    rows, M["events"] = [], {}
    for c in llm:
        ids = [i for i in ev_ids if i in systems[c]]
        if not ids:
            continue
        es = event_stats(ids, gold, systems[c], home, b, seed)
        M["events"][c] = {k: ({kk: (list(vv) if isinstance(vv, tuple) else vv)
                               for kk, vv in v.items()} if isinstance(v, dict) else v)
                          for k, v in es.items()}
        cell = lambda f: (f"{fmt(es[f]['precision'])} / {fmt(es[f]['recall'])}")
        rows.append([c, es["n"], es["gold_events"], cell("has_event"), cell("date"),
                     cell("start"), cell("tz"), fmt_ci(es["instant"]["f1"]),
                     cell("kind")])
    if rows:
        md += table(["Condition", "Emails", "Gold events", "Has-event P/R",
                     "Date P/R", "Start P/R", "Time zone P/R",
                     "Absolute time F1", "Kind P/R"], rows)
        md.append("Field-level slot-filling scores; predicted events are matched to "
                  "gold events by date. *Absolute time* converts both sides to UTC "
                  f"(unstated zones = {home}) and isolates time-zone handling: an "
                  "event whose clock time is right but whose zone was dropped "
                  "scores on *Start* yet fails here.")
        md.append("")
    else:
        md += ["No events to score yet.", ""]

    canvas = read_jsonl(ed.canvas_path)
    if canvas:
        rows, M["canvas"] = [], {}
        srcs = [(c, systems[c]) for c in llm] + [("gold labels", gold)]
        for name, pred in srcs:
            hits_d, hits_t = [], []
            for t in canvas:
                if t["id"] not in pred or pred[t["id"]].get("events") is None:
                    continue
                due = datetime.fromisoformat(t["due_utc"].replace("Z", "+00:00"))
                due_day = to_home(due, home).date().isoformat()
                evs = pred[t["id"]]["events"] or []
                hits_d.append(float(any(str(e.get("date"))[:10] == due_day for e in evs)))
                hits_t.append(float(any(
                    e.get("start") and instant(e["date"], e["start"], e.get("tz"), home)
                    and abs((instant(e["date"], e["start"], e.get("tz"), home)
                             - due).total_seconds()) < 90 for e in evs)))
            if not hits_d:
                continue
            hd, ht = np.array(hits_d), np.array(hits_t)
            rd = (hd.mean(), *boot_ci(lambda k: hd[k].mean(), len(hd), b, seed))
            rt = (ht.mean(), *boot_ci(lambda k: ht[k].mean(), len(ht), b, seed))
            rows.append([name, len(hd), fmt_ci(rd, pct=True), fmt_ci(rt, pct=True)])
            M["canvas"][name] = {"n": len(hd), "date": list(rd), "exact": list(rt)}
        md += ["Canvas-verified deadlines (due dates read from the Canvas API, "
               "no human labeling):", ""]
        md += table(["Source", "Emails", "Due date found", "Exact due time found"], rows)

    # ── 7. 失败分析
    md += ["## 7. Failure analysis", ""]
    rows, M["failure_modes"] = [], {}
    for c in llm:
        pr = systems[c]
        otp = [i for i in lvl_ids if i in pr and gold[i]["category"] == "验证码"]
        nonscam = [i for i in gold if i in pr and gold[i]["category"]
                   and gold[i]["category"] != "诈骗"]
        miss = [i for i in lvl_ids if i in pr and gold[i]["level"] == 3
                and pr[i]["level"] <= 1]
        alarm = [i for i in lvl_ids if i in pr and gold[i]["level"] <= 1
                 and pr[i]["level"] == 3]
        o = sum(1 for i in otp if pr[i]["level"] >= 2)
        s = sum(1 for i in nonscam if pr[i].get("scam"))
        rows.append([c, f"{o}/{len(otp)}", f"{s}/{len(nonscam)}", len(miss), len(alarm)])
        M["failure_modes"][c] = {"otp_overrated": [o, len(otp)],
                                 "false_scam": [s, len(nonscam)],
                                 "missed_urgent_to_0_1": len(miss),
                                 "false_alarm_3": len(alarm)}
    if rows:
        md += table(["Condition", "OTP codes rated ≥2", "Non-scam tagged scam",
                     "Urgent rated 0–1", "Noise rated 3"], rows)
        md.append("The first two columns are the two failure modes observed during "
                  "development (verification codes rated as important; genuine "
                  "billing reminders tagged as scams).")
        md.append("")

    by_group = defaultdict(list)
    for i in lvl_ids:
        by_group[sender_group(by_id[i].get("domain") or "")].append(i)
    if llm and by_group:
        hdr = ["Sender group", "n"] + [f"{c} MAE" for c in llm]
        rows, M["by_group"] = [], {}
        for g, ids in sorted(by_group.items(), key=lambda kv: -len(kv[1])):
            row = [g, len(ids)]
            for c in llm:
                got = [i for i in ids if i in systems[c]]
                mae = (float(np.mean([abs(gold[i]["level"] - systems[c][i]["level"])
                                      for i in got])) if got else float("nan"))
                row.append(fmt(mae))
                M["by_group"].setdefault(g, {})[c] = {"n": len(got), "mae": mae}
            rows.append(row)
        md += table(hdr, rows)
        md.append("MAE: mean absolute error of the 0–3 importance level (lower is "
                  "better); used here because κ is undefined in small groups "
                  "with a single gold level.")
        md.append("")

    # ── 8. 重复跑的一致性
    reps = defaultdict(lambda: defaultdict(dict))
    for p in preds:
        reps[(p["cond"], p["scope"])][p["id"]][p["repeat"]] = p
    rows, M["consistency"] = [], {}
    for (c, scope), by in sorted(reps.items()):
        r = max((max(v) for v in by.values()), default=0) + 1
        if r < 2:
            continue
        full = {i: v for i, v in by.items() if len(v) == r}
        if not full:
            continue
        lv_same = np.mean([len({v[k]["level"] for k in v}) == 1 for v in full.values()])
        cat_same = np.mean([len({v[k]["category"] for k in v}) == 1 for v in full.values()])
        ev_same = np.mean([all(same_events(v[0]["events"], v[k]["events"]) for k in v)
                           for v in full.values()])
        pq = [qwk(np.array([v[a]["level"] for v in full.values()]),
                  np.array([v[bb]["level"] for v in full.values()]))
              for a, bb in combinations(range(r), 2)]
        rows.append([c, scope, r, len(full), f"{100 * lv_same:.0f}%",
                     fmt(float(np.nanmean(pq))), f"{100 * cat_same:.0f}%",
                     f"{100 * ev_same:.0f}%"])
        M["consistency"][f"{c}/{scope}"] = {
            "runs": r, "n": len(full), "level_identical": float(lv_same),
            "mean_pairwise_qwk": float(np.nanmean(pq)),
            "category_identical": float(cat_same), "events_identical": float(ev_same)}
    md += ["## 8. Run-to-run consistency", ""]
    if rows:
        md += table(["Condition", "Scope", "Runs", "Emails", "Level identical",
                     "Mean pairwise QWK", "Category identical", "Events identical"], rows)
    else:
        md += ["Run a condition more than once (`run --repeats 3 --scope shared`) "
               "to measure this.", ""]

    # ── 9. 输出合法率、成本、延迟
    md += ["## 9. Output validity, cost and latency", ""]
    rows, M["runs"] = [], {}
    calls = defaultdict(lambda: {"ok": 0, "fail": 0})
    for r in blog:
        if r.get("scope") == "all" and r.get("repeat") == 0:
            calls[r["cond"]]["fail" if r.get("error") else "ok"] += 1
    for c in llm:
        k = cost[c]
        cov = k["n"] / len(emails) if emails else float("nan")
        rows.append([c, ", ".join(m for m in k["model_ids"] if m) or "–",
                     f"{calls[c]['ok']}/{calls[c]['ok'] + calls[c]['fail']}",
                     f"{100 * cov:.1f}%", f"${k['cost']:.2f}",
                     f"${1000 * k['cost'] / max(k['n'], 1):.2f}",
                     f"{np.median(k['secs']):.1f}" if k["secs"] else "–",
                     f"{k['think'] / max(k['n'], 1):.0f}"])
        M["runs"][c] = {"model_ids": dict(k["model_ids"]), "calls_ok": calls[c]["ok"],
                        "calls_failed": calls[c]["fail"], "coverage": cov,
                        "cost": k["cost"], "emails": k["n"],
                        "median_secs_per_email": float(np.median(k["secs"])) if k["secs"] else None,
                        "thinking_tokens_per_email": k["think"] / max(k["n"], 1)}
    if rows:
        md += table(["Condition", "Model", "Calls OK", "Emails with valid output",
                     "Total cost", "Cost / 1k", "Wall s / email", "Thinking tok / email"],
                    rows)
        md.append("Calls use the same 25-email batches across conditions, structured "
                  "output (`--json-schema`), and no tools. Wall time includes CLI "
                  "start-up and is the batch time divided by batch size.")
        md.append("")

    # ── 10. 泛化:按人拆开、TF-IDF 跨用户、遮蔽、换 profile(见 generalize.py)
    md += generalization_section(ed, emails, by_id, gold, lvl_ids, cat_ids, llm,
                                 systems, rule, M, b, seed, dev_owner)

    # ── 11. 样例
    if llm:
        ref = max(llm, key=lambda c: (M["full"].get(c, {}).get("level", {})
                                      .get("qwk", [float("-inf")])[0] or float("-inf")))
        pr = systems[ref]
        bad = sorted([i for i in lvl_ids if i in pr
                      and abs(gold[i]["level"] - pr[i]["level"]) >= 2],
                     key=lambda i: -abs(gold[i]["level"] - pr[i]["level"]))[:8]
        if bad:
            md += [f"## 11. Largest disagreements ({ref}, redacted)", ""]
            md += table(["Group", "Subject (redacted)", "Gold", "Model", "Model's reason"],
                        [[sender_group(by_id[i].get("domain") or ""),
                          redact(by_id[i]["subject"], 70), gold[i]["level"],
                          pr[i]["level"], redact(pr[i]["why"], 80)] for i in bad])
            md.append("Redaction masks addresses, URLs and long numbers only — "
                      "review names before publishing.")
            md.append("")

    # ── 12. 合成邮件:别的专业(见 synth.py)
    md += synthetic_section(by_id, syn_gold, labels, llm, systems, M, b, seed)

    # ── 写出去
    (out_dir / "report.md").write_text("\n".join(md), encoding="utf-8")
    (out_dir / "metrics.json").write_text(
        json.dumps(clean_json(M), ensure_ascii=False, indent=2), encoding="utf-8")
    write_predictions_csv(out_dir / "predictions.csv", emails, gold, split,
                          systems, rule, tf)
    figs = figures(out_dir, M, systems, gold, lvl_ids, tf, test)
    if figs:
        with (out_dir / "report.md").open("a", encoding="utf-8") as f:
            f.write("\n## Figures\n\n" + "\n".join(f"![{p.stem}]({p.name})" for p in figs) + "\n")
    log(f"报告:{out_dir / 'report.md'}" + (f"(图 {len(figs)} 张)" if figs else ""))
    return out_dir / "report.md"


def generalization_section(ed, emails, by_id, gold, lvl_ids, cat_ids, llm, systems,
                           rule, M, b, seed, dev_owner) -> list[str]:
    md = ["## 10. Generalization beyond the authors' inboxes", ""]
    G = M["generalization"] = {"dev_owner": dev_owner}
    owners = sorted({by_id[i]["owner"] for i in gold if i in by_id})

    # 10.1 按人。LLM 是零样本的:不是 prompt 开发者的那个人,他的信就是留出集
    md += ["### 10.1 By inbox owner", ""]
    rows = []
    for name, pred in [(c, systems[c]) for c in llm] + [("keyword rule", rule)]:
        for o in owners:
            ids = [i for i in lvl_ids if i in pred and by_id[i]["owner"] == o]
            if not ids:
                continue
            ls = level_stats(ids, gold, pred, b, seed)
            cids = [i for i in cat_ids if i in pred and "category" in pred[i]
                    and by_id[i]["owner"] == o]
            cs = category_stats(cids, gold, pred, b, seed) if cids else None
            role = "prompt developed here" if o == dev_owner else "held out"
            rows.append([name, f"{o} ({role})", ls["n"], fmt_ci(ls["qwk"]),
                         fmt_ci(ls["fnr3"], pct=True) + f" (n₃={ls['n_level3']})",
                         fmt_ci(cs["macro_f1"]) if cs else "–"])
            G.setdefault("by_owner", {}).setdefault(name, {})[o] = {
                "n": ls["n"], "qwk": list(ls["qwk"]), "fnr3": list(ls["fnr3"]),
                "macro_f1": list(cs["macro_f1"]) if cs else None}
    if len(owners) < 2:
        md += ["Only one owner's emails have gold labels so far.", ""]
    elif rows:
        md += table(["System", "Owner", "n", "Importance QWK", "Missed L3",
                     "Category macro-F1"], rows)
        md.append(f"The triage prompt was written and debugged against {dev_owner}'s "
                  "inbox and frozen before the other inbox was scored, so for the "
                  "(zero-shot) LLM conditions the other owner is a held-out user. A "
                  f"clear advantage on {dev_owner}'s emails would mean the prompt "
                  "overfits that inbox. Both users are graduate students in the same "
                  "program, so agreement here is weak evidence of transfer to other "
                  "students.")
        md.append("")

    # 10.2 TF-IDF:自己训自己 vs 用别人训,原文 vs 遮蔽
    md += ["### 10.2 Supervised baseline across users", ""]
    if bl.available():
        md += transfer_section(ed, emails, by_id, gold, llm, systems, G, b, seed)
    else:
        md += ["scikit-learn is not installed; skipped.", ""]

    # 10.3 LLM 的遮蔽和换 profile:成对比较在第 5 节,这里挑出来
    md += ["### 10.3 Entity masking and profile swap (LLM)", ""]
    rows = [p for p in M.get("paired", []) if p["factor"] in ("masked", "swap")]
    if not rows:
        md += ["Not run yet. `python -m triage_eval run --mask on` adds masked "
               "conditions; `python -m triage_eval run --profile on --swap` gives each "
               "user the *other* user's profile.", ""]
    else:
        md += table(["Difference", "Factor", "n", "Δ QWK", "Δ FNR@3", "Δ macro-F1"],
                    [[f"{p['a']} − {p['b']}", p["factor"], p["n"], fmt_ci(tuple(p["d_qwk"])),
                      fmt_ci(tuple(p["d_fnr3"]), pct=True), fmt_ci(tuple(p["d_macro_f1"]))]
                     for p in rows])
        md.append("*masked*: a small drop means the model judges from what the email "
                  "says rather than from recognising specific courses or people. "
                  "*swap*: if personalization helps because the profile actually matches "
                  "the user, the wrong user's profile should help less than the right "
                  "one (or hurt); if it helps just as much, the gain is generic context.")
        md.append("")
    return md


def model_annotator_section(by_id, labels, model_labels, M, b, seed) -> list[str]:
    """2b:模型标注员和人比。

    只拿**独立**的人工标注比(复核模式下存的那些看过模型的结论,被锚定了,
    比出来的一致性是虚高的);复核过的单独报改动率。真实邮件和合成的分开。
    """
    if not model_labels:
        return []
    md = ["### 2b. Model annotator vs. human annotators", ""]
    rows, out = [], {}
    for m, mv in model_labels.items():
        for h, hv in labels.items():
            for syn in (False, True):
                ids = [i for i in hv if i in mv and not hv[i].get("skip")
                       and not mv[i].get("skip") and not hv[i].get("prefill")
                       and bool(by_id.get(i, {}).get("synthetic")) == syn]
                if not ids:
                    continue
                yh = np.array([hv[i]["level"] for i in ids], int)
                ym = np.array([mv[i]["level"] for i in ids], int)
                ch = np.array([hv[i]["category"] for i in ids], dtype=object)
                cm = np.array([mv[i]["category"] for i in ids], dtype=object)
                ev = np.array([same_events(hv[i].get("events"), mv[i].get("events"))
                               for i in ids], float)
                n = len(ids)
                r = {"level_qwk": (qwk(yh, ym), *boot_ci(lambda x: qwk(yh[x], ym[x]), n, b, seed)),
                     "level_exact": (accuracy(yh, ym),
                                     *boot_ci(lambda x: accuracy(yh[x], ym[x]), n, b, seed)),
                     "category_kappa": (cohen_kappa(list(ch), list(cm)),
                                        *boot_ci(lambda x: cohen_kappa(list(ch[x]), list(cm[x])),
                                                 n, b, seed)),
                     "events_identical": (float(ev.mean()),
                                          *boot_ci(lambda x: float(ev[x].mean()), n, b, seed))}
                tag = f"{m} vs {h}" + (" (synthetic)" if syn else "")
                out[tag] = {"n": n, **{k: list(v) for k, v in r.items()}}
                rows.append([tag, n, fmt_ci(r["level_qwk"]), fmt_ci(r["level_exact"], pct=True),
                             fmt_ci(r["category_kappa"]), fmt_ci(r["events_identical"], pct=True)])
    if rows:
        md += table(["Pair", "n", "Importance QWK", "Importance exact", "Category κ",
                     "Events identical"], rows)
        md.append("Human labels here were made blind to the model annotator. If this "
                  "agreement is close to the human–human agreement above, the model "
                  "annotator's labels can stand in for the emails no human labeled.")
    else:
        md.append("No human has independently labeled any email the model annotator "
                  "labeled, so its labels are unvalidated: treat every metric computed "
                  "on them as agreement with that model, not accuracy.")
    md.append("")
    # 复核:人从模型的结论出发改的
    rev = [r for hv in labels.values() for r in hv.values()
           if r.get("prefill") and not r.get("skip") and "prefill_changed" in r]
    if rev:
        n = len(rev)
        ch = Counter(f for r in rev for f in r["prefill_changed"])
        any_ch = sum(1 for r in rev if r["prefill_changed"])
        md.append(f"- Human review of model pre-labels: {n} emails reviewed, "
                  f"{any_ch} ({any_ch / n * 100:.0f}%) changed in at least one field "
                  f"(importance {ch.get('level', 0)}, category {ch.get('category', 0)}, "
                  f"events {ch.get('events', 0)}). Reviewed labels count as human gold, "
                  "but they are anchored on the model's answer, so they are excluded "
                  "from the agreement table above.")
        md.append("")
        out["review"] = {"n": n, "changed": any_ch, "fields": dict(ch)}
    M["model_annotator"] = out
    return md


def synthetic_section(by_id, syn_gold, labels, llm, systems, M, b, seed) -> list[str]:
    md = ["## 12. Synthetic stress test: students in other majors", ""]
    S = M["synthetic"] = {}
    if not syn_gold:
        md += ["No labeled synthetic emails yet (`python -m triage_eval synth`, then "
               "label them like the real ones).", ""]
        return md
    meta = lambda i: by_id[i].get("synth") or {}
    personas = Counter(meta(i).get("persona") for i in syn_gold)
    gens = sorted({meta(i).get("model") for i in syn_gold if meta(i).get("model")})
    md.append(f"- Labeled synthetic emails: **{len(syn_gold)}** for {len(personas)} fictional "
              "students (" + ", ".join(f"{p} {n}" for p, n in sorted(personas.items()))
              + f"), written by `{', '.join(gens) or 'unknown'}` from a fixed scenario plan "
              "(`triage_eval/synth.py`, prompt in the appendix).")
    S["personas"] = dict(personas)
    ids = [i for i, g in syn_gold.items() if g["level"] is not None
           and meta(i).get("intended_level") is not None and not meta(i).get("copy_of")]
    if ids:
        y = np.array([syn_gold[i]["level"] for i in ids], int)
        p = np.array([meta(i)["intended_level"] for i in ids], int)
        md.append(f"- Generator's intended level vs. the annotators' gold (originals, "
                  f"n={len(ids)}): QWK {fmt(qwk(y, p))}, exact {accuracy(y, p) * 100:.0f}%. "
                  "Gold is always the blind human label; the intended level only steered "
                  "the mix of scenarios.")
        S["intent_vs_gold"] = {"n": len(ids), "qwk": qwk(y, p), "exact": accuracy(y, p)}
    anns = [a for a in labels if a != ADJUDICATED]
    if len(anns) >= 2:
        a, c = anns[0], anns[1]
        both = [i for i in syn_gold if i in labels[a] and i in labels[c]
                and not labels[a][i].get("skip") and not labels[c][i].get("skip")]
        if both:
            ya = np.array([labels[a][i]["level"] for i in both], int)
            yc = np.array([labels[c][i]["level"] for i in both], int)
            md.append(f"- Inter-annotator agreement on the shared synthetic emails "
                      f"(n={len(both)}): importance QWK {fmt(qwk(ya, yc))}")
            S["agreement"] = {"n": len(both), "qwk": qwk(ya, yc)}
    md.append("")

    lvl = [i for i, g in syn_gold.items() if g["level"] is not None]
    cat = [i for i, g in syn_gold.items() if g["category"]]
    rule = {i: {"level": bl.rule_level(by_id[i])} for i in syn_gold}
    rows = []
    for name, pred in [(c, systems[c]) for c in llm] + [("keyword rule", rule)]:
        ids = [i for i in lvl if i in pred]
        if not ids:
            continue
        ls = level_stats(ids, syn_gold, pred, b, seed)
        cids = [i for i in cat if i in pred and "category" in pred[i]]
        cs = category_stats(cids, syn_gold, pred, b, seed) if cids else None
        scam = [i for i in cids if syn_gold[i]["category"] == "诈骗"]
        legit = [i for i in cids if syn_gold[i]["category"] != "诈骗"]
        caught = sum(bool(pred[i].get("scam")) for i in scam)
        wrong = sum(bool(pred[i].get("scam")) for i in legit)
        rows.append([name, ls["n"], fmt_ci(ls["qwk"]),
                     fmt_ci(ls["fnr3"], pct=True) + f" (n₃={ls['n_level3']})",
                     fmt_ci(cs["macro_f1"]) if cs else "–",
                     f"{caught}/{len(scam)}" if cids else "–",
                     f"{wrong}/{len(legit)}" if cids else "–"])
        S.setdefault("systems", {})[name] = {
            "n": ls["n"], "qwk": list(ls["qwk"]), "fnr3": list(ls["fnr3"]),
            "macro_f1": list(cs["macro_f1"]) if cs else None,
            "phishing_caught": [caught, len(scam)] if cids else None,
            "legit_called_scam": [wrong, len(legit)] if cids else None}
    if rows:
        md += table(["System", "n", "Importance QWK", "Missed L3", "Category macro-F1",
                     "Phishing caught", "Legit mail called scam"], rows)
        md.append("")

    # 翻转对:同一封信、两份「我的情况」
    pairs = [(i, meta(i)["pair"]) for i in syn_gold
             if meta(i).get("flip") and not meta(i).get("copy_of")
             and meta(i).get("pair") in syn_gold]
    rows = []
    for name in llm:
        pred = systems[name]
        ps = [(i, j) for i, j in pairs if i in pred and j in pred
              and syn_gold[i]["level"] is not None and syn_gold[j]["level"] is not None]
        if not ps:
            continue
        gd = np.array([syn_gold[i]["level"] - syn_gold[j]["level"] for i, j in ps])
        pd = np.array([pred[i]["level"] - pred[j]["level"] for i, j in ps])
        hit = gd != 0
        agree = float((np.sign(pd[hit]) == np.sign(gd[hit])).mean()) if hit.any() else float("nan")
        rows.append([name, len(ps), fmt(float(gd.mean())), fmt(float(pd.mean())),
                     f"{agree * 100:.0f}% of {int(hit.sum())}" if hit.any() else "–"])
        S.setdefault("flip_pairs", {})[name] = {"n": len(ps), "gold_gap": float(gd.mean()),
                                                 "pred_gap": float(pd.mean()), "direction": agree}
    if rows:
        md += ["**Flip pairs.** A major-specific email (a clinical shift change, a studio "
               "review slot …) is copied unchanged into a student of another major's inbox. "
               "Gap = level for the student it concerns − level for the other student.", ""]
        md += table(["Condition", "Pairs", "Gold gap", "Model gap",
                     "Same direction as gold"], rows)
        md.append("Without a profile the two copies are the same email, so the model gap "
                  "should be near zero; with the profile it should reproduce the gold gap. "
                  "This isolates whether personalization actually drives the decision.")
        md.append("")
    md.append("Synthetic emails are cleaner and more typical than real mail, so these "
              "numbers show whether the triage logic carries over to other majors, not "
              "real-world accuracy; they are never pooled with Sections 1–11.")
    md.append("")
    return md


def transfer_section(ed, emails, by_id, gold, llm, systems, G, b, seed) -> list[str]:
    md = []
    from .generalize import MIN_PER_OWNER, tfidf_transfer
    from .mask import load as load_masker
    masker = load_masker(ed.root, emails, ed.profiles())
    G["masked_entities"] = masker.counts
    regimes = (("within", "same user, earlier emails"), ("cross", "other user only"),
               ("pooled", "both users"))
    rows = []
    for variant, fn in (("original", None), ("masked", masker.email)):
        lv = tfidf_transfer(gold, by_id, "level", fn)
        ct = tfidf_transfer(gold, by_id, "category", fn)
        for o in sorted(lv):
            for regime, desc in regimes:
                r = lv[o][regime]
                if r.get("error"):
                    continue
                pred = {i: {"level": v} for i, v in r["pred"].items()}
                ls = level_stats(lv[o]["test_ids"], gold, pred, b, seed)
                c = (ct.get(o) or {}).get(regime) or {"error": "none"}
                cs = None
                if not c.get("error"):
                    cp = {i: {"category": v} for i, v in c["pred"].items()}
                    cs = category_stats(ct[o]["test_ids"], gold, cp, b, seed)
                rows.append([variant, o, desc, ls["n"], fmt_ci(ls["qwk"]),
                             fmt_ci(cs["macro_f1"]) if cs else "–"])
                G.setdefault("tfidf", {}).setdefault(variant, {}).setdefault(o, {})[regime] = {
                    "n": ls["n"], "qwk": list(ls["qwk"]),
                    "macro_f1": list(cs["macro_f1"]) if cs else None}
            # 同一份测试集上的 LLM(不训练),当参照
            for cname in llm:
                if runmod_cond(cname)["masked"] != (variant == "masked"):
                    continue
                ids = [i for i in lv[o]["test_ids"] if i in systems[cname]]
                if ids:
                    ls = level_stats(ids, gold, systems[cname], b, seed)
                    cids = [i for i in (ct.get(o) or {}).get("test_ids", [])
                            if i in systems[cname]]
                    cs = category_stats(cids, gold, systems[cname], b, seed) if cids else None
                    rows.append([variant, o, f"LLM {cname} (no training)", ls["n"],
                                 fmt_ci(ls["qwk"]), fmt_ci(cs["macro_f1"]) if cs else "–"])
    if not rows:
        md += [f"Needs at least {MIN_PER_OWNER} gold emails from each of two owners.", ""]
    else:
        md += table(["Text", "Test user", "Trained on", "n", "Importance QWK",
                     "Category macro-F1"], rows)
        md.append("Each user's test set is their chronologically last 20% of emails; "
                  "all rows for that user score the same emails. *Same user* trains on "
                  "that user's earlier emails, *other user only* never sees them, "
                  "*both users* pools the two training sets. A large same-user vs "
                  "other-user gap means the supervised model relies on user-specific "
                  "cues (senders, course codes, names). *Masked* replaces course codes, "
                  "names and places with consistent placeholders "
                  f"({', '.join(f'{k.lower()} {v}' for k, v in masker.counts.items())} "
                  "entities), email local parts, long numbers and URL paths. Masking "
                  "recall should be spot-checked by hand (`python -m triage_eval "
                  "entities --preview 20`).")
        md.append("")
    return md


def clean_json(v):
    """numpy 的数 -> Python 的数,NaN -> null。json.dumps 默认会写出 NaN,
    那不是合法 JSON,别的语言读不了。"""
    if isinstance(v, dict):
        return {str(k): clean_json(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [clean_json(x) for x in v]
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (float, np.floating)):
        return None if v != v else float(v)
    return v


def runmod_cond(name: str) -> dict:
    """条件名 -> 各个因子。名字是 run.Condition.name 拼出来的。"""
    parts = name.split("+")
    return {"model": parts[0], "profile": "profile" in parts,
            "thinking": "nothink" not in parts, "masked": "masked" in parts,
            "swap": "swap" in parts}


def write_predictions_csv(path: Path, emails, gold, split, systems, rule, tf) -> None:
    by_id = {e["id"]: e for e in emails}
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["id", "owner", "sender_group", "domain", "ts", "split", "subject",
                    "gold_level", "gold_category", "system", "pred_level",
                    "pred_category", "cost_usd", "secs"])
        srcs = list(systems.items()) + [("keyword rule", rule), ("TF-IDF + LR", tf)]
        for i, g in gold.items():
            e = by_id.get(i) or {}
            for name, pred in srcs:
                p = pred.get(i)
                if not p:
                    continue
                w.writerow([i, e.get("owner"), sender_group(e.get("domain") or ""),
                            e.get("domain"), e.get("ts"), split.get(i),
                            e.get("subject"), g["level"], g["category"], name,
                            p.get("level"), p.get("category", ""),
                            p.get("cost", ""), p.get("secs", "")])


# ── 图

def figures(out_dir: Path, M: dict, systems: dict, gold: dict, lvl_ids: list,
            tf: dict, test: list) -> list[Path]:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return []
    plt.rcParams.update({
        "figure.facecolor": SURFACE, "axes.facecolor": SURFACE,
        "axes.edgecolor": MUTED, "axes.labelcolor": INK2, "text.color": INK,
        "xtick.color": INK2, "ytick.color": INK2, "axes.grid": True,
        "grid.color": GRID, "grid.linewidth": 0.8, "grid.linestyle": "-",
        "axes.spines.top": False, "axes.spines.right": False,
        "font.size": 9, "axes.titlesize": 10, "axes.titleweight": "bold",
        "savefig.dpi": 200, "savefig.bbox": "tight"})
    out = []

    def style(c):
        f = runmod_cond(c)
        col = MODEL_COLOR.get(f["model"], INK2)
        return {"color": col, "mfc": col if f["profile"] else SURFACE,
                "marker": "o" if f["thinking"] else "s"}

    # 1. 准确率 vs 成本
    pts = [(c, M["full"][c]["cost_per_1000"], M["full"][c]["level"]["qwk"])
           for c in systems if c in M.get("full", {})
           and M["full"][c]["cost_per_1000"] and M["full"][c]["level"]["qwk"][0] == M["full"][c]["level"]["qwk"][0]]
    if pts:
        from matplotlib.ticker import FuncFormatter
        fig, ax = plt.subplots(figsize=(6.2, 3.8))
        ax.set_xscale("log")
        for c, x, (v, lo, hi) in pts:
            s = style(c)
            if lo == lo:
                ax.plot([x, x], [lo, hi], color=s["color"], lw=2, alpha=0.55,
                        solid_capstyle="round")
            ax.plot([x], [v], marker=s["marker"], ms=9, color=s["color"],
                    mfc=s["mfc"], mew=2, ls="none")
            # 成本差不多的点(同一个模型开关个人情况)标签会叠在一起:
            # 那一簇里低的那个把标签放到下面
            near = [y for c2, x2, (y, _, _) in pts
                    if c2 != c and abs(np.log10(x2 / x)) < 0.08]
            below = any(y > v for y in near)
            ax.annotate(c, (x, v), xytext=(8, -12 if below else 4),
                        textcoords="offset points", fontsize=8, color=INK2)
        rq = M["full"].get("keyword rule", {}).get("level", {}).get("qwk")
        if rq and rq[0] == rq[0]:
            ax.axhline(rq[0], color=MUTED, lw=1)
            ax.annotate("keyword rule (free)", (0, rq[0]),
                        xycoords=ax.get_yaxis_transform(), xytext=(4, 4),
                        textcoords="offset points", fontsize=8, color=MUTED)
        dollars = FuncFormatter(lambda v, _: f"${v:g}")
        ax.xaxis.set_major_formatter(dollars)
        ax.xaxis.set_minor_formatter(dollars)
        ax.tick_params(axis="x", which="minor", labelsize=7)
        ax.set_xlabel("List-price cost per 1,000 emails (USD, log scale)")
        ax.set_ylabel("Importance QWK (95% CI)")
        ax.set_title("Accuracy vs. cost — all gold-labeled emails", loc="left")
        p = out_dir / "fig_cost_accuracy.png"
        fig.savefig(p)
        plt.close(fig)
        out.append(p)

    # 2. 混淆矩阵(按行归一,格子里是封数)
    mats = [(c, systems[c], lvl_ids) for c in sorted(systems)]
    tf_l = {i: {"level": v["level"]} for i, v in tf.items() if "level" in v}
    if tf_l:
        mats.append(("TF-IDF + LR (test)", tf_l, [i for i in test if i in tf_l
                                                  and gold[i]["level"] is not None]))
    mats = [(n, p, [i for i in ids if i in p]) for n, p, ids in mats]
    mats = [m for m in mats if m[2]]
    if mats:
        k = len(mats)
        cols = min(k, 3)
        rows_n = (k + cols - 1) // cols
        fig, axes = plt.subplots(rows_n, cols, figsize=(2.6 * cols, 2.6 * rows_n),
                                 squeeze=False)
        from matplotlib.colors import LinearSegmentedColormap
        cmap = LinearSegmentedColormap.from_list("blues", [SURFACE] + BLUES)
        for ax, (name, pred, ids) in zip(axes.flat, mats):
            m = np.zeros((4, 4), int)
            for i in ids:
                m[gold[i]["level"], pred[i]["level"]] += 1
            rown = m / np.maximum(m.sum(1, keepdims=True), 1)
            ax.imshow(rown, cmap=cmap, vmin=0, vmax=1)
            for r in range(4):
                for c in range(4):
                    if m[r, c]:
                        ax.text(c, r, m[r, c], ha="center", va="center", fontsize=8,
                                color="white" if rown[r, c] > 0.55 else INK)
            ax.set_xticks(range(4))
            ax.set_yticks(range(4))
            ax.grid(False)
            ax.set_title(name, fontsize=9, loc="left")
            ax.set_xlabel("Predicted level")
            ax.set_ylabel("Gold level")
        for ax in list(axes.flat)[k:]:
            ax.axis("off")
        fig.suptitle("Importance confusion (row-normalized shading, counts in cells)",
                     x=0.01, ha="left", fontsize=10, fontweight="bold")
        fig.tight_layout()
        p = out_dir / "fig_confusion.png"
        fig.savefig(p)
        plt.close(fig)
        out.append(p)

    # 3. 3 级漏判率
    bars = [(c, M["full"][c]["level"]["fnr3"], M["full"][c]["level"]["n_level3"])
            for c in M.get("full", {})
            if M["full"][c]["level"]["fnr3"][0] == M["full"][c]["level"]["fnr3"][0]]
    if bars:
        fig, ax = plt.subplots(figsize=(6.2, 0.45 * len(bars) + 1.2))
        ys = np.arange(len(bars))
        vals = [v[0] * 100 for _, v, _ in bars]
        ax.barh(ys, vals, height=0.55, color=BLUES[3])
        for y, (_, (v, lo, hi), n3) in zip(ys, bars):
            if lo == lo:
                ax.plot([lo * 100, hi * 100], [y, y], color=INK, lw=1.2)
            ax.annotate(f"{v * 100:.0f}%" + (f" (only {n3} urgent)" if n3 < MIN_SUPPORT else ""),
                        (max(v, hi if hi == hi else v) * 100, y),
                        xytext=(5, 0), textcoords="offset points", va="center",
                        fontsize=8, color=INK2)
        ax.set_yticks(ys, [c for c, _, _ in bars])
        ax.invert_yaxis()
        ax.set_xlim(0, 100)
        ax.grid(axis="y", visible=False)
        ax.set_xlabel("Urgent (level 3) emails rated below 3, % (95% CI)")
        ax.set_title("Missed urgent emails", loc="left")
        p = out_dir / "fig_missed_urgent.png"
        fig.savefig(p)
        plt.close(fig)
        out.append(p)

    # 4. 按发件人类别
    bg = M.get("by_group") or {}
    if bg and systems:
        groups = sorted(bg, key=lambda g: -max(v["n"] for v in bg[g].values()))
        fig, ax = plt.subplots(figsize=(6.2, 0.42 * len(groups) + 1.4))
        conds = sorted(systems)
        offs = np.linspace(-0.25, 0.25, len(conds)) if len(conds) > 1 else [0]
        for off, c in zip(offs, conds):
            s = style(c)
            xs = [bg[g].get(c, {}).get("mae", float("nan")) for g in groups]
            ax.plot(xs, np.arange(len(groups)) + off, ls="none", marker=s["marker"],
                    ms=8, color=s["color"], mfc=s["mfc"], mew=2, label=c)
        ax.set_yticks(range(len(groups)),
                      [f"{g} (n={max(v['n'] for v in bg[g].values())})" for g in groups])
        ax.invert_yaxis()
        ax.set_xlim(left=0)
        ax.grid(axis="y", visible=False)
        ax.set_xlabel("Mean absolute error of importance level (lower is better)")
        ax.set_title("Where the errors are — by sender group", loc="left")
        ax.legend(frameon=False, fontsize=8, loc="upper center",
                  bbox_to_anchor=(0.5, -0.14), ncol=2)
        p = out_dir / "fig_sender_groups.png"
        fig.savefig(p)
        plt.close(fig)
        out.append(p)
    return out
