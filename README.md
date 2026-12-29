# MiniGit v3.0

An independently implemented, pure-Python miniature version-control system inspired by Git, paired with a live interactive web UI (**[minigit.parikshit07.tech](https://minigit.parikshit07.tech)**).

<p align="center">
  <a href="https://minigit.parikshit07.tech" target="_blank">
    <img src="minigit-ui.png" alt="MiniGit — Git Internals Visible From Disk to Browser" width="100%" />
  </a>
</p>

## Architecture

```mermaid
flowchart LR
    WD["Working Directory"] -->|"minigit add / stash"| IDX[".minigit/index"]
    IDX -->|"minigit commit / rebase"| OBJ[".minigit/objects (Loose + .pack/.idx)"]
    OBJ -->|"minigit gc"| PACK["Delta-Compressed Packfile"]
    OBJ -->|"updates"| REF[".minigit/refs/heads & tags"]
    HEAD[".minigit/HEAD"] -->|"symbolic or detached"| REF
    REF -->|"audit trail"| LOGS[".minigit/logs (reflog & stash)"]
```

---

## Version-Wise Development Roadmap

### Version 1.0 — Core Version Control System (Completed)

- [x] Repository initialization (`init`)
- [x] User configuration (`config`)
- [x] SHA-1 hashing & content-addressable object storage
- [x] `blob`, binary `tree`, and `commit` serialization & deserialization
- [x] Staging area (`add`, `reset`, `rm`)
- [x] File tracking (`status`), history (`log`), inspection (`show`)
- [x] Line-based unified diffs (`diff`, `diff --staged`)
- [x] File restoration (`restore` from index, `HEAD`, or `--source`)
- [x] `.minigitignore` pattern filtering
- [x] Branch management (`branch`, `checkout`, `switch`, `HEAD` & refs)
- [x] Fast-forward & three-way merging (`merge`), conflict markers, and merge commits
- [x] Interactive web browser, 4-layer architecture tracer, live CLI sandbox & Object X-Ray

---

### Version 2.0 — Advanced Version Control (Completed)

- [x] `stash` (`push`, `list`, `apply`, `pop`, `drop`)
- [x] `tag` (lightweight & annotated `tag` objects)
- [x] `reflog` (tracks `HEAD`, branches, and stash history)
- [x] `cherry-pick`, `rebase` (`--continue`, `--abort`), and `merge --abort`
- [x] `blame` (line-by-line commit attribution) & `bisect` (`start`, `good`, `bad`, `reset`)
- [x] Detached `HEAD` support & `rev~N` / `rev^` revision resolution
- [x] Rename detection (exact + similarity-based), binary file detection, and `diff --stat` / `-U`
- [x] Garbage collection (`gc`), unreachable object detection, binary delta compression & `.pack`/`.idx` packfiles
- [x] Object database integrity verification (`fsck`), commit DAG visualization (`log --graph`), and `benchmark`

---

### Version 3.0 — Remote Version Control System (Completed)

- [x] Remote repository configuration (`remote add`, `remove`, `set-url`, `-v`, `ls-remote`)
- [x] Repository cloning (`clone`), `fetch`, `pull`, and `push` (`-f`, `-u`)
- [x] Remote-tracking branches (`refs/remotes/<remote>/<branch>`) & upstream branch config
- [x] Object bundle transfer with SHA-1 integrity verification over local & HTTP transports
- [x] FastAPI remote protocol endpoints (`/api/remote/{repo}/info`, `/refs`, `/fetch`, `/push`)
- [x] Bearer token authentication, remote repository validation & network error handling
- [x] Divergent history detection (non-fast-forward push rejection + 3-way merge / conflict handling on pull)

```mermaid
sequenceDiagram
    participant Local as Local Repo
    participant HTTP as FastAPI Remote (/api/remote/repo)
    Local->>HTTP: GET /info + /refs (Bearer token)
    HTTP-->>Local: Remote refs (HEAD, branches, tags)
    Local->>HTTP: POST /fetch (want OIDs, have OIDs)
    HTTP-->>Local: Missing object bundle (base64 + SHA-1 verified)
    Local->>HTTP: POST /push (objects + ref updates)
    HTTP-->>Local: Fast-forward applied or 409 Conflict (divergent)
```

---

## Run Locally & Test

```bash
# Run automated test suite
.venv/bin/python -m pytest -v

# Run local web app
.venv/bin/uvicorn server.app:app --reload
```
