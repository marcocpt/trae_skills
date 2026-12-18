---
name: todo
description: 用户发送 aaa（或说“同步待办/整理 ToDo/更新 issue/记到 issue”）时使用：把当前会话的任务、已完成项和需要人确认项整理成 ToDo 清单，按 git 远端仓库自动识别 GitHub/GitLab，创建或更新 Issue 并把映射记录下来。用户发送 bbb（或说“看当前分支 ToDo/查看待办列表”）时也使用：只读输出当前工作分支对应的 ToDo 列表。
---

# todo：会话任务同步到 Issue

## 适用与边界

- 适用：用户发 `aaa`，或明确说“同步待办 / 整理 ToDo / 更新 issue / 把待确认项记到 issue”时；用户发 `bbb`，或明确说“看当前分支 ToDo / 看未完成待办列表”时。
- 不适用：纯只读问答；用户要求修复/实现具体代码；单纯记录延后事项（用 `later`）。
- 授权：用户发送 `aaa` 即视为**明确授权**本次自动创建/更新 Issue（项目 `AGENTS.md` 另有更严限制时以项目规则为准）。

## 工作流

> 命令默认在 skill 根目录执行；在业务仓库里执行时把 `scripts/todo_sync.py` 换成 `<skill目录>/scripts/todo_sync.py`（各 Agent App 已软链到同一目录）。

1. **收集**：从当前会话提取任务项，归类为：已完成、进行中、阻塞、需要人确认、未开始。每条带证据（文件/命令/commit/验证结果）；待确认项写清问题、建议选项、需要谁确认。**待确认只收真正要人拍板、不拍板就卡住的事**（口径冲突、方案取舍、范围/权限变化）；已约定延后执行的项、按惯例到点才做的动作（如任务完成后的 push/MR）、已有明确答案的问题不要列进去——写进 ToDo 或“延后执行”。整理成输入 JSON（字段见 [references/sync-contract.md](references/sync-contract.md)）。
2. **识别目标**：根据当前 worktree 的 git 远端判断 provider/repo（默认 `origin`）：
   ```bash
   python3 scripts/todo_sync.py detect --repo .
   ```
   输出 `provider`（gitlab/github）、`repo`、`web_base`、`token_available`；需要覆盖时加 `--provider gitlab|github`。
3. **同步 Issue**：把输入 JSON 交给脚本，幂等创建/更新/关闭：
   ```bash
   python3 scripts/todo_sync.py sync --input <todo.json>          # 写入远端
   python3 scripts/todo_sync.py sync --input <todo.json> --dry-run  # 只看计划，不写远端
   ```
   - 先按 marker 找已有 Issue：找到则追加“进度更新”评论（同内容自动去重），没有则新建 Issue；
   - 输入带 `issue_number` 时直接绑定该 Issue（如项目已有总 issue）；
   - `action: "close"` 才关闭 Issue；全部任务完成且用户明确收尾时使用。
4. **记录与回报**：脚本把 `issue_number/url` 写入 git dir 下 `todo-sync-state.json`；若仓库有 `docs/agent-tasks/<task>/entry.md`，把 `Issue: #<号> <url>` 更新进去。最后用一两句话回报：新建/更新/关闭了哪个 Issue，以及仍待用户确认的事项。

## bbb：查看当前分支 ToDo

用户发 `bbb`（或说“看当前分支 ToDo / 看未完成待办列表”）时，**只读输出，不写远端、不改状态**：

1. 在当前 worktree 运行：
   ```bash
   python3 scripts/todo_sync.py show --repo .
   ```
2. 脚本按当前分支所在 worktree 的 `todo-sync-state.json` 找到绑定的 Issue，输出：分支、Issue 号/状态/标题/链接、`## ToDo` 复选框、`## 需要人确认`、`## 延后执行`、最新进度评论（已完成/进行中/阻塞/待确认/下一步）。
3. 没有本地状态（如换了电脑/新 clone）时，自动读 `docs/agent-tasks/*/entry.md` 里记录的 Issue 链接去远端取；再读不到才回退到 `entry.md` 的 ToDo 复选框；加 `--offline` 强制只读本地。
4. 把输出直接回复给用户（可原样贴出）；不要顺手去建 Issue 或追加评论——那是 `aaa` 的事。

## 输入 JSON 要点

- 必填：`workflow_id`、`task_key`（默认 `default`）、`title`（新建时必填）。
- 常用：`goal`、`scope`、`todo`（`text/done/evidence`）、`done`、`doing`、`blocked`、`confirm`（`question/options/needs`）、`next`、`evidence`、`branch`、`short_sha`、`location`、`labels`、`links`、`issue_number`、`action`（`auto|create|update|close`）。
- 完整字段、模板与各 provider 细节见 [references/sync-contract.md](references/sync-contract.md)；移植到其他仓库/其他电脑见 [references/porting.md](references/porting.md)。

## 红线

- token 只从环境变量或约定文件读取，**不得**写进仓库、日志、Issue 正文或聊天回复。
- 先按 marker 查重再创建；同一 `workflow_id`+`task_key` 发现多张 Issue 时停止并报告，不自动挑一张。
- **不要把“不是问题”的事写成待确认**：用户已说过延后/等条件具备再做的（构建、台架、频谱等）、未到时机的外部动作（分支任务未完成就 push/建 MR）、已有既定做法的事，都不进 `confirm`；`confirm` 为空就不渲染该区块。
- 不改写、不关闭他人 Issue；标签只用项目已有词表，不自行造标签；`labels` 为空时不要传。
- 未验证/未完成的事项不得写成通过；没有执行的动作不得写入“已完成”。
- 远端失败时报告错误并保留输入 JSON，不丢弃本地 ToDo。
- 不把脚本或 token 放进业务仓库；本 skill 只做任务同步，不代替 commit/push 授权。

## 快速参考

| 场景 | 做法 |
|---|---|
| 发 `aaa` | 收集会话 → `detect` → 写 JSON → `sync --input -` → 回报 |
| 发 `bbb` | `python3 scripts/todo_sync.py show --repo .` → 原样输出当前分支 ToDo（只读） |
| 看会建/改什么 | 加 `--dry-run` |
| 绑定已有 Issue | JSON 加 `"issue_number": 6` |
| 收尾关闭 | JSON 加 `"action": "close"`（或 `"close": true`） |
| 本地状态 | `$(git rev-parse --git-dir)/todo-sync-state.json`（不入库） |
| 脚本自测 | `python3 scripts/test_todo_sync.py` |
