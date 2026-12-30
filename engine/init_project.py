#!/usr/bin/env python3
"""新專案一次裝好四關把關：只產生專案自己的設定與範本，不複製引擎程式。

用法：
  python3 engine/init_project.py --target <dir> --project-name <name>
      --engine-repo <owner/repo> --engine-sha <40 碼 SHA>
      [--method spec-first|prototype-first] [--force]

結束碼：0 = 完成，1 = 沒有寫入任何檔案（參數不對或會覆蓋既有檔案）。
"""
import argparse
import json
import re
import sys
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"

METHODS = {
    "spec-first": ("先寫規格", "先寫目標與規格，再實作。適合規則多、改錯代價高的需求。"),
    "prototype-first": ("先做原型", "先寫目標，再做可以點的原型，用原型的發現補完規格。適合畫面與操作還說不清楚的需求。"),
}

GATES_YML = """name: 四關檢查

on:
  pull_request:
    branches: [main]
    # edited：換目標分支時要重跑，否則綠燈是跟別的分支比出來的。
    types: [opened, synchronize, reopened, edited]

permissions:
  contents: read
  issues: read
  pull-requests: write

jobs:
  gates:
    # 升級引擎時，下面兩處版本要一起改成同一個完整 SHA。
    uses: @REPO@/.github/workflows/four-gates-check.yml@@SHA@
    with:
      engine_ref: @SHA@
      # 交件位置由目標分支的 project-gate.json 決定。
      pr_dir: changes/current

  regression-tests:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0
        with:
          persist-credentials: false
      - run: python3 -m unittest discover -s tests -v
"""

AGENTS_MD = """# @NAME@

這個 repo 可以單獨使用：改檔、填交件、推分支、開 PR，GitHub Actions 就會執行四關檢查，並把結果留言在 PR。檢查引擎在另一個 repo，不需要下載。

## 做事順序

這個專案採用「@METHOD@」：@METHOD_TEXT@要換做法時，改 `project-gate.json` 的 `work_method` 與這一段，過關標準不變。

1. 讀 `knowledge/domain-glossary.md` 與 `knowledge/business-rules.md`。規則以後者為準，要改規則先改它。
2. 第一次接線的改動以目標分支原本的位置交件（預設 `changes/current/`）；設定合併後，判斷大小，替每張改動取一個新代號（英文、數字、`-`、`_`），新增同名的資料夾 `changes/<代號>/`，再把 `changes/templates/` 需要的檔案複製進去。別張的資料夾是歷史紀錄，不能改、不能刪、不能搬。`templates`、`current`、`error-history` 是保留名稱，不能當代號，只差大小寫也不行。
   - **小改動（minor）**：只改文字或樣式。填 `change-meta.json`、`short-card.json`。
   - **大改動（major）**：其他全部，包括動到 `project-gate.json` 的 `major_only_paths`。設定檔、必引知識檔、錯誤歷史檔與四關流程檔不論有沒有列進去，都算大改動。清單以目標分支的版本為準，在同一個 PR 刪掉不算數。填 `change-meta.json` 與四個 `gate*.json`。
3. 實作，執行 `python3 -m unittest discover -s tests`。
4. 推分支、開 PR 到 `main`，照「四關檢查」留言的「欄位」與「修法」修到通過。

要退回已合併的改動時，按 Revert 之後要把那張的紀錄資料夾還原回來，再新增自己的資料夾說明原因；報告會列出完整指令。退回的內容動到大改動的檔，就一樣走大改動。

## 填寫規則

沒做的事不可以填成做過。`true`、`PASS`、CEO 原話、盲審原文，都要真的發生才填。

- 大改動要填 `handoff_issue`，寫法見「換棒與交接」。
- 每個 PR 取一個新的 `change_id`，要和資料夾同名，每份交件都填同一個值。一個 PR 只能有一個交件資料夾。
- 主要指標要有數字與單位，並列出不能因此變差的數字。
- 沒問過的假設不可當成已決定；碰到新流程、商業價值或不可逆的改動，先取得 CEO 核准。
- 兩份知識檔都要引用並記下指紋（SHA-256）。知識檔一改，就要重新確認目標與方向，再更新指紋。
- 盲審由另一家模型執行；完成前維持 `raw_verdict: "PENDING"`，檢查會是紅燈，這是正常的。
- CEO 還沒抽查時，`ceo_spot_check_bugs_found` 填 `null`，不可填 0。

| 欄位 | 可填的值 |
| --- | --- |
| `mode` | `minor`、`major` |
| `owner`（風險負責人） | `bot`、`ceo` |
| `system_impact_table[].status` | `reuse`、`modify`、`unaffected` |
| `empirical_evidence[].status` | `verified`、`unverifiable_honestly_marked` |
| `drift_findings[].type` | `missing`、`extra`、`mismatch` |
| `drift_findings[].resolution_status` | `resolved` 才會過 |
| `raw_verdict` | `PASS` 才會過 |
| `reconciliation_table[].status` | `pass`、`honestly_limited` |
| `ceo_spot_check_status` | `pending`、`completed` |
| `errors[].category` | `P1`（目標）、`P2`（方向）、`P3`（知識）、`reporting`（匯報） |

## 犯過的錯

`changes/error-history/` 記錄過去的錯誤與次數，一筆一檔，檔名建議用「改動代號-錯誤代號.json」，內容是 `{"errors": [{"id": "錯誤代號", "occurrence_count": 1}]}`。同一個錯誤再犯就再加一個檔，次數會自動加總。累計 2 次，或一次就造成高損失，必須補一個真的會擋下它的測試。

這次的錯誤先填在 `gate4-error-shift-left.json`；PR 合併後，再把它加進歷史資料夾。同一個 PR 兩邊都寫會重複計算。改歷史要走大改動。

## 換棒與交接（30 萬內文規則）

一個工作視窗以 30 萬內文為上限。碰到任一情況，就收完手邊這一步，換一個新對話接手：

1. 跨大階段：對齊、規格原型、實作自測、獨立盲審、修補複驗、出報告。
2. 這一棒讀寫超過 15 到 20 個檔案，或連續超過 10 到 15 步。
3. 主對話完成大里程碑，或接近 25 到 30 萬內文。
4. 系統自動壓縮過對話。

每一棒結束都要推送分支（沒做完先開草稿 PR），並直接改寫議題頂樓的 7 欄接力卡，不要只留在留言。新對話只看頂樓就要能接手，不必重問背景。

大改動要在 `change-meta.json` 的 `handoff_issue` 填這個 repo 裡開著的議題（編號或網址）。檢查會讀議題頂樓，下列 7 欄缺一欄、留空、還有未查證的內容，或第 3 欄不是這次的分支與 PR，都會擋下。只改議題不會自動重跑檢查，改完要重跑一次或再推送。

```markdown
### 1. 目標與不可逆決定
（要做到什麼、數字目標、不能變差的數字；已經拍板不能改的決定）

### 2. 目前階段
（對齊／規格原型／實作自測／獨立盲審／修補複驗／出報告）

### 3. 分支與 PR 位置
（分支名稱、PR 編號與網址）

### 4. 已完成項目與證據
（做完什麼，附測試結果或連結）

### 5. 未完成項目與下一步
（照順序寫，下一個人看完就能動手）

### 6. 已踩過的坑與排除方案
（試過哪些不行、為什麼、改用什麼；沒有就寫「無」）

### 7. 現在等誰
（等誰做什麼）
```

## 給 CEO 的正式報告

- 用白話寫，先講重點與對工作的影響；每個時間點交一份獨立報告。
- 長報告用 `html-effectiveness` 製作，通過 `check_report.py` 才能交付。
- 圖用 `diagram-design` 畫，套用根目錄 `.diagram-design` 指定的風格，並通過 `verify_geometry.py` 與 `self_check.py --offline`。
- 環境裡沒有這兩套工具時，請協調者製作，不要交付沒檢查過的報告。
"""

CLAUDE_MD = """@AGENTS.md

## 推送前自己核對

1. `changes/<代號>/` 每份 JSON 的 `change_id` 都和資料夾同名，而且都在這次提交裡。
2. 固定選項只用 `AGENTS.md` 表格列出的值。
3. 知識檔指紋重新計算過，兩處一致。
4. 查過 `changes/error-history/`：同一個錯誤再犯，就先補測試。
5. 大改動已填 `handoff_issue`，議題頂樓的 7 欄接力卡是最新狀態。
6. 專案做法以 `project-gate.json` 的 `work_method` 為準；正式報告與圖表照 `AGENTS.md` 的標準。

## 什麼時候換新對話

以 30 萬內文為上限。跨大階段、讀寫超過 15 到 20 個檔案或連續超過 10 到 15 步、完成大里程碑或接近 25 到 30 萬內文、系統自動壓縮過對話，碰到任一項就換棒。先推送分支、更新議題頂樓的 7 欄接力卡（格式見 `AGENTS.md`），再停下來。
"""

GLOSSARY_MD = """# 名詞表

每個名詞只留一種說法。第一個需求開工前，先填這個需求會用到的名詞。

| 名詞 | 意思 | 不要跟什麼搞混 |
| --- | --- | --- |
"""

RULES_MD = """# 業務規則

這裡是規則的唯一正本。每條規則給一個代號，寫清楚條件、結果與例外；程式、畫面與測試都以這裡為準。

| 代號 | 規則 | 例外 | 來源與日期 |
| --- | --- | --- | --- |
"""

HISTORY_MD = """# 錯誤歷史

一筆一檔，兩張改動各加各的檔就不會衝突。檔名建議用「改動代號-錯誤代號.json」：

```json
{"errors": [{"id": "錯誤代號", "occurrence_count": 1}]}
```

同一個錯誤再犯，就再加一個檔；檢查時會把次數加總。這裡只能放 `.json` 檔與這份說明。
"""

SMOKE_TEST = '''"""起始測試：確認把關設定完整。加入功能後，請在 tests/ 補上功能自己的測試。"""
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class SmokeTests(unittest.TestCase):
    def test_gate_settings_point_to_real_files(self):
        config = json.loads((ROOT / "project-gate.json").read_text(encoding="utf-8"))
        for name in config["must_cite"] + [config["error_history_path"]]:
            self.assertTrue((ROOT / name).exists(), name)


if __name__ == "__main__":
    unittest.main()
'''


def to_json(data):
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def build_files(name, engine_repo, engine_sha, method):
    """回傳 {相對路徑: 內容}。"""
    title, text = METHODS[method]
    files = {
        "project-gate.json": to_json({
            "project_name": name,
            "per_change_folders": True,
            "knowledge_dir": "knowledge",
            "must_cite": ["knowledge/domain-glossary.md", "knowledge/business-rules.md"],
            "major_only_paths": ["knowledge/", "src/", ".github/", "project-gate.json",
                                 "changes/error-history/"],
            "error_history_path": "changes/error-history/",
            "work_method": method,
        }),
        ".github/workflows/gates.yml": GATES_YML.replace("@REPO@", engine_repo).replace("@SHA@", engine_sha),
        ".diagram-design": "profile: apple-editorial\n",
        "AGENTS.md": AGENTS_MD.replace("@METHOD_TEXT@", text).replace("@METHOD@", title).replace("@NAME@", name),
        "CLAUDE.md": CLAUDE_MD,
        "knowledge/domain-glossary.md": GLOSSARY_MD,
        "knowledge/business-rules.md": RULES_MD,
        "changes/error-history/README.md": HISTORY_MD,
        "tests/test_smoke.py": SMOKE_TEST,
    }
    for template in sorted(TEMPLATES.glob("*.json")):
        files["changes/templates/" + template.name] = template.read_text(encoding="utf-8")
    return files


def main(argv=None):
    parser = argparse.ArgumentParser(description="新專案一次裝好四關把關")
    parser.add_argument("--target", required=True)
    parser.add_argument("--project-name", required=True)
    parser.add_argument("--engine-repo", required=True)
    parser.add_argument("--engine-sha", required=True)
    parser.add_argument("--method", choices=sorted(METHODS), default="spec-first")
    parser.add_argument("--force", action="store_true", help="允許覆蓋既有的同名檔案")
    args = parser.parse_args(argv)

    def stop(message):
        print("沒有寫入任何檔案：" + message, file=sys.stderr)
        return 1

    name = args.project_name.strip()
    if not any(c.isalnum() for c in name) or not name.isprintable():
        return stop("--project-name 要是一行有內容的文字")
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", args.engine_repo):
        return stop("--engine-repo 要寫成 owner/repo")
    if not re.fullmatch(r"[0-9a-f]{40}", args.engine_sha):
        return stop("--engine-sha 要是 40 碼小寫的完整 commit SHA")
    target = Path(args.target)
    if target.exists() and not target.is_dir():
        return stop("--target 不是資料夾")
    files = build_files(name, args.engine_repo, args.engine_sha, args.method)
    existing = [path for path in files if (target / path).exists() or (target / path).is_symlink()]
    if existing and not args.force:
        return stop("已經有這些檔案：%s。確定要覆蓋才加 --force" % "、".join(existing))
    for path, content in files.items():
        (target / path).parent.mkdir(parents=True, exist_ok=True)
        (target / path).write_text(content, encoding="utf-8")
    print("完成：「%s」已產生 %d 個檔案，做法是「%s」。推上 GitHub 後，每個 PR 都會自動檢查。"
          % (name, len(files), METHODS[args.method][0]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
