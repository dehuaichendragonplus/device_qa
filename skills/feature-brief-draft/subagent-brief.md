# 子代理共用规则模板：批量起草功能说明书

> 用法见 device-qa `docs/11-测试情报生成指南.md` §4.6。主会话把下面 `<…>` 填成本项目的值，存成一份文件（例如会话的临时目录里），
> 每个子代理的提示词只写："先完整读 <这份文件> 并严格照做。你负责：<功能名 —— 中文名（表、GM 分类、代码目录线索）>……"。
> `<skill 目录>` 是项目里装好的 skill（`<项目仓库>/.claude/skills/feature-brief-draft`）或 device-qa 的 `skills/feature-brief-draft`。本模板只放通用规则；项目专属的路径、事实库、禁词由主会话填进去。

---

## 背景
QA 用 device-qa MCP 在真机上测 <项目>，**QA 侧只有配置表**（`<配置表产物目录>`），没有源码、没有需求文档。
我们（有源码）给每个功能写一份说明书，让测试 AI 不看源码也知道：怎么进去、怎么造状态、怎么看内部数值、该测哪些点、期望从哪张表哪个字段来。

## 必读
1. `<skill 目录>/SKILL.md`（铁律与步骤）
2. `<skill 目录>/schema.md`（**全部字段格式**，以它为准，不要翻代码倒推）；按版本生成的再读 `<skill 目录>/version-intel-workflow.md`
3. `<device-qa>/docs/11-测试情报生成指南.md` §1、§4.3~§4.5（写法要点，可选）
4. 样例：`<一份已写好的说明书路径，没有就用 skill 目录里的 example-base.json / example-version.json>`
5. 项目配置（已有探针 / UI 规则写法、`intel_sources`）：`<项目仓库>/Tools/device_qa/profiles/<项目>.json`
6. 项目约定与事实资料：`<项目 CLAUDE.md、事实库 / 技术文档路径>`（先查已有事实，再挖源码）

## 机械扫描（先跑）
```bash
cd <项目仓库>
python3 <device-qa>/feature_scan.py --project <项目> --name <功能> --title "<中文名>" --keywords "<关键词>"
```
读配置表：直接 json.load 产物文件。GM 代码在 `<GM 代码位置>`；GM 调用写 `["分类", "成员名"]`，属性带值写第三项。

## 铁律（违反即返工）
- 期望值（开启条件、数值、奖励、规则）**按「配置表 → 原作 → 当前实现」取**（需求文档常是中间稿，最终以实现为准）：配置表有的写 `source: "config"`；**移植功能**本项目没依据的先回原作核实（原作：`<原作项目 / 仓库路径 / 分支，没有就删掉>`），核实到写 `source: "port"`、用例 `expect.from_port`；其余写 `source: "impl"`、`value` 写代码实际行为、`ref` 写 `文件:行`，用例 `expect.from_impl`。
- 必须有人看一眼的标 `review: {reason, owner: planner|dev|qa, kind}`：疑似测试残留 / 临时写法（residue）、价格 / 计费点 / 概率 / 限购 / 奖励口径（money）、实现自相矛盾（self_conflict）、与原作不同（port_diff）、文档比实现新可能没做完（pending_req）。只列事实，不替人下结论。
- **代码可以作为"怎么操作 / 怎么观察"的来源**：入口、界面节点名、GM 序列、探针反射表达式、日志关键字、埋点调用点。
- `confirmed_by` 一律空字符串，`status` 一律 `"draft"`，版本情报写 `stage: "draft"`（定稿由单独的定稿任务做），`updated` 写 `<今天日期>`。
- 按字段名猜的含义写"（含义待策划确认）"。
- 需求 / 配置 / 代码三方不一致只报事实、不判对错，写进 `inconsistencies` 数组（每条：项、需求值+出处、配置值+出处、代码值+出处，外加 `kind`：doc_outdated（文档早于实现，以实现为准）/ conflict（文档比实现新）/ impl_issue（实现自身问题）/ stale_doc / config_unused / note，见 schema.md §4.3）。
- 不写项目禁词：`<竞品名 / 内部代号等，没有就删掉这条>`。

## 每份说明书必须有
- `name`（与文件名相同，小写下划线）、`title`、`project`、`status`、`updated`、`doc`（一句话说明 + "由 AI 从配置表 / GM / 源码整理，待策划确认"）
- `docs`：相关需求文档；找不到写"需求文档：未找到"
- `entry`：界面名 / 入口节点，注明"真机 ui_tree 核对"；GM 直开方式
- 期望类字段（`open_condition`、`rules` 或更贴切的名字、`rewards` …）：按铁律分来源
- `config_tables`：每张表 `{table, key_fields: {字段: 中文含义}}`；多语言表的 key 是行 id，写进 `rows` 或测试点 `where`，不要当字段
- `setup`：造状态的 GM 序列，每步写 `why`
- `probes`：功能专属只读探针 `{名字: {"reflect": "完整成员链"}}`，语法照项目配置的 probes。**每条都要在源码里核对类型全名和访问路径**；有副作用（会写存档、发请求、初始化）的、带 out / ref 参数的不能写；没把握就不写
- `observe_logs`：能证明行为发生的日志原文片段
- `bi`：埋点（对照埋点方案与源码调用点）
- `test_points`：**至少 6 条，复杂功能 10~20 条**。影响玩家可见行为的每个配置字段至少一条 `config_check`（`expect.from_config` 写 table / where / field，`relation` 一句话说清表现应如何随该值变化）；再补主链路 `flow`、界面 `ui`、埋点 `bi`、边界（到期、跨天、满档、0 值、重复领取、断网、杀进程重进）。用 `<...>` 占位现算，不抄表值
- `known_limits`、`inconsistencies`
- 本版被开关关掉的功能：第一条测试点写明"本版不可见、只能 GM 开窗"

## 产出
- 只写 `<项目仓库>/Tools/device_qa/profiles/features/<项目>/<功能>.json`（你被分配的那几个），不改任何其他文件，不提交。
- 写完自检（能加载、`config_warnings` 为空）：
  ```bash
  cd <项目仓库> && python3 -c "import sys;sys.path.insert(0,'<device-qa>');import profile as P;f=P.load_feature('<项目>','<功能>');print(f['test_point_basis'],f['config_warnings'])"
  ```
- 最终回报（简洁）：
  1. 每个功能一行：文件名、test_points 按 basis 分布、probes 数量
  2. **待确认项（放最前面、逐条列）**：需求、字段或不一致项、各方说法与出处、该谁确认；回原作核实了哪些单列
  3. 三方不一致清单
  4. **新核实的源码事实**：每条带"证据路径:行号 + 证据等级（读码确证 / 推断）"，由主会话回填事实资料
  5. 没把握、没写的部分
