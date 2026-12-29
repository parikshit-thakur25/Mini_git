"""Command-line interface for Mini Git (`python -m minigit <command>`)."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone

from .diff import format_diff_stat
from .refs import resolve_head
from .repo import Repository


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="minigit", description="A minimal Git implementation")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize a new repository")
    p_init.add_argument("path", nargs="?", default=".")

    p_hash = sub.add_parser("hash-object", help="Hash a file and optionally write it")
    p_hash.add_argument("-w", "--write", action="store_true")
    p_hash.add_argument("file")

    p_cat = sub.add_parser("cat-file", help="Inspect an object by hash")
    p_cat.add_argument("-t", "--type", action="store_true", help="Show object type")
    p_cat.add_argument("-p", "--pretty", action="store_true", help="Pretty-print object")
    p_cat.add_argument("oid")

    p_add = sub.add_parser("add", help="Stage files for commit")
    p_add.add_argument("paths", nargs="+")

    p_commit = sub.add_parser("commit", help="Record staged changes")
    p_commit.add_argument("-m", "--message", required=True)
    p_commit.add_argument("--author", default=None)

    p_cfg = sub.add_parser("config", help="Get or set repository configuration")
    p_cfg.add_argument("key", nargs="?")
    p_cfg.add_argument("value", nargs="?")

    p_reset = sub.add_parser("reset", help="Unstage files")
    p_reset.add_argument("paths", nargs="+")

    p_rm = sub.add_parser("rm", help="Remove tracked files")
    p_rm.add_argument("paths", nargs="+")

    p_restore = sub.add_parser("restore", help="Restore files")
    p_restore.add_argument("--source", "-s", default=None)
    p_restore.add_argument("--staged", "-S", action="store_true")
    p_restore.add_argument("paths", nargs="+")

    p_show = sub.add_parser("show", help="Show commit metadata and diff")
    p_show.add_argument("rev", nargs="?", default="HEAD")

    p_diff = sub.add_parser("diff", help="Show working tree, staged, or revision diff")
    p_diff.add_argument("revs", nargs="*")
    p_diff.add_argument("--staged", action="store_true")
    p_diff.add_argument("--stat", action="store_true")
    p_diff.add_argument("-U", "--unified", type=int, default=3)
    p_diff.add_argument("--no-renames", action="store_true")

    p_switch = sub.add_parser("switch", help="Switch branches")
    p_switch.add_argument("-c", "--create", action="store_true")
    p_switch.add_argument("target")

    p_merge = sub.add_parser("merge", help="Merge a branch into HEAD")
    p_merge.add_argument("branch", nargs="?")
    p_merge.add_argument("--abort", action="store_true", help="Abort in-progress merge")

    p_tag = sub.add_parser("tag", help="List, create, or delete tags")
    p_tag.add_argument("name", nargs="?")
    p_tag.add_argument("target", nargs="?", default="HEAD")
    p_tag.add_argument("-a", "--annotated", action="store_true")
    p_tag.add_argument("-m", "--message", default=None)
    p_tag.add_argument("-d", "--delete", action="store_true")

    p_reflog = sub.add_parser("reflog", help="Show reference log")
    p_reflog.add_argument("ref", nargs="?", default="HEAD")
    p_reflog.add_argument("-n", "--limit", type=int, default=30)

    p_stash = sub.add_parser("stash", help="Stash working directory changes")
    p_stash.add_argument(
        "action",
        nargs="?",
        default="push",
        choices=["push", "list", "pop", "apply", "drop"],
    )
    p_stash.add_argument("index", nargs="?", type=int, default=0)
    p_stash.add_argument("-m", "--message", default=None)

    p_cp = sub.add_parser("cherry-pick", help="Apply a commit onto HEAD")
    p_cp.add_argument("rev")

    p_rebase = sub.add_parser("rebase", help="Reapply commits on top of another base")
    p_rebase.add_argument("upstream", nargs="?")
    p_rebase.add_argument("--continue", dest="cont", action="store_true")
    p_rebase.add_argument("--abort", action="store_true")

    p_blame = sub.add_parser("blame", help="Show what revision and author last modified each line")
    p_blame.add_argument("file")
    p_blame.add_argument("--rev", default="HEAD")

    p_bisect = sub.add_parser("bisect", help="Use binary search to find a regression commit")
    p_bisect.add_argument("action", choices=["start", "good", "bad", "reset"])
    p_bisect.add_argument("revs", nargs="*")

    p_gc = sub.add_parser("gc", help="Prune unreachable objects and pack reachable ones")
    p_gc.add_argument("--no-prune", action="store_true")

    sub.add_parser("fsck", help="Verify object database integrity")

    p_bench = sub.add_parser("benchmark", help="Benchmark commit, gc, and fsck performance")
    p_bench.add_argument("-n", "--commits", type=int, default=20)

    p_remote = sub.add_parser("remote", help="Manage remote repositories")
    p_remote.add_argument("action", nargs="?", default="list")
    p_remote.add_argument("name", nargs="?")
    p_remote.add_argument("url", nargs="?")
    p_remote.add_argument("-v", "--verbose", action="store_true")
    p_remote.add_argument("--token", default=None)

    p_ls_rem = sub.add_parser("ls-remote", help="List references in a remote repository")
    p_ls_rem.add_argument("remote", nargs="?", default="origin")
    p_ls_rem.add_argument("--token", default=None)

    p_clone = sub.add_parser("clone", help="Clone a remote repository")
    p_clone.add_argument("url")
    p_clone.add_argument("dest", nargs="?")
    p_clone.add_argument("--token", default=None)

    p_fetch = sub.add_parser("fetch", help="Download objects and refs from a remote")
    p_fetch.add_argument("remote", nargs="?", default="origin")

    p_pull = sub.add_parser("pull", help="Fetch from and merge a remote branch")
    p_pull.add_argument("remote", nargs="?", default="origin")
    p_pull.add_argument("branch", nargs="?")

    p_push = sub.add_parser("push", help="Update remote refs along with associated objects")
    p_push.add_argument("remote", nargs="?", default="origin")
    p_push.add_argument("branch", nargs="?")
    p_push.add_argument("-f", "--force", action="store_true")
    p_push.add_argument("-u", "--set-upstream", action="store_true")

    sub.add_parser("status", help="Show working tree status")

    p_log = sub.add_parser("log", help="Show commit history")
    p_log.add_argument("rev", nargs="?", default="HEAD")
    p_log.add_argument("-n", "--limit", type=int, default=20)
    p_log.add_argument("--graph", action="store_true", help="Show ASCII commit graph")
    p_log.add_argument("--oneline", action="store_true")

    p_branch = sub.add_parser("branch", help="List or create branches")
    p_branch.add_argument("name", nargs="?")

    p_checkout = sub.add_parser("checkout", help="Switch branches or revisions")
    p_checkout.add_argument("-b", "--create", action="store_true")
    p_checkout.add_argument("target")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    try:
        if args.command == "init":
            repo = Repository.init(args.path)
            print(f"Initialized empty Mini Git repository in {repo.git_dir}")
            return 0

        if args.command == "clone":
            dest = args.dest or args.url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".minigit") or "repo"
            repo = Repository.clone(args.url, dest, token=args.token)
            print(f"Cloned into '{repo.worktree}'")
            return 0

        repo = Repository.find()

        if args.command == "hash-object":
            oid = repo.hash_file(repo.worktree / args.file, write=args.write)
            print(oid)

        elif args.command == "cat-file":
            obj_type, data = repo.cat_file(args.oid)
            if args.type:
                print(obj_type)
            else:
                sys.stdout.buffer.write(data)

        elif args.command == "add":
            staged = repo.add(args.paths)
            for p in staged:
                print(f"staged: {p}")

        elif args.command == "commit":
            oid = repo.commit(args.message, author=args.author)
            print(f"[{oid[:7]}] {args.message}")

        elif args.command == "status":
            st = repo.status()
            if st.branch:
                print(f"On branch {st.branch}")
            else:
                head_oid = resolve_head(repo.git_dir)
                print(f"HEAD detached at {head_oid[:7] if head_oid else 'unborn'}")
            if st.staged:
                print("\nChanges to be committed:")
                for p in st.staged:
                    print(f"  staged:    {p}")
            if st.modified:
                print("\nChanges not staged for commit:")
                for p in st.modified:
                    print(f"  modified:  {p}")
            if st.untracked:
                print("\nUntracked files:")
                for p in st.untracked:
                    print(f"  untracked: {p}")
            if not (st.staged or st.modified or st.untracked):
                print("nothing to commit, working tree clean")

        elif args.command == "log":
            if args.graph:
                lines = repo.log_graph(args.rev, limit=args.limit)
                if not lines:
                    print("No commits yet.")
                for line in lines:
                    print(line)
            else:
                commits = repo.log(args.rev, limit=args.limit)
                if not commits:
                    print("No commits yet.")
                for c in commits:
                    if args.oneline:
                        print(f"{c.oid[:7]} {c.message}")
                    else:
                        dt = datetime.fromtimestamp(c.timestamp, tz=timezone.utc)
                        print(f"commit {c.oid}")
                        print(f"Author: {c.author}")
                        print(f"Date:   {dt.strftime('%Y-%m-%d %H:%M:%S UTC')}")
                        print(f"\n    {c.message}\n")

        elif args.command == "branch":
            if args.name:
                oid = repo.create_branch(args.name)
                print(f"Created branch {args.name} at {oid[:7]}")
            else:
                cur = repo.status().branch
                if not cur:
                    head_oid = resolve_head(repo.git_dir)
                    print(f"* (HEAD detached at {head_oid[:7] if head_oid else 'unborn'})")
                for name in repo.branches():
                    prefix = "* " if name == cur else "  "
                    print(f"{prefix}{name}")

        elif args.command == "checkout":
            oid = repo.checkout(args.target, create=args.create)
            cur = repo.status().branch
            if cur:
                print(f"Switched to branch '{cur}' ({oid[:7]})")
            else:
                print(f"Note: switching to '{args.target}'. You are in 'detached HEAD' state at {oid[:7]}.")

        elif args.command == "switch":
            oid = repo.checkout(args.target, create=args.create)
            cur = repo.status().branch
            if cur:
                print(f"Switched to branch '{cur}' ({oid[:7]})")
            else:
                print(f"Note: switching to '{args.target}'. You are in 'detached HEAD' state at {oid[:7]}.")

        elif args.command == "config":
            if args.key and args.value is not None:
                repo.set_config(args.key, args.value)
            elif args.key:
                print(repo.read_config().get(args.key, ""))
            else:
                for k, v in repo.read_config().items():
                    print(f"{k}={v}")

        elif args.command == "reset":
            for p in repo.reset(args.paths):
                print(f"unstaged: {p}")

        elif args.command == "rm":
            for p in repo.rm(args.paths):
                print(f"removed: {p}")

        elif args.command == "restore":
            for p in repo.restore(args.paths, source=args.source, staged=args.staged):
                print(f"restored: {p}")

        elif args.command == "show":
            c = repo.get_commit(args.rev)
            print(f"commit {c.oid}\nAuthor: {c.author}\n\n    {c.message}\n")
            for d in repo.commit_diff(c.oid):
                print(d.patch)

        elif args.command == "diff":
            detect = not args.no_renames
            if len(args.revs) == 2:
                diffs = repo.diff_revs(
                    args.revs[0], args.revs[1], detect_renames=detect, context=args.unified
                )
            elif len(args.revs) == 1:
                diffs = repo.diff_revs(
                    args.revs[0], "HEAD", detect_renames=detect, context=args.unified
                )
            else:
                diffs = repo.working_diff(
                    staged=args.staged, detect_renames=detect, context=args.unified
                )
            if args.stat:
                print(format_diff_stat(diffs), end="")
            else:
                for d in diffs:
                    print(d.patch)

        elif args.command == "merge":
            if args.abort:
                oid = repo.merge_abort()
                print(f"Merge aborted; HEAD is now at {oid[:7]}")
                return 0
            if not args.branch:
                raise ValueError("Specify a branch to merge or use --abort")
            res = repo.merge(args.branch)
            if res["status"] == "conflict":
                for p in res["conflicts"]:
                    print(f"CONFLICT (content): Merge conflict in {p}")
                return 1
            print(f"{res['status']}: {res['oid'][:7]}")

        elif args.command == "tag":
            if args.delete:
                if not args.name:
                    raise ValueError("Tag name required with -d/--delete")
                repo.delete_tag(args.name)
                print(f"Deleted tag '{args.name}'")
            elif args.name:
                oid = repo.create_tag(
                    args.name,
                    target=args.target,
                    message=args.message,
                    annotated=args.annotated,
                )
                print(f"Created tag '{args.name}' -> {oid[:7]}")
            else:
                for name in repo.tags():
                    print(name)

        elif args.command == "reflog":
            entries = repo.reflog(args.ref, limit=args.limit)
            for idx, entry in enumerate(entries):
                print(f"{entry.new_oid[:7]} {args.ref}@{{{idx}}}: {entry.message}")

        elif args.command == "stash":
            if args.action == "push":
                oid = repo.stash_push(message=args.message)
                print(f"Saved working directory and index state ({oid[:7]})")
            elif args.action == "list":
                for idx, entry in enumerate(repo.stash_list()):
                    print(f"stash@{{{idx}}}: {entry.message}")
            elif args.action == "apply":
                oid = repo.stash_apply(args.index)
                print(f"Applied stash@{{{args.index}}} ({oid[:7]})")
            elif args.action == "drop":
                oid = repo.stash_drop(args.index)
                print(f"Dropped stash@{{{args.index}}} ({oid[:7]})")
            elif args.action == "pop":
                oid = repo.stash_pop(args.index)
                print(f"Popped stash@{{{args.index}}} ({oid[:7]})")

        elif args.command == "cherry-pick":
            res = repo.cherry_pick(args.rev)
            if res["status"] == "conflict":
                for p in res["conflicts"]:
                    print(f"CONFLICT (content): cherry-pick conflict in {p}")
                return 1
            print(f"[{res['oid'][:7]}] cherry-picked {args.rev}")

        elif args.command == "rebase":
            if args.abort:
                oid = repo.rebase_abort()
                print(f"Rebase aborted; HEAD is back at {oid[:7]}")
                return 0
            if args.cont:
                res = repo.rebase_continue()
            else:
                if not args.upstream:
                    raise ValueError("Specify an upstream branch/commit or --continue/--abort")
                res = repo.rebase(args.upstream)
            if res["status"] == "conflict":
                for p in res["conflicts"]:
                    print(f"CONFLICT (content): rebase conflict in {p}")
                return 1
            print(f"{res['status']}: {res['oid'][:7]} ({len(res['replayed'])} commit(s) replayed)")

        elif args.command == "blame":
            for bl in repo.blame(args.file, rev=args.rev):
                print(f"{bl.oid[:7]} ({bl.author:<20} {bl.lineno:>3}) {bl.text}")

        elif args.command == "bisect":
            if args.action == "start":
                bad = args.revs[0] if len(args.revs) >= 1 else None
                good = args.revs[1] if len(args.revs) >= 2 else None
                res = repo.bisect_start(bad, good)
            elif args.action in ("good", "bad"):
                rev = args.revs[0] if args.revs else "HEAD"
                res = repo.bisect_mark(args.action, rev)
            else:
                oid = repo.bisect_reset()
                print(f"Bisect reset; HEAD is at {oid[:7] if oid else 'unborn'}")
                return 0

            if res["status"] == "found":
                c = repo.get_commit(res["oid"])
                print(f"{res['oid']} is the first bad commit: {c.message}")
            elif res["status"] == "step":
                print(f"Bisecting: {res['remaining']} revision(s) left to test -> {res['oid'][:7]}")
            else:
                print(f"Bisect {res['status']}")

        elif args.command == "gc":
            stats = repo.gc(prune=not args.no_prune, pack=True)
            print(
                f"gc complete: packed {stats['packed']} objects ({stats['deltas']} deltas), "
                f"pruned {stats['pruned']} unreachable, "
                f"{stats['before_bytes']}B -> {stats['after_bytes']}B"
            )

        elif args.command == "fsck":
            report = repo.fsck()
            for d in report["dangling"]:
                print(f"dangling object {d}")
            for err in report["errors"]:
                print(f"error: {err}", file=sys.stderr)
            print(f"fsck checked {report['checked']} object(s): {'OK' if report['ok'] else 'FAILED'}")
            return 0 if report["ok"] else 1

        elif args.command == "benchmark":
            res = repo.benchmark(commits=args.commits)
            print(
                f"Benchmark ({res['commits']} commits): "
                f"commit={res['commit_ms']}ms, log={res['log_ms']}ms, "
                f"gc={res['gc_ms']}ms, fsck={res['fsck_ms']}ms | "
                f"storage {res['before_bytes']}B -> {res['after_bytes']}B "
                f"(ratio {res['compression_ratio']}, {res['deltas']} deltas)"
            )

        elif args.command == "remote":
            if args.action in ("list", "-v") and args.name is None:
                for rname, rurl in repo.list_remotes().items():
                    print(f"{rname}\t{rurl}" if args.verbose or args.action == "-v" else rname)
            elif args.action == "add":
                if not args.name or not args.url:
                    raise ValueError("usage: minigit remote add <name> <url>")
                repo.add_remote(args.name, args.url, token=args.token)
                print(f"Added remote '{args.name}' -> {args.url}")
            elif args.action in ("remove", "rm"):
                if not args.name:
                    raise ValueError("usage: minigit remote remove <name>")
                repo.remove_remote(args.name)
                print(f"Removed remote '{args.name}'")
            elif args.action == "set-url":
                if not args.name or not args.url:
                    raise ValueError("usage: minigit remote set-url <name> <url>")
                repo.set_remote_url(args.name, args.url, token=args.token)
                print(f"Updated remote '{args.name}' -> {args.url}")
            else:
                raise ValueError(f"Unknown remote action: {args.action}")

        elif args.command == "ls-remote":
            for ref, oid in sorted(repo.ls_remote(args.remote, token=args.token).items()):
                print(f"{oid}\t{ref}")

        elif args.command == "fetch":
            res = repo.fetch(args.remote)
            print(f"Fetched {res['received']} object(s) from '{res['remote']}'")

        elif args.command == "pull":
            res = repo.pull(args.remote, branch=args.branch)
            if res["status"] == "conflict":
                for p in res["conflicts"]:
                    print(f"CONFLICT (content): Merge conflict in {p}")
                return 1
            print(f"Pull ({res['status']}): {res['oid'][:7]} ({res.get('received', 0)} object(s) fetched)")

        elif args.command == "push":
            res = repo.push(
                args.remote,
                branch=args.branch,
                force=args.force,
                set_upstream=args.set_upstream,
            )
            print(
                f"Pushed {res['branch']} -> {res['remote']}/{res['branch']} "
                f"({res['oid'][:7]}, {res['pushed_objects']} object(s))"
            )

    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
