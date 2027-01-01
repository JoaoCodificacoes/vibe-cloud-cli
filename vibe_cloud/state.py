"""Local store of started sessions, used as a fallback for status/watch.

The API does not expose a documented way to look up a session's web URL
from its id, so ``run`` records what the create call returned. ``status``
and ``watch`` fall back to this record when the API does not expose session
status. The file is a convenience cache, not authoritative state.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, Optional


@dataclass(frozen=True)
class StoredSession:
    session_id: str
    web_session_id: Optional[str] = None
    project_id: Optional[str] = None
    project_name: Optional[str] = None
    url: Optional[str] = None
    status: Optional[str] = None
    prompt: Optional[str] = None
    created_at: Optional[str] = None


def default_store_path() -> Path:
    config_home = os.environ.get("XDG_CONFIG_HOME")
    base = Path(config_home) if config_home else Path.home() / ".config"
    return base / "vibe-cloud" / "sessions.json"


class SessionStore:
    def __init__(self, path: Optional[Path] = None) -> None:
        self._path = path or default_store_path()

    def _load(self) -> Dict[str, dict]:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (ValueError, OSError):
            # A corrupt cache must not break the CLI; it is rebuilt on save.
            return {}
        if not isinstance(raw, dict):
            return {}
        return {k: v for k, v in raw.items() if isinstance(k, str) and isinstance(v, dict)}

    def save(self, session: StoredSession) -> None:
        records = self._load()
        records[session.session_id] = asdict(session)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(records, indent=2), encoding="utf-8")
        os.replace(tmp, self._path)
        try:
            os.chmod(self._path, 0o600)
        except OSError:
            pass

    def get(self, session_id: str) -> Optional[StoredSession]:
        record = self._load().get(session_id)
        if record is None:
            return None
        known = {f for f in StoredSession.__dataclass_fields__}
        values = {k: v for k, v in record.items() if k in known}
        values.setdefault("session_id", session_id)
        try:
            return StoredSession(**values)
        except TypeError:
            return None
