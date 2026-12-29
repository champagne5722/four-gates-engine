#!/usr/bin/env python3
"""讀交接議題的頂樓主文，存成 JSON 給 verify_gates.py 檢查。只在雲端流程使用。

用法：GH_TOKEN=... python3 engine/fetch_handoff_issue.py --meta <change-meta.json> --repo <owner/repo> --out <file>
          [--base-config-json <file>]

--meta 寫成 changes/*/change-meta.json 時，用 --base-config-json 找出這張改動自己的資料夾。
只有大改動、而且 handoff_issue 格式正確時才會寫出檔案；其他情況由 verify_gates.py 自己擋下。
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_gates import only_folder, parse_handoff_issue  # noqa: E402


def fetch(repo, parsed):
    owner_repo, number = parsed
    if owner_repo is not None and owner_repo.lower() != repo.lower():
        return {"status": "wrong_repo"}
    try:
        done = subprocess.run(["gh", "api", "repos/%s/issues/%d" % (repo, number)], capture_output=True, timeout=30)
        if done.returncode != 0:
            message = done.stderr.decode("utf-8", errors="replace")
            gone = "HTTP 404" in message or "HTTP 410" in message
            return {"status": "not_found" if gone else "error"}
        data = json.loads(done.stdout.decode("utf-8"))
        # 議題搬到別的 repo 時，GitHub 會自動轉址，要看實際回來的是哪一個。
        if not data["repository_url"].lower().endswith("/repos/" + repo.lower()):
            return {"status": "wrong_repo"}
        return {"status": "ok", "number": data.get("number"), "state": data.get("state"),
                "is_pull_request": "pull_request" in data, "body": data.get("body") or ""}
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError, AttributeError):
        return {"status": "error"}


def main(argv=None):
    parser = argparse.ArgumentParser(description="讀交接議題")
    parser.add_argument("--meta", required=True)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--base-config-json", help="fetch_base_config.py 的結果")
    args = parser.parse_args(argv)
    path = Path(args.meta)
    try:
        if path.parent.name == "*":
            # 和 verify_gates.py 用同一個函式找，兩邊不會看不同的資料夾；找不到就由它擋下。
            name = only_folder(json.loads(Path(args.base_config_json or "").read_text(encoding="utf-8")))
            if name is None:
                return 0
            path = path.parent.parent / name / path.name
        meta = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return 0
    if not isinstance(meta, dict) or meta.get("mode") != "major":
        return 0
    parsed = parse_handoff_issue(meta.get("handoff_issue"))
    if parsed is not None:
        Path(args.out).write_text(json.dumps(fetch(args.repo, parsed), ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
