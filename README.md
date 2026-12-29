# 四關引擎

AI 幫忙做事時，用四道自動關卡確認「目標講清楚、規格有根據、成品真的驗過、犯過的錯不再犯」。檢查在 GitHub Actions 上跑，電腦關機也能運作。

| 關卡 | 擋下什麼 |
| --- | --- |
| 第 1 關 目標與未知 | 空泛目標、沒有反向指標、碰到 CEO 風險卻沒有核准 |
| 第 2 關 規格與知識 | 未查證的前提；知識檔改了，舊的目標與方向卻沒重新確認 |
| 第 3 關 實證與盲審 | 自己審自己、盲審未完成、偏離項目沒解決 |
| 第 4 關 錯誤左移 | 重複或高損失的錯誤，沒有變成自動檢查 |

小改動（minor）只要一張短卡；一碰到 CEO 風險就必須改走四關（major）。

每份交件都要填同一個 `change_id`，而且要在這個 PR 裡更新過，不能沿用上一次的檔案。空白範本在 `templates/`。

**綠燈代表什麼：** 欄位齊全、格式與分級正確。**不代表**審查真的做過、核准真的是本人給的；那部分由人負責確認。

## 分層

1. 薄入口：`layer1-entry/`
2. 共用引擎：`engine/`、`actions/`、`.github/workflows/`
3. 方法轉接：`methods/`，先寫規格或先做原型都可以
4. 專案設定：放在各專案自己的 `project-gate.json`

## 新專案一次裝好

```bash
python3 engine/init_project.py --target <專案資料夾> --project-name <名稱> \
  --engine-repo <owner>/four-gates-engine --engine-sha <完整 SHA> [--method spec-first|prototype-first]
```

只產生專案自己的設定、範本、知識檔骨架與流程檔，不會複製引擎程式。已有同名檔案時會停下來，不會覆蓋；確定要覆蓋才加 `--force`。

## 接到既有專案

在專案新增 `.github/workflows/gates.yml`，兩處版本填同一個完整 commit SHA：

```yaml
on:
  pull_request:
    branches: [main]
    types: [opened, synchronize, reopened, edited]  # 換目標分支也要重跑
permissions:
  contents: read
  issues: read
  pull-requests: write
jobs:
  gates:
    uses: <owner>/four-gates-engine/.github/workflows/four-gates-check.yml@<完整 SHA>
    with:
      engine_ref: <完整 SHA>
```

引擎還是私有 repo 時，要在引擎的 Settings → Actions → General → Access 開放給同一位擁有者的其他 repo。不需要另外設定金鑰。

`project-gate.json` 可用欄位：

- `knowledge_dir`：引用的知識檔必須在這個資料夾內
- `must_cite`：大改動一定要引用的知識檔
- `major_only_paths`：動到這些路徑就不能走小改動；把檔案改名搬走也算動到
- `error_history_path`：跨 PR 的錯誤歷史檔。過去次數加上這次達 2 次，就必須變成自動檢查。這次的錯誤等 PR 合併後才寫進歷史，否則會重複計算

## 檢查標準不能由被檢查的改動自己決定

每次檢查都會先從目標分支讀出原本的標準，再和這個 PR 的版本比對：

- **必走大改動的清單取聯集。** 這個 PR 新增的路徑立刻算，刪掉的不算數，要等合併後才生效。
- **這些檔案一改就是大改動，不用自己列進清單：** 專案設定檔、`must_cite` 的檔案、錯誤歷史檔，以及執行四關檢查的流程檔。
- **過去的錯誤次數取較大的那個。** 同一個 PR 把歷史改少或換檔案，不會讓次數歸零。
- **大改動可以改標準，** 但報告會列出改了什麼、拿掉什麼，由負責核准的人確認。

| 情況 | 結果 |
| --- | --- |
| 目標分支還沒有設定檔（第一次接線） | 照這個 PR 的版本檢查，要走大改動，報告會寫明 |
| 目標分支的設定檔壞掉、是連結檔，或讀不到（規則 META-12） | 擋下。連修復它的 PR 也會擋，要由有權限的人先直接修好目標分支 |
| 不是由 `pull_request` 觸發，例如 `push`（規則 META-12） | 擋下，因為沒有目標分支可以比對 |
| 在合併佇列（`merge_group`）執行 | 不重新比對分級，以 PR 上的檢查為準 |

### 從舊版升級

`project-gate.json` 不用改，把 `gates.yml` 的兩處版本換成新的 SHA 即可。要留意三件事：

- 升級的 PR 會改到四關流程檔，所以要走大改動。
- 如果目標分支的設定有型別錯誤，例如把清單寫成一段文字，舊版會默默略過，新版會擋下。升級前先修好。
- 如果把四關接在 `push` 等其他觸發條件上，新版會擋下，請改成 `pull_request`。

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

| 規則 | 擋下什麼 |
| --- | --- |
| META-08 | 大改動沒填 `handoff_issue`，或格式不對、填成 PR 網址 |
| META-09 | 議題不存在、已關閉、其實是 PR、在別的 repo，或讀取失敗 |
| META-10 | 7 欄接力卡缺欄位、留空，或還有未查證的內容 |
| META-11 | 第 3 欄沒有這次的分支或 PR，等於沿用不相干的舊議題 |

小改動不需要議題。檢查程式本身不連網：雲端流程先讀好議題，再用 `--handoff-issue-json` 傳入；本機沒給這個檔案時，只檢查 META-08。

## 本機執行

```bash
python3 engine/verify_gates.py --repo-root <專案> --pr-dir <專案>/changes/current
python3 engine/weekly_antirot.py --ledgers-dir <帳本資料夾> --md-out out.md --json-out out.json
python3 engine/scan_leaks.py --root . --check-git-log
python3 -m unittest discover -s tests
```

只需要 Python 3.9 以上，不用安裝套件。

本機預設不會和目標分支比對，分級以 PR 上的檢查為準。想在本機先比對，先提交改動，再執行：

```bash
git diff --no-renames --name-only origin/main HEAD > changed.txt
python3 engine/fetch_base_config.py --repo-root <專案> --base origin/main --config project-gate.json --out base.json
python3 engine/verify_gates.py --repo-root <專案> --pr-dir <專案>/changes/current --changed-files changed.txt --base-config-json base.json
```

## 已知限制

- 只能核對檔案宣告的模型名稱，無法證明實際是哪個模型執行。
- CEO 核准、盲審原文、有沒有碰到 CEO 風險等內容，只能檢查有沒有填、格式對不對，無法判斷真假。綠燈不能取代人的確認。
- 分級清單已改以目標分支為準，但 `gates.yml` 本身仍由 PR 決定。有寫入權限的人可以刪掉它、讓它不執行、指到舊版或別人的引擎，這時新的檢查根本不會跑。要防這點，需在 GitHub 設定分支保護，把這項檢查列為必過，並指定 `.github/` 的審查者。
- 檢查只跟這個 PR 選的目標分支比。同一個版本若也對另一個標準較鬆的分支開 PR，兩邊會得到同名的檢查結果；報告會標明比對的是哪個分支，請確認是 `main`。
- 綠燈之後，目標分支的標準如果又變嚴，舊的綠燈不會自動失效。可在分支保護要求合併前先更新到最新。
- 清單裡的資料夾要以 `/` 結尾（例如 `src/`）；只寫 `src` 不會涵蓋裡面的檔案。
- 接力卡只能檢查欄位有沒有寫、有沒有對到這次的分支，無法判斷內容是否正確或夠不夠接手。
- 共用流程用到的 `$/` 引用語法不支援 GitHub Enterprise Server。
