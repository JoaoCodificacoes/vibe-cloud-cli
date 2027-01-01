# vibe-cloud-cli

`vibe-cloud` is a small, dependency-free Python CLI for driving
[Mistral Vibe Code Web](https://chat.mistral.ai/code) cloud sessions from the
terminal — built so external agents can list projects, start coding sessions,
and follow their result without clicking through the web UI.

```console
$ vibe-cloud projects
project-1     Mistral Vibe
  https://github.com/mistralai/mistral-vibe.git (main)

$ vibe-cloud run "Mistral Vibe" "Fix the flaky test in tests/test_cli.py"
Session started in project Mistral Vibe (project-1).
  Session ID:  session-1
  Web ID:      web-1
  Status:      running
  URL:         https://chat.mistral.ai/code/sessions/web-1

$ vibe-cloud watch session-1
Status: running
Status: completed
Branch: vibe/session-1
PR: https://github.com/mistralai/mistral-vibe/pull/42
```

## Install

Requires Python 3.9+. No third-party dependencies (standard library only).

```bash
pip install .          # from a checkout of this repo
# or: pipx install .   # to keep it isolated
```

This installs the `vibe-cloud` command. You can also run it without
installing: `python -m vibe_cloud ...` from the repo root.

## Auth setup

The CLI reads the API key **only** from the `MISTRAL_API_KEY` environment
variable. It is never hardcoded, never written to disk, and never logged.

```bash
export MISTRAL_API_KEY=<your-mistral-api-key>
```

If the variable is missing or empty, every command fails immediately with a
clear error and exit code 1.

## Usage

```
vibe-cloud projects [--json]
vibe-cloud run <project> <prompt> [--json]
vibe-cloud status <session> [--json]
vibe-cloud watch <session> [--interval SECONDS] [--timeout SECONDS]
```

- **`projects`** — list all Vibe Code Web projects and their linked
  repositories (following pagination). `--json` prints a machine-readable
  array.
- **`run`** — start a cloud session. `<project>` is a project id or an exact
  project name (ambiguous names are rejected with a list of candidate ids).
  Prints the session id and web URL, and records the session locally (see
  "Session status limitation" below). `--json` prints the session object.
- **`status`** — show a session's current status, branch, and PR link if the
  API exposes them.
- **`watch`** — poll a session until it reaches a terminal state, printing
  status changes and the resulting branch/PR link. Defaults: poll every 5 s,
  give up after 3600 s.

### Exit codes

| Code | Meaning |
|------|---------|
| 0 | Success (for `watch`: the session finished successfully) |
| 1 | Error: missing API key, API failure, invalid arguments |
| 2 | Command-line usage error |
| 3 | `watch`: the session failed/was cancelled, or the watch timed out |
| 4 | `status`/`watch`: the API does not expose session status (see below) |

## Session status limitation (read this before relying on `watch`)

The Vibe Code Web API is **undocumented**, and no session-status endpoint is
known: the old Vibe CLI (`mistralai/mistral-vibe` before 3.1.1) only ever
*created* sessions and never polled them.

`status` and `watch` therefore work as follows:

1. They try the natural REST shape, `GET /api/v1/code/sessions/{id}`, and
   parse the response tolerantly (accepting `status`/`state`, several branch
   and PR-link key spellings, and one level of nesting under
   `session`/`result`/`data`).
2. If the API answers 404/405/501 — i.e. no such endpoint — the commands fall
   back to the local record written by `run`
   (`~/.config/vibe-cloud/sessions.json`, respecting `XDG_CONFIG_HOME`) and
   print the session's web URL so you can follow it in the browser. They exit
   with code **4** in this case.

If step 1 works against your account, `watch` prints the resulting branch and
PR link when the response contains them; if the API does not return a PR link,
there is no way for this CLI to discover one — open the session URL instead.
Because the endpoint is unverified, treat `watch` output as best-effort and
verify important results in the web UI.

## Undocumented-API caveat

All endpoints used here (`/api/v1/code/projects`, `/api/v1/code/sessions` on
`https://chat.mistral.ai`) are **undocumented and unsupported**. The request
and response shapes in `vibe_cloud/api.py` were researched from the teleport
code of `mistralai/mistral-vibe` (versions before 3.1.1), the last public
client known to work against them:

- `GET /api/v1/code/projects` (`cursor`/`limit` params) →
  `{items: [{id, name, isReadOnly, repositories: [{repoUrl, defaultBranch}]}], nextCursor}`
- `POST /api/v1/code/sessions` →
  `{projectId, source: "vibe_code_cli", idempotencyKey, message: {role: "user", parts: [{type: "text", text}]}, context: {repositories: [{repoUrl, branch}]}}`
  → `{sessionId, webSessionId, projectId, status, url}`
- Auth: `Authorization: Bearer <MISTRAL_API_KEY>`

These shapes can change or break at any time without notice. The client is
written defensively (unknown fields ignored, common key variants accepted,
clear errors on malformed responses, idempotency-key retries on ambiguous
session-creation failures), but no compatibility guarantee is possible. Do not
use this CLI for critical automation without monitoring; verify results in the
web UI.

## Development

Run the offline test suite (mocked HTTP, no network, no dependencies):

```bash
python -m unittest discover -s tests -v
```

The tests cover request construction (URLs, auth header, JSON bodies,
idempotency-key retries) and response parsing (pagination, tolerant status
parsing, error handling), plus the CLI flows and the local session store.

## License

No license has been chosen for this repository yet; all rights reserved by
the repository owner until one is added.
