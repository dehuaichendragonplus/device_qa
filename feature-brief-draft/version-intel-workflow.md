# 版本情报收集流程（version-intel-workflow）

> 用于“给某个版本生成需求情报”：控制台「版本测试」里的「让 AI 生成情报」任务（`qa_job` 的 kind=brief），或者用户说“给 1.0.7 准备测试情报 / 出用例”。
> 目的是先弄清**这个版本到底改了什么、每项改动属于哪个需求**，再动笔写情报。不要边写边猜。
> 字段格式见本目录 `schema.md`；写单份情报的规则见 `SKILL.md`。

## 0. 先读这些，再动手

| 读什么 | 从哪来 | 拿到什么 |
|---|---|---|
| 任务详情 | `qa_job(op="get")` 或任务返回 | `groups[]`（需求、`write_to`、`base`）、`base_dir`、`base_features`、`version_info` |
| 版本清单 | `features/<项目>/versions/<版本>/version.json` | 需求名、标题、工单号、负责人、范围说明 |
| 项目的情报来源配置 | 项目 profile 的 `intel_sources`（格式见 §6） | Jira 项目 key、发版 tag 怎么命名、策划案目录、配置表源表目录 |
| 全局导航 | `features/<项目>/app_map.json` | 界面、GM 分类、通用探针、功能索引 |
| 上一个版本的情报 | 最近的 `versions/<老版本>/` | **只当格式和写法参考**，字段定义以 `schema.md` 为准 |

`intel_sources` 没配的，按 §1 的兜底办法查；查到后回填（§5）。

## 1. 收集：四路来源各查一遍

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
- 记下每条规则的出处（文档路径 + 章节），写情报的 `ref` 要用。
- 找不到就照实写“需求文档：未找到（待策划补链接）”，不要用代码顶替。

### 1.3 代码改动

- 找上一个发版点：
  ```bash
  git tag --sort=-creatordate | head -20          # 按 intel_sources.release_tag 的命名规则挑上一个发版 tag
  git log --oneline --decorate -n 50 --first-parent
  ```
  没有 tag 的，用 release 分支的分叉点（`git merge-base HEAD origin/<上个 release 分支>`），或者提交信息里的版本号（`git log --grep "<上个版本>"`）。找到的发版点写进情报的 `doc`，并回填 §5。
- 看改动：
  ```bash
  git log --oneline <上个发版点>..HEAD
  git diff --stat <上个发版点>..HEAD -- <业务代码目录>
  ```
  按提交信息里的工单号、按目录把提交归到需求上；没有工单号的提交读 diff 判断。
- 代码改动只用来确定“改了什么、怎么操作、怎么观察”（入口、UI 节点、GM、探针、`touches.members`），**不能拿来当期望值**。

### 1.4 配置表改动

```bash
git diff --stat <上个发版点>..HEAD -- <config_tables 产物目录> <源表目录>
```

- 对每张改动的表，逐行、逐字段比出新增、删除和改值，记成“表.字段：旧 → 新（行 Id）”。
- 新增的表或字段要查代码里有没有读它；没人读的标“代码未引用”，不写测试点。
- 产物和源表都改了才算改到位；只改了一边的，记进待确认清单。

## 2. 对齐：做一张“需求 → 改动”对照表

先在会话里列出这张表（或写进任务的 summary），确认没问题再写情报：

| 需求（version.json） | 工单 | 策划案 | 代码提交 / 文件 | 配置表改动 | 已有基础情报？ | 规则点 |
|---|---|---|---|---|---|---|

对不上的情况一律不自己下结论，按下面的写法列为待确认：

| 现象 | 写法 |
|---|---|
| 清单里有、工单有，代码和配置都没改 | “未找到实现，可能没做完或在别的仓库”，仍然按需求写情报，用例标 `explore` |
| 代码或配置改了，不属于任何需求 | “清单外改动”：列出提交和文件，请 QA 决定要不要加进版本清单 |
| 需求名太笼统 | 按工单和提交拆成规则点，写进该需求情报的 `doc` |
| 工单、策划案、配置三方说法不同 | 写进该需求的 `inconsistencies`，只列事实，`kind` 按 schema.md §4.3 分类 |

## 3. 写情报

按 `SKILL.md` 第 6 步（“按版本生成”）的顺序：

1. 本需求改动或依赖、但还没有基础情报的老功能，先补基础情报；
2. 以 `feature_brief(project, 需求, version)` 的结果为底稿，写本版本的需求情报：`doc` 写清本版本改了什么，填好 `touches`；
3. 调 `feature_list(project, version, impact=true)` 做跨版本影响扫描，把受影响的老用例改写后收进来（`note` 的格式是固定的，见 `schema.md` §4.1）；
4. 逐份自检（`schema.md` §8）。

## 4. 回报

`qa_job(op="finish", summary=…)` 的 summary，以及回给用户的话，都按这个结构写：

1. 本版本的需求 → 改动对照表（§2）
2. 每个需求写了哪份文件、用例按判据的分布（confirmed / config / explore）、收进了哪些受影响的老用例
3. 补了哪些基础情报
4. **待确认**：
   - 清单外改动、未找到实现的需求
   - 等策划确认的期望字段（逐条列）
   - 三方不一致
5. 没把握、没写的部分

## 5. 回填项目事实

本次查清楚的、下次还用得上的项目事实（Jira 项目 key、发版 tag 命名、策划案目录、配置表源表目录），如果 profile 里的 `intel_sources` 还没有，就补进去，并在回报里说明改了什么。这样下一个版本不用再查一遍。不要往 skill 里写项目专属的信息。

## 6. profile 里的 intel_sources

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
  "code_roots": ["Assets/Scripts"]                // 业务代码目录（不写就用 feature_scan.code_roots）
}
```

另外两类写法：
- 需求不在 Jira 时（比如写在版本规划表里），加 `requirements_doc` 写清需求在哪、怎么按版本找；Jira 没建版本的，`jira_version_field` 留空，在 `jira_note` 写实际的查法（按创建时间、标题里的需求名、label）。
- 任何一项需要补充说明的，加一个同名的 `<字段>_note`。

全部是选填，只是给 AI 读的说明，device-qa 的代码不依赖它们。读到 `_note` / `requirements_doc` 时按里面写的查法走，优先于 §1 的默认查法。
