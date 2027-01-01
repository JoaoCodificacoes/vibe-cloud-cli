"""Data models for the Vibe Code Web API.

The API is undocumented, so these models are intentionally permissive:
unknown fields are ignored and only well-attested fields are required.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True)
class Repository:
    repo_url: str
    default_branch: Optional[str] = None


@dataclass(frozen=True)
class Project:
    project_id: str
    name: str
    repositories: tuple = field(default_factory=tuple)  # tuple[Repository, ...]
    is_read_only: bool = False


@dataclass(frozen=True)
class ProjectPage:
    projects: tuple  # tuple[Project, ...]
    next_cursor: Optional[str] = None


@dataclass(frozen=True)
class Session:
    session_id: str
    web_session_id: Optional[str] = None
    project_id: Optional[str] = None
    status: Optional[str] = None
    url: Optional[str] = None


@dataclass(frozen=True)
class SessionStatus:
    """Best-effort view of a session's current state.

    The API does not document a status endpoint; every field except the
    session id is optional and parsed tolerantly from whatever the server
    returns.
    """

    session_id: str
    status: Optional[str] = None
    url: Optional[str] = None
    branch: Optional[str] = None
    pr_url: Optional[str] = None
