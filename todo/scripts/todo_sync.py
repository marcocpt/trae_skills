#!/usr/bin/env python3
"""todo_sync.py — 会话 ToDo 同步到 GitLab/GitHub Issue 的确定性脚本。

由 `todo` skill 调用；只依赖 Python 标准库。

子命令：
  detect  根据 git 远端仓库判断 provider/repo，输出 JSON（不联网）。
  sync    按输入 JSON 创建/更新/关闭 Issue，并把映射写入 git dir 状态文件。
  show    输出当前分支（当前 worktree）对应的 ToDo 列表（读已绑定 Issue，离线回退本地 entry.md）。

示例：
  python3 todo_sync.py detect --repo .
  python3 todo_sync.py sync --input todo.json --dry-run
  python3 todo_sync.py sync --input -            # 从 stdin 读 JSON
  python3 todo_sync.py show --repo .

输入 JSON（sync）字段见 references/sync-contract.md。token 只从环境变量或
约定文件读取，绝不打印到输出/日志/异常信息中。
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

MARKER_RE = re.compile(
    r"<!--\s*todo-sync:v1\s+workflow_id=(\S+)\s+task_key=(\S+)\s*-->"
)
COMMENT_MARKER_RE = re.compile(
    r"<!--\s*todo-sync:update:v1\s+workflow_id=(\S+)\s+task_key=(\S+)\s+hash=([0-9a-f]+)\s*-->"
)
DEFAULT_TASK_KEY = "default"
HTTP_TIMEOUT = 20


class TodoSyncError(RuntimeError):
    """可预期的失败（配置、网络、参数）；消息中不含任何 token。"""


# ---------------------------------------------------------------------------
# git 远端识别
# ---------------------------------------------------------------------------

def parse_remote_url(url: str) -> dict[str, Any]:
    """解析 http(s)/ssh/scp-like git 远端 URL。

    返回 host（含端口）、repo（group/project 路径）、scheme、web_base。
    URL 中的 userinfo（可能含密码）会被丢弃，不出现在结果里。
    """
    raw = (url or "").strip()
    if not raw:
        raise TodoSyncError("git remote URL 为空")
    if "://" in raw:
        u = urllib.parse.urlparse(raw)
        scheme = (u.scheme or "").lower()
        host = u.hostname or ""
        if u.port:
            host = f"{host}:{u.port}"
        path = (u.path or "").lstrip("/")
    else:
        m = re.match(r"^(?:[^@/\s]+@)?([^:/\s]+):(.+)$", raw)
        if not m:
            raise TodoSyncError(f"无法解析 git remote URL: {raw}")
        scheme, host, path = "ssh", m.group(1), m.group(2)
    path = path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    path = path.strip("/")
    if not host or "/" not in path:
        raise TodoSyncError(f"git remote URL 缺少 host 或 owner/repo: {raw}")
    web_scheme = "https" if scheme in ("ssh", "git", "") else scheme
    web_base = f"{web_scheme}://{host}/{path}"
    return {"host": host, "repo": path, "scheme": scheme, "web_base": web_base}


def detect_provider(host: str, repo_path: str | None = None,
                    explicit: str | None = None) -> tuple[str, bool]:
    """返回 (provider, inferred)。provider: gitlab | github。"""
    override = (explicit or os.environ.get("TODO_SYNC_PROVIDER") or "").strip().lower()
    if override in ("gitlab", "github"):
        return override, False
    if override and override != "auto":
        raise TodoSyncError(f"不支持的 provider: {override}（只支持 gitlab/github）")
    h = (host or "").lower()
    if "github" in h:
        return "github", False
    if "gitlab" in h:
        return "gitlab", False
    # 自建域名：参考仓库 AGENTS.md 的提示，默认 GitLab（本机环境常见）。
    if repo_path:
        agents = Path(repo_path) / "AGENTS.md"
        if agents.is_file():
            text = agents.read_text(encoding="utf-8", errors="replace").lower()
            has_gl, has_gh = "gitlab" in text, "github" in text
            if has_gl and not has_gh:
                return "gitlab", True
            if has_gh and not has_gl:
                return "github", True
    return "gitlab", True


def git_output(repo: str, *args: str) -> str:
    try:
        out = subprocess.run(
            ["git", "-C", repo, *args],
            check=True, capture_output=True, text=True,
        )
    except FileNotFoundError as exc:
        raise TodoSyncError("找不到 git 命令") from exc
    except subprocess.CalledProcessError as exc:
        raise TodoSyncError(
            f"git {' '.join(args)} 失败: {(exc.stderr or '').strip()[:200]}"
        ) from None
    return out.stdout.strip()


def detect_context(repo: str = ".", remote: str = "origin",
                   provider: str | None = None) -> dict[str, Any]:
    repo_path = str(Path(repo).resolve())
    url = git_output(repo_path, "remote", "get-url", remote)
    info = parse_remote_url(url)
    prov, inferred = detect_provider(info["host"], repo_path, provider)
    ctx: dict[str, Any] = {
        "repo_path": repo_path,
        "remote": remote,
        "remote_url": url,
        "host": info["host"],
        "repo": info["repo"],
        "web_base": info["web_base"],
        "provider": prov,
        "provider_inferred": inferred,
    }
    if prov == "gitlab":
        ctx["api_base"] = os.environ.get(
            "TODO_SYNC_GITLAB_API_BASE",
            f"{urllib.parse.urlparse(info['web_base']).scheme}://{info['host']}/api/v4",
        )
    else:
        ctx["api_base"] = os.environ.get("TODO_SYNC_GITHUB_API_BASE", "")
    ctx["token_available"] = _token_available(prov, ctx["host"])
    return ctx


def _token_available(provider: str, host: str) -> bool:
    if provider == "gitlab":
        return bool(os.environ.get("GITLAB_TOKEN") or _read_token_file("~/.config/gitlab_token"))
    if os.environ.get("GITHUB_TOKEN"):
        return True
    return bool(shutil.which("gh"))


def _read_token_file(path: str) -> str | None:
    p = Path(path).expanduser()
    try:
        return p.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def _gitlab_token() -> str:
    tok = os.environ.get("GITLAB_TOKEN") or _read_token_file("~/.config/gitlab_token")
    if not tok:
        raise TodoSyncError(
            "缺少 GitLab token：设置 GITLAB_TOKEN 或写入 ~/.config/gitlab_token"
        )
    return tok


# ---------------------------------------------------------------------------
# HTTP 辅助
# ---------------------------------------------------------------------------

def http_json(method: str, url: str, headers: dict[str, str],
              payload: dict[str, Any] | None = None,
              timeout: int = HTTP_TIMEOUT) -> Any:
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {**headers, "Content-Type": "application/json"}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise TodoSyncError(f"HTTP {exc.code} {method} {url}: {detail}") from None
    except Exception as exc:  # URLError / timeout 等
        raise TodoSyncError(f"请求失败 {method} {url}: {exc}") from None
    if not body.strip():
        return {}
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        return body


# ---------------------------------------------------------------------------
# 渲染与幂等
# ---------------------------------------------------------------------------

def _todo_items(data: dict[str, Any]) -> list[dict[str, Any]]:
    items = []
    for item in data.get("todo") or []:
        if isinstance(item, str):
            items.append({"text": item, "done": False})
        elif isinstance(item, dict) and item.get("text"):
            items.append({"text": str(item["text"]), "done": bool(item.get("done")),
                          "evidence": item.get("evidence")})
    return items


def _confirm_items(data: dict[str, Any]) -> list[str]:
    out = []
    for item in data.get("confirm") or []:
        if isinstance(item, str):
            out.append(f"- [ ] {item}")
        elif isinstance(item, dict) and item.get("question"):
            line = f"- [ ] {item['question']}"
            if item.get("options"):
                line += f"（建议：{item['options']}）"
            if item.get("needs"):
                line += f"；需要：{item['needs']}"
            out.append(line)
    return out


def issue_marker(workflow_id: str, task_key: str) -> str:
    return f"<!-- todo-sync:v1 workflow_id={workflow_id} task_key={task_key} -->"


def render_issue_body(data: dict[str, Any]) -> str:
    wf = str(data["workflow_id"])
    tk = str(data.get("task_key") or DEFAULT_TASK_KEY)
    lines = [issue_marker(wf, tk), ""]
    loc = [("分支", data.get("branch")), ("短 SHA", data.get("short_sha")),
           ("位置", data.get("location"))]
    if any(v for _, v in loc):
        lines += [f"- {k}: {v}" for k, v in loc if v]
        lines.append("")
    if data.get("goal"):
        lines += ["## 目标", "", str(data["goal"]).strip(), ""]
    if data.get("scope"):
        lines += ["## 范围与边界", "", str(data["scope"]).strip(), ""]
    todo = _todo_items(data)
    if todo:
        lines += ["## ToDo", ""]
        for it in todo:
            line = f"- [{'x' if it['done'] else ' '}] {it['text']}"
            if it.get("evidence"):
                line += f" — {it['evidence']}"
            lines.append(line)
        lines.append("")
    confirm = _confirm_items(data)
    if confirm:
        lines += ["## 需要人确认", "", *confirm, ""]
    if data.get("evidence"):
        lines += ["## 证据", "", str(data["evidence"]).strip(), ""]
    links = data.get("links") or []
    if links:
        lines += ["## 关联", "", *[f"- {x}" for x in links], ""]
    return "\n".join(lines).rstrip() + "\n"


def render_snapshot(data: dict[str, Any]) -> str:
    """生成不含时间戳的进度快照正文；快照 hash 只取决于内容，便于去重。"""
    lines: list[str] = []
    done = [str(x) for x in (data.get("done") or [])]
    doing = [str(x) for x in (data.get("doing") or [])]
    todo = _todo_items(data)
    if not done:
        done = [it["text"] + (f" — {it['evidence']}" if it.get("evidence") else "")
                for it in todo if it["done"]]
    if not doing:
        doing = [it["text"] for it in todo if not it["done"]]
    blocked = [str(x) for x in (data.get("blocked") or [])]
    confirm = _confirm_items(data)
    nxt = data.get("next")
    if done:
        lines += ["### 已完成", "", *[f"- {x}" for x in done], ""]
    if doing:
        lines += ["### 进行中", "", *[f"- {x}" for x in doing], ""]
    if blocked:
        lines += ["### 阻塞", "", *[f"- {x}" for x in blocked], ""]
    if confirm:
        lines += ["### 待确认（需要人）", "", *confirm, ""]
    if nxt:
        if isinstance(nxt, (list, tuple)):
            lines += ["### 下一步", "", *[f"- {x}" for x in nxt], ""]
        else:
            lines += ["### 下一步", "", str(nxt).strip(), ""]
    if data.get("comment"):
        lines += [str(data["comment"]).strip(), ""]
    return "\n".join(lines).rstrip() + "\n"


def snapshot_hash(data: dict[str, Any]) -> str:
    core = render_snapshot(data)
    return hashlib.sha256(core.encode("utf-8")).hexdigest()[:12]


def render_comment(data: dict[str, Any], now: str | None = None) -> str:
    wf = str(data["workflow_id"])
    tk = str(data.get("task_key") or DEFAULT_TASK_KEY)
    ts = now or _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    core = render_snapshot(data)
    digest = hashlib.sha256(core.encode("utf-8")).hexdigest()[:12]
    marker = (f"<!-- todo-sync:update:v1 workflow_id={wf} "
              f"task_key={tk} hash={digest} -->")
    return f"{marker}\n## 进度更新 {ts}\n\n{core}"


def comment_hash(comment: str) -> str | None:
    m = COMMENT_MARKER_RE.search(comment or "")
    return m.group(3) if m else None


# ---------------------------------------------------------------------------
# 状态文件（git dir 下，不入库）
# ---------------------------------------------------------------------------

def state_path(repo: str, override: str | None = None) -> Path:
    if override:
        return Path(override).expanduser().resolve()
    gd = git_output(repo, "rev-parse", "--path-format=absolute", "--git-dir")
    return Path(gd) / "todo-sync-state.json"


def load_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("issues"), dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"version": 1, "issues": {}}


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


# ---------------------------------------------------------------------------
# Provider
# ---------------------------------------------------------------------------

class GitLabProvider:
    def __init__(self, ctx: dict[str, Any], token: str | None = None):
        self.repo_path = ctx["repo"]
        self.web_base = ctx["web_base"].rstrip("/")
        self.api_base = (ctx.get("api_base") or "").rstrip("/")
        self.token = token or _gitlab_token()
        self._pid: int | None = None

    def _headers(self) -> dict[str, str]:
        return {"PRIVATE-TOKEN": self.token}

    def _api(self, path: str) -> str:
        return self.api_base + path

    def project_id(self) -> int:
        if self._pid is None:
            env_pid = os.environ.get("TODO_SYNC_GITLAB_PROJECT_ID", "").strip()
            if env_pid.isdigit():
                self._pid = int(env_pid)
                return self._pid
            enc = urllib.parse.quote(self.repo_path, safe="")
            try:
                data = http_json("GET", self._api(f"/projects/{enc}"), self._headers())
                self._pid = int(data["id"])
            except TodoSyncError:
                # 部分自建 GitLab 对 URL 编码的 group/project 路径返回 500，
                # 退回按项目名搜索并精确匹配 path_with_namespace。
                name = self.repo_path.rsplit("/", 1)[-1]
                q = urllib.parse.urlencode({"search": name, "simple": "true", "per_page": 100})
                items = http_json("GET", self._api(f"/projects?{q}"), self._headers())
                for it in items if isinstance(items, list) else []:
                    if it.get("path_with_namespace") == self.repo_path:
                        self._pid = int(it["id"])
                        break
                if self._pid is None:
                    raise TodoSyncError(f"无法定位 GitLab 项目 {self.repo_path}（可用 TODO_SYNC_GITLAB_PROJECT_ID 指定）")
        return self._pid

    def issue_url(self, number: int) -> str:
        return f"{self.web_base}/-/issues/{number}"

    def find_issue(self, wf: str, tk: str) -> list[dict[str, Any]]:
        pid = self.project_id()
        q = urllib.parse.urlencode({"state": "all", "search": wf, "per_page": 100})
        data = http_json("GET", self._api(f"/projects/{pid}/issues?{q}"), self._headers())
        out = []
        for it in data if isinstance(data, list) else []:
            m = MARKER_RE.search(it.get("description") or "")
            if m and m.group(1) == wf and m.group(2) == tk:
                n = int(it["iid"])
                # 不信任 API 返回的 web_url：自建 GitLab 可能返回内网域名 http://gitlab/...
                out.append({"number": n, "url": self.issue_url(n),
                            "state": it.get("state"), "title": it.get("title")})
        return out

    def create_issue(self, title: str, body: str, labels: list[str]) -> dict[str, Any]:
        pid = self.project_id()
        payload: dict[str, Any] = {"title": title, "description": body}
        if labels:
            payload["labels"] = ",".join(labels)
        data = http_json("POST", self._api(f"/projects/{pid}/issues"), self._headers(), payload)
        iid = int(data["iid"])
        return {"number": iid, "url": self.issue_url(iid), "state": data.get("state")}

    def add_comment(self, number: int, body: str) -> None:
        pid = self.project_id()
        http_json("POST", self._api(f"/projects/{pid}/issues/{number}/notes"),
                  self._headers(), {"body": body})

    def last_comment_hash(self, number: int) -> str | None:
        pid = self.project_id()
        q = urllib.parse.urlencode({"sort": "desc", "order_by": "created_at", "per_page": 30})
        data = http_json("GET", self._api(f"/projects/{pid}/issues/{number}/notes?{q}"),
                         self._headers())
        for note in data if isinstance(data, list) else []:
            h = comment_hash(note.get("body") or "")
            if h:
                return h
        return None

    def close_issue(self, number: int) -> None:
        pid = self.project_id()
        http_json("PUT", self._api(f"/projects/{pid}/issues/{number}"),
                  self._headers(), {"state_event": "close"})

    def get_issue_detail(self, number: int) -> dict[str, Any]:
        pid = self.project_id()
        data = http_json("GET", self._api(f"/projects/{pid}/issues/{number}"),
                         self._headers())
        q = urllib.parse.urlencode({"sort": "desc", "order_by": "created_at", "per_page": 50})
        notes = http_json("GET", self._api(f"/projects/{pid}/issues/{number}/notes?{q}"),
                          self._headers())
        latest = None
        for note in notes if isinstance(notes, list) else []:
            body = note.get("body") or ""
            if comment_hash(body):
                latest = body
                break
        return {"number": int(data["iid"]), "url": self.issue_url(int(data["iid"])),
                "title": data.get("title") or "", "state": data.get("state") or "",
                "description": data.get("description") or "",
                "latest_comment": latest}


class GitHubProvider:
    def __init__(self, ctx: dict[str, Any], gh_cmd: str | None = None):
        self.repo = ctx["repo"]
        self.web_base = ctx["web_base"].rstrip("/")
        self.host = ctx.get("host") or "github.com"
        self.token = os.environ.get("GITHUB_TOKEN")
        self.gh = gh_cmd or shutil.which("gh")
        if not self.token and not self.gh:
            raise TodoSyncError("缺少 GitHub 凭据：先 `gh auth login` 或设置 GITHUB_TOKEN")
        self.api_base = (ctx.get("api_base") or
                         ("https://api.github.com" if self.host == "github.com"
                          else f"https://{self.host}/api/v3")).rstrip("/")

    # --- gh CLI 路径 ---
    def _run_gh(self, *args: str, stdin: str | None = None) -> str:
        try:
            p = subprocess.run([self.gh, *args], input=stdin, capture_output=True,
                               text=True, check=False)
        except FileNotFoundError:
            raise TodoSyncError("找不到 gh 命令") from None
        if p.returncode != 0:
            raise TodoSyncError(f"gh {' '.join(args[:2])} 失败: {(p.stderr or p.stdout).strip()[:300]}")
        return p.stdout.strip()

    # --- REST 路径 ---
    def _rest(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        return http_json(method, self.api_base + path, headers, payload)

    def issue_url(self, number: int) -> str:
        return f"{self.web_base}/issues/{number}"

    def find_issue(self, wf: str, tk: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]]
        if self.token:
            q = urllib.parse.quote(f"repo:{self.repo} {wf} in:body")
            data = self._rest("GET", f"/search/issues?q={q}&per_page=100")
            items = data.get("items", []) if isinstance(data, dict) else []
        else:
            raw = self._run_gh("issue", "list", "--repo", self.repo, "--state", "all",
                               "--search", wf, "--limit", "100",
                               "--json", "number,title,body,url,state")
            items = json.loads(raw or "[]")
        out = []
        for it in items:
            m = MARKER_RE.search(it.get("body") or "")
            if m and m.group(1) == wf and m.group(2) == tk:
                n = int(it["number"])
                out.append({"number": n, "url": it.get("url") or self.issue_url(n),
                            "state": it.get("state"), "title": it.get("title")})
        return out

    def create_issue(self, title: str, body: str, labels: list[str]) -> dict[str, Any]:
        if self.token:
            payload: dict[str, Any] = {"title": title, "body": body}
            if labels:
                payload["labels"] = labels
            data = self._rest("POST", f"/repos/{self.repo}/issues", payload)
            n = int(data["number"])
            return {"number": n, "url": data.get("html_url") or self.issue_url(n), "state": data.get("state")}
        args = ["issue", "create", "--repo", self.repo, "--title", title, "--body-file", "-"]
        for lb in labels:
            args += ["--label", lb]
        out = self._run_gh(*args, stdin=body)
        m = re.search(r"/issues/(\d+)\s*$", out)
        if not m:
            raise TodoSyncError(f"无法从 gh issue create 输出解析 issue 号: {out[:200]}")
        n = int(m.group(1))
        return {"number": n, "url": out.splitlines()[-1], "state": "opened"}

    def add_comment(self, number: int, body: str) -> None:
        if self.token:
            self._rest("POST", f"/repos/{self.repo}/issues/{number}/comments", {"body": body})
            return
        self._run_gh("issue", "comment", str(number), "--repo", self.repo,
                     "--body-file", "-", stdin=body)

    def last_comment_hash(self, number: int) -> str | None:
        if self.token:
            data = self._rest("GET", f"/repos/{self.repo}/issues/{number}/comments?per_page=30")
            bodies = [c.get("body") or "" for c in data] if isinstance(data, list) else []
        else:
            raw = self._run_gh("issue", "view", str(number), "--repo", self.repo,
                               "--json", "comments")
            data = json.loads(raw or "{}")
            bodies = [c.get("body") or "" for c in data.get("comments", [])]
        for body in reversed(bodies):
            h = comment_hash(body)
            if h:
                return h
        return None

    def close_issue(self, number: int) -> None:
        if self.token:
            self._rest("PATCH", f"/repos/{self.repo}/issues/{number}", {"state": "closed"})
            return
        self._run_gh("issue", "close", str(number), "--repo", self.repo)

    def get_issue_detail(self, number: int) -> dict[str, Any]:
        if self.token:
            data = self._rest("GET", f"/repos/{self.repo}/issues/{number}")
            comments = self._rest("GET", f"/repos/{self.repo}/issues/{number}/comments?per_page=50")
            bodies = [c.get("body") or "" for c in comments] if isinstance(comments, list) else []
        else:
            raw = self._run_gh("issue", "view", str(number), "--repo", self.repo,
                               "--json", "title,state,body,comments,url")
            data = json.loads(raw or "{}")
            bodies = [c.get("body") or "" for c in data.get("comments", [])]
        latest = None
        for body in reversed(bodies):
            if comment_hash(body):
                latest = body
                break
        return {"number": number, "url": self.issue_url(number),
                "title": data.get("title") or "", "state": data.get("state") or "",
                "description": data.get("body") or "",
                "latest_comment": latest}


def make_provider(ctx: dict[str, Any]):
    if ctx["provider"] == "gitlab":
        return GitLabProvider(ctx)
    if ctx["provider"] == "github":
        return GitHubProvider(ctx)
    raise TodoSyncError(f"不支持的 provider: {ctx['provider']}")


# ---------------------------------------------------------------------------
# 同步主流程
# ---------------------------------------------------------------------------

def sync(data: dict[str, Any], ctx: dict[str, Any], *, dry_run: bool = False,
         state_file: Path | None = None, now: str | None = None) -> dict[str, Any]:
    wf = str(data.get("workflow_id") or "").strip()
    if not wf:
        raise TodoSyncError("输入 JSON 缺少 workflow_id")
    tk = str(data.get("task_key") or DEFAULT_TASK_KEY)
    title = str(data.get("title") or "").strip()
    action = str(data.get("action") or "auto").lower()
    if action not in ("auto", "create", "update", "close"):
        raise TodoSyncError(f"不支持的 action: {action}")
    close_requested = action == "close" or bool(data.get("close"))

    provider = make_provider(ctx)
    sp = state_file or state_path(ctx["repo_path"])
    state = load_state(sp)
    key = f"{wf}::{tk}"
    rec = state["issues"].get(key)
    if rec and (rec.get("provider") != ctx["provider"] or rec.get("repo") != ctx["repo"]):
        rec = None

    issue: dict[str, Any] | None = None
    bound_from = None
    if rec and rec.get("issue_number"):
        issue = {"number": int(rec["issue_number"]), "url": rec.get("url") or provider.issue_url(int(rec["issue_number"]))}
        bound_from = "state"
    elif data.get("issue_number"):
        n = int(data["issue_number"])
        issue = {"number": n, "url": provider.issue_url(n)}
        bound_from = "input"
    else:
        matches = provider.find_issue(wf, tk)
        if len(matches) > 1:
            nums = ", ".join(f"#{m['number']}" for m in matches)
            raise TodoSyncError(f"发现多张同 marker 的 Issue（{nums}），需人工裁决，未创建/未更新")
        if len(matches) == 1:
            issue = matches[0]
            bound_from = "marker"

    def _record(n: int, url: str, last_hash: str | None, st: str | None = None) -> None:
        state["issues"][key] = {
            "provider": ctx["provider"], "repo": ctx["repo"],
            "issue_number": n, "url": url,
            "last_comment_hash": last_hash, "state": st,
            "updated_at": _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        save_state(sp, state)

    if issue is None:
        if action in ("update", "close"):
            raise TodoSyncError(f"未找到 workflow_id={wf} task_key={tk} 的已有 Issue，无法 {action}")
        if not title:
            raise TodoSyncError("创建 Issue 需要 title")
        body = render_issue_body(data)
        labels = [str(x) for x in (data.get("labels") or [])]
        if dry_run:
            return {"action": "would_create", "provider": ctx["provider"], "repo": ctx["repo"],
                    "workflow_id": wf, "task_key": tk, "title": title}
        created = provider.create_issue(title, body, labels)
        # 正文已包含当前快照，记录快照 hash 让同一内容再次同步返回 unchanged
        _record(created["number"], created["url"], snapshot_hash(data), created.get("state"))
        return {"action": "created", "provider": ctx["provider"], "repo": ctx["repo"],
                "issue_number": created["number"], "url": created["url"],
                "workflow_id": wf, "task_key": tk, "bound_from": "new"}

    n, url = int(issue["number"]), issue["url"]
    if close_requested:
        comment = render_comment(data, now)
        h = comment_hash(comment)
        if dry_run:
            return {"action": "would_close", "provider": ctx["provider"], "repo": ctx["repo"],
                    "issue_number": n, "url": url, "workflow_id": wf, "task_key": tk}
        provider.add_comment(n, comment)
        provider.close_issue(n)
        _record(n, url, h, "closed")
        return {"action": "closed", "provider": ctx["provider"], "repo": ctx["repo"],
                "issue_number": n, "url": url, "workflow_id": wf, "task_key": tk,
                "bound_from": bound_from}

    comment = render_comment(data, now)
    h = comment_hash(comment)
    last_h = rec.get("last_comment_hash") if rec else None
    if last_h is None and bound_from != "input":
        try:
            last_h = provider.last_comment_hash(n)
        except TodoSyncError:
            last_h = None
    if last_h == h:
        return {"action": "unchanged", "provider": ctx["provider"], "repo": ctx["repo"],
                "issue_number": n, "url": url, "workflow_id": wf, "task_key": tk}
    if dry_run:
        return {"action": "would_update", "provider": ctx["provider"], "repo": ctx["repo"],
                "issue_number": n, "url": url, "workflow_id": wf, "task_key": tk,
                "bound_from": bound_from}
    provider.add_comment(n, comment)
    _record(n, url, h, rec.get("state") if rec else None)
    return {"action": "updated", "provider": ctx["provider"], "repo": ctx["repo"],
            "issue_number": n, "url": url, "workflow_id": wf, "task_key": tk,
            "bound_from": bound_from}


# ---------------------------------------------------------------------------
# 查看当前分支 ToDo（show / bbb）
# ---------------------------------------------------------------------------

def _md_section(md: str, heading: str) -> list[str]:
    """取 markdown 中某个 `## heading` / `### heading` 下的非空行（到下一个标题为止）。"""
    out: list[str] = []
    inside = False
    for line in (md or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            if inside:
                break
            if stripped.lstrip("#").strip().startswith(heading):
                inside = True
            continue
        if inside and stripped:
            out.append(stripped)
    return out


def _checklist(lines: list[str]) -> list[str]:
    return [x for x in lines if x.startswith("- [") or x.startswith("* [")]


def parse_issue_todo(description: str) -> dict[str, Any]:
    """从 Issue 描述解析 ToDo / 需要人确认 / 延后执行 区块。"""
    return {
        "todo": _checklist(_md_section(description, "ToDo")),
        "confirm": _checklist(_md_section(description, "需要人确认")),
        "deferred": _md_section(description, "延后执行"),
    }


def parse_progress_comment(comment: str | None) -> dict[str, Any]:
    """解析最新进度评论里的 已完成/进行中/阻塞/待确认/下一步。"""
    if not comment:
        return {}
    ts = ""
    m = re.search(r"^##\s*进度更新\s*(.+)$", comment, re.M)
    if m:
        ts = m.group(1).strip()
    sections = {}
    for name in ("已完成", "进行中", "阻塞", "待确认（需要人）", "下一步"):
        items = _md_section(comment, name)
        if items:
            sections[name] = items
    return {"time": ts, "sections": sections}


ISSUE_URL_RE = re.compile(r"https?://[^\s)\]>]+?/(?:-/)?issues/(\d+)")
WORKFLOW_RE = re.compile(r"workflow_id\s*[=:]\s*`?([\w.\-]+)`?")
TASK_KEY_RE = re.compile(r"task_key\s*[=:]\s*`?([\w.\-]+)`?")


def find_local_entry_todo(repo_path: str) -> list[dict[str, Any]]:
    """离线回退：扫描 docs/agent-tasks/*/entry.md 的 ToDo 复选框。

    同时解析 entry.md 里记录的 Issue 链接（跨机器/新 clone 没有本地
    todo-sync-state.json 时，仍能靠它找到远端 Issue）与 workflow_id/task_key。
    """
    root = Path(repo_path) / "docs" / "agent-tasks"
    out: list[dict[str, Any]] = []
    if not root.is_dir():
        return out
    for p in sorted(root.rglob("entry.md")):
        text = p.read_text(encoding="utf-8", errors="replace")
        items: list[str] = []
        for heading in ("未完成 ToDo", "ToDo"):
            items = _checklist(_md_section(text, heading))
            if items:
                break
        m = ISSUE_URL_RE.search(text)
        wm = WORKFLOW_RE.search(text)
        tm = TASK_KEY_RE.search(text)
        if items or m:
            out.append({
                "path": str(p),
                "items": items,
                "issue_number": int(m.group(1)) if m else None,
                "workflow_id": wm.group(1) if wm else None,
                "task_key": tm.group(1) if tm else None,
            })
    return out


def render_show(ctx: dict[str, Any], branch: str,
                records: list[dict[str, Any]], offline_note: str | None = None) -> str:
    lines = [f"分支: {branch}", f"仓库: {ctx['repo']} ({ctx['provider']})", ""]
    if offline_note:
        lines += [f"（{offline_note}）", ""]
    for rec in records:
        if rec.get("error"):
            lines += [f"Issue #{rec['number']} 读取失败: {rec['error']}", ""]
            continue
        lines.append(f"Issue #{rec['number']} [{rec.get('state')}] {rec.get('title')}")
        lines.append(f"  {rec.get('url')}")
        td = rec["parsed"]
        if td["todo"]:
            lines.append("  ToDo:")
            lines += [f"    {x}" for x in td["todo"]]
        if td["confirm"]:
            lines.append("  需要人确认:")
            lines += [f"    {x}" for x in td["confirm"]]
        if td["deferred"]:
            lines.append("  延后执行:")
            lines += [f"    {x}" for x in td["deferred"]]
        prog = rec.get("progress") or {}
        if prog.get("sections"):
            when = f" {prog['time']}" if prog.get("time") else ""
            lines.append(f"  最新进度（{when.strip() or '无时间'}）:")
            for name, items in prog["sections"].items():
                lines.append(f"    {name}:")
                lines += [f"      {x}" for x in items]
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def current_branch(repo_path: str) -> str:
    """当前分支名；没有提交（HEAD 未解析）时退回 symbolic-ref。"""
    try:
        return git_output(repo_path, "rev-parse", "--abbrev-ref", "HEAD")
    except TodoSyncError:
        try:
            return git_output(repo_path, "symbolic-ref", "--short", "HEAD")
        except TodoSyncError:
            return "(unknown)"


def show_todos(ctx: dict[str, Any], *, state_file: Path | None = None,
               offline: bool = False) -> str:
    """输出当前分支对应的 ToDo 列表文本。

    取数顺序：本 worktree 的 todo-sync-state.json 绑定记录 → entry.md 里记录的
    Issue 链接（换机器/新 clone 时用）→ 本地 entry.md 复选框。
    """
    branch = current_branch(ctx["repo_path"])
    sp = state_file or state_path(ctx["repo_path"])
    state = load_state(sp)
    entries = []
    for key, rec in (state.get("issues") or {}).items():
        if rec.get("provider") == ctx["provider"] and rec.get("repo") == ctx["repo"]:
            entries.append((key, rec))
    local = find_local_entry_todo(ctx["repo_path"])
    records: list[dict[str, Any]] = []
    offline_note: str | None = None
    provider = None
    if not offline:
        try:
            provider = make_provider(ctx)
        except TodoSyncError as exc:
            offline_note = f"无法访问远端: {exc}"

    def _add_detail(number: int) -> None:
        detail = provider.get_issue_detail(number)  # type: ignore[union-attr]
        detail["parsed"] = parse_issue_todo(detail.get("description") or "")
        detail["progress"] = parse_progress_comment(detail.get("latest_comment"))
        records.append(detail)

    if entries and provider is not None:
        for _key, rec in entries:
            n = int(rec["issue_number"])
            try:
                _add_detail(n)
            except TodoSyncError as exc:
                records.append({"number": n, "url": rec.get("url") or "",
                                "error": str(exc)})
    if not records and provider is not None:
        # 没有本地状态（例如换了一台电脑）：用 entry.md 里的 Issue 链接
        for item in local:
            n = item.get("issue_number")
            if not n:
                continue
            try:
                _add_detail(int(n))
            except TodoSyncError as exc:
                offline_note = f"读取 entry.md 链接的 Issue #{n} 失败: {exc}"
    if not records:
        lines = [f"分支: {branch}", f"仓库: {ctx['repo']} ({ctx['provider']})", ""]
        if offline_note:
            lines += [f"（{offline_note}；以下为本地任务看板）", ""]
        if not local:
            lines.append("当前分支没有已绑定的 Issue，也没找到 docs/agent-tasks/*/entry.md 的 ToDo。")
            return "\n".join(lines) + "\n"
        for item in local:
            lines.append(f"本地任务看板: {item['path']}")
            lines += [f"  {x}" for x in item["items"]]
            lines.append("")
        return "\n".join(lines).rstrip() + "\n"
    return render_show(ctx, branch, records, offline_note)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _read_input(path: str) -> dict[str, Any]:
    if path == "-":
        raw = sys.stdin.read()
    else:
        raw = Path(path).read_text(encoding="utf-8")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise TodoSyncError(f"输入 JSON 解析失败: {exc}") from None
    if not isinstance(data, dict):
        raise TodoSyncError("输入 JSON 顶层必须是对象")
    return data


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="会话 ToDo 同步到 GitLab/GitHub Issue")
    sub = ap.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("detect", help="根据 git 远端判断 provider/repo")
    d.add_argument("--repo", default=".")
    d.add_argument("--remote", default="origin")
    d.add_argument("--provider", default=None, help="覆盖识别结果：gitlab|github")

    s = sub.add_parser("sync", help="创建/更新/关闭 Issue")
    s.add_argument("--input", required=True, help="输入 JSON 路径，- 表示 stdin")
    s.add_argument("--repo", default=".")
    s.add_argument("--remote", default="origin")
    s.add_argument("--provider", default=None, help="覆盖识别结果：gitlab|github")
    s.add_argument("--dry-run", action="store_true", help="只读检查，不写远端与状态")
    s.add_argument("--state-file", default=None, help="覆盖状态文件路径（测试用）")

    sh = sub.add_parser("show", help="输出当前分支对应的 ToDo 列表")
    sh.add_argument("--repo", default=".")
    sh.add_argument("--remote", default="origin")
    sh.add_argument("--provider", default=None, help="覆盖识别结果：gitlab|github")
    sh.add_argument("--offline", action="store_true", help="不访问远端，只读本地 entry.md")
    sh.add_argument("--state-file", default=None, help="覆盖状态文件路径（测试用）")

    args = ap.parse_args(argv)
    try:
        ctx = detect_context(args.repo, args.remote, args.provider)
        if args.cmd == "detect":
            out = {k: ctx[k] for k in ("remote", "remote_url", "host", "repo",
                                       "web_base", "provider", "provider_inferred",
                                       "api_base", "token_available")}
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "show":
            sf = Path(args.state_file).expanduser().resolve() if args.state_file else None
            print(show_todos(ctx, state_file=sf, offline=args.offline), end="")
            return 0
        data = _read_input(args.input)
        sf = Path(args.state_file).expanduser().resolve() if args.state_file else None
        result = sync(data, ctx, dry_run=args.dry_run, state_file=sf)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except TodoSyncError as exc:
        print(f"todo_sync 错误: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
