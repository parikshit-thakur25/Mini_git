# Mini Git

A human-crafted **Mini Git** version-control engine in pure Python (`minigit/`) paired with a **FastAPI + Vanilla JS** GitHub-style code & history browser (`server/`, `web/`).

## Structure

- `minigit/` — Pure-Python Git internals (zero external dependencies):
  - `objects.py`: SHA-1 content-addressable store, zlib compression, blobs, binary trees, commits
  - `index.py`: `.minigit/index` staging area
  - `refs.py`: `HEAD`, branch refs, revision resolution
  - `diff.py`: Unified diff generator
  - `repo.py`: `Repository` API (`init`, `add`, `commit`, `status`, `log`, `branch`, `checkout`)
  - `cli.py`: CLI (`python -m minigit <command>`)
- `server/app.py` — FastAPI REST API + static file server
- `web/` — GitHub-style Code & History Browser (Repositories, File Tree, Blob Viewer, Commit Log, Diffs, Object Inspector)

## Run the Website

```bash
.venv/bin/uvicorn server.app:app --reload
```

Then open http://127.0.0.1:8000 in your browser.

## Run Tests

```bash
.venv/bin/pytest
```
