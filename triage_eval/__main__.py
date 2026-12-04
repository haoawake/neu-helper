# -*- coding: utf-8 -*-
"""`python -m triage_eval <命令>`。每一步做什么见 README.md。

    status                      现在到哪一步了
    sample  --owner zihao       从邮箱里分层抽样(追加)
    export / import             和另一个标注人交换样本、标注
    label   --annotator zihao   打开标注页
            --prefill claude    复核模式:先填好模型标注员的结论,核对后存在自己名下
    adjudicate                  打开裁决页(两人不一致的那些)
    llm-pack / llm-import       让模型当标注员:打包、导回(记在 gpt / claude 名下,不能是真人)
    canvas                      从 Canvas 拉截止时间当自动金标
    synth                       生成别的专业学生的合成邮件(金标仍由人标)
    entities                    实体遮蔽用的实体表(生成草稿 / --preview 抽查)
    run                         按实验条件跑模型(花钱;先给估价)
    report                      出报告、图、指标
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import date

from . import run as runmod
from .store import ADJUDICATED, EvalDir, read_jsonl, resolve_gold, with_model_fallback


def _day(s: str) -> date:
    return date.fromisoformat(s)


def cmd_status(ed: EvalDir, a) -> None:
    emails = ed.emails()
    if not emails:
        print(f"{ed.root} 里还没有样本。先跑:python -m triage_eval sample --owner <你的名字>")
        return
    owners = Counter(e["owner"] for e in emails if not e.get("synthetic"))
    shared = {e["id"] for e in emails if e.get("shared")}
    syn = [e for e in emails if e.get("synthetic")]
    print(f"样本 {len(emails) - len(syn)} 封真实的({dict(owners)})"
          + (f" + {len(syn)} 封合成的({len({e['owner'] for e in syn})} 个 persona,"
             f"分配:{dict(Counter(e.get('assignee') or '两人都标' for e in syn))})"
             if syn else "")
          + f",两人都标的 {len(shared)} 封")
    print(f"个人情况:{', '.join(f'{o} {len(f)} 条' for o, f in ed.profiles().items()) or '没有'}")
    labels = ed.all_labels("human")
    model = ed.all_labels("model")
    for ann, v in labels.items():
        rev = sum(1 for r in v.values() if r.get("prefill"))
        print(f"  {ann} 标了 {len(v)} 封(共享的 {len(shared & set(v))}/{len(shared)})"
              + (f",其中 {rev} 封是复核模型预填的" if rev else ""))
    for ann, v in model.items():
        print(f"  {ann}(模型标注员)标了 {len(v)} 封")
    adj = ed.labels(ADJUDICATED)
    gold = resolve_gold(emails, labels, adj)
    wait = sum(1 for g in gold.values() if None in (g["level"], g["category"], g["events"]))
    n_h = len(gold)
    gold = with_model_fallback(emails, gold, model)
    print(f"金标 {len(gold)} 封" + (f"(人工 {n_h},模型补的 {len(gold) - n_h})" if model else "")
          + (f",{wait} 封有字段等裁决" if wait else "")
          + (f"(已裁决 {len(adj)})" if adj else ""))
    by = Counter()
    cost = Counter()
    for r in runmod.batch_log(ed):
        if not r.get("error"):
            by[(r["cond"], r["scope"], r["repeat"])] += r.get("n") or 0
            cost[r["cond"]] += r.get("cost") or 0
    for (c, s, r), n in sorted(by.items()):
        print(f"  模型 {c:<22} scope={s:<6} 第{r + 1}次  {n} 封")
    if cost:
        print(f"累计花费 ${sum(cost.values()):.2f}")
    ct = read_jsonl(ed.canvas_path)
    if ct:
        print(f"Canvas 截止时间对上的信 {len(ct)} 封")


def cmd_sample(ed: EvalDir, a) -> None:
    from .sample import default_range, sample
    since, until = default_range()
    got = sample(ed, a.owner, a.n, a.since or since, a.until or until,
                 shared=a.shared, seed=a.seed, source=a.source, account=a.account,
                 path=a.path)
    print(f"新加了 {got['added']} 封(其中两人都标的 {got['shared']}),"
          f"按发件人类别:{got['groups']}")


def cmd_export(ed: EvalDir, a) -> None:
    from .sample import export_bundle
    b = export_bundle(ed, shared_only=not a.all, annotator=a.labels or "",
                      for_owner=a.for_owner or "")
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(b, f, ensure_ascii=False)
    print(f"导出 {len(b['emails'])} 封、{sum(len(v) for v in b['labels'].values())} 条标注 -> {a.out}")
    print("里面有邮件正文,只发给另一个标注人,别放进仓库。")


def cmd_import(ed: EvalDir, a) -> None:
    from .sample import import_bundle
    with open(a.file, encoding="utf-8-sig") as f:
        got = import_bundle(ed, json.load(f))
    print(f"导入 {got['emails']} 封新信、{got['labels']} 条标注")


def cmd_llm_pack(ed: EvalDir, a) -> None:
    from .llm_label import pack, prompt_text
    got = pack(ed, a.out, per=a.per)
    print(f"{got['emails']} 封、{got['batches']} 批 -> {got['path']}")
    print("里面有邮件正文。贴给 GPT 的 prompt 在包里的 PROMPT.md,也打印在下面:\n")
    print(prompt_text(got["batches"], got["emails"]))


def cmd_llm_import(ed: EvalDir, a) -> None:
    from .llm_label import import_labels
    with open(a.file, encoding="utf-8-sig") as f:
        got = import_labels(ed, f.read(), annotator=a.annotator)
    print(f"导入 {got['imported']} 条(记在 {a.annotator} 名下),还差 {got['missing']} 封没标")
    for mid, err in got["bad"][:20]:
        print(f"  不合格 {mid}: {err}")
    if got["unknown"]:
        print(f"  样本里没有的 id {len(got['unknown'])} 个(抄错了?):{got['unknown'][:5]}")


def cmd_label(ed: EvalDir, a) -> None:
    from .label import serve
    serve(ed, a.annotator, "label", a.queue, a.port, not a.no_browser, prefill=a.prefill)


def cmd_adjudicate(ed: EvalDir, a) -> None:
    from .label import serve
    serve(ed, "adjudicator", "adjudicate", "auto", a.port, not a.no_browser)


def cmd_canvas(ed: EvalDir, a) -> None:
    from .canvas_truth import build
    rows = build(ed)
    print(f"Canvas 截止时间对上了 {len(rows)} 封 -> {ed.canvas_path}")


def cmd_synth(ed: EvalDir, a) -> None:
    from . import synth
    personas = ([p.strip() for p in a.personas.split(",") if p.strip()]
                if a.personas else list(synth.PERSONAS))
    bad = [p for p in personas if p not in synth.PERSONAS]
    if bad:
        print(f"没有这些 persona:{bad}。可选:{', '.join(synth.PERSONAS)}")
        return
    if a.show_prompt:
        print(synth.build_prompt(personas[0]))
        return
    done = synth.generated(ed)
    todo = [p for p in personas if p not in done]
    n = sum(len(synth.plan(p)) for p in todo)
    flips = sum(sum(r["flip"] for r in synth.plan(p)) for p in todo)
    annotators = [x.strip() for x in a.annotators.split(",") if x.strip()]
    print(f"已经生成过:{', '.join(sorted(done)) or '无'}")
    print(f"这次生成:{', '.join(todo) or '无'} —— {n} 封原件 + {flips} 封翻转复制件,"
          f"模型 {a.model},每个 persona 一次调用;非翻转的分给 {'/'.join(annotators)} 轮流标")
    if not todo or a.dry_run:
        return
    if not a.yes:
        if not sys.stdin.isatty():
            print("要花钱的步骤需要确认:加 --yes")
            return
        if input("继续?[y/N] ").strip().lower() != "y":
            return
    got = synth.generate(ed, todo, annotators, a.model)
    print(f"新加 {got['added']} 封,花了 ${got['cost']:.2f}"
          + (f";失败:{got['failed']}(再跑一次会只补失败的)" if got["failed"] else ""))


def cmd_entities(ed: EvalDir, a) -> None:
    import random
    from .mask import FILE, KINDS, draft, load
    path = ed.root / FILE
    emails, profiles = ed.emails(), ed.profiles()
    if not emails:
        print("还没有样本。")
        return
    if not a.preview or not path.exists():
        try:
            old = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
        except json.JSONDecodeError:
            print(f"{path} 不是合法的 JSON,先修好它")
            return
        table = draft(emails, profiles, old)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(table, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"实体表 -> {path}:" + "、".join(f"{k} {len(table[k])} 个" for k in KINDS))
        print("自己过一遍:补上漏掉的(公寓、导师、公司 …),删掉认错的并把它写进 IGNORE。")
    if a.preview:
        m = load(ed.root, emails, profiles)
        for e in random.Random(a.seed).sample(emails, min(a.preview, len(emails))):
            x = m.email(e)
            print("─" * 60)
            print(x["from"])
            print(x["subject"])
            print(x["snippet"][:300].replace("\n", " "))
        print("─" * 60)
        print("数一数还有几处没遮住的课号 / 人名 / 地点,写进报告(遮蔽召回率)。")


def cmd_run(ed: EvalDir, a) -> None:
    models = [m.strip() for m in a.models.split(",") if m.strip()]
    profiles = {"both": (True, False), "on": (True,), "off": (False,)}[a.profile]
    thinking = {"default": (None,), "off": (False,), "both": (None, False)}[a.thinking]
    masks = {"off": (False,), "on": (True,), "both": (False, True)}[a.mask]
    conds = runmod.conditions(models, profiles, thinking, a.effort, masks,
                              (True,) if a.swap else (False,))
    owners = [x.strip() for x in a.owner.split(",") if x.strip()] if a.owner else None
    jobs = runmod.plan(ed, conds, a.repeats, a.scope, owners=owners)
    todo = [j for j in jobs if not runmod.cached(ed, j)]
    est = runmod.estimate(ed, todo)
    print(f"条件:{', '.join(c.name for c in conds)}")
    print(f"共 {len(jobs)} 次调用,已缓存 {len(jobs) - len(todo)},要跑 {len(todo)} 次"
          f"(约 {sum(len(j.emails) for j in todo)} 封·次),估价 ${est:.2f}")
    if not todo or a.dry_run:
        return
    if not a.yes:
        if not sys.stdin.isatty():
            print("要花钱的步骤需要确认:加 --yes")
            return
        if input("继续?[y/N] ").strip().lower() != "y":
            return
    got = runmod.execute(ed, jobs, workers=a.jobs, max_cost=a.max_cost)
    print(f"完成 {got['done']} 次、失败 {got['failed']} 次、花了 ${got['cost']:.2f}")
    if got["stopped"]:
        print(f"中途停下:{got['stopped']}(再跑一次 run 会从断的地方接着来)")


def cmd_report(ed: EvalDir, a) -> None:
    from .report import build
    build(ed, b=a.boot, seed=a.seed, home=a.home, dev_owner=a.dev_owner, gold_from=a.gold)


def main(argv=None) -> None:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")       # Windows 控制台默认 GBK
        except Exception:
            pass
    p = argparse.ArgumentParser(prog="python -m triage_eval",
                                description="邮件过目的评测(见 triage_eval/README.md)")
    p.add_argument("--dir", help="数据目录(默认 data/eval)")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="现在到哪一步了")

    s = sub.add_parser("sample", help="分层抽样,追加进样本")
    s.add_argument("--owner", required=True, help="这些信是谁的(标注页按这个分队列)")
    s.add_argument("--n", type=int, default=300)
    s.add_argument("--since", type=_day, help="YYYY-MM-DD,默认 9 月 1 日")
    s.add_argument("--until", type=_day, help="YYYY-MM-DD(不含),默认明天")
    s.add_argument("--shared", type=int, default=0, help="其中几封要两人都标")
    s.add_argument("--seed", type=int, default=5110)
    s.add_argument("--source", choices=("imap", "app", "eml"), default="imap",
                   help="imap = 从邮箱抽;app = 只用应用本地存的那几百封;"
                        "eml = 别人导出的 .eml(配 --path)")
    s.add_argument("--account", default="", help="有多个邮箱账号时指定哪个(id)")
    s.add_argument("--path", default="", help="--source eml 时:导出的 .zip 或 .eml 所在目录")

    s = sub.add_parser("export", help="打包给另一个标注人")
    s.add_argument("--out", required=True)
    s.add_argument("--all", action="store_true", help="整个样本,不只共享的那部分")
    s.add_argument("--labels", help="连同这个人的标注一起导出")
    s.add_argument("--for", dest="for_owner",
                   help="再带上这个人自己的全部信(她的信是 .eml 导进来的时候用)")

    s = sub.add_parser("import", help="导入另一个人的包")
    s.add_argument("file")

    s = sub.add_parser("label", help="打开标注页")
    s.add_argument("--annotator", required=True)
    s.add_argument("--queue", choices=("auto", "shared", "own", "all"), default="auto")
    s.add_argument("--port", type=int, default=0)
    s.add_argument("--no-browser", action="store_true")
    s.add_argument("--prefill", default="",
                   help="复核模式:先填好这个模型标注员(比如 claude)的结论,核对后再存")

    s = sub.add_parser("adjudicate", help="裁决两人不一致的信")
    s.add_argument("--port", type=int, default=0)
    s.add_argument("--no-browser", action="store_true")

    s = sub.add_parser("llm-pack", help="把样本打包给另一家的模型标(GPT)")
    s.add_argument("--out", required=True)
    s.add_argument("--per", type=int, default=30, help="一批几封")

    s = sub.add_parser("llm-import", help="导回模型的标注(JSONL)")
    s.add_argument("file")
    s.add_argument("--annotator", default="gpt", help="记在谁名下;不能是真人的名字")

    sub.add_parser("canvas", help="Canvas 截止时间当自动金标")

    s = sub.add_parser("synth", help="生成别的专业学生的合成邮件(花钱;金标仍由人标)")
    s.add_argument("--personas", default="", help="逗号分隔,默认全部六个")
    s.add_argument("--annotators", default="zihao,chenxi", help="非翻转对的信轮流分给谁标")
    s.add_argument("--model", default="opus", help="写信用的模型(默认 opus)")
    s.add_argument("--show-prompt", action="store_true", help="只打印第一个 persona 的生成 prompt")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--yes", action="store_true")

    s = sub.add_parser("entities", help="生成 / 检查实体遮蔽用的实体表")
    s.add_argument("--preview", type=int, default=0, help="打印这么多封遮蔽后的信,人工抽查")
    s.add_argument("--seed", type=int, default=0)

    s = sub.add_parser("run", help="按实验条件跑模型")
    s.add_argument("--models", default="sonnet,haiku")
    s.add_argument("--profile", choices=("both", "on", "off"), default="both")
    s.add_argument("--thinking", choices=("default", "off", "both"), default="default",
                   help="思考:default = CLI 默认(开着,应用里就是这样);"
                        "both = 再加一组关掉思考的消融")
    s.add_argument("--effort", default="", help="low / medium / high …(默认不传)")
    s.add_argument("--mask", choices=("off", "on", "both"), default="off",
                   help="实体遮蔽:on = 只跑遮蔽后的版本;both = 原文和遮蔽各一组")
    s.add_argument("--swap", action="store_true",
                   help="给每个人配另一个人的「我的情况」(换 profile 对照)")
    s.add_argument("--owner", default="",
                   help="只跑这几个人的信(逗号分隔;synthetic = 全部合成的)。"
                        "CLI 会带上登录账号的邮箱,所以谁的信最好在谁的账号下跑")
    s.add_argument("--repeats", type=int, default=1)
    s.add_argument("--scope", choices=runmod.SCOPES, default="all")
    s.add_argument("--jobs", type=int, default=2, help="同时跑几个 claude")
    s.add_argument("--max-cost", type=float, default=None, help="花到这么多美元就停")
    s.add_argument("--dry-run", action="store_true", help="只估价不跑")
    s.add_argument("--yes", action="store_true", help="不问,直接跑")

    s = sub.add_parser("report", help="出报告")
    s.add_argument("--boot", type=int, default=2000)
    s.add_argument("--seed", type=int, default=0)
    s.add_argument("--home", default="PT", help="没写时区的时间按哪个时区算")
    s.add_argument("--dev-owner", default="zihao",
                   help="prompt 是对着谁的收件箱调的(第 10 节:他的信是开发集,别人的是留出集)")
    s.add_argument("--gold", choices=("auto", "human"), default="auto",
                   help="auto:人没标的用模型标注员补上(报告里写明);human:只用人工标注")

    a = p.parse_args(argv)
    ed = EvalDir(a.dir)
    {"status": cmd_status, "sample": cmd_sample, "export": cmd_export,
     "import": cmd_import, "label": cmd_label, "adjudicate": cmd_adjudicate,
     "llm-pack": cmd_llm_pack, "llm-import": cmd_llm_import,
     "canvas": cmd_canvas, "synth": cmd_synth, "entities": cmd_entities, "run": cmd_run,
     "report": cmd_report}[a.cmd](ed, a)


if __name__ == "__main__":
    main()
