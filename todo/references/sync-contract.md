# todo 同步合同

本文件是 `todo` skill 的细节属主：目标识别、凭据、输入 JSON、Issue/评论模板、幂等与对账、错误处理。

## 1. 目标识别（默认按 git 远端判断）

脚本 `scripts/todo_sync.py detect` 读取当前仓库（`--repo`，默认 `.`）的 `origin` 远端（`--remote` 可改），解析后判断 provider：

| 远端 URL 形态 | 解析结果 |
|---|---|
| `http://171.43.138.77:8880/wangguodong/ylr008.git` | host=`171.43.138.77:8880`，repo=`wangguodong/ylr008`，web=`http://171.43.138.77:8880/wangguodong/ylr008` |
| `https://github.com/owner/repo.git` / `git@github.com:owner/repo.git` | host=`github.com`，repo=`owner/repo` |
| `https://gitlab.com/group/sub/repo` | repo=`group/sub/repo`（支持嵌套 group） |

provider 判定顺序：
1. `--provider` 参数或环境变量 `TODO_SYNC_PROVIDER`（`gitlab`/`github`）；
2. host 含 `github` → `github`；含 `gitlab` → `gitlab`；
3. 自建域名：仓库 `AGENTS.md` 只提到 GitLab 或只提到 GitHub 时按对应 provider；
4. 仍不确定时默认 `gitlab`，结果里 `provider_inferred=true`，可在回复里提示用户用 `--provider` 覆盖。

URL 中的 `user:password@` 会被丢弃，不进入任何输出。

## 2. 凭据

- **GitLab**：环境变量 `GITLAB_TOKEN`，否则读 `~/.config/gitlab_token`（单行 PAT，scope=api）。API 基址 `scheme://host/api/v4`（可用 `TODO_SYNC_GITLAB_API_BASE` 覆盖，测试用）。项目 id 通过 `GET /projects/<URL 编码的 group/project>` 解析。
- **GitHub**：环境变量 `GITHUB_TOKEN`（REST，`api.github.com` 或企业 `https://<host>/api/v3`，可用 `TODO_SYNC_GITHUB_API_BASE` 覆盖）；否则用已登录的 `gh` CLI（`gh auth login`）。
- token 只在请求头中使用，不打印、不写文件、不出现在错误文本；脚本输出只有 action/issue 号/URL。

## 3. 输入 JSON

```json
{
  "workflow_id": "req-1363-pke",
  "task_key": "phase2",
  "title": "feat(rf): Phase 2 PKE 8 kbps 帧格式、40 ms 时隙与 N≤6",
  "goal": "要解决什么问题",
  "scope": "范围与边界",
  "branch": "feature/req-1363-pke",
  "short_sha": "2286a54",
  "location": "docs/agent-tasks/req-1363-pke/entry.md",
  "todo": [
    {"text": "代码与主机测试", "done": true, "evidence": "8db53d3"},
    {"text": "台架抓包 AC-201~203", "done": false}
  ],
  "done": ["可选：显式已完成项，覆盖 todo 推导"],
  "doing": ["可选：显式进行中项"],
  "blocked": ["阻塞项"],
  "confirm": [
    {"question": "是否 push 并建 MR？", "options": "push 后建 MR", "needs": "用户"}
  ],
  "next": ["下一步 1", "下一步 2"],
  "evidence": "验证命令与结果",
  "labels": ["type::risk", "area::rf"],
  "links": ["http://.../issues/6"],
  "issue_number": 6,
  "action": "auto"
}
```

- `workflow_id` 必填；`task_key` 缺省 `default`；`title` 仅新建时必填。
- `action`：`auto`（默认，有则评论、无则创建）、`create`、`update`（无则报错）、`close`（评论并关闭）；也支持 `"close": true`。
- `issue_number`：显式绑定已有 Issue（如项目总 issue），此时不按 marker 搜索，直接评论/关闭。
- `labels`：只填项目已有标签词表；为空不传。脚本不创建标签。

## 4. Issue 正文与评论模板

**正文**（首次创建时写一次，稳定信息）：

```markdown
<!-- todo-sync:v1 workflow_id=<wf> task_key=<tk> -->

- 分支: <branch>
- 短 SHA: <short_sha>
- 位置: <location>

## 目标
<goal>

## 范围与边界
<scope>

## ToDo
- [x] <已完成> — <evidence>
- [ ] <未完成>

## 需要人确认
- [ ] <问题>（建议：<options>）；需要：<needs>

## 证据
<evidence>

## 关联
- <links>
```

**评论**（每次同步追加，append-only）：

```markdown
<!-- todo-sync:update:v1 workflow_id=<wf> task_key=<tk> hash=<12位sha256> -->

## 进度更新 <UTC 时间>

### 已完成
- ...

### 进行中
- ...

### 阻塞
- ...

### 待确认（需要人）
- [ ] ...

### 下一步
- ...
```

`hash` 是正文内容的 sha256 前 12 位；脚本用状态文件里的 `last_comment_hash` 或远端最新评论的 marker hash 去重，内容未变时不重复发评论。

## 5. 幂等与对账

1. 状态文件：`$(git rev-parse --git-dir)/todo-sync-state.json`（worktree 私有、不入库），键 `"<workflow_id>::<task_key>"`，记录 `provider/repo/issue_number/url/last_comment_hash/state`。
2. 查找顺序：
   - 状态文件已有映射 → 直接用；
   - 输入有 `issue_number` → 绑定该号（`bound_from=input`）；
   - 按 marker 搜索远端 Issue（GitLab `GET /projects/:id/issues?state=all&search=<wf>`；GitHub `gh issue list --state all --search <wf>` 或 REST search），要求 `description` 中的 marker 与 `workflow_id`、`task_key` 完全一致。
3. 命中 0 张 → 新建（`action=update/close` 时报错）；命中 1 张 → 更新；命中多张 → 报错并列出编号，**不自动选择、不新建**。
4. 同一内容重复同步返回 `action=unchanged`，不产生写请求。
5. 关闭：`action=close` 或 `close=true` 时先评论再关闭；由调用方判断“全部任务完成且用户明确收尾”后再用。

## 6. 需要人确认项

统一放进 Issue 的 `## 需要人确认` 与评论的 `### 待确认（需要人）`，每项写：问题、建议选项、需要谁确认。不要为每个待确认项单独新建 Issue（避免刷屏）；只有“独立跟进且不修”的遗留项才按项目收尾纪律另建 Issue（遵守项目 AGENTS 的标签/标题规范）。

**准入门槛（宁可空着）**：只收真正需要人拍板、不拍板就没法继续的事，例如需求口径冲突、方案取舍、范围/权限变化、验收标准有歧义。以下**不是**待确认项，不要放进来：
- 用户已明确说延后执行、等条件具备再做的（构建、烧录、台架、频谱等）；
- 未到时机的外部动作（分支任务还没完成就 push/建 MR/合入）；
- 已有既定做法、按惯例执行的事，或回答显而易见的问题。

这些写进 ToDo 列表或单独的“延后执行（已约定）”说明即可。`confirm` 为空时不渲染“需要人确认”区块。

## 7. 输出与错误

- `sync` 成功输出 JSON：`{"action":"created|updated|unchanged|closed|would_create|would_update|would_close", "provider":..., "repo":..., "issue_number":..., "url":..., "workflow_id":..., "task_key":..., "bound_from":...}`。
- 失败退出码 1，stderr 输出 `todo_sync 错误: ...`（不含 token）；调用方报告失败并保留输入 JSON。
- `--dry-run`：只读查找并输出 `would_*`，不写远端、不写状态文件。
- 网络超时 20 s；HTTP 非 2xx 原样报告状态码与响应摘要（≤300 字）。

## 8. 示例（本机 YLR008 仓库）

远端 `http://171.43.138.77:8880/wangguodong/ylr008.git` → `provider=gitlab`、`repo=wangguodong/ylr008`；`~/.config/gitlab_token` 存在时 `token_available=true`。

```bash
python3 scripts/todo_sync.py detect --repo /path/to/worktree
python3 scripts/todo_sync.py sync --input todo.json --dry-run
python3 scripts/todo_sync.py sync --input todo.json
```

GitHub 示例（远端 `git@github.com:owner/repo.git`，`gh` 已登录）：`detect` 返回 `provider=github`、`repo=owner/repo`，`sync` 走 `gh issue create/comment/close`。

## 版本记录

- v0.1（2026-12-18）：初版；定义远端识别、凭据、输入 JSON、正文/评论模板、marker 幂等、GitLab/GitHub 执行与错误处理。

## 8. 查看当前分支 ToDo（`bbb` / `show`）

- 命令：`python3 scripts/todo_sync.py show --repo . [--offline]`
- 只读：不写远端、不改状态文件。
- 取数顺序：当前 worktree 的 `todo-sync-state.json` 中 provider/repo 匹配的记录 → 读取对应 Issue（描述里的 `## ToDo` / `## 需要人确认` / `## 延后执行` + 最新一条带 `todo-sync:update` marker 的评论里的进度区块）。
- 回退：没有本地状态文件（换机器/新 clone）时，用 `docs/agent-tasks/*/entry.md` 里记录的 Issue 链接（`.../-/issues/<n>` 或 `.../issues/<n>`）去远端取；仍取不到或 `--offline` 时，扫描 `entry.md` 的 `未完成 ToDo` / `ToDo` 复选框；都没有就明确输出“没有已绑定的 Issue，也没找到 entry.md 的 ToDo”。
- 输出为纯文本：`分支 / 仓库(provider)` → 每个 Issue 的 `#号 [状态] 标题`、URL、复选框列表、最新进度；不输出 token。
