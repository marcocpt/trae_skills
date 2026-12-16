# 外部任务绑定与投影

本文件唯一拥有"工作流 ↔ 外部任务系统"的绑定、投影与写回语义，以及 `tracking` 子对象的字段形状与枚举词表。`runtime-contract.md` 只出现 `tracking` 字段名与属主链接，不复制本文件规则。

按需读取：绑定任务、写 checkpoint、跨机器恢复、同步看板时读取。

## 1. 定位

外部任务系统（支持 GitHub Issue、GitLab Issue 与 Devboard task 三个 provider）是**跨设备任务索引、人类看板卡片和恢复定位入口**。

它不是：

- 不是工作流状态；
- 不是 Gate、CI、Git 或 artifact 证据；
- 不是跨机器互斥锁（§9.3 只做接管冲突检测）。

事实源仍是 Git、已批准文档和 CI 结果。

### 1.1 两类数据的边界

| 类别 | 内容 | Issue → runtime |
|---|---|---|
| 定位元数据 | `repository`、`issue_number`、`workflow_id`、branch、source checkpoint ref | **允许**，只作定位输入 |
| 工作流事实 | Stage、Gate 结论、`candidate_sha`、CI 结论、产物有效性、完成结论 | **禁止**，只能由仓库证据重建 |

**Issue 可以告诉你去哪找，不可以告诉你已经 PASS 了什么。**

`provider=devboard` 时同一边界适用于任务记录：`task_id`、`project_id`、`dataset` 与检查点只提供定位；Stage、Gate、完成结论不得取自任务文案、状态字段或看板列。

## 2. 状态字段

`tracking` 是可选字段，写在共享 runtime state 中。字段形状与枚举词表由本文件拥有：

```yaml
tracking:
  provider: github | gitlab | devboard   # 受支持 provider；扩展新 provider 必须在本文件登记
  repository: owner/repo        # provider=github 或 gitlab 时必填（GitLab 为 group/project 路径）
  issue_number: 286             # provider=github 或 gitlab 时必填；provider=devboard 时不得用它承载 task_id
  dataset: null                 # provider=devboard 时必填：数据集定位，不含令牌或其他秘密
  project_id: null              # provider=devboard 时必填
  task_id: null                 # provider=devboard 时必填
  sync: synced                  # synced | not-synced | not-authorized | disabled
  sync_reason: null             # 最近一次非 synced 的最小原因，供恢复判断是否重试
  pending_checkpoint: null      # {checkpoint_id, digest, prepared_at}；远端动作前先落盘
  last_checkpoint_ref: null     # 已确认投递的远端检查点标识（GitHub/GitLab 为评论/note；Devboard 为 checkpoint 记录）
```

`provider` 的取值只有 `github`、`gitlab` 与 `devboard`，扩展新 provider 必须在本文件登记。provider 由用户当前明确选择或项目政策决定（§8 的三个 policy 模板），**不自动探测**；已有绑定按记录中的 provider 复用，不因项目政策改变而迁移。

### 2.1 三种 provider 的定位与绑定

- `provider=github`：定位字段是 `repository` + `issue_number`，绑定成立要求两者有效；
- `provider=gitlab`：定位字段是 `repository` + `issue_number`（`repository` 为 GitLab 项目路径，如 `group/project`；`issue_number` 为 issue iid），绑定成立要求两者有效；GitLab 与 GitHub 共用 Issue 路径语义，仅 transport 与身份信任边界按 §6.1、§11 替换；
- `provider=devboard`：定位字段是 `dataset` + `project_id` + `task_id`，绑定成立要求三者全部非空。`dataset` 是协调服务的数据集标识（如 `central:<scope>` 或 `github-decentralized:<owner/repo>#<branch>`），只写稳定标识，不写令牌、会话秘密或本机绝对路径；
- **`task_id` 不得填进 `issue_number`**，`issue_number` 也不得充当 Devboard 绑定；两个字段只按记录声明的 `provider` 解释。未知 provider 或 provider 与定位字段不匹配时，该记录不是有效绑定；
- `sync` / `sync_reason` / `pending_checkpoint` / `last_checkpoint_ref` 在三个 provider 下复用同一语义（§4、§6），不新增第二套状态字段。

约束：

- 对 `feature-development`、`feature-fast-track`、`bug-fix` 与 `bug-fast-track`（下称**四类长流程工作流**；两个速通工作流与 Feature/Bug 对等）：`tracking` 缺失或 `null` 表示**从未尝试**；对象存在但 `issue_number` 为 `null` 表示**已完成绑定尝试但未形成绑定**（授权条件不满足、创建失败或对账失败，见 §3.1 与 §4）；`provider=devboard` 的未绑定判据同构——对象存在但 `task_id` 为 `null`。**本合同生效前**持久化的 state 里的缺失/`null` 属第三种含义——历史未分类，按 §3.2 迁移，**不得直接当作从未尝试**。三者都**不得阻塞任何 Workflow Gate**，也不得因此 ASK；
- **上述四类工作流的新旧 null 机械判别式**：以 state 的 `schema_version` 判定——`>= 2` 的 `null` 是"从未尝试"（本合同语义）；`< 2`（含缺失、按 schema 0 兼容读取）的 `null` 是历史未分类，走 §3.2。恢复器不得靠推断工作流阶段来猜版本；
- `boot`（workflow type `project-bootstrap`）**不使用上述三态判别**，其 `tracking` 语义按 §12 与 [state.md](state.md) 保持不变（缺失或 `null` 仍按未绑定读取，不走 §3.2 迁移）；上面的"已尝试未绑定"变体同样只适用于上述两类工作流；
- 已尝试未绑定时必须写出该对象：填 `sync` 与 `sync_reason`（必要时 `provider` / `repository`，无法推导时允许为 `null`），`issue_number` / `last_checkpoint_ref` 保持 `null`；`provider=devboard` 时同样允许 `dataset` / `project_id` 无法推导时为 `null`，`task_id` 与 `last_checkpoint_ref` 保持 `null`；对象存在时 `provider` 若非 `null` 必须是受支持值。这样"尝试并记录"在状态层可表示，不依赖把失败塞进 `tracking: null`；
- 对四类长流程工作流，**worktree 与分支确定之后、该工作流对应的绑定 Gate 之前**（Feature/Bug 为 Environment Gate；两个速通工作流为 Intake Gate）**必须已完成一次 tracking 绑定尝试并把结果落盘**：已绑定一张 Issue，或已按 §4 记 `sync` 与 `sync_reason`；**未尝试且未记录就通过 Gate 属违规**（§13）。这里的硬约束是"必须尝试并记录"，不是"绑定必须成功"。默认动作是新建 Issue（§3、§3.1）。`boot` **第一阶段**不在此约束内（见 §12）；
- `sync` 四种语义互不混用：

| 取值 | 含义 | 后续 |
|---|---|---|
| `synced` | 最近一次写回成功 | 正常 |
| `not-synced` | 最近一次**尝试或写回**失败（**可能尚未绑定**：含远端不可达、创建结果不确定、多匹配歧义、Issue 不存在、remote 无法解析、provider 不可用） | 继续推进；**是否重试及允许重试的动作以 §4 对应 `sync_reason` 为准** |
| `not-authorized` | 当前动作没有有效授权（项目未授权该远端动作，或用户明确拒绝该动作） | 跳过该远端动作并继续，授权条件发生变化前不重试 |
| `disabled` | 用户明确关闭投影 | 不再尝试写回 |

- `sync_reason` 只记最小原因（如 `remote-unresolvable` / `issue-missing` / `no-policy` / `no-issue-capable-remote` / `dataset-unresolvable` / `task-missing` / `provider-unavailable` / `user-declined` / `binding-ambiguous` / `create-outcome-unknown` / `legacy-tracking-unknown`），不是 Gate 证据；
- `pending_checkpoint` 用于 crash-safe 防重（见 §6.3），`last_checkpoint_ref` 只记已确认投递的远端检查点（GitHub 为评论，Devboard 为 checkpoint 记录），两者都不是 Gate 证据；
- 派生视图（看板列名、当前执行者、Issue 里的"当前阶段"）**一律不写入 state**。

## 3. 绑定规则

- 绑定时机：worktree 与分支确定之后、该工作流对应的绑定 Gate 之前——Feature/Bug 在 Environment Stage，两个速通工作流在 Intake Stage；
- **provider 路由**：`provider=github` 与 `provider=gitlab` 执行 Issue 路径（GitLab 项目路径 + issue iid；transport 见 §11），`provider=devboard` 执行 task_id 路径；三条路径共享本文件的绑定时机、幂等、失败矩阵与写回语义，不另建状态系统；
- **默认动作是新建**：四类长流程工作流在没有既有绑定 Issue 时，必须在对应绑定 Gate 前创建一张并绑定；`provider=devboard` 在没有既有 `task_id` 时，必须在同一 `dataset` / `project_id` 内创建或复用恰好一个 task。创建前先按 §3.1 对账，新建属窄范围常设授权（范围与禁止项见 §8.1）；
- 新建时按 §5 骨架填写标题与稳定信息正文（含 `Workflow ID` 行），**禁止写入 worktree 绝对路径**；创建后必须在本轮摘要或 checkpoint 中报告 Issue 号；`provider=devboard` 报告 `task_id`；
- **只有已绑定**（`issue_number` 非 `null`）的 `tracking` 才复用并校验 `repository` / `issue_number`，不重建；对象存在但 `issue_number` 为 `null` 属已尝试未绑定（§2），按 §3.1 与 §4 的对应原因恢复，**不得当成既有绑定而跳过对账**；`provider=devboard` 以 `task_id` 非 `null` 且 `dataset` / `project_id` 齐全为已绑定判据，缺一即按未绑定处理；
- `repository` 由当前仓库 remote 推导，不由模型猜测；推不出来时记 `sync=not-synced` + `sync_reason=remote-unresolvable`，继续推进；`dataset` / `project_id` 由用户选择或项目政策确定，不靠目录名猜测，推不出来时记 `not-synced` + `sync_reason=dataset-unresolvable`；
- 一张 Issue 或一个 `task_id` 对应一个可独立调度的工作单元：一个分支、一个 worktree、一个 workflow；
- 同一 branch/worktree 上连续开发的多个 Phase **不拆成多张 Issue**，也不另开第二个 `task_id`；
- 需要独立 worktree、独立 Agent、独立 branch、独立完成或阻塞时，才用 Sub-Issue 或新的 Devboard task；
- 绑定后在 Issue 正文 Workflow 节写入 `Workflow ID`——它是关闭防线（§6.5）与远端选取（§6.1 第 3 条）识别绑定的唯一远端来源；合同前旧卡缺失该行时，防线 fail-safe 跳过。`provider=devboard` 时 `Workflow ID` 写入任务描述或首个 checkpoint，供对账定位；
- **项目显式选择 Devboard 后，不再默认创建第二张 tracking Issue**：`provider=devboard` 的绑定只建立 `task_id`，不再为同一工作流默认开 Issue；只有额外明确选择时才投影到 Issue（§8.2）；
- **既有 `provider=github` / `provider=gitlab` 绑定只读恢复**：不自动重建为 Devboard 任务、不自动关闭 Issue、不跨 GitHub/GitLab 互相迁移；恢复方按记录中的 provider 取定位元数据，项目改用 Devboard 只影响新的绑定。

### 3.1 创建的幂等与崩溃恢复

创建远端任务记录是自动尝试的远端副作用（GitHub / GitLab 为 Issue，Devboard 为 task），崩溃或响应丢失会让本地 state 可能尚未记录有效绑定。为避免同一 workflow 出现第二张 Issue 或第二个 `task_id` 账本，恢复时按固定顺序处理：

1. **先对账再创建**：创建前按 `Workflow ID`（§3 末条）检索本仓库已有 Issue；命中**唯一且可信**的匹配即直接绑定，不新建。可信判定沿用 §6.1 的来源信任原则——`Workflow ID` 与本 workflow 完全一致、该 Issue 未被其他 workflow 绑定，且作者关联在 §6.1 的 association 信任边界内（公开仓库里第三方预先创建的同号 Issue 因此不被自动绑定）。`provider=devboard` 时先按服务端 `request_id` 幂等键或 `Workflow ID` + `dataset` / `project_id` 查询已有 task，唯一匹配即复用。
2. **结果不确定时先查找、不盲目重试**：创建调用超时、响应丢失或进程崩溃后，恢复必须先按 `Workflow ID` 查证；**禁止跳过查证直接重试创建**。Devboard 先查任务列表或 `get_task_context`；不得静默重试开出第二账本。
3. **不确定后的零命中不等于未创建**：查证为零命中时，只有 provider 的**权威对账机制**或 provider 原生幂等键能证明首次创建未发生，才允许再次创建；否则记 `not-synced` + `sync_reason=create-outcome-unknown` 并继续工作流，**不得把普通搜索的零结果当作"远端没有创建"**。
4. **多匹配 fail-safe**：同一 `Workflow ID` 命中多张 Issue 或同一工作流命中多个 Devboard task 时不自动选择、不删除任何一个，记 `not-synced` + `sync_reason=binding-ambiguous`（§4），继续工作流；不把裁决当作 Environment Gate 的前置条件。
5. **先持久化再后续写**：取得 Issue 号或 `task_id` 后先原子写入 `tracking`，再进行 §6 checkpoint、§6.5 完成/关闭与 §10 投影。

### 3.2 旧 state 中 `tracking` 缺失或 `null` 的迁移

本合同把 `tracking: null` 的含义从"未绑定"收窄为"从未尝试"。收窄只对**本合同生效后**写入的 state 成立；历史 state 的 `null` 可能是"当年未强制、未授权、被用户拒绝、或创建失败但旧 schema 无法表达"，**不得反向解释成更强的事实**。

迁移规则：

1. **适用范围（机械判别）**：`schema_version` 缺失或 `< 2`、且恢复时 `tracking` 缺失或为 `null` 的 Feature / Bug 工作流（含已越过 Environment Gate 的）。判别只依据 `schema_version`，不依据 `current_stage` 或其他字段推断。
2. **不解释为从未尝试**：把该情形分类为历史未分类，并按 §4 记 `not-synced` + `sync_reason=legacy-tracking-unknown`（`legacy-tracking-unknown` 只是 `sync_reason` 取值，不是新增状态字段或枚举）。
3. **只读对账优先**：恢复时**仅执行 §3.1 规则 1 中的只读检索与可信匹配部分**（按 `Workflow ID` 检索），**不得进入 §3.1 的创建动作**，也**不得仅凭旧 `tracking=null` 自动创建 Issue**，或以新选定的 Devboard provider 自动创建 task。本节只覆盖历史 GitHub 绑定/未分类 `null`；Devboard 是本合同新增 provider，不存在更早的 Devboard 记录。
4. **零命中后仍不得创建**：对账零命中时保持 `legacy-tracking-unknown` 并继续 Workflow（零命中不证明未创建，见 §3.1 规则 3）。**§8.1 的常设授权与 §3 的"默认动作是新建"都不足以从该状态触发创建**——历史 `null` 可能正是"用户当年拒绝创建"，常设授权无法消除这份不确定性。解除条件只能是新的显式事实：当前用户明确要求创建，或项目政策明确解除该状态；满足其一后才按 §8.1 进入创建流程（包括 Devboard task 创建）。
5. **迁移后按当前模型持久化并升版**：对账完成后把结果按当前 §2 / §4 重新落盘（绑定成功记 Issue 号或 `task_id`，否则记对应 `sync` / `sync_reason`），并把 `schema_version` 升为 `2`——否则实现可能只写新的 `tracking` 对象却保留旧版本号，让下一次恢复继续按 legacy 分支判断。使后续恢复不再依赖本节。

## 4. 绑定失败矩阵

| 情形 | `sync` | `sync_reason` | 是否重试 | 是否 ASK | 是否允许 workflow 继续 |
|---|---|---|---|---|---|
| 绑定有效 | `synced` | — | — | 否 | 是 |
| 远端不可达 / remote 无法解析 | `not-synced` | `remote-unresolvable` | 下一写回时机重试 | 否 | 是 |
| Issue 不存在或已转移 | `not-synced` | `issue-missing` | 否（需重新绑定） | 否 | 是 |
| Devboard 数据集或项目无法定位 | `not-synced` | `dataset-unresolvable` | 下一写回时机重试 | 否 | 是 |
| Devboard 任务不存在或已归档 | `not-synced` | `task-missing` | 否（需重新绑定） | 否 | 是 |
| 项目未授权 | `not-authorized` | `no-policy` | 否（授权条件变化后重新评估） | 否 | 是 |
| 用户明确要求不创建 Issue | `not-authorized` | `user-declined` | 否（授权条件变化后重新评估） | 否 | 是 |
| 同一 `Workflow ID` 命中多张 Issue | `not-synced` | `binding-ambiguous` | 否（需人工裁决绑定哪一张） | 否 | 是 |
| 创建结果不确定且无权威对账结论 | `not-synced` | `create-outcome-unknown` | 仅重试权威对账/确认；在权威证明首次创建未发生前**不得重试 create** | 否 | 是 |
| 旧 state 的 `tracking` 缺失或 `null`（历史未分类，见 §3.2） | `not-synced` | `legacy-tracking-unknown` | 否（仅只读对账；不得据旧 `null` 自动创建） | 否 | 是 |
| 无 Issue 能力的远端（remote 指向未登记的 provider） | `not-synced` | `no-issue-capable-remote` | 否（需改用既有绑定或换 provider） | 否 | 是 |
| 认证/权限不足或 provider 不可用 | `not-synced` | `provider-unavailable` | 下一写回时机重试 | 否 | 是 |
| 用户明确禁用 | `disabled` | — | 否 | 否 | 是 |

**任何一行都不得阻塞 Workflow Gate。**

## 5. 远端任务正文只放稳定信息

正文变化频率低，不随进度重写。`provider=github` 或 `provider=gitlab` 写入 Issue 正文；`provider=devboard` 写入任务的目标/描述字段，三者使用同一骨架：

```markdown
## Goal

<一段话>

## Workflow

Type: feature-development
Feature: F3.3
Workflow ID: feature-development-20261002T000000Z-f31

## Workspace

Branch: feature/F3.3-visual-region-split

## References

Requirements: ...
Design: ...
Plan: ...
```

**禁止写入 worktree 绝对路径。** 远端记录是跨机器的，路径换电脑即失效。worktree 路径由 branch 按 [git/worktree](../../git/references/worktree.md) 的布局推导。

## 6. 进度用 checkpoint

不重写正文，只在关键时机追加 checkpoint：`provider=github` 或 `provider=gitlab` 追加 Issue 评论 / note，`provider=devboard` 追加任务检查点（`append_checkpoint`）；字段与语义相同。

格式：

```text
<!-- dd-checkpoint:v1 -->

workflow_id: feature-development-20261002T000000Z-f31
workflow_type: feature-development
checkpoint_id: cp-20261002T093000Z-a1b2
host: codex
executor: Trae CN
stage: implementation
phase: 3
state_status: handoff-ready
remote: sha-reachable

Current:
Phase 3 实现已完成，Local Gate PASS，外审 R2 有 1 项 finding。

Next:
修复 R2-F-01 → targeted test → R3 review。

Branch:
feature/F3.3-visual-region-split

SHA:
abc12345

Blocker:
none

Taken over from:
none
```

字段规则：

- `host` 原样消费 [runtime-contract.md](runtime-contract.md) §2 的 canonical 取值，**本文件不重列词表**；
- `state_status` 原样消费 [runtime-contract.md](runtime-contract.md) §3 的 canonical status 取值，**本文件不重列词表**；
- `executor` 是**非 canonical 显示标签**（如 `Trae CN` / `WorkBuddy` / `OpenCode`）：只用于人读"这是哪个 App 做的"；**不参与 Gate 与恢复判定，不写入 runtime state**；恢复与判定的宿主依据仍是 canonical `host`；
- `phase` 只对 `feature-development` 有意义，其他工作流省略；
- `checkpoint_id` 本地生成、稳定，用于 crash-safe 防重与接管溯源；
- `remote` 取值 `sha-reachable` / `local-only`，由本文件拥有：`sha-reachable` 表示该 SHA 已在允许的远端 ref 上可达，`local-only` 表示工作内容仅在本机（未 push 或有未提交修改）；
- `SHA` 是本轮 checkpoint 对应的提交，不是 candidate SHA，也不等于 CI 证据；
- `Taken over from` 填上游宿主标识与**来源 checkpoint_id**，首轮填 `none`；
- `<!-- dd-checkpoint:v1 -->` 标记固定，供机械定位。

### 6.1 如何选最新 checkpoint（2026-10-02 真实 GitHub 探针冻结）

checkpoint 的读取与排序按 provider 分支；各路径共享本节字段语义与 malformed
判据，检查点只提供定位和恢复线索，**不提供 Workflow Gate PASS**：

| 环节 | GitHub / GitLab | Devboard |
|---|---|---|
| 任务定位 | repository + issue_number | dataset + project_id + task_id |
| checkpoint 读取 | GitHub Issue 评论接口 / GitLab Issue notes 接口 | Devboard 任务检查点读取（`get_task_context` 的检查点读面） |
| 最新记录选择 | 下述 comment id / note id 规则 | **服务端确认的检查点顺序与身份**（按服务端返回的检查点序取最新，不以本地时间或 marker 顺序重排） |
| 丢响应查重 | checkpoint_id / digest（§6.3） | 同一 checkpoint_id / digest，按服务端权威结果对账 |
| 读取失败 | 保守记录失败 | 同样保守失败，不推测最新状态 |

不得只按"全文最后一次 marker"。GitHub 路径选取算法（探针证据与完整脚本：
`docs/AI/task-tracking-projection-evidence/L02-checkpoint-probe.md`）：

> 机械实现（canonical）：[checkpoint_select.py](../scripts/checkpoint_select.py)——本节文字拥有语义，该脚本是其唯一运行时实现，须与本节一致并由合同测试固定；探针脚本仅作取证证据。

1. `GET /repos/{owner}/{repo}/issues/{n}/comments?per_page=100` 全量翻页（跟随 `Link: rel="next"`）。**禁用** `sort`/`direction` 与 `since`：该端点没有 sort/direction 参数（GitHub REST 合同：单 Issue 评论按 comment id 升序返回），`since` 按 `updated_at` 过滤（探针实测：会把早于游标创建但被编辑过的评论重新纳入）。
2. **完整必填字段校验**：body 以固定 marker `<!-- dd-checkpoint:v1 -->` 开头，且能解析出全部**恢复实际消费**的字段：`workflow_id`、`workflow_type`、`checkpoint_id`、`host`、`state_status`、`remote`、`Branch`、`SHA`。缺任一判 **malformed**（伪造/损坏），整条丢弃——只有 marker + workflow_id + checkpoint_id 的最小伪造不够格。
3. 按 `workflow_id == 当前工作流` 过滤；同一 Issue 上其他工作流的 checkpoint 不参与。
4. 同一 `checkpoint_id` 出现多条评论：取 comment id 最小者（首次投递）参与选取，其余按重复计数记录（与 §6.3 crash-safe 防重互补，不改变其先查重再投递的次序）。
5. 剩余评论取 **comment id 最大**者为最新 checkpoint（GitHub 合同：单 Issue 评论按 id 升序返回、comment id 全局唯一；探针实测 5/5 单调一致，id 序即创建序，`created_at` 秒级并列不作排序键）。保存该评论的 comment ref（comment id、html_url、created_at、updated_at）。
6. **编辑策略**：编辑不改 comment id 与 created_at（探针实测），故**排序键**稳定；但编辑可改变**评论资格**——改掉 marker 或任一必填字段 → malformed 丢弃，改 `checkpoint_id` → 视为新 checkpoint（交由步骤 4 防重）。checkpoint 评论约定 **append-only**：正文更正只允许追加，不得改写既有字段；恢复方每次抓取按上述规则**重新评估资格**，不缓存资格结论。
7. **机械可核计数**：每次选取必须输出 `fetched_total / marker_candidates / malformed / untrusted / after_workflow_filter / duplicates` 六个计数，防止解析失败被静默吞掉（探针当日曾因 jq 正则旗标误用出现 `parsed=0` 假象而无所察觉）。
8. **来源真实性（防线场景必选）**：checkpoint 评论作者采用 GitHub author association 白名单（`author_association` ∈ OWNER / COLLABORATOR / MEMBER）作为信任边界——该边界是**关联身份 allowlist，不等价于仓库写权限判定**；不可信来源（NONE / CONTRIBUTOR 等）整条丢弃并计 `untrusted`。guard 场景必选启用；工作流正常 checkpoint 由 owner 令牌发布，天然满足。迁入组织仓库或需真实权限判定时，须另行升级选取实现并重新取证。

`provider=gitlab` 时同一选取与 malformed 判据适用于 GitLab Issue notes：按 note id 单调递增排序（取最大者为最新、同 `checkpoint_id` 取最小者为首次投递），来源真实性以项目成员身份（OWNER / MAINTAINER / DEVELOPER）为信任边界；GitHub 探针证据不外推为 GitLab 实机证据，首次使用须按步骤 7 的同一组计数核对。

### 6.2 写回时机（只有这六个）

1. 创建或接管任务；
2. Stage 跨越（每个 Stage Gate 通过后）；
3. `blocking_gaps` 非空，即 BLOCKED；
4. `paused` / `handoff-ready` / 换 Agent / 换机器——**在释放写入租约之前**；
5. `status=completed`；
6. `status=abandoned` 处置（放弃任务）——写 `state_status=abandoned` 的 checkpoint，并按 §6.5 同步看板与关闭 Issue。

### 6.3 写回顺序（crash-safe）

```text
1. 原子持久化 checkpoint 源字段 + pending_checkpoint{checkpoint_id, digest, prepared_at}
2. 执行远端写回
3. 成功后保存 last_checkpoint_ref，清除 pending_checkpoint
4. 释放写入租约
5. 下游接管
```

恢复时若 `pending_checkpoint` 仍存在：先按 `checkpoint_id` / `digest` 查询远端是否已投递——已投递则只补 `last_checkpoint_ref`，清除 pending；确认未投递才重试。**重复评论次数为零。** `provider=devboard` 时同一查重对服务端执行：按 `checkpoint_id` / `digest` 读该任务的检查点，以**服务端权威结果**为准——命中即复用服务端记录的检查点身份补 ref，不重投；查询失败按 §6.4 保守失败，不推测最新状态。

该顺序镜像 runtime 对外部审查用 `client_request_id` 的"先准备、后提交、再确认"。

### 6.4 失败边界

- 普通写回失败：记 `sync=not-synced`，**Workflow 继续**，不回滚已通过 Gate；
- 跨 Agent / 跨机器 handoff 的 checkpoint 失败：**handoff 动作保持 pending**，不得宣称已移交；
- 二者不互相替代：写回失败绝不回滚 Gate，也绝不伪造成功移交。

### 6.5 Issue 关闭规则

关闭已绑定 Issue 只有**两个合法入口**：

1. Closure：`status=completed` 后，顺序固定——写最终 checkpoint（写回时机 5）→ 同步看板「完成」→ close；
2. `abandoned` 处置：写 `state_status=abandoned` 的 checkpoint（写回时机 6）→ 把对应卡片从看板移出（archive item）→ close。

除以上两个入口外不存在第三种合法关闭路径。工作流处于 `active` / `paused` / `handoff-ready` 期间**禁止关闭已绑定 Issue**；确需中途放弃，先走 `abandoned` 处置。外部（非本工作流会话）直接关闭已绑定 Issue 不产生任何投影语义——看板与恢复结论仍以最新 checkpoint 和 runtime state 为准（见 §1.1、§10）。恢复时若 runtime 已为 terminal 状态（completed / abandoned）而 Issue 仍 open，按最新 checkpoint 幂等补 close。既有 `provider=github` / `provider=gitlab` 绑定**不因改用 Devboard 自动关闭**：本节两个入口不变，项目改用 Devboard 只影响新的绑定。

可选机械防线（GitHub 专用模板）：目标项目安装**两个文件**——本模板复制到 `.github/workflows/dd-checkpoint-close-guard.yml`，canonical 选取脚本 [checkpoint_select.py](../scripts/checkpoint_select.py) 复制到目标仓库 `scripts/dd/checkpoint_select.py`（模板不含选取逻辑，避免第二套实现）。防线只做一件事：Issue 被关闭时，按 Issue 正文 `Workflow ID` 调用 §6.1 选取最新合法 checkpoint，其 `state_status` 非 completed / abandoned 则自动评论提醒并 reopen；正文缺失 `Workflow ID`（合同前旧卡）时 fail-safe 跳过，不做跨 workflow 判定。安装与否不改变任何 Gate。GitLab 项目不套用该 GitHub workflow 模板；GitLab Issue 关闭规则仍由本节两个合法入口约束。

## 7. checkpoint 不是证据

Issue 评论里写 `CI PASS` 不等于 `full_ci_run=PASS`。接管方必须按调用方合同重新核对 Run ID、Head SHA、Conclusion 与 `candidate_sha`。

[fdev](../../fdev/SKILL.md) 的候选不变量（`candidate_review.sha == full_spec_gap.sha == full_ci_run.head_sha == candidate_sha`）语义仍由其属主拥有，本文件不复制，也不因 Issue 内容放松。

仅 §1.1 的定位元数据可从 Issue 取用。

## 8. 授权

写 Issue 评论、改看板状态是远端外部动作，按 [runtime-contract.md](runtime-contract.md) §7，内容批准不构成外部动作授权。

因此由**目标项目的 `AGENTS.md` 一次性授权**，避免在每次 checkpoint 时反复 ASK。项目 `AGENTS.md` 增加：

```markdown
## GitHub task tracking policy

对于已绑定 tracking 的 Feature / Bug 工作流，允许 Agent 更新对应 GitHub Issue、
追加工作流 checkpoint 评论、同步看板状态列；关闭对应 Issue 仅限 §6.5 两个合法入口。

这些操作仅用于工作流状态投影，不构成 commit、push、PR、merge、CI 或发布授权。
```

项目采用 GitLab 作为 tracking provider 时，改用对应模板：

```markdown
## GitLab task tracking policy

对于已绑定 tracking 的 Feature / Bug 工作流，允许 Agent 更新对应 GitLab Issue、
追加工作流 checkpoint 评论（note）、同步看板状态列；关闭对应 Issue 仅限 §6.5 两个合法入口。

这些操作仅用于工作流状态投影，不构成 commit、push、MR、merge、CI 或发布授权。

若项目同时声明 GitLab Issues 为遗留问题的唯一事实来源，可在同一政策下增加：
新发现且不修的遗留项按项目约定创建或登记 Issue（索引文件只做入口），
已修复项关闭并附证据；该约定不扩大上述 Git 授权。
```

项目显式采用 Devboard 作为 tracking provider 时，改用对应模板：

```markdown
## Devboard task tracking policy

对于采用本政策的项目，Feature / Bug 工作流允许 Agent：

1. **首次绑定建单**：在指定 dataset 与 project 内，为本工作流**首次创建或复用恰好一个**
   Devboard task 并绑定（范围限本 dataset、本 project、本 Workflow ID；创建前先按 §3.1
   对账，重建/重试不豁免对账；每条记录只绑定一个 task_id，不另开第二账本）；
2. 写 checkpoint（`append_checkpoint`）并同步任务状态；
3. 更新该 workflow 绑定 task 的状态字段。

每条记录只绑定一个 task_id，不再默认创建第二张 tracking Issue。完成判定
（`request_task_completion` 的 git+CI 证据核验）、设备/权限管理、项目源码
commit/push/merge、CI 与发布不在本政策内。
```

额外约束：

- 项目 `AGENTS.md` 未写上述授权时，**只停止该远端 tracking 动作**，记 `sync=not-authorized`，**后续 Workflow Stage 继续**，不得静默执行，也不得停止工作流；
- 只有用户正在请求"完成跨机 handoff"这类本身依赖 checkpoint 的动作时，才可阻断"handoff 完成声明"。

### 8.1 创建 tracking Issue 的常设授权（窄范围）

四类长流程工作流**首次创建本工作流自己的那一张** tracking Issue，属本合同授予的窄范围常设授权；其授权来源与上限见 [runtime-contract.md](runtime-contract.md) §7，无需逐次 ASK。

授权范围**仅限**：

- 创建 1 张 Issue：标题 + §5 的稳定信息正文（含 `Workflow ID` 行）。

**不包含**，继续按上文项目政策或用户当前要求单独授权：

- checkpoint 评论、§6.5 关闭、§10 看板投影——这三类写操作沿用 §8 既有的项目 `AGENTS.md` 授权路径，本节不为它们授权；
- labels、milestone、assignees、创建后的标题或正文二次修改、open/reopen、关闭他人 Issue、对多 Issue 的批量变更；
- commit、push、PR、merge、force-push、发布等 Git 动作。

本节只授权"首次创建"这一个动作：重试创建（须先走 §3.1 对账）、复用既有绑定、评论、关闭与投影各自回到 §8 的既有授权路径。用户明确要求不创建 Issue 时按 §4 记 `not-authorized` + `user-declined`（授权条件变化后可重新评估）；只有用户明确关闭**全部** tracking 投影时才是 `disabled`。

### 8.2 显式的 Devboard→Issue 附加投影（例外，不是授权）

`provider=devboard` 的记录只有在**额外的明确选择**（项目政策或用户当次要求）下才允许
向 Issue 做附加投影；该投影必须有独立授权，validator 对该记录 PASS **不构成**创建
第二张 Issue 的授权；不改变 Devboard 作为主 provider 的绑定身份——定位与复用永远以
`dataset` / `project_id` / `task_id` 为准，`issue_number` 只作只读的附加引用；不得反向
演化为 GitHub 主绑定（GitHub 主绑定携带 devboard 任务定位属 §13 红线）。

## 9. 跨机器恢复与接管

tracking 绑定与任务租约是两回事：§2 的"tracking 失败不阻塞 Gate"只表示绑定尝试可以晚点成功，**不授予任何执行权**。provider=devboard 时，需要独占任务的实现写入必须先成功 `claim_task` 取得租约；tracking 失败或租约失败时**不得开始独占任务**，只能做只读分析、本地草案或记录 `sync` / `sync_reason`。任务租约在实际执行前另行验证（认领返回的 `lease_id` / `lease_epoch` 只来自真实服务响应），不把绑定或 Gate 通过当作租约。

### 9.1 恢复流程

```text
按 provider 读取最新 checkpoint（§6.1 的 provider 分支）：
  provider=github    → 读 Issue，按 marker + workflow_id 定位最新 checkpoint
  provider=gitlab    → 读 GitLab Issue notes，按 marker + workflow_id 定位最新 checkpoint
  provider=devboard  → 读绑定 task 的检查点（dataset/project_id/task_id），
                       按服务端确认的检查点序取最新
  → 只取定位元数据：branch / workflow_id / source checkpoint ref
  → 判断 remote 字段：sha-reachable 才可能跨机恢复工作内容
  → git fetch
  → 按 git 创建或定位 worktree
  → 从 Git / 文档 / CI 重建并验证 runtime state
  → 取得写入租约（provider=devboard 必须先成功 claim_task）
  → 从仓库证据推出 next_safe_action 并继续
```

读取失败（任一 provider）都保守记录失败：不推测最新 checkpoint，不把本地缓存当
远端事实；provider=devboard 且任务读面不可用时记 `sync=not-synced` 并按 §6.4
处理，不得改走 GitHub 路径充当替代事实源。

### 9.2 工作内容可达性（任务可发现 ≠ 工作内容可恢复）

- checkpoint 的 `remote=local-only` 时，该 checkpoint 明确为**仅定位，不可跨机恢复**，不得宣称 handoff-ready；
- 只有 `remote=sha-reachable` 且必要修改均已持久化，才可声明跨机 handoff ready；
- push 是否发生仍由原 delivery 授权边界决定，**tracking 不得扩大 push 授权**；
- Issue 只提供 branch locator。分支的私有 / 共享可见性与同步方式仍完全由 [git/branch](../../git/references/branch.md) 重判（`branch.<分支名>.agentShared` 未知即未知），不得因 Issue 上有该分支就推定为 shared。

### 9.3 接管规则（碰撞检测，不是互斥）

本文件**没有原子 compare-and-set 原语**，因此下述规则只能提供接管冲突检测，不提供互斥。文档不得宣称已解决跨机器互斥。

1. 正常接管只接受最新 checkpoint 的 `state_status=handoff-ready`；`active` 不得静默接管；
2. 接管声明必须绑定具体来源 `checkpoint_id`；
3. 同一来源 `checkpoint_id` 出现两个接管声明 → 判冲突并 BLOCKED，交用户裁决；
4. 旧宿主恢复后先检查是否出现更新的接管声明，若已被接管则**停止写入**；
5. 找不到上游 checkpoint，却发现其他宿主持有同一 workflow 痕迹 → BLOCKED 并询问，不得静默接管。

若将来要做真正的弱锁，必须先选定并验证具有原子条件更新能力的后端，再单独设计 lease / fencing token。

## 10. 看板投影

投影方向：runtime state → 看板（工作流事实）。禁止反向回写。

看板与 checkpoint 跟随 runtime state，**不跟随 Issue 的 open/closed 状态**：外部直接关闭已绑定 Issue 属于投影脱节，恢复时仍按 §6.1 选取最新 checkpoint 并以仓库证据为准；close 的合法时机见 §6.5。

列：

| 列 | 含义 |
|---|---|
| 待处理 | **external-only backlog state**：Issue 已建但尚未进入 workflow，此时 runtime 不存在，它不是任何 workflow stage 的投影 |
| 开发中 | 内容生产阶段 |
| 待验证 | 候选冻结与确认阶段 |
| 待收尾 | 交付与收尾阶段 |
| 完成 | runtime `status=completed` |

阶段映射（本表是本仓库唯一映射表）：

```text
feature-development
  intake / environment / specification / planning / implementation / documentation → 开发中
  final-candidate / confirmation                                                   → 待验证
  delivery / closure                                                              → 待收尾

bug-fix
  intake / environment / diagnosis-and-repair                → 开发中
  sync-and-ci / user-verification / documentation            → 待验证
  delivery / integration-and-closure                         → 待收尾

feature-fast-track
  intake / fast-implementation / smoke                       → 开发中
  backfill                                                   → 待验证
  closure                                                    → 待收尾

bug-fast-track
  intake / fast-fix / smoke                                  → 开发中
  backfill                                                   → 待验证
  closure                                                    → 待收尾

四类长流程工作流
  status=completed → 完成（优先于阶段映射）
```

**覆盖完备性要求**：四类长流程工作流的 canonical Stage 列表中，每个适用 Stage 必须恰好映射一次；新增 Stage 而映射未更新即视为合同违约（由合同测试机械校验）。

`status=abandoned` 的唯一看板处置：把对应卡片**从看板移出**（archive item），不得进入「完成」列，也不得留在原列。

阻塞表达：用 GitHub label `blocked`，因为阻塞与工作阶段正交，占用状态列会丢失被阻塞前所在 Stage；看板配置一个 `label:blocked` 过滤视图补足视觉显著性。`status=paused` **不等于阻塞**。

## 11. 传输层

核心语义不依赖具体传输方式。

```text
provider=github    优先：项目已配置的 GitHub connector / MCP；否则：gh CLI
provider=gitlab    优先：项目已配置的 GitLab connector / MCP；否则：GitLab REST API
                   （token 从项目约定位置/环境读取，禁止写入仓库、日志或聊天；
                   project id/path 由项目 AGENTS 或 docs/AI/ISSUES.md 提供，不靠目录名猜测）
provider=devboard  优先：Devboard MCP；否则：devboard CLI；只读查询可降级到
                   本机 HTTP（见 dvb 的 MCP→CLI→HTTP 顺序）；禁止绕过服务端
                   直接读 SQLite 或 board 仓文件充当事实源
```

不得把"必须支持某个 MCP"写进合同——那会让部分 Agent App 直接不可用。

## 12. 与相邻 Skill 的边界

| Skill | 拥有什么 | 本文件不做什么 |
|---|---|---|
| `wrt` | state schema、Stage Gate、Recovery、Host Close、`host` 与 `status` 的 canonical 取值 | 不改其语义，只加可选字段；不重列其枚举 |
| `git` | 分支模型、worktree 布局、私有/共享可见性与清理 | 不复制路径推导，不在 Issue 里存绝对路径，不推定分支可见性 |
| `boot`（workflow type `project-bootstrap`） | 项目治理与基础环境 | **第一阶段不自动创建、不自动绑定、不自动投影**；runtime schema 容忍 `tracking` 不等于默认覆盖；§2 的强制尝试约束与 §8.1 常设授权均不适用于 project-bootstrap 整个工作流；其第一阶段另明确不自动创建/绑定/投影 |
| `fft` / `bfix` | 速通与补齐的领域规则（含各自的绑定 Gate 位置） | 不改 `tracking` 语义、不复制 §4 词表；只在 Intake 提供 §3 调用点，并把绑定结果按 owner 合同落盘 |
| `brch` | 多 Agent 分支可见性、同步与集成门禁 | 不管分支集成，只管任务索引与恢复定位 |
| `later` | LATER 项的文件即 ID 体系 | **不改 LATER**。项目 AGENTS 声明 GitLab/GitHub Issues 为遗留问题唯一事实来源时，`later` 按项目约定登记 Issue 或索引（如 `docs/AI/ISSUES.md`），不新建平行 `docs/AI/later/`；否则 LATER 提升为开发任务时，Issue 正文引用 LATER 文件路径，不搬运内容 |

## 13. 红线

- 把 Issue 或 checkpoint 当作 Gate、CI、Git 或 artifact 证据；
- 把 `task_id` 写入 `issue_number`，或把 `issue_number` 当作 Devboard 绑定；
- 把工作流事实从 Issue 反向回写进 runtime state（定位元数据除外）；
- 用 Issue 承载 Stage / Gate / candidate SHA 的完整状态，制造第二事实源；
- 在 Issue 里写 worktree 绝对路径；
- 因 `tracking` 缺失、绑定失败、写回失败或未授权而阻塞 Workflow Gate；
- 对四类长流程工作流，既未尝试创建或绑定 tracking Issue、也未按 §4 记录 `sync` 与 `sync_reason`，就通过对应的绑定 Gate（硬约束是"必须尝试并记录"，不是"绑定必须成功"）；
- 未写 checkpoint 就释放写入租约并宣称已移交；写回失败却宣称 handoff 完成；
- 从 `state_status=active` 的 checkpoint 静默接管；
- 把接管冲突检测描述成"互斥锁"或"弱锁"；
- 在工作流 `active` / `paused` / `handoff-ready` 期间关闭已绑定 Issue，而不写 completed 或 abandoned checkpoint；
- 把外部关闭 Issue 当作工作流完成或完成依据；
- 把 `paused` 当成阻塞；
- 因 Issue 上存在某分支就推定其可见性或同步方式；
- 重列 runtime 已有的 `host` 或 `status` 枚举；
- 把看板投影授权或 §8.1 的 Issue 首次创建常设授权解释成 checkpoint、关闭、labels、commit、push、PR、merge、CI 或发布授权。
