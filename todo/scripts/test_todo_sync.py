#!/usr/bin/env python3
"""todo_sync.py 的单元与合同测试（只用标准库，不访问真实网络）。"""

from __future__ import annotations

import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
MOD_PATH = HERE / "todo_sync.py"
spec = importlib.util.spec_from_file_location("todo_sync", MOD_PATH)
ts = importlib.util.module_from_spec(spec)
assert spec and spec.loader
spec.loader.exec_module(ts)  # type: ignore[union-attr]


SAMPLE = {
    "workflow_id": "wf-1363-pke",
    "task_key": "phase2",
    "title": "feat(rf): Phase 2 PKE 8 kbps 帧格式、40 ms 时隙与 N≤6",
    "goal": "把 PKE 高频发射切到 1.3.6.3 目标",
    "scope": "只改 PKE 4 个文件；不改 RKE",
    "branch": "feature/req-1363-pke",
    "short_sha": "2286a54",
    "location": "docs/agent-tasks/req-1363-pke/entry.md",
    "todo": [
        {"text": "代码与主机测试", "done": True, "evidence": "8db53d3"},
        {"text": "ChessDE 构建烧录", "done": False},
        {"text": "台架抓包 AC-201~203", "done": False},
    ],
    "confirm": [
        {"question": "是否 push 分支并建 MR？", "options": "push 后建 MR", "needs": "用户"},
    ],
    "evidence": "tests/pke_1363 10/10 OK",
}


class RemoteParsingTest(unittest.TestCase):
    def test_gitlab_http_with_port(self):
        r = ts.parse_remote_url("http://171.43.138.77:8880/wangguodong/ylr008.git")
        self.assertEqual(r["host"], "171.43.138.77:8880")
        self.assertEqual(r["repo"], "wangguodong/ylr008")
        self.assertEqual(r["web_base"], "http://171.43.138.77:8880/wangguodong/ylr008")

    def test_github_https_and_ssh(self):
        for url in ("https://github.com/owner/repo.git", "git@github.com:owner/repo.git",
                    "ssh://git@github.com/owner/repo.git"):
            r = ts.parse_remote_url(url)
            self.assertEqual(r["repo"], "owner/repo", url)
            self.assertEqual(r["host"], "github.com", url)

    def test_gitlab_nested_group(self):
        r = ts.parse_remote_url("https://gitlab.com/group/sub/repo")
        self.assertEqual(r["repo"], "group/sub/repo")

    def test_credentials_stripped(self):
        r = ts.parse_remote_url("http://user:secret@host.local:8080/a/b.git")
        self.assertNotIn("secret", json.dumps(r))
        self.assertEqual(r["host"], "host.local:8080")

    def test_reject_invalid(self):
        with self.assertRaises(ts.TodoSyncError):
            ts.parse_remote_url("not-a-url")
        with self.assertRaises(ts.TodoSyncError):
            ts.parse_remote_url("https://github.com/onlyowner")

    def test_provider_detection(self):
        self.assertEqual(ts.detect_provider("github.com"), ("github", False))
        self.assertEqual(ts.detect_provider("gitlab.com"), ("gitlab", False))
        prov, inferred = ts.detect_provider("171.43.138.77:8880")
        self.assertEqual(prov, "gitlab")
        self.assertTrue(inferred)
        self.assertEqual(ts.detect_provider("x.local", explicit="github"), ("github", False))


class RenderTest(unittest.TestCase):
    def test_issue_body_has_marker_sections_and_checkboxes(self):
        body = ts.render_issue_body(SAMPLE)
        self.assertTrue(body.startswith("<!-- todo-sync:v1 workflow_id=wf-1363-pke task_key=phase2 -->"))
        for frag in ("## 目标", "## 范围与边界", "## ToDo", "- [x] 代码与主机测试 — 8db53d3",
                     "- [ ] ChessDE 构建烧录", "## 需要人确认", "是否 push 分支并建 MR？",
                     "## 证据", "- 分支: feature/req-1363-pke", "- 短 SHA: 2286a54"):
            self.assertIn(frag, body)

    def test_comment_marker_hash_and_determinism(self):
        c1 = ts.render_comment(SAMPLE, now="2026-12-18 20:00 UTC")
        c2 = ts.render_comment(SAMPLE, now="2026-12-18 20:05 UTC")
        self.assertRegex(c1.splitlines()[0],
                         r"^<!-- todo-sync:update:v1 workflow_id=wf-1363-pke task_key=phase2 hash=[0-9a-f]{12} -->$")
        self.assertIn("## 进度更新 2026-12-18 20:00 UTC", c1)
        self.assertIn("### 已完成", c1)
        self.assertIn("### 进行中", c1)
        self.assertIn("### 待确认（需要人）", c1)
        # 内容相同、时间戳不同 → hash 相同（可去重）
        self.assertEqual(ts.comment_hash(c1), ts.comment_hash(c2))
        c3 = ts.render_comment({**SAMPLE, "doing": ["新增一项"]}, now="2026-12-18 20:00 UTC")
        self.assertNotEqual(ts.comment_hash(c1), ts.comment_hash(c3))


class FakeGitLab:
    """最小 GitLab REST 假服务：记录写请求并维护一条 issue/notes。"""

    def __init__(self):
        self.issues: dict[int, dict] = {}
        self.notes: dict[int, list] = {}
        self.writes: list[tuple[str, str]] = []
        self.next_iid = 7
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):  # noqa: N802
                return

            def _send(self, obj, code=200):
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _body(self):
                n = int(self.headers.get("Content-Length") or 0)
                return json.loads(self.rfile.read(n) or b"{}")

            def do_GET(self):  # noqa: N802
                path = self.path.split("?", 1)[0]
                if path == "/api/v4/projects/wangguodong%2Fylr008":
                    # 模拟部分自建 GitLab：URL 编码的项目路径返回 500，走搜索回退
                    return self._send({"message": "500 Internal Server Error"}, 500)
                if path == "/api/v4/projects":
                    return self._send([{"id": 50, "path_with_namespace": "wangguodong/ylr008"}])
                if path == "/api/v4/projects/50/issues":
                    return self._send(list(outer.issues.values()))
                if path.startswith("/api/v4/projects/50/issues/") and path.endswith("/notes"):
                    iid = int(path.split("/")[-2])
                    return self._send(list(reversed(outer.notes.get(iid, []))))
                if path.startswith("/api/v4/projects/50/issues/"):
                    iid = int(path.rsplit("/", 1)[-1])
                    if iid in outer.issues:
                        return self._send(outer.issues[iid])
                    return self._send({"message": "not found"}, 404)
                self._send({"message": "not found"}, 404)

            def do_POST(self):  # noqa: N802
                path = self.path.split("?", 1)[0]
                body = self._body()
                outer.writes.append(("POST", path))
                if path == "/api/v4/projects/50/issues":
                    iid = outer.next_iid
                    outer.next_iid += 1
                    issue = {"iid": iid, "title": body["title"], "description": body["description"],
                             "state": "opened",
                             # 自建 GitLab 实际会返回内网域名 http://gitlab/...，脚本应改写为 web_base
                             "web_url": f"http://gitlab/wangguodong/ylr008/-/issues/{iid}"}
                    outer.issues[iid] = issue
                    return self._send(issue, 201)
                if path.startswith("/api/v4/projects/50/issues/") and path.endswith("/notes"):
                    iid = int(path.split("/")[-2])
                    note = {"id": len(outer.notes.get(iid, [])) + 1, "body": body["body"], "system": False}
                    outer.notes.setdefault(iid, []).append(note)
                    return self._send(note, 201)
                self._send({"message": "not found"}, 404)

            def do_PUT(self):  # noqa: N802
                path = self.path.split("?", 1)[0]
                body = self._body()
                outer.writes.append(("PUT", path))
                if path.startswith("/api/v4/projects/50/issues/"):
                    iid = int(path.rsplit("/", 1)[-1])
                    if body.get("state_event") == "close":
                        outer.issues[iid]["state"] = "closed"
                    return self._send(outer.issues[iid])
                self._send({"message": "not found"}, 404)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


class GitLabSyncTest(unittest.TestCase):
    def _ctx(self, port: int) -> dict:
        return {
            "repo_path": "/tmp/unused",
            "remote": "origin",
            "remote_url": "http://gitlab.test/wangguodong/ylr008.git",
            "host": "gitlab.test",
            "repo": "wangguodong/ylr008",
            "web_base": "http://gitlab.test/wangguodong/ylr008",
            "provider": "gitlab",
            "provider_inferred": False,
            "api_base": f"http://127.0.0.1:{port}/api/v4",
        }

    def test_create_update_unchanged_close_idempotent(self):
        with FakeGitLab() as gl, tempfile.TemporaryDirectory() as td:
            ctx = self._ctx(gl.port)
            sf = Path(td) / "state.json"
            p = ts.GitLabProvider(ctx, token="test-token-not-printed")
            orig = ts.make_provider
            ts.make_provider = lambda c: p
            try:
                r1 = ts.sync(SAMPLE, ctx, state_file=sf, now="2026-12-18 20:00 UTC")
                self.assertEqual(r1["action"], "created")
                self.assertEqual(r1["issue_number"], 7)
                # API 返回内网 http://gitlab/... 时必须归一化成仓库 web_base
                self.assertEqual(r1["url"], "http://gitlab.test/wangguodong/ylr008/-/issues/7")
                self.assertNotIn("test-token", json.dumps(r1))
                # 幂等：同一输入再次同步 → unchanged，无新增写请求
                writes = len(gl.writes)
                r2 = ts.sync(SAMPLE, ctx, state_file=sf, now="2026-12-18 20:00 UTC")
                self.assertEqual(r2["action"], "unchanged")
                self.assertEqual(len(gl.writes), writes)
                # 内容变化 → 追加评论
                changed = {**SAMPLE, "doing": ["新增待办"]}
                r3 = ts.sync(changed, ctx, state_file=sf, now="2026-12-18 20:05 UTC")
                self.assertEqual(r3["action"], "updated")
                self.assertEqual(len(gl.notes[7]), 1)
                # dry-run 不写远端/状态
                writes = len(gl.writes)
                r4 = ts.sync({**SAMPLE, "doing": ["另一个变化"]}, ctx, state_file=sf, dry_run=True)
                self.assertEqual(r4["action"], "would_update")
                self.assertEqual(len(gl.writes), writes)
                # 关闭
                r5 = ts.sync({**SAMPLE, "action": "close"}, ctx, state_file=sf, now="2026-12-18 20:10 UTC")
                self.assertEqual(r5["action"], "closed")
                self.assertEqual(gl.issues[7]["state"], "closed")
                saved = json.loads(sf.read_text(encoding="utf-8"))
                self.assertEqual(saved["issues"]["wf-1363-pke::phase2"]["issue_number"], 7)
            finally:
                ts.make_provider = orig

    def test_marker_search_binds_existing_issue(self):
        with FakeGitLab() as gl, tempfile.TemporaryDirectory() as td:
            ctx = self._ctx(gl.port)
            gl.issues[3] = {
                "iid": 3, "title": "old", "state": "opened",
                "description": ts.render_issue_body(SAMPLE),
                "web_url": "http://gitlab.test/wangguodong/ylr008/-/issues/3",
            }
            p = ts.GitLabProvider(ctx, token="t")
            orig = ts.make_provider
            ts.make_provider = lambda c: p
            try:
                r = ts.sync({**SAMPLE, "doing": ["x"]}, ctx, state_file=Path(td) / "s.json")
                self.assertEqual(r["action"], "updated")
                self.assertEqual(r["issue_number"], 3)
                self.assertEqual(r["bound_from"], "marker")
            finally:
                ts.make_provider = orig

    def test_dry_run_create_no_writes(self):
        with FakeGitLab() as gl, tempfile.TemporaryDirectory() as td:
            ctx = self._ctx(gl.port)
            p = ts.GitLabProvider(ctx, token="t")
            orig = ts.make_provider
            ts.make_provider = lambda c: p
            try:
                r = ts.sync(SAMPLE, ctx, dry_run=True, state_file=Path(td) / "s.json")
                self.assertEqual(r["action"], "would_create")
                self.assertEqual(gl.writes, [])
                self.assertFalse((Path(td) / "s.json").exists())
            finally:
                ts.make_provider = orig


class GitHubSyncTest(unittest.TestCase):
    def _make_fake_gh(self, td: Path) -> Path:
        log = td / "gh.log"
        script = td / "gh"
        script.write_text(f"""#!/usr/bin/env python3
import json, sys
args = sys.argv[1:]
open({str(log)!r}, "a").write(" ".join(args) + "\\n")
if args[:2] == ["issue", "list"]:
    print("[]")
elif args[:2] == ["issue", "create"]:
    sys.stdin.read()
    print("https://github.com/o/r/issues/9")
elif args[:2] == ["issue", "view"]:
    print(json.dumps({{"comments": []}}))
elif args[:2] == ["issue", "comment"]:
    sys.stdin.read()
elif args[:2] == ["issue", "close"]:
    pass
else:
    sys.exit(2)
""", encoding="utf-8")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        return log

    def test_gh_create_comment_close(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            log = self._make_fake_gh(td)
            ctx = {"repo_path": str(td), "repo": "o/r", "host": "github.com",
                   "web_base": "https://github.com/o/r", "provider": "github",
                   "api_base": ""}
            old_token = os.environ.pop("GITHUB_TOKEN", None)
            try:
                p = ts.GitHubProvider(ctx, gh_cmd=str(td / "gh"))
                orig = ts.make_provider
                ts.make_provider = lambda c: p
                sf = td / "state.json"
                r1 = ts.sync(SAMPLE, ctx, state_file=sf, now="2026-12-18 20:00 UTC")
                self.assertEqual((r1["action"], r1["issue_number"]), ("created", 9))
                r2 = ts.sync({**SAMPLE, "doing": ["新变化"]}, ctx, state_file=sf,
                             now="2026-12-18 20:05 UTC")
                self.assertEqual(r2["action"], "updated")
                r3 = ts.sync({**SAMPLE, "action": "close"}, ctx, state_file=sf,
                             now="2026-12-18 20:10 UTC")
                self.assertEqual(r3["action"], "closed")
                lines = log.read_text(encoding="utf-8").splitlines()
                self.assertTrue(any(l.startswith("issue create --repo o/r") for l in lines))
                self.assertTrue(any(l.startswith("issue comment 9 --repo o/r") for l in lines))
                self.assertTrue(any(l == "issue close 9 --repo o/r" for l in lines))
            finally:
                ts.make_provider = orig
                if old_token is not None:
                    os.environ["GITHUB_TOKEN"] = old_token


class DetectCliTest(unittest.TestCase):
    def test_detect_gitlab_and_github_remote(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "remote", "add", "origin",
                            "http://171.43.138.77:8880/wangguodong/ylr008.git"], check=True)
            out = subprocess.run([sys.executable, str(MOD_PATH), "detect", "--repo", str(repo)],
                                 capture_output=True, text=True, check=True)
            d = json.loads(out.stdout)
            self.assertEqual(d["provider"], "gitlab")
            self.assertEqual(d["repo"], "wangguodong/ylr008")
            self.assertEqual(d["web_base"], "http://171.43.138.77:8880/wangguodong/ylr008")

            subprocess.run(["git", "-C", str(repo), "remote", "set-url", "origin",
                            "git@github.com:o/r.git"], check=True)
            out = subprocess.run([sys.executable, str(MOD_PATH), "detect", "--repo", str(repo)],
                                 capture_output=True, text=True, check=True)
            d = json.loads(out.stdout)
            self.assertEqual((d["provider"], d["repo"]), ("github", "o/r"))

    def test_help(self):
        p = subprocess.run([sys.executable, str(MOD_PATH), "--help"],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)



class ShowTodosTest(unittest.TestCase):
    """bbb：输出当前分支对应的 ToDo 列表。"""

    def test_parse_issue_todo_and_progress(self):
        body = ts.render_issue_body(SAMPLE)
        parsed = ts.parse_issue_todo(body)
        self.assertIn("- [x] 代码与主机测试 — 8db53d3", parsed["todo"])
        self.assertIn("- [ ] ChessDE 构建烧录", parsed["todo"])
        self.assertTrue(parsed["confirm"])
        c = ts.render_comment(SAMPLE, now="2026-12-18 20:00 UTC")
        prog = ts.parse_progress_comment(c)
        self.assertEqual(prog["time"], "2026-12-18 20:00 UTC")
        self.assertIn("已完成", prog["sections"])
        self.assertIn("进行中", prog["sections"])

    def test_show_from_bound_issue(self):
        with FakeGitLab() as gl, tempfile.TemporaryDirectory() as td:
            td = Path(td)
            subprocess.run(["git", "init", "-q", "-b", "feature/req-1363-pke", str(td)], check=True)
            ctx = {"repo_path": str(td), "repo": "wangguodong/ylr008",
                   "web_base": "http://gitlab.test/wangguodong/ylr008",
                   "provider": "gitlab", "api_base": f"http://127.0.0.1:{gl.port}/api/v4"}
            sf = td / "state.json"
            p = ts.GitLabProvider(ctx, token="t")
            orig = ts.make_provider
            ts.make_provider = lambda c: p
            try:
                r = ts.sync(SAMPLE, ctx, state_file=sf, now="2026-12-18 20:00 UTC")
                self.assertEqual(r["action"], "created")
                out = ts.show_todos(ctx, state_file=sf)
                self.assertIn("分支: feature/req-1363-pke", out)
                self.assertIn("Issue #7 [opened]", out)
                self.assertIn("[x] 代码与主机测试 — 8db53d3", out)
                self.assertIn("[ ] ChessDE 构建烧录", out)
                self.assertIn("需要人确认", out)
                self.assertNotIn("test-token", out)
            finally:
                ts.make_provider = orig

    def test_show_without_state_uses_entry_issue_link(self):
        """换机器/新 clone 没有 todo-sync-state.json 时，靠 entry.md 的 Issue 链接取 ToDo。"""
        with FakeGitLab() as gl, tempfile.TemporaryDirectory() as td:
            td = Path(td)
            subprocess.run(["git", "init", "-q", "-b", "feature/req-1363-pke", str(td)], check=True)
            ctx = {"repo_path": str(td), "repo": "wangguodong/ylr008",
                   "web_base": "http://gitlab.test/wangguodong/ylr008",
                   "provider": "gitlab", "api_base": f"http://127.0.0.1:{gl.port}/api/v4"}
            p = ts.GitLabProvider(ctx, token="t")
            orig = ts.make_provider
            ts.make_provider = lambda c: p
            try:
                ts.sync(SAMPLE, ctx, state_file=td / "state.json", now="2026-12-18 20:00 UTC")
                entry = td / "docs" / "agent-tasks" / "req-1363-pke" / "entry.md"
                entry.parent.mkdir(parents=True)
                entry.write_text(
                    "# 看板\n- 任务跟踪 Issue：[#7](http://gitlab.test/wangguodong/ylr008/-/issues/7)"
                    "（workflow_id=`wf-1363-pke` / task_key=`phase2`）\n",
                    encoding="utf-8")
                out = ts.show_todos(ctx, state_file=td / "absent-state.json")
                self.assertIn("Issue #7 [opened]", out)
                self.assertIn("[x] 代码与主机测试", out)
                self.assertNotIn("test-token", out)
            finally:
                ts.make_provider = orig

    def test_show_offline_falls_back_to_local_entry(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            subprocess.run(["git", "init", "-q", "-b", "feature/x", str(td)], check=True)
            entry = td / "docs" / "agent-tasks" / "task-a" / "entry.md"
            entry.parent.mkdir(parents=True)
            entry.write_text("# 看板\n\n## 未完成 ToDo\n\n- [ ] 台架抓包\n- [x] 代码完成\n", encoding="utf-8")
            ctx = {"repo_path": str(td), "repo": "wangguodong/ylr008",
                   "web_base": "http://gitlab.test/wangguodong/ylr008",
                   "provider": "gitlab", "api_base": ""}
            out = ts.show_todos(ctx, state_file=td / "no-state.json", offline=True)
            self.assertIn("分支: feature/x", out)
            self.assertIn("本地任务看板", out)
            self.assertIn("[ ] 台架抓包", out)
            self.assertIn("[x] 代码完成", out)

    def test_show_no_issue_no_entry(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            subprocess.run(["git", "init", "-q", "-b", "main", str(td)], check=True)
            ctx = {"repo_path": str(td), "repo": "o/r", "web_base": "",
                   "provider": "gitlab", "api_base": ""}
            out = ts.show_todos(ctx, state_file=td / "none.json", offline=True)
            self.assertIn("没有已绑定的 Issue", out)


if __name__ == "__main__":
    unittest.main()
