#!/usr/bin/env python3
"""公開前外洩掃描：機密、個資、本機路徑、綁死的框架名稱。

用法：python3 engine/scan_leaks.py --root . [--check-git-log] [--denylist-file <repo 外的檔案>]
結束碼：0 = 乾淨，1 = 有發現。

樣式刻意用字串拼接組成，讓本檔不會掃到自己的定義，因此不需要把任何檔案列為例外。
"""
import argparse
import re
import subprocess
import sys
from pathlib import Path

# 公開之後才發現、已決定不改寫歷史的舊合併紀錄。只略過這一筆的「作者」欄位；提交者、訊息與檔案照樣要查。
# 只認完整的 40 碼，任何新的 commit 都不可能同號。不做成參數或設定檔，免得變成大家都能用的後門。
LEGACY_AUTHOR_EMAIL_SHAS = frozenset({"548bb4046cde85aaa534a564ca29d9e5a1fcd7e3"})

SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv"}
SAFE_EMAIL = re.compile(r"@(?:[\w-]+\.)*example\.(?:com|net|org)$|^git@github\.com$", re.IGNORECASE)

RULES = [
    ("EMAIL", "電子郵件", re.compile(r"[\w.+-]+" + "@" + r"[\w.-]+\.(?:com|net|org|tw|io|dev|ai|co|edu|gov)\b", re.IGNORECASE)),
    ("LOCAL_PATH", "本機使用者路徑", re.compile(
        "/" + "Users/" + "|" + "/" + "home/" + "|" + r"[A-Z]:\\+" + r"Users\\", re.IGNORECASE)),
    ("TOKEN", "金鑰或權杖", re.compile(
        r"(?<![A-Za-z0-9])(?:" + "gh" + r"[pousr]_|" + "github" + r"_pat_|"
        + "s" + r"k-[A-Za-z0-9_-]{8,}|" + "AI" + r"za[0-9A-Za-z_-]{35}|" + "AK" + r"IA[0-9A-Z]{8,})")),
    ("PRIVATE_KEY", "私密金鑰", re.compile("-----BEGIN " + r"[A-Z ]*PRIVATE KEY-----")),
    ("FRAMEWORK_LOCK", "綁死的框架或技能名稱", re.compile(
        r"(?<![a-z])(?:" + "ma" + r"tt(?!er|e(?![a-z])|ress)|" + "ps" + "tack)", re.IGNORECASE)),
]


def mask(text):
    return text[:4] + "***" if len(text) > 4 else "***"


def load_denylist(path):
    words = [w.strip() for w in Path(path).read_text(encoding="utf-8").splitlines()]
    words = [re.escape(w) for w in words if w and not w.startswith("#")]
    return re.compile("|".join(words), re.IGNORECASE) if words else None


def scan(root, denylist=None):
    root = Path(root)
    rules = list(RULES)
    if denylist is not None:
        rules.append(("DENYLIST", "自訂禁用詞", denylist))
    findings = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if SKIP_DIRS.intersection(relative.parts) or not path.is_file():
            continue
        text = path.read_bytes().decode("utf-8", errors="replace")
        # 第 0 行是檔名本身，檔名也可能外洩。
        for number, line in enumerate([relative.as_posix()] + text.splitlines()):
            for rule_id, label, pattern in rules:
                for match in pattern.finditer(line):
                    if rule_id == "EMAIL" and SAFE_EMAIL.search(match.group(0)):
                        continue
                    findings.append({"rule_id": rule_id, "label": label, "file": relative.as_posix(),
                                     "line": number, "excerpt": mask(match.group(0))})
    return findings


def is_noreply(email):
    local, _, domain = email.lower().partition("@")
    return local in ("noreply", "no-reply") or domain == "users.noreply.github.com"


def scan_git_log(root):
    """檢查目前版本可追溯到的每個 commit：作者、提交者與訊息內文都不能有個人信箱。"""
    def personal(email):
        return not is_noreply(email) and not SAFE_EMAIL.search(email)

    log = subprocess.run(["git", "-C", str(root), "log", "--format=%H%x1f%ae%x1f%ce%x1f%B%x1e"],
                         check=True, capture_output=True).stdout.decode("utf-8", errors="replace")
    email_pattern = RULES[0][2]
    findings = []
    for record in log.split("\x1e"):
        if not record.strip():
            continue
        commit, author, committer, body = record.strip().split("\x1f", 3)
        emails = {committer} | set(email_pattern.findall(body))
        if commit in LEGACY_AUTHOR_EMAIL_SHAS and personal(author):
            print("提醒：已依固定清單略過舊合併紀錄 %s 的作者信箱；這一筆的其他欄位與其他 commit 照樣檢查" % commit)
        else:
            emails.add(author)
        for email in sorted(emails):
            if personal(email):
                findings.append({"rule_id": "GIT_EMAIL", "label": "commit 紀錄含個人信箱",
                                 "file": "commit " + commit[:10], "line": 0, "excerpt": mask(email)})
    return findings


def main(argv=None):
    parser = argparse.ArgumentParser(description="公開前外洩掃描")
    parser.add_argument("--root", default=".")
    parser.add_argument("--denylist-file", help="每行一個禁用詞（公司名、人名等）。請放在 repo 外，避免清單本身外洩")
    parser.add_argument("--check-git-log", action="store_true", help="一併檢查 commit 紀錄裡的信箱")
    args = parser.parse_args(argv)
    findings = scan(args.root, load_denylist(args.denylist_file) if args.denylist_file else None)
    if args.check_git_log:
        findings += scan_git_log(args.root)
    for item in findings:
        print("[{rule_id}] {file}:{line} {label}：{excerpt}".format(**item))
    print("外洩掃描：%s" % ("發現 %d 處，不可公開" % len(findings) if findings else "乾淨"))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
