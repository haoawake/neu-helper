# -*- coding: utf-8 -*-
"""泛化实验:结论能不能走出两个作者的收件箱。

三样东西,都只用已有的数据:

1. **按人拆开看**。prompt 是对着 Zihao 的收件箱一条条调出来的(那几条规则
   都来自他的失败案例),所以 Zihao 的信对 prompt 来说是开发集,Chenxi 的才是
   留出集。LLM 是零样本的,不需要训练 —— 它在 Chenxi 信上的分数本身就是
   "留一个用户"的结果,不用重跑。前提是 prompt 冻结(见 run.prompt_version)。

2. **TF-IDF 跨用户迁移**。有监督的基线才真会"记住"一个人:发件域、课号、
   常来往的人名都是它的特征。对每个人取他时间上最后 20% 的信当测试集,
   比三种训练法:只用他自己更早的信 / 只用另一个人的信 / 两人合起来。
   自己训自己 ≫ 用别人训,差的那一截就是"记住了这个人"。

3. **遮蔽前后对比**(mask.py)。TF-IDF 在这里直接对比;LLM 的遮蔽条件要另外跑
   (`run --mask on`),成对比较落在报告第 5 节。

prompt 只能单向留出:Zihao 的信已经用来调过 prompt,没法假装没调过,所以
"在 Chenxi 上调、在 Zihao 上测"那个方向只对 TF-IDF 成立。
"""
from __future__ import annotations

from . import baseline as bl
from .store import chrono_split

MIN_PER_OWNER = 20          # 一个人少于这么多封金标就不做迁移(训练集太小,结论没意义)


def owners_of(gold: dict, by_id: dict) -> list[str]:
    return sorted({by_id[i]["owner"] for i in gold if i in by_id})


def tfidf_transfer(gold: dict, by_id: dict, target: str, transform=None) -> dict:
    """{测试的人: {"test_ids": […], "within"/"cross"/"pooled": fit_tfidf 的结果}}。

    同一个人的测试集在三种训练法之间完全一样,所以三行能直接比。
    transform 对每封信做变换(遮蔽就是传 masker.email)。
    """
    transform = transform or (lambda e: e)
    out = {}
    for o in owners_of(gold, by_id):
        mine = [by_id[i] for i in gold
                if i in by_id and by_id[i]["owner"] == o and gold[i][target] is not None]
        others = [by_id[i] for i in gold
                  if i in by_id and by_id[i]["owner"] != o and gold[i][target] is not None]
        if len(mine) < MIN_PER_OWNER or len(others) < MIN_PER_OWNER:
            continue
        rec = lambda e: {**transform(e), "gold": gold[e["id"]][target]}
        sp = chrono_split(mine)
        tr = [rec(e) for e in mine if sp[e["id"]] == "train"]
        va = [rec(e) for e in mine if sp[e["id"]] == "val"]
        te = [rec(e) for e in mine if sp[e["id"]] == "test"]
        # 别人的信:全部拿来训练,留最后 20% 挑 C(挑参数也只能用训练方的数据)
        so = chrono_split(others, ratios=(0.8, 0.2, 0.0))
        otr = [rec(e) for e in others if so[e["id"]] == "train"]
        ova = [rec(e) for e in others if so[e["id"]] == "val"]
        if not te:
            continue
        out[o] = {"test_ids": [e["id"] for e in te],
                  "within": bl.fit_tfidf(tr, va, te, target),
                  "cross": bl.fit_tfidf(otr, ova, te, target),
                  "pooled": bl.fit_tfidf(tr + otr, va + ova, te, target)}
    return out
