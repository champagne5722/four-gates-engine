"""交件資料夾的規則以目標分支為準：這張改動不能靠改流程檔，讓舊紀錄的保護消失。

每一項都用真的 git 版本，執行 actions/verify/action.yml 裡的那段腳本。
"""
import json
import re
import shlex
import shutil
import subprocess
import unittest
from unittest import mock

import test_base_config as flow
import test_exception_scenarios as scenarios
import test_parallel_changes as parallel

import fetch_base_config
import verify_gates as vg

GATE4 = vg.GATE_FILES["GATE4"]


class RuleCase(parallel.OwnFolderCase):
    """目標分支已經啟用 changes/*，而且有 old-1、old-2 兩份大改動紀錄。"""

    def prepare(self):
        super().prepare()
        self.fill("old-2", "major")

    def wire(self, pr_dir, path=flow.WORKFLOW, text=None):
        """改流程檔，並照 GitHub 的做法把裡面的值交給檢查程式；None 代表拿掉那一行，用預設值。"""
        line = "    with:\n      pr_dir: %s\n" % pr_dir if pr_dir else ""
        self.put(path, text or flow.GATES + line)
        self.pr_dir = pr_dir or "changes/current"

    def standard_changes(self):
        """報告裡「檢查標準有變動」那一段。"""
        found = re.search(r"### 檢查標準有變動\n(.*?)\n\n", self.report, re.DOTALL)
        return found.group(1) if found else ""

    def land(self):
        """把目前的分支合併進 main。"""
        self.commit("change")
        self.assertEqual(self.merge(self.head), [])


class FirstEnabledChangeTests(parallel.TwoChangesCase):
    config = dict(flow.CONFIG, per_change_folders=True)
    pr_dir = "changes/current"

    def test_first_folder_after_enabling(self):
        self.start("feat/a")
        self.fill("first-1")
        self.assert_only(self.check())


class ConfigRuleTests(RuleCase):
    def test_first_and_second_change(self):
        self.fill("a-1")
        self.assert_only(self.check())
        self.land()
        self.start("feat/b")
        self.fill("b-1")
        self.assert_only(self.check())

    def test_changing_old_folder_is_blocked(self):
        self.fill("a-1")
        self.put("changes/old-1/note.txt", "changed")
        self.assert_only(self.check(), "META-15")

    def test_disabling_in_this_change_does_not_disable_protection(self):
        self.put("project-gate.json", dict(self.config, per_change_folders=False))
        self.pr_dir = "changes/current"
        self.fill("a-1", "major")
        self.put("changes/old-1/note.txt", "changed")
        self.assert_only(self.check(), "META-15")
        self.assertIn("per_change_folders", self.standard_changes())
        self.assertIn("合併後", self.standard_changes())

    def test_moving_config_keeps_target_protection(self):
        self.fill("a-1", "major")
        self.git("mv", "project-gate.json", "gate.json")
        self.assert_only(self.check(config_path="gate.json"))
        self.assertNotIn("per_change_folders", self.standard_changes())
        self.put("changes/old-1/note.txt", "changed")
        self.assert_only(self.check(config_path="gate.json"), "META-15")

    def test_history_cannot_absorb_old_record(self):
        self.fill("a-1", "major")
        self.put("project-gate.json", dict(self.config, error_history_path="changes/old-1/" + GATE4))
        self.assert_only(self.check(), "META-15")

    def test_disabling_reports_unprotected_count(self):
        self.fill("a-1", "major")
        self.put("project-gate.json", dict(self.config, per_change_folders=False))
        self.assert_only(self.check())
        self.assertIn("2 份舊紀錄將不再受保護", self.standard_changes())

    def test_null_setting_is_unset(self):
        self.assertIsNone(vg.settings_problem({"per_change_folders": None}))

    def test_invalid_setting_is_rejected(self):
        self.fill("a-1", "major")
        self.put("project-gate.json", dict(self.config, per_change_folders="true"))
        self.assert_only(self.check(), "META-00")

    def test_mismatched_input_uses_target_config(self):
        self.pr_dir = "changes/current"
        self.fill("a-1")
        self.assert_only(self.check())


class ReservedNameTests(RuleCase):
    """必改 2：範本、共用位置、錯誤歷史不是改動，也不能有只差大小寫的分身。"""

    def test_error_history_folder_is_not_a_sheet(self):
        for folder in ("error-history", "logs"):
            with self.subTest(folder=folder):
                self.git("checkout", "-q", "main")
                if folder == "logs":
                    self.git("mv", "changes/error-history", "changes/logs")
                    self.config = dict(self.config, error_history_path="changes/logs/")
                    self.put("project-gate.json", self.config)
                    self.commit("logs")
                self.start("feat/a")
                self.fill(folder, "major")
                for name in vg.SHEET_FILES["major"]:
                    path = self.repo / "changes" / folder / name
                    path.write_text(json.dumps(dict(json.loads(path.read_text(encoding="utf-8")), errors=[])), encoding="utf-8")
                self.assert_only(self.check(), "META-14")
                self.assertIn("保留", self.report)
                self.assertIn("`changes/%s/`" % folder, self.report)

    def test_sheet_files_in_the_history_folder_never_lock_it(self):
        """混進一個叫 change-meta.json 的歷史檔，之後的人照樣要能新增錯誤紀錄。"""
        self.fill("a-1", "major")
        self.put("changes/error-history/" + vg.META_FILE, {"errors": []})
        self.assert_only(self.check())
        self.land()
        self.start("feat/b")
        self.fill("b-1", "major")
        self.put("changes/error-history/b-1.json", {"errors": [{"id": "E-9", "occurrence_count": 1}]})
        self.assert_only(self.check())

    def test_reserved_names_in_another_case(self):
        for name in ("Templates", "CURRENT", "Error-History", "TEMPLATES"):
            with self.subTest(name=name):
                self.assert_only(self.check_tree(self.sheet(name)), "META-14")
                self.assert_only(self.check_tree(dict(self.sheet(name), **self.sheet("a-1"))), "META-14")
                self.assertIn("只差大小寫", self.report)
                self.assertIn("`changes/%s/`" % name, self.report)

    def test_plain_files_in_another_case(self):
        """不是交件檔也一樣：在 mac 上會寫進別張的紀錄裡。"""
        for path in ("changes/OLD-1/note.txt", "Changes/old-1/note.txt", "changes/A-1/note.txt"):
            with self.subTest(path=path):
                self.assert_only(self.check_tree(dict(self.sheet("a-1"), **{path: "x"})), "META-14")
                self.assertIn("只差大小寫", self.report)

    def test_normal_folder_from_the_same_helper_passes(self):
        self.assert_only(self.check_tree(self.sheet("a-1")))


class LinkTests(RuleCase):
    def test_linked_sheet_is_never_opened(self):
        secret = self.top / "outside.json"
        secret.write_text('{"mode": "major", "handoff_issue": 1, "change_id": "outside-text"}', encoding="utf-8")
        self.fill("a-1", "major")
        (self.repo / "changes/a-1" / vg.META_FILE).unlink()
        (self.repo / "changes/a-1" / vg.META_FILE).symlink_to(secret)
        result = self.check()
        self.assert_only(result, "META-14")
        self.assertEqual(result["mode"], "unknown")
        self.assertNotIn("outside-text", json.dumps(result))
        self.assertFalse((self.top / "temp/handoff-issue.json").exists())

    def test_linked_note_in_the_history_folder(self):
        for name in vg.HISTORY_NOTES:
            with self.subTest(name=name):
                self.start("feat/a")
                self.fill("a-1", "major")
                note = self.repo / "changes/error-history" / name
                if note.exists():
                    note.unlink()
                note.symlink_to("../../README.md")
                self.assert_only(self.check(), "G4-00H")
                self.assertIn("changes/error-history/" + name, self.report)
                tree = fetch_base_config.list_tree(self.repo, "HEAD")
                item = fetch_base_config.read_history(self.repo, tree, "changes/error-history/")
                self.assertEqual(item, {"state": "unreadable", "path": "changes/error-history/" + name})


class MergeQueueTests(RuleCase):
    """必改 3：合併佇列用 rebase、而且一張有好幾個 commit，不支援；但原因要講對。"""

    def queue(self, *steps):
        for step in steps:
            step()
            self.commit("step")
        return self.run_flow(self.head, event="merge_group")

    def assert_right_reason(self, result):
        self.assert_only(result, "META-14")
        self.assertIn("rebase", self.report)
        self.assertIn("不支援", self.report)
        self.assertIn("squash", self.report.lower())
        for wrong in ("別張", "還沒有檢查表", "上一張", "這張要做的事"):
            self.assertNotIn(wrong, self.report)

    def test_last_commit_does_not_touch_the_sheet(self):
        self.assert_right_reason(self.queue(lambda: self.fill("a-1"), lambda: self.put("README.md", "改錯字")))

    def test_sheet_is_split_over_two_commits(self):
        def first():
            self.fill("a-1")
            (self.repo / "changes/a-1" / vg.CARD_FILE).unlink()

        self.assert_right_reason(self.queue(first, lambda: self.fill("a-1")))
        self.assertIn("`changes/a-1/`", self.report)

    def test_one_commit_and_squash_still_work(self):
        self.assert_only(self.queue(lambda: self.fill("a-1", "major")))

    def test_two_folders_in_the_queue_are_still_blocked(self):
        self.assert_only(self.queue(lambda: (self.fill("a-1"), self.fill("a-2"))), "META-14")
        self.assertIn("2 個交件資料夾", self.report)


class RevertTests(RuleCase):
    """按 Revert 退回一張已合併的改動：照報告裡的指令做，就要真的能過。"""

    def revert(self, size):
        self.fill("rev-1", size)
        self.put("src/loan.py" if size == "major" else "README.md", "days = 21\n")
        self.assert_only(self.check())
        self.land()
        self.start("revert-1")
        self.git("revert", "--no-edit", "-m", "1", "main")

    def follow_the_report(self):
        """在另一份 clone 裡，一字不改執行報告列出的指令。"""
        commands = re.findall(r"`(git [^`]+)`", next(x for x in self.report.splitlines() if "git restore" in x))
        self.assertTrue(all("檔案路徑" not in c for c in commands), commands)
        clone = self.top / "clone"
        shutil.rmtree(str(clone), ignore_errors=True)
        self.git("checkout", "-q", "main")
        subprocess.run(["git", "clone", "-q", self.repo.as_uri(), str(clone)], check=True, capture_output=True)
        for key, value in (("user.name", "t"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            subprocess.run(["git", "-C", str(clone), "config", key, value], check=True)
        for command in commands:
            subprocess.run(shlex.split(command), cwd=str(clone), check=True, capture_output=True)
        self.git("checkout", "-q", self.head)

    def test_small_change(self):
        self.revert("minor")
        self.assert_only(self.check(), "META-14", "META-15")
        for text in ("Revert", "`changes/rev-1/`", "只要還原"):
            self.assertIn(text, self.report)
        self.assertIn("Revert", self.report.split("### 這張要做的事")[0])
        self.follow_the_report()
        self.assertEqual((self.repo / "README.md").read_text(encoding="utf-8"), "說明")
        self.fill("rev-2")
        self.assert_only(self.check())

    def test_big_change_still_needs_the_big_process(self):
        self.revert("major")
        self.assert_only(self.check(), "META-14", "META-15")
        self.assertRegex(self.report, r"Revert[^\n]*\n[^\n]*大改動")
        self.follow_the_report()
        self.assertEqual((self.repo / "src/loan.py").read_text(encoding="utf-8"), "days = 14\n")
        self.fill("rev-2")
        self.assert_only(self.check(), "META-05")
        self.fill("rev-2", "major")
        (self.repo / "changes/rev-2" / vg.CARD_FILE).unlink()
        self.assert_only(self.check())

    def test_commands_also_undo_added_and_edited_files(self):
        self.fill("a-1")
        self.put("changes/old-1/extra.md", "多放的")
        self.put("changes/old-2/" + vg.META_FILE, "{}")
        self.assert_only(self.check(), "META-15")
        self.follow_the_report()
        self.assert_only(self.check())

    def test_odd_folder_name_is_not_put_into_a_command(self):
        self.git("checkout", "-q", "main")
        self.fill("x;touch hacked", change_id="x")
        self.commit("odd")
        self.start("feat/a")
        shutil.rmtree(str(self.repo / "changes/x;touch hacked"))
        self.fill("a-1")
        self.assert_only(self.check(), "META-15")
        for command in re.findall(r"`(git [^`]+)`", self.report):
            self.assertNotIn("hacked", command)


class ForgottenHistoryTests(RuleCase):
    """切換時忘了把舊的錯誤歷史搬過去。"""
    config = flow.CONFIG

    def prepare(self):
        self.fill("current", "major", "last-one")

    def switch(self, move):
        self.wire(None)
        self.put("project-gate.json", dict(flow.CONFIG, error_history_path="changes/error-history/", per_change_folders=True))
        self.put("changes/error-history/README.md", "一筆一檔")
        if move:
            self.git("mv", "changes/error-history.json", "changes/error-history/before.json")
        self.fill("current", "major", "switch-1")
        self.assert_only(self.check())

    def test_reset_is_shown_where_the_approver_looks(self):
        self.switch(move=False)
        self.assertIn("`e-1`", self.standard_changes())
        self.assertIn("歸零", self.standard_changes())
        self.assertIn("before.json", self.standard_changes())

    def test_nothing_is_said_when_it_was_moved(self):
        self.switch(move=True)
        self.assertNotIn("歸零", self.report)

    def test_projects_on_the_old_layout_see_the_same_note_as_before(self):
        self.wire(None)
        self.fill("current", "major")
        self.put("changes/error-history.json", {"errors": []})
        self.assert_only(self.check())
        self.assertNotIn("歸零", self.report)
        self.assertIn("這次仍照目標分支的次數計算", self.report.split("### 這次怎麼比對", 1)[1])


if __name__ == "__main__":
    unittest.main()
