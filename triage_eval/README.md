# triage_eval —— 邮件过目的评测

量应用里那条邮件过目流水线(定级 0~3、分类、抽日程)**准不准、花多少、
个性化管不管用**。人工标注当金标,对照四个实验条件和一个不用大模型的基线。

被测的就是应用里真在跑的那条:prompt 由 `mailai.build_prompt` 拼,调用走
`mailai.call_claude`,解析走 `mailai.parse_result`。这里一行 prompt 都不自己写。

## 依赖

numpy、scikit-learn、flask;出图要 matplotlib(没有就跳过出图)。
应用本身**不**依赖这几样(flask 除外)。Anaconda 自带的 Python 一般都齐;
否则 `pip install numpy scikit-learn matplotlib`。

在项目根目录下跑,macOS 上是 `python3 -m triage_eval …`。下文统一写成
`python -m triage_eval`。

## 数据在哪

全在 `data/eval/`(整个 `data/` 都 gitignore 了):

| 文件 | 内容 | 能公开吗 |
|---|---|---|
| `emails.jsonl` | 抽出来的信:发件人、主题、时间、正文前 700 字、前 10 条链接 | **不能** |
| `profiles.json` | 每个人的「我的情况」 | **不能** |
| `labels/*.jsonl` | 标注 | 不能(带着信的 id 和备注) |
| `runs/` | 模型原始输出、每次调用的花费和用量 | **不能** |
| `entities.json` | 实体遮蔽用的实体表(课号、人名、地点) | **不能** |
| `report/report.md` | 报告;第 11 节有脱敏过的样例 | 样例人工过一遍再说 |
| `report/metrics.json` | 只有聚合数字 | 可以 |
| `report/fig_*.png` | 图 | 可以 |
| `report/predictions.csv` | 一封一行的对照表,带主题 | **不能** |

## 流程

### 1. 抽样

```
python -m triage_eval sample --owner zihao --n 300 --shared 50
```

从应用里配好的那个邮箱(只读)按「发件人类别 × 周」分层抽 300 封,其中
随机 50 封标成两人都标。默认区间是 9 月 1 日到今天;**可以多次跑,只追加**,
11 月底再补一批:`--since 2026-10-26 --until 2026-12-01 --n 100`。

`--source app` 不连邮箱,只用应用本地存的那几百封 —— 先把流程跑通用。

另一个人的邮箱不在这台机器上时,让她把信导出成 `.eml`(Outlook / Apple Mail
选中拖出来,打个 zip),在这边导入:

```
python -m triage_eval sample --owner chenxi --source eml --path outlook_export.zip --n 300 --shared 50
```

zip 不解压,`__MACOSX` 里的附属文件和重复导出的同一封信(按 Message-ID)会跳过;
解析走的是应用收信用的同一个函数,所以两个人的信截取方式一样。不到 `--n` 封就全收。
这条路**不会**从本机设置里抄「我的情况」(那是本机主人的),她的要另外写进
`profiles.json`。

「我的情况」第一次抽样时从应用设置里抄进 `profiles.json`,之后在那个文件里改。

### 2. 和另一个人交换共享的那部分

```
python -m triage_eval export --out zihao.triage-bundle.json    # 只含共享的信 + 我的情况
python -m triage_eval import chenxi.triage-bundle.json
```

包里有邮件正文,只发给对方,别放进仓库(`*.triage-bundle.json` 已经 gitignore)。

她的信是 `.eml` 导进来的话,给她的包用 `--for`:两人都标的、合成的,加上她自己的
全部信,Zihao 不共享的那些一封不带。

```
python -m triage_eval export --for chenxi --out for-chenxi.triage-bundle.json
```

模型统一在 Zihao 的机器上跑,所以 Chenxi 标完之后要把**整份**样本连同她的标注
发回来:

```
python -m triage_eval export --all --labels chenxi --out chenxi.triage-bundle.json
```

`--all` 带上她自己抽的全部信(不只共享的那 50 封),`--labels chenxi` 带上她标过
的所有条目。代价是她的信也在 Zihao 的 Claude 账号下判 —— `claude -p` 每次都会
带上登录账号的邮箱。prompt 里有一句让模型别拿那个邮箱去对收件人,但去不掉,
这一条要写进报告的局限。

### 3. 标注

先读 [GUIDELINES.md](GUIDELINES.md)。然后:

```
python -m triage_eval label --annotator zihao
```

浏览器里打开一个本地页面。先出共享的那些,再出自己的信。键盘:`0`–`3` 定级,
字母选类别(按钮上标着),`Enter` 保存并下一封,`←` `→` 翻页。页面上**看不到
模型的结论**,正文只给模型看到的那么长 —— 理由见 `label.py` 开头。

### 3b. 模型当标注员,人来复核(可选)

```
python -m triage_eval llm-pack --out data/eval/gpt-labeling.zip    # 打包 + 打印贴给模型的 prompt
python -m triage_eval llm-import gpt_labels.jsonl --annotator gpt  # 导回(或 --annotator claude)
python -m triage_eval label --annotator zihao --prefill claude     # 复核:表单预填模型的结论
```

包里是 GUIDELINES.md、按主人分好的批次(批头是那个人的「我的情况」,正文和标注页
上看到的一样长)和 prompt。导回来的记在模型的名下(`gpt` / `claude`),**不能**记到
真人名下(导入时会拒绝,标注页也不往模型的文件里写)。prompt 在 `llm_label.py` 里,
论文附录要列。

现在的 656 封是 `claude`(Opus,8 个并行的 agent,每个只看 GUIDELINES 和自己那几批,
不看被测的 prompt)标的;合并后对同一类信判得不一样的 27 封按 GUIDELINES 统一了口径,
定下来的几条写进了 GUIDELINES 5b,改动的那封 note 里带 `[harmonized: …]`。

报告怎么用它(`report --gold auto`,默认):

- 金标**先用人的**,人没标的才用模型的补,第 1 节列出各来源多少封
- 一致性和裁决只在人之间;第 2b 节拿**独立**的人工标注量模型标注员和人的一致性 ——
  有了这个数,模型补的那些金标才站得住
- 复核模式存下来的标注记在人的名下,但带着 `prefill` 和 `prefill_changed`:算人工金标,
  不算独立标注(看过模型的答案,被锚定了),2b 节只报它的改动率
- `report --gold human` 只用人工的,做敏感性分析

**局限要写进报告**:被测的也是 Claude(sonnet / haiku),同一家的模型错的方向可能一样,
拿 `claude` 的标注当金标分数会偏高。独立的人工标注越多,这一条越能量化。

### 4. 一致性和裁决

两人都标完共享的部分之后:

```
python -m triage_eval report        # 第 2 节是一致性
python -m triage_eval adjudicate    # 一起过一遍有分歧的
```

两人对不上的字段在裁决之前**不进金标**(不拿其中一个人的冒充)。

### 5. Canvas 截止时间(自动金标)

```
python -m triage_eval canvas
```

Canvas 通知信里带着作业链接,截止时间直接从 Canvas API 查 —— 这一小块日程不用人标。

### 6. 跑模型

```
python -m triage_eval run --dry-run          # 先看要调多少次、估多少钱
python -m triage_eval run                    # 主实验:{sonnet, haiku} × {有, 没有个人情况}
python -m triage_eval run --thinking off     # 消融:关掉思考(见下)
python -m triage_eval run --scope shared --repeats 3   # 一致性:共享的那些重复跑 3 次
```

- 所有条件看到**完全一样的批次**(按人分开,每 25 封一批,和应用一致)
- 结果按 prompt 的哈希缓存,跑过的不再花钱;断了重跑会接着来
- `--max-cost 10` 花到 10 美元就停;`--jobs` 同时跑几个
- 报的钱是 CLI 给的**按 API 列表价折算**的数。走订阅登录的话不另外扣钱,但吃用量额度

**关于思考。** CLI 默认开着模型的思考,这是成本和延迟的大头:实测同样 5 封信,
haiku 开着 87 秒 / $0.070,关掉 9 秒 / $0.024;`--effort low` 对 haiku 不起作用。
所以除了 proposal 里的 2×2,建议再跑一组 `--thinking off` —— 「关掉思考之后准确率
掉多少」本身就是个结论,应用该怎么配也看它。

### 7. 报告

```
python -m triage_eval report
```

`data/eval/report/report.md`:数据概况、标注一致性、四个条件 + 关键词规则在全部
金标上的 QWK / 3 级漏判率 / macro-F1 / 成本、TF-IDF 基线(按时间切的 test)、
成对比较(同一批信、成对 bootstrap)、日程的字段级 P/R(时区换算单独一项)、
Canvas 截止时间、失败模式(验证码被评高、正经账单被判诈骗)、按发件人类别的误差、
重复跑的一致性、输出合法率和延迟。所有区间都是按邮件重抽的 95% bootstrap。

随时可以跑 —— 哪一步的数据还没有,那一节就写"还没有"。

### 8. 泛化实验(报告第 10 节)

样本只来自两个作者的收件箱,要回答"是学会了判断,还是记住了这两个人":

```
python -m triage_eval entities                 # 生成实体表草稿,自己过一遍
python -m triage_eval entities --preview 20    # 抽 20 封看遮蔽后的样子,数漏掉的
python -m triage_eval run --mask on            # LLM 在遮蔽后的信上再跑一遍
python -m triage_eval run --profile on --swap  # 每个人配另一个人的「我的情况」
python -m triage_eval report                   # 第 10 节
```

- **10.1 按人拆开**。prompt 是对着 Zihao 的收件箱调的,他的信是开发集,
  Chenxi 的是留出集(`--dev-owner` 可改)。LLM 不需要训练,这张表不用另外跑。
  **两个人的信抽法不一样**:Zihao 的是从 9 月以来整个收件箱(2774 封)里分层
  随机抽的 300 封;Chenxi 的 212 封是她自己从 Outlook 里随手挑出来导出的,不是
  随机样本。所以两人之间的差别里混着「收件箱不同」和「挑法不同」两件事,报告的
  数据一节和局限都要写明;标完之后对一下两人的级别分布,看她挑的是不是偏向要紧的信
- **10.2 TF-IDF 跨用户**。每个人时间上最后 20% 的信当测试集,比"只用自己更早的
  信训练 / 只用另一个人的 / 两人合起来",原文和遮蔽各一遍。不花钱
- **10.3 遮蔽、换 profile**。成对比较,数字来自第 5 节

**prompt 要冻结。** 报告第 1 节会打出 prompt 的指纹,以及每条模型输出是哪个版本
跑出来的;看过 Chenxi 那边的结果之后再改 prompt,这里会报警。

### 9. 合成邮件:别的专业(报告第 12 节)

```
python -m triage_eval synth --dry-run               # 看要生成多少
python -m triage_eval synth --show-prompt           # 看生成用的 prompt(论文附录要列)
python -m triage_eval synth --yes                   # 六个专业各 20 封,模型默认 opus
python -m triage_eval export --out zihao.triage-bundle.json   # 合成的会全部带上
```

六个虚构学生(护理、建筑、法学、音乐表演、机械 co-op、生物博士),每人 15 封
通用场景(钓鱼、正经但口气很急的账单、验证码、带时区的面试 …)+ 5 封专业特有的。
其中每人 4 封**翻转对**:原样复制给另一个专业的人,同一封信、两份「我的情况」。

- **金标照样人来标**。生成时的"预计级别"只用来控制分布,标注页看不到
- 翻转对两个人都标;其余的轮流分给 `--annotators`(默认 zihao,chenxi),
  标注页按 assignee 出队列
- 合成的不进第 1~11 节,只在第 12 节:整体指标、钓鱼抓到几封、正经信被冤枉几封、
  翻转对的方向对不对、生成器的预计级别和人标金标差多少
- 重跑只补没生成过的(或者上次失败的)persona

遮蔽规则见 `mask.py` 开头:同一个实体在信里和「我的情况」里换成同一个占位符,
个性化照样对得上;邮箱地址只遮 @ 前面(域名是判诈骗的依据)。认错的实体从
`entities.json` 里删掉之后写进 `IGNORE`,不然下次生成草稿会自动加回来。

## 指标的口径

| 指标 | 定义 |
|---|---|
| QWK | 二次加权 Cohen's κ,重要程度是有序的,错一级和错三级不是一回事 |
| FNR@3 | 金标 3 级的信里被判成 3 级以下的比例。少于 5 封 3 级的不给区间 |
| False L3 alarms | 金标 0/1 级被判成 3 级的比例 |
| macro-F1 | 金标和预测里出现过的所有类别上平均(和 sklearn 默认一致) |
| 日程 P/R | 按日期配对;开始时刻、时区只数填了的;「绝对时刻」把两边都换成 UTC,没写时区的按 `--home`(默认 PT) |
| 模型的类别 | 模型最多给 3 个标签,取第一个落在目录里的;目录外的算「其他」 |

测试:`python -m unittest tests.test_triage_eval`(没装 numpy 时指标相关的会跳过)。
