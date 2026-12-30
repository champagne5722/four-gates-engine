#!/usr/bin/env python3
"""四道硬關卡驗證器：只用 Python 標準函式庫，結果只取決於輸入檔案。

用法：
  python3 engine/verify_gates.py --repo-root <repo> --pr-dir <artifact_dir>
      [--config project-gate.json] [--mode auto|minor|major]
      [--changed-files <file>] [--json-out <file>] [--md-out <file>]
      [--handoff-issue-json <file>] [--head-branch <name>] [--pr-number <num>]
      [--base-config-json <file>]

本檔不連網；議題內容與目標分支的檢查標準由雲端流程先讀好，用
--handoff-issue-json、--base-config-json 傳進來。

結束碼：0 = 通過，1 = 未通過。
"""
import argparse
import datetime
import hashlib
import json
import os
import posixpath
import re
import sys
import time
import unicodedata
from pathlib import Path

GATE_NAMES = {
    "META": "改動分級",
    "MINOR": "小改動短卡",
    "GATE1": "第 1 關 目標與未知",
    "GATE2": "第 2 關 規格與知識",
    "GATE3": "第 3 關 實證與盲審",
    "GATE4": "第 4 關 錯誤左移",
}

GATE_FILES = {
    "GATE1": "gate1-goal-unknowns.json",
    "GATE2": "gate2-spec-knowledge.json",
    "GATE3": "gate3-verification-review.json",
    "GATE4": "gate4-error-shift-left.json",
}

META_FILE, CARD_FILE = "change-meta.json", "short-card.json"
SHEET_FILES = {"minor": [META_FILE, CARD_FILE], "major": [META_FILE] + list(GATE_FILES.values())}

# 每張改動用自己的資料夾時（--pr-dir changes/*），這些名字不是改動；設定裡的錯誤歷史位置也一樣。
SHARED_FOLDER = "current"
RESERVED_FOLDERS = ("templates", SHARED_FOLDER, "error-history")
FOLDER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
PLACEHOLDER = "這張的代號"
# 錯誤歷史用資料夾時，裡面可以放的說明檔；其他不是 .json 的檔一律擋下，避免副檔名打錯就漏算。
HISTORY_NOTES = ("README.md", ".gitkeep")

# 給沒看過這套流程的人：每個檔要寫什麼。
FILE_HELP = {
    CARD_FILE: "改了什麼、怎麼確認沒問題",
    GATE_FILES["GATE1"]: "要解決什麼問題、做到什麼數字算成功、最怕發生什麼",
    GATE_FILES["GATE2"]: "打算怎麼做、會影響哪裡、依據哪些知識檔",
    GATE_FILES["GATE3"]: "實際驗證的證據，和另一家 AI 模型的審查結果",
    GATE_FILES["GATE4"]: "過程中犯了什麼錯、怎麼防止再犯；沒有就寫沒有",
}

# 報告裡第一次出現時，後面自動接一句說明。
GLOSSARY = {
    "交件檔": "每張改動都要自己填一份的檢查表",
    "接力卡": "寫在 GitHub 議題最上面那一則的進度表，讓下一個人看完就能接手",
}

MODEL_LIMIT_NOTE = (
    "已知限制：自動檢查只能核對檔案裡「宣告」的模型名稱，"
    "無法證明實際上是哪個模型執行審查。"
)

GREEN_NOTE = (
    "綠燈代表欄位齊全、格式與分級正確；不代表審查與核准是真的。"
    "審查有沒有真的做、核准是不是本人給的，由人負責確認。"
)

VAGUE_PHRASES = ("優化體驗", "提升效率", "改善流程", "變更好", "提升品質")

# 數字後面接單位，或比較用語後面接數字，才算可量測。
_UNITS = (
    r"%|％|‰|毫秒|秒|分鐘|分|小時|天|日|週|周|個月|年|次|筆|件|人|位|元|題|個|倍|張|步|頁|欄|組|點|例|"
    r"ms\b|s\b|secs?\b|seconds?\b|mins?\b|minutes?\b|hours?\b|hrs?\b|days?\b|weeks?\b|months?\b|"
    r"times?\b|orders?\b|users?\b|errors?\b|cases?\b|points?\b|x\b"
)
MEASURABLE = re.compile(
    r"\d(?:[\d,.]*)\s*(?:" + _UNITS + r")"
    r"|(?:<=|>=|<|>|=|≤|≥|低於|高於|不超過|不低於|至少|至多|最多|小於|大於|達到|降到|降至|升到|升至)\s*\d",
    re.IGNORECASE,
)

# 日期、年份與序數不是目標值；先拿掉，避免「2026年優化體驗」被當成有數字。
CALENDAR = re.compile(
    r"(?<!\d)(?:19|20)\d{2}\s*[年/.\-]\s*\d{1,2}(?:\s*[月/.\-](?:\s*\d{1,2}\s*[日號]?)?)?(?!\d)"
    r"|(?<!\d)(?:19|20)\d{2}\s*年度?"
    r"|(?<!\d)(?:19|20)\d{2}(?![\d,.]|\s*(?:" + _UNITS + r"))"
    r"|民國\s*\d+\s*年度?"
    r"|(?<!\d)\d{1,2}\s*月(?:\s*\d{1,2}\s*[日號])?"
    r"|第\s*\d+\s*(?:" + _UNITS + r"|季|版)",
    re.IGNORECASE,
)

# 不需要外部標竿時，理由要正面說明它不是新模組、新流程或重大決策。
SKIP_REASON = re.compile(
    r"(?:不是|並非|不屬於|未新增|沒有新增)[^。；;]{0,20}(?:新模組|新流程|模組|流程|重大決策)"
    r"|not\s+a\s+(?:new\s+(?:module|workflow)|major\s+decision)", re.IGNORECASE)

CHECK_SUFFIXES = {".py", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".sh", ".yml", ".yaml"}
CHECK_FOLDERS = ("tests/", "engine/", ".github/workflows/")
DOC_SUFFIXES = {".md", ".markdown", ".txt", ".rst", ".adoc", ".pdf", ".doc", ".docx", ".html", ".htm"}

UNRESOLVED_MARKERS = (
    ("尚未查證", re.compile("尚未查證")),
    ("待確認", re.compile("待確認")),
    ("UNVERIFIED", re.compile(r"(?<![A-Z])UNVERIFIED(?![A-Z])", re.IGNORECASE)),
    ("TBD", re.compile(r"(?<![A-Z])TBD(?![A-Z])", re.IGNORECASE)),
)
MARKER_EXEMPT_KEYS = {"rule_description", "notes_about_policy"}

MODEL_FAMILIES = {
    "claude": ("claude", "anthropic", "opus", "sonnet", "haiku"),
    "gemini": ("gemini", "google"),
    "openai": ("gpt", "openai", "chatgpt", "codex", "o1", "o3", "o4"),
    "grok": ("grok", "xai"),
    "deepseek": ("deepseek",),
    "qwen": ("qwen",),
    "llama": ("llama",),
    "mistral": ("mistral", "mixtral"),
    "kimi": ("kimi", "moonshot"),
}

CEO_RISK_FLAGS = (
    ("new_flow_usability", "touched"),
    ("business_value", "touched"),
    ("business_viability_irreversible", "touched"),
    ("technical_feasibility", "hurts_core_or_irreversible_schema"),
)
RISK_LABELS = {
    "technical_feasibility": "技術可行性（會傷到核心或不可逆的資料結構）",
    "new_flow_usability": "新流程好不好用",
    "business_value": "商業價值",
    "business_viability_irreversible": "商業上不可逆",
}
PREMORTEM_ROLES = {
    "frontline_opponent": "第一線反對者",
    "extreme_edge_tester": "極端情境測試者",
    "system_reality_checker": "系統現況查核者",
    "business_guardrail_auditor": "商業護欄稽核者",
}


HANDOFF_FIELDS = (
    "目標與不可逆決定",
    "目前階段",
    "分支與 PR 位置",
    "已完成項目與證據",
    "未完成項目與下一步",
    "已踩過的坑與排除方案",
    "現在等誰",
)
HANDOFF_URL = re.compile(r"https://github\.com/([A-Za-z0-9-]+/[A-Za-z0-9._-]+)/issues/([1-9][0-9]*)")
HANDOFF_HEADING = re.compile(r"(#{2,3})\s*(?:\d+[.、)）]\s*)?(" + "|".join(HANDOFF_FIELDS) + r")\s*")
BARE_BULLET = re.compile(r"\s*(?:[-*+]|\d+[.、)）])\s*(?:\[[ xX]\])?\s*")


# ---------- 小工具 ----------

def is_text(value):
    """至少要有一個文字或數字；空白、隱形字元、純標點都不算有填。"""
    return isinstance(value, str) and any(c.isalnum() for c in value)


def is_measurable(text):
    plain = unicodedata.normalize("NFKC", text)
    return MEASURABLE.search(CALENDAR.sub(" ", plain)) is not None


def is_executable_check(root, relative):
    """檢查檔必須真的存在、有內容，而且是會執行的檔案，不是說明文件。"""
    target = resolve_inside(root, relative)
    if target is None or not target.is_file() or target.stat().st_size == 0:
        return False
    suffix = target.suffix.lower()
    if suffix in DOC_SUFFIXES:
        return False
    inside = target.relative_to(Path(root).resolve()).as_posix()
    return suffix in CHECK_SUFFIXES or inside.startswith(CHECK_FOLDERS)


def error_key(value):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(value))).strip().lower()


def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def as_dict(value):
    return value if isinstance(value, dict) else {}


def as_list(value):
    return value if isinstance(value, list) else []


def show(value, limit=60):
    """把使用者內容安全地放進 Markdown：去換行、去反引號、截短。"""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = re.sub(r"\s+", " ", text).replace("`", "'")
    if len(text) > limit:
        text = text[:limit] + "…"
    return "`" + (text or "（空白）") + "`"


def model_family(name):
    """把模型名稱歸到家族；認不出來或同時像兩家時回傳 None。"""
    if not is_text(name):
        return None
    tokens = [t for t in re.split(r"[^a-z0-9]+", name.lower()) if t]
    found = set()
    for family, aliases in MODEL_FAMILIES.items():
        for token in tokens:
            for alias in aliases:
                rest = token[len(alias):]
                if token.startswith(alias) and (rest == "" or rest[0].isdigit()):
                    found.add(family)
    return found.pop() if len(found) == 1 else None


def resolve_inside(root, relative):
    """回傳 repo 內的真實路徑；絕對路徑或跳出 repo 的路徑回傳 None。"""
    if not is_text(relative) or Path(relative).is_absolute():
        return None
    root = Path(root).resolve()
    target = (root / relative).resolve()
    if target != root and root not in target.parents:
        return None
    return target


def tidy(path):
    """整理清單裡的路徑寫法（./a、a//b），保留結尾的 /。"""
    return posixpath.normpath(path) + ("/" if path.endswith("/") else "")


def covers(listed, name):
    """name 就是列管的路徑、在它裡面，或是它的上層。

    git 列出上層名稱時，那一層一定不是一般資料夾，而是子模組或連結；它一動，裡面的列管路徑也跟著變。
    """
    return name == listed.rstrip("/") or listed.startswith(name + "/") or (listed.endswith("/") and name.startswith(listed))


def parse_changed_files(text):
    """解析 git 列出的改動檔案。

    只用換行字元分行：檔名可以含有其他會被當成換行的字元，拿來冒充另一個檔案。
    含有引號或控制字元的檔名，git 會加引號並轉義，要還原才對得到路徑。
    """
    escapes = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}

    def restore(line):
        if len(line) < 2 or not (line.startswith('"') and line.endswith('"')):
            return line
        raw = re.sub(rb'\\([0-7]{3}|[abtnvfr"\\])',
                     lambda m: bytes([int(m.group(1), 8) & 255 if len(m.group(1)) == 3 else escapes[m.group(1).decode()]]),
                     line[1:-1].encode("utf-8"))
        return raw.decode("utf-8", "replace")

    return list(dict.fromkeys(restore(line.rstrip("\r")) for line in text.split("\n") if line.strip()))


def sha256_of(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def find_markers(node, path=""):
    """遞迴找出未解決標記，回傳 [(欄位路徑, 標記)]。"""
    hits = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key not in MARKER_EXEMPT_KEYS:
                hits += find_markers(value, path + "." + key if path else key)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            hits += find_markers(value, "%s[%d]" % (path, index))
    elif isinstance(node, str):
        # 正規化並去空白，避免用全形字或中間加空格繞過。
        plain = re.sub(r"\s+", "", unicodedata.normalize("NFKC", node))
        spaced = unicodedata.normalize("NFKC", node)
        for name, pattern in UNRESOLVED_MARKERS:
            if pattern.search(spaced) or (not name.isascii() and pattern.search(plain)):
                hits.append((path, name))
    return hits


def path_name(path, root):
    """相對於 repo 的路徑；不在 repo 裡就只用檔名，避免把主機路徑寫進報告。"""
    name = Path(os.path.relpath(str(path), str(root))).as_posix()
    return Path(path).name if name.startswith("../") else name


class Report:
    def __init__(self, folder="", config_name="project-gate.json"):
        self.checks = []
        self.folder = folder
        self.config_name = config_name
        self.home = {gate: folder + name for gate, name in GATE_FILES.items()}
        self.home.update(META=folder + META_FILE, MINOR=folder + CARD_FILE)

    def check(self, gate, rule_id, ok, passed, failed, field="", fix="", where=None):
        """where 是 [(哪個檔, 哪一格)]；沒給就是這一關自己的交件檔。格子留空代表整個檔案。"""
        places = [] if ok else where or [(self.home[gate], field)]
        self.checks.append({
            "rule_id": rule_id,
            "gate": gate,
            "passed": bool(ok),
            "reason": passed if ok else failed,
            "field": field,
            "where": [{"file": name, "field": cell} for name, cell in places],
            "how_to_fix": "" if ok else fix,
        })
        return bool(ok)

    def text(self, gate, rule_id, parent, key, label, prefix=""):
        field = prefix + key
        return self.check(gate, rule_id, is_text(as_dict(parent).get(key)),
                          label + "已填寫", label + "沒有填", field,
                          "在 `%s` 寫一段具體文字" % field)

    def items(self, gate, rule_id, parent, key, label, minimum=1, maximum=None, prefix="", of=str):
        field = prefix + key
        value = as_dict(parent).get(key)
        count = len(value) if isinstance(value, list) else 0
        ok = isinstance(value, list) and count >= minimum and (maximum is None or count <= maximum)
        ok = ok and all(is_text(v) if of is str else isinstance(v, dict) and v for v in value)
        need = "至少 %d 項" % minimum if maximum is None else "%d 到 %d 項" % (minimum, maximum)
        return self.check(gate, rule_id, ok, "%s有 %d 項" % (label, count),
                          "%s需要%s，而且每項都要有實際內容（目前 %d 項）" % (label, need, count),
                          field, "把 `%s` 補成%s的清單" % (field, need))

    @property
    def passed(self):
        return bool(self.checks) and all(c["passed"] for c in self.checks)


def load_json(report, gate, rule_id, path, label, name=None):
    where = [(name or report.home[gate], "")]
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        report.check(gate, rule_id, False, "", "找不到檔案 `%s`（%s）" % (path.name, label),
                     path.name, "依範本新增 `%s`" % path.name, where)
        return None
    except OSError:
        report.check(gate, rule_id, False, "", "讀不到 `%s`（%s），它可能是資料夾" % (path.name, label),
                     path.name, "依範本改成一般檔案", where)
        return None
    except (ValueError, RecursionError) as error:
        report.check(gate, rule_id, False, "", "`%s` 格式不對，不是有效的 JSON：%s" % (path.name, error),
                     path.name, "修正 JSON 格式（常見原因：多或少逗號、引號沒關）", where)
        return None
    ok = report.check(gate, rule_id, isinstance(data, dict), "`%s` 可以讀取" % path.name,
                      "`%s` 格式不對，最外層必須是物件 { }" % path.name, path.name, "依範本修正最外層結構", where)
    return data if ok else None


def check_two_families(report, gate, rule_id, author, reviewer, field):
    fam_a, fam_r = model_family(author), model_family(reviewer)
    if fam_a is None or fam_r is None:
        message = "認不出模型家族：作者 %s、審查者 %s" % (show(author or ""), show(reviewer or ""))
    else:
        message = "作者與審查者是同一家模型（都是 %s），等於自己審自己" % fam_a
    report.check(gate, rule_id, fam_a and fam_r and fam_a != fam_r,
                 "作者（%s）與審查者（%s）是不同家的模型" % (fam_a, fam_r), message,
                 field, "換另一家模型審查，並填寫真正執行的模型名稱")


# ---------- 改動分級 ----------

def decide_mode(report, meta, override):
    declared = meta.get("mode") if meta else None
    if meta and not report.check("META", "META-02", declared in ("minor", "major"),
                                 "改動分級為 `%s`" % declared,
                                 "`mode` 只能是 minor 或 major（目前 %s）" % show(declared), "mode",
                                 "小改動填 minor，其他填 major"):
        return None
    if override == "auto":
        return declared
    report.check("META", "META-03", not (override == "minor" and declared == "major"),
                 "指定以 %s 模式檢查" % override,
                 "檔案宣告為 major，不能用參數降級成 minor", "mode", "移除 --mode minor")
    return "major" if "major" in (override, declared) else "minor"


def only_folder(base_data):
    """這張改動自己的資料夾名稱；要剛好只有一個，否則回傳 None。"""
    folders = as_dict(as_dict(base_data).get("change_folders"))
    added = folders.get("added")
    if not (isinstance(added, list) and len(added) == 1 and isinstance(added[0], str)):
        return None
    # 有連結或分身時，打開的檔可能不是這張的內容，所以連讀都不讀。
    if any(folders.get(key) for key in ("shared_touched", "links", "clash")):
        return None
    return added[0] if FOLDER_NAME.fullmatch(added[0]) else None


def quoted(folders):
    return "、".join("`%s/`" % show(n, 200).strip("`") for n in folders[:8]) + (" 等 %d 個" % len(folders) if len(folders) > 8 else "")


def restore_commands(base_data, folders, head_branch):
    """把整個資料夾還原成目標分支的樣子：刪掉的補回、改過的改回、多放的拿掉。"""
    safe = re.compile(r"[\w.][\w./-]*")
    branch = base_branch(base_data)
    where = " ".join(n + "/" for n in folders) if all(safe.fullmatch(n) for n in folders) else "上面列出的資料夾"
    commands = ["git fetch origin"]
    if is_text(head_branch) and safe.fullmatch(head_branch):
        commands.append("git checkout " + head_branch)
    return "、".join("`%s`" % c for c in commands + [
        "git restore --source=origin/%s --staged --worktree -- %s" % (branch, where), "git commit -m 還原舊紀錄", "git push"])


def reading_doubts(folders, key):
    """流程檔裡看不出設定的地方：(講給人看的一句話, 檔名清單)。"""
    items = [as_dict(i) for i in as_list(folders.get(key))]
    items = [i for i in items if is_text(i.get("file")) and is_text(i.get("why"))][:8]
    return "；".join("%s 的%s" % (show(i["file"], 200), i["why"]) for i in items), [i["file"] for i in items]


def guessed_note(folders, top):
    """目標分支的流程檔讀不懂，只能先當成已啟用時，要講清楚這是推測。"""
    text = reading_doubts(folders, "guessed")[0]
    return ("目標分支的流程檔看不出有沒有啟用「每張改動用自己的資料夾」：%s。這張又改了那一份，所以先當成已啟用，"
            "照 `%s/*` 檢查，免得舊紀錄失去保護；合併後就以改好的流程檔為準" % (text, top)) if text else ""


def check_folder(report, base_data, top, head_branch=None):
    """每張改動用自己的資料夾：找出是哪一個，並確認沒有動到別張的紀錄。回傳名稱，找不到回傳 None。"""
    folders = as_dict(base_data).get("change_folders")
    mine = "%s/%s/" % (top, PLACEHOLDER)
    naming = "資料夾名稱就是這張的代號，用英文、數字、`-`、`_`，例如 `%s/2026-01-31-fix-price/`" % top
    if not isinstance(folders, dict):
        if any(not c["passed"] for c in report.checks if c["rule_id"] == "META-12"):
            return None  # 讀不到目標分支，前面已經講了
        report.check("META", "META-14", False, "", "沒有這次改到哪些資料夾的資料，找不出這張的交件檔", "",
                     "本機執行請加上 `--base-config-json`，或直接寫出資料夾；雲端請確認 `pr_dir` 寫成 `changes/*`", [(mine, "")])
        return None
    added, old, removed, links, clash = (
        [n for n in as_list(folders.get(key)) if isinstance(n, str)]
        for key in ("added", "old_touched", "old_removed", "links", "clash"))
    queue = base_data.get("status") == "merge_group"
    name, where = only_folder(base_data), [("%s/%s/" % (top, n), "") for n in added]
    problem, fix = None, ""
    if len(added) > 1:
        problem = "這張放了 %d 個交件資料夾（%s），看不出要檢查哪一個" % (len(added), "、".join(show(n) for n in added[:8]))
        fix = "一張改動只留一個資料夾，其他的刪掉；如果是兩件事，就分成兩張改動"
    elif clash:
        where = [(n + "/", "") for n in clash]
        problem = "%s 和已經有的名稱或保留的名稱只差大小寫，在 Mac 和 Windows 上會變成同一個資料夾，互相蓋掉" % quoted(clash)
        fix = "換一個沒用過的名稱；如果是交件資料夾，每個檔的 `change_id` 也要一起改"
    elif folders.get("shared_touched"):
        where = [("%s/%s/" % (top, SHARED_FOLDER), "")]
        problem = "交件檔放在大家共用的舊位置 `%s/%s/`，這個專案已經改成每張改動用自己的資料夾" % (top, SHARED_FOLDER)
        fix = "把這張的交件檔搬到 `%s`，舊位置還原成原本的樣子或整個刪掉。%s" % (mine, naming)
    elif not added and queue:
        # 佇列只看得到最後一個 commit 和它的前一個；同一張的前幾個 commit 會被當成目標分支。
        where = [(mine, "")]
        problem = "合併佇列的最後一個 commit 裡，沒有新增交件資料夾"
        if old:
            problem += "（%s 在前一個 commit 就有了）" % quoted(old)
        problem += "。最可能的原因是佇列用 rebase，而這張有好幾個 commit；四關檢查不支援這種組合，不代表這張的內容有錯"
        fix = "請有權限的人把合併佇列的合併方式改成 Merge commit 或 Squash and merge，再重新排入佇列。這張的檔案不用改"
        old = []
    elif not added:
        where = [(mine, "")]
        problem = "找不到這張改動自己的交件資料夾"
        fix = "新增 `%s`。%s" % (mine, naming)
    elif links:
        where = [(n, "") for n in links]
        problem, fix = "資料夾裡有連結檔，實際內容放在別的地方，之後可能被改掉", "改成一般檔案，把內容直接放在這個資料夾裡"
    elif name is None:
        problem, fix = "資料夾名稱 %s 不能用" % show(added[0]), "換一個名稱。" + naming
    guessed = guessed_note(folders, top)
    if problem and guessed:
        problem = problem.replace("這個專案已經改成", "這次先當成已經改成")
        fix = "%s。\n%s" % (guessed, fix)
    elif problem and folders.get("overridden"):
        fix = "流程檔傳來的 `pr_dir` 和目標分支的規則不同；要改規則得等合併後才生效，這次仍照目標分支的 `%s/*`。\n%s" % (top, fix)
    report.check("META", "META-14", problem is None, "找到這張改動自己的資料夾 `%s`" % name, problem, "", fix, where)
    fix = ["把這些資料夾還原成 `%s` 分支上的樣子，照順序執行：%s。不會下指令就把這一段交給幫你改檔的 AI"
           % (base_branch(base_data), restore_commands(base_data, old, head_branch)),
           "這張自己的內容，放在新的資料夾 `%s`" % mine]
    if guessed:
        fix.insert(0, guessed)
    if set(old) & set(removed):
        fix.insert(0, "如果這張是按 Revert 退回之前的改動：只要還原這些紀錄資料夾，其他退回的內容都保留，再用自己的新資料夾說明為什麼退回\n"
                      "退回的內容動到必須嚴審的檔時，這張一樣是大改動，要填 5 個檔、開交接議題、請另一家模型審查；按 Revert 不會省掉這些")
    report.check("META", "META-15", not old, "沒有動到別張改動的紀錄",
                 "你%s了別張已經合併的紀錄：%s。那是歷史紀錄，不能改、不能刪、不能搬走，也不能拿來當這張的交件檔或錯誤歷史"
                 % ("刪掉或搬走" if old and set(old) <= set(removed) else "動到", quoted(old)), "", "\n".join(fix),
                 [(n + "/", "") for n in old])
    if not queue:
        why, files = reading_doubts(folders, "doubts")
        report.check("META", "META-17", folders.get("readable") is True, "流程檔裡讀得出交件資料夾的設定",
                     "讀不出流程檔裡的 `pr_dir`（%s）；合併之後，其他改動就能動到這裡的紀錄而不被發現"
                     % (why or "沒有任何一個呼叫四關引擎的地方，在 `with` 直接寫 `%s/*`" % top), "pr_dir",
                     "在呼叫 `four-gates-check` 的那個工作的 `with` 底下，直接寫 `pr_dir: %s/*`，不要用變數或運算式；"
                     "寫在 `env`、註解或別的工作裡都不算" % top,
                     [(n, "pr_dir") for n in files] or [(".github/workflows/ 裡執行四關檢查的流程檔", "pr_dir")])
    return name


def describe_rule_change(base_data, config_name):
    """流程檔裡的設定有沒有被這張改動改掉；改了就要讓核准的人看到。"""
    folders, lines = as_dict(as_dict(base_data).get("change_folders")), []
    moved = [n for n in as_list(as_dict(base_data).get("config_moved")) if is_text(n)]
    if moved:
        lines.append("專案設定檔從 %s 換成 %s（位置：流程檔的 `config_path`）。這次仍會累計原本那一份的錯誤次數，合併後就只看新的。"
                     "不是故意的，就把它改回去。" % ("、".join(show(n, 200) for n in moved), show(config_name, 200)))
    if as_dict(base_data).get("status") != "ok" or not folders.get("rule_change"):
        return lines
    before, after = ("、".join(show(v) for v in as_list(group) if is_text(v)) for group in folders["rule_change"])
    if not before:
        return lines + ["這張開始改用每張自己的資料夾：%s（位置：流程檔的 `pr_dir`）。" % (after or "沒有設定")]
    if guessed_note(folders, folders.get("top")):
        return lines + [guessed_note(folders, folders.get("top")) + "。改好後的設定是 %s（位置：流程檔的 `pr_dir`），請確認這就是原本的做法。"
                        % (after or "沒有設定")]
    line = "交件資料夾的規則從 %s 改成 %s（位置：流程檔的 `pr_dir`）。這次仍照 `%s/*` 檢查。" % (before, after or "沒有設定", folders.get("top"))
    if folders.get("unprotected"):
        line += "**合併之後，原本位置的 %d 份舊紀錄就不再受保護，** 後面的改動可以改掉或刪掉它們。" % folders["unprotected"]
    return lines + [line + "不是故意的，就把它改回去。"]


def check_change_id(report, meta, artifacts):
    """每份交件都要寫同一個 change_id，證明是為這次改動填的。"""
    change_id = as_dict(meta).get("change_id")
    if not report.text("META", "META-06", meta, "change_id", "這次改動的代號"):
        return
    for name, data in artifacts.items():
        if data is not None:
            report.check("META", "META-07", data.get("change_id") == change_id,
                         "`%s` 屬於這次改動" % name,
                         "`%s` 的代號 %s 和這次改動 %s 不同，可能是沿用舊交件"
                         % (name, show(data.get("change_id")), show(change_id)),
                         name + " 的 change_id", "依這次改動重填內容，再填 `change_id`：%s" % show(change_id),
                         [(report.folder + name, "change_id")])


def parse_handoff_issue(value):
    """回傳 (owner/repo 或 None, 議題編號)；格式不對回傳 None。"""
    if is_int(value):
        return (None, value) if value >= 1 else None
    match = HANDOFF_URL.fullmatch(value) if isinstance(value, str) else None
    return (match.group(1), int(match.group(2))) if match else None


def parse_handoff_card(body):
    """把議題頂樓拆成 {欄位名稱: 內容}；同名欄位只認最上面那一個。"""
    lines = re.sub(r"<!--.*?(?:-->|\Z)", "", body, flags=re.DOTALL).splitlines()
    sections, current, level, fenced = {}, None, 0, False
    for line in lines:
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        heading = None if fenced else re.match(r"(#{1,6})\s", line)
        field = None if fenced else HANDOFF_HEADING.fullmatch(line)
        if field:
            level = len(field.group(1))
            current = field.group(2) if field.group(2) not in sections else None
            if current:
                sections[current] = []
        elif heading and len(heading.group(1)) <= level:
            current = None
        elif current and not BARE_BULLET.fullmatch(line):
            sections[current].append(line)
    return {name: "\n".join(content) for name, content in sections.items()}


def check_handoff_issue(report, meta, handoff_issue_data=None, head_branch=None, pr_number=None):
    """大改動要綁一張開著的議題，頂樓有完整的 7 欄接力卡，換人接手才不會漏。"""
    parsed = parse_handoff_issue(as_dict(meta).get("handoff_issue"))
    where = [(report.home["META"], "handoff_issue")]
    if not report.check("META", "META-08", parsed is not None, "已填交接議題",
                        "大改動要填 `handoff_issue`，目前沒填或格式不對：%s" % show(as_dict(meta).get("handoff_issue")),
                        "change-meta.json 的 handoff_issue",
                        "填議題編號（例如 12）或議題網址；不可填 PR 網址", where):
        return
    if handoff_issue_data is None:
        return
    data = as_dict(handoff_issue_data)
    reasons = {
        "wrong_repo": "交接議題不在這個 repo",
        "not_found": "找不到這張交接議題",
        "error": "讀取交接議題失敗，無法確認內容",
    }
    problem = None
    if data.get("status") != "ok":
        problem = reasons.get(data.get("status") if isinstance(data.get("status"), str) else "", "交接議題的資料檔無法讀取或格式不對")
    elif data.get("is_pull_request") is not False:
        problem = "`handoff_issue` 指到的是 PR，不是議題"
    elif data.get("state") != "open":
        problem = "交接議題已經關閉，不能拿舊議題充當"
    if not report.check("META", "META-09", problem is None, "交接議題存在而且開著", problem,
                        "change-meta.json 的 handoff_issue",
                        "改填這個 repo 裡開著的議題；若是讀取失敗，重跑檢查即可", where):
        return

    body = data.get("body")
    card = parse_handoff_card(body if isinstance(body, str) else "")
    missing = [f for f in HANDOFF_FIELDS if f not in card]
    empty = [f for f in HANDOFF_FIELDS if f in card and not is_text(card[f])]
    unresolved = [f for f in HANDOFF_FIELDS if f in card and find_markers(card[f])]
    top = "GitHub 議題 #%d" % parsed[1]
    parts = ["%s：%s" % (label, "、".join("「%s」" % f for f in names))
             for label, names in (("缺少欄位", missing), ("沒有內容", empty), ("還有未查證的內容", unresolved)) if names]
    report.check("META", "META-10", not parts, "議題頂樓的 7 欄接力卡完整",
                 "議題頂樓的 7 欄接力卡不完整。" + "；".join(parts), "交接議題的頂樓主文",
                 "直接改議題頂樓（不是留言），補齊後重跑檢查",
                 [(top, f) for f in HANDOFF_FIELDS if f in missing + empty + unresolved])

    place = card.get(HANDOFF_FIELDS[2])
    if place is None or not (head_branch or pr_number):
        return
    # 前後不能再接英數字，避免 #1 對到 #12、feat/a 對到 feat/a-old。
    found = bool(head_branch) and re.search(
        r"(?<![A-Za-z0-9_-])" + re.escape(str(head_branch)) + r"(?![A-Za-z0-9_/-])", place)
    found = found or (bool(pr_number) and re.search(r"(?:#|/pull/)%s(?!\d)" % re.escape(str(pr_number)), place))
    report.check("META", "META-11", found, "接力卡寫的是這次的分支或 PR",
                 "接力卡的「%s」沒有這次的分支 %s 或 PR，可能是沿用不相干的舊議題"
                 % (HANDOFF_FIELDS[2], show(head_branch or "")), "交接議題的「%s」" % HANDOFF_FIELDS[2],
                 "在這一欄寫上這次的分支名稱或 PR 編號，再重跑檢查",
                 [(top, HANDOFF_FIELDS[2])])


def check_markers(report, gate, rule_id, artifacts):
    hits = [(name, path, marker) for name, data in artifacts.items() for path, marker in find_markers(data)]
    report.check(gate, rule_id, not hits, "沒有留下未查證的內容",
                 "還有未查證的內容：" + "；".join("`%s` 的 `%s` 出現「%s」" % hit for hit in hits[:8]),
                 "、".join(sorted({path for _, path, _ in hits})[:8]),
                 "先查證，再把標記換成查到的事實與來源",
                 list(dict.fromkeys((report.folder + name, path) for name, path, _ in hits)))


# ---------- 檢查標準：以目標分支為準 ----------

def settings_problem(config):
    """設定的型別不對時，以前會被默默當成沒設定；現在要說出來。回傳 (哪一格, 問題)，沒問題是 None。"""
    for key in ("major_only_paths", "must_cite"):
        value = config.get(key)
        if value is not None and not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
            return key, "`%s` 必須是文字清單" % key
    for key in ("knowledge_dir", "error_history_path"):
        if not isinstance(config.get(key), (str, type(None))):
            return key, "`%s` 必須是文字" % key
    return None


def target_problem(item):
    """目標分支上的檔案只有「不存在」可以接受；讀不到或格式不對都要擋。回傳問題，沒問題是 None。"""
    return {
        "missing": None,
        "ok": None,
        "unreadable": "讀不到，它是連結、在連結資料夾裡，或不是一般檔案",
        "bad_format": "格式不對，不是有效的 JSON",
    }.get(str(as_dict(item).get("state")), "讀不到，沒有取得資料")


def read_target_settings(item):
    """回傳 (設定, 問題)；檔案不存在時兩者都是 None。"""
    problem = target_problem(item)
    if problem or item["state"] == "missing":
        return None, problem
    if not isinstance(item.get("data"), dict):
        return None, "格式不對，最外層必須是物件 { }"
    wrong = settings_problem(item["data"])
    return (None, "格式不對，" + wrong[1]) if wrong else (item["data"], None)


def check_base(report, base_data, config_name, notes):
    """確認目標分支的檢查標準讀得到，回傳目標分支的設定；讀不到就擋下，不當成沒有清單。"""
    if base_data is None:
        notes.append("這次沒有和目標分支比對（本機執行）；分級是否正確，以合併請求上的檢查為準。")
        return {}
    data, config, name = as_dict(base_data), None, config_name
    where = None
    fix = ("被檢查的改動不能自己修復比對基準：請有權限的人先把目標分支的設定檔修成格式正確的一般檔案，再重跑檢查；"
           "若只是讀取失敗，重跑即可")
    if data.get("status") == "merge_group":
        notes.append("這次在合併佇列執行，沒有重新比對分級；分級以合併請求上的檢查為準。")
        return {}
    if data.get("status") == "not_pull_request":
        problem = "這次不是由合併請求觸發，沒有目標分支可以比對，無法確認分級是否正確"
        fix = "把流程檔的觸發條件改回 `on: pull_request`"
        where = [(".github/workflows/ 裡執行四關檢查的流程檔", "on")]
    elif data.get("status") != "ok":
        problem = "讀不到目標分支：%s" % (data["reason"] if is_text(data.get("reason")) else "沒有取得資料")
    else:
        config, problem = read_target_settings(data.get("target"))
        if config is None and not problem:
            name = "project-gate.json"
            config, problem = read_target_settings(data.get("previous"))
        if problem:
            problem = "目標分支的設定檔 %s %s" % (show(name), problem)
    report.check("META", "META-12", problem is None, "已取得目標分支的檢查標準", problem, "目標分支的專案設定", fix,
                 where or [("目標分支的 " + name, "")])
    if problem:
        return {}
    if config is None:
        notes.append("目標分支還沒有 %s（第一次接線），這次照這張改動自己的版本檢查。" % show(config_name))
    elif name != config_name:
        notes.append("目標分支沒有 %s，但有 %s，視為設定檔換了位置；原本的清單仍然算數。" % (show(config_name), show(name)))
    else:
        notes.append("必走大改動的清單以目標分支的版本為準；這張改動新增的路徑也算，刪掉的不算。")
    branch, default = data.get("base_branch"), data.get("default_branch")
    if is_text(branch) and is_text(default) and branch != default:
        notes.append("這次比對的目標分支是 %s，不是預設分支 %s；綠燈只對合併到 %s 有效，換目標分支要重跑檢查。"
                     % (show(branch), show(default), show(branch)))
    return config or {}


def standard_paths(config_name, config):
    """決定檢查標準的檔案：{路徑: 說明}。這些檔案不用列進清單，改到就要走大改動。"""
    paths = {tidy(p): "必引檔" for p in as_list(config.get("must_cite")) if is_text(p)}
    if is_text(config.get("error_history_path")):
        paths[tidy(config["error_history_path"])] = "錯誤歷史檔"
    paths[config_name] = "專案設定檔"
    return paths


def listed_paths(config):
    return {tidy(p) for p in as_list(config.get("major_only_paths")) if is_text(p)}


def check_links(report, config_name, config, links):
    """列管的路徑不能是連結或經過連結：git 只會列出實際檔案，改了也對不到清單。

    只看這張改動的設定就夠：從設定拿掉路徑，等於改了設定檔，本來就要走大改動。
    """
    paths = listed_paths(config) | set(standard_paths(config_name, config))
    hits = [p for p in sorted(paths) if any((p.rstrip("/") + "/").startswith(link + "/") for link in links)]
    report.check("META", "META-13", not hits, "列管的路徑都是實際路徑",
                 "這些列管的路徑是符號連結，或經過符號連結，改到實際檔案時會對不到：%s" % "、".join(show(p) for p in hits[:8]),
                 "專案設定的路徑", "在設定裡改列實際路徑（連結指到的地方）",
                 [(config_name, key) for key in ("major_only_paths", "must_cite", "error_history_path")
                  if any(is_text(v) and tidy(v) in hits
                         for v in (config.get(key) if isinstance(config.get(key), list) else [config.get(key)]))]
                 or [(config_name, "")])


def describe_standard_change(config, base_config, touched, config_name):
    """用白話列出檢查標準改了什麼、清單少了什麼；大改動、小改動都要講。config 是 None 代表設定檔不見了。"""
    lines = []
    if touched:
        lines.append("改了 %s。" % "、".join("%s（%s）" % (show(n, 200), label) for n, label in touched))
    if config is None:
        if base_config:
            lines.append("你把整份設定檔 %s 拿掉了，裡面的清單也跟著不見。不是故意的，就把它加回去。" % show(config_name))
        return lines
    for key, label, effect in (
            ("major_only_paths", "改到就要嚴審的清單", "必走大改動的路徑拿掉，要等合併後才生效；這次改到它，照樣要嚴審"),
            ("must_cite", "大改動一定要引用的知識檔", "必引檔拿掉後，大改動就不再檢查有沒有引用它")):
        kept = {tidy(v) for v in as_list(config.get(key)) if is_text(v)}
        gone = [v for v in as_list(base_config.get(key)) if is_text(v) and tidy(v) not in kept]
        if gone:
            lines.append("你把清單裡的 %s 拿掉了（位置：`%s` 的 `%s`，%s）。%s。不是故意的，就把它加回去。"
                         % ("、".join(show(v, 200) for v in gone), config_name, key, label, effect))
    for key, label in (("knowledge_dir", "知識資料夾"), ("error_history_path", "錯誤歷史檔")):
        before, after = base_config.get(key), config.get(key)
        if before and not after:
            lines.append("你把 %s 拿掉了（位置：`%s` 的 `%s`，%s的設定）。不是故意的，就把它加回去。"
                         % (show(before), config_name, key, label))
        elif base_config and before != after:
            lines.append("%s的設定從 %s 改成 %s（位置：`%s` 的 `%s`）。"
                         % (label, show(before or "沒有設定"), show(after), config_name, key))
    return lines


def base_branch(base_data):
    """目標分支的名稱；來自 GitHub，不是這張改動能寫的內容。"""
    branch = as_dict(base_data).get("base_branch")
    return branch if is_text(branch) and re.fullmatch(r"[\w./-]+", branch) else "main"


def way_back(base_data):
    """不小心改到時怎麼還原。"""
    branch = base_branch(base_data)
    return ("還原成 `%s` 分支上的樣子（那裡原本沒有的檔就刪掉），再推送一次。"
            "還原指令是 `git checkout origin/%s -- 檔案路徑`，不會下指令就把這句話交給幫你改檔的 AI" % (branch, branch))


def strict_files(changed, listed, touched):
    """這張改動動到、必須嚴審的檔：[(檔名, 為什麼)]。"""
    standard = {n for n, _ in touched}
    return ([(n, "（%s）" % label) for n, label in touched]
            + [(n, "") for n in changed if n not in standard and any(covers(p, n) for p in listed)])


def name_files(hits):
    more = " 等 %d 個" % len(hits) if len(hits) > 8 else ""
    return "、".join(show(n, 200) + label for n, label in hits[:8]) + more


def check_changed_files(report, changed, mode, hits, back):
    """用 PR 實際改動的檔案，擋下沿用舊交件與把大改動報成小改動。"""
    stale = [name for name in SHEET_FILES[mode] if report.folder + name not in changed]
    report.check("META", "META-04", not stale, "這個 PR 有更新全部交件檔",
                 "這些檔在這張改動沒有更新過，不能拿來檢查這張：%s" % "、".join("`%s`" % n for n in stale),
                 "、".join(stale), "依這次改動重填這些檔案", [(report.folder + n, "") for n in stale])
    if mode == "minor":
        report.check("META", "META-05", not hits, "沒有動到必須走大改動的檔案",
                     "這張說自己是小改動，卻動到必須嚴審（走大改動）的檔：%s" % name_files(hits), "mode",
                     "二選一\n甲、真的要改這些檔：%s\n乙、不小心改到的：把那些檔%s。全部還原後，就能照原本的小改動送出"
                     % (go_major(report), back))


def go_major(report):
    return ("這張就是大改動。把 `%s` 的 `mode` 改成 `major`、`handoff_issue` 填這張改動的議題編號，再填好 %s 這 4 個檔"
            % (report.home["META"], "、".join("`%s`" % n for n in GATE_FILES.values())))


def sheet_state(pr_dir, folder, changed, mode):
    """這張的檢查表填到哪裡。只用來決定報告怎麼寫，不影響過或不過。"""
    have = [n for n in dict.fromkeys(SHEET_FILES["minor"] + SHEET_FILES["major"]) if (pr_dir / n).exists()]
    updated = [n for n in have if changed is not None and folder + n in changed]
    stale = [n for n in SHEET_FILES.get(mode, [META_FILE]) if changed is not None and n not in updated]
    if META_FILE not in have:
        state = "missing"
    elif META_FILE in stale:
        state = "previous"
    else:
        state = "partial" if stale else "current"
    return {"state": state, "folder": folder, "updated": updated, "stale": stale,
            "absent": [n for n in stale if n not in have]}


def check_minor(report, card):
    report.text("MINOR", "MINOR-02", card, "change_summary", "改了什麼")
    report.text("MINOR", "MINOR-03", card, "author_model", "作者模型")
    report.check("MINOR", "MINOR-04", card.get("touches_ceo_risks") is False,
                 "已宣告沒有碰到需要 CEO 決定的風險",
                 "碰到需要 CEO 決定的風險（或沒有明確填 false），不能走小改動",
                 "touches_ceo_risks", "真的沒有碰到就填 false；有碰到，%s" % go_major(report))
    evidence = card.get("verification_evidence")
    ok = is_text(evidence) or (isinstance(evidence, list) and evidence and all(is_text(e) for e in evidence))
    report.check("MINOR", "MINOR-05", ok, "有附驗證證據", "沒有附驗證證據",
                 "verification_evidence", "寫下怎麼驗證、看到什麼結果")


# ---------- 第 1 關 ----------

def valid_past_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return False
    try:
        day = datetime.date.fromisoformat(value)
    except ValueError:
        return False
    # 多留一天，容許雲端主機與使用者的時區差。
    return day <= datetime.datetime.now(datetime.timezone.utc).date() + datetime.timedelta(days=1)


def approved_risks(approvals):
    covered = set()
    for item in as_list(approvals):
        item = as_dict(item)
        if is_text(item.get("decision_quote")) and valid_past_date(item.get("approved_date")):
            covered.update(c for c in as_list(item.get("risk_categories")) if isinstance(c, str))
            if is_text(item.get("risk_category")):
                covered.add(item["risk_category"])
    return covered


def check_gate1(report, data):
    gate = "GATE1"
    report.text(gate, "G1-01", data, "business_problem", "要解決的商業問題")

    p1 = as_dict(data.get("p1_success"))
    metric = p1.get("primary_metric")
    if report.text(gate, "G1-02", p1, "primary_metric", "主要成功指標", "p1_success."):
        vague = [w for w in VAGUE_PHRASES if w in metric]
        message = "主要成功指標沒有可量測的數字與單位（年份、日期不算）：%s" % show(metric)
        if vague:
            message += "，只有空泛說法「%s」" % "、".join(vague)
        report.check(gate, "G1-03", is_measurable(metric),
                     "主要成功指標有數字與單位", message, "p1_success.primary_metric",
                     "寫成「從多少變成多少」，例如：改單出錯從每週 5 次降到 1 次以下")
    report.items(gate, "G1-04", p1, "counter_metrics", "反向指標（不能因此變差的數字）", prefix="p1_success.")
    for number, key, label in (
        (5, "stop_loss_line", "停損線"),
        (6, "exception_escape_hatch", "例外逃生門"),
        (7, "error_and_edge_handling", "錯誤與邊界處理"),
        (8, "verification_timing", "驗證時間點"),
        (9, "if_p_then_q", "若 P 則 Q 推論"),
        (21, "stakeholder_win_win", "利害關係人雙贏說明"),
    ):
        report.text(gate, "G1-%02d" % number, p1, key, label, "p1_success.")
    report.items(gate, "G1-10", p1, "out_of_scope", "明確不做的事", prefix="p1_success.")

    p2 = as_dict(data.get("p2_direction"))
    report.text(gate, "G1-11", p2, "restated_problem", "重述後的問題", "p2_direction.")
    report.check(gate, "G1-12", p2.get("conversation_alignment_confirmed") is True,
                 "已和 CEO 對齊方向", "還沒有確認和 CEO 對齊方向",
                 "p2_direction.conversation_alignment_confirmed", "先對齊方向，確認後才填 true")
    assumptions = p2.get("unasked_assumptions_treated_as_decided")
    report.check(gate, "G1-13", assumptions == [], "沒有把沒問過的假設當成已決定",
                 "有沒問過的假設被當成已決定，或欄位沒填：%s" % show(assumptions),
                 "p2_direction.unasked_assumptions_treated_as_decided", "逐項問清楚後，把清單清空成 []")

    check_risks(report, gate, data)
    check_premortem(report, gate, as_dict(data.get("premortem_unknowns")))


def check_risks(report, gate, data):
    risks = as_dict(data.get("risk_classification"))
    author = as_dict(data.get("premortem_unknowns")).get("author_model")

    def risk_ok(name, ok, need):
        report.check(gate, "G1-RISK-" + name, ok, "風險 `%s` 已評估" % name,
                     "風險 `%s` 沒有填完整，需要：%s" % (name, need),
                     "risk_classification." + name, "依範本補齊這一項風險")

    tech = as_dict(risks.get("technical_feasibility"))
    risk_ok("technical_feasibility",
            tech.get("assessed") is True
            and isinstance(tech.get("hurts_core_or_irreversible_schema"), bool)
            and tech.get("owner") in ("bot", "ceo") and is_text(tech.get("reviewer_model")),
            "assessed=true、hurts_core_or_irreversible_schema、owner（bot 或 ceo）、reviewer_model")
    if tech.get("hurts_core_or_irreversible_schema") is True:
        report.check(gate, "G1-22", tech.get("owner") == "ceo", "會傷到核心的技術風險由 CEO 決定",
                     "技術改動會傷到核心或不可逆，不能由 Bot 自己決定",
                     "risk_classification.technical_feasibility.owner", "把 `owner` 改成 ceo，並取得核准")
    routine = as_dict(risks.get("routine_usability"))
    risk_ok("routine_usability",
            routine.get("assessed") is True and routine.get("owner") == "bot"
            and is_text(routine.get("reviewer_model")),
            "assessed=true、owner=bot、reviewer_model")
    for name, item in (("technical_feasibility", tech), ("routine_usability", routine)):
        check_two_families(report, gate, "G1-23", author, item.get("reviewer_model"),
                           "risk_classification.%s.reviewer_model" % name)
    for name in ("new_flow_usability", "business_value", "business_viability_irreversible"):
        item = as_dict(risks.get(name))
        risk_ok(name, isinstance(item.get("touched"), bool) and item.get("owner") == "ceo",
                "touched（true 或 false）、owner=ceo")

    covered = approved_risks(data.get("ceo_approvals"))
    for name, flag in CEO_RISK_FLAGS:
        if as_dict(risks.get(name)).get(flag) is True:
            report.check(gate, "G1-CEO-" + name, name in covered,
                         "「%s」已有 CEO 核准紀錄" % RISK_LABELS[name],
                         "碰到「%s」，但沒有有效的 CEO 核准紀錄" % RISK_LABELS[name],
                         "ceo_approvals",
                         "請 CEO 決定後，補上 `risk_categories`（含 %s）、`decision_quote` 原話、"
                         "`approved_date`（YYYY-MM-DD，不可是未來日期）" % name)


def check_premortem(report, gate, pre):
    prefix = "premortem_unknowns."
    author = pre.get("author_model")
    check_two_families(report, gate, "G1-14", author, pre.get("reviewer_model"),
                       prefix + "author_model / reviewer_model")
    report.check(gate, "G1-19", pre.get("premortem_reviewed_by_other_model") is True,
                 "事前驗屍已由另一家模型審過", "事前驗屍還沒有由另一家模型實際審過",
                 prefix + "premortem_reviewed_by_other_model", "請另一家模型真的審完，才填 true")
    report.text(gate, "G1-20", pre, "premortem_review_summary", "事前驗屍的審查摘要", prefix)
    roles = as_dict(pre.get("four_roles"))
    for key, label in PREMORTEM_ROLES.items():
        value = roles.get(key)
        ok = is_text(value) or (isinstance(value, list) and value and all(is_text(v) for v in value))
        report.check(gate, "G1-ROLE-" + key, ok, "事前驗屍角色「%s」已填" % label,
                     "事前驗屍缺少角色「%s」的意見" % label, prefix + "four_roles." + key,
                     "用這個角色的立場寫出最可能失敗的原因")
    if report.items(gate, "G1-15", pre, "top_unknowns", "最重要的未知", 1, 3, prefix, of=dict):
        for index, item in enumerate(pre["top_unknowns"]):
            item, field = as_dict(item), "%stop_unknowns[%d]." % (prefix, index)
            case = item.get("concrete_case")
            report.check(gate, "G1-16", is_text(case) and len(case.strip()) >= 12,
                         "未知 %d 有具體案例" % (index + 1),
                         "未知 %d 的案例空白或太籠統：%s" % (index + 1, show(case or "")),
                         field + "concrete_case", "寫出誰、在什麼情況、發生什麼事（至少 12 個字）")
            report.text(gate, "G1-17", item, "consequence_if_ignored", "未知 %d 不處理的後果" % (index + 1), field)
            report.text(gate, "G1-18", item, "options_ab_and_recommendation",
                        "未知 %d 的 A/B 選項與建議" % (index + 1), field)


# ---------- 第 2 關 ----------

def check_gate2(report, data, gate1, repo_root, config):
    gate = "GATE2"
    report.text(gate, "G2-01", data, "spec_summary", "規格摘要")
    report.items(gate, "G2-02", data, "out_of_scope", "明確不做的事")
    if report.items(gate, "G2-03", data, "system_impact_table", "系統影響表", of=dict):
        for index, row in enumerate(data["system_impact_table"]):
            row = as_dict(row)
            ok = (is_text(row.get("module")) and is_text(row.get("conflict_notes"))
                  and row.get("status") in ("reuse", "modify", "unaffected"))
            report.check(gate, "G2-04", ok, "系統影響表第 %d 列完整" % (index + 1),
                         "系統影響表第 %d 列不完整，或 status 不是 reuse / modify / unaffected" % (index + 1),
                         "system_impact_table[%d]" % index, "補齊 module、status、conflict_notes（沒有衝突就寫「無」）")
    check_knowledge(report, gate, data, repo_root, config)

    check_benchmark(report, gate, data, gate1, repo_root)


def check_knowledge(report, gate, data, repo_root, config):
    if not report.items(gate, "G2-05", data, "knowledge_citations", "知識引用", of=dict):
        return
    baseline = as_dict(data.get("p1_p2_knowledge_baseline"))
    # 基準裡的每一份檔案都要驗，不只驗有引用的；否則漏引用就能躲過失效檢查。
    current = set()
    for name, recorded in baseline.items():
        target = resolve_inside(repo_root, name)
        exists = target is not None and target.is_file()
        actual = sha256_of(target) if exists else None
        same = exists and str(recorded).lower() == actual
        if same:
            current.add(target)
        report.check(gate, "G2-08", same, "基準知識檔 %s 與確認時的版本一致" % show(name),
                     "三角連動失效：確認目標與方向時依據的知識檔 %s %s。P3（知識）變了，"
                     "原本的 P1（目標）與 P2（方向）就過期，必須重新確認"
                     % (show(name), "內容已經改變" if exists else "已經不存在"),
                     "p1_p2_knowledge_baseline", "重讀知識檔並重新確認 P1 與 P2，再更新指紋"
                     + ("為 `%s`" % actual if exists else "清單"))
    knowledge_dir = config.get("knowledge_dir")
    cited = set()
    for index, item in enumerate(data["knowledge_citations"]):
        item = as_dict(item)
        field = "knowledge_citations[%d]" % index
        name = item.get("file_path")
        report.text(gate, "G2-06", item, "rule_id", "第 %d 筆引用的規則代號" % (index + 1), field + ".")
        target = resolve_inside(repo_root, name)
        inside = target is not None
        if inside and is_text(knowledge_dir):
            folder = resolve_inside(repo_root, knowledge_dir)
            inside = folder is not None and folder in target.parents
        if not report.check(gate, "G2-07", inside and target.is_file(),
                            "引用的知識檔 %s 存在" % show(name or ""),
                            "引用的知識檔 %s 不存在，或不在知識資料夾內" % show(name or ""),
                            field + ".file_path", "改成 repo 內真實存在的知識檔路徑"):
            continue
        cited.add(target)
        actual = sha256_of(target)
        stale = []
        if str(item.get("recorded_sha256", "")).lower() != actual:
            stale.append("`recorded_sha256`")
        if target not in current:
            stale.append("`p1_p2_knowledge_baseline`")
        report.check(gate, "G2-08", not stale, "知識檔 %s 與確認時的版本一致" % show(name),
                     "三角連動失效：知識檔 %s 的內容已經和 %s 記錄的版本不同。"
                     "P3（知識）變了，原本的 P1（目標）與 P2（方向）就過期，必須重新確認"
                     % (show(name), "、".join(stale)), field,
                     "重讀這份知識檔，重新確認 P1 與 P2 仍成立，再把兩處指紋都更新為 `%s`" % actual)
    for name in as_list(config.get("must_cite")):
        target = resolve_inside(repo_root, name)
        report.check(gate, "G2-10", target in cited, "必引知識檔 %s 已引用" % show(name),
                     "專案規定必須引用 %s，但沒有引用" % show(name),
                     "knowledge_citations", "加入這份知識檔的引用與指紋")


def check_benchmark(report, gate, data, gate1, repo_root):
    flag = data.get("triggers_external_benchmark")
    if not report.check(gate, "G2-11", isinstance(flag, bool), "已判斷是否需要外部標竿",
                        "沒有判斷是否需要外部標竿", "triggers_external_benchmark", "填 true 或 false"):
        return
    if not flag:
        reason = data.get("skip_reason")
        report.text(gate, "G2-18", data, "skip_reason", "不做外部標竿的理由")
        risks = as_dict(as_dict(gate1).get("risk_classification"))
        big = [n for n in ("new_flow_usability", "business_viability_irreversible")
               if as_dict(risks.get(n)).get("touched") is True]
        if big:
            report.check(gate, "G2-19", is_text(reason) and SKIP_REASON.search(reason),
                         "已說明為什麼不需要外部標竿",
                         "碰到「%s」卻不做外部標竿，理由沒有說明它為何不是新模組、新流程或重大決策"
                         % "、".join(RISK_LABELS[n] for n in big), "skip_reason",
                         "補做外部標竿；或在理由寫明「不是新模組／新流程／重大決策，因為……」")
        return
    prefix = "external_benchmark."
    bench = as_dict(data.get("external_benchmark"))
    if report.items(gate, "G2-12", bench, "benchmarks", "外部標竿", 2, 3, prefix, of=dict):
        for index, item in enumerate(bench["benchmarks"]):
            missing = [k for k in ("name", "source_ref", "similarities", "differences", "why_they_do_it")
                       if not is_text(item.get(k))]
            report.check(gate, "G2-13", not missing, "外部標竿 %d 完整" % (index + 1),
                         "外部標竿 %d 缺少：%s" % (index + 1, "、".join(missing)),
                         "%sbenchmarks[%d]" % (prefix, index), "補齊缺少的欄位，來源要附公開文件連結")
    report.text(gate, "G2-14", bench, "track_switch_alternative", "換軌方案", prefix)
    test = as_dict(bench.get("prototype_stress_test"))
    prefix += "prototype_stress_test."
    target = resolve_inside(repo_root, test.get("prototype_path"))
    report.check(gate, "G2-15", target is not None and target.is_file(), "可操作原型存在",
                 "找不到可操作原型 %s" % show(test.get("prototype_path") or ""),
                 prefix + "prototype_path", "填 repo 內真實存在的原型檔路徑")
    report.items(gate, "G2-16", test, "normal_cases", "原型一般案例", 3, None, prefix)
    report.items(gate, "G2-17", test, "tricky_edge_cases", "原型刁鑽案例", 2, None, prefix)


# ---------- 第 3 關 ----------

def check_gate3(report, data):
    gate = "GATE3"
    check_two_families(report, gate, "G3-01", data.get("author_model"), data.get("reviewer_model"),
                       "author_model / reviewer_model")
    if report.items(gate, "G3-02", data, "empirical_evidence", "實測證據", of=dict):
        for index, item in enumerate(data["empirical_evidence"]):
            item = as_dict(item)
            ok = (is_text(item.get("item")) and is_text(item.get("proof_ref"))
                  and item.get("status") in ("verified", "unverifiable_honestly_marked"))
            report.check(gate, "G3-03", ok, "實測證據 %d 完整" % (index + 1),
                         "實測證據 %d 不完整，或狀態不是 verified / unverifiable_honestly_marked" % (index + 1),
                         "empirical_evidence[%d]" % index, "補齊 item、status、proof_ref（證據在哪裡）")

    report.text(gate, "G3-15", data, "senior_pm_perspective", "資深產品經理會多看的一點")

    prefix = "blind_review."
    blind = as_dict(data.get("blind_review"))
    report.check(gate, "G3-04", blind.get("blind_inputs_only") is True, "審查者只看到盲審資料",
                 "沒有確認審查者只看到盲審資料", prefix + "blind_inputs_only",
                 "由另一家模型只看需求與成品審查，完成後才填 true")
    report.check(gate, "G3-05", blind.get("fake_compliance_checked") is True, "已檢查是否假裝合規",
                 "還沒有檢查是否假裝合規", prefix + "fake_compliance_checked",
                 "盲審時檢查有沒有只填欄位、沒有真的做到，完成後才填 true")
    findings = blind.get("drift_findings")
    if report.check(gate, "G3-06", isinstance(findings, list), "有列出偏離項目清單", "沒有偏離項目清單",
                    prefix + "drift_findings", "填入盲審找到的偏離；沒有就填 []"):
        for index, item in enumerate(findings):
            item = as_dict(item)
            ok = (item.get("type") in ("missing", "extra", "mismatch") and is_text(item.get("description"))
                  and item.get("resolution_status") == "resolved" and is_text(item.get("resolution_note")))
            report.check(gate, "G3-07", ok, "偏離項目 %d 已解決" % (index + 1),
                         "偏離項目 %d 還沒解決或資料不完整：%s" % (index + 1, show(item.get("description") or "")),
                         "%sdrift_findings[%d]" % (prefix, index),
                         "處理後填 `resolution_status: resolved` 與處理說明；`type` 只能是 missing / extra / mismatch")
    verdict = blind.get("raw_verdict")
    report.check(gate, "G3-08", verdict == "PASS", "盲審結論為 PASS",
                 "盲審結論不是 PASS（目前 %s）" % show(verdict), prefix + "raw_verdict",
                 "等另一家模型真的完成盲審，照原文填入結論，不可自行代填")
    report.text(gate, "G3-09", blind, "raw_report_excerpt", "盲審原文", prefix)

    if report.items(gate, "G3-10", data, "reconciliation_table", "需求對帳表", of=dict):
        for index, row in enumerate(data["reconciliation_table"]):
            row = as_dict(row)
            ok = (is_text(row.get("ceo_requirement")) and is_text(row.get("delivered_evidence"))
                  and row.get("status") in ("pass", "honestly_limited"))
            report.check(gate, "G3-11", ok, "對帳表第 %d 列通過" % (index + 1),
                         "對帳表第 %d 列沒有通過：%s" % (index + 1, show(row.get("ceo_requirement") or "")),
                         "reconciliation_table[%d]" % index,
                         "補上交付證據；做不到就誠實標 honestly_limited 並說明")

    prefix = "indirect_design_metrics."
    metrics = as_dict(data.get("indirect_design_metrics"))
    bugs, rounds = metrics.get("ceo_spot_check_bugs_found"), metrics.get("ceo_decision_rounds")
    ratio = metrics.get("design_items_mapped_to_goal_ratio")
    status = metrics.get("ceo_spot_check_status")
    report.check(gate, "G3-16", status in ("pending", "completed"), "CEO 抽查狀態已記錄",
                 "沒有記錄 CEO 抽查狀態", prefix + "ceo_spot_check_status", "填 pending（還沒抽查）或 completed（已抽查）")
    if status == "pending":
        ok, reason = bugs is None, "CEO 還沒抽查，問題數卻填了 %s；沒查過不能寫成 0 或任何數字" % show(bugs)
    elif status == "completed":
        ok, reason = is_int(bugs) and bugs >= 0, "CEO 已抽查，問題數要填 0 以上的整數（目前 %s）" % show(bugs)
    else:
        ok, reason = False, "沒有有效的抽查狀態，無法判斷問題數對不對"
    report.check(gate, "G3-12", ok, "CEO 抽查問題數與狀態相符", reason,
                 prefix + "ceo_spot_check_bugs_found", "還沒抽查填 null，抽查後填實際數字")
    report.check(gate, "G3-13", is_int(rounds) and rounds >= 1, "CEO 決策回合數已記錄",
                 "CEO 決策回合數要填 1 以上的整數", prefix + "ceo_decision_rounds", "填實際來回次數")
    report.check(gate, "G3-14", is_number(ratio) and 0.99 <= ratio <= 1.0, "設計項目都對應到目標",
                 "設計項目對應到目標的比例不足 0.99（目前 %s）" % show(ratio),
                 prefix + "design_items_mapped_to_goal_ratio", "刪掉對不到目標的設計，或補上對應關係")


# ---------- 第 4 關 ----------

def load_error_history(report, repo_root, config):
    """讀跨 PR 的錯誤歷史，回傳 {錯誤代號: 累計次數}；沒設定就回傳空的。"""
    gate, rule = "GATE4", "G4-00H"
    relative = config.get("error_history_path")
    if relative is None:
        return {}
    fix = "在 `project-gate.json` 的 `error_history_path` 填 repo 內的檔案，格式為 {\"errors\": [{\"id\": \"…\", \"occurrence_count\": 1}]}"

    def bad(reason, inside=True, name=None):
        where = [(name or tidy(relative), "")] if inside else [(report.config_name, "error_history_path")]
        report.check(gate, rule, False, "", "錯誤歷史檔 %s %s，無法累計過去的次數" % (show(name or relative, 200), reason),
                     "error_history_path", fix, where)
        return {}

    target = resolve_inside(repo_root, relative)
    if target is None:
        return bad("不在這個 repo 裡", inside=False)
    if not target.exists():
        return bad("不存在")
    files = [(target, None)]
    if relative.endswith("/"):
        # 一筆一檔：兩張改動各加各的檔，不會衝突；次數全部加總。
        if not target.is_dir():
            return bad("不是資料夾")
        base = Path(repo_root).resolve()
        files = [(p, p.relative_to(base).as_posix()) for p in sorted(target.rglob("*"))
                 if p.is_symlink() or not (p.is_dir() or p.name in HISTORY_NOTES)]
    counts = {}
    for path, name in files:
        if name and (path.is_symlink() or path.suffix != ".json"):
            return bad("不是一般的 .json 檔", name=name)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except OSError:
            return bad("讀不到，它可能是資料夾（要用資料夾一筆一檔，路徑結尾要加 `/`）", name=name)
        except (ValueError, RecursionError):
            return bad("格式不對，不是有效的 JSON", name=name)
        found, problem = count_history(data)
        if problem:
            return bad("格式不對，" + problem, name=name)
        for key, count in found.items():
            counts[key] = counts.get(key, 0) + count
    report.check(gate, rule, True, "錯誤歷史檔可以讀取，共 %d 種錯誤" % len(counts), "", "error_history_path")
    return counts


def count_history(data):
    """回傳 ({錯誤代號: 累計次數}, 問題)；格式正確時問題是 None。"""
    errors = as_dict(data).get("errors")
    if not isinstance(errors, list):
        return {}, "缺少 `errors` 清單"
    counts = {}
    for index, item in enumerate(errors):
        item = as_dict(item)
        count = item.get("occurrence_count")
        if not is_text(item.get("id")) or not is_int(count) or count < 1:
            return {}, "第 %d 筆缺少 `id`，或 `occurrence_count` 不是 1 以上的整數" % (index + 1)
        key = error_key(item["id"])
        counts[key] = counts.get(key, 0) + count
    return counts, None


def keep_base_counts(report, history, base_data, notes, warnings=None):
    """同一張改動不能把過去的次數改少：每種錯誤取兩個版本中較大的次數。

    改用一筆一檔的專案，次數變少要寫進 warnings，放在報告的顯眼處：最常見的原因是切換時忘了搬舊檔。
    """
    merged, lowered = dict(history), set()
    for item in as_list(as_dict(base_data).get("error_histories")):
        item = as_dict(item)
        problem, counts = target_problem(item), {}
        if item.get("state") == "ok":
            counts, wrong = count_history(item.get("data"))
            problem = "格式不對，" + wrong if wrong else None
        if problem:
            report.check("GATE4", "G4-00H", False, "", "目標分支的錯誤歷史檔 %s %s，無法確認過去的次數"
                         % (show(item.get("path") or ""), problem), "error_history_path",
                         "請有權限的人先把目標分支的錯誤歷史檔修成格式正確的一般檔案，再重跑檢查",
                         [("目標分支的 " + str(item.get("path") or "錯誤歷史檔"), "")])
        for key, count in counts.items():
            if history.get(key, 0) < count:
                lowered.add(key)
                merged[key] = max(merged.get(key, 0), count)
    if lowered:
        notes.append("這張改動把 %s 的歷史次數改少或拿掉了；這次仍照目標分支的次數計算。"
                     % "、".join(show(k) for k in sorted(lowered)[:8]))
        if warnings is not None:
            warnings.append("**過去的錯誤次數變少了：%s。** 這次仍照原本的次數計算，但合併後就照新的算，之後再犯可能不會被擋。"
                            "如果是切換成一筆一檔時忘了搬，請把原本的錯誤歷史檔搬進新的資料夾，例如 `changes/error-history/before.json`，內容不用改。"
                            % "、".join("%s 從 %d 次%s" % (show(k), merged[k], "變成 %d 次" % history[k] if history.get(k) else "歸零")
                                       for k in sorted(lowered)[:8]))
    return merged


def check_gate4(report, data, repo_root, config, base_data, notes, warnings=None):
    gate = "GATE4"
    history = keep_base_counts(report, load_error_history(report, repo_root, config), base_data, notes, warnings)
    errors = data.get("errors")
    clean = data.get("no_errors_confirmed") is True
    ok = isinstance(errors, list) and clean == (len(errors) == 0)
    if not report.check(gate, "G4-01", ok, "錯誤紀錄狀態清楚",
                        "錯誤紀錄互相矛盾或沒填：沒有錯誤要填 `no_errors_confirmed: true` 且 `errors: []`；"
                        "有錯誤就要列在 `errors`，並把前者改成 false", "no_errors_confirmed / errors",
                        "依實際情況二選一"):
        return
    # 同一個 id 拆成多筆時合併計數，避免把重複犯錯寫成多個「第一次」。
    totals = {}
    for item in errors:
        item = as_dict(item)
        if is_int(item.get("occurrence_count")):
            key = error_key(item.get("id"))
            totals[key] = totals.get(key, 0) + item["occurrence_count"]
    for index, item in enumerate(errors):
        item, field = as_dict(item), "errors[%d]" % index
        name = show(item.get("id") or "第 %d 筆" % (index + 1))
        count, high = item.get("occurrence_count"), item.get("high_loss")
        upgraded, ref = item.get("upgraded_to_check"), item.get("new_check_or_test_ref")
        complete = (all(is_text(item.get(k)) for k in ("id", "trigger_condition", "root_cause"))
                    and item.get("category") in ("P1", "P2", "P3", "reporting")
                    and is_int(count) and count >= 1 and isinstance(high, bool)
                    and isinstance(upgraded, bool) and isinstance(ref, str))
        if not report.check(gate, "G4-02", complete, "錯誤 %s 紀錄完整" % name,
                            "錯誤 %s 的欄位不完整或格式不對" % name, field,
                            "依範本補齊；`category` 只能是 P1 / P2 / P3 / reporting"):
            continue
        key = error_key(item["id"])
        past, current = history.get(key, 0), totals[key]
        total = past + current
        exists = is_executable_check(repo_root, ref)
        if total >= 2 or high:
            why = "已發生 %d 次" % total if total >= 2 else "屬於高損失"
            if past:
                why += "（歷史累計 %d 次 + 本次 %d 次 = 共 %d 次）" % (past, current, total)
            message = "沒有升級成自動檢查" if not upgraded else "宣稱的檢查檔 %s 不存在、是空的，或只是說明文件" % show(ref)
            report.check(gate, "G4-03", upgraded and exists, "錯誤 %s 已升級成自動檢查" % name,
                         "錯誤 %s %s，%s" % (name, why, message), field + ".upgraded_to_check",
                         "新增一個會擋下這個錯誤的測試或檢查，再填 `upgraded_to_check: true` 與檔案路徑")
        else:
            report.check(gate, "G4-04", not upgraded or exists, "錯誤 %s 第一次發生，留紀錄即可" % name,
                         "錯誤 %s 宣稱已升級，但檢查檔 %s 不存在、是空的，或只是說明文件" % (name, show(ref)),
                         field + ".new_check_or_test_ref", "填真實存在的檔案，或把 `upgraded_to_check` 改回 false")


# ---------- 主流程與輸出 ----------

def run(repo_root, pr_dir, config_path=None, mode="auto", changed_files=None,
        handoff_issue_data=None, head_branch=None, pr_number=None, base_data=None):
    started = time.time()
    repo_root, pr_dir = Path(repo_root), Path(pr_dir)
    config, notes = None, []
    if config_path is None and (repo_root / "project-gate.json").exists():
        config_path = repo_root / "project-gate.json"
    config_name = Path(os.path.relpath(str(config_path or repo_root / "project-gate.json"), str(repo_root))).as_posix()
    # changes/* 代表每張改動用自己的資料夾，要先找出是哪一個；其他寫法照原本的固定位置。
    top = path_name(pr_dir.parent, repo_root) if pr_dir.name == "*" else None
    if top:
        pr_dir = pr_dir.parent / (only_folder(base_data) or PLACEHOLDER)
    try:
        folder = pr_dir.resolve().relative_to(repo_root.resolve()).as_posix() + "/"
    except ValueError:
        folder = ""
    report = Report(folder, config_name)
    if config_path is not None:
        config = load_json(report, "META", "META-00", Path(config_path), "專案設定", path_name(config_path, repo_root))
        problem = settings_problem(config or {})
        if problem:
            report.check("META", "META-00", False, "", "專案設定的格式不對：" + problem[1], Path(config_path).name,
                         "依說明文件修正設定的格式", [(path_name(config_path, repo_root), problem[0])])
    base_config = check_base(report, base_data, config_name, notes)
    # 有檔案但讀不懂，是壞掉不是拿掉，META-00 已經講了。
    readable = config is not None
    removed = not readable and not (config_path is not None and os.path.lexists(str(config_path)))
    config = config or {}
    if as_dict(base_data).get("status") == "ok":
        check_links(report, config_name, config, [n for n in as_list(base_data.get("links")) if is_text(n)])
    own = check_folder(report, base_data, top, head_branch) if top else None
    meta = None
    if own or not top:
        meta = load_json(report, "META", "META-01", pr_dir / "change-meta.json", "改動分級")
    if own and meta is not None:
        report.check("META", "META-16", meta.get("change_id") == own, "資料夾名稱和這張的代號相同",
                     "資料夾叫 `%s`，裡面的代號卻是 %s；兩個要一樣，才不會拿別張的交件檔來用" % (own, show(meta.get("change_id"))),
                     "change_id", "確認這是為這張改動填的內容，再把資料夾名稱與每個檔的 `change_id` 改成同一個新代號")
    actual_mode = decide_mode(report, meta, mode)
    strict, changes = None, []
    if changed_files is not None:
        # 兩個版本取聯集：新增的立刻算，刪掉的不算數。
        standards = {n: "執行四關檢查的流程檔" for n in as_list(as_dict(base_data).get("gate_workflows")) if is_text(n)}
        standards.update(standard_paths(config_name, base_config))
        standards.update(standard_paths(config_name, config))
        labels = [(n, next((label for p, label in standards.items() if covers(p, n)), None)) for n in changed_files]
        touched = [(n, label) for n, label in labels if label]
        strict = strict_files(changed_files, listed_paths(base_config) | listed_paths(config), touched)
        if readable or removed:
            changes = describe_standard_change(config if readable else None, base_config, touched, config_name)
        changes += describe_rule_change(base_data, config_name)
        if actual_mode:
            check_changed_files(report, changed_files, actual_mode, strict, way_back(base_data))
    if actual_mode == "minor":
        card = load_json(report, "MINOR", "MINOR-01", pr_dir / "short-card.json", "小改動短卡")
        check_change_id(report, meta, {"short-card.json": card})
        if card is not None:
            check_minor(report, card)
        check_markers(report, "MINOR", "MINOR-06", {"change-meta.json": meta, "short-card.json": card})
    elif actual_mode == "major":
        check_handoff_issue(report, meta, handoff_issue_data, head_branch, pr_number)
        data = {gate: load_json(report, gate, gate.replace("GATE", "G") + "-00", pr_dir / name, GATE_NAMES[gate])
                for gate, name in GATE_FILES.items()}
        artifacts = {name: data[gate] for gate, name in GATE_FILES.items()}
        check_change_id(report, meta, artifacts)
        if data["GATE1"] is not None:
            check_gate1(report, data["GATE1"])
        if data["GATE2"] is not None:
            check_gate2(report, data["GATE2"], data["GATE1"] or {}, repo_root, config)
        check_markers(report, "GATE2", "G2-09", dict(artifacts, **{"change-meta.json": meta}))
        if data["GATE3"] is not None:
            check_gate3(report, data["GATE3"])
        if data["GATE4"] is not None:
            path = config.get("error_history_path")
            check_gate4(report, data["GATE4"], repo_root, config, base_data, notes,
                        changes if top or (isinstance(path, str) and path.endswith("/")) else None)
    sheet = sheet_state(pr_dir, folder, changed_files, actual_mode)
    folders = as_dict(as_dict(base_data).get("change_folders"))
    if top and own is None and (not folders or as_dict(base_data).get("status") == "merge_group"
                                or any(folders.get(key) for key in ("added", "shared_touched", "clash"))):
        sheet["state"] = "unclear"  # 有交件檔，只是看不出是哪一份；原因由 META-14 說明
    failed = [c for c in report.checks if not c["passed"]]
    return {
        "result": "PASS" if report.passed else "FAIL",
        "mode": actual_mode or "unknown",
        "total_checks": len(report.checks),
        "failed_checks": len(failed),
        "duration_ms": int((time.time() - started) * 1000),
        "known_limitations": [GREEN_NOTE, MODEL_LIMIT_NOTE],
        "notes": notes,
        "standard_changes": changes,
        "sheet": dict(sheet, top=top, reserved=[n for n in as_list(folders.get("reserved")) if is_text(n)], no_folder=top is not None and own is None,
                      strict_files=strict,
                      way_back=way_back(base_data), project_templates=(repo_root / "changes/templates").is_dir()),
        "checks": report.checks,
    }


def explain_terms(text):
    """名詞第一次出現時接一句說明；`…` 裡面是使用者寫的內容或檔名，不動。"""
    parts = re.split(r"(`[^`]*`)", text)
    for term, meaning in GLOSSARY.items():
        for index in range(0, len(parts), 2):
            if term in parts[index]:
                parts[index] = parts[index].replace(term, "%s（%s）" % (term, meaning), 1)
                break
    return "".join(parts)


def sheet_guide(sheet, checks):
    """檢查表不是這張的：只講這一張要做什麼，不講上一張的內容。"""
    folder, strict = sheet["folder"], sheet["strict_files"]
    rules = {c["rule_id"] for c in checks}

    def item(mode, name):
        text = FILE_HELP.get(name) or ("`change_id` 填這張的新代號、`mode` 填 `%s`" % mode)
        if name == META_FILE and mode == "major":
            text += "、`handoff_issue` 填這張改動自己的議題（GitHub 上的討論單）編號"
        return "     - `%s`：%s%s" % (folder + name, text, "（這張已經更新過）" if name in sheet["updated"] else "")

    lines = ["", "### 這張要做的事", "1. 先判斷是哪一種：",
             "   - **小改動**：只改文字或樣式，沒有動到必須嚴審的檔，也不牽涉新流程、商業價值或很難回頭的決定。",
             "   - **大改動**：其他全部都算。不確定就當大改動。"]
    if strict:
        lines.append("   - 這張動到了必須嚴審的檔：%s，所以是大改動。如果是不小心改到，就把它%s。%s"
                     % (name_files(strict), sheet["way_back"], "（規則 META-05）" if "META-05" in rules else ""))
    elif strict is not None and "META-12" not in rules:
        lines.append("   - 這張目前沒有動到必須嚴審的檔，所以看上面的條件決定。")
    if sheet["top"]:
        lines.append("2. 新增這張自己的資料夾 `%s`，再照大小填好這些檔（`%s` 換成你取的代號，用英文、數字、`-`、`_`）："
                     % (folder, PLACEHOLDER))
    else:
        lines.append("2. 照大小填好這些檔：")
    for mode, label in (("minor", "小改動填 2 個"), ("major", "大改動填 5 個")):
        lines.append("   - **%s**：" % label)
        lines += [item(mode, name) for name in SHEET_FILES[mode]]
    where = "專案的 `changes/templates/`" if sheet["project_templates"] else "四關引擎的 `templates/`"
    return lines + ["3. 每個檔的 `change_id` 都填同一個新代號，推送到同一個分支，就會自動重新檢查。空白範本在%s。" % where]


def opening(result, bad):
    """標題後面的第一段：先講結論與下一步。"""
    sheet, codes = result["sheet"], {c["rule_id"] for c in bad}
    size = {"minor": "小改動", "major": "大改動"}.get(result["mode"])
    if result["result"] == "PASS":
        return ["%s，%d 項檢查全部通過。" % (size, result["total_checks"]), "", "> " + GREEN_NOTE]
    folder, stale, updated = sheet["folder"], sheet["stale"], sheet["updated"]
    code = "（規則 %s）" % ("META-14" if sheet["no_folder"] else "META-04" if "META-04" in codes else "META-01" if "META-01" in codes else "META-02")
    if sheet["state"] == "previous":
        text = ("`%s` 裡面的交件檔是之前那張改動留下來的，不能拿來檢查這張。上一張寫的東西不用修，直接用這張的內容蓋掉就好。" % folder)
        if updated:
            text = ("這張只更新了 %s；`%s` 還是之前那張改動留下來的，所以看不出這張是大改動還是小改動。"
                    % ("、".join("`%s`" % n for n in updated), folder + META_FILE))
        return ["**這是上一張的檢查表，這張還沒填%s。**" % ("完" if updated else ""), "", text + code] + sheet_guide(sheet, bad)
    if sheet["state"] == "missing":
        text = "這張要附交件檔，放在 `%s`；目前找不到 `%s`。" % (folder, folder + META_FILE)
        if sheet["reserved"]:
            text += "%s 是保留給範本或錯誤歷史的，不能當交件資料夾。" % quoted(sheet["reserved"])
        if "META-15" in codes:
            text += "如果這張是按 Revert 退回之前的改動，先看下面「改動分級」那一段怎麼把紀錄補回來。"
        return ["**這張還沒有檢查表。**", "", text + code] + sheet_guide(sheet, bad)
    if sheet["state"] == "partial":
        old = len(stale) - len(sheet["absent"])
        counts = (["有 %d 個檔還是上一張的" % old] if old else []) + (["有 %d 個檔還沒有新增" % len(sheet["absent"])] if sheet["absent"] else [])
        lines = ["**這張的檢查表還沒填完，%s。**" % "，".join(counts), "", "這張是%s，還要填好這些交件檔：" % size]
        lines += ["- `%s`：%s。要寫：%s" % (folder + n, "還沒有這個檔，要新增" if n in sheet["absent"] else "還是上一張的內容，要改成這張的",
                                        FILE_HELP[n]) for n in stale]
        return lines + ["", "`change_id` 要跟 `%s` 填的一樣，填好後推送到同一個分支，會自動重新檢查。%s" % (folder + META_FILE, code)]
    return ["%s，%d 項檢查中有 %d 項沒過。修好下列項目後推送到同一個分支，會自動重新檢查。"
            % (size or "還看不出是大改動還是小改動", result["total_checks"], result["failed_checks"])]


def about_this_change(check, sheet):
    """檢查表是舊的時候，舊內容裡的問題與這張無關，不列出來。"""
    if sheet["state"] in ("current", "unclear"):
        return True
    if sheet["state"] == "partial":
        # META-04 與還沒填的檔，開頭已經講了。
        return check["rule_id"] != "META-04" and not all(
            p["file"] in {sheet["folder"] + n for n in sheet["stale"]} for p in check["where"])
    own = ("META-15", "META-16", "META-17") + (() if sheet["no_folder"] else ("META-14",))
    return check["rule_id"] in ("META-00", "META-12", "META-13", "G4-00H") + own


def show_place(place):
    cell = " 的 " + show(place["field"], 200) if place["field"] else "（整個資料夾）" if place["file"].endswith("/") else "（整個檔案）"
    return show(place["file"], 200) + cell


def to_markdown(result):
    sheet = result["sheet"]
    bad = [c for c in result["checks"] if not c["passed"]]
    shown = [c for c in bad if about_this_change(c, sheet)]
    lines = ["## 四關檢查：%s" % ("通過" if result["result"] == "PASS" else "未通過"), ""] + opening(result, bad)
    if result["standard_changes"]:
        lines += ["", "### 檢查標準有變動", "這次改動了檢查標準，請負責核准的人特別確認："]
        lines += ["- " + line for line in result["standard_changes"]]
    for gate, title in GATE_NAMES.items():
        items = [c for c in shown if c["gate"] == gate]
        ran = any(c["gate"] == gate for c in result["checks"])
        if items:
            lines += ["", "### %s：%d 項沒過" % (title, len(items))]
        elif ran and sheet["state"] in ("current", "partial", "unclear"):
            waiting = any(c["gate"] == gate for c in bad) or {"MINOR": CARD_FILE, **GATE_FILES}.get(gate) in sheet["stale"]
            if waiting and gate == "META":  # 只剩「還沒填完」，開頭講過了
                continue
            lines += ["", "### %s：%s" % (title, "檢查表填好後再檢查" if waiting else "通過")]
        for number, c in enumerate(items, 1):
            details = ["   - 位置：" + "、".join(show_place(p) for p in c["where"][:8])]
            details += ["   - " + ("修法：" if not i else "") + step for i, step in enumerate(c["how_to_fix"].split("\n")) if step]
            lines += ["%d. **%s**" % (number, c["reason"])] + details
            lines[-1] += "（規則 %s）" % c["rule_id"]
    if result["notes"]:
        lines += ["", "### 這次怎麼比對"] + ["- " + note for note in result["notes"]]
    if result["mode"] == "major" and sheet["state"] in ("current", "partial"):
        lines += ["", "> " + MODEL_LIMIT_NOTE]
    return explain_terms("\n".join(lines) + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description="四道硬關卡驗證器")
    parser.add_argument("--repo-root", required=True)
    parser.add_argument("--pr-dir", required=True)
    parser.add_argument("--config")
    parser.add_argument("--mode", choices=("auto", "minor", "major"), default="auto")
    parser.add_argument("--changed-files", help="文字檔，每行一個這次改動的檔案路徑（相對於 repo）")
    parser.add_argument("--handoff-issue-json", help="交接議題的內容（JSON 檔）；沒給就只檢查有沒有填議題")
    parser.add_argument("--head-branch", help="這次 PR 的分支名稱")
    parser.add_argument("--pr-number", help="這次 PR 的編號")
    parser.add_argument("--base-config-json", help="fetch_base_config.py 從目標分支讀出的檢查標準；沒給就不比對目標分支")
    parser.add_argument("--json-out")
    parser.add_argument("--md-out")
    args = parser.parse_args(argv)
    changed = None
    if args.changed_files:
        changed = parse_changed_files(Path(args.changed_files).read_bytes().decode("utf-8", "replace"))

    def supplied(path):
        """沒指定回傳 None；指定了卻讀不到回傳空的，讓後面的規則擋下。"""
        if not path:
            return None
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (ValueError, OSError):
            return {}
        return {} if data is None else data

    result = run(args.repo_root, args.pr_dir, args.config, args.mode, changed,
                 supplied(args.handoff_issue_json), args.head_branch, args.pr_number, supplied(args.base_config_json))
    markdown = to_markdown(result)
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.md_out:
        Path(args.md_out).write_text(markdown, encoding="utf-8")
    print(markdown)
    return 0 if result["result"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
