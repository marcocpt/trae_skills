---
name: wrt
description: 当 dd 系列工作流需要状态恢复、Gap Scan、Stage Gate、结构化询问、CI/UI 证据、测试位置、任务结案或项目历史检索时使用；通常由 Feature、Bug、Refactor、Bootstrap、Specs 工作流按需调用。
---

# DD 共享工作流运行时

## 目标

为长流程提供统一的 Preflight、状态、恢复、Gate、询问和宿主结束合同。调用方负责领域流程和质量标准；本 Skill 不编写需求、代码或测试，也不改变调用方的业务语义。

## 核心原则

1. Flexible entry, strict exit；
2. State is a checkpoint, repository evidence is truth；
3. Resolved facts are inherited, never re-asked；
4. Stage Gate is not Git Delivery Gate；
5. Review semantics stay fixed; execution cost follows risk；
6. Persist before transition；
7. Trae completion always ends with an explicit ASK；
8. No fresh evidence, no PASS/fixed/completed claim；
9. Canonical facts have one owner; derived views expire with their sources。

## 调用合同

调用方至少传递：

```yaml
workflow_type: feature-development
host: auto
invocation_mode: standalone
requested_entry: implementation
state_file: /absolute/or/resolvable/path
worktree_path: null
stage_graph: {}
required_exit_stages: []
artifact_hints: {}
resolved_decisions: []
delivery_policy: project-rules
tracking: null
```

`host=auto` 时按运行环境识别 Trae、Codex 或 other。只有宿主差异会阻塞执行且无法识别时才询问。

`tracking` 承载该工作流外部任务绑定尝试的结果，不只是"已绑定时的定位信息"：它同时表达已绑定外部任务（Issue 或 Devboard task）和"已尝试但未绑定"（含原因）。字段形状与枚举由 [task-tracking.md](references/task-tracking.md) 唯一拥有。

`invocation_mode` 决定会话所有权：

- `standalone`：本工作流拥有状态、最终摘要与 Host Close；
- `child`：复用父工作流环境和已解决事实，完成后返回结果，不执行 Host Close；
- `helper`：完成原子动作后立即返回调用方，不创建独立会话结束流程。

未显式传入时，只有直接响应用户目标的顶层编排器可推断为 `standalone`；被其他 Skill 调用时必须是 `child` 或 `helper`。禁止嵌套工作流重复 ASK “是否结束”。

首次进入或恢复时读取 [runtime-contract.md](references/runtime-contract.md) 的 Preflight、State、Recovery 和 Stage Contract。进入最终完成 Gate 时再读取其中的 Completion Receipt 与 Host Close；不要为普通阶段预加载整份 reference。

Stage 创建或消费规范文档、人审视图、弱模型执行包或验证证据时，读取 [artifact-contract.md](references/artifact-contract.md)；调用方只补领域检查，不复制通用字段和语义。

写入项目产物前是否需要用户 GO、GO 必须包含什么，按 [mutation-gate.md](references/mutation-gate.md) 判定：`bug-fix`、`feature-development` 与纯文档轻量路径必须遵守；速通流程（`bug-fast-track`／`feature-fast-track`）以唯一一次复述确认代替，不增加第二次询问。

任务结案时按 [artifact-lifecycle](references/artifact-lifecycle.md) §3.6 在既有持久任务入口留下简短记录；回答项目当前行为、修改原因或进度时按同文件 §3.7 定向检索。只读提问不启动开发流程，也不新建记忆库。

## Preflight

任何入口都先做轻量 Preflight：

1. 读取当前用户请求、适用的 `AGENTS.md` 和项目规则；
2. 检测 Git/worktree、宿主和可用能力；
3. 恢复状态；状态缺失或可疑时从仓库事实重建；存在 `tracking` 绑定时按 [task-tracking.md](references/task-tracking.md) 取定位元数据，工作流事实仍以仓库证据为准；
4. 记录 `requested_entry`，但不把它当成无条件跳步的起点；
5. 只扫描调用方声明的最小产物集合；
6. 标记产物为 `missing`、`partial`、`valid`、`stale` 或 `conflicting`；
7. 生成 `blocking_gaps`、`deferred_gaps` 和下一 Stage；
8. 只询问无法由状态、仓库或已批准文档回答的 blocker；
9. 首次写文件前确定并持久化工作环境，并按 [state](references/state.md) 的写入租约取得跨宿主唯一写者租约；取不到时保持只读或停止，不得静默并行写入；
10. 对以 Environment Gate 为绑定 Gate 的长流程工作流（`workflow_type` 为 `feature-development` 或 `bug-fix`），在 Environment Stage 完成执行环境识别、worktree 与分支确定之后、该 Stage 的 Gate 之前，必须完成一次绑定尝试：按 [task-tracking](references/task-tracking.md) §3 执行（绑定按该合同 provider 路由——需要建立首张绑定时，`provider=github` 创建并绑定一张 GitHub Issue，`provider=gitlab` 创建并绑定一张 GitLab Issue，`provider=devboard` 创建或复用并绑定一个 Devboard task（`task_id`）；复用还是创建由 §3 唯一规定），并把结果落盘；随后运行 `agents/validate-tracking-binding.py --state <state_file>`，非零退出即不得通过该 Stage 的 Gate。本条的适用范围就是这两类：另两个长流程工作流（`feature-fast-track`／`bug-fast-track`）的绑定 Gate 是 Intake Gate，由各自的 Skill 在 Intake 提供调用点，本条不代为声明；判定器本身对四类一视同仁。

纯查询或只读审查不创建工作流状态，也不询问 worktree。

## 状态与恢复

状态必须包含 `schema_version`、`workflow_id`、`workflow_type`、`status`、`host`、`owner`（人类负责人身份与执行权委托，见 [state](references/state.md)）、路径、当前 Stage、已完成 Stage、产物、决策和 gaps。

每个 Stage Gate 通过后立即原子写入。恢复时验证：

- 当前 worktree 与记录路径一致；
- 产物仍存在且状态未过期；
- 当前项目规则未与既有决策冲突；
- 当前 Stage 与提交、分支、CI、产物证据一致；
- `completed` 只作历史参考，不恢复为 active。

状态冲突时以仓库事实和已批准文档为准，修正状态后继续；不得机械相信过期字段，也不得因状态缺失默认从头开始。

## Stage Contract

调用方的每个 Stage 声明：

```yaml
requires: []
produces: []
gate: []
next: []
recovery_evidence: []
```

通用 Stage Gate：

1. 必需输入有效；
2. 产物存在且已验证；
3. blocking decisions 已解决；
4. 质量检查达到调用方标准；
5. 状态已持久化；
6. blocking issues 为零。

执行顺序由依赖与 Gap Scan 决定。新任务通常从入口 Stage 开始；恢复任务从第一个未满足 Gate 的 Stage 继续。不得为保持数字顺序重复已验证工作。

## 询问与执行预算

- 优先使用宿主可用的结构化 ASK；不可用时使用同义的简短选项；
- 一次只问一个阻塞决策；
- happy path 自动推进；
- 歧义、失败、冲突、破坏性分支或重大产品/架构变化才 ASK；
- null、取消或空输入视为未回答，必须重问；
- 子 Agent 不可用时在主线程完成相同检查，不降低检查语义；
- 审查按 [wrt/review-gate](../wrt/references/review-gate.md) 的 A/B/C 语义自检；命中高风险触发器时追加对应检查并按审查等级参数升级；检查范围和 CI 证据成本随之调整，但不删除验收条件或确定性验证；
- 升级到独立强审时，执行路径、角色合同与宿主能力按 [wrt/model-routing](references/model-routing.md) 路由。
- 用户要求当前弱模型通过 CLI 调用指定强模型安排任务、批量审查或直接小修复时，按 [gpt 协作分支](../gpt/references/strong-weak-collaboration.md) 编排，输入输出使用 [协作调用合同](references/strong-collaboration.md)；不把授权修复送入下面的旧只读 Router。
- Codex 解析到 `native-agent` 前，必须先通过 fail-closed 检查：从本 Skill 实际根目录运行 `agents/check-review-route.py`；provenance 与父 sandbox 判定细则见 [wrt/model-routing](references/model-routing.md)。
- Generic Review Backend Router v1 经 `agents/dispatch-review.py` 按 `agents/review-backends.yaml` + `agents/routing-policy.yaml` 单跳派发；派发前必须有冻结 baseline、确定性验证和外部授权/只读证据（`readonly_mode: none` 的裁决豁免后端不要求只读证据，但其轮次不得作为 CLOSED 依据，FR-MB-004 修订 2026-09-23）。`max_hops=1` 禁止 backend 再次路由，不直接选择 `codex-native`；MCP 是单次 review access mechanism，不是 workflow orchestrator，adapter 不得写工作树、提交、修复或关闭 finding。细则见 [wrt/model-routing](references/model-routing.md)。

## Workflow Gate 与 Delivery Gate

Workflow Gate 判断领域工作是否完成。Delivery Gate 处理 lint、test、commit、push、PR、merge 和 cleanup，优先级为：

1. 用户当前明确要求；
2. 项目规则；
3. 调用方 Git/CI Skill；
4. 安全默认。

Delivery 失败必须记录和处理，但不得倒推为已经验证的领域产物不存在。

内容批准只通过 Workflow Gate，不授权 Git 或外部动作。只有用户当前明确授权，或工作流开始时已明确采用的项目交付策略，才能执行相应动作；禁止时记录 `not-authorized`，未要求时记录 `not-required`。后续 Stage 确实依赖该动作时才在该边界阻塞，不能反向撤销已验证的内容批准。

## 中断与暂停

中断前原子记录当前 Stage、未完成动作、最近证据和下一安全动作。

- 保留环境：设置 `status=paused`，不得删除状态；
- 放弃或清理：先记录意图和清理目标，再执行可恢复检查；
- 外部操作进行中：先写 `*_in_progress=true`，成功后再清除或归档；
- 不得在 merge、push、cleanup 等动作成功前删除唯一恢复状态。

## 宿主结束合同

只有 `invocation_mode=standalone` 的会话所有者执行本节。`child/helper` 完成后向调用方返回 `status`、产物、证据、blocker 与下一建议动作，不输出宿主最终摘要、不执行 Host Close。

会话所有者完成所有 Workflow 与必需 Delivery Gate 后，先按 [artifact-lifecycle](references/artifact-lifecycle.md) §3.6 保全结案记录，再持久化 `status=completed`。若活动状态会随 worktree 清理而消失，必须先写 Completion Receipt。

Trae：

1. 禁止先输出最终摘要并直接结束；
2. 必须使用结构化 ASK，且只提供 `结束本次任务` / `还有其他任务`；
3. “还有其他任务”接收新任务，从新 Preflight 开始，不篡改已完成记录；
4. “结束本次任务”后输出最终摘要；
5. null 必须重问。

Codex：

- 正常交付最终摘要；
- 只有用户或项目规则明确要求时才追加结束确认。

未达到完成 Gate、处于 paused 或仍有 blocker 时，不得伪装成最终完成 ASK。

## 红线

- 状态不存在就默认从头执行；
- 重问已解决事实；
- 未持久化就跨 Stage；
- 用“最新 commit 不是当前产物”否定已通过的 Workflow Gate；
- 为省 token 删除质量检查或用户可见证据；
- child/helper 抢占父工作流的 Host Close；
- 在 Trae 完成后直接结束；
- 在外部动作成功前删除唯一状态。
