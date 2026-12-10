# 版本情报收集流程（version-intel-workflow）

> 用于“给某个版本生成需求情报”：控制台「版本测试」里的「让 AI 生成情报」任务（`qa_job` 的 kind=brief），或者用户说“给 1.0.7 准备测试情报 / 出用例”。
> 目的是先弄清**这个版本到底改了什么、每项改动属于哪个需求**，再动笔写情报。不要边写边猜。
>
> **分两段出情报**：收集阶段写**草稿**（`stage: "draft"`），并把待确认项逐条汇报出来；待确认项**全部解决**（确认 / 定夺 / 「以实现为准」结案，或移植功能回原作核实）后，再出**最终版**情报和测试用例（`stage: "final"`，§5）。草稿阶段默认不建执行测试任务。
>
> **以实现为准是默认**：需求多是 AI 给的方案或移植自别的项目，策划再调配置；Jira 和策划案常是中间稿，后面迭代过好几轮。所以文档只用来理解意图、拆规则点，期望按「配置表 → 原作 → 当前实现」取（`SKILL.md` 铁律 1）；待确认只收必须有人看一眼的（铁律 2 的 `review`、阻塞类不一致）。
> 字段格式见本目录 `schema.md`；写单份情报的规则见 `SKILL.md`。

## 0. 先读这些，再动手

| 读什么 | 从哪来 | 拿到什么 |
|---|---|---|
| 任务详情 | `qa_job(op="get")` 或任务返回 | `groups[]`（需求、`write_to`、`base`）、`base_dir`、`base_features`、`version_info` |
| 版本清单 | `features/<项目>/versions/<版本>/version.json` | 需求名、标题、工单号、负责人、范围说明 |
| 项目的情报来源配置 | 项目 profile 的 `intel_sources`（格式见 §7） | Jira 项目 key、发版 tag 怎么命名、策划案目录、配置表源表目录 |
| 全局导航 | `features/<项目>/app_map.json` | 界面、GM 分类、通用探针、功能索引 |
| 上一个版本的情报 | 最近的 `versions/<老版本>/` | **只当格式和写法参考**，字段定义以 `schema.md` 为准 |

`intel_sources` 没配的，按 §1 的兜底办法查；查到后回填（§6）。

## 1. 收集：各路来源各查一遍（移植功能多一路：原作）

### 1.0 先读变更情报（有就先用它，没有的部分才反推）

开发 AI 做完每张工单时，会在同一个会话里写一份变更情报，随代码提交到 `<项目仓库>/Tools/device_qa/changes/<工单号>.json`（格式见 `<device-qa>/changenote.py` 文件头，
由 `change-note` skill 产出）。它记的是事后从代码里反推不出来的东西：每条规则是谁说的、原话是什么、哪些是 AI 自己定的、怎么触发、怎么看、哪里没做完。

- 生成情报任务返回里的 `change_notes.notes` 就是本版本相关的全部变更情报；手动做时 `python3 <device-qa>/changenote.py list`。
- 用法：
  - `how_to_test`（入口 / GM / 探针 / 观察点）直接用，成员名照样在代码里核一遍；
  - `intent` 里 `from` 是 `planner` / `dev` / `qa` 且带 `who` + `quote` 的：人已经表过态，对应字段写 `confirmed_by` / `confirm_quote` / `ref: "变更情报 <id>"`，**不进待确认**（`SKILL.md` 铁律 4 的例外）；
  - `from: "ai"` / `ticket` / `port` 的照常按「配置表 → 原作 → 实现」取依据；
  - `review`、`not_done`、`needs` 照搬进情报对应位置（`review` 标到字段上，`not_done` 进 `known_limits` 或 `inconsistencies`，`needs` 写到用例上）；
  - 情报顶层写 `change_notes: [用到的 id]`。
- **查漏**：`python3 <device-qa>/changenote.py check --since <上一个发版点>`。`gaps` 是没有变更情报的提交（按工单号分组），这部分照 §1.3 读 diff 反推；
  回报里列出哪些工单 / 提交缺变更情报，方便下次补上。
- 变更情报和代码说法不同时以代码为准，差异记 `inconsistencies`（`kind: note`）。

### 1.1 Jira 工单

- Jira 项目 key：先看 profile 的 `intel_sources.jira_project`（同时读 `jira_note`、`requirements_doc`，项目有特殊查法写在那里）；没配就看 device-qa 设置里的 `jira_projects.<项目>.key`；都没有就问用户。
- 先按版本查（用 jira MCP 的 `jira_search`）：
  ```
  project = <KEY> AND fixVersion = "<版本>" ORDER BY key
  ```
  查不到就换写法：版本号带前缀（`v1.0.7`）、用 `affectedVersion`、`labels`、`sprint`，或用 `summary ~ "<需求关键词>"` 搜。
- 每张相关工单读：描述、子任务、关联工单、附件（策划案、效果图）、评论里的范围变更。Bug 单也要看，它说明哪些行为被改了。
- 版本清单里的需求名比较笼统时（比如“关卡优化”），用工单把它拆成具体的规则点，例如“1~200 关步数下调 10%”“三星线改读配置表”。

### 1.2 策划案 / 需求文档

- 位置：`intel_sources.req_docs`、工单附件和链接、`version.json` 里的 `doc`、项目仓库 `docs/` 下按版本号或需求名搜。
- 记下每条规则的出处（文档路径 + 章节）和**文档最后修改时间**（文件提交时间 / 工单更新时间），和实现对不上时靠它判断谁更新（§2）。
- 找不到就照实写“需求文档：未找到”，不算待确认：期望按当前实现写。

### 1.3 代码改动

- 找上一个发版点：
  ```bash
  git tag --sort=-creatordate | head -20          # 按 intel_sources.release_tag 的命名规则挑上一个发版 tag
  git log --oneline --decorate -n 50 --first-parent
  ```
  没有 tag 的，用 release 分支的分叉点（`git merge-base HEAD origin/<上个 release 分支>`），或者提交信息里的版本号（`git log --grep "<上个版本>"`）。找到的发版点写进情报的 `doc`，并回填 §6。
- 看改动：
  ```bash
  git log --oneline <上个发版点>..HEAD
  git diff --stat <上个发版点>..HEAD -- <业务代码目录>
  ```
  按提交信息里的工单号、按目录把提交归到需求上；没有工单号的提交读 diff 判断。
- 代码改动确定“改了什么、怎么操作、怎么观察”（入口、UI 节点、GM、探针、`touches.members`），也是配置表之外期望的默认依据（`source: "impl"`，`ref` 到代码行）。
- 读 diff 时顺手找 `review` 信号：TODO / 临时 / debug 开关、像测试用的数值、写死的兜底值、计费点 / 价格 / 概率 / 奖励改动、同一规则两处写法不同。命中的只列事实、标 `review`，不自己判有意还是 bug。

### 1.4 配置表改动

```bash
git diff --stat <上个发版点>..HEAD -- <config_tables 产物目录> <源表目录>
```

- 对每张改动的表，逐行、逐字段比出新增、删除和改值，记成“表.字段：旧 → 新（行 Id）”。
- 新增的表或字段要查代码里有没有读它；没人读的标“代码未引用”，不写测试点。
- 产物和源表都改了才算改到位；只改了一边的，记进待确认清单。

### 1.5 移植功能：待确认项先回原作核实

需求说明写着「照搬 / 移植 / 复用自 <原作>」，或 profile 的 `intel_sources.port_sources` 里登记了原作的，属于**移植功能**。它的期望本来就是"和原作一样"，所以：

- 期望类字段、规则点在本项目的需求文档 / 配置表里找不到依据时，**不要直接丢给策划**，先去原作核实：
  - 原作的代码、配置表、策划案（`port_sources` 写了原作仓库路径 / 分支或 tag / 文档目录）；
  - 原作也接了 device-qa 的，直接读原作的情报：`feature_brief(<原作项目>, <功能>)`，原作里 `confirmed_by` 非空或 `basis=config` 的字段最可信；
  - 原作已上线的，可以用原作的实机证据（截图、日志、台账结论）。
- 核实到了：字段写 `source: "port"`，`ref` 写 `"<原作> <仓库路径:行 / 表.字段@行 / 情报 功能.字段>"`，`value` 写原作的值；对应用例的 `expect` 写 `from_port: {"ref": 同上}`。这些算**已解决**，不进待确认。
- 原作的写法是代码常量（不在配置表里）也可以算核实，`ref` 指到代码行，并在 `impl_note` 说明"原作代码常量"。
- 下列情况**仍然留给策划**，写进待确认：原作也查不到 / 原作自己就有歧义；本项目需求明确说了要改原作的规则；本项目的配置 / 代码和原作不一样（写进 `inconsistencies`，`kind: conflict`，三方之外再写一项 `port: "<原作的值> <出处>"`）。
- 原作的值**不能**覆盖本项目需求文档 / 配置表里已经写明的值：本项目有依据就用本项目的，和原作不同就记不一致。

## 2. 对齐：做一张“需求 → 改动”对照表

先在会话里列出这张表（或写进任务的 summary），确认没问题再写情报：

| 需求（version.json） | 工单 | 策划案 | 代码提交 / 文件 | 配置表改动 | 已有基础情报？ | 移植自（原作） | 规则点 |
|---|---|---|---|---|---|---|---|

对不上的情况不自己判对错，按下面的写法处理（是否进待确认看最后一列）：

| 现象 | 写法 | 进待确认？ |
|---|---|---|
| 文档 / 工单和实现说法不同，**文档早于**实现最后一次相关改动 | 文档过时：期望按实现写（`source: impl`），`inconsistencies` 记 `kind: doc_outdated`，两边说法和时间都写上 | 否 |
| 文档 / 工单和实现说法不同，**文档比实现新**，工单**还没关** | 可能没做完：`kind: conflict`，不写 `default` | 是，策划 |
| 文档 / 工单和实现说法不同，文档较新但工单**已关闭 / 已验收**（多半是文档没回填），且不涉及钱 / 奖励口径 | `kind: conflict` + `default: {choice: "code" 或 "config", why}`（schema §4.3） | 否，只知会（可否决） |
| 分不清先后 | `kind: note`，附两边出处和时间 | 否 |
| 实现自相矛盾、疑似测试残留、配置填了代码又写死 | `kind: impl_issue`，或在字段上标 `review`（`residue` / `self_conflict`） | 是，程序 |
| 钱 / 奖励 / 概率 / 限购口径 | 照实现写，标 `review`（`money`） | 是，策划 |
| 清单里有、工单有，代码和配置都没改 | “未找到实现，可能没做完或在别的仓库”，按需求写（`source: requirement`），用例标 `explore` | 是，策划 |
| 代码或配置改了，不属于任何需求 | “清单外改动”：列出提交和文件，请 QA 决定要不要加进版本清单 | 回报里单列，交 QA |
| 需求名太笼统 | 按工单和提交拆成规则点，写进该需求情报的 `doc` | 否 |
| 移植功能的期望本项目没有依据 | 先回原作核实（§1.5），核实到的写 `source: port`；原作查不到的按当前实现写 | 否（与原作不同又没说明要改的标 `port_diff`） |

## 3. 写情报

按 `SKILL.md` 第 6 步（“按版本生成”）的顺序：

1. 本需求改动或依赖、但还没有基础情报的老功能，先补基础情报；
2. 以 `feature_brief(project, 需求, version)` 的结果为底稿，写本版本的需求情报：`doc` 写清本版本改了什么，填好 `touches`；
3. 调 `feature_list(project, version, impact=true)` 做跨版本影响扫描，把受影响的老用例改写后收进来（`note` 的格式是固定的，见 `schema.md` §4.1）；
4. 逐份自检（`schema.md` §8）。

收集阶段写出来的都是草稿：每份版本需求情报写 `"stage": "draft"`。以实现为准的用例写 `from_impl`；期望还没定的用例照样写（让 QA 看得到要测什么），`expect` 里用 `from_field: "<期望字段名>"` 或 `from_resolution: "<不一致的 item>"` 指明它依赖哪个待确认项——策划确认或定夺后，用例的判据会自动升级，不用等定稿。

### 3.1 写完就能开测（测试时自校准）

正式测试会边测边校准（入口、造数、探针、观察点对不上就地修操作信息，缺能力的补 `needs` 转人工），不用再单独干跑。校准和确认互不等待——**草稿阶段就能开测**：有依据的用例照常判结论，
只有期望挂在待确认项上的用例（`pending_on`）先记观察。

## 4. 回报（收集阶段必须汇报待确认项）

`qa_job(op="finish", summary=…)` 的 summary，以及回给用户的话，都按这个结构写，**待确认项放在最前面、单独成节、逐条列**：

1. **待确认（共 N 项，清零后才能定稿）**：每条写——需求、字段名或不一致项、各方说法和出处、**为什么要人看**（`review.kind` / 不一致分类）、该谁确认。分组：
   - 交程序：疑似测试残留、实现自相矛盾（`review` residue / self_conflict、`kind=impl_issue`）
   - 交策划：钱和奖励口径、与原作不同、文档比实现新 / 工单没答复（`review` money / port_diff / pending_req、`kind=conflict`）、未找到实现的需求
   - 交 QA：清单外改动
   以实现为准的字段只报个数（“另有 N 个字段以实现为准”），不逐条列；`doc_outdated` 只报条数；写了默认结论的 `conflict` 单列一小节「已按默认结论处理（知会）」，
   每条一行；由变更情报直接确认的字段报个数和来源 id；缺变更情报的工单 / 提交列出来。
2. **移植功能回原作核实的**：逐条写核实了什么、原作出处；原作也查不到、已转进上面待确认的，写明原因
3. 本版本的需求 → 改动对照表（§2）
4. 每个需求写了哪份文件、用例按判据的分布（confirmed / config / port / impl / explore）、收进了哪些受影响的老用例
5. 补了哪些基础情报
6. 没把握、没写的部分

QA 在控制台「待确认」按负责人发给策划 / 程序（Jira 待确认单 / 飞书），答复后由 AI 回写（kind=confirm 任务）。说不清原需求的，答「以实现为准」即可结案（字段按当前实现确认、不一致以代码为准）；控制台也有「不一致全部以实现为准」一键结案（不含标了 review 的字段和 `impl_issue`）。

## 5. 定稿：待确认清零后出最终版

控制台的需求卡片显示「草稿（待确认 N）」；N 变成 0 后自动定稿，不用人点：草稿原样就是最终版的（没有改过值的字段，没有「以需求为准」的定夺，「其他」定夺没有用例用 `from_resolution` 引用）直接标 `final`，不建任务；否则：在「回写策划答复」任务里清零的，**由回写的 AI 在同一个任务里接着定稿**（`confirm_apply` 返回 `finalize_todo`，列出要改写的需求、原因 `rewrite` 和情报文件 `write_to`），不另建任务；人在控制台确认清零、或回写任务没改完的，才自动建「定稿情报与用例」任务（`qa_job` 的 kind=finalize）。定稿（无论在哪个任务里）只做这些：

1. 策划改过值的字段（带 `previous_value`）、定夺了的不一致（`resolution.choice` / `note`）：相关用例按最终期望重写 `expect` / `steps` / `observe`。定夺结论是"以配置 / 代码为准"的，期望取那一方并写明出处；需要改配置或代码才能对上的，用例照最终期望写，修好后再测。
2. 草稿阶段只因期望未定才写成 `explore` 的用例：期望能落到已确认字段 / 定夺 / 原作核实 / 实现基线 / 配置表上的，补 `from_field` / `from_resolution` / `from_port` / `from_impl` / `from_config`。
3. 被定夺作废的玩法：老用例 id 写进 `removes`，本版本草稿里对应的用例删掉；补草稿阶段因期望未定没写的用例。
4. **不改人的结论**：`confirmed_by`、`resolution`、字段 `value` 原样保留；不改基础说明书和其他版本的情报。
5. 写 `"stage": "final"`、`"finalized": "YYYY-MM-DD"`，按 `schema.md` §8 自检。

定稿时又冒出新的待确认项（新的不一致、改值后连带要确认的字段），**不要定稿**：保持 `draft`，把新项写进情报，finish 时 `status="failed"` 并逐条列出，回到收集阶段的确认流程。

## 6. 回填项目事实

本次查清楚的、下次还用得上的项目事实（Jira 项目 key、发版 tag 命名、策划案目录、配置表源表目录），如果 profile 里的 `intel_sources` 还没有，就补进去，并在回报里说明改了什么。这样下一个版本不用再查一遍。不要往 skill 里写项目专属的信息。

## 7. profile 里的 intel_sources

写在项目仓库 `Tools/device_qa/profiles/<项目>.json`：

```jsonc
"intel_sources": {
  "doc": "生成版本情报时去哪查需求和改动（feature-brief-draft skill 读）",
  "jira_project": "FOODF1",                       // Jira 项目 key
  "jira_version_field": "fixVersion",             // 按哪个字段查版本，默认 fixVersion
  "jira_version_format": "{version}",             // Jira 上版本名的写法，如 "v{version}"
  "release_tag": "release/{version}",             // 发版 tag 的命名，{version} 代表版本号；没有 tag 写分支规则
  "req_docs": ["docs/策划"],                      // 策划案 / 需求文档目录（相对项目根，也可以写外部链接）
  "config_sources": ["Configs/xlsx"],             // 配置表源表目录（产物目录见 config_tables）
  "code_roots": ["Assets/Scripts"],               // 业务代码目录（不写就用 feature_scan.code_roots）
  "port_sources": [                               // 移植功能的原作（§1.5），没有就不写
    {"from": "foodflow1", "repo": "../FoodFlow", "ref": "release/2.3.0", "device_qa_project": "foodflow1",
     "features": ["endless_gift", "triple_pack"], "docs": ["docs/策划"], "note": "经济系统三件套整体移植"}
  ]
}
```

另外两类写法：
- 需求不在 Jira 时（比如写在版本规划表里），加 `requirements_doc` 写清需求在哪、怎么按版本找；Jira 没建版本的，`jira_version_field` 留空，在 `jira_note` 写实际的查法（按创建时间、标题里的需求名、label）。
- 任何一项需要补充说明的，加一个同名的 `<字段>_note`。

全部是选填，只是给 AI 读的说明，device-qa 的代码不依赖它们。读到 `_note` / `requirements_doc` 时按里面写的查法走，优先于 §1 的默认查法。
