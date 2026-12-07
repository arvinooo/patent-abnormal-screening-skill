# 变更记录

只记"判据口径"和"脚本行为"的变化，不记测试数据。

# 变更记录

只记"判据口径"和"脚本行为"的变化，不记测试数据。

# 变更记录

只记"判据口径"和"脚本行为"的变化，不记测试数据。

# 变更记录

只记"判据口径"和"脚本行为"的变化，不记测试数据。

## 2026-12-07（目录重构：rules 扁平化）

- 删除 stage1-text/ 与 stage2-subject/ 两级目录，规则文档统一放 rules/：T-text、T-cross、T20–T23、T24-27、T22-agency、exemptions、records。
- 文件按判据维度命名（去掉 S1–S7 内部代号），SKILL/AGENTS/thresholds/标准/data-sources 及脚本注释中的路径引用全部同步。
- 流程口径不变：文本步 + 主体步全量核查；脚本行为零改动，冒烟测试通过。

## 2026-12-07（T22 独立模块化与主体步 env 修复）

- T22 代理师代理量独立成模块：香橼树无 API，subject_run 主流程不调用该维；S3 文档改写为双形态（办公机浏览器取数 / 生产人工导入 facts `T22|姓名|窗口`），判定读 facts 数字。
- subject_run._run 修复：子进程继承 PATENT_CACHE_DIR 等环境变量，缓存不再写串目录。
- SKILL.md / thresholds.md 同步标注 T22 为独立模块（数据源无 API、不参与线上流程）。
- 压测：4 件 PDF 全流程（文本 1.1s + 主体 4.9s），API 消耗 4 次统计 + 2 件检索记录 + 天眼查 2 次；限速 5 次/秒无 429。

## 2026-12-07（工商数据只用天眼查）

- `company_lookup.py` 移除企查查路径与 `--source` 参数：只走天眼查 `registration-info`，额度耗尽（quota_or_auth）整批停调、剩余家记 not_checked；查无精确匹配记 not_found，不触发停调。
- 专精特新档位由天眼查 tags 直推（小巨人=国家级、专精特新中小企业=省级），不单独调用荣誉接口，0 额外成本。
- 状态枚举更新：ok / skipped_school / skipped_person / not_found / quota_exhausted / not_checked。
- 文档同步：data-sources §1/§10、SKILL 成本表、thresholds 豁免条、S2/S5/S7、ordering 成本表、排错表，全部只写天眼查口径。

## 2026-12-07（主体步改为全量核查）

- 文本步（T01–T17、跨案）出三档初始判的口径不变；主体步（T20–T27）对全量案件逐件核查，只跑存疑案的过滤移除。
- `subject_run.py`：suspect 列表改为全量 cases；文本步已判非正常的案子主体数据照取照记录，结论维持非正常，不被主体结果降级。
- `subject_inventor.py`：输入过滤 `verdict=存疑` 移除，每案的 T20 都跑；团队锚定条件同步去掉"存疑"限定。
- 文档同步改为"文本步 → 主体步"表述：SKILL.md、thresholds.md、非正常判定标准.md（本地+仓库匿名版）、S1/S2/S3/S4/S5/S7、procedure/cross-case、ordering/data-sources、AGENTS.md；第四条结论分档改为"文本判 + 主体核查合流定档"。
- 阈值复核：experiment_order 在 296 件语料（221 正/75 反）跑通，文本硬判精确 94% 不变。

