"""兩張改動同時開，不可以互相衝突；也不可以因此多出繞過檢查的方法。

前半用真的 git 合併重現原本的衝突，再確認新做法不會；後半每一種繞法各一個測試。
"""
import json
import os
import shutil
import subprocess
from unittest import mock

import test_base_config as flow
import test_engine as base
import test_exception_scenarios as scenarios

import fetch_base_config
import verify_gates as vg

FIELDS = {"trigger_condition": "重複借閱", "root_cause": "沒檢查", "category": "P3", "occurrence_count": 1,
          "high_loss": False, "upgraded_to_check": False, "new_check_or_test_ref": ""}


class TwoChangesCase(flow.FlowCase):
    def fill(self, name, size="minor", change_id=None):
        """在 changes/<name>/ 填一份合格的檢查表；代號預設和資料夾同名。"""
        make = scenarios.fill_major if size == "major" else scenarios.fill_minor
        keep = self.repo / "keep-current"
        current = self.repo / "changes/current"
        if name != "current" and current.exists():
            current.rename(keep)
        make(self.repo, change_id or name)
        if name != "current":
            shutil.copytree(str(current), str(self.repo / "changes" / name), dirs_exist_ok=True)
            shutil.rmtree(str(current))
            if keep.exists():
                keep.rename(current)

    def sheet(self, name, top="changes"):
        """一份合格的小改動檢查表：{路徑: 內容}，只給 check_tree 用，不寫到磁碟。"""
        return {"%s/%s/%s" % (top, name, file): json.dumps(dict(data, change_id=name), ensure_ascii=False)
                for file, data in ((vg.META_FILE, {"mode": "minor"}), (vg.CARD_FILE, base.CARD))}

    def check_tree(self, files, **options):
        """直接在 git 裡組出這張改動的內容，不經過本機磁碟。

        macOS 與 Windows 的磁碟不分大小寫，changes/OLD-1 會寫進 changes/old-1；GitHub 上的 git 則分得出來。
        """
        index = dict(os.environ, GIT_INDEX_FILE=str(self.top / "tree-index"))

        def git(*args, text=None):
            return subprocess.run(["git", "-C", str(self.repo), "-c", "core.ignorecase=false", "-c", "user.name=t",
                                   "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"] + list(args), env=index,
                                  input=text and text.encode("utf-8"), check=True, capture_output=True).stdout.decode().strip()

        git("read-tree", "main")
        for name, text in files.items():
            git("update-index", "--add", "--cacheinfo", "100644,%s,%s" % (git("hash-object", "-w", "--stdin", text=text), name))
        tree = git("write-tree")
        head = git("commit-tree", tree, "-p", "main", "-m", "change")
        git("branch", "-f", "tree-merge", git("commit-tree", tree, "-p", "main", "-p", head, "-m", "merge"))
        return self.run_flow("tree-merge", **options)

    def start(self, branch, origin="main"):
        self.git("checkout", "-q", "-B", branch, origin)
        self.head = branch

    def merge(self, branch):
        """把分支併進 main，回傳衝突的檔案；有衝突就放棄這次合併。"""
        self.git("checkout", "-q", "main")
        done = subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
                               "-c", "commit.gpgsign=false", "merge", "-q", "--no-ff", "-m", "merge", branch],
                              capture_output=True)
        conflicts = self.git("diff", "--name-only", "--diff-filter=U").splitlines()
        if done.returncode:
            self.git("merge", "--abort")
        return conflicts


class OldLayoutConflictTests(TwoChangesCase):
    """重現問題：大家寫同一組檔，兩張同時開必定衝突。沒有改設定的專案仍然是這樣。"""

    def test_sheets_collide(self):
        for branch, source in (("feat/a", "docs/a.md"), ("feat/b", "docs/b.md")):
            self.start(branch)
            self.put(source, branch)
            self.fill("current", change_id=branch.replace("/", "-"))
            self.assert_only(self.check())
        self.assertEqual(self.merge("feat/a"), [])
        self.assertEqual(self.merge("feat/b"), scenarios.MINOR_FILES)

    def test_error_history_collides(self):
        for branch, name in (("feat/a", "E-A"), ("feat/b", "E-B")):
            self.start(branch)
            self.put("changes/error-history.json",
                     {"errors": [{"id": "E-1", "occurrence_count": 1}, {"id": name, "occurrence_count": 1}]})
            self.commit(name)
        self.assertEqual(self.merge("feat/a"), [])
        self.assertEqual(self.merge("feat/b"), ["changes/error-history.json"])


class OwnFolderCase(TwoChangesCase):
    """每張改動用自己的資料夾；目標分支上已經有一張合併過的大改動 old-1。"""
    pr_dir = "changes/*"
    config = dict(flow.CONFIG, error_history_path="changes/error-history/")
    OLD = "changes/old-1/"

    def prepare(self):
        self.put(flow.WORKFLOW, flow.GATES + "    with:\n      pr_dir: changes/*\n")
        (self.repo / "changes/error-history.json").unlink()
        self.put("changes/error-history/old-1-E-1.json", {"errors": [{"id": "E-1", "occurrence_count": 1}]})
        self.put("changes/error-history/README.md", "一筆一檔")
        self.put("changes/templates/change-meta.json", {"change_id": "", "mode": ""})
        self.fill("old-1", "major")

    def setUp(self):
        super().setUp()
        self.start("feat/a")

    def error(self, name, *ids):
        self.put("changes/%s/%s" % (name, vg.GATE_FILES["GATE4"]), {
            "change_id": name, "no_errors_confirmed": False, "errors": [dict(FIELDS, id=i) for i in ids]})


class ParallelTests(OwnFolderCase):
    def test_two_changes_do_not_touch_each_other(self):
        self.put("src/loan.py", "days = 21\n")
        self.fill("a-1", "major")
        self.assert_only(self.check())
        self.start("feat/b")
        self.put("billing/fees.py", "fee = 6\n")
        self.fill("b-1", "major")
        self.assert_only(self.check())
        before = self.git("rev-parse", "HEAD")
        self.assertEqual(self.merge("feat/a"), [])
        # 後合的那張不用重填、不用重算指紋：分支一個字都沒改，重跑就會過
        self.git("checkout", "-q", "feat/b")
        self.assert_only(self.check())
        self.assertEqual(self.git("rev-parse", "HEAD~1"), before)
        self.assertEqual(self.merge("feat/b"), [])
        # 合併後，每一張的紀錄都看得到
        for name in ("old-1", "a-1", "b-1"):
            meta = json.loads((self.repo / "changes" / name / "change-meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["change_id"], name)

    def test_small_change_works_too(self):
        self.put("README.md", "改字")
        self.fill("a-1")
        self.assert_only(self.check())
        self.assertRegex(self.report, r"小改動，\d+ 項檢查全部通過")

    def test_changed_knowledge_still_expires_the_other_change(self):
        """這不是衝突而是規則：前一張真的改了知識，後一張就要重新確認目標與方向。"""
        self.put("knowledge/rules.md", "規則二")
        self.fill("a-1", "major")
        self.assert_only(self.check())
        self.start("feat/b")
        self.fill("b-1", "major")
        self.assert_only(self.check())
        self.assertEqual(self.merge("feat/a"), [])
        self.git("checkout", "-q", "feat/b")
        self.assert_only(self.check(), "G2-08")

    def test_one_file_per_error_does_not_collide(self):
        for branch, name in (("feat/a", "a-1"), ("feat/b", "b-1")):
            self.start(branch)
            self.fill(name, "major")
            self.put("changes/error-history/%s-E-2.json" % name, {"errors": [{"id": "E-2", "occurrence_count": 1}]})
            self.assert_only(self.check())
        self.assertEqual((self.merge("feat/a"), self.merge("feat/b")), ([], []))
        # 兩個檔的次數要加起來
        self.start("feat/c")
        self.fill("c-1", "major")
        self.error("c-1", "E-2")
        self.assert_only(self.check(), "G4-03")
        self.assertIn("歷史累計 2 次 + 本次 1 次 = 共 3 次", self.report)

    def test_issue_of_the_right_folder_is_checked(self):
        self.fill("a-1", "major")
        with mock.patch.object(flow, "ISSUE_BODY", "不完整"):
            self.assert_only(self.check(), "META-10")

    def test_merge_queue(self):
        self.fill("a-1", "major")
        self.assert_only(self.check(event="merge_group"))
        self.fill("a-2", "major")
        self.assert_only(self.check(event="merge_group"), "META-14")

    def test_other_events_are_not_green(self):
        self.fill("a-1")
        self.assert_only(self.check(event="push"), "META-12")

    def test_removing_the_old_shared_folder_is_fine(self):
        self.fill("current", change_id="legacy")
        self.commit("legacy")
        self.git("branch", "-f", "main")
        shutil.rmtree(str(self.repo / "changes/current"))
        self.fill("a-1")
        self.assert_only(self.check())


class BypassTests(OwnFolderCase):
    """每一種繞法各一個測試。"""

    def test_no_folder(self):
        self.put("README.md", "改字")
        self.assert_only(self.check(), "META-14")
        self.assertIn("這張還沒有檢查表", self.report)
        self.assertIn("小改動填 2 個", self.report)
        self.assertIn("`changes/這張的代號/short-card.json`", self.report)
        self.assertNotIn("old-1", self.report)

    def test_two_folders_where_one_passes(self):
        self.fill("a-1")
        self.fill("a-2")
        self.put("changes/a-2/short-card.json", {"change_id": "a-2", "touches_ceo_risks": True})
        self.assert_only(self.check(), "META-14")
        self.assertIn("`a-1`、`a-2`", self.report)

    def test_second_folder_with_a_single_file(self):
        self.fill("a-1")
        self.put("changes/a-2/" + vg.GATE_FILES["GATE3"], {})
        self.assert_only(self.check(), "META-14")

    def test_editing_a_folder_that_already_passed(self):
        self.put(self.OLD + "change-meta.json", {"change_id": "old-1", "mode": "major", "handoff_issue": 1, "title": "x"})
        self.assert_only(self.check(), "META-14", "META-15")
        self.assertIn("`changes/old-1/`", self.report)

    def test_refilling_a_folder_that_already_passed(self):
        for name in vg.SHEET_FILES["major"]:
            path = self.repo / self.OLD / name
            path.write_text(json.dumps(dict(json.loads(path.read_text(encoding="utf-8")), note="x")), encoding="utf-8")
        self.assert_only(self.check(), "META-14", "META-15")

    def test_renaming_a_folder_that_already_passed(self):
        self.git("mv", "changes/old-1", "changes/a-1")
        self.assert_only(self.check(), "META-15", "META-16")

    def test_renaming_and_changing_the_id(self):
        self.git("mv", "changes/old-1", "changes/a-1")
        self.fill("a-1", "major")
        self.assert_only(self.check(), "META-15")

    def test_copying_a_folder_that_already_passed(self):
        shutil.copytree(str(self.repo / self.OLD), str(self.repo / "changes/a-1"))
        self.assert_only(self.check(), "META-16")

    def test_moving_an_old_record_out_of_sight(self):
        self.fill("a-1")
        self.git("mv", "changes/old-1", "archive-old-1")
        self.assert_only(self.check(), "META-15")

    def test_deleting_an_old_record(self):
        self.fill("a-1")
        shutil.rmtree(str(self.repo / self.OLD))
        self.assert_only(self.check(), "META-15")
        self.put(self.OLD + "x.txt", "x")
        self.assert_only(self.check(), "META-15")

    def test_adding_files_to_an_old_record(self):
        self.fill("a-1")
        self.put(self.OLD + "more/evidence.md", "補一份")
        self.assert_only(self.check(), "META-15")

    def test_same_name_in_another_case(self):
        self.assert_only(self.check_tree(self.sheet("OLD-1")), "META-14")
        self.assertIn("只差大小寫", self.report)

    def test_odd_names(self):
        for name in ("a 1", "代號", ".a", "ａ-1", "a`1"):
            with self.subTest(name=name):
                self.fill(name)
                self.assert_only(self.check(), "META-14")
                shutil.rmtree(str(self.repo / "changes" / name))

    def test_linked_folder(self):
        (self.repo / "changes/a-1").symlink_to("old-1")
        self.assert_only(self.check(), "META-14")

    def test_linked_files(self):
        self.fill("a-1")
        (self.repo / "drafts").mkdir()
        (self.repo / "changes/a-1/short-card.json").rename(self.repo / "drafts/card.json")
        (self.repo / "changes/a-1/short-card.json").symlink_to("../../drafts/card.json")
        self.assert_only(self.check(), "META-14")

    def test_templates_and_deep_folders_do_not_count(self):
        self.fill("templates", change_id="templates")
        self.assert_only(self.check(), "META-14")
        self.git("checkout", "-q", "--", "changes/templates")
        (self.repo / "changes/templates/short-card.json").unlink()
        self.put("changes/group/a-1/change-meta.json", {"change_id": "a-1", "mode": "minor"})
        self.assert_only(self.check(), "META-14")

    def test_old_shared_location(self):
        self.fill("current", change_id="current")
        self.assert_only(self.check(), "META-14")
        self.assertIn("舊位置", self.report)
        self.fill("a-1")
        self.assert_only(self.check(), "META-14")

    def test_folder_name_must_be_the_change_id(self):
        self.fill("a-1", change_id="a-2")
        self.assert_only(self.check(), "META-16")

    def test_strict_files_still_need_a_big_change(self):
        self.put("src/loan.py", "days = 99\n")
        self.fill("a-1")
        self.assert_only(self.check(), "META-05")

    def test_pointing_the_workflow_at_a_folder_that_already_passed(self):
        self.put(flow.WORKFLOW, flow.GATES + "    with:\n      pr_dir: changes/old-1\n")
        self.pr_dir = "changes/old-1"
        result = self.check()
        # 規則以目標分支為準，所以是找不到這張自己的資料夾，而不是去看流程檔指到的那一份
        self.assert_only(result, "META-14")
        self.assertIn("這張還沒有檢查表", self.report)

    def test_folder_list_must_be_available(self):
        self.fill("a-1")
        cards = ["changes/a-1/change-meta.json", "changes/a-1/short-card.json"]
        good = {"status": "ok", "target": {"state": "ok", "data": {}}, "previous": {"state": "missing"}}
        for data in (None, good, dict(good, change_folders=[]), dict(good, change_folders={}),
                     dict(good, change_folders={"added": "a-1"}), dict(good, change_folders={"added": ["../a-1"]})):
            with self.subTest(data=data):
                result = vg.run(self.repo, self.repo / "changes/*", changed_files=cards, base_data=data)
                self.assertIn("META-14", scenarios.failed(result))

    def test_only_one_star_at_the_end_is_understood(self):
        self.fill("a-1")
        self.commit("a")
        for pattern in ("*", "*/*", "../changes/*", "/changes/*", "changes/**", "changes/a-*"):
            with self.subTest(pattern=pattern):
                self.assertIsNone(fetch_base_config.own_folder_top(pattern))
                # 目標分支已經啟用，寫成看不懂的樣子也不會變成沒有啟用
                data = fetch_base_config.collect(self.repo, "HEAD^1", "project-gate.json", pr_dir=pattern)
                self.assertEqual((data["pr_dir"], data["change_folders"]["overridden"]), ("changes/*", True))


class HistoryFolderTests(OwnFolderCase):
    ENTRY = "changes/error-history/old-1-E-1.json"

    def repeat(self):
        self.fill("a-1", "major")
        self.error("a-1", "E-1")
        return self.check()

    def test_past_errors_cannot_be_dropped(self):
        self.assert_only(self.repeat(), "G4-03")
        (self.repo / self.ENTRY).unlink()
        self.assert_only(self.repeat(), "G4-03")
        self.assertIn("歷史次數", self.report)
        self.put("project-gate.json", dict(self.config, error_history_path="changes/other-history/"))
        self.put("changes/other-history/README.md", "空的")
        self.assert_only(self.repeat(), "G4-03")

    def test_any_entry_needs_a_big_change(self):
        self.put("changes/error-history/new.json", {"errors": []})
        self.fill("a-1")
        self.assert_only(self.check(), "META-05")

    def test_bad_entries_are_blocked_and_named(self):
        self.fill("a-1", "major")
        for name, content in (("x.json", "{壞掉"), ("x.json", "[]"), ("x.json", {"errors": [{"id": "E"}]}),
                              ("x.jsn", {"errors": []}), ("deep/x.txt", "x")):
            with self.subTest(name=name, content=content):
                self.put("changes/error-history/" + name, content)
                self.assert_only(self.check(), "G4-00H")
                self.assertIn("changes/error-history/" + name, self.report)
                (self.repo / "changes/error-history" / name).unlink()
        (self.repo / "changes/error-history/x.json").symlink_to("old-1-E-1.json")
        self.assert_only(self.check(), "G4-00H")

    def test_bad_entry_on_the_target_branch_is_blocked(self):
        self.git("checkout", "-q", "main")
        self.put("changes/error-history/x.json", "{壞掉")
        self.commit("broken")
        self.start("feat/a")
        (self.repo / "changes/error-history/x.json").unlink()
        self.fill("a-1", "major")
        result = self.check()
        self.assert_only(result, "G4-00H")
        self.assertIn("changes/error-history/x.json", self.reason(result, "G4-00H"))

    def test_missing_folder_is_blocked(self):
        self.fill("a-1", "major")
        for path in ("changes/none/", "changes/error-history", self.ENTRY + "/"):
            with self.subTest(path=path):
                self.put("project-gate.json", dict(self.config, error_history_path=path))
                self.assert_only(self.check(), "G4-00H")


class MovingInTests(TwoChangesCase):
    """現有專案換到新做法的那一張改動。"""

    def test_switching_over(self):
        self.fill("current", "major", "last-one")
        self.commit("last")
        self.start("feat/a")
        self.put(flow.WORKFLOW, flow.GATES + "    with:\n      pr_dir: changes/*\n")
        (self.repo / "changes/error-history").mkdir()
        self.git("mv", "changes/error-history.json", "changes/error-history/before.json")
        self.pr_dir = "changes/*"
        self.fill("switch-1", "major")
        self.put("project-gate.json", dict(flow.CONFIG, error_history_path="changes/error-history/"))
        self.assert_only(self.check())
        # 過去的次數沒有歸零
        self.put("changes/switch-1/" + vg.GATE_FILES["GATE4"], {
            "change_id": "switch-1", "no_errors_confirmed": False, "errors": [dict(FIELDS, id="E-1")]})
        self.assert_only(self.check(), "G4-03")
        self.assertIn("歷史累計 1 次 + 本次 1 次 = 共 2 次", self.report)


class WhereTests(OwnFolderCase):
    def test_new_rules_say_which_file(self):
        self.git("mv", "changes/old-1", "changes/a-1")
        self.fill("a-2", change_id="x")
        for check in self.check()["checks"]:
            if not check["passed"]:
                self.assertTrue(check["where"][0]["file"], check)
        self.assertEqual(base.vg, vg)


if __name__ == "__main__":
    import unittest
    unittest.main()
