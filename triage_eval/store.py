# -*- coding: utf-8 -*-
"""评测数据的存取:样本、个人情况、标注、金标、时间切分。

全是 JSONL / JSON,一行一条,能直接 `pandas.read_json(lines=True)` ——
报告之外想自己在 notebook 里看,不用经过这里。

    data/eval/
      emails.jsonl            抽出来的样本(一封一行)
      profiles.json           每个人的「我的情况」—— 个性化那一组用
      labels/<标注人>.jsonl   标注,只追加;同一封以最后一行为准
      labels/adjudicated.jsonl  两人不一致时的裁决
      runs/                   模型原始输出(见 run.py)
      canvas_truth.jsonl      Canvas 截止时间对上的那几封(见 canvas_truth.py)
      report/                 报告、图、指标(见 report.py)
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:               # 让 `python -m triage_eval` 找得到 mailai
    sys.path.insert(0, str(ROOT))

import mailai  # noqa: E402

DEFAULT_DIR = ROOT / "data" / "eval"
ADJUDICATED = "adjudicated"

# 分类的标签集合。**固定用 mailai 的默认目录**,不读设置里那份 ——
# 设置里的会被模型新造的标签越撑越大,两个人的也不一样,评测要的是一把尺子。
# 模型给出目录之外的标签,一律记成「其他」
OTHER = "其他"
CATEGORIES = list(mailai.DEFAULT_TAGS) + [OTHER]

# 报告和图里用英文名(论文是英文的,matplotlib 也不一定有中文字体)
CATEGORY_EN = {
    "诈骗": "Scam", "学业": "Academic", "求职": "Career", "工作": "Work",
    "会议": "Meeting", "行政": "Admin", "财务": "Finance", "住房": "Housing",
    "出行": "Travel", "健康": "Health", "订阅": "Subscription", "广告": "Promotion",
    "社交": "Social", "娱乐": "Entertainment", "验证码": "OTP code",
    "系统通知": "System notice", OTHER: "Other",
}


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue                    # 写到一半断电的那一行,丢掉
    return out


def append_jsonl(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def write_jsonl(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                   encoding="utf-8")
    tmp.replace(path)


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def primary_category(tags) -> str:
    """模型给的标签(最多三个)-> 一个主类。

    取**第一个落在目录里的**:模型被要求「从上往下试、越靠前越具体」,
    它的第一个标签就是主类;第一个要是自己新造的(「账号安全」),
    就往后找一个目录里的,都没有才算「其他」。
    """
    for t in tags or []:
        if t in CATEGORIES:
            return t
    return OTHER


class EvalDir:
    def __init__(self, path=None):
        self.root = Path(path or DEFAULT_DIR)
        self.emails_path = self.root / "emails.jsonl"
        self.profiles_path = self.root / "profiles.json"
        self.labels_dir = self.root / "labels"
        self.runs_dir = self.root / "runs"
        self.report_dir = self.root / "report"
        self.canvas_path = self.root / "canvas_truth.jsonl"

    # ── 样本

    def emails(self) -> list[dict]:
        """按加进来的顺序。同一个 id 出现两次以第一次为准(导入别人的包时会重)。"""
        seen, out = set(), []
        for e in read_jsonl(self.emails_path):
            if e.get("id") and e["id"] not in seen:
                seen.add(e["id"])
                out.append(e)
        return out

    def add_emails(self, recs) -> int:
        have = {e["id"] for e in self.emails()}
        fresh = []
        for r in recs:
            # 同一批里也会重:Outlook 导出时同一封信可能出两个文件("xxx 4.eml")
            if r["id"] not in have:
                have.add(r["id"])
                fresh.append(r)
        if fresh:
            append_jsonl(self.emails_path, fresh)
        return len(fresh)

    def set_shared(self, ids, shared: bool = True) -> None:
        ids = set(ids)
        rows = self.emails()
        for e in rows:
            if e["id"] in ids:
                e["shared"] = shared
        write_jsonl(self.emails_path, rows)

    # ── 个人情况

    def profiles(self) -> dict:
        try:
            d = json.loads(self.profiles_path.read_text(encoding="utf-8-sig"))
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def set_profile(self, owner: str, facts: list) -> None:
        d = self.profiles()
        d[owner] = facts
        self.root.mkdir(parents=True, exist_ok=True)
        self.profiles_path.write_text(json.dumps(d, ensure_ascii=False, indent=2),
                                      encoding="utf-8")

    # ── 标注

    def annotators(self) -> list[str]:
        if not self.labels_dir.exists():
            return []
        return sorted(p.stem for p in self.labels_dir.glob("*.jsonl")
                      if p.stem != ADJUDICATED)

    def labels(self, annotator: str) -> dict[str, dict]:
        out = {}
        for r in read_jsonl(self.labels_dir / f"{annotator}.jsonl"):
            if r.get("id"):
                out[r["id"]] = r            # 只追加,所以后写的覆盖先写的
        return out

    def save_label(self, annotator: str, rec: dict) -> None:
        rec = {**rec, "annotator": annotator, "at": now()}
        append_jsonl(self.labels_dir / f"{annotator}.jsonl", [rec])

    def all_labels(self, who: str = "all") -> dict[str, dict[str, dict]]:
        """who:all / human / model。模型标注员(llm-import 导进来的,条目上带着
        source=llm)和人分开算 —— 一致性、裁决只在人之间;金标先用人的。"""
        out = {a: self.labels(a) for a in self.annotators()}
        if who == "all":
            return out
        want = who == "model"
        return {a: v for a, v in out.items() if is_model(v) == want}

    def model_annotators(self) -> list[str]:
        return sorted(self.all_labels("model"))


# ── 金标

MODEL_SOURCE = "llm"


def is_model(recs: dict[str, dict]) -> bool:
    """这份标注是不是模型给的(llm_label.import_labels 写进去的都带 source=llm)。"""
    return any(r.get("source") == MODEL_SOURCE for r in recs.values())


def with_model_fallback(emails: list[dict], gold: dict[str, dict],
                        model: dict[str, dict[str, dict]]) -> dict[str, dict]:
    """人没标过的信,用模型标注员的标注补上金标,source 记成 model:<名字>。

    人标过的一律以人的为准(哪怕某个字段在等裁决);模型标注员有好几个时按
    名字顺序取第一个标过这封的。报告第 1 节会把各来源的数目列出来。
    """
    out = dict(gold)
    for e in emails:
        mid = e["id"]
        if mid in out:
            continue
        for name in sorted(model):
            r = model[name].get(mid)
            if r and not r.get("skip"):
                out[mid] = {"level": r.get("level"), "category": r.get("category"),
                            "events": r.get("events") or [], "source": f"model:{name}"}
                break
    return out


def label_diff(a: dict, b: dict) -> dict[str, bool]:
    """两条标注哪几个字段不一样(复核模式记「改没改」用)。"""
    return {"level": a.get("level") != b.get("level"),
            "category": a.get("category") != b.get("category"),
            "events": not same_events(a.get("events"), b.get("events"))}


def event_key(ev: dict) -> tuple:
    """判断两个人标的日程是不是一回事:日期 + 开始时刻 + 时区。标题措辞不算。"""
    return (str(ev.get("date") or ""), str(ev.get("start") or ""),
            str(ev.get("tz") or "").strip().upper())


def same_events(a: list, b: list) -> bool:
    return sorted(map(event_key, a or [])) == sorted(map(event_key, b or []))


def resolve_gold(emails: list[dict], labels: dict[str, dict[str, dict]],
                 adjudicated: dict[str, dict] | None = None) -> dict[str, dict]:
    """每封信的金标,**按字段**定。

    - 有裁决的用裁决
    - 只有一个人标过的,用那个人的
    - 两个人都标了:这个字段一致就用,不一致就**空着**(None)—— 等裁决,
      不拿其中一个人的冒充金标。报告里会说有多少封在等

    标成 skip 的(正文是空的、看不懂的)整封不进金标。
    """
    adjudicated = adjudicated or {}
    out = {}
    for e in emails:
        mid = e["id"]
        if mid in adjudicated:
            r = adjudicated[mid]
            if not r.get("skip"):
                out[mid] = {"level": r.get("level"), "category": r.get("category"),
                            "events": r.get("events") or [], "source": "adjudicated"}
            continue
        recs = [labels[a][mid] for a in sorted(labels) if mid in labels[a]]
        recs = [r for r in recs if not r.get("skip")]
        if not recs:
            continue
        if len(recs) == 1:
            r = recs[0]
            out[mid] = {"level": r.get("level"), "category": r.get("category"),
                        "events": r.get("events") or [], "source": "single"}
            continue
        a, b = recs[0], recs[1]
        out[mid] = {
            "level": a.get("level") if a.get("level") == b.get("level") else None,
            "category": (a.get("category")
                         if a.get("category") == b.get("category") else None),
            "events": (a.get("events") or []) if same_events(
                a.get("events"), b.get("events")) else None,
            "source": "agreed",
        }
    return out


def chrono_split(items: list[dict], ratios=(0.6, 0.2, 0.2)) -> dict[str, str]:
    """按收信时间切 train / val / test。

    **不能随机切**:同一个发件人的周报一周一封,随机切的话测试集里的每一封
    在训练集里都有个几乎一样的兄弟,基线会被高估(时间上的泄漏)。按时间切
    才像真实用法 —— 用过去的信训练,判断将来的信。
    """
    order = sorted(items, key=lambda e: e.get("ts") or "")
    n = len(order)
    a = int(round(n * ratios[0]))
    b = int(round(n * (ratios[0] + ratios[1])))
    out = {}
    for i, e in enumerate(order):
        out[e["id"]] = "train" if i < a else ("val" if i < b else "test")
    return out
