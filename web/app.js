const state = {
  repo: null,
  branch: "main",
  branches: {},
  path: "",
  tab: "code",
  blobPath: null,
  blobContent: "",
};

const $ = (id) => document.getElementById(id);

const ICONS = {
  dir: `<svg class="entry-icon entry-dir" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M1.5 3.5h4.5l1.5 1.5h7v7.5h-13z"/></svg>`,
  file: `<svg class="entry-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M3 1.5h6.5l3.5 3.5v9.5h-10z"/><path d="M9.5 1.5v3.5h3.5"/></svg>`,
};

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || "Request failed");
  }
  return res.json();
}

function esc(str) {
  return String(str)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

function fmtDate(ts) {
  if (!ts) return "-";
  return new Date(ts * 1000).toISOString().replace("T", " ").slice(0, 16) + "Z";
}

function setHash(hash) {
  if (location.hash !== hash) location.hash = hash;
}

// ---------------------------------------------------------------------------
// Theme Toggle
// ---------------------------------------------------------------------------

$("theme-toggle").addEventListener("click", () => {
  const cur = document.documentElement.getAttribute("data-theme") || "dark";
  const next = cur === "dark" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", next);
  try { localStorage.setItem("minigit-theme", next); } catch (e) { }
});

// ---------------------------------------------------------------------------
// Hero Live Commit DAG Canvas
// ---------------------------------------------------------------------------

function initHeroCanvas() {
  const canvas = $("heroCanvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");

  const frames = [
    { cmd: "minigit add src/main.py README.md", out: "staged 2 blobs -> .minigit/index" },
    { cmd: 'minigit commit -m "initial commit"', out: "[a1c4e09] initial commit (tree 4b825dc)" },
    { cmd: "minigit checkout -b feature/docs", out: "Switched to branch 'feature/docs'" },
    { cmd: 'minigit commit -m "docs: add usage"', out: "[8f3a1c2] docs: add usage (parent a1c4e09)" },
  ];

  // 3D Volumetric "MG" logo made of colored beads
  const points = [];
  function addSegment(x1, y1, x2, y2, steps) {
    for (let s = 0; s <= steps; s++) {
      const t = s / steps;
      const bx = x1 + (x2 - x1) * t;
      const by = y1 + (y2 - y1) * t;
      for (let layer = -1; layer <= 1; layer++) {
        points.push({
          x: bx + (Math.random() - 0.5) * 0.035,
          y: by + (Math.random() - 0.5) * 0.035,
          z: layer * 0.09 + (Math.random() - 0.5) * 0.03,
          kind: (points.length) % 11 === 0 ? 3 : (points.length) % 5 === 0 ? 1 : (points.length) % 3 === 0 ? 2 : 0,
        });
      }
    }
  }

  // Letter "M" (left: x from -0.95 to -0.15)
  addSegment(-0.95, 0.52, -0.95, -0.52, 18);
  addSegment(-0.95, -0.52, -0.55, 0.08, 14);
  addSegment(-0.55, 0.08, -0.15, -0.52, 14);
  addSegment(-0.15, -0.52, -0.15, 0.52, 18);

  // Letter "G" (right: x from 0.15 to 0.95)
  const gSteps = 44;
  for (let i = 0; i <= gSteps; i++) {
    const a = 0.35 + (i / gSteps) * (Math.PI * 1.65); // open on right
    const bx = 0.55 + Math.cos(a) * 0.40;
    const by = Math.sin(a) * 0.52;
    for (let layer = -1; layer <= 1; layer++) {
      points.push({
        x: bx + (Math.random() - 0.5) * 0.03,
        y: by + (Math.random() - 0.5) * 0.03,
        z: layer * 0.09 + (Math.random() - 0.5) * 0.03,
        kind: (points.length) % 11 === 0 ? 3 : (points.length) % 5 === 0 ? 1 : (points.length) % 3 === 0 ? 2 : 0,
      });
    }
  }
  addSegment(0.55, 0.06, 0.93, 0.06, 10);
  addSegment(0.93, 0.06, 0.93, 0.42, 9);

  let step = 0;
  let tick = 0;
  let angle = 0;

  function resize() {
    const rect = canvas.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    canvas.width = rect.width * dpr;
    canvas.height = rect.height * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }
  resize();
  window.addEventListener("resize", resize);

  function draw() {
    const w = canvas.getBoundingClientRect().width;
    const h = canvas.getBoundingClientRect().height;
    const isLight = document.documentElement.getAttribute("data-theme") === "light";

    ctx.clearRect(0, 0, w, h);

    const cx = w * 0.41;
    const cy = h * 0.52;
    const scaleBase = Math.min(w, h) * 0.44;
    // Gentle oscillating 3D yaw so "MG" stays readable
    const yaw = Math.sin(angle) * 0.52;
    const pitch = Math.cos(angle * 0.7) * 0.14;
    const cosA = Math.cos(yaw);
    const sinA = Math.sin(yaw);
    const cosT = Math.cos(pitch);
    const sinT = Math.sin(pitch);

    const palette = isLight
      ? ["#3f3f46", "#b45309", "#be123c", "#0f766e"]
      : ["#52525b", "#c98a32", "#d94668", "#4ea89e"];

    const projected = [];
    for (const p of points) {
      const rx = p.x * cosA - p.z * sinA;
      const rz = p.x * sinA + p.z * cosA;
      const ry = p.y * cosT - rz * sinT;
      const fz = p.y * sinT + rz * cosT;
      const persp = 2.4 / (3.0 - fz);
      projected.push({
        sx: cx + rx * scaleBase * persp,
        sy: cy + ry * scaleBase * persp,
        fz,
        kind: p.kind,
      });
    }

    projected.sort((a, b) => a.fz - b.fz);

    for (const pt of projected) {
      const minAlpha = isLight ? 0.45 : 0.3;
      const alpha = Math.max(minAlpha, Math.min(0.95, (pt.fz + 1.0) * 0.6));
      const size = pt.fz > 0.05 ? 2.6 : 1.9;
      ctx.globalAlpha = alpha;
      ctx.fillStyle = palette[pt.kind];
      ctx.beginPath();
      ctx.arc(pt.sx, pt.sy, size, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.globalAlpha = 1;

    angle += 0.015;
    tick++;
    if (tick % 170 === 0) {
      step = (step + 1) % frames.length;
      $("heroTyped").textContent = frames[step].cmd;
      $("heroOut").textContent = frames[step].out;
    }
    requestAnimationFrame(draw);
  }
  draw();
}

// ---------------------------------------------------------------------------
// Interactive 4-Layer Architecture Tracer
// ---------------------------------------------------------------------------

const ARCH_NODES = [
  // Layer 1: Entry
  { id: "cli", layer: 0, x: 180, y: 20, w: 230, h: 62, title: "cli.py", sub: "argparse CLI", color: "#d94668" },
  { id: "api", layer: 0, x: 530, y: 20, w: 230, h: 62, title: "server/app.py", sub: "FastAPI REST + UI", color: "#d94668" },
  // Layer 2: Core
  { id: "repo", layer: 1, x: 310, y: 140, w: 320, h: 64, title: "Repository (repo.py)", sub: "orchestration & tree walks", color: "#c98a32" },
  // Layer 3: Engine modules
  { id: "objects", layer: 2, x: 20, y: 266, w: 212, h: 64, title: "objects.py", sub: "SHA-1 + zlib + trees", color: "#d94668" },
  { id: "index", layer: 2, x: 250, y: 266, w: 212, h: 64, title: "index.py", sub: "staging entries JSON", color: "#c98a32" },
  { id: "refs", layer: 2, x: 480, y: 266, w: 212, h: 64, title: "refs.py", sub: "HEAD & branches", color: "#4ea89e" },
  { id: "diff", layer: 2, x: 710, y: 266, w: 212, h: 64, title: "diff.py", sub: "unified patches", color: "#4ea89e" },
  // Layer 4: Disk
  { id: "disk_obj", layer: 3, x: 20, y: 394, w: 212, h: 62, title: ".minigit/objects/", sub: "blobs, trees, commits", color: "#a1a1aa" },
  { id: "disk_idx", layer: 3, x: 250, y: 394, w: 212, h: 62, title: ".minigit/index", sub: "staged path -> oid", color: "#a1a1aa" },
  { id: "disk_refs", layer: 3, x: 480, y: 394, w: 212, h: 62, title: ".minigit/refs/heads/", sub: "branch -> commit oid", color: "#a1a1aa" },
  { id: "disk_head", layer: 3, x: 710, y: 394, w: 212, h: 62, title: ".minigit/HEAD", sub: "symbolic ref or oid", color: "#a1a1aa" },
];

const ARCH_EDGES = [
  ["cli", "repo"], ["api", "repo"],
  ["repo", "objects"], ["repo", "index"], ["repo", "refs"], ["repo", "diff"],
  ["objects", "disk_obj"], ["index", "disk_idx"], ["refs", "disk_refs"], ["refs", "disk_head"],
];

const TRACES = {
  all: {
    kicker: "OVERVIEW",
    title: "Complete Python MiniGit Pipeline",
    lead: "Every CLI command and FastAPI endpoint flows through Repository (repo.py), which delegates to four focused pure-Python modules.",
    nodes: ARCH_NODES.map((n) => n.id),
    edges: ARCH_EDGES.map((e) => e.join("->")),
    steps: [
      "CLI (cli.py) or FastAPI (server/app.py) parses user intent and opens Repository.find().",
      "repo.py coordinates staging, tree construction, commits, status, and diffs.",
      "Each subsystem reads and writes its own dedicated file inside .minigit/.",
    ],
    facts: { "Core Deps": "0 (Python stdlib only)", "Object Format": "Git SHA-1 + zlib", "Web Stack": "FastAPI + Vanilla JS" },
  },
  init: {
    kicker: "MINIGIT INIT",
    title: "Initialize .minigit/ repository",
    lead: "Creates the content-addressable directory skeleton and sets HEAD to refs/heads/main.",
    nodes: ["cli", "api", "repo", "refs", "disk_obj", "disk_refs", "disk_head"],
    edges: ["cli->repo", "api->repo", "repo->refs", "refs->disk_head"],
    steps: [
      "Repository.init() creates .minigit/objects/ and .minigit/refs/heads/.",
      "refs.write_head_symbolic() writes 'ref: refs/heads/main' into .minigit/HEAD.",
    ],
    facts: { "Command": "python -m minigit init", "Writes": ".minigit/HEAD", "Initial Branch": "main (unborn)" },
  },
  add: {
    kicker: "MINIGIT ADD",
    title: "Hash blobs & update staging index",
    lead: "Reads working files, compresses them as Git blobs, and records their OIDs in .minigit/index.",
    nodes: ["cli", "repo", "objects", "index", "disk_obj", "disk_idx"],
    edges: ["cli->repo", "repo->objects", "repo->index", "objects->disk_obj", "index->disk_idx"],
    steps: [
      "objects.hash_object() prepends 'blob <size>\\0', computes SHA-1, and writes zlib bytes to .minigit/objects/.",
      "index.write_index() records relative path, blob OID, mode, size, and mtime_ns.",
    ],
    facts: { "Command": "minigit add <paths>", "Writes": "objects/ + index", "Deduplication": "Identical files share 1 blob" },
  },
  commit: {
    kicker: "MINIGIT COMMIT",
    title: "Build binary tree & advance branch ref",
    lead: "Converts the flat index into nested binary trees, writes a commit object, and moves the branch pointer.",
    nodes: ["cli", "api", "repo", "index", "objects", "refs", "disk_idx", "disk_obj", "disk_refs", "disk_head"],
    edges: ["cli->repo", "api->repo", "repo->index", "repo->objects", "repo->refs", "index->disk_idx", "objects->disk_obj", "refs->disk_refs", "refs->disk_head"],
    steps: [
      "repo._build_tree_from_index() writes nested Git binary tree objects bottom-up.",
      "refs.resolve_head() fetches the parent commit OID.",
      "objects.hash_object() writes the serialized commit and refs.write_ref() updates the active branch.",
    ],
    facts: { "Command": "minigit commit -m '...'", "Objects Created": "tree(s) + commit", "Ref Updated": ".minigit/refs/heads/<branch>" },
  },
  status: {
    kicker: "MINIGIT STATUS",
    title: "Three-way compare: HEAD vs Index vs Disk",
    lead: "Detects staged, modified, and untracked files without writing any objects.",
    nodes: ["cli", "repo", "refs", "objects", "index", "disk_head", "disk_refs", "disk_obj", "disk_idx"],
    edges: ["cli->repo", "repo->refs", "repo->objects", "repo->index", "refs->disk_head", "refs->disk_refs", "objects->disk_obj", "index->disk_idx"],
    steps: [
      "Reads HEAD commit tree and flattens it into {path: blob_oid}.",
      "Compares HEAD vs .minigit/index for staged changes.",
      "Hashes working tree files in memory (write=False) vs index for modified/untracked files.",
    ],
    facts: { "Command": "minigit status", "Disk Writes": "None (read-only)", "Checks": "staged / modified / untracked" },
  },
  log: {
    kicker: "MINIGIT LOG",
    title: "Walk parent commit chain",
    lead: "Starts from HEAD or a branch ref and traverses parent OIDs backwards.",
    nodes: ["cli", "api", "repo", "refs", "objects", "disk_head", "disk_refs", "disk_obj"],
    edges: ["cli->repo", "api->repo", "repo->refs", "repo->objects", "refs->disk_head", "refs->disk_refs", "objects->disk_obj"],
    steps: [
      "refs.resolve_rev() resolves HEAD or branch name to a 40-char commit OID.",
      "objects.read_object() + parse_commit() reads each commit and queues its parent OIDs.",
    ],
    facts: { "Command": "minigit log", "API": "GET /api/repos/{name}/commits", "Traversal": "BFS over parent OIDs" },
  },
  branch: {
    kicker: "MINIGIT BRANCH",
    title: "Create or list branch pointers",
    lead: "A branch is just a 41-byte file in .minigit/refs/heads/ holding a commit hash.",
    nodes: ["cli", "api", "repo", "refs", "disk_refs", "disk_head"],
    edges: ["cli->repo", "api->repo", "repo->refs", "refs->disk_refs", "refs->disk_head"],
    steps: [
      "refs.resolve_rev('HEAD') gets the current commit OID.",
      "refs.write_ref() writes that OID to .minigit/refs/heads/<name>.",
    ],
    facts: { "Command": "minigit branch <name>", "Cost": "O(1) — single 41B file", "API": "POST /api/repos/{name}/branches" },
  },
  checkout: {
    kicker: "MINIGIT CHECKOUT",
    title: "Restore working tree & move HEAD",
    lead: "Expands the target commit's tree onto disk, rebuilds the index, and updates HEAD.",
    nodes: ["cli", "repo", "refs", "objects", "index", "disk_refs", "disk_head", "disk_obj", "disk_idx"],
    edges: ["cli->repo", "repo->refs", "repo->objects", "repo->index", "refs->disk_refs", "refs->disk_head", "objects->disk_obj", "index->disk_idx"],
    steps: [
      "Resolves target branch/OID and reads its flattened tree.",
      "Removes files not in target tree and writes target blobs to the working directory.",
      "Rebuilds .minigit/index and updates .minigit/HEAD.",
    ],
    facts: { "Command": "minigit checkout <target>", "Updates": "Worktree + index + HEAD", "Supports": "Branches & detached OIDs" },
  },
  webdiff: {
    kicker: "WEB DIFF VIEWER",
    title: "Compute color-coded unified diffs",
    lead: "Powers the Commits & Diffs tab in the browser by comparing a commit's tree against its parent.",
    nodes: ["api", "repo", "objects", "diff", "disk_obj"],
    edges: ["api->repo", "repo->objects", "repo->diff", "objects->disk_obj"],
    steps: [
      "GET /api/repos/{name}/commits/{oid} calls repo.commit_diff(oid).",
      "Flattens parent tree and commit tree, skipping unchanged blob OIDs.",
      "diff.unified_diff_bytes() emits unified patches rendered with green/red/cyan highlights.",
    ],
    facts: { "Endpoint": "GET .../commits/{oid}", "Binary Safe": "Detects NUL bytes", "UI": "Commits & Diffs tab" },
  },
};

function renderArchitectureSvg() {
  const svg = $("archSvg");
  if (!svg) return;
  const ns = "http://www.w3.org/2000/svg";
  const nodeMap = Object.fromEntries(ARCH_NODES.map((n) => [n.id, n]));

  let html = "";
  for (const [fromId, toId] of ARCH_EDGES) {
    const a = nodeMap[fromId];
    const b = nodeMap[toId];
    const x1 = a.x + a.w / 2;
    const y1 = a.y + a.h;
    const x2 = b.x + b.w / 2;
    const y2 = b.y;
    const my = (y1 + y2) / 2;
    html += `<path class="arch-edge" data-edge="${fromId}->${toId}" d="M${x1},${y1} C${x1},${my} ${x2},${my} ${x2},${y2}" fill="none" stroke="${b.color}" stroke-width="2" opacity="0.65" />`;
  }

  for (const n of ARCH_NODES) {
    html += `
      <g class="arch-node" data-node="${n.id}">
        <rect x="${n.x}" y="${n.y}" width="${n.w}" height="${n.h}" rx="9" fill="var(--surface)" stroke="${n.color}" stroke-width="2.6" />
        <text x="${n.x + 14}" y="${n.y + 26}" fill="var(--text)" font-family="JetBrains Mono, monospace" font-size="15" font-weight="600">${n.title}</text>
        <text x="${n.x + 14}" y="${n.y + 46}" fill="var(--muted)" font-family="Space Grotesk, sans-serif" font-size="13">${n.sub}</text>
      </g>`;
  }

  svg.innerHTML = html;

  svg.querySelectorAll(".arch-node").forEach((el) => {
    el.addEventListener("click", () => {
      const id = el.dataset.node;
      const match = Object.keys(TRACES).find((k) => k !== "all" && TRACES[k].nodes.includes(id));
      applyTrace(match || "all");
    });
  });

  $("archPicks").querySelectorAll(".arch-btn").forEach((btn) => {
    btn.addEventListener("click", () => applyTrace(btn.dataset.trace));
  });

  applyTrace("all");
}

function applyTrace(key) {
  const t = TRACES[key] || TRACES.all;
  $("archPicks").querySelectorAll(".arch-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.trace === key);
  });

  document.querySelectorAll(".arch-node").forEach((el) => {
    el.classList.toggle("dimmed", !t.nodes.includes(el.dataset.node));
  });
  document.querySelectorAll(".arch-edge").forEach((el) => {
    const active = t.edges.includes(el.dataset.edge);
    el.classList.toggle("dimmed", !active);
    el.setAttribute("stroke-width", active ? "2.6" : "1.5");
  });

  $("archKicker").textContent = t.kicker;
  $("archLead").textContent = t.lead;
}

// ---------------------------------------------------------------------------
// Hash Router
// ---------------------------------------------------------------------------

if ("scrollRestoration" in history) {
  history.scrollRestoration = "manual";
}

function initScrollReveal() {
  const els = document.querySelectorAll(".reveal");
  const io = new IntersectionObserver(
    (entries) => {
      for (const entry of entries) {
        if (entry.isIntersecting) {
          entry.target.classList.add("is-visible");
        }
      }
    },
    { threshold: 0.14 }
  );
  els.forEach((el) => io.observe(el));
}

function updateScrollSpy() {
  if ($("view-home").hidden) return;
  const y = window.scrollY;
  if ($("cue-arch")) {
    $("cue-arch").classList.toggle("is-hidden", y > 40);
  }

  const archTop = $("architecture")?.offsetTop ?? 99999;
  const sandboxTop = $("sandbox")?.offsetTop ?? 99999;
  const activeKey = y >= sandboxTop - 260 ? "sandbox" : y >= archTop - 260 ? "architecture" : "overview";

  document.querySelectorAll(".nav-link").forEach((a) => {
    a.classList.toggle("active", a.dataset.nav === activeKey);
  });
}

window.addEventListener("scroll", updateScrollSpy, { passive: true });
initScrollReveal();

async function handleRoute() {
  const raw = location.hash.replace(/^#\/?/, "");

  document.querySelectorAll(".nav-link").forEach((a) => a.classList.remove("active"));

  if (!raw || raw === "architecture" || raw === "sandbox") {
    $("view-home").hidden = false;
    $("view-repos").hidden = true;
    $("view-repo").hidden = true;
    $("repo-crumb-sep").hidden = true;
    $("topbar-repo-name").hidden = true;

    const navKey = raw || "overview";
    if (navKey === "overview") {
      window.scrollTo({ top: 0, behavior: "smooth" });
    } else if (navKey === "architecture") {
      $("architecture")?.scrollIntoView({ behavior: "smooth" });
    } else if (navKey === "sandbox") {
      $("sandbox")?.scrollIntoView({ behavior: "smooth" });
    }
    updateScrollSpy();
    return;
  }

  if (raw === "repos") {
    document.querySelector('.nav-link[data-nav="repos"]')?.classList.add("active");
    await showReposView();
    return;
  }

  const parts = raw.split("/").map(decodeURIComponent);
  if (parts[0] === "repo" && parts[1]) {
    document.querySelector('.nav-link[data-nav="repos"]')?.classList.add("active");
    const repoName = parts[1];
    const mode = parts[2] || "tree";
    const rev = parts[3] || "main";
    const restPath = parts.slice(4).join("/");

    if (state.repo !== repoName) {
      await loadRepoMeta(repoName);
    }
    $("view-home").hidden = true;
    $("view-repos").hidden = true;
    $("view-repo").hidden = false;

    if (mode === "commits") {
      state.branch = rev;
      renderBranchSelect();
      switchTab("commits", false);
      await loadCommitsView();
    } else if (mode === "commit" && rev) {
      switchTab("commits", false);
      await loadCommitDetail(rev);
    } else if (mode === "blob") {
      state.branch = rev;
      state.blobPath = restPath;
      state.path = restPath.includes("/") ? restPath.split("/").slice(0, -1).join("/") : "";
      renderBranchSelect();
      switchTab("code", false);
      await loadCodeView();
    } else {
      state.branch = rev;
      state.path = restPath;
      state.blobPath = null;
      renderBranchSelect();
      switchTab("code", false);
      await loadCodeView();
    }
    return;
  }

  await showReposView();
}

// ---------------------------------------------------------------------------
// Repositories List & Browser
// ---------------------------------------------------------------------------

async function showReposView() {
  state.repo = null;
  $("view-home").hidden = true;
  $("view-repos").hidden = false;
  $("view-repo").hidden = true;
  $("repo-crumb-sep").hidden = true;
  $("topbar-repo-name").hidden = true;

  const repos = await api("/api/repos");
  $("repos-count").textContent = `${repos.length} repositories`;
  const tbody = $("repos-tbody");

  if (!repos.length) {
    tbody.innerHTML = `<tr><td colspan="4" class="muted">No repositories yet. Click + Init Repo.</td></tr>`;
    return;
  }

  tbody.innerHTML = repos
    .map(
      (r) => `
      <tr data-repo="${esc(r.name)}">
        <td><strong style="color:var(--accent)">${esc(r.name)}</strong></td>
        <td><code>${esc(r.branch || "main")}</code></td>
        <td class="muted">${r.latest_commit ? esc(r.latest_commit.message) : "(empty)"}</td>
        <td class="num"><code>${r.commit_count}</code></td>
      </tr>`
    )
    .join("");

  tbody.querySelectorAll("tr[data-repo]").forEach((row) => {
    row.addEventListener("click", () => {
      setHash(`#/repo/${encodeURIComponent(row.dataset.repo)}/tree/main`);
    });
  });
}

async function loadRepoMeta(name) {
  state.repo = name;
  $("repo-crumb-sep").hidden = false;
  $("topbar-repo-name").hidden = false;
  $("topbar-repo-name").textContent = name;
  $("topbar-repo-name").href = `#/repo/${encodeURIComponent(name)}/tree/main`;

  const summary = await api(`/api/repos/${encodeURIComponent(name)}/summary`);
  state.branches = summary.branches;
  const names = Object.keys(summary.branches);
  if (!names.includes(state.branch)) {
    state.branch = summary.active_branch && names.includes(summary.active_branch)
      ? summary.active_branch
      : names[0] || "main";
  }
  renderBranchSelect();
}

function renderBranchSelect() {
  const sel = $("branch-select");
  const names = Object.keys(state.branches);
  if (!names.length) {
    sel.innerHTML = `<option value="main">main (unborn)</option>`;
    return;
  }
  sel.innerHTML = names
    .map((b) => `<option value="${esc(b)}" ${b === state.branch ? "selected" : ""}>${esc(b)}</option>`)
    .join("");
}

function switchTab(tab, navigate = true) {
  state.tab = tab;
  document.querySelectorAll(".tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tab);
  });
  $("tab-code").hidden = tab !== "code";
  $("tab-commits").hidden = tab !== "commits";

  if (navigate && state.repo) {
    if (tab === "code") {
      setHash(`#/repo/${encodeURIComponent(state.repo)}/tree/${encodeURIComponent(state.branch)}`);
    } else {
      setHash(`#/repo/${encodeURIComponent(state.repo)}/commits/${encodeURIComponent(state.branch)}`);
    }
  }
}

function renderBreadcrumbs() {
  const container = $("code-breadcrumbs");
  const parts = state.path ? state.path.split("/") : [];
  let html = `<button data-path="">${esc(state.repo)}</button>`;
  let acc = "";
  for (const part of parts) {
    acc = acc ? `${acc}/${part}` : part;
    html += `<span class="muted">/</span><button data-path="${esc(acc)}">${esc(part)}</button>`;
  }
  if (state.blobPath) {
    html += `<span class="muted">/</span><strong>${esc(state.blobPath.split("/").pop())}</strong>`;
  }
  container.innerHTML = html;
  container.querySelectorAll("button").forEach((btn) => {
    btn.addEventListener("click", () => {
      const p = btn.dataset.path;
      const suffix = p ? `/${p.split("/").map(encodeURIComponent).join("/")}` : "";
      setHash(`#/repo/${encodeURIComponent(state.repo)}/tree/${encodeURIComponent(state.branch)}${suffix}`);
    });
  });
}

async function loadCodeView() {
  renderBreadcrumbs();
  const hasCommits = Object.keys(state.branches).length > 0;
  $("empty-repo-banner").hidden = hasCommits;
  $("tree-card").hidden = !hasCommits || Boolean(state.blobPath);
  $("blob-card").hidden = !state.blobPath;
  $("readme-card").hidden = true;

  if (!hasCommits) return;

  if (state.blobPath) {
    const blob = await api(
      `/api/repos/${encodeURIComponent(state.repo)}/blob?rev=${encodeURIComponent(state.branch)}&path=${encodeURIComponent(state.blobPath)}`
    );
    state.blobContent = blob.content || "";
    $("blob-path").textContent = blob.path;
    $("blob-size").textContent = `${blob.size} B`;
    const oidBtn = $("blob-oid-btn");
    oidBtn.textContent = blob.oid.slice(0, 7);
    oidBtn.onclick = () => openObjectInspector(blob.oid);

    if (blob.is_binary) {
      $("blob-content").innerHTML = `<div style="padding:16px" class="muted">Binary blob (${blob.size} bytes)</div>`;
    } else {
      const rows = blob.content
        .split("\n")
        .map((line, i) => `<tr><td class="line-no">${i + 1}</td><td>${esc(line)}</td></tr>`)
        .join("");
      $("blob-content").innerHTML = `<table class="code-lines"><tbody>${rows}</tbody></table>`;
    }
    return;
  }

  const [treeData, commits] = await Promise.all([
    api(`/api/repos/${encodeURIComponent(state.repo)}/tree?rev=${encodeURIComponent(state.branch)}&path=${encodeURIComponent(state.path)}`),
    api(`/api/repos/${encodeURIComponent(state.repo)}/commits?rev=${encodeURIComponent(state.branch)}&limit=1`),
  ]);

  const latest = commits[0];
  $("latest-commit-bar").innerHTML = latest
    ? `<span><strong>${esc(latest.author.split("<")[0].trim())}</strong>: ${esc(latest.message)}</span>
       <button class="oid-pill" data-oid="${latest.oid}">${latest.oid.slice(0, 7)}</button>`
    : "";
  const latestBtn = $("latest-commit-bar").querySelector(".oid-pill");
  if (latestBtn) latestBtn.addEventListener("click", () => openObjectInspector(latestBtn.dataset.oid));

  const rows = $("tree-rows");
  let rowsHtml = "";
  if (state.path) {
    const parentPath = state.path.split("/").slice(0, -1).join("/");
    rowsHtml += `<tr data-up="${esc(parentPath)}"><td colspan="2" class="muted">..</td></tr>`;
  }

  for (const entry of treeData.entries) {
    const icon = entry.type === "tree" ? ICONS.dir : ICONS.file;
    const cls = entry.type === "tree" ? "entry-dir" : "";
    rowsHtml += `
      <tr data-type="${entry.type}" data-path="${esc(entry.path)}">
        <td><div class="entry-cell">${icon}<span class="${cls}">${esc(entry.name)}</span></div></td>
        <td class="num"><button class="oid-pill" data-oid="${entry.oid}">${entry.oid.slice(0, 7)}</button></td>
      </tr>`;
  }
  rows.innerHTML = rowsHtml;

  rows.querySelectorAll("tr").forEach((row) => {
    row.addEventListener("click", (e) => {
      if (e.target.classList.contains("oid-pill")) {
        e.stopPropagation();
        openObjectInspector(e.target.dataset.oid);
        return;
      }
      if (row.dataset.up !== undefined) {
        const up = row.dataset.up;
        const suffix = up ? `/${up.split("/").map(encodeURIComponent).join("/")}` : "";
        setHash(`#/repo/${encodeURIComponent(state.repo)}/tree/${encodeURIComponent(state.branch)}${suffix}`);
      } else if (row.dataset.type === "tree") {
        const suffix = row.dataset.path.split("/").map(encodeURIComponent).join("/");
        setHash(`#/repo/${encodeURIComponent(state.repo)}/tree/${encodeURIComponent(state.branch)}/${suffix}`);
      } else {
        const suffix = row.dataset.path.split("/").map(encodeURIComponent).join("/");
        setHash(`#/repo/${encodeURIComponent(state.repo)}/blob/${encodeURIComponent(state.branch)}/${suffix}`);
      }
    });
  });

  const readmeEntry = treeData.entries.find((e) => e.type === "blob" && e.name.toLowerCase() === "readme.md");
  if (readmeEntry) {
    const readme = await api(
      `/api/repos/${encodeURIComponent(state.repo)}/blob?rev=${encodeURIComponent(state.branch)}&path=${encodeURIComponent(readmeEntry.path)}`
    );
    $("readme-card").hidden = false;
    $("readme-content").textContent = readme.content || "";
  }
}

async function loadCommitsView() {
  $("commits-branch-label").textContent = state.branch;
  $("commits-list").hidden = false;
  $("commit-detail").hidden = true;
  $("btn-back-commits").hidden = true;

  if (!Object.keys(state.branches).length) {
    $("commits-list").innerHTML = `<div class="empty-panel muted">No commits yet.</div>`;
    return;
  }

  const commits = await api(
    `/api/repos/${encodeURIComponent(state.repo)}/commits?rev=${encodeURIComponent(state.branch)}`
  );
  $("commits-list").innerHTML = commits
    .map(
      (c) => `
      <div class="commit-row">
        <div class="commit-left">
          <span class="commit-dot"></span>
          <div>
            <div class="commit-msg" data-oid="${c.oid}">${esc(c.message)}</div>
            <div class="muted" style="font-size:12px">${esc(c.author)} &bull; ${fmtDate(c.timestamp)}</div>
          </div>
        </div>
        <div style="display:flex;gap:8px;align-items:center">
          <button class="oid-pill" data-inspect="${c.oid}">${c.oid.slice(0, 7)}</button>
          <button class="btn btn-secondary btn-sm" data-diff="${c.oid}">View Diff</button>
        </div>
      </div>`
    )
    .join("");

  $("commits-list").querySelectorAll("[data-diff], .commit-msg").forEach((el) => {
    el.addEventListener("click", () => {
      const oid = el.dataset.diff || el.dataset.oid;
      setHash(`#/repo/${encodeURIComponent(state.repo)}/commit/${oid}`);
    });
  });
  $("commits-list").querySelectorAll("[data-inspect]").forEach((el) => {
    el.addEventListener("click", () => openObjectInspector(el.dataset.inspect));
  });
}

async function loadCommitDetail(oid) {
  const data = await api(
    `/api/repos/${encodeURIComponent(state.repo)}/commits/${encodeURIComponent(oid)}`
  );
  $("commits-branch-label").textContent = oid.slice(0, 7);
  $("commits-list").hidden = true;
  $("commit-detail").hidden = false;
  $("btn-back-commits").hidden = false;

  const c = data.commit;
  const diffsHtml = data.diffs
    .map((d) => {
      const linesHtml = d.patch
        .split("\n")
        .map((line) => {
          let cls = "";
          if (line.startsWith("+") && !line.startsWith("+++")) cls = "add";
          else if (line.startsWith("-") && !line.startsWith("---")) cls = "del";
          else if (line.startsWith("@@")) cls = "hunk";
          return `<div class="diff-line ${cls}">${esc(line)}</div>`;
        })
        .join("");
      return `
        <div class="panel">
          <div class="panel-head">
            <strong>${esc(d.path)}</strong>
            <span class="diff-badge diff-${d.status}">${d.status}</span>
          </div>
          <div class="diff-lines">${linesHtml}</div>
        </div>`;
    })
    .join("");

  $("commit-detail").innerHTML = `
    <div class="panel">
      <div class="panel-head">
        <strong>${esc(c.message)}</strong>
        <button class="oid-pill" id="detail-inspect-oid">${c.oid.slice(0, 7)}</button>
      </div>
      <div style="padding:12px 16px" class="muted">
        Author: ${esc(c.author)} &bull; ${fmtDate(c.timestamp)} &bull; Tree: <code>${c.tree.slice(0, 7)}</code>
      </div>
    </div>
    ${diffsHtml || '<div class="panel empty-panel muted">No file changes in this commit.</div>'}
  `;

  $("detail-inspect-oid").addEventListener("click", () => openObjectInspector(c.oid));
}

// ---------------------------------------------------------------------------
// Modals (Object X-Ray, Init Repo, Branch, Commit)
// ---------------------------------------------------------------------------

function openModal(title, html) {
  $("modal-title").textContent = title;
  $("modal-body").innerHTML = html;
  $("modal-backdrop").hidden = false;
}

function closeModal() {
  $("modal-backdrop").hidden = true;
}

async function openObjectInspector(oid) {
  const obj = await api(`/api/repos/${encodeURIComponent(state.repo)}/objects/${encodeURIComponent(oid)}`);
  let body = `<div class="muted" style="font-family:var(--font-mono);font-size:12px">type=${obj.type} &bull; size=${obj.size}B &bull; ${obj.oid}</div>`;
  if (obj.type === "blob") {
    body += `<pre style="margin:0;padding:12px;background:var(--bg);border:1px solid var(--line);border-radius:8px;max-height:320px;overflow:auto">${esc(
      obj.is_binary ? "(binary blob)" : obj.content
    )}</pre>`;
  } else if (obj.type === "tree") {
    body += `<div class="panel" style="margin:0"><table class="data-table"><tbody>${obj.entries
      .map(
        (e) =>
          `<tr><td><code>${esc(e.mode)}</code> ${esc(e.name)}</td><td class="num"><button class="oid-pill" data-next="${e.oid}">${e.oid.slice(0, 7)}</button></td></tr>`
      )
      .join("")}</tbody></table></div>`;
  } else if (obj.type === "commit") {
    const c = obj.commit;
    body += `<pre style="margin:0;padding:12px;background:var(--bg);border:1px solid var(--line);border-radius:8px">tree    ${c.tree}
parents ${c.parents.join(", ") || "(none)"}
author  ${esc(c.author)}

${esc(c.message)}</pre>`;
  }

  openModal(`Object X-Ray • ${oid.slice(0, 7)}`, body);
  $("modal-body").querySelectorAll("[data-next]").forEach((btn) => {
    btn.addEventListener("click", () => openObjectInspector(btn.dataset.next));
  });
}

function openCommitModal(prefillPath = "", prefillContent = "") {
  openModal(
    `Commit to ${state.branch}`,
    `
    <div class="field"><label>File Path</label><input id="commit-file-path" value="${esc(prefillPath)}" placeholder="src/app.py" /></div>
    <div class="field"><label>Content</label><textarea id="commit-file-content" rows="10">${esc(prefillContent)}</textarea></div>
    <div class="field"><label>Commit Message</label><input id="commit-msg" placeholder="Update file" /></div>
    <button class="btn btn-primary" id="submit-web-commit">Commit Changes</button>
    `
  );
  $("submit-web-commit").addEventListener("click", async () => {
    try {
      const filePath = $("commit-file-path").value.trim();
      await api(`/api/repos/${encodeURIComponent(state.repo)}/commit`, {
        method: "POST",
        body: JSON.stringify({
          branch: state.branch,
          path: filePath,
          content: $("commit-file-content").value,
          message: $("commit-msg").value,
        }),
      });
      closeModal();
      await loadRepoMeta(state.repo);
      setHash(`#/repo/${encodeURIComponent(state.repo)}/blob/${encodeURIComponent(state.branch)}/${filePath}`);
      await handleRoute();
    } catch (err) {
      alert(err.message);
    }
  });
}

// ---------------------------------------------------------------------------
// Events & Boot
// ---------------------------------------------------------------------------

window.addEventListener("hashchange", handleRoute);
$("modal-close").addEventListener("click", closeModal);
$("modal-backdrop").addEventListener("click", (e) => {
  if (e.target === $("modal-backdrop")) closeModal();
});

document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab, true));
});

$("branch-select").addEventListener("change", (e) => {
  const b = e.target.value;
  if (state.tab === "commits") setHash(`#/repo/${encodeURIComponent(state.repo)}/commits/${encodeURIComponent(b)}`);
  else setHash(`#/repo/${encodeURIComponent(state.repo)}/tree/${encodeURIComponent(b)}`);
});

$("btn-back-commits").addEventListener("click", () => {
  setHash(`#/repo/${encodeURIComponent(state.repo)}/commits/${encodeURIComponent(state.branch)}`);
});

$("btn-copy-blob").addEventListener("click", async () => {
  await navigator.clipboard.writeText(state.blobContent);
  $("btn-copy-blob").textContent = "Copied";
  setTimeout(() => { $("btn-copy-blob").textContent = "Copy"; }, 1200);
});

$("btn-new-repo").addEventListener("click", () => {
  openModal(
    "Initialize Repository",
    `<div class="field"><label>Repository Name</label><input id="new-repo-name" placeholder="my-project" /></div>
     <button class="btn btn-primary" id="submit-new-repo">Init Repository</button>`
  );
  $("submit-new-repo").addEventListener("click", async () => {
    try {
      const name = $("new-repo-name").value.trim();
      await api("/api/repos", { method: "POST", body: JSON.stringify({ name }) });
      closeModal();
      setHash(`#/repo/${encodeURIComponent(name)}/tree/main`);
    } catch (err) {
      alert(err.message);
    }
  });
});

$("btn-new-branch").addEventListener("click", () => {
  openModal(
    "Create Branch",
    `<div class="field"><label>Branch Name (from ${esc(state.branch)})</label><input id="new-branch-name" placeholder="feature/new-api" /></div>
     <button class="btn btn-primary" id="submit-new-branch">Create Branch</button>`
  );
  $("submit-new-branch").addEventListener("click", async () => {
    try {
      const name = $("new-branch-name").value.trim();
      await api(`/api/repos/${encodeURIComponent(state.repo)}/branches`, {
        method: "POST",
        body: JSON.stringify({ name, start_rev: state.branch }),
      });
      closeModal();
      await loadRepoMeta(state.repo);
      setHash(`#/repo/${encodeURIComponent(state.repo)}/tree/${encodeURIComponent(name)}`);
    } catch (err) {
      alert(err.message);
    }
  });
});

$("btn-new-file").addEventListener("click", () => openCommitModal(state.path ? `${state.path}/` : "", ""));
$("btn-first-commit").addEventListener("click", () => openCommitModal("README.md", `# ${state.repo}\n`));
$("btn-edit-blob").addEventListener("click", () => openCommitModal(state.blobPath, state.blobContent));

initHeroCanvas();
renderArchitectureSvg();
handleRoute();

// ---------------------------------------------------------------------------
// Split-Pane Interactive CLI Sandbox
// ---------------------------------------------------------------------------

let sandboxVizTab = "commits";
let sandboxInternals = null;

function renderSandboxViz() {
  const body = $("vizBody");
  if (!body || !sandboxInternals) return;

  if (sandboxVizTab === "commits") {
    const commits = sandboxInternals.commits || [];
    body.innerHTML = commits.length
      ? commits
        .map(
          (c) =>
            `<div class="viz-item" style="cursor:pointer" data-xray="${c.oid}"><span><strong style="color:var(--accent)">${c.oid.slice(0, 7)}</strong> ${esc(c.message)}</span><span class="muted">tree ${c.tree.slice(0, 7)}</span></div>`
        )
        .join("")
      : `<div class="muted">No commits yet.</div>`;
  } else if (sandboxVizTab === "index") {
    const idx = sandboxInternals.index || [];
    body.innerHTML = idx.length
      ? idx
        .map(
          (e) =>
            `<div class="viz-item" style="cursor:pointer" data-xray="${e.oid}"><span>${esc(e.path)}</span><span class="muted">${e.oid.slice(0, 7)} &bull; ${e.size}B</span></div>`
        )
        .join("")
      : `<div class="muted">Index is empty.</div>`;
  } else if (sandboxVizTab === "objects") {
    const objs = sandboxInternals.objects || [];
    body.innerHTML = objs.length
      ? objs
        .map(
          (o) =>
            `<div class="viz-item" style="cursor:pointer" data-xray="${o.oid}"><span><code>${o.oid.slice(0, 12)}…</code></span><span style="color:var(--pink)">${o.type} (${o.size}B)</span></div>`
        )
        .join("")
      : `<div class="muted">No objects stored.</div>`;
  } else if (sandboxVizTab === "refs") {
    const branches = Object.entries(sandboxInternals.branches || {});
    body.innerHTML = `
      <div class="viz-item"><span><strong>HEAD</strong></span><span style="color:var(--accent)">${esc(sandboxInternals.head)}</span></div>
      ${branches
        .map(
          ([b, oid]) =>
            `<div class="viz-item" style="cursor:pointer" data-xray="${oid}"><span>refs/heads/<strong>${esc(b)}</strong></span><span class="muted">${oid.slice(0, 7)}</span></div>`
        )
        .join("")}
    `;
  }

  body.querySelectorAll("[data-xray]").forEach((el) => {
    el.addEventListener("click", () => {
      state.repo = "hello-minigit";
      openObjectInspector(el.dataset.xray);
    });
  });
}

async function initSandbox() {
  if (!$("sandboxForm")) return;
  try {
    sandboxInternals = await api("/api/repos/hello-minigit/internals");
    renderSandboxViz();
  } catch (e) {
    // ignore if repo not ready
  }

  $("vizTabs").querySelectorAll(".viz-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      sandboxVizTab = btn.dataset.viz;
      $("vizTabs").querySelectorAll(".viz-tab").forEach((b) => b.classList.toggle("active", b === btn));
      renderSandboxViz();
    });
  });

  async function execCmd(cmd) {
    const log = $("sandboxLog");
    if (cmd.trim().toLowerCase() === "clear") {
      log.innerHTML = "";
      return;
    }
    const entry = document.createElement("div");
    entry.className = "log-entry";
    try {
      const res = await api("/api/repos/hello-minigit/cli", {
        method: "POST",
        body: JSON.stringify({ command: cmd }),
      });
      entry.innerHTML = `<div class="log-cmd">${esc(cmd)}</div><div class="log-out ${res.ok ? "" : "err"}">${esc(res.output)}</div>`;
      log.appendChild(entry);
      log.scrollTop = log.scrollHeight;
      if (res.internals) {
        sandboxInternals = res.internals;
        renderSandboxViz();
      }
    } catch (err) {
      entry.innerHTML = `<div class="log-cmd">${esc(cmd)}</div><div class="log-out err">error: ${esc(err.message || String(err))}</div>`;
      log.appendChild(entry);
      log.scrollTop = log.scrollHeight;
    }
  }

  $("sandboxForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = $("sandboxInput");
    const cmd = input.value.trim() || input.placeholder.trim();
    if (!cmd) return;
    input.value = "";
    await execCmd(cmd);
  });

  document.querySelectorAll(".chip-btn[data-cmd]").forEach((btn) => {
    btn.addEventListener("click", () => execCmd(btn.dataset.cmd));
  });

  $("sandbox-clear").addEventListener("click", () => {
    $("sandboxLog").innerHTML = "";
  });
}

initSandbox();

const ghImportBtn = $("btn-import-gh");
if (ghImportBtn) {
  ghImportBtn.addEventListener("click", () => {
    openModal(
      "Import Public GitHub Repo",
      `<div class="field">
         <label>GitHub Repository (owner/repo or URL)</label>
         <input id="gh-repo-input" placeholder="parikshit-thakur25/Mini_git" />
       </div>
       <button class="btn btn-primary" id="submit-gh-import">Import into MiniGit</button>`
    );
    $("submit-gh-import").addEventListener("click", async () => {
      const btn = $("submit-gh-import");
      btn.disabled = true;
      btn.textContent = "Importing...";
      try {
        const repo = $("gh-repo-input").value.trim();
        const res = await api("/api/repos/import-github", {
          method: "POST",
          body: JSON.stringify({ repo }),
        });
        closeModal();
        setHash(`#/repo/${encodeURIComponent(res.name)}/tree/main`);
      } catch (err) {
        alert(err.message);
        btn.disabled = false;
        btn.textContent = "Import into MiniGit";
      }
    });
  });
}

// ---------------------------------------------------------------------------
// Live Purple Mesh Network Background
// ---------------------------------------------------------------------------

function initCrystalBg() {
  const canvas = $("bgCrystals");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");

  let nodes = [];
  let w = 0;
  let h = 0;
  const pointer = { x: -9999, y: -9999 };
  const MAX_DIST = 165;
  const POINTER_DIST = 200;

  function buildMesh() {
    const dpr = window.devicePixelRatio || 1;
    w = window.innerWidth;
    h = window.innerHeight;
    canvas.width = w * dpr;
    canvas.height = h * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const count = Math.min(90, Math.max(42, Math.floor((w * h) / 18000)));
    nodes = [];
    for (let i = 0; i < count; i++) {
      const angle = Math.random() * Math.PI * 2;
      const speed = 0.18 + Math.random() * 0.28;
      nodes.push({
        x: Math.random() * w,
        y: Math.random() * h,
        vx: Math.cos(angle) * speed,
        vy: Math.sin(angle) * speed,
        r: 1.3 + Math.random() * 1.6,
        phase: Math.random() * Math.PI * 2,
      });
    }
  }

  buildMesh();
  window.addEventListener("resize", buildMesh);
  window.addEventListener("mousemove", (e) => {
    pointer.x = e.clientX;
    pointer.y = e.clientY;
  }, { passive: true });
  window.addEventListener("mouseleave", () => {
    pointer.x = -9999;
    pointer.y = -9999;
  });

  let t = 0;
  function render() {
    ctx.clearRect(0, 0, w, h);
    const isLight = document.documentElement.getAttribute("data-theme") === "light";

    for (const n of nodes) {
      n.x += n.vx;
      n.y += n.vy;
      if (n.x < -20) n.x = w + 20;
      else if (n.x > w + 20) n.x = -20;
      if (n.y < -20) n.y = h + 20;
      else if (n.y > h + 20) n.y = -20;
    }

    // Draw mesh edges between nearby nodes
    ctx.lineWidth = 0.85;
    for (let i = 0; i < nodes.length; i++) {
      const a = nodes[i];
      for (let j = i + 1; j < nodes.length; j++) {
        const b = nodes[j];
        const dx = a.x - b.x;
        const dy = a.y - b.y;
        const dist = Math.hypot(dx, dy);
        if (dist < MAX_DIST) {
          const alpha = (1 - dist / MAX_DIST);
          ctx.strokeStyle = isLight
            ? `rgba(124, 58, 237, ${(alpha * 0.18).toFixed(3)})`
            : `rgba(168, 85, 247, ${(alpha * 0.28).toFixed(3)})`;
          ctx.beginPath();
          ctx.moveTo(a.x, a.y);
          ctx.lineTo(b.x, b.y);
          ctx.stroke();
        }
      }

      // Connect nearby nodes to cursor for interactive mesh feel
      const pdx = a.x - pointer.x;
      const pdy = a.y - pointer.y;
      const pdist = Math.hypot(pdx, pdy);
      if (pdist < POINTER_DIST) {
        const palpha = (1 - pdist / POINTER_DIST);
        ctx.strokeStyle = isLight
          ? `rgba(139, 92, 246, ${(palpha * 0.28).toFixed(3)})`
          : `rgba(192, 132, 252, ${(palpha * 0.42).toFixed(3)})`;
        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.lineTo(pointer.x, pointer.y);
        ctx.stroke();
      }
    }

    // Draw glowing purple mesh nodes
    for (const n of nodes) {
      const pulse = 0.65 + 0.35 * Math.sin(t * 0.025 + n.phase);
      ctx.beginPath();
      ctx.arc(n.x, n.y, n.r, 0, Math.PI * 2);
      ctx.fillStyle = isLight
        ? `rgba(124, 58, 237, ${(0.35 * pulse).toFixed(3)})`
        : `rgba(192, 132, 252, ${(0.55 * pulse).toFixed(3)})`;
      ctx.fill();
    }

    t++;
    requestAnimationFrame(render);
  }
  render();
}

initCrystalBg();

// ---------------------------------------------------------------------------
// Command Palette (Cmd+K / Ctrl+K)
// ---------------------------------------------------------------------------

const CMDK_ACTIONS = [
  { label: "Go to Overview", hint: "#/", run: () => setHash("#/") },
  { label: "Go to Architecture Tracer", hint: "#/architecture", run: () => setHash("#/architecture") },
  { label: "Go to Live CLI Sandbox", hint: "#/sandbox", run: () => setHash("#/sandbox") },
  { label: "Explore Repositories", hint: "#/repos", run: () => setHash("#/repos") },
  { label: "Toggle Light / Dark Theme", hint: "theme", run: () => $("theme-toggle").click() },
  { label: "Download MiniGit for macOS", hint: ".zip", run: () => { location.href = "/api/download/macos"; } },
  { label: "Download MiniGit for Windows", hint: ".zip", run: () => { location.href = "/api/download/windows"; } },
  { label: "Open GitHub Repository", hint: "github.com", run: () => window.open("https://github.com/parikshit-thakur25/Mini_git", "_blank") },
];

const isMacOS = /Mac|iPhone|iPad|iPod/i.test(navigator.platform || navigator.userAgent);
const SHORTCUT_LABEL = isMacOS ? "⌘K" : "Ctrl+K";

function openCmdK() {
  let selectedIdx = 0;
  openModal(
    `Quick Shortcuts (${SHORTCUT_LABEL})`,
    `<input id="cmdkInput" class="cmdk-input" placeholder="Type a command or jump to..." autocomplete="off" />
     <div id="cmdkList" class="cmdk-list"></div>`
  );

  const input = $("cmdkInput");
  const listEl = $("cmdkList");

  function getFiltered() {
    const q = input.value.trim().toLowerCase();
    return CMDK_ACTIONS.filter((a) => !q || a.label.toLowerCase().includes(q) || a.hint.toLowerCase().includes(q));
  }

  function renderList() {
    const items = getFiltered();
    if (selectedIdx >= items.length) selectedIdx = Math.max(0, items.length - 1);
    listEl.innerHTML = items.length
      ? items
        .map(
          (a, i) =>
            `<button type="button" class="cmdk-item ${i === selectedIdx ? "selected" : ""}" data-idx="${i}">
                <span>${esc(a.label)}</span>
                <span class="cmdk-hint">${esc(a.hint)}</span>
              </button>`
        )
        .join("")
      : `<div class="muted" style="padding:10px">No matching commands</div>`;

    listEl.querySelectorAll(".cmdk-item").forEach((btn) => {
      btn.addEventListener("click", () => {
        const item = items[Number(btn.dataset.idx)];
        closeModal();
        item?.run();
      });
    });
  }

  input.addEventListener("input", () => {
    selectedIdx = 0;
    renderList();
  });

  input.addEventListener("keydown", (e) => {
    const items = getFiltered();
    if (e.key === "ArrowDown") {
      e.preventDefault();
      selectedIdx = (selectedIdx + 1) % Math.max(1, items.length);
      renderList();
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      selectedIdx = (selectedIdx - 1 + Math.max(1, items.length)) % Math.max(1, items.length);
      renderList();
    } else if (e.key === "Enter" && items[selectedIdx]) {
      e.preventDefault();
      const item = items[selectedIdx];
      closeModal();
      item.run();
    }
  });

  renderList();
  input.focus();
}

const cmdkBtn = $("cmdk-trigger");
if (cmdkBtn) {
  const kbd = cmdkBtn.querySelector("kbd");
  if (kbd) kbd.textContent = SHORTCUT_LABEL;
  cmdkBtn.title = `Command Palette (${SHORTCUT_LABEL})`;
  cmdkBtn.addEventListener("click", openCmdK);
}
document.addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    if ($("modal-backdrop").hidden) openCmdK();
    else closeModal();
  } else if (e.key === "Escape" && !$("modal-backdrop").hidden) {
    closeModal();
  }
});

// (Continuous scroll-driven pivot is handled by updatePivotScroll)
