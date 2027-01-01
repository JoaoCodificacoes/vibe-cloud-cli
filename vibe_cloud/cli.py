"""Command-line interface for vibe-cloud.

Exit codes:
  0  success
  1  error (missing API key, API failure, invalid usage at runtime)
  2  command-line usage error (argparse)
  3  watch: the session ended unsuccessfully or the watch timed out
  4  status/watch: the API does not expose session status
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from typing import List, Optional, Sequence

from . import __version__
from .api import ApiError, VibeCloudClient
from .models import Project, SessionStatus
from .state import SessionStore, StoredSession

API_KEY_ENV_VAR = "MISTRAL_API_KEY"

# Treated as terminal when polling. Unknown statuses keep the watch going:
# the API is undocumented, so a new terminal spelling must not end a watch
# prematurely.
SUCCESS_STATES = {"completed", "complete", "done", "finished", "succeeded", "success"}
FAILURE_STATES = {
    "failed",
    "failure",
    "error",
    "cancelled",
    "canceled",
    "aborted",
    "stopped",
    "timeout",
    "timed_out",
}
# Statuses that mean "this endpoint does not exist", not "this session does".
STATUS_NOT_EXPOSED_CODES = {404, 405, 501}

DEFAULT_WATCH_INTERVAL = 5.0
DEFAULT_WATCH_TIMEOUT = 3600.0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vibe-cloud",
        description="Drive Mistral Vibe Code Web cloud sessions from the terminal.",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_projects = subparsers.add_parser(
        "projects", help="List Vibe Code Web projects and their repositories."
    )
    p_projects.add_argument(
        "--json", action="store_true", help="Print machine-readable JSON."
    )

    p_run = subparsers.add_parser(
        "run", help="Start a cloud session in a project and print its URL."
    )
    p_run.add_argument("project", help="Project id or exact project name.")
    p_run.add_argument("prompt", help="The prompt for the session.")
    p_run.add_argument(
        "--json", action="store_true", help="Print machine-readable JSON."
    )

    p_status = subparsers.add_parser(
        "status", help="Show the status of a session, if the API exposes it."
    )
    p_status.add_argument("session", help="Session id returned by 'run'.")
    p_status.add_argument(
        "--json", action="store_true", help="Print machine-readable JSON."
    )

    p_watch = subparsers.add_parser(
        "watch", help="Poll a session until it finishes, then print its result."
    )
    p_watch.add_argument("session", help="Session id returned by 'run'.")
    p_watch.add_argument(
        "--interval",
        type=float,
        default=DEFAULT_WATCH_INTERVAL,
        help=f"Seconds between polls (default: {DEFAULT_WATCH_INTERVAL}).",
    )
    p_watch.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_WATCH_TIMEOUT,
        help=f"Maximum seconds to wait (default: {DEFAULT_WATCH_TIMEOUT}).",
    )
    return parser


def _get_api_key() -> str:
    api_key = os.environ.get(API_KEY_ENV_VAR)
    if not api_key:
        raise ApiError(
            f"{API_KEY_ENV_VAR} is not set. Export your Mistral API key first, "
            f"e.g.: export {API_KEY_ENV_VAR}=<your-key>"
        )
    return api_key


def _resolve_project(projects: List[Project], ref: str) -> Project:
    for project in projects:
        if project.project_id == ref:
            return project
    matches = [p for p in projects if p.name == ref]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        ids = ", ".join(p.project_id for p in matches)
        raise ApiError(
            f"Several projects are named {ref!r} ({ids}). Use a project id."
        )
    available = ", ".join(f"{p.name} ({p.project_id})" for p in projects)
    raise ApiError(f"No project matches {ref!r}. Available: {available or 'none'}.")


def _project_to_json(project: Project) -> dict:
    return {
        "id": project.project_id,
        "name": project.name,
        "isReadOnly": project.is_read_only,
        "repositories": [
            {"repoUrl": r.repo_url, "defaultBranch": r.default_branch}
            for r in project.repositories
        ],
    }


def _session_to_json(session) -> dict:
    return {
        "sessionId": session.session_id,
        "webSessionId": session.web_session_id,
        "projectId": session.project_id,
        "status": session.status,
        "url": session.url,
    }


def _status_to_json(status: SessionStatus) -> dict:
    return {
        "sessionId": status.session_id,
        "status": status.status,
        "url": status.url,
        "branch": status.branch,
        "prUrl": status.pr_url,
    }


def cmd_projects(client: VibeCloudClient, args: argparse.Namespace) -> int:
    projects = client.list_all_projects()
    if args.json:
        print(json.dumps([_project_to_json(p) for p in projects], indent=2))
        return 0
    if not projects:
        print("No projects found.")
        return 0
    for project in projects:
        read_only = " [read-only]" if project.is_read_only else ""
        print(f"{project.project_id}\t{project.name}{read_only}")
        for repo in project.repositories:
            branch = f" ({repo.default_branch})" if repo.default_branch else ""
            print(f"  {repo.repo_url}{branch}")
    return 0


def cmd_run(
    client: VibeCloudClient, store: SessionStore, args: argparse.Namespace
) -> int:
    projects = client.list_all_projects()
    project = _resolve_project(projects, args.project)
    session = client.create_session(
        project.project_id, args.prompt, list(project.repositories)
    )
    store.save(
        StoredSession(
            session_id=session.session_id,
            web_session_id=session.web_session_id,
            project_id=project.project_id,
            project_name=project.name,
            url=session.url,
            status=session.status,
            prompt=args.prompt,
            created_at=datetime.now(timezone.utc).isoformat(),
        )
    )
    if args.json:
        print(json.dumps(_session_to_json(session), indent=2))
        return 0
    print(f"Session started in project {project.name} ({project.project_id}).")
    print(f"  Session ID:  {session.session_id}")
    if session.web_session_id:
        print(f"  Web ID:      {session.web_session_id}")
    if session.status:
        print(f"  Status:      {session.status}")
    if session.url:
        print(f"  URL:         {session.url}")
    else:
        print(
            "  URL:         (not returned by the API; open "
            "https://chat.mistral.ai/code to find the session)"
        )
    return 0


def _lookup_status(
    client: VibeCloudClient, store: SessionStore, session_id: str
) -> tuple:
    """Return (SessionStatus, stored, not_exposed)."""
    stored = store.get(session_id)
    try:
        status = client.get_session(session_id)
    except ApiError as e:
        if e.status_code in STATUS_NOT_EXPOSED_CODES:
            return None, stored, True
        raise
    if status.url is None and stored is not None:
        status = SessionStatus(
            session_id=status.session_id,
            status=status.status,
            url=stored.url,
            branch=status.branch,
            pr_url=status.pr_url,
        )
    return status, stored, False


def _print_not_exposed(session_id: str, stored: Optional[StoredSession]) -> None:
    print(
        "The Vibe Code Web API does not expose session status (no documented "
        "status endpoint returned one).",
        file=sys.stderr,
    )
    if stored is not None and stored.url:
        print(f"Session URL: {stored.url}")
        print("Open the URL above to follow this session in the browser.")
    else:
        print(
            "No local record of this session either; run 'vibe-cloud run' on "
            "this machine first, or open https://chat.mistral.ai/code."
        )


def cmd_status(
    client: VibeCloudClient, store: SessionStore, args: argparse.Namespace
) -> int:
    status, stored, not_exposed = _lookup_status(client, store, args.session)
    if not_exposed:
        if args.json:
            print(
                json.dumps(
                    {
                        "sessionId": args.session,
                        "statusAvailable": False,
                        "url": stored.url if stored else None,
                    },
                    indent=2,
                )
            )
        else:
            _print_not_exposed(args.session, stored)
        return 4
    if args.json:
        print(json.dumps(_status_to_json(status), indent=2))
        return 0
    print(f"Session {status.session_id}")
    print(f"  Status: {status.status or 'unknown'}")
    if status.url:
        print(f"  URL:    {status.url}")
    if status.branch:
        print(f"  Branch: {status.branch}")
    if status.pr_url:
        print(f"  PR:     {status.pr_url}")
    return 0


def cmd_watch(
    client: VibeCloudClient, store: SessionStore, args: argparse.Namespace
) -> int:
    if args.interval <= 0:
        raise ApiError("--interval must be positive.")
    if args.timeout <= 0:
        raise ApiError("--timeout must be positive.")
    deadline = time.monotonic() + args.timeout
    last_status: Optional[str] = None
    while True:
        status, stored, not_exposed = _lookup_status(client, store, args.session)
        if not_exposed:
            _print_not_exposed(args.session, stored)
            return 4
        current = (status.status or "unknown").lower()
        if current != last_status:
            print(f"Status: {status.status or 'unknown'}", flush=True)
            last_status = current
        if status.branch:
            print(f"Branch: {status.branch}", flush=True)
        if status.pr_url:
            print(f"PR: {status.pr_url}", flush=True)
        if current in SUCCESS_STATES:
            if status.url:
                print(f"Session URL: {status.url}")
            return 0
        if current in FAILURE_STATES:
            print(f"Session ended with status {status.status!r}.", file=sys.stderr)
            return 3
        if time.monotonic() >= deadline:
            print(
                f"Timed out after {args.timeout}s waiting for session "
                f"{args.session} (last status: {status.status or 'unknown'}).",
                file=sys.stderr,
            )
            if status.url or (stored and stored.url):
                print(f"Session URL: {status.url or stored.url}")
            return 3
        time.sleep(args.interval)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        client = VibeCloudClient(api_key=_get_api_key())
        store = SessionStore()
        if args.command == "projects":
            return cmd_projects(client, args)
        if args.command == "run":
            return cmd_run(client, store, args)
        if args.command == "status":
            return cmd_status(client, store, args)
        if args.command == "watch":
            return cmd_watch(client, store, args)
        parser.error(f"unknown command {args.command!r}")
    except ApiError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    return 2

if __name__ == "__main__":
    sys.exit(main())
