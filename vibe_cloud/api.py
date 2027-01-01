"""HTTP client for the undocumented Vibe Code Web API.

Request and response shapes are modeled on the teleport code of
mistralai/mistral-vibe (versions before 3.1.1), the last public client
known to work against these endpoints. Because the API is undocumented,
parsing is defensive: unknown fields are ignored, common key variants are
accepted, and malformed responses raise clear errors instead of tracebacks.

Only the Python standard library is used. The HTTP transport is injectable
so tests can run fully offline.
"""

from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Callable, Dict, List, Optional, Tuple

from . import __version__
from .models import Project, ProjectPage, Repository, Session, SessionStatus

DEFAULT_BASE_URL = "https://chat.mistral.ai"

# The source value the old Vibe CLI sent and the server accepted.
_SESSION_SOURCE = "vibe_code_cli"

_PROJECTS_PATH = "/api/v1/code/projects"
_SESSIONS_PATH = "/api/v1/code/sessions"

# Bodies are truncated in error messages to keep them readable and to avoid
# echoing unexpectedly large responses.
_MAX_ERROR_BODY = 300

# A create call that fails ambiguously (timeout, connection reset, 504) may
# or may not have started a session server-side. Retrying with the same
# idempotency key is safe; retrying with a new one could duplicate sessions.
_MAX_CREATE_ATTEMPTS = 3
_RETRY_DELAY_SECONDS = 0.5
_AMBIGUOUS_CREATE_STATUS = 504

# Status responses are not documented; these key spellings are accepted.
_STATUS_KEYS = ("status", "state")
_URL_KEYS = ("url", "webUrl", "sessionUrl")
_BRANCH_KEYS = ("branch", "branchName", "resultBranch", "headBranch")
_PR_KEYS = ("prUrl", "pullRequestUrl", "pr", "pullRequest", "prLink")
_NESTED_KEYS = ("session", "result", "data")


class ApiError(Exception):
    """Any API failure. ``status_code`` is set for HTTP error responses."""

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class TransportError(ApiError):
    """The request never got a valid HTTP response (timeout, DNS, reset...).

    For session creation this is ambiguous: the server may have received the
    request before the connection failed.
    """


# Transport signature: (method, url, headers, body, timeout) -> (status, body).
# Implementations must return the response for any HTTP status, including
# 4xx/5xx, and raise TransportError only when no response was received.
Transport = Callable[
    [str, str, Dict[str, str], Optional[bytes], float], Tuple[int, bytes]
]


def urllib_transport(
    method: str,
    url: str,
    headers: Dict[str, str],
    body: Optional[bytes],
    timeout: float,
) -> Tuple[int, bytes]:
    """Default transport built on urllib (standard library only)."""
    request = urllib.request.Request(
        url, data=body, headers=headers, method=method
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as e:
        # An HTTP error is still a valid response: return it for the caller
        # to handle like any other status code.
        return e.code, e.read()
    except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as e:
        reason = getattr(e, "reason", e)
        raise TransportError(f"Request to {url} failed: {reason}") from e


class VibeCloudClient:
    """Client for the Vibe Code Web endpoints used by cloud sessions."""

    def __init__(
        self,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
        *,
        timeout: float = 30.0,
        transport: Optional[Transport] = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not api_key:
            raise ApiError(
                "An API key is required. Set the MISTRAL_API_KEY environment "
                "variable to your Mistral API key."
            )
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._transport = transport or urllib_transport
        self._sleep = sleep

    # -- low-level request handling -------------------------------------

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, str]] = None,
        payload: Optional[dict] = None,
    ) -> Tuple[int, bytes]:
        url = self._base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Accept": "application/json",
            "User-Agent": f"vibe-cloud/{__version__}",
        }
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload).encode("utf-8")
        # Never log or include headers in errors: they carry the API key.
        return self._transport(method, url, headers, body, self._timeout)

    @staticmethod
    def _decode(status: int, body: bytes, context: str) -> dict:
        if not 200 <= status < 300:
            snippet = body.decode("utf-8", errors="replace")[:_MAX_ERROR_BODY]
            raise ApiError(
                f"{context} failed (status {status}): {snippet}",
                status_code=status,
            )
        try:
            payload = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as e:
            raise ApiError(f"{context} returned invalid JSON.") from e
        if not isinstance(payload, dict):
            raise ApiError(f"{context} returned an unexpected JSON shape.")
        return payload

    # -- projects ---------------------------------------------------------

    def list_projects(
        self, cursor: Optional[str] = None, limit: Optional[int] = None
    ) -> ProjectPage:
        """Fetch one page of projects."""
        params = {}
        if cursor:
            params["cursor"] = cursor
        if limit is not None:
            params["limit"] = str(limit)
        status, body = self._request("GET", _PROJECTS_PATH, params=params or None)
        payload = self._decode(status, body, "Listing projects")
        return _parse_project_page(payload)

    def list_all_projects(self) -> List[Project]:
        """Fetch every project, following pagination cursors."""
        projects: List[Project] = []
        cursor: Optional[str] = None
        seen_cursors = set()
        while True:
            page = self.list_projects(cursor=cursor)
            projects.extend(page.projects)
            cursor = page.next_cursor
            if not cursor:
                return projects
            if cursor in seen_cursors:
                raise ApiError("Listing projects: pagination cursor repeated.")
            seen_cursors.add(cursor)

    # -- sessions ---------------------------------------------------------

    def create_session(
        self, project_id: str, prompt: str, repositories: Optional[List[Repository]] = None
    ) -> Session:
        """Start a cloud session and return its handle, including the web URL.

        Ambiguous failures (network errors, HTTP 504) are retried with the
        same idempotency key so a retry cannot create a duplicate session.
        """
        idempotency_key = str(uuid.uuid4())
        payload = _build_session_payload(project_id, prompt, repositories or [])
        payload["idempotencyKey"] = idempotency_key

        last_error: Optional[ApiError] = None
        for attempt in range(_MAX_CREATE_ATTEMPTS):
            try:
                status, body = self._request(
                    "POST", _SESSIONS_PATH, payload=payload
                )
            except TransportError as e:
                last_error = e
                if attempt < _MAX_CREATE_ATTEMPTS - 1:
                    self._sleep(_RETRY_DELAY_SECONDS)
                    continue
                raise self._ambiguous_create_error() from e

            if status == _AMBIGUOUS_CREATE_STATUS:
                last_error = ApiError(
                    f"Creating session failed (status {status}).",
                    status_code=status,
                )
                if attempt < _MAX_CREATE_ATTEMPTS - 1:
                    self._sleep(_RETRY_DELAY_SECONDS)
                    continue
                raise self._ambiguous_create_error(status_code=status) from last_error

            response_payload = self._decode(status, body, "Creating session")
            return _parse_session(response_payload)

        raise self._ambiguous_create_error() from last_error

    @staticmethod
    def _ambiguous_create_error(
        status_code: Optional[int] = None,
    ) -> ApiError:
        return ApiError(
            "Vibe Code Web did not confirm session creation after retrying. "
            "Check https://chat.mistral.ai/code before trying again to avoid "
            "duplicate sessions.",
            status_code=status_code,
        )

    def get_session(self, session_id: str) -> SessionStatus:
        """Best-effort session status lookup.

        No status endpoint is documented or used by the old Vibe CLI. This
        tries the natural REST shape, GET /api/v1/code/sessions/{id}, and
        parses the response tolerantly. Callers must handle ApiError with
        status_code 404/405/501 as "status not exposed by the API".
        """
        path = _SESSIONS_PATH + "/" + urllib.parse.quote(session_id, safe="")
        status, body = self._request("GET", path)
        payload = self._decode(status, body, "Fetching session status")
        return _parse_session_status(payload, session_id)


# -- request/response parsing ---------------------------------------------


def _build_session_payload(
    project_id: str, prompt: str, repositories: List[Repository]
) -> dict:
    """Build the session-creation body, mirroring the old Vibe CLI shape."""
    repos = []
    for repo in repositories:
        entry = {"repoUrl": repo.repo_url}
        if repo.default_branch:
            entry["branch"] = repo.default_branch
        repos.append(entry)
    return {
        "projectId": project_id,
        "source": _SESSION_SOURCE,
        "message": {
            "role": "user",
            "parts": [{"type": "text", "text": prompt}],
        },
        "context": {"repositories": repos},
    }


def _first_str(obj: dict, keys: Tuple[str, ...]) -> Optional[str]:
    for key in keys:
        value = obj.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _parse_project_page(payload: dict) -> ProjectPage:
    items = payload.get("items")
    if items is None and isinstance(payload.get("projects"), list):
        items = payload["projects"]
    if not isinstance(items, list):
        raise ApiError("Listing projects returned an unexpected JSON shape.")
    projects = tuple(_parse_project(item) for item in items)
    next_cursor = payload.get("nextCursor") or payload.get("next_cursor")
    if next_cursor is not None and not isinstance(next_cursor, str):
        next_cursor = None
    return ProjectPage(projects=projects, next_cursor=next_cursor or None)


def _parse_project(obj: object) -> Project:
    if not isinstance(obj, dict):
        raise ApiError("Listing projects returned an invalid project entry.")
    project_id = _first_str(obj, ("id", "projectId", "project_id"))
    if not project_id:
        raise ApiError("Listing projects returned a project without an id.")
    name = _first_str(obj, ("name",)) or project_id
    raw_repos = obj.get("repositories")
    repos: List[Repository] = []
    if isinstance(raw_repos, list):
        for raw in raw_repos:
            repo = _parse_repository(raw)
            if repo is not None:
                repos.append(repo)
    is_read_only = obj.get("isReadOnly", obj.get("is_read_only", False))
    return Project(
        project_id=project_id,
        name=name,
        repositories=tuple(repos),
        is_read_only=bool(is_read_only),
    )


def _parse_repository(obj: object) -> Optional[Repository]:
    if not isinstance(obj, dict):
        return None
    repo_url = _first_str(obj, ("repoUrl", "repo_url", "url"))
    if not repo_url:
        return None
    default_branch = _first_str(obj, ("defaultBranch", "default_branch"))
    return Repository(repo_url=repo_url, default_branch=default_branch)


def _parse_session(payload: dict) -> Session:
    session_id = _first_str(payload, ("sessionId", "session_id", "id"))
    if not session_id:
        raise ApiError("Creating session returned a response without a session id.")
    return Session(
        session_id=session_id,
        web_session_id=_first_str(payload, ("webSessionId", "web_session_id")),
        project_id=_first_str(payload, ("projectId", "project_id")),
        status=_first_str(payload, ("status", "state")),
        url=_first_str(payload, _URL_KEYS),
    )


def _parse_session_status(payload: dict, session_id: str) -> SessionStatus:
    """Tolerantly parse a status response; every field is optional."""
    sources = [payload]
    for key in _NESTED_KEYS:
        nested = payload.get(key)
        if isinstance(nested, dict):
            sources.append(nested)

    status = url = branch = None
    pr_url = None
    for source in sources:
        status = status or _first_str(source, _STATUS_KEYS)
        url = url or _first_str(source, _URL_KEYS)
        branch = branch or _first_str(source, _BRANCH_KEYS)
        if pr_url is None:
            pr_url = _parse_pr_url(source)
    return SessionStatus(
        session_id=session_id, status=status, url=url, branch=branch, pr_url=pr_url
    )


def _parse_pr_url(obj: dict) -> Optional[str]:
    for key in _PR_KEYS:
        value = obj.get(key)
        if isinstance(value, str) and value:
            return value
        if isinstance(value, dict):
            link = _first_str(value, ("url", "htmlUrl", "html_url", "link"))
            if link:
                return link
    return None
