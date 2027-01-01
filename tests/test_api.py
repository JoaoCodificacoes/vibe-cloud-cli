"""Offline tests for request construction and response parsing.

Run with: python -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vibe_cloud.api import (  # noqa: E402
    ApiError,
    TransportError,
    VibeCloudClient,
    _build_session_payload,
)
from vibe_cloud.models import Repository  # noqa: E402

BASE = "https://chat.example.com"


class FakeTransport:
    """Records requests and replays canned responses.

    Each response is (status, payload) where payload is a dict (encoded as
    JSON), bytes, or an Exception instance to raise.
    """

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, method, url, headers, body, timeout):
        self.requests.append(
            {
                "method": method,
                "url": url,
                "headers": headers,
                "body": body,
                "timeout": timeout,
            }
        )
        if not self.responses:
            raise AssertionError("FakeTransport: no canned response left")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        status, payload = item
        if isinstance(payload, bytes):
            raw = payload
        elif isinstance(payload, str):
            raw = payload.encode("utf-8")
        else:
            raw = json.dumps(payload).encode("utf-8")
        return status, raw

    def last_json_body(self):
        return json.loads(self.requests[-1]["body"].decode("utf-8"))


def make_client(transport, **kwargs):
    kwargs.setdefault("sleep", lambda _: None)
    return VibeCloudClient(
        api_key="test-key", base_url=BASE, transport=transport, **kwargs
    )


PROJECTS_PAYLOAD = {
    "items": [
        {
            "id": "project-1",
            "name": "Mistral Vibe",
            "isReadOnly": False,
            "repositories": [
                {
                    "id": "repo-1",
                    "repoUrl": "https://github.com/mistralai/mistral-vibe.git",
                    "repoOwner": "mistralai",
                    "repoName": "mistral-vibe",
                    "defaultBranch": "main",
                }
            ],
            "unknownField": "ignored",
        }
    ],
    "nextCursor": "next-page",
}

SESSION_PAYLOAD = {
    "sessionId": "session-1",
    "webSessionId": "web-1",
    "projectId": "project-1",
    "status": "running",
    "url": "https://chat.mistral.ai/code/sessions/web-1",
}


class ListProjectsTests(unittest.TestCase):
    def test_request_construction_and_parsing(self):
        transport = FakeTransport((200, PROJECTS_PAYLOAD))
        client = make_client(transport)

        page = client.list_projects()

        request = transport.requests[0]
        self.assertEqual(request["method"], "GET")
        self.assertEqual(request["url"], BASE + "/api/v1/code/projects")
        self.assertEqual(request["headers"]["Authorization"], "Bearer test-key")
        self.assertEqual(request["headers"]["Accept"], "application/json")
        self.assertIsNone(request["body"])
        self.assertNotIn("Content-Type", request["headers"])

        self.assertEqual(page.next_cursor, "next-page")
        self.assertEqual(len(page.projects), 1)
        project = page.projects[0]
        self.assertEqual(project.project_id, "project-1")
        self.assertEqual(project.name, "Mistral Vibe")
        self.assertFalse(project.is_read_only)
        self.assertEqual(len(project.repositories), 1)
        repo = project.repositories[0]
        self.assertEqual(
            repo.repo_url, "https://github.com/mistralai/mistral-vibe.git"
        )
        self.assertEqual(repo.default_branch, "main")

    def test_cursor_and_limit_params(self):
        transport = FakeTransport((200, {"items": [], "nextCursor": None}))
        client = make_client(transport)

        client.list_projects(cursor="cursor-1", limit=100)

        url = transport.requests[0]["url"]
        self.assertIn("cursor=cursor-1", url)
        self.assertIn("limit=100", url)

    def test_list_all_projects_follows_cursors(self):
        transport = FakeTransport(
            (200, {"items": [{"id": "p1", "name": "One"}], "nextCursor": "c2"}),
            (200, {"items": [{"id": "p2", "name": "Two"}], "nextCursor": None}),
        )
        client = make_client(transport)

        projects = client.list_all_projects()

        self.assertEqual([p.project_id for p in projects], ["p1", "p2"])
        self.assertEqual(len(transport.requests), 2)
        self.assertIn("cursor=c2", transport.requests[1]["url"])

    def test_list_all_projects_detects_repeated_cursor(self):
        transport = FakeTransport(
            (200, {"items": [], "nextCursor": "same"}),
            (200, {"items": [], "nextCursor": "same"}),
        )
        client = make_client(transport)
        with self.assertRaises(ApiError):
            client.list_all_projects()

    def test_missing_items_raises_clear_error(self):
        transport = FakeTransport((200, {"unexpected": True}))
        client = make_client(transport)
        with self.assertRaises(ApiError) as ctx:
            client.list_projects()
        self.assertIn("unexpected JSON shape", str(ctx.exception))

    def test_project_without_id_raises(self):
        transport = FakeTransport((200, {"items": [{"name": "No Id"}]}))
        client = make_client(transport)
        with self.assertRaises(ApiError) as ctx:
            client.list_projects()
        self.assertIn("without an id", str(ctx.exception))


class CreateSessionTests(unittest.TestCase):
    def test_request_shape_matches_old_vibe_cli(self):
        transport = FakeTransport((200, SESSION_PAYLOAD))
        client = make_client(transport)
        repos = [
            Repository(
                repo_url="https://github.com/mistralai/mistral-vibe.git",
                default_branch="main",
            )
        ]

        session = client.create_session("project-1", "Fix the bug", repos)

        request = transport.requests[0]
        self.assertEqual(request["method"], "POST")
        self.assertEqual(request["url"], BASE + "/api/v1/code/sessions")
        self.assertEqual(request["headers"]["Authorization"], "Bearer test-key")
        self.assertEqual(request["headers"]["Content-Type"], "application/json")

        body = transport.last_json_body()
        self.assertEqual(body["projectId"], "project-1")
        self.assertEqual(body["source"], "vibe_code_cli")
        self.assertTrue(body["idempotencyKey"])
        self.assertEqual(body["message"]["role"], "user")
        self.assertEqual(
            body["message"]["parts"], [{"type": "text", "text": "Fix the bug"}]
        )
        self.assertEqual(
            body["context"]["repositories"],
            [
                {
                    "repoUrl": "https://github.com/mistralai/mistral-vibe.git",
                    "branch": "main",
                }
            ],
        )

        self.assertEqual(session.session_id, "session-1")
        self.assertEqual(session.web_session_id, "web-1")
        self.assertEqual(session.project_id, "project-1")
        self.assertEqual(session.status, "running")
        self.assertEqual(
            session.url, "https://chat.mistral.ai/code/sessions/web-1"
        )

    def test_request_without_repositories_sends_empty_context(self):
        transport = FakeTransport((200, SESSION_PAYLOAD))
        client = make_client(transport)

        client.create_session("project-1", "Hello")

        body = transport.last_json_body()
        self.assertEqual(body["context"], {"repositories": []})

    def test_payload_builder_omits_missing_branch(self):
        payload = _build_session_payload(
            "p", "prompt", [Repository(repo_url="https://example.com/r.git")]
        )
        self.assertEqual(
            payload["context"]["repositories"],
            [{"repoUrl": "https://example.com/r.git"}],
        )

    def test_retries_504_with_same_idempotency_key(self):
        sleeps = []
        transport = FakeTransport((504, "gateway timeout"), (200, SESSION_PAYLOAD))
        client = make_client(transport, sleep=sleeps.append)

        session = client.create_session("project-1", "Fix the bug")

        self.assertEqual(session.session_id, "session-1")
        self.assertEqual(len(transport.requests), 2)
        first = json.loads(transport.requests[0]["body"])
        second = json.loads(transport.requests[1]["body"])
        self.assertEqual(first["idempotencyKey"], second["idempotencyKey"])
        self.assertEqual(sleeps, [0.5])

    def test_gives_up_after_max_attempts_on_504(self):
        transport = FakeTransport(
            (504, "a"), (504, "b"), (504, "c"), (200, SESSION_PAYLOAD)
        )
        client = make_client(transport)

        with self.assertRaises(ApiError) as ctx:
            client.create_session("project-1", "Fix the bug")

        self.assertIn("did not confirm session creation", str(ctx.exception))
        self.assertEqual(len(transport.requests), 3)

    def test_retries_transport_error_then_succeeds(self):
        transport = FakeTransport(
            TransportError("connection reset"), (200, SESSION_PAYLOAD)
        )
        client = make_client(transport)

        session = client.create_session("project-1", "Fix the bug")

        self.assertEqual(session.session_id, "session-1")
        self.assertEqual(len(transport.requests), 2)

    def test_no_retry_on_definitive_client_error(self):
        transport = FakeTransport((403, "forbidden"), (200, SESSION_PAYLOAD))
        client = make_client(transport)

        with self.assertRaises(ApiError) as ctx:
            client.create_session("project-1", "Fix the bug")

        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(len(transport.requests), 1)

    def test_response_without_session_id_raises(self):
        transport = FakeTransport((200, {"status": "running"}))
        client = make_client(transport)
        with self.assertRaises(ApiError) as ctx:
            client.create_session("project-1", "Fix the bug")
        self.assertIn("without a session id", str(ctx.exception))


class GetSessionTests(unittest.TestCase):
    def test_parses_flat_status_response(self):
        transport = FakeTransport(
            (
                200,
                {
                    "status": "completed",
                    "url": "https://chat.mistral.ai/code/sessions/web-1",
                    "branch": "vibe/session-1",
                    "prUrl": "https://github.com/o/r/pull/42",
                },
            )
        )
        client = make_client(transport)

        status = client.get_session("session-1")

        request = transport.requests[0]
        self.assertEqual(request["method"], "GET")
        self.assertEqual(
            request["url"], BASE + "/api/v1/code/sessions/session-1"
        )
        self.assertEqual(status.status, "completed")
        self.assertEqual(status.branch, "vibe/session-1")
        self.assertEqual(status.pr_url, "https://github.com/o/r/pull/42")
        self.assertEqual(
            status.url, "https://chat.mistral.ai/code/sessions/web-1"
        )

    def test_parses_nested_and_variant_keys(self):
        transport = FakeTransport(
            (
                200,
                {
                    "result": {
                        "state": "finished",
                        "branchName": "vibe/session-1",
                        "pullRequest": {
                            "htmlUrl": "https://github.com/o/r/pull/42"
                        },
                    }
                },
            )
        )
        client = make_client(transport)

        status = client.get_session("session-1")

        self.assertEqual(status.status, "finished")
        self.assertEqual(status.branch, "vibe/session-1")
        self.assertEqual(status.pr_url, "https://github.com/o/r/pull/42")

    def test_unknown_fields_yield_empty_status(self):
        transport = FakeTransport((200, {"something": "else"}))
        client = make_client(transport)

        status = client.get_session("session-1")

        self.assertIsNone(status.status)
        self.assertIsNone(status.pr_url)

    def test_session_id_is_url_quoted(self):
        transport = FakeTransport((200, {"status": "running"}))
        client = make_client(transport)

        client.get_session("id/with spaces")

        self.assertEqual(
            transport.requests[0]["url"],
            BASE + "/api/v1/code/sessions/id%2Fwith%20spaces",
        )

    def test_404_raises_with_status_code(self):
        transport = FakeTransport((404, "not found"))
        client = make_client(transport)

        with self.assertRaises(ApiError) as ctx:
            client.get_session("session-1")

        self.assertEqual(ctx.exception.status_code, 404)


class ErrorHandlingTests(unittest.TestCase):
    def test_http_error_includes_status_and_body(self):
        transport = FakeTransport((403, "forbidden"))
        client = make_client(transport)

        with self.assertRaises(ApiError) as ctx:
            client.list_projects()

        self.assertEqual(ctx.exception.status_code, 403)
        self.assertIn("status 403", str(ctx.exception))
        self.assertIn("forbidden", str(ctx.exception))

    def test_error_body_is_truncated(self):
        transport = FakeTransport((500, "x" * 1000))
        client = make_client(transport)

        with self.assertRaises(ApiError) as ctx:
            client.list_projects()

        self.assertLess(len(str(ctx.exception)), 400)

    def test_invalid_json_raises_clear_error(self):
        transport = FakeTransport((200, b"this is not json"))
        client = make_client(transport)
        with self.assertRaises(ApiError) as ctx:
            client.list_projects()
        self.assertIn("invalid JSON", str(ctx.exception))

    def test_non_object_json_raises_clear_error(self):
        transport = FakeTransport((200, b"[1, 2, 3]"))
        client = make_client(transport)
        with self.assertRaises(ApiError) as ctx:
            client.list_projects()
        self.assertIn("unexpected JSON shape", str(ctx.exception))

    def test_transport_error_propagates(self):
        transport = FakeTransport(TransportError("dns failure"))
        client = make_client(transport)
        with self.assertRaises(TransportError):
            client.list_projects()

    def test_missing_api_key_raises_clear_error(self):
        with self.assertRaises(ApiError) as ctx:
            VibeCloudClient(api_key="")
        self.assertIn("MISTRAL_API_KEY", str(ctx.exception))

    def test_errors_never_contain_the_api_key(self):
        transport = FakeTransport((401, "unauthorized"))
        client = make_client(transport)
        with self.assertRaises(ApiError) as ctx:
            client.list_projects()
        self.assertNotIn("test-key", str(ctx.exception))

        transport = FakeTransport(TransportError("connection reset"))
        client = make_client(transport)
        with self.assertRaises(ApiError) as ctx:
            client.list_projects()
        self.assertNotIn("test-key", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
