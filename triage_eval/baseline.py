# -*- coding: utf-8 -*-
"""不用大模型的对照组。

- **tfidf-lr**:TF-IDF + 逻辑回归,有监督,按时间切的 train/val/test 训练。
  文本是主题 + 正文摘要,中英混排,所以用字符 n-gram(中文不用分词)
  再并上词级 n-gram;发件域按层级拆成几个 token(mail.linkedin.com ->
  linkedin.com、mail.linkedin.com),链接数取 log。类别不平衡用
  class_weight="balanced"。C 在验证集上挑,挑完拿 train+val 重训,只在
  test 上报数
- **rule**:应用里本来就有的关键词粗判(mailflags.classify,AI 没过目时
  的兜底)—— 零成本,只出级别不出类别
- **majority**:训练集里最多的那一类。kappa 一定是 0,它是用来看
  accuracy 的水分有多大的

sklearn 只在这个文件里用,而且是用到才 import —— 应用本身不依赖它。
"""
from __future__ import annotations

import math

from .metrics import macro_f1, qwk

GRID_C = (0.1, 0.3, 1.0, 3.0, 10.0)


def _text(e: dict) -> str:
    return f"{e.get('subject') or ''}\n{(e.get('snippet') or '')[:700]}"


def _domain_tokens(e: dict) -> str:
    parts = (e.get("domain") or "").split(".")
    toks = [".".join(parts[i:]) for i in range(len(parts) - 1)]
    return " ".join(toks) or "nodomain"


def make_model(c: float, n_train: int):
    from scipy.sparse import csr_matrix
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import FeatureUnion, Pipeline
    from sklearn.preprocessing import FunctionTransformer

    # 训练集很小的时候(先拿几十封跑通流程)min_df=2 会把词表削空
    min_df = 2 if n_train >= 80 else 1

    def texts(xs):
        return [_text(e) for e in xs]

    def domains(xs):
        return [_domain_tokens(e) for e in xs]

    def links(xs):
        return csr_matrix([[math.log1p(int(e.get("n_links") or 0))] for e in xs])

    feats = FeatureUnion([
        ("char", Pipeline([("sel", FunctionTransformer(texts)),
                           ("tf", TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 4),
                                                  min_df=min_df, sublinear_tf=True,
                                                  max_features=50000))])),
        ("word", Pipeline([("sel", FunctionTransformer(texts)),
                           ("tf", TfidfVectorizer(token_pattern=r"(?u)\b\w\w+\b",
                                                  ngram_range=(1, 2), min_df=min_df,
                                                  sublinear_tf=True))])),
        ("domain", Pipeline([("sel", FunctionTransformer(domains)),
                             ("tf", TfidfVectorizer(token_pattern=r"\S+"))])),
        ("links", FunctionTransformer(links)),
    ])
    return Pipeline([("f", feats),
                     ("lr", LogisticRegression(C=c, class_weight="balanced",
                                               max_iter=5000))])


def fit_tfidf(train: list[dict], val: list[dict], test: list[dict],
              target: str) -> dict:
    """target 是 "level" 或 "category"。返回挑出来的 C、验证集分数、test 上的预测。

    每个 dict 是 {**邮件, "gold": 金标那个字段}。
    """
    score = qwk if target == "level" else macro_f1
    ytr = [e["gold"] for e in train]
    if len(set(ytr)) < 2:
        return {"error": "训练集里只有一个类,训不了"}
    best = None
    for c in GRID_C:
        m = make_model(c, len(train)).fit(train, ytr)
        s = score([e["gold"] for e in val], list(m.predict(val))) if val else float("nan")
        if best is None or (s == s and (best[1] != best[1] or s > best[1])):
            best = (c, s)
    both = train + val
    m = make_model(best[0], len(both)).fit(both, [e["gold"] for e in both])
    pred = list(m.predict(test))
    if target == "level":
        pred = [int(x) for x in pred]
    return {"C": best[0], "val_score": best[1],
            "pred": {e["id"]: p for e, p in zip(test, pred)}}


def rule_level(e: dict) -> int:
    import mailflags
    return int(mailflags.classify({"subject": e.get("subject"), "from": e.get("from"),
                                   "snippet": e.get("snippet")}, {})["level"])


def majority(values):
    vals = list(values)
    return max(sorted(set(vals), key=str), key=vals.count) if vals else None


def available() -> bool:
    try:
        import sklearn  # noqa: F401
        import scipy  # noqa: F401
        return True
    except ImportError:
        return False
