"""報告是寫給不懂工程、也沒看過這套流程的人看的：這裡用實際輸出比對，不只看規則代號。"""
import copy
import re
import unittest
from unittest import mock

import test_base_config as flow
import test_engine as base
import test_exception_scenarios as scenarios

import verify_gates as vg

FOLDER = scenarios.FOLDER
OLD_CARD = "上一張議題的接力卡，早就沒人更新"
CODE = re.compile(r"（規則 [A-Z0-9]+-[A-Za-z0-9_-]+）")
# 報告裡會用到的詞，第一次出現時要接著一句說明。
TERMS = ("交件檔", "接力卡")


def first_sentence(report):
    """標題後面的第一句話。"""
    lines = [line for line in report.splitlines()[1:] if line.strip()]
    return lines[0].strip("*").split("。")[0]


def problems(report):
    """把報告裡每一條沒過的項目切開。"""
    blocks, current = [], None
    for line in report.splitlines():
        if re.match(r"\d+\. \*\*", line):
            current = [line]
            blocks.append(current)
        elif current is not None and line.startswith("   "):
            current.append(line)
        else:
            current = None
    return ["\n".join(block) for block in blocks]


class StaleSheetTests(flow.FlowCase):
    """目標分支上留著上一張已經合併的檢查表，這張沒有更新它。"""
    fill = staticmethod(scenarios.fill_major)

    def prepare(self):
        self.fill(self.repo, "c-0")

    def setUp(self):
        super().setUp()
        self.branch()

    def assert_guide(self):
        """要說怎麼判斷大小，並列出兩種各要填哪些檔。"""
        small, big = self.report.split("小改動填 2 個", 1)[1].split("大改動填 5 個", 1)
        big = big.split("\n3. ", 1)[0]
        self.assertEqual(re.findall(r"- `([^`]+\.json)`", small), scenarios.MINOR_FILES)
        self.assertEqual(re.findall(r"- `([^`]+\.json)`", big), scenarios.MAJOR_FILES)
        for phrase in ("只改文字或樣式", "不確定就當大改動"):
            self.assertIn(phrase, self.report)

    def test_untouched_sheet_of_the_last_change(self):
        self.put("README.md", "改一個字")
        with mock.patch.object(flow, "ISSUE_BODY", OLD_CARD):
            result = self.check()
        self.assert_only(result, "META-04", "META-10")
        self.assertEqual(first_sentence(self.report), "這是上一張的檢查表，這張還沒填")
        self.assert_guide()
        # 上一張的關卡結果、接力卡與議題，都跟這一張無關
        for wrong in ("：通過", "接力卡", "交接議題", "META-10", "議題頂樓", "第 1 關", "項檢查"):
            self.assertNotIn(wrong, self.report)
        self.assertIn("沒有動到必須嚴審的檔", self.report)

    def test_strict_file_decides_the_size(self):
        self.put("src/loan.py", "days = 21\n")
        self.check()
        self.assertEqual(first_sentence(self.report), "這是上一張的檢查表，這張還沒填")
        self.assert_guide()
        self.assertRegex(self.report, r"`src/loan\.py`[^\n]*所以是大改動")
        self.assertIn("還原", self.report)
        self.assertNotIn("：通過", self.report)

    def test_only_the_file_name_is_quoted(self):
        """反引號裡只能是檔名；說明文字包進去，照著複製就找不到檔案。"""
        self.patch(project_name="新名稱")
        self.put("src/loan.py", "days = 21\n")
        self.check()
        line = next(x for x in self.report.splitlines() if "所以是大改動" in x)
        self.assertIn("`project-gate.json`（專案設定檔）、`src/loan.py`", line)

    def test_only_some_files_updated(self):
        scenarios.fill_major(self.repo, "c-1")
        self.git("checkout", "-q", "main", "--", scenarios.MAJOR_FILES[3])
        result = self.check()
        self.assert_only(result, "META-04", "META-07")
        self.assertEqual(first_sentence(self.report), "這張的檢查表還沒填完，有 1 個檔還是上一張的")
        self.assertRegex(self.report, r"- `%s`[^\n]*上一張" % re.escape(scenarios.MAJOR_FILES[3]))
        self.assertNotRegex(self.report, r"第 3 關[^\n]*通過")
        self.assertRegex(self.report, r"第 2 關[^\n]*通過")

    def test_file_that_never_existed_is_not_called_old(self):
        for name in scenarios.MAJOR_FILES:
            (self.repo / name).unlink()
        self.commit("clean")
        self.git("branch", "-f", "main")
        self.put(scenarios.MINOR_FILES[0], {"change_id": "c-1", "mode": "minor"})
        self.assert_only(self.check(), "META-04", "MINOR-01")
        self.assertEqual(first_sentence(self.report), "這張的檢查表還沒填完，有 1 個檔還沒有新增")
        self.assertNotIn("上一張", self.report)

    def test_no_sheet_at_all(self):
        for name in scenarios.MAJOR_FILES:
            (self.repo / name).unlink()
        self.assert_only(self.check(), "META-01")
        self.assertEqual(first_sentence(self.report), "這張還沒有檢查表")
        self.assert_guide()

    def test_first_page_mentions_only_this_change(self):
        """檢查表是舊的，但這張真的弄壞的東西還是要講。"""
        self.put("project-gate.json", "{壞掉")
        result = self.check()
        self.assertIn("META-00", scenarios.failed(result))
        self.assertEqual(first_sentence(self.report), "這是上一張的檢查表，這張還沒填")
        self.assertEqual(len(problems(self.report)), 1, self.report)
        self.assertIn("project-gate.json", problems(self.report)[0])


class StaleMinorSheetTests(StaleSheetTests):
    """上一張是小改動時也一樣。"""
    fill = staticmethod(scenarios.fill_minor)

    def test_untouched_sheet_of_the_last_change(self):
        self.put("README.md", "改一個字")
        self.assert_only(self.check(), "META-04")
        self.assertEqual(first_sentence(self.report), "這是上一張的檢查表，這張還沒填")
        self.assert_guide()
        self.assertNotIn("：通過", self.report)

    def test_half_filled_small_change_is_not_called_passed(self):
        """短卡還是上一張的：開頭說還沒填，下面就不可以又說短卡通過。"""
        self.put(scenarios.MINOR_FILES[0], {"change_id": "c-1", "mode": "minor"})
        self.assert_only(self.check(), "META-04", "META-07")
        self.assertIn("還沒填完", first_sentence(self.report))
        self.assertIn("### 小改動短卡：檢查表填好後再檢查", self.report)
        self.assertNotIn("小改動短卡：通過", self.report)

    test_only_some_files_updated = test_file_that_never_existed_is_not_called_old = test_no_sheet_at_all = None


class RemovedItemTests(flow.FlowCase):
    def setUp(self):
        super().setUp()
        self.branch()

    def test_removed_items_are_named_for_both_sizes(self):
        cases = (({"major_only_paths": ["src/"]}, "你把清單裡的 `billing/fees.py` 拿掉了", "major_only_paths"),
                 ({"must_cite": []}, "你把清單裡的 `knowledge/rules.md` 拿掉了", "must_cite"),
                 ({"major_only_paths": None}, "你把清單裡的 `src/`、`billing/fees.py` 拿掉了", "major_only_paths"),
                 ({"error_history_path": None}, "你把 `changes/error-history.json` 拿掉了", "error_history_path"))
        for size in (self.minor, self.major):
            for changes, phrase, key in cases:
                with self.subTest(size=size.__name__, key=key, changes=changes):
                    self.patch()
                    scenarios.fill_major(self.repo)
                    self.patch(**changes)
                    if size is self.minor:
                        scenarios.fill_minor(self.repo)
                    self.assert_only(self.check(), *(["META-05"] if size is self.minor else []))
                    line = next((x for x in self.report.splitlines() if phrase in x), "")
                    self.assertIn("`%s`" % key, line, self.report)
                    self.assertIn("`project-gate.json`", line)
                    self.assertIn("加回去", line)

    def test_stale_sheet_still_says_what_was_removed(self):
        self.patch(major_only_paths=["src/"])
        self.check()
        self.assertIn("你把清單裡的 `billing/fees.py` 拿掉了", self.report)

    def test_deleted_settings_file(self):
        (self.repo / "project-gate.json").unlink()
        self.minor()
        self.assertIn("你把整份設定檔 `project-gate.json` 拿掉了", self.report)

    def test_same_item_written_differently_is_not_removed(self):
        self.patch(major_only_paths=["./src/", "billing//fees.py", "docs/"])
        self.assert_only(self.major())
        self.assertNotIn("拿掉了", self.report)


class StrictFileTests(flow.FlowCase):
    def setUp(self):
        super().setUp()
        self.branch()

    def test_two_ways_out(self):
        self.put("billing/fees.py", "fee = 0\n")
        self.assert_only(self.minor(), "META-05")
        block, = problems(self.report)
        self.assertIn("`billing/fees.py`", block)
        self.assertIn("二選一", block)
        big, back = [line for line in block.splitlines() if "甲、" in line or "乙、" in line]
        self.assertIn("改成 `major`", big)
        for name in scenarios.MAJOR_FILES:
            self.assertIn(name.replace(FOLDER, ""), big)
        self.assertIn("不小心", back)
        self.assertIn("還原", back)
        self.assertIn("`git checkout origin/main -- 檔案路徑`", back)

    def test_going_back_really_works(self):
        self.put("billing/fees.py", "fee = 0\n")
        self.assert_only(self.minor(), "META-05")
        self.git("checkout", "main", "--", "billing/fees.py")
        self.assert_only(self.minor())


class WhereTests(base.GateCase):
    """每一條沒過的都要寫：哪個檔、哪一格，規則代號放在最後面。"""

    def assert_located(self, result):
        report = vg.to_markdown(result)
        bad = [c for c in result["checks"] if not c["passed"]]
        blocks = problems(report)
        self.assertEqual(len(blocks), len(bad), report)
        for check in bad:
            self.assertTrue(check["where"], check)
            for place in check["where"]:
                self.assertTrue(place["file"], check)
        for block in blocks:
            self.assertRegex(block, r"   - 位置：`[^`]+`(?: 的 `[^`]+`|（整個檔案）|（最上面那一則）)")
            self.assertEqual(len(CODE.findall(block)), 1, block)
            self.assertRegex(block, CODE.pattern + r"$")
        self.assertEqual(len(CODE.findall(report)), len(blocks), report)
        return report

    def test_every_field_rule(self):
        for gate, path, value, rule in base.FieldRuleTests.CASES:
            with self.subTest(path=path, rule=rule):
                original = copy.deepcopy(self.gates)
                base.put(self.gates[gate], path, copy.deepcopy(value) if value is not base.DROP else base.DROP)
                result = self.major()
                self.assert_located(result)
                hit = next(c for c in result["checks"] if c["rule_id"] == rule and not c["passed"])
                self.assertEqual(hit["where"][0]["file"], scenarios.MAJOR_FILES[gate + 1])
                self.assertTrue(hit["where"][0]["field"], hit)
                self.gates = original

    def test_markers_name_each_file(self):
        self.gates[0]["business_problem"] = "待確認"
        self.gates[2]["senior_pm_perspective"] = "TBD"
        self.assert_located(self.major())
        hit = next(c for c in self.major()["checks"] if c["rule_id"] == "G2-09")
        self.assertEqual([(p["file"], p["field"]) for p in hit["where"]],
                         [(scenarios.MAJOR_FILES[1], "business_problem"), (scenarios.MAJOR_FILES[3], "senior_pm_perspective")])

    def test_issue_problems_point_to_the_issue(self):
        body = base.CARD_BODY.replace("- 內容 5", "")
        report = self.assert_located(self.major(handoff_issue_data=base.issue(body=body), head_branch="feat/a"))
        self.assertIn("議題 #1", report)
        self.assertIn("`未完成項目與下一步`", report)

    def test_other_rules(self):
        cards = [FOLDER + "change-meta.json", FOLDER + "short-card.json"]
        config = self.repo / "project-gate.json"
        for content in ("{壞掉", "[]", '{"mode": "tiny"}'):
            (self.pr / "change-meta.json").write_text(content, encoding="utf-8")
            self.assert_located(vg.run(self.repo, self.pr))
        self.assert_located(self.minor({"touches_ceo_risks": True, "change_id": "c-0", "author_model": ""}))
        (self.pr / "short-card.json").unlink()
        self.assert_located(vg.run(self.repo, self.pr))
        self.assert_located(self.major({"handoff_issue": "", "change_id": ""}))
        self.assert_located(self.major(mode="minor"))
        self.assert_located(self.major(handoff_issue_data={"status": "error"}))
        for data in ({"status": "error"}, {"status": "not_pull_request"}):
            self.assert_located(self.minor(changed_files=cards, base_data=data))
        for content in ("{壞掉", "[]", '{"must_cite": 3}', '{"error_history_path": 3}', '{"error_history_path": "../x"}',
                        '{"error_history_path": "changes/none.json"}', '{"error_history_path": "changes"}',
                        '{"must_cite": ["knowledge/other.md"]}'):
            with self.subTest(content=content):
                config.write_text(content, encoding="utf-8")
                self.assert_located(self.major())
        config.write_text('{"major_only_paths": ["alias/"]}', encoding="utf-8")
        good = {"status": "ok", "target": {"state": "missing"}, "previous": {"state": "missing"}, "links": ["alias"]}
        result = self.minor(changed_files=cards + ["alias/x"], base_data=good)
        self.assertEqual(self.failed(result), {"META-05", "META-13"})
        self.assert_located(result)


class WordingTests(base.GateCase):
    def test_terms_are_explained_once_at_first_use(self):
        reports = [vg.to_markdown(r) for r in (
            self.minor(), self.major(), self.major(handoff_issue_data=base.issue(body="")),
            self.minor(changed_files=[]), self.minor(changed_files=["changes/current/change-meta.json"]),
            self.minor({"touches_ceo_risks": True}), self.minor({"change_id": "c-0"}))]
        for term in TERMS:
            used = [r for r in reports if term in r]
            self.assertTrue(used, term)
            for report in used:
                first, rest = report.split(term, 1)[1][:1], report.split(term, 1)[1]
                self.assertEqual(first, "（", report)
                self.assertNotIn(term + "（", rest)

    def test_user_text_is_not_rewritten(self):
        self.gates[0]["p1_success"]["primary_metric"] = "交件檔與接力卡"
        self.assertIn("`交件檔與接力卡`", vg.to_markdown(self.major()))


if __name__ == "__main__":
    unittest.main()
