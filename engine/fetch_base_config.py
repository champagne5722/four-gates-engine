#!/usr/bin/env python3
"""從目標分支讀出檢查標準，存成 JSON 給 verify_gates.py 比對。雲端流程使用，本機也可以跑。

用法：python3 engine/fetch_base_config.py --repo-root <repo> --base <目標分支的 commit> --config project-gate.json
          --out <file> [--caller-workflow <GITHUB_WORKFLOW_REF>] [--base-branch <name>] [--default-branch <name>]
          [--pr-dir 'changes/*'] [--merge-queue]

只讀 git 裡已提交的內容，不讀工作目錄，所以這張改動怎麼改檔都影響不到目標分支的版本。
每個檔案都記下狀態：missing（不存在）、unreadable（讀不到）、bad_format（不是 JSON）、ok；
內容對不對、要不要擋，都由 verify_gates.py 決定。

執行後印出這次實際要用的交件資料夾：目標分支已經啟用「每張改動用自己的資料夾」時，
不管這張改動把 --pr-dir 改成什麼，都照目標分支的寫法。
"""
import argparse
import json
import posixpath
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_gates import HISTORY_NOTES, RESERVED_FOLDERS, SHARED_FOLDER, SHEET_FILES, count_history  # noqa: E402

ENGINE_WORKFLOW = "four-gates-check"
WORKFLOWS = ".github/workflows/"
SETTING_LINE = r"""(?:^|[\s{,])["']?%s["']?\s*:\s*(?:"([^"]*)"|'([^']*)'|([^\s"',{}][^,{}]*))"""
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
        regular = tree[name][0].startswith("100")
        if posixpath.basename(name) in HISTORY_NOTES and regular:
            continue
        item = read_json(root, tree, name) if name.endswith(".json") or not regular else {"state": "bad_format"}
        if item["state"] == "ok" and count_history(item["data"])[1]:
            item = {"state": "bad_format"}
        if item["state"] != "ok":
            return {"state": item["state"], "path": name}
        errors += item["data"]["errors"]
    return {"state": "ok", "data": {"errors": errors}, "path": path}


def own_folder_top(pr_dir):
    """pr_dir 是 changes/* 時回傳 changes/；其他寫法代表固定位置，回傳 None。"""
    match = re.fullmatch(r"((?:[^/*]+/)+)\*/?", pr_dir or "")
    if not match or posixpath.normpath(match.group(1)) + "/" != match.group(1) or match.group(1).startswith("../"):
        return None
    return match.group(1)


def workflow_values(root, tree, key):
    """某個版本的流程檔裡，key 直接寫了哪些值。

    看那個版本裡每一份和四關有關的流程檔，不看這次是哪一份觸發的，所以改名、換一份來觸發都躲不掉。
    只用標準函式庫，所以只認直接寫出來的值；認不出來的寫法由 META-17 擋在合併之前。
    """
    texts = {name: git(root, "cat-file", "blob", blob).decode("utf-8", "replace") for name, (mode, blob) in tree.items()
             if name.startswith(WORKFLOWS) and name.endswith((".yml", ".yaml")) and mode.startswith("100")}
    related, size = {n for n, text in texts.items() if ENGINE_WORKFLOW in text}, -1
    while len(related) != size:  # 外層流程可以一層一層轉呼叫，設定可能寫在最外層
        size = len(related)
        related |= {n for n, text in texts.items() if any(r in text for r in related)}
    lines = [re.sub(r"(?:^|\s)#.*", "", line) for name in related for line in texts[name].splitlines()]
    return {next(g for g in m.groups() if g is not None).strip() for line in lines for m in re.finditer(SETTING_LINE % key, line)}


def own_folder_tops(root, tree):
    """某個版本的流程檔寫了哪些「每張改動用自己的資料夾」：{changes/}。"""
    return {top for top in map(own_folder_top, workflow_values(root, tree, "pr_dir")) if top}


def child(top, path):
    """path 在 top 底下的哪一個資料夾；直接放在 top 底下的檔案不算，回傳 None。"""
    parts = path[len(top):].split("/") if path.startswith(top) else []
    return parts[0] if len(parts) > 1 else None


def change_folders(tree, head_tree, top, kept, used):
    """列出每張改動自己的資料夾。

    只看 git 裡兩個版本的檔案清單，不看工作目錄，也不相信交件檔自己寫的內容。
    kept、used 是目標分支、任一版本的錯誤歷史位置：錯誤歷史的資料夾不是改動。
    """
    sheets = set(SHEET_FILES["minor"] + SHEET_FILES["major"])

    def folders(files):
        """直接放著交件檔的資料夾才算；更深一層的不算。"""
        return {child(top, n) for n in files if n.startswith(top) and n.count("/") == top.count("/") + 1
                and posixpath.basename(n) in sheets}

    def is_reserved(name, paths):
        return name.casefold() in {n.casefold() for n in set(RESERVED_FOLDERS) | {child(top, p) for p in paths} if n}

    changed = {n for n in set(tree) | set(head_tree) if tree.get(n) != head_tree.get(n)}
    touched = {child(top, n) or n[len(top):] for n in changed if n.startswith(top)}
    before = {n for n in folders(tree) if not is_reserved(n, [p for p in kept if p.endswith("/")])}
    # 把錯誤歷史指到別張的紀錄，合併後那份紀錄就不再是紀錄了，所以也算動到。
    touched |= {child(top, p) for p in used - kept}
    new = folders(head_tree) - folders(tree)
    added = sorted(n for n in new if not is_reserved(n, used))

    # 只差大小寫的分身：git 分得出來，在 macOS、Windows 上卻是同一個資料夾，會互相蓋掉。
    def spelling(files):
        return {"/".join(n.split("/")[:top.count("/") + 1]) for n in files}

    known = {}
    for name in sorted(spelling(tree)) + [top + n for n in RESERVED_FOLDERS] + sorted(spelling(head_tree)):
        known.setdefault(name.casefold(), name)
    clash = []
    for name in sorted(spelling(head_tree) - spelling(tree)):
        under = (name + "/").casefold().startswith(top.casefold())
        if under and (known[name.casefold()] != name or not (name + "/").startswith(top)):
            clash.append(name)
    return {
        "top": top.rstrip("/"),
        "added": added,
        "reserved": sorted(top + n for n in new if is_reserved(n, used) and n != SHARED_FOLDER),
        "clash": clash,
        "old_touched": sorted(top + n for n in before & touched),
        "old_removed": sorted(top + n for n in before if not any(h.startswith(top + n + "/") for h in head_tree)),
        "old": sorted(top + n for n in before),
        "links": sorted(n for n, (mode, _) in head_tree.items()
                        if not mode.startswith("100") and any(n.startswith(top + a + "/") for a in added)),
        # 只是刪掉舊的共用位置沒關係；內容還在 git 紀錄裡。
        "shared_touched": any(n in head_tree for n in changed if n.startswith(top + SHARED_FOLDER + "/")),
    }


def find_folders(root, tree, head_tree, asked, kept, used):
    """決定這次照哪一個規則找交件檔，回傳 (實際的 pr_dir, change_folders 的資料)；沒有啟用時資料是 None。"""
    target, now, mine = own_folder_tops(root, tree), own_folder_tops(root, head_tree), own_folder_top(asked)
    if not target and not mine:
        return asked, None
    # 目標分支已經啟用，就照目標分支；這張改掉的要等合併後才生效。
    top = mine if mine in target or not target else sorted(target)[0]
    data = change_folders(tree, head_tree, top, kept, used)
    for other in sorted(target - {top}):  # 同一個 repo 寫了好幾個位置時，每一個的舊紀錄都要保護
        more = change_folders(tree, head_tree, other, kept, used)
        for key in ("old_touched", "old_removed", "old"):
            data[key] += more[key]
    overridden, readable = bool(target and asked and mine not in target), mine is None or mine in now
    after = [t + "*" for t in sorted(now)] if now and now != target else [asked]
    old, edited = data.pop("old"), any(tree.get(n) != head_tree.get(n) for n in set(tree) | set(head_tree) if n.startswith(WORKFLOWS))
    data.update(overridden=overridden, readable=readable,
                rule_change=[[t + "*" for t in sorted(target)], after]
                if readable and edited and (overridden or now != target) else None,
                # 合併後目標分支不再寫著原本的位置，那裡的舊紀錄就沒有規則保護了。
                unprotected=sum(n.startswith(tuple(target - now)) for n in old))
    return top + "*", data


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
    """回傳要寫出的資料；其中 pr_dir 是這次實際要用的交件資料夾。"""
    try:
        base = git(root, "rev-parse", "--verify", "--quiet", base + "^{commit}").decode("ascii").strip()
        tree, head_tree = list_tree(root, base), list_tree(root, "HEAD")
        target = read_json(root, tree, config_path)
        # 使用中的設定在目標分支不存在，才可能是換了位置，這時再看預設位置，免得原本的標準跟著消失。
        # 使用中的設定存在時，預設位置那份就是沒在用的，完全不看。
        previous = read_json(root, tree, DEFAULT_CONFIG) if target["state"] == "missing" else {"state": "missing"}
        # 兩個版本設定的歷史檔都查，改路徑也不能把次數歸零。
        def history_paths(*items):
            return {c["error_history_path"] for c in (item.get("data") for item in items)
                    if isinstance(c, dict) and isinstance(c.get("error_history_path"), str)}

        kept, moved = history_paths(target, previous), []
        if own_folder_tops(root, tree):
            # config_path 也寫在流程檔裡，換一個檔就能讓過去的錯誤次數不見；原本那一份設定的歷史照算。
            written = {posixpath.normpath(v) for v in workflow_values(root, tree, "config_path")} or {DEFAULT_CONFIG}
            if posixpath.normpath(config_path) not in written:
                moved = sorted(p for p in written if p in tree)
                kept |= history_paths(*(read_json(root, tree, p) for p in moved))
        paths = kept | history_paths(read_json(root, head_tree, config_path))
        histories = [read_history(root, tree, path) for path in sorted(paths)]
        actual, folders = find_folders(root, tree, head_tree, pr_dir, *(
            {posixpath.normpath(p) + ("/" if p.endswith("/") else "") for p in group} for group in (kept, paths)))
        return {"status": "ok", "target": target, "previous": previous, "error_histories": histories,
                "pr_dir": actual, "change_folders": folders, "config_moved": moved,
                "gate_workflows": gate_workflows(root, base, caller),
                "links": sorted(links_in(tree) | links_in(head_tree))}
    except ReadError as error:
        return {"status": "error", "reason": str(error), "pr_dir": pr_dir}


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
        data = {"status": "merge_group", "pr_dir": data["pr_dir"], "change_folders": data.get("change_folders")}
    data.update(base_branch=args.base_branch, default_branch=args.default_branch)
    Path(args.out).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    print(data["pr_dir"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
