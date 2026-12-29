#!/usr/bin/env python3
"""從目標分支讀出檢查標準，存成 JSON 給 verify_gates.py 比對。雲端流程使用，本機也可以跑。

用法：python3 engine/fetch_base_config.py --repo-root <repo> --base <目標分支的 commit> --config project-gate.json
          --out <file> [--caller-workflow <GITHUB_WORKFLOW_REF>] [--base-branch <name>] [--default-branch <name>]
          [--pr-dir 'changes/*'] [--merge-queue]

只讀 git 裡已提交的內容，不讀工作目錄，所以這張改動怎麼改檔都影響不到目標分支的版本。
每個檔案都記下狀態：missing（不存在）、unreadable（讀不到）、bad_format（不是 JSON）、ok；
內容對不對、要不要擋，都由 verify_gates.py 決定。
"""
import argparse
import json
import posixpath
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_gates import HISTORY_NOTES, SHARED_FOLDER, SHEET_FILES, TEMPLATE_FOLDER, count_history  # noqa: E402

ENGINE_WORKFLOW = "four-gates-check"
DEFAULT_CONFIG = "project-gate.json"


class ReadError(Exception):
    pass


def git(root, *args, ok=(0,)):
    try:
        done = subprocess.run(["git", "-C", str(root)] + list(args), capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        raise ReadError("無法執行 git")
    if done.returncode not in ok:
        raise ReadError("git 讀取失敗")
    return done.stdout


def list_tree(root, commit):
    """回傳某個版本的所有檔案：{路徑: (模式, 內容代號)}。"""
    tree = {}
    for line in git(root, "ls-tree", "-r", "-z", commit).split(b"\0"):
        if line:
            info, name = line.split(b"\t", 1)
            mode, _, blob = info.decode("ascii").split()
            tree[name.decode("utf-8", "replace")] = (mode, blob)
    return tree


def links_in(tree):
    return {name for name, (mode, _) in tree.items() if mode == "120000"}


def read_json(root, tree, path):
    path = posixpath.normpath(path)
    mode, blob = tree.get(path, (None, None))
    if mode is None:
        # 上層是連結、或這個名稱其實是資料夾：東西在，只是不能這樣讀，不能說成不存在。
        there = any(path.startswith(link + "/") for link in links_in(tree)) or any(n.startswith(path + "/") for n in tree)
        return {"state": "unreadable" if there else "missing"}
    if not mode.startswith("100"):
        return {"state": "unreadable"}
    raw = git(root, "cat-file", "blob", blob)
    try:
        return {"state": "ok", "data": json.loads(raw.decode("utf-8"))}
    except (ValueError, RecursionError):
        return {"state": "bad_format"}


def read_history(root, tree, path):
    """讀錯誤歷史。路徑以 / 結尾時是資料夾，裡面一筆一檔，全部合起來算；壞掉時指出是哪一個檔。"""
    if not path.endswith("/"):
        return dict(read_json(root, tree, path), path=path)
    folder = posixpath.normpath(path) + "/"
    names = sorted(n for n in tree if n.startswith(folder))
    if not names:
        state = read_json(root, tree, path)["state"]
        return {"state": "missing" if state == "missing" else "unreadable", "path": path}
    errors = []
    for name in names:
        if posixpath.basename(name) in HISTORY_NOTES:
            continue
        item = read_json(root, tree, name) if name.endswith(".json") else {"state": "bad_format"}
        if item["state"] == "ok" and count_history(item["data"])[1]:
            item = {"state": "bad_format"}
        if item["state"] != "ok":
            return {"state": item["state"], "path": name}
        errors += item["data"]["errors"]
    return {"state": "ok", "data": {"errors": errors}, "path": path}


def change_folders(tree, head_tree, pr_dir):
    """pr_dir 是 changes/* 時，列出每張改動自己的資料夾；其他寫法回傳 None，照原本的固定位置。

    只看 git 裡兩個版本的檔案清單，不看工作目錄，也不相信交件檔自己寫的內容。
    """
    match = re.fullmatch(r"((?:[^/*]+/)+)\*/?", pr_dir or "")
    if not match or posixpath.normpath(match.group(1)) + "/" != match.group(1) or match.group(1).startswith("../"):
        return None
    top, sheets = match.group(1), set(SHEET_FILES["minor"] + SHEET_FILES["major"])

    def folders(files):
        """直接放著交件檔的資料夾才算；更深一層的不算。"""
        parts = [n[len(top):].split("/") for n in files if n.startswith(top)]
        return {p[0] for p in parts if len(p) == 2 and p[1] in sheets} - {TEMPLATE_FOLDER}

    changed = {n for n in set(tree) | set(head_tree) if tree.get(n) != head_tree.get(n)}
    touched = {n[len(top):].split("/")[0] for n in changed if n.startswith(top)}
    before, after = folders(tree) - {SHARED_FOLDER}, folders(head_tree) - {SHARED_FOLDER}
    added = sorted(after - before)
    return {
        "added": added,
        "old_touched": sorted(before & touched),
        "reused": [n for n in added if n.lower() in {o.lower() for o in before}],
        "links": sorted(n for n, (mode, _) in head_tree.items()
                        if not mode.startswith("100") and any(n.startswith(top + a + "/") for a in added)),
        # 只是刪掉舊的共用位置沒關係；內容還在 git 紀錄裡。
        "shared_touched": any(n in head_tree for n in changed if n.startswith(top + SHARED_FOLDER + "/")),
    }


def gate_workflows(root, base, caller):
    """列出決定「怎麼檢查」的流程檔：這次觸發檢查的那一份，加上兩個版本裡提到四關流程的檔案。"""
    found = set()
    match = re.match(r"[^/]+/[^/]+/(\.github/workflows/.+?)@refs/", caller or "")
    if match:
        found.add(match.group(1))
    for commit in (base, "HEAD"):
        # git grep 沒找到時結束碼是 1，不算錯。
        names = git(root, "grep", "-l", "-z", "-F", "-e", ENGINE_WORKFLOW, commit, "--", ".github/workflows", ok=(0, 1))
        found.update(n.decode("utf-8", "replace").split(":", 1)[1] for n in names.split(b"\0") if n)
    return sorted(found)


def collect(root, base, config_path, caller=None, pr_dir=""):
    try:
        base = git(root, "rev-parse", "--verify", "--quiet", base + "^{commit}").decode("ascii").strip()
        tree, head_tree = list_tree(root, base), list_tree(root, "HEAD")
        target = read_json(root, tree, config_path)
        # 使用中的設定在目標分支不存在，才可能是換了位置，這時再看預設位置，免得原本的標準跟著消失。
        # 使用中的設定存在時，預設位置那份就是沒在用的，完全不看。
        previous = read_json(root, tree, DEFAULT_CONFIG) if target["state"] == "missing" else {"state": "missing"}
        # 兩個版本設定的歷史檔都查，改路徑也不能把次數歸零。
        settings = [item.get("data") for item in (target, previous, read_json(root, head_tree, config_path))]
        paths = {c["error_history_path"] for c in settings
                 if isinstance(c, dict) and isinstance(c.get("error_history_path"), str)}
        histories = [read_history(root, tree, path) for path in sorted(paths)]
        return {"status": "ok", "target": target, "previous": previous, "error_histories": histories,
                "change_folders": change_folders(tree, head_tree, pr_dir),
                "gate_workflows": gate_workflows(root, base, caller),
                "links": sorted(links_in(tree) | links_in(head_tree))}
    except ReadError as error:
        return {"status": "error", "reason": str(error)}


def main(argv=None):
    parser = argparse.ArgumentParser(description="讀目標分支的檢查標準")
    parser.add_argument("--repo-root", required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--config", required=True, help="專案設定檔（相對於 repo）")
    parser.add_argument("--out", required=True)
    parser.add_argument("--caller-workflow", default="")
    parser.add_argument("--base-branch", default="")
    parser.add_argument("--default-branch", default="")
    parser.add_argument("--pr-dir", default="", help="交件資料夾；寫成 changes/* 代表每張改動用自己的資料夾")
    parser.add_argument("--merge-queue", action="store_true", help="在合併佇列執行：只找資料夾，不比對標準")
    args = parser.parse_args(argv)
    data = collect(args.repo_root, args.base, args.config, args.caller_workflow, args.pr_dir)
    if args.merge_queue:
        data = {"status": "merge_group", "change_folders": data.get("change_folders")}
    data.update(base_branch=args.base_branch, default_branch=args.default_branch)
    Path(args.out).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
