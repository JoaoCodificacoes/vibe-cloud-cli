"""Offline tests for the CLI layer and the session store.

Run with: python -m unittest discover -s tests -v
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vibe_cloud import cli  # noqa: E402
from vibe_cloud.api import ApiError  # noqa: E402
from vibe_cloud.models import Project, Repository, Session, SessionStatus  # noqa: E402
from vibe_cloud.state import SessionStore, StoredSession, default_store_path  # noqa: E402

PROJECTS = [
    Project(
        project_id="project-1",
        name="Mistral Vibe",
        repositories=(
            Repository(
                repo_url="https://github.com/mistralai/mistral-vibe.git",
                default_branch="main",
            ),
        ),
    ),
    Project(project_id="project-2", name="Other Project"),
]

SESSION = Session(
    session_id="session-1",
    web_session_id="web-1",
    project_id="project-1",
    status="running",
    url="https://chat.mistral.ai/code/sessions/web-1",
)


def run_cli(argv, client, env=None):
    """Run main() with a fake client and captured output."""
    stdout, stderr = io.StringIO(), io.StringIO()
    base_env = {"MISTRAL_API_KEY": "test-key"}
    if env:
        base_env.update(env)
    with tempfile.TemporaryDirectory() as tmp:
        base_env["XDG_CONFIG_HOME"] = tmp
        with mock.patch.dict(os.environ, base_env, clear=True), mock.patch.object(
            cli, "VibeCloudClient", return_value=client
        ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli.main(argv)
        store_path = Path(tmp) / "vibe-cloud" / "sessions.json"
        store_data = (
            json.loads(store_path.read_text()) if store_path.exists() else {}
        )
    return code, stdout.getvalue(), stderr.getvalue(), store_data


class FakeClient:
    def __init__(self, projects=None, session=None, statuses=None, status_error=None):
        self.projects = projects if projects is not None else PROJECTS
        self.session = session or SESSION
        self.statuses = list(statuses or [])
        self.status_error = status_error
        self.create_calls = []

    def list_all_projects(self):
        return self.projects

    def create_session(self, project_id, prompt, repositories):
        self.create_calls.append((project_id, prompt, repositories))
        return self.session

    def get_session(self, session_id):
        if self.status_error is not None:
            raise self.status_error
        if self.statuses:
            return self.statuses.pop(0)
        return SessionStatus(session_id=session_id, status="running")


class AuthTests(unittest.TestCase):
    def test_missing_api_key_is_a_clear_error(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=True), contextlib.redirect_stdout(
            stdout
        ), contextlib.redirect_stderr(stderr):
            code = cli.main(["projects"])
        self.assertEqual(code, 1)
        self.assertIn("MISTRAL_API_KEY", stderr.getvalue())

    def test_api_key_is_never_printed(self):
        client = FakeClient(status_error=ApiError("status 401: unauthorized", 401))
        code, stdout, stderr, _ = run_cli(["status", "session-1"], client)
        self.assertEqual(code, 1)
        self.assertNotIn("test-key", stdout + stderr)


class ProjectsCommandTests(unittest.TestCase):
    def test_human_output_lists_projects_and_repos(self):
        code, stdout, _, _ = run_cli(["projects"], FakeClient())
        self.assertEqual(code, 0)
        self.assertIn("project-1", stdout)
        self.assertIn("Mistral Vibe", stdout)
        self.assertIn("https://github.com/mistralai/mistral-vibe.git (main)", stdout)
        self.assertIn("project-2", stdout)

    def test_json_output(self):
        code, stdout, _, _ = run_cli(["projects", "--json"], FakeClient())
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertEqual(data[0]["id"], "project-1")
        self.assertEqual(
            data[0]["repositories"][0]["repoUrl"],
            "https://github.com/mistralai/mistral-vibe.git",
        )
        self.assertEqual(data[0]["repositories"][0]["defaultBranch"], "main")

    def test_api_error_exits_1(self):
        client = FakeClient()
        client.list_all_projects = mock.Mock(
            side_effect=ApiError("Listing projects failed (status 403): no", 403)
        )
        code, _, stderr, _ = run_cli(["projects"], client)
        self.assertEqual(code, 1)
        self.assertIn("status 403", stderr)


class RunCommandTests(unittest.TestCase):
    def test_run_by_project_name_prints_url_and_stores_session(self):
        client = FakeClient()
        code, stdout, _, store_data = run_cli(
            ["run", "Mistral Vibe", "Fix the bug"], client
        )
        self.assertEqual(code, 0)
        self.assertIn("https://chat.mistral.ai/code/sessions/web-1", stdout)
        self.assertIn("session-1", stdout)

        self.assertEqual(len(client.create_calls), 1)
        project_id, prompt, repos = client.create_calls[0]
        self.assertEqual(project_id, "project-1")
        self.assertEqual(prompt, "Fix the bug")
        self.assertEqual(repos[0].repo_url, "https://github.com/mistralai/mistral-vibe.git")

        record = store_data["session-1"]
        self.assertEqual(record["url"], "https://chat.mistral.ai/code/sessions/web-1")
        self.assertEqual(record["project_id"], "project-1")
        self.assertEqual(record["prompt"], "Fix the bug")

    def test_run_by_project_id(self):
        client = FakeClient()
        code, _, _, _ = run_cli(["run", "project-2", "Hello"], client)
        self.assertEqual(code, 0)
        self.assertEqual(client.create_calls[0][0], "project-2")

    def test_run_json_output(self):
        code, stdout, _, _ = run_cli(
            ["run", "project-1", "Fix the bug", "--json"], FakeClient()
        )
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertEqual(data["sessionId"], "session-1")
        self.assertEqual(data["url"], "https://chat.mistral.ai/code/sessions/web-1")

    def test_unknown_project_lists_available(self):
        code, _, stderr, _ = run_cli(["run", "Nope", "Hi"], FakeClient())
        self.assertEqual(code, 1)
        self.assertIn("No project matches", stderr)
        self.assertIn("Mistral Vibe", stderr)

    def test_ambiguous_project_name_requires_id(self):
        projects = [
            Project(project_id="p1", name="Dup"),
            Project(project_id="p2", name="Dup"),
        ]
        code, _, stderr, _ = run_cli(["run", "Dup", "Hi"], FakeClient(projects=projects))
        self.assertEqual(code, 1)
        self.assertIn("Several projects", stderr)
        self.assertIn("p1", stderr)


class StatusCommandTests(unittest.TestCase):
    def test_status_when_api_exposes_it(self):
        client = FakeClient(
            statuses=[
                SessionStatus(
                    session_id="session-1",
                    status="completed",
                    url="https://chat.mistral.ai/code/sessions/web-1",
                    branch="vibe/session-1",
                    pr_url="https://github.com/o/r/pull/42",
                )
            ]
        )
        code, stdout, _, _ = run_cli(["status", "session-1"], client)
        self.assertEqual(code, 0)
        self.assertIn("completed", stdout)
        self.assertIn("vibe/session-1", stdout)
        self.assertIn("https://github.com/o/r/pull/42", stdout)

    def test_status_not_exposed_falls_back_to_stored_url(self):
        client = FakeClient(status_error=ApiError("not found", 404))
        with tempfile.TemporaryDirectory() as tmp:
            env = {"MISTRAL_API_KEY": "test-key", "XDG_CONFIG_HOME": tmp}
            store = SessionStore(Path(tmp) / "vibe-cloud" / "sessions.json")
            store.save(
                StoredSession(
                    session_id="session-1",
                    url="https://chat.mistral.ai/code/sessions/web-1",
                )
            )
            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
                cli, "VibeCloudClient", return_value=client
            ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = cli.main(["status", "session-1"])
        self.assertEqual(code, 4)
        self.assertIn("does not expose session status", stderr.getvalue())
        self.assertIn("https://chat.mistral.ai/code/sessions/web-1", stdout.getvalue())

    def test_status_not_exposed_without_local_record(self):
        client = FakeClient(status_error=ApiError("not found", 404))
        code, stdout, stderr, _ = run_cli(["status", "unknown-session"], client)
        self.assertEqual(code, 4)
        self.assertIn("does not expose session status", stderr)
        self.assertIn("chat.mistral.ai/code", stdout)


class WatchCommandTests(unittest.TestCase):
    def test_watch_until_success_prints_pr(self):
        client = FakeClient(
            statuses=[
                SessionStatus(session_id="session-1", status="running"),
                SessionStatus(session_id="session-1", status="running"),
                SessionStatus(
                    session_id="session-1",
                    status="completed",
                    pr_url="https://github.com/o/r/pull/42",
                    branch="vibe/session-1",
                ),
            ]
        )
        code, stdout, _, _ = run_cli(
            ["watch", "session-1", "--interval", "0.01"], client
        )
        self.assertEqual(code, 0)
        self.assertIn("Status: running", stdout)
        self.assertIn("Status: completed", stdout)
        self.assertIn("PR: https://github.com/o/r/pull/42", stdout)
        self.assertIn("Branch: vibe/session-1", stdout)

    def test_watch_failure_exits_3(self):
        client = FakeClient(
            statuses=[SessionStatus(session_id="session-1", status="failed")]
        )
        code, _, stderr, _ = run_cli(
            ["watch", "session-1", "--interval", "0.01"], client
        )
        self.assertEqual(code, 3)
        self.assertIn("failed", stderr)

    def test_watch_not_exposed_exits_4(self):
        client = FakeClient(status_error=ApiError("not found", 404))
        code, stdout, stderr, _ = run_cli(
            ["watch", "session-1", "--interval", "0.01"], client
        )
        self.assertEqual(code, 4)
        self.assertIn("does not expose session status", stderr)

    def test_watch_times_out(self):
        client = FakeClient()  # always "running"
        code, _, stderr, _ = run_cli(
            ["watch", "session-1", "--interval", "0.05", "--timeout", "0.12"],
            client,
        )
        self.assertEqual(code, 3)
        self.assertIn("Timed out", stderr)

    def test_watch_rejects_bad_interval(self):
        code, _, stderr, _ = run_cli(
            ["watch", "session-1", "--interval", "0"], FakeClient()
        )
        self.assertEqual(code, 1)
        self.assertIn("--interval", stderr)


class SessionStoreTests(unittest.TestCase):
    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp) / "sub" / "sessions.json")
            store.save(
                StoredSession(
                    session_id="s1", url="https://example.com", project_name="P"
                )
            )
            loaded = store.get("s1")
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded.url, "https://example.com")
            self.assertEqual(loaded.project_name, "P")
            self.assertIsNone(store.get("missing"))

    def test_corrupt_file_is_tolerated(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sessions.json"
            path.write_text("not json{{{")
            store = SessionStore(path)
            self.assertIsNone(store.get("s1"))
            store.save(StoredSession(session_id="s1"))
            self.assertIsNotNone(store.get("s1"))

    def test_default_path_respects_xdg_config_home(self):
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/tmp/xdg"}):
            self.assertEqual(
                default_store_path(), Path("/tmp/xdg/vibe-cloud/sessions.json")
            )

    def test_store_file_is_not_world_readable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sessions.json"
            SessionStore(path).save(StoredSession(session_id="s1"))
            mode = os.stat(path).st_mode & 0o777
            self.assertEqual(mode, 0o600)


if __name__ == "__main__":
    unittest.main()
