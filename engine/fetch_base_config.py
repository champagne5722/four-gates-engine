#!/usr/bin/env python3
"""從目標分支讀出檢查標準，存成 JSON 給 verify_gates.py 比對。雲端流程使用，本機也可以跑。

用法：python3 engine/fetch_base_config.py --repo-root <repo> --base <目標分支的 commit> --config project-gate.json
          --out <file> [--caller-workflow <GITHUB_WORKFLOW_REF>] [--base-branch <name>] [--default-branch <name>]

只讀 git 裡已提交的內容，不讀工作目錄，所以這張改動怎麼改檔都影響不到目標分支的版本。
讀不到時會寫明原因，由 verify_gates.py 擋下；不會當成沒有設定。
"""
import argparse
import json
import posixpath
import re
import subprocess
import sys
from pathlib import Path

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


def read_json(root, commit, path):
    """回傳某個版本的 JSON 內容；檔案不存在回傳 None，其他讀不到的情況丟出 ReadError。"""
    listed = git(root, "ls-tree", "-z", commit, "--", posixpath.normpath(path)).split(b"\0")[0]
    if not listed:
        return None
    mode, kind, blob = listed.split(b"\t", 1)[0].decode("ascii").split()
    # 連結檔的內容只是另一個檔名；跟著走會讓「真正的設定在哪裡」變得含糊，直接擋下。
    if kind != "blob" or not mode.startswith("100"):
        raise ReadError("不是一般檔案")
    try:
        return json.loads(git(root, "cat-file", "blob", blob).decode("utf-8"))
    except (ValueError, RecursionError):
        raise ReadError("不是有效的 JSON")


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


def error_histories(root, base, configs):
    """讀目標分支的錯誤歷史。兩個版本設定的路徑都查，改路徑也不能把次數歸零。"""
    paths = {posixpath.normpath(c["error_history_path"]) for c in configs
             if isinstance(c, dict) and isinstance(c.get("error_history_path"), str) and c["error_history_path"].strip()}
    result = []
    for path in sorted(paths):
        try:
            data = read_json(root, base, path)
        except ReadError:
            result.append({"path": path, "readable": False})
        else:
            if data is not None:
                result.append({"path": path, "readable": True, "data": data})
    return result


def collect(root, base, config_path, caller=None):
    try:
        base = git(root, "rev-parse", "--verify", "--quiet", base + "^{commit}").decode("ascii").strip()
    except ReadError:
        return {"status": "error", "reason": "找不到目標分支的版本"}
    try:
        config = read_json(root, base, config_path)
        workflows = gate_workflows(root, base, caller)
    except ReadError as error:
        return {"status": "error", "reason": str(error)}

    def optional(commit, path):
        try:
            return read_json(root, commit, path)
        except ReadError:
            return None

    # 設定檔換位置時，新位置在目標分支一定不存在；再看一次預設位置，免得原本的清單跟著消失。
    previous = optional(base, DEFAULT_CONFIG) if config is None else None
    histories = error_histories(root, base, (config, previous, optional("HEAD", config_path)))
    data = {"status": "missing" if config is None else "ok", "gate_workflows": workflows, "error_histories": histories}
    if config is not None:
        data["config"] = config
    if previous is not None:
        data["previous_config"] = previous
    return data


def main(argv=None):
    parser = argparse.ArgumentParser(description="讀目標分支的檢查標準")
    parser.add_argument("--repo-root", required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--config", required=True, help="專案設定檔（相對於 repo）")
    parser.add_argument("--out", required=True)
    parser.add_argument("--caller-workflow", default="")
    parser.add_argument("--base-branch", default="")
    parser.add_argument("--default-branch", default="")
    args = parser.parse_args(argv)
    data = collect(args.repo_root, args.base, args.config, args.caller_workflow)
    data.update(base_branch=args.base_branch, default_branch=args.default_branch)
    Path(args.out).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
