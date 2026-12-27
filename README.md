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
permissions:
  contents: read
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

## 本機執行

```bash
python3 engine/verify_gates.py --repo-root <專案> --pr-dir <專案>/changes/current
python3 engine/weekly_antirot.py --ledgers-dir <帳本資料夾> --md-out out.md --json-out out.json
python3 engine/scan_leaks.py --root . --check-git-log
python3 -m unittest discover -s tests
```

只需要 Python 3.9 以上，不用安裝套件。

## 已知限制

- 只能核對檔案宣告的模型名稱，無法證明實際是哪個模型執行。
- CEO 核准、盲審原文等內容只能檢查有沒有填、格式對不對，無法判斷真假。
- 專案設定、錯誤歷史與流程檔也在 PR 內，有寫入權限的人改得掉；要防這點，需在 GitHub 設定分支保護與指定審查者。
- 共用流程用到的 `$/` 引用語法不支援 GitHub Enterprise Server。
