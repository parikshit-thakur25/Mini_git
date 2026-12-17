# MiniGit v1.0

An independently implemented, pure-Python miniature version-control system inspired by Git, paired with a live interactive web UI (**[minigit.parikshit07.tech](https://minigit.parikshit07.tech)**).

<p align="center">
  <a href="https://minigit.parikshit07.tech" target="_blank">
    <img src="minigit-ui.png" alt="MiniGit v1.0 — Git Internals Visible From Disk to Browser" width="100%" />
  </a>
</p>

## Architecture

```mermaid
flowchart LR
    WD["Working Directory"] -->|"minigit add"| IDX[".minigit/index"]
    IDX -->|"minigit commit"| OBJ[".minigit/objects (SHA-1 + zlib)"]
    OBJ -->|"updates"| REF[".minigit/refs/heads/*"]
    HEAD[".minigit/HEAD"] -->|"symbolic ref"| REF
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

### Version 2.0 — Advanced Version Control (Upcoming)

- [ ] `stash`, `tag`, `reflog`, `cherry-pick`, `rebase`, `blame`, `bisect`
- [ ] Detached `HEAD` enhancements, rename detection, merge abort
- [ ] Garbage collection (`gc`), unreachable object detection, delta compression & packfiles
- [ ] Performance benchmarking & storage optimization

---

### Version 3.0 — Remote Version Control System (Upcoming)

- [ ] Remote configuration (`remote`), `clone`, `fetch`, `push`, `pull`
- [ ] Remote branch tracking & object transfer protocol
- [ ] Divergent history synchronization, authentication & network error recovery

---

## Run Locally & Test

```bash
# Run automated test suite
.venv/bin/python -m pytest -v

# Run local web app
.venv/bin/uvicorn server.app:app --reload
```
