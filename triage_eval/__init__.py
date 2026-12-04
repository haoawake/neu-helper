# -*- coding: utf-8 -*-
"""邮件过目的评测:人工标注当金标,量模型分得准不准、花多少钱、个性化管不管用。

研究问题:LLM 给学生的收件箱定级(0~3)和抽日程,靠不靠得住?准确率、成本、
个性化三者之间是什么取舍?

被测的是**应用里真在跑的那条流水线** —— prompt 由 mailai.build_prompt 拼,
调用走 mailai.call_claude,解析走 mailai.parse_result。评测这边一行 prompt
都不自己写,否则量出来的是另一个东西。

数据全在 data/eval/(整个 data/ 都 gitignore 了):邮件原文、标注、模型原始
输出都只留在本机。仓库里只有代码、标注规范(GUIDELINES.md),报告里的样例
是脱敏过的。

用法见 README.md,入口是 `python -m triage_eval`。
"""
