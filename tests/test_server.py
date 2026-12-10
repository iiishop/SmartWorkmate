from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import socket
import sys
from pathlib import Path
from threading import Thread
from time import monotonic, sleep

import httpx
import pytest
import uvicorn

from smartworkmate.backends import BackendRegistry, CodexBackend
from smartworkmate.server import create_app
from smartworkmate.worktree import git


@pytest.fixture
def http_server():
    servers = []

    def start(repo, **options):
        app = create_app(repo, **options)
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(
            app, log_level="critical", proxy_headers=False,
        ))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]})
        thread.start()
        servers.append((server, thread, listener))
        deadline = monotonic() + 8
        while not server.started and thread.is_alive() and monotonic() < deadline:
            sleep(0.01)
        assert server.started
        return f"http://127.0.0.1:{port}"

    yield start

    for server, thread, listener in reversed(servers):
        server.should_exit = True
        thread.join(timeout=8)
        listener.close()
        assert not thread.is_alive(), "Uvicorn did not shut down"


def test_health_project_routes_and_local_origin(verification_repo, http_server, tmp_path):
    url = http_server(verification_repo)
    with httpx.Client(base_url=url) as client:
        sha = git(verification_repo, "rev-parse", "HEAD")
        assert client.get("/api/health").json() == {
            "status": "ok", "version": "0.2.0",
            "repo_root": str(verification_repo), "head_sha": sha,
        }
        assert client.get("/api/project").json() == {
            "repo_root": str(verification_repo), "branch": "main", "head_sha": sha, "clean": True,
        }
        assert client.get("/").status_code == 200
        assert "SmartWorkmate" in client.get("/").text
        assert client.get("/api/tasks").json() == {"tasks": []}
        assert client.get("/api/tasks/missing").status_code == 404
        assert client.get("/api/not-an-endpoint").status_code == 404
        assert client.get("/api/worktrees").json() == {"worktrees": []}
        assert client.get("/api/health", headers={"Host": "external.example"}).status_code == 400
        assert client.post("/api/demo/fail-rework-pass", headers={
            "Origin": "https://outside.example",
        }).status_code == 403
        assert client.post("/api/demo/fail-rework-pass", headers={
            "Sec-Fetch-Site": "cross-site",
        }).status_code == 403
        assert client.post("/api/project", json={"repo_root": str(tmp_path / "missing")}).status_code == 422
        assert client.get("/api/health").json()["head_sha"] == sha
        other = tmp_path / "other-repo"
        other.mkdir()
        git(other, "init", "--initial-branch=dev")
        git(other, "-c", "user.name=Test", "-c", "user.email=test@localhost",
            "commit", "--allow-empty", "-m", "Other project")
        selection = client.post("/api/project", json={"repo_root": str(other)})
        assert selection.status_code == 200
        assert selection.json()["branch"] == "dev"
        assert client.get("/api/health").json()["repo_root"] == str(other)


def test_static_assets_stay_under_page_root(verification_repo, http_server, tmp_path):
    assets = tmp_path / "console"
    scripts = assets / "assets"
    scripts.mkdir(parents=True)
    (assets / "index.html").write_text("<h1>Console fixture</h1>", encoding="utf-8")
    (scripts / "app.js").write_text("console.log('fixture')", encoding="utf-8")
    url = http_server(verification_repo, static_dir=assets)
    with httpx.Client(base_url=url) as client:
        assert "<h1>Console fixture</h1>" in client.get("/").text
        assert "console.log" in client.get("/assets/app.js").text
        assert client.get("/assets/missing.js").status_code == 404
        assert client.get("/api/health").json()["status"] == "ok"


def test_lint_returns_normalized_sha_locations_and_human_readable_checks(verification_repo, http_server):
    url = http_server(verification_repo)
    source = (
        "using python;\r\n"
        "test feature.add as add;\r\n"
        "given {}\r\n"
        "expect { add(2, 3) == 5 and true == true; }\r\n--FIN--\r\n"
    )
    checks = [{"kind": "exit_code", "command": [sys.executable, "-c", "print('hello')"]}]
    with httpx.Client(base_url=url) as client:
        response = client.post(
            "/api/asl/lint", json={"asl_spec": source, "title": "加法", "suite_checks": checks},
        )
        assert response.status_code == 200
        lint = response.json()
        assert lint["valid"] and lint["errors"] == []
        assert lint["assertions_count"] == 2
        assert lint["human_checks"][0] == "检查 add(2, 3) 的输出是否等于 5"
        assert len(lint["human_checks"]) == 3 and "退出码是否为 0" in lint["human_checks"][2]
        assert "def test_statement_1" in lint["compiled_tests_preview"]
        assert len(lint["spec_sha256"]) == 64
        assert lint["fin_normalized_preview"].endswith("\n--FIN--")
        assert "\r" not in lint["fin_normalized_preview"]

        task = client.post("/api/tasks", json={
            "task_id": "check-add", "title": "加法", "backend": "local",
            "asl_spec": lint["fin_normalized_preview"], "suite_checks": checks, "freeze_fin": True,
        })
        assert task.status_code == 201, task.text
        assert task.json()["spec_sha256"] == lint["spec_sha256"]

        semantic = client.post("/api/asl/lint", json={
            "asl_spec": "using python;\ngiven {}\nexpect {\n  absent(3) == 4;\n}",
        }).json()
        assert not semantic["valid"] and semantic["errors"][0]["line"] == 4
        lexical = client.post("/api/asl/lint", json={
            "asl_spec": "\nusing python;\ngiven {}\nexpect { @ == 0; }",
        }).json()
        assert not lexical["valid"] and lexical["errors"][0]["line"] == 4
        text = client.post("/api/asl/lint", json={
            "asl_spec": 'using python; given {} expect { "中国😀" == "中国😀"; }',
        }).json()
        assert text["valid"] and "中国" in text["human_checks"][0]


def test_task_draft_edit_freeze_reject_and_release(verification_repo, http_server):
    url = http_server(verification_repo)
    with httpx.Client(base_url=url) as client:
        draft = client.post("/api/tasks/draft-from-goal", json={
            "goal": "确认 `feature.add(2, 3) == 5`", "backend": "demo",
        })
        assert draft.status_code == 200, draft.text
        generated = draft.json()
        assert generated["generated_by"] == "template"
        assert "add(2, 3)" in generated["human_checks"][0]
        fields = {"title", "description", "asl_spec", "suite_checks", "protected_paths", "max_attempts"}
        definition = {field: generated[field] for field in fields}
        task = client.post("/api/tasks", json={"task_id": "edited", **definition})
        assert task.status_code == 201 and task.json()["status"] == "DRAFT"
        url_task = "/api/tasks/edited"
        changes = {
            "title": "更新目标", "description": "修改摘要",
            "asl_spec": "using python; given {} expect { 2 == 2; }",
            "suite_checks": [{"kind": "pytest", "path": "tests/test_feature.py"}],
            "protected_paths": ["sample.bin"], "backend": "local", "max_attempts": 4,
        }
        edit = client.patch(url_task, json=changes)
        assert edit.status_code == 200
        for key in ("title", "description", "asl_spec", "backend", "max_attempts"):
            assert edit.json()[key] == changes[key]
        assert "sample.bin" in edit.json()["protected_paths"]
        assert edit.json()["suite_checks"][0]["kind"] == "pytest"
        assert client.post(f"{url_task}/run").status_code == 409
        assert client.post(f"{url_task}/freeze", json={"freeze": True}).json()["fin_frozen"]
        for patch in (changes, {"backend": "demo"}, {"archived": True}, {"max_attempts": 1}):
            response = client.patch(url_task, json=patch)
            assert response.status_code == 409
            assert "--FIN--" in response.json()["detail"]
        assert client.get(url_task).json()["title"] == "更新目标"
        assert client.post(f"{url_task}/freeze", json={"freeze": False}).json()["status"] == "DRAFT"
        assert client.patch(url_task, json={"archived": True}).json()["archived"]


@pytest.mark.parametrize("source", ["", " \r\n--FIN--\r\n"])
def test_http_requires_user_supplied_acceptance_to_freeze_and_run(
    verification_repo, http_server, source,
):
    url = http_server(verification_repo)
    request = {"task_id": "sales-report", "title": "生成销售汇总文件 sales.csv", "asl_spec": source}
    with httpx.Client(base_url=url) as client:
        response = client.post("/api/tasks", json={**request, "freeze_fin": True})
        assert response.status_code == 422
        assert "请至少添加一条验收条件" in response.json()["detail"]
        assert client.get("/api/tasks").json() == {"tasks": []}

        response = client.post("/api/tasks", json=request)
        assert response.status_code == 201
        draft = response.json()
        assert draft["status"] == "DRAFT" and draft["asl_spec"] == source
        assert draft["suite_checks"] == []
        task_url = "/api/tasks/sales-report"
        assert client.post(f"{task_url}/freeze", json={"freeze": True}).status_code == 422
        assert client.post(f"{task_url}/run").status_code == 409
        assert client.post(f"{task_url}/verify").status_code == 409
        assert client.get(f"{task_url}/proof").json()["proof"] is None
        assert client.get("/api/worktrees").json() == {"worktrees": []}

        check = {"kind": "file_sha256", "path": "sales.csv", "sha256": "0" * 64}
        assert client.patch(task_url, json={"suite_checks": [check]}).status_code == 200
        frozen = client.post(f"{task_url}/freeze", json={"freeze": True}).json()
        assert frozen["status"] == "FROZEN" and frozen["fin_frozen"]
        assert frozen["asl_spec"] == source
        assert len(frozen["suite_checks"]) == 1 and frozen["suite_checks"][0]["path"] == "sales.csv"
        checked = client.post(f"{task_url}/run").json()
        assert checked["status"] == "BLOCKED" and checked["latest_proof"] is None
        assert "sales.csv" in checked["last_error"]
        assert not list(Path(checked["worktree_path"]).glob("swm_demo_*.py"))


def test_agent_draft_validates_output_and_falls_back(verification_repo, http_server, monkeypatch):
    adapter = CodexBackend()
    seen = []

    def generate(prompt, cwd):
        seen.append((prompt, cwd))
        if len(seen) == 2:
            return "invalid"
        return json.dumps({
            "title": "Agent draft", "description": "Addition",
            "asl_spec": "using python; given {} expect { 2 == 2; }",
            "suite_checks": [], "protected_paths": [], "max_attempts": 2,
            "rationale": "Draft with an assertion",
        })

    monkeypatch.setattr(adapter, "draft", generate)
    url = http_server(verification_repo, registry=BackendRegistry([adapter]))
    with httpx.Client(base_url=url) as client:
        first = client.post("/api/tasks/draft-from-goal", json={
            "goal": "Fix additions", "backend": "codex", "repo_hint": "math code",
        }).json()
        assert first["generated_by"] == "codex"
        assert first["human_checks"]
        assert "math code" in seen[0][0] and seen[0][1] == verification_repo
        fallback = client.post("/api/tasks/draft-from-goal", json={
            "goal": "Fix additions", "backend": "codex",
        }).json()
        assert fallback["generated_by"] == "template" and fallback["human_checks"]
        assert client.post("/api/asl/lint", json={
            "asl_spec": fallback["asl_spec"], "suite_checks": fallback["suite_checks"],
        }).json()["valid"]


def _events(lines):
    for line in lines:
        if line.startswith("data: "):
            yield json.loads(line[6:])


def test_live_sse_replay_demo_and_cleanup(verification_repo, http_server):
    url = http_server(verification_repo)
    with httpx.Client(base_url=url, timeout=12) as events, ThreadPoolExecutor() as pool:
        with events.stream("GET", "/api/events") as stream:
            assert stream.headers["content-type"].startswith("text/event-stream")
            lines = stream.iter_lines()
            assert next(lines) == ": connected"
            response = pool.submit(httpx.post, f"{url}/api/demo/fail-rework-pass", timeout=12)
            updates = []
            for item in _events(lines):
                updates.append(item)
                if item["type"] == "run.completed":
                    break
        task = response.result(timeout=12).json()
        assert task["status"] == "PASSED"
        assert task["worktree_active"]
        assert all(item["task_id"] == task["task_id"] for item in updates)
        assert all(set(item) == {
            "id", "type", "task_id", "attempt", "gate_index", "gate_status",
            "title", "message", "timestamp", "payload",
        } for item in updates)
        kinds = [item["type"] for item in updates]
        assert kinds.index("run.started") < kinds.index("rework.triggered") < kinds.index("proof.signed")
        assert kinds[-1] == "run.completed"
        gate_updates = [item for item in updates if item["type"] == "gate.updated"]
        assert {item["gate_index"] for item in gate_updates if item["attempt"] == 2} == set(range(5))
        assert "41 == 42" in next(item["message"] for item in updates if item["type"] == "rework.triggered")

        with events.stream("GET", "/api/events", headers={"Last-Event-ID": updates[-2]["id"]}) as replay:
            assert next(_events(replay.iter_lines())) == updates[-1]

        proof = events.get(f"/api/tasks/{task['task_id']}/proof").json()
        assert not proof["stale"] and proof["proof"]["head_sha"] == task["latest_proof"]["head_sha"]
        [summary] = events.get("/api/tasks").json()["tasks"]
        assert summary["status"] == "PASSED" and summary["stale"] is False
        assert events.post(f"/api/tasks/{task['task_id']}/verify").json()["status"] == "PASSED"
        worktrees = events.get("/api/worktrees").json()["worktrees"]
        assert worktrees[0]["task_id"] == task["task_id"]
        cleanup = events.delete(f"/api/worktrees/{task['task_id']}")
        assert cleanup.status_code == 200 and cleanup.json()["cleaned"]
        assert not Path(task["worktree_path"]).exists()
        assert events.get(f"/api/tasks/{task['task_id']}/proof").json()["stale"]
        [summary] = events.get("/api/tasks").json()["tasks"]
        assert summary["status"] == "PASSED" and summary["stale"] is True
        assert events.post(f"/api/worktrees/{task['task_id']}/cleanup").json()["cleaned"] is False


def test_active_task_locks_mutation_across_http_requests(verification_repo, http_server):
    url = http_server(verification_repo)
    with httpx.Client(base_url=url, timeout=12) as client, ThreadPoolExecutor() as pool:
        created = client.post("/api/tasks", json={
            "task_id": "locked",
            "title": "Check active locking",
            "backend": "local",
            "freeze_fin": True,
            "command": [sys.executable, "-c", "import time; time.sleep(1)"],
            "asl_spec": "using python; given {} expect { 1 == 1; }",
        })
        assert created.status_code == 201
        with client.stream("GET", "/api/events") as stream:
            lines = stream.iter_lines()
            assert next(lines) == ": connected"
            running = pool.submit(httpx.post, f"{url}/api/tasks/locked/run", timeout=12)
            assert next(item for item in _events(lines) if item["type"] == "run.started")["task_id"] == "locked"
            assert httpx.post(f"{url}/api/tasks/locked/run").status_code == 409
            assert httpx.post(f"{url}/api/tasks/locked/freeze", json={"freeze": False}).status_code == 409
            assert httpx.delete(f"{url}/api/worktrees/locked").status_code == 409
        assert running.result(timeout=12).json()["status"] == "PASSED"
