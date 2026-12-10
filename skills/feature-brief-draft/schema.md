# 测试情报字段格式（schema）

> 写任何情报文件前先读本文件，不要去翻 device-qa 的代码或别的版本的情报来倒推格式。
> 本文件与 device-qa 代码（`profile.py`、`impact.py`、`basemerge.py`、`jobs.py`）一致；格式改动时两边一起改。
> 样例：本目录 `example-base.json`（基础说明书）、`example-version.json`（版本需求情报）、`example-version-manifest.json`（版本清单），全部是虚构的。

## 1. 文件放哪

都在项目仓库 `Tools/device_qa/profiles/features/<项目>/` 下：

```
features/<项目>/
├── app_map.json                       # 全局导航（§7），新会话先读
├── <功能>.json                        # 基础说明书：描述“上一次发版时”的功能（§3）
└── versions/<版本>/
    ├── version.json                   # 版本清单：本版本有哪些需求（§6）
    └── <需求>.json                    # 本版本的需求情报（§5），格式同基础说明书再加几个版本字段
```

- 文件名 = `name` 字段，只能用字母、数字和 `_ . -`，不能以 `.` 开头；功能和需求一律用小写加下划线，如 `level_optimize`。
- 按版本测试时，某个需求用哪份情报（`feature_brief(project, 需求, version)` 的 `source` 说明取自哪份）：
  1. 本版本目录里的 `<需求>.json`（`kind=version`）；
  2. 否则用比本版本早、最近一次写过它的版本情报（`kind=inherit`）；如果基础说明书已经合入了那个版本或更新的改动，就用基础说明书；
  3. 否则用基础说明书（`kind=base`）；还没有就是“待生成”。

## 2. 字段的两种写法与判据（basis）

| 写法 | 示例 | basis |
|---|---|---|
| 对象形式（推荐） | `{"value": …, "source": "config\|impl\|port\|requirement\|device", "confirmed_by": "", "ref": "依据", "impl_note": "补充说明（文档出处、代码细节）", "review": {…}}` | `confirmed_by` 非空 → `confirmed`；否则 `source=config` 且有 `ref` → `config`；否则 `source=port` 且有 `ref` → `port`；否则 `source=impl` 且有 `ref` → `impl`；否则 → `unconfirmed` |
| 直接写值 | `"known_limits": ["…"]` | `plain`（按未确认对待） |

- `source` 填 `config`（配置表，`ref` 写 `表名.字段`，要定位到行时再写 where）、`impl`（**以当前实现为准**，`value` 写代码的实际行为、一句能直接当期望的话，`ref` 写 `代码文件:行`；需求文档 / 工单说法一致的出处补在 `impl_note`）、`port`（**移植功能**回原作核实过，`ref` 写 `"<原作> <仓库路径:行 / 表.字段@行 / 情报 功能.字段>"`，`value` 写原作的值，见 `version-intel-workflow.md` §1.5；本项目配置 / 实现有依据时不用它）、`requirement`（只有需求文档 / 工单写了、实现里找不到，`ref` 写文档路径和章节或工单号，会进待确认）、`device`（真机跑通过，只能用于 setup / 入口这类“怎么操作”的字段）。老情报里的 `code`（`value: null`）照旧算 `unconfirmed`，重写时改成 `impl`。
- **为什么默认以实现为准**：需求多是 AI 给的方案或从别的项目移植，策划再调配置，文档和 Jira 常是中间稿，最终效果以代码为准。`impl` 是回归口径：能判「与实现一致 / 不一致」，抓不出“需求本身理解错”，所以下面 `review` 那几类要标出来给人看。
- **`review`：必须有人看一眼的**。`{"reason": "为什么要看（只列事实）", "owner": "planner|dev|qa", "kind": "…"}`，带了它、没人确认的字段**无论 basis 都计入待确认**，按 `owner` 发给策划或程序（不写默认策划）。`kind`：

  | kind | 什么时候标 | 一般交给 |
  |---|---|---|
  | `residue` | 疑似测试残留 / 临时写法：TODO、debug 开关、像测试用的数值（活动 365 天、冷却 1 秒、门槛 0）、配置填了代码又写死兜底 | 程序 |
  | `money` | 价格、计费点 / productId、概率、限购、奖励发放口径（以实现为准也要过目） | 策划 |
  | `self_conflict` | 同一规则两处写法不同、客户端和服务端不一致 | 程序 |
  | `port_diff` | 移植功能和原作不一样，本项目又没说明要改 | 策划 |
  | `pending_req` | 文档 / 工单比实现新（可能还没做完），或工单里的问题没人答复 | 策划 |

  人确认后（`confirmed_by` 非空）不再计数；答「以实现为准」的照样写 `confirmed_by`，`confirm_note` 记「以实现为准」。
- 字段分两类，决定控制台「待确认」数：**操作类**（`docs`、`entry`、`setup`、`config_tables`、`observe_logs`、`known_limits`、`bi`，以及名字以 `_note` / `_ui` / `_doc` 结尾的、`source=device` 的）讲“怎么进、怎么造数、去哪看”，跑一遍用例就知道对不对，**不计入待确认**；其余字段都按**期望类**：basis 是 `unconfirmed` / `plain`，或带了 `review` 还没人确认的，计入待确认；`config` / `port` / `impl` 不计。所以别把操作信息写成新的自定义字段名，也别把期望写进操作类字段。
- `confirmed_by` 生成情报的 AI **永远留空**，只能由策划、程序或 QA 填（控制台「待确认」或回写任务按答复写入）。

## 3. 基础说明书顶层字段

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `name` | str | ✔ | 与文件名相同 |
| `title` | str | ✔ | 中文名 |
| `project` | str | ✔ | 项目 profile 名 |
| `status` | str | ✔ | AI 一律写 `"draft"` |
| `updated` | str | ✔ | `YYYY-MM-DD` |
| `doc` | str | ✔ | 一句话说明，加“由 AI 从配置表 / GM / 源码整理，待策划确认”；按当前代码补的基础情报要注明（见 SKILL.md） |
| `docs` | 对象 / 列表 | ✔ | 需求文档、工单链接；找不到写“需求文档：未找到”（不算待确认） |
| `entry` | 对象 | ✔ | `{value: {ui: "节点路径", gm: […], note: "节点路径请真机 ui_tree 核对"}, source: "code"}` |
| `in_level_ui` 等 | 对象 | | 其他界面节点，路径都以 `Root/…` 或项目实际的根节点开头 |
| `open_condition` / `rules` / `progress_rule` / `rewards` / `purchase` … | 对象 | 按功能 | **期望类**：按 §2 的规则取（配置表 → 原作 → 当前实现），要人看的标 `review`；名字可以按功能改得更贴切 |
| `config_tables` | 列表 | ✔ | `[{"table": "tbxxx", "key_fields": {"字段": "中文含义（待确认）"}}]`；多语言表的 key 是行 id，写进 `rows` 或测试点的 `where`，不要当字段 |
| `setup` | 对象 | ✔ | `value: [{"gm": ["分类", "C# 成员名", "值?"], "why": "…"}, {"time_shift_days": 1, "why": "…"}]`；GM 一律写 C# 成员名，不写面板上的显示名 |
| `probes` | 对象 | | `{"名字": {"reflect": "完整成员链"}}`，只读、没有副作用；写不出来就不写 |
| `observe_logs` | 列表 | | 能证明行为发生的日志原文片段 |
| `bi` | 对象 | | `value: [{"event": "…", "when": "…", "fields": {…}}]` |
| `known_limits` | 列表 | ✔ | 广告、内购、网络、分层、只在内存里的 GM 状态、服务器时间还是本地时钟等 |
| `inconsistencies` | 列表 | ✔ | §4.3，每条带 `kind` |
| `test_points` | 列表 | ✔ | §4.1 |
| `touches` | 对象 | 版本情报必填 | §4.2 |

没有内容的必填字段写空数组，并在 `doc` 或对应字段的 `impl_note` 里写明原因。

以下字段是**系统写的**，AI 不要写：`updated_in`、`history`（测试通过后合入基础说明书时由 `basemerge.py` 写入）、测试点的 `deprecated`。

## 4. 特殊字段

### 4.1 test_points

```jsonc
{
  "id": "lvopt_star_threshold",        // 全局唯一；版本情报的新用例用本需求的前缀
  "title": "三星分数线按配置表显示",
  "kind": "config_check",               // config_check | flow | ui | bi | explore
  "setup": [{"gm": ["[常用]关卡", "BeanLevelId", "<目标关卡>"], "why": "跳到目标关"}],
  "steps": ["进关", "qa_settle"],
  "observe": {"ui": "节点路径或名字", "probe": "探针名", "log": "日志片段", "bi": "事件名"},   // 至少写一项
  "expect": {
    "from_config": {"table": "tblevel", "where": {"Id": "<目标关卡>"}, "field": "Star3Score"},
    "relation": "分数 ≥ Star3Score 时得三星"          // 一句话说清表现应如何随这个值变化
  },                                     // 或 {"value": "…", "from_impl": {"ref": "Assets/Scripts/Level/StarCalc.cs:42"}}：以当前实现为准的期望
  "ref": "tblevel.Star3Score",
  "note": "比较方向（≥ 还是 >）待策划确认",
  "needs": ["kill_process"],            // 这条用例要用到的测试能力（见下），不需要特殊能力就不写
  "confirmed_by": ""
}
```

- **`needs`（测试能力）**：这条用例要用到、设备和项目不一定具备的能力。开测前工具把它和「设备连接方式 + 项目配置 `capabilities` 声明」比对，缺能力的用例**直接进人工清单**，AI 不执行，不再跑到一半才记受阻。能力名：
  `kill_process` 杀进程重进 / 冷启动、`offline` 断网 / 弱网、`iap` 内购支付（沙盒）、`ads` 广告真实填充、`fresh_account` 新号 / 重置新手引导、
  `build_variant` 需要另一种包（包内开关 / 资源不同）、`real_play` 真实对局 / 人工时序、`long_wait` 长时间等待、`second_device` 第二台设备 / 账号、
  `time_travel` 改时间（工具自带，一般不用写）、`manual` 其他只能人工。可带参数：`"build_variant:EndBoostMode=0"`、`"real_play:连败 3 局"`。
  一条用例只有一部分要特殊能力的，**拆成两条**：能自动测的一条、要特殊能力的一条。
- **`dryrun`**：校准标记（`{ok, at, job, issues, fixed}`，缺能力转人工时为 `{manual: true, …}`、不写 ok），正式测试（或老的干跑任务）自动写，**工具写，不要手写**。表示这条用例从入口到观察在真机上走不走得通。
- **`confirmed_from`**：沿用上一版确认时工具写的来源版本，不要手写。

- 判据（按顺序取第一个满足的）：
  - `confirmed_by` 非空 → `confirmed`；
  - `expect.from_config` 写了表和字段 → `config`；
  - `expect.from_port: {"ref": "<原作出处>"}`（移植功能回原作核实过） → `port`，判「与原作一致 / 不一致」；
  - `expect.from_resolution: "<不一致的 item>"`，且那条不一致已被策划定夺（有 `resolution`） → `confirmed`；
  - `expect.from_field: "<本说明书的期望字段名>"`，且那个字段已是 `confirmed` / `port` / `config` / `impl` → 跟它一级；
  - `expect.from_impl: {"ref": "代码文件:行"}`（`expect.value` 写代码的实际行为） → `impl`，判「与实现一致 / 不一致」；
  - 其余 → `explore`。
- 期望还在等确认的用例（草稿阶段）照样写，用 `from_field` / `from_resolution` 指明它依赖哪个待确认项：策划确认或定夺后判据自动升级。
- `<...>` 是执行时现算的占位（先读探针或配置表），不要把表里的具体数抄进期望。
- 只有代码依据的点：写成实现基线（`expect.value` + `from_impl`）。连代码都看不出“应该怎样”的（纯随机表现、依赖服务端数据）才写 `kind: "explore"`、`expect` 留空。
- 版本情报里由老用例改写来的：`note` 以“由 <原需求>/<原用例 id> 改写：<为什么受影响>”开头。**这句话系统会解析**（`basemerge.py` 的 `REWRITE_RE`）：测通后合入基础说明书时，同一需求的老用例会被新用例替换，别的需求的老用例会被标为废弃。所以格式必须一字不差：`由 需求名/用例id 改写`，需求名和用例 id 写英文名，不写中文标题；被改写的老用例**不要**再写进 `removes`。

### 4.2 touches（版本情报必填）

```jsonc
"touches": {
  "tables":   ["tblevel"],                       // 本需求改动 / 新增的配置表（config_tables 和用例里的表会自动并进来，可以不重复写）
  "ui":       ["Root/LevelPanel/StarBar"],       // 改动的 UI 节点路径（entry / in_level_ui / 用例里的路径自动并进来）
  "members":  ["Board.EndBoost"],                // 改动的「类型.成员」：只能靠你声明，探针只是读数，不算改动
  "keywords": ["三星分数线", "Star3Score"]        // 规则名、配置项名、实验名等
}
```

`feature_list(project, version, impact=true)` 拿它扫基础说明书和其他版本的情报，找出可能受影响的老用例。

### 4.3 inconsistencies

```jsonc
"inconsistencies": [{
  "item": "三星分数线",
  "requirement": {"value": "按关卡难度递增", "ref": "FOODF1-123"},
  "config": {"value": "全部关卡都是 3000", "ref": "tblevel.Star3Score"},
  "code": {"value": "读 Star3Score，没有按难度修正", "ref": "Assets/Scripts/Level/StarCalc.cs:42"},
  "kind": "conflict",
  "note": "只列事实，待策划定夺"
}]
```

只列事实，不判断哪边对。每一方可以写成 `{value, ref}`，也可以写一句带出处的字符串；某一方没有依据就写 `null`。

**每条必须写 `kind`**（分类决定交给谁；`conflict` 和 `impl_issue` 是阻塞类，计入控制台红色「不一致」、挡定稿）：

| kind | 什么时候用 | 交给谁 |
|---|---|---|
| `doc_outdated` | 文档 / 工单早于实现最后一次相关改动（`git log` 看提交时间），说法被后面的迭代改掉了：**以实现为准**，只备注两边说法 | 无，不阻塞 |
| `conflict` | 文档 / 工单比实现新（可能还没做完）、工单在问「要不要」还没答复、与原作不同又没说明要改 | 策划 |
| `impl_issue` | 实现自身的问题：自相矛盾（两处写法不同、前后端不一致）、疑似测试残留 / 临时写法、配置填了代码又写死兜底 | 程序 |
| `stale_doc` | 不一致的一方是 device-qa 自己的情报：基础说明书、`app_map`、老用例的口径被本版本改动作废了 | 工具自己（用例测通后随基础说明书合入更新） |
| `config_unused` | 配置表里有、代码不读的列 / 组 / 行，或配置数据形态异常（长度对不上等），和需求无关 | 程序 |
| `note` | 三方其实一致，只是配置表没有对应字段（常量写死在代码里），或只是补充背景 | 无，仅备注 |

- 三方一致的不要写成 `conflict`；一致又没有值得记的背景，干脆不写。
- 先后分不清的写 `note` 并附两边出处，不要默认写 `conflict`（没写 `kind` 的系统仍按 `conflict` 算，所以一定要写）。
- 某条要改交给别人时加 `owner: "planner|dev|qa"`。
- 阻塞类可以用「以实现为准」结案：`resolution.choice = "code"`，`note` 记「以实现为准」。
- **`conflict` 的默认结论**：文档 / 工单和实现说法不同，但对应工单已经关闭 / 已验收、或文档之后实现又迭代过——这类实际几乎都以仓库里现成的一方为准，
  不值得挡住流程。给它写 `"default": {"choice": "code" | "config", "why": "工单 FOODF1-123 已关闭，文档没回填"}`：
  **不计入待确认、不挡定稿**，依赖它的用例（`from_resolution`）判据直接升到实现基线 / 配置表；待确认清单里单列「已按默认结论处理」，策划不同意可以否决。
  不能写 `default` 的：文档比实现新**且**工单还没关（可能没做完）；涉及钱 / 奖励 / 概率口径的；`impl_issue`。拿不准就不写。要强制人看的加 `"hold": true`。

## 5. 版本需求情报（`versions/<版本>/<需求>.json`）

格式和基础说明书相同，另外有这些字段：

| 字段 | 谁写 | 说明 |
|---|---|---|
| `doc` | AI | **写明本版本改了什么**：“1.0.7：三星分数线改为读 tblevel.Star3Score；删除旧的步数奖励” |
| `docs` | AI | 本版本的需求来源：工单号、策划案章节 |
| `touches` | AI | 必填，§4.2 |
| `removes` | AI | 本版本删掉的玩法对应的老用例 id 列表（被改写的用例不用列，见 §4.1 改写规则）；这个需求的用例全部测通后，系统会把这些用例在基础说明书里标为废弃 |
| `carried_from` | 刷新任务 | 本版本没改动、只是按最新代码刷新的情报，写取自哪个版本（或 `"base"`），同时写 `refreshed: "YYYY-MM-DD"` |
| `generated_by_job` / `generated_for` | 生成任务 | **只写在顺带补出来的基础说明书里**：任务 id 和版本号 |
| `stage` | 生成 / 定稿任务 | `"draft"`：收集阶段写的草稿，还有待确认项（生成任务一律写这个）；`"final"`：待确认项清零后由定稿任务写（`version-intel-workflow.md` §5）。草稿阶段的需求默认不能建执行测试任务 |
| `finalized` / `finalized_by` | 定稿任务 / 自动定稿 | 定稿日期 `YYYY-MM-DD`；待确认清零后草稿原样就是最终版、由系统直接标定稿的，`finalized_by` 写明是自动定稿（定稿任务不用写） |
| `change_notes` | AI | 写这份情报时用到的变更情报 id 列表（开发时随代码提交的，见 `version-intel-workflow.md` §1.0） |
| `basis` | **工具自动写，不要手写 / 手改** | 这份情报和用例是按哪版配置表写的：`config_commit`（配置表截止提交，表目录最后一次改动的提交）、`content_sha1`（表内容摘要）、`tables_commit` / `project_commit`、`stamped_at`、`job`。生成 / 刷新 / 定稿任务收尾时自动标注（`version.json` 也写一份）；建执行测试任务时自动比对它的 `config_commit` 与当前配置表的 git 提交（不需要人确认），对不上就要刷新或重新生成；老情报没标注的从 git 历史推断 |

写法：以 `feature_brief(project, 需求, version)` 返回的那份情报为底稿，整份复制后只改本版本变化的规则、配置和用例。没改的字段原样保留，`confirmed_by` 不动。
`touches`、`carried_from`、`refreshed`、`version`、`removes`、`stage`、`finalized`、`finalized_by`、`basis` 不会合入基础说明书。

## 6. 版本清单（`versions/<版本>/version.json`）

```jsonc
{
  "version": "1.0.7",
  "title": "关卡优化 + 活动本地化",
  "status": "developing",               // planning | developing | testing | tested | released
  "release_date": "2026-12-20",
  "doc": "本版本的背景、需求来源（Jira 版本链接 / 策划案路径）",
  "requirements": [
    {"name": "level_optimize", "title": "关卡优化", "jira": "FOODF1-123", "owner": "策划某某", "note": "范围：1~200 关星级线与步数", "doc": "策划案路径#章节"}
  ]
}
```

版本清单一般由 QA 在控制台建，AI 不负责新建。生成情报时发现清单里的需求和实际改动对不上（缺需求、需求名太笼统、实际没有改动），按 `version-intel-workflow.md` §4 列成待确认项，不要自己改清单。

## 7. app_map.json

| 字段 | 内容 |
|---|---|
| `screens` | 界面名（与 `ui_state` 返回的一致）、中文名、层（主界面 / 面板 / 弹窗）、怎么打开、怎么关 |
| `hall_entries` | 主界面入口：节点路径 → 功能 → 出现条件引用的配置表字段 |
| `gm_categories` | 每个 GM 分类的用途、常用成员名；**会退出进程或不可逆的项单独警告** |
| `probes` | 通用只读探针（项目配置里没有的） |
| `common_setup` | 常用造数：回到干净主界面、跳到第 N 关、加货币、完成引导、改时间跨天、新账号 |
| `feature_index` | 功能名 → 中文名 → 说明书文件名（还没有说明书的也列上并标明） |
| `config_table_index` | 配置表 → 用途 → 归属功能；代码没读的标“代码未引用” |
| `test_points` | 全局冒烟 5~8 条 |

字段同样用 `{value, source, confirmed_by, ref}` 形式。

## 8. 写完自检

```bash
cd <项目仓库>
# 基础说明书
python3 -c "import sys;sys.path.insert(0,'<device-qa>');import profile as P;f=P.load_feature('<项目>','<功能>');print(f['source'],f['test_point_basis'],f['config_warnings'])"
# 版本需求情报（多一个版本号参数）
python3 -c "import sys;sys.path.insert(0,'<device-qa>');import profile as P;f=P.load_feature('<项目>','<需求>','<版本>');print(f['source'],f['test_point_basis'],f['config_warnings'])"
```

也可以直接调 MCP 的 `feature_brief(project, 名字, version)` 看同样的结果。

`config_warnings` 必须为空；`source.kind` 应当是你预期的那一级（版本情报是 `version`）。
