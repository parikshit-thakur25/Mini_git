"""Command-line interface for Mini Git (`python -m minigit <command>`)."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone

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

    p_diff = sub.add_parser("diff", help="Show working tree or staged diff")
    p_diff.add_argument("--staged", action="store_true")

    p_switch = sub.add_parser("switch", help="Switch branches")
    p_switch.add_argument("-c", "--create", action="store_true")
    p_switch.add_argument("target")

    p_merge = sub.add_parser("merge", help="Merge a branch into HEAD")
    p_merge.add_argument("branch")

    sub.add_parser("status", help="Show working tree status")

    p_log = sub.add_parser("log", help="Show commit history")
    p_log.add_argument("rev", nargs="?", default="HEAD")
    p_log.add_argument("-n", "--limit", type=int, default=20)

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
            print(f"On branch {st.branch or '(detached HEAD)'}")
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
            commits = repo.log(args.rev, limit=args.limit)
            if not commits:
                print("No commits yet.")
            for c in commits:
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
                for name in repo.branches():
                    prefix = "* " if name == cur else "  "
                    print(f"{prefix}{name}")

        elif args.command == "checkout":
            oid = repo.checkout(args.target, create=args.create)
            print(f"Switched to {args.target} ({oid[:7]})")

        elif args.command == "switch":
            oid = repo.checkout(args.target, create=args.create)
            print(f"Switched to {args.target} ({oid[:7]})")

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
            for d in repo.working_diff(staged=args.staged):
                print(d.patch)

        elif args.command == "merge":
            res = repo.merge(args.branch)
            if res["status"] == "conflict":
                for p in res["conflicts"]:
                    print(f"CONFLICT (content): Merge conflict in {p}")
                return 1
            print(f"{res['status']}: {res['oid'][:7]}")

    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
