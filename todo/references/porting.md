# 移植到其他仓库 / 其他电脑

> 最后更新：2026-12-19 | 适用：`todo` skill（`aaa` 同步待办、`bbb` 查看当前分支 ToDo）

## 先说结论

把能力拆成三层，各管各的：

| 层 | 放什么 | 怎么走 |
|---|---|---|
| **能力层（通用）** | `todo` skill 的 `SKILL.md` + `scripts/todo_sync.py` | 跟着 skills 仓库（GitHub）走，一次写好所有仓库/电脑通用 |
| **仓库层（项目约定）** | `AGENTS.md` 里的一段约定、`docs/agent-tasks/<task>/entry.md`、标签词表/Issue 模板 | 提交进业务仓库，跟着仓库走 |
| **机器层（凭据与触发）** | token 文件、skills 软链接、用户级 `MEMORY.md` 里的 `aaa`/`bbb` 规则 | 每台电脑配一次 |

脚本本身**没有写死任何仓库**：`detect` 按 `git remote origin` 自动判断 GitHub / GitLab，所以换仓库不用改脚本。

## 1. 换一台电脑

1. **拿 skills**：
   ```bash
   git clone git@github.com:marcocpt/trae_skills.git ~/work/AGENT/skills
   cd ~/work/AGENT/skills && ./bin/link-agent-skills.sh && ./bin/link-agent-skills.sh --check
   ```
   软链接脚本会给各 Agent App 的 `skills/` 目录建链；以后 `git pull` 即全部更新。
2. **配凭据**（只放本机，不进仓库）：
   - GitLab：`~/.config/gitlab_token`（`chmod 600`，scope=api）；或环境变量 `GITLAB_TOKEN`。
   - GitHub：`gh auth login`，或环境变量 `GITHUB_TOKEN`。
3. **配触发词**（二选一，推荐同时做）：
   - 写进**业务仓库 `AGENTS.md`**（跟仓库走，换机器/换人都生效）——模板见 §2.1；
   - 写进本机用户级 `MEMORY.md`（只影响这台电脑的 WorkBuddy 会话）。
4. **本地状态不用搬**：`todo-sync-state.json` 存在各 worktree 的 git 目录里，不入库。
   - `bbb`：没有状态文件时，自动读 `entry.md` 里记录的 Issue 链接去远端取 ToDo；
   - `aaa`：输入 JSON 用同一个 `workflow_id` + `task_key`，脚本按 Issue 正文里的 marker 搜索并重新绑定，不会重复建。

## 2. 换一个仓库（同一台电脑）

### 2.1 在 `AGENTS.md` 加一段（复制后按项目改）

```markdown
## 任务跟踪与 Issue（todo skill）

- 用户发 `aaa` → 调用 `todo` skill：把当前会话任务/待确认项整理成 ToDo，按 git 远端自动识别 GitHub/GitLab，创建或更新 Issue，并把映射写到 `$(git rev-parse --git-dir)/todo-sync-state.json`。`aaa` 即视为授权本次自动创建/更新 Issue。
- 用户发 `bbb` → 调用 `todo` skill 只读输出当前分支 ToDo（`scripts/todo_sync.py show --repo .`）。
- Issue 约定：
  - 标题：`<type>(<scope>): <一句话>`；
  - 正文开头三行：`- 分支:`、`- 短 SHA:`、`- 位置:`；
  - 标签只用现有词表：<这里填本仓库的标签，如 type::bug / type::risk / area::rf / status::need-board-test>；
  - 只有用户明确要求时才建/关 Issue、commit、push、建 MR。
- 凭据：GitLab token 读 `~/.config/gitlab_token`（或 `GITLAB_TOKEN`）；GitHub 用 `gh` 或 `GITHUB_TOKEN`；禁止写进仓库/日志/聊天。
- 进行中任务的离线接手入口：`docs/agent-tasks/<task>/entry.md`（写清 Issue 号、`workflow_id`、`task_key`、未完成 ToDo）。
```

YLR008 的完整实例见 `docs/AGENTS`（根 `AGENTS.md` 的「GitLab Issue／MR 与遗留问题」一节）与 `docs/agent-tasks/req-1363-pke/entry.md`。

### 2.2 建任务看板（可选但推荐）

- `docs/agent-tasks/README.md`：活跃任务索引（一行一个任务 → `entry.md`）。
- `docs/agent-tasks/<task>/entry.md`：人话看板 + 未完成 ToDo 复选框 + **Issue 链接** + `workflow_id`/`task_key` + 验证命令与证据入口。
- 如果仓库有 `docs.md`，在“每次必读”和目录表里加 `docs/agent-tasks/` 指针。

### 2.3 标签与模板

- 脚本**不造标签**；`labels` 为空就不传。新仓库要么先在 GitLab/GitHub 建好词表，要么先不传标签。
- 已有总 Issue 想直接绑定：输入 JSON 加 `"issue_number": <iid>`，脚本不会新建。

### 2.4 最短验证

```bash
S=~/.workbuddy-ai/skills/todo/scripts/todo_sync.py
python3 $S detect --repo .                       # 看 provider/repo/token_available
python3 $S show --repo . --offline               # 看本地 entry.md 能否读到
python3 $S sync --input todo.json --dry-run      # 看会建/改哪个 Issue，不写远端
python3 $S sync --input todo.json                # 真写；之后发 bbb 复查
```

## 3. 不要带过去的东西

- 某个仓库专用的：GitLab 地址/项目 id、标签词表、分支命名规则、Issue 三行头里的具体路径；
- 本机私有状态：`$(git rev-parse --git-dir)/todo-sync-state.json`、`dd-workflow-receipts/`；
- token 文件本身。

## 4. 已知边界

- `detect` 对自建域名的判断：域名含 `github` → GitHub，含 `gitlab` → GitLab；都判断不出时看仓库 `AGENTS.md` 里提到的是 gitlab 还是 github，否则默认 GitLab。特殊环境可用 `--provider github|gitlab` 或环境变量 `TODO_SYNC_PROVIDER` 覆盖。
- 自建 GitLab 对 `/projects/<编码路径>` 返回 500 时会自动回退按项目名搜索；需要时可用 `TODO_SYNC_GITLAB_PROJECT_ID` 直接指定项目 id。
- `bbb` 的取数顺序：本 worktree 状态文件 → `entry.md` 里的 Issue 链接 → 本地 `entry.md` 复选框；`--offline` 强制只读本地。
