---
name: feature-brief-draft
description: 给一个功能 / 活动生成或补全真机测试用的功能说明书草稿（feature_brief，<项目仓库>/Tools/device_qa/profiles/features/<项目>/<功能>.json），并做需求 / 配置 / 实现三方静态核对。触发：开发完一个新功能或活动（项目 CLAUDE.md 要求的必做项）；用户说"给 1.0.7 准备测试情报 / 收集版本情报 / 出测试用例"，或领到控制台「让 AI 生成情报」「按最新代码刷新情报」任务；用户说"给 XX 补说明书 / 生成 feature_brief / 准备 AI 真机测试 XX"；AI 真机测试时 feature_list 里没有要测的功能。
---

# 功能说明书草稿生成（feature-brief-draft）

**动笔前先读本目录的 `schema.md`**：所有情报文件（基础说明书、版本需求情报、版本清单、`app_map`）的字段格式都在那里，配有虚构样例 `example-base.json`、`example-version.json`、`example-version-manifest.json`。不要去翻 device-qa 的代码或别的版本的情报来倒推格式；老情报只当写法参考，和 `schema.md` 冲突时以 `schema.md` 为准。

**按版本生成情报时，先按本目录的 `version-intel-workflow.md` 收集和对齐**：查 Jira 工单、策划案、上个发版点以来的代码和配置表改动，列出“需求 → 改动”对照表，再写情报。项目专属的来源（Jira key、发版 tag 命名、策划案目录）读项目 profile 的 `intel_sources`，查到的新事实回填到那里，不要写进 skill。

背景与设计依据：device-qa 仓库 `docs/09-MCP服务与多项目并发设计.md` §14、`docs/11-测试情报生成指南.md`。给整个项目批量生成（全局导航 `app_map` + 全部功能 + 待确认清单）按 `docs/11` 做；派子代理并行时用本目录的 `subagent-brief.md` 作共用规则模板。

下文 `<device-qa>` 指 device-qa 仓库的本机路径（如 `~/device-qa`），`<项目>` 是项目 profile 名（项目仓库 `Tools/device_qa/profiles/<项目>.json`）。在项目仓库根目录下执行命令，扫描器会自动找到该仓库的 profile。
产物给 device-qa MCP 的 `feature_list` / `feature_brief` 读，AI 测试时按 `basis` 分级判：已确认 / 配置表 / 原作核实 / 实现基线可以判，其余只当探索。

## 铁律

**前提**：现在的需求大多是 AI 给的方案或从别的项目移植来的，策划再调配置；需求文档和 Jira 往往是中间稿，后面已经迭代过好几轮，**最终效果以代码实现为准**。所以默认按当前实现写期望，只把真正需要人看一眼的列成待确认——把"代码是这么写的，对吗"丢给策划，他一般也答不上来。

1. **期望值的依据，按这个顺序取**（开启条件、规则、奖励、数值这类字段）：
   - 配置表有 → `source: "config"`，`ref` 写表名 + 字段 / 行（数值以表为准，策划调的就是它）；
   - **移植功能**（照搬自另一个项目 / 游戏的原作）本项目没依据的 → 先回原作核实（`version-intel-workflow.md` §1.5），核实到 → `source: "port"`，`ref` 写原作出处；
   - 其余以当前实现为准 → `source: "impl"`，`value` 写代码的实际写法（一句能直接当期望的话），`ref` 写 `代码文件:行`；需求文档 / 工单说法一样的，把文档出处补在 `impl_note`。这类字段**不进待确认**；
   - 实现都没有（需求写了、代码没做）→ `source: "requirement"`，`value` 写需求的说法，进待确认（可能还没做完）。
2. **必须有人看一眼的，标 `review`**（不管依据是什么都会进待确认，写清原因和交给谁，只列事实，不替人下结论）：
   - `residue` 疑似测试残留 / 临时写法：TODO、debug 开关、明显像测试用的数值（活动持续 365 天、冷却 1 秒、门槛 0）、配置填了代码又写死兜底；
   - `money` 钱和奖励的口径：价格、计费点 / productId、概率、限购、奖励发放——以实现为准也要人过目；
   - `self_conflict` 实现自相矛盾：同一规则两处写法不同、客户端和服务端不一致；
   - `port_diff` 移植功能和原作不一样，本项目又没说明要改；
   - `pending_req` 文档 / 工单比实现新（可能还没做完），或工单里的问题没人答复。
   写法：`"review": {"reason": "…", "owner": "planner|dev|qa", "kind": "residue|money|…"}`。代码行为类（"这里为什么写死"）交程序，数值 / 玩法取舍交策划。
3. **文档和实现说法不同时，先看先后再判断**：文档 / 工单早于实现最后一次相关改动（`git log` 看提交时间）→ 文档过时，记 `inconsistencies` 的 `kind: "doc_outdated"`，以实现为准，不进待确认；文档比实现新 → `kind: "conflict"`；分不清先后的写 `note` 并附两边出处。
4. **`confirmed_by` 留空，只有一个例外。** 只有人（策划 / 程序 / QA）能确认，AI 不得替人确认，也不得把 `status` 改成 draft 以外的值。
   例外：项目仓库里的**变更情报**（`Tools/device_qa/changes/*.json`，开发时随代码提交）`intent` 里 `from` 是 `planner` / `dev` / `qa` 且带 `who` + `quote` 的规则点，
   是那个人在开发时已经表过态的原话——对应字段写 `confirmed_by: who`、`confirm_quote: quote`（原样照抄）、`ref: "变更情报 <id>"`。`from: "ai"` 的不算。
4a. **少打扰人**：`conflict` 能给默认结论的给默认结论（`default`，schema §4.3）；用例需要特殊测试能力的写 `needs`（schema §4.1），别让它跑到一半才受阻；
   能落到配置表 / 原作 / 实现基线的期望不要偷懒写成 `from_field` 挂在待确认项上——草稿阶段就能开测，挂着的用例只能记观察。
5. **先汇报待确认、清零后再定稿。** 收集阶段写出的版本情报是草稿（`stage: "draft"`），回报时把待确认项逐条列在最前面；待确认项全部解决（确认 / 定夺 / 「以实现为准」结案、或原作核实）后，才按结论出最终版情报和测试用例（`stage: "final"`）。`impl` 字段和非阻塞类不一致不挡定稿。AI 不得在还有待确认项时写 `stage: "final"`。
6. 字段含义只是按字段名猜的，要在 `impl_note` 或 value 里写"（含义待确认）"，不要写成定论。
7. 三方不一致**只报事实，不判哪边对**。
8. 实现基线是回归口径：用例按它判「与实现一致 / 不一致」，能抓配置没生效、界面和逻辑对不上、后续版本行为变了，**抓不出"需求本来就理解错"**。所以 `review` 那几类别省。

## 步骤

1. **定范围**：功能 id（文件名，字母数字下划线，如 `economy_pass`）、标题、关键词（表名 / 类名 / 中文名，逗号分隔）。关键词太宽会误报（如 `pass` 会命中"通过第 N 关"），结果要人工筛。
2. **机械扫描**：
   ```bash
   python3 <device-qa>/feature_scan.py --project <项目> --name <功能> --title "<标题>" --keywords "<关键词>" > /tmp/scan.json
   ```
   得到配置表（字段、行数、取值样例）、GM 项（分类、显示名、C# 成员名、类型）、BI 原表命中行与 BI 方案段落、相关源码文件。扫描路径在 profile 的 `feature_scan` 里配。
3. **找需求**：按 `version-intel-workflow.md` §1.1、§1.2 查 Jira 工单和策划案（profile 的 `intel_sources` 里有 Jira key 和文档目录）；在 `docs/` 里搜功能名。还是找不到就在 `docs` 字段写"需求文档：未找到"，期望按当前实现写，不用为此停下来问人。需求主要用来理解意图、拆规则点；和实现说法不同时按铁律 3 处理。
4. **填字段**（完整格式见 `schema.md`）：
   - ✅ 可自动填：`entry`（读界面代码 / prefab，注明"节点路径请真机 ui_tree 核对"）、`config_tables`（每个关键字段写中文含义，猜的标待确认）、`setup`（从 GM 候选里挑造数步骤，每步写 why；真机跑通过的写 `source: device`）、`bi`（对照 BI 原表和方案，删掉误报）。
   - 期望类：`open_condition`、`rules` / `progress_rule`、`rewards`、`purchase` 等，按铁律 1、2 填。
   - `known_limits`：广告、内购、网络、分层这类外部依赖（参考 07 排障）。
   - ✅ `probes`：功能专属只读探针 `{名字: {"reflect": 表达式}}`，从代码找能读到功能内部状态（点数、档位、是否已领、剩余时间）的成员链；表达式写法同项目配置的 probes（桥的 reflect 语法），写不出就不写。
   - ✅ `test_points`：结构化测试点（格式见 `schema.md` §4.1）。每个配置表关键字段至少一条 `kind=config_check`，`expect.from_config` 写表 / where / 字段，`relation` 用一句话说清"表现应当怎样随这个值变化"；再补入口 / 主链路 `flow`、BI `bi`、到期 / 跨天等边界。期望取配置表（`from_config`）、原作（`from_port`）或当前实现（`from_impl: {"ref": "代码文件:行"}`，`expect` 里写代码的实际行为）；依赖某个期望字段的写 `from_field`。连代码都看不出该怎样的才写 `kind=explore`、`expect` 留空。`confirmed_by` 一律留空。
5. **三方静态核对**：读相关源码，逐条对比需求、配置表、代码（例如需求写 7 天、配置是 7、代码写死 5）。输出"需求 / 配置 / 实现不一致"清单，每条写三方各自的值和出处，按铁律 3 定 `kind`（文档过时 `doc_outdated` / 文档较新 `conflict` / 实现自身问题 `impl_issue`）。
6. **写文件**：项目仓库的 `Tools/device_qa/profiles/features/<项目>/<功能>.json`，`status: "draft"`。已有文件时只补空字段，不覆盖人已确认（`confirmed_by` 非空）的字段。
   **按版本生成**（控制台「版本测试」里的「让 AI 生成情报」任务，或用户指明版本号）：先走完 `version-intel-workflow.md` 的收集和对齐，再写到 `features/<项目>/versions/<版本>/<需求>.json`（路径以 `qa_job` 返回的 `write_to` 为准）；以 `feature_brief(project, 需求, version)` 返回的那份情报为底（按「本版本 → 最近一个写过它的老版本 → 基础说明书」取，`source` 说明取自哪），只改这个版本变化的规则 / 配置 / 用例，并在 `doc` 里写明本版本改了什么；本版本删掉的玩法对应的老用例 id 写进 `removes: [id…]`（这个需求的用例全部测试通过后在基础说明书里标废弃，不物理删）。
   **先补基础情报（必做）**：本需求改动或依赖的老功能（玩法、界面、系统、活动）还没有基础情报的（`feature_list` 里没有），先按本 skill 给它生成一份，写到 `features/<项目>/<功能>.json`（任务返回的 `base_dir`）。基础情报描述上一次发版时的样子：期望依据同铁律 1（配置表 / 原作 / 实现基线）；读代码优先用上一个发版 tag 的版本，拿不到就用当前代码并在 `doc` 注明「按当前代码生成，可能已含本版本改动，待核对」；`status: draft`、`confirmed_by` 留空，加 `generated_by_job` / `generated_for`（任务 id / 版本号）。本需求本身是全新功能的不用补，它的用例测试通过后版本情报自动成为基础情报。补完再做下面的跨版本影响扫描。
   **跨版本影响（必做）**：本版本的改动可能让老功能的用例失效或要换期望，写版本情报时就要把它们收进本版本：
   1. 在需求情报里写 `touches`：`{"tables": [改动 / 新增的配置表], "ui": [改动的 UI 节点路径 Root/...], "members": [改动的「类型.成员」，如 Board.EndBoost], "keywords": [规则名、配置项名、实验名等]}`。配置表和 UI 路径会从 `config_tables` / 用例里自动取，`members` / `keywords` 只能靠你声明（探针只是读数，不算改动）。
   2. 调 `feature_list(project, version, impact=true)` 扫基础说明书和其他版本的情报，拿到命中的老用例和规则字段。
   3. 逐条判断。真会受影响的老用例**按本版本规则改写后直接加进本版本这个需求的 `test_points`**：新 id（本需求前缀）、期望按本版本需求 / 配置重写、steps 补本版本需要的前置；`note` 写「由 <原需求>/<原用例 id> 改写：<为什么受影响>」（系统按这句话自动替换或废弃老用例，格式见 `schema.md` §4.1；被改写的老用例不要再写进 `removes`）。只是引用了同一样东西、行为不变的不收。
   4. 老情报里规则字段的说法和本版本冲突的，写进本需求的 `inconsistencies`（只列事实）。**不要改基础说明书和其他版本的情报**。
   QA 在控制台只看当前版本的情报和用例，不展示跨版本关系；AI 执行测试时拿到的就是本版本完整的情报和用例，所以受影响的用例必须已经在本版本里。
   写完 `qa_job(op="finish")`，summary 里写明收进了哪些受影响用例。
   **本版本没改动的需求**不要重写：版本测试会自动沿用最近的情报。控制台「按最新代码刷新」任务（kind=refresh）只刷新「怎么操作」——入口 / UI 节点路径、setup 的 GM 成员、probes、用例 steps / observe 里的路径和 GM——期望字段（value / source / ref / confirmed_by）和用例 expect / id 一律不动，写成本版本情报并带 `carried_from`、`refreshed`；代码和期望对不上只写进 `inconsistencies`。
   **更新基础说明书**跟着测试自动做：执行测试的 AI 把某个用例记为通过，或探索用例的观察结果与情报一致（`qa_record` 带 `matches_intel=true`，观察核对，不算确认）时，这个用例随即更新进基础说明书；需求的用例全部核对完后规则字段也一并更新（规则见 device-qa `basemerge.py`，控制台版本页「基础情报更新进度」可预览）。写情报的 AI 不直接改基础说明书。
7. **交付**：按版本生成的，回报按 `version-intel-workflow.md` §4 的结构写——**待确认项放最前面、逐条列，写清该谁确认（策划 / 程序）和为什么要人看**；以实现为准的字段只报个数，不逐条列；移植功能回原作核实了哪些单列一节。待确认清零后走 §5 定稿（控制台「定稿」按钮 / `qa_job` kind=finalize）。用 `python3 <device-qa>/brief_report.py --project <项目>` 生成总览与待确认清单；它会顺手把配置仓库里的配置表快照同步到本机项目仓库最新（过期才同步，只提交快照文件，结果打在 stderr），交付时把配置仓库（情报 + 快照）一起推送，QA 那边的 `config_table` 才读得到新表。

## 字段格式

完整格式、判据规则、版本字段、自检命令都在 `schema.md`。要点：

- 带 `source` / `confirmed_by` 的对象形式会被服务标 `basis`：`confirmed_by` 非空 → confirmed；`source=config` 且有 `ref` → config；`source=port` 且有 `ref` → port（原作核实）；`source=impl` 且有 `ref` → impl（实现基线）；否则 unconfirmed；直接写值 → plain。带 `review` 且没人确认的，无论 basis 都计入待确认。测试点：`expect.from_config` 有表和字段 → config；`from_port` 有 ref → port；`from_field` / `from_resolution` 跟随它指向的字段 / 定夺；`from_impl` 有 ref → impl；否则 explore。
- GM 一律写 C# 成员名（`member`），不写面板上的显示名。
- 项目另备一份 `app_map.json`（全局导航），新会话先读它。
