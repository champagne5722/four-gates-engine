"""被檢查的改動不能自己決定檢查標準。

FlowTests 直接執行 actions/verify/action.yml 裡的那段腳本，跑在真的 git 合併版本上，
所以「怎麼取得目標分支」壞掉時，這裡會跟著失敗。
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

import test_engine as base
import test_exception_scenarios as scenarios

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine"))

import init_project  # noqa: E402
import verify_gates as vg  # noqa: E402

CONFIG = {
    "project_name": "社區圖書借閱",
    "knowledge_dir": "knowledge",
    "must_cite": ["knowledge/rules.md"],
    "major_only_paths": ["src/", "billing/fees.py"],
    "error_history_path": "changes/error-history.json",
}
GATES = """on:
  pull_request:
    branches: [main]
jobs:
  gates:
    uses: owner/four-gates-engine/.github/workflows/four-gates-check.yml@SHA
"""
WORKFLOW = ".github/workflows/gates.yml"
ISSUE_BODY = base.CARD_BODY.replace(base.PLACE, "#7")


def action_script():
    text = (ROOT / "actions/verify/action.yml").read_text(encoding="utf-8")
    return textwrap.dedent(text.split("      run: |\n", 1)[1])


class FlowCase(unittest.TestCase):
    config = CONFIG

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name)
        self.repo = self.top / "origin"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        if self.config is not None:
            self.put("project-gate.json", self.config)
        for name, text in (("knowledge/rules.md", "規則一"), ("knowledge/notes.md", "筆記"), ("src/loan.py", "days = 14\n"),
                           ("billing/fees.py", "fee = 5\n"), ("README.md", "說明"), (WORKFLOW, GATES),
                           (".github/workflows/deploy.yml", "on: push\n"), ("tests/guard.py", "pass")):
            self.put(name, text)
        self.put("changes/error-history.json", {"errors": [{"id": "E-1", "occurrence_count": 1}]})
        self.prepare()
        self.commit("base")

    def prepare(self):
        """子類別用來改目標分支原本的內容。"""

    def git(self, *args, cwd=None):
        done = subprocess.run(["git", "-C", str(cwd or self.repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
                               "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"] + list(args),
                              check=True, capture_output=True)
        return done.stdout.decode("utf-8").strip()

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)

    def put(self, name, content):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content, ensure_ascii=False), encoding="utf-8")

    def patch(self, **changes):
        self.put("project-gate.json", dict(self.config or CONFIG, **changes))

    def branch(self):
        self.git("checkout", "-q", "-b", "feat/a")

    def check(self, event="pull_request", config_path="project-gate.json", caller=WORKFLOW, base_ref="main"):
        """仿照 GitHub：把分支併進目標分支、淺層簽出合併版本，再執行流程裡的腳本。"""
        self.commit("change")
        self.git("checkout", "-q", "--detach", "main")
        self.git("merge", "-q", "--no-ff", "-m", "merge", "feat/a")
        self.git("branch", "-f", "pr-merge")
        target = self.top / "target"
        shutil.rmtree(str(target), ignore_errors=True)
        subprocess.run(["git", "clone", "-q", "--depth", "2", "--branch", "pr-merge", self.repo.as_uri(), str(target)],
                       check=True, capture_output=True)
        self.git("checkout", "-q", "feat/a")
        temp, tools = self.top / "temp", self.top / "bin"
        temp.mkdir(exist_ok=True)
        tools.mkdir(exist_ok=True)
        (tools / "issue").write_text(json.dumps({
            "number": 1, "state": "open", "body": ISSUE_BODY,
            "repository_url": "https://api.github.com/repos/owner/library"}), encoding="utf-8")
        (tools / "gh").write_text('#!/bin/sh\ncat "${0%/*}/issue"\n', encoding="utf-8")
        (tools / "gh").chmod(0o755)
        out, report = self.top / "r.json", self.top / "r.md"
        for path in (out, report):
            if path.exists():
                path.unlink()
        env = dict(os.environ, PATH=str(tools) + os.pathsep + os.environ["PATH"], PYTHONIOENCODING="utf-8",
                   ACTION_PATH=str(ROOT / "actions/verify"), REPO_ROOT=str(target), PR_DIR="changes/current",
                   CONFIG_PATH=config_path, JSON_OUT=str(out), MD_OUT=str(report), GH_TOKEN="x", HEAD_BRANCH="feat/a",
                   PR_NUMBER="7", BASE_BRANCH=base_ref, DEFAULT_BRANCH="main", GITHUB_EVENT_NAME=event,
                   GITHUB_REPOSITORY="owner/library", RUNNER_TEMP=str(temp),
                   GITHUB_WORKFLOW_REF="owner/library/%s@refs/pull/7/merge" % caller)
        done = subprocess.run(["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", action_script()],
                              env=env, cwd=str(self.top), capture_output=True)
        self.assertTrue(out.exists(), done.stderr.decode("utf-8", "replace"))
        result = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(done.returncode, 0 if result["result"] == "PASS" else 1, done.stderr.decode("utf-8", "replace"))
        self.report = report.read_text(encoding="utf-8")
        return result

    def minor(self, **options):
        scenarios.fill_minor(self.repo)
        return self.check(**options)

    def major(self, **options):
        scenarios.fill_major(self.repo)
        return self.check(**options)

    def reason(self, result, rule):
        return " ".join(c["reason"] for c in result["checks"] if c["rule_id"] == rule and not c["passed"])

    def assert_only(self, result, *rules):
        self.assertEqual(scenarios.failed(result), set(rules), self.report)


class FlowTests(FlowCase):
    def setUp(self):
        super().setUp()
        self.branch()

    # ---------- 正常情況 ----------

    def test_normal_minor_passes(self):
        self.put("README.md", "改一個字")
        self.put("knowledge/notes.md", "不是必引檔")
        self.put(".github/workflows/deploy.yml", "on: pull_request\n")
        self.assert_only(self.minor())
        self.assertIn("以目標分支的版本為準", self.report)

    def test_normal_major_passes(self):
        self.put("src/loan.py", "days = 21\n")
        self.assert_only(self.major())
        self.assertNotIn("這次改動了檢查標準", self.report)

    def test_listed_path_still_needs_major(self):
        self.put("billing/fees.py", "fee = 0\n")
        self.assert_only(self.minor(), "META-05")

    # ---------- 改自己的分級清單 ----------

    def test_emptied_list_does_not_count(self):
        for value in ([], None):
            with self.subTest(value=value):
                self.patch(major_only_paths=value)
                self.put("src/loan.py", "days = 99\n")
                result = self.minor()
                self.assert_only(result, "META-05")
                self.assertIn("src/loan.py", self.reason(result, "META-05"))
                self.assertIn("project-gate.json", self.reason(result, "META-05"))

    def test_single_removed_path_does_not_count(self):
        self.patch(major_only_paths=["src/"])
        self.put("billing/fees.py", "fee = 0\n")
        result = self.minor()
        self.assert_only(result, "META-05")
        self.assertIn("billing/fees.py", self.reason(result, "META-05"))

    def test_added_path_counts_immediately(self):
        self.patch(major_only_paths=CONFIG["major_only_paths"] + ["README.md"])
        self.put("README.md", "新內容")
        result = self.minor()
        self.assert_only(result, "META-05")
        self.assertIn("README.md", self.reason(result, "META-05"))

    def test_any_config_edit_needs_major(self):
        for changes in ({"must_cite": []}, {"knowledge_dir": "docs"}, {"error_history_path": None}, {"project_name": "新名稱"}):
            with self.subTest(changes=changes):
                self.patch(**changes)
                result = self.minor()
                self.assert_only(result, "META-05")
                self.assertIn("project-gate.json", self.reason(result, "META-05"))

    def test_major_may_change_the_standard_and_report_says_so(self):
        self.patch(major_only_paths=["src/"], must_cite=["knowledge/notes.md"])
        self.assert_only(self.major())
        self.assertIn("這次改動了檢查標準", self.report)
        self.assertIn("billing/fees.py", self.report)
        self.assertIn("knowledge/rules.md", self.report)

    # ---------- 搬走或換掉設定檔 ----------

    def test_moved_config(self):
        self.git("mv", "project-gate.json", "gate-settings.json")
        self.assertIn("META-05", scenarios.failed(self.minor()))
        # 流程檔同時指到新位置：不能被當成第一次接線而放行
        self.put(WORKFLOW, GATES + "    with:\n      config_path: gate-settings.json\n")
        result = self.minor(config_path="gate-settings.json")
        self.assert_only(result, "META-05")
        self.assertIn("gate-settings.json", self.reason(result, "META-05"))

    def test_moved_config_keeps_the_old_list_and_history(self):
        moved = dict(CONFIG, major_only_paths=[], error_history_path=None)
        (self.repo / "project-gate.json").unlink()
        self.put("gate-settings.json", moved)
        self.put("billing/fees.py", "fee = 0\n")
        result = self.minor(config_path="gate-settings.json")
        self.assert_only(result, "META-05")
        self.assertIn("billing/fees.py", self.reason(result, "META-05"))
        self.assertIn("設定檔換了位置", self.report)
        self.assert_only(self.repeat_error(config_path="gate-settings.json"), "G4-03")
        self.assertIn("必走大改動的路徑拿掉", self.report)

    def test_deleted_config(self):
        (self.repo / "project-gate.json").unlink()
        self.assert_only(self.minor(), "META-00", "META-05")

    def test_gate_workflow_cannot_point_to_another_json(self):
        self.put(WORKFLOW, GATES + "    with:\n      config_path: changes/error-history.json\n")
        self.put("src/loan.py", "days = 99\n")
        result = self.minor(config_path="changes/error-history.json")
        self.assert_only(result, "META-05")
        self.assertIn(WORKFLOW, self.reason(result, "META-05"))

    def test_nested_gate_workflow_needs_major(self):
        """外層流程沒改，只改中間那一份：設定檔位置一樣會被換掉。"""
        self.git("checkout", "-q", "main")
        self.put(WORKFLOW, "on: pull_request\njobs:\n  a:\n    uses: ./.github/workflows/inner.yml\n")
        self.put(".github/workflows/inner.yml", GATES)
        self.commit("nested")
        self.git("checkout", "-q", "-B", "feat/a")
        self.put(".github/workflows/inner.yml", GATES.replace("four-gates-check.yml@SHA", "x.yml@SHA"))
        result = self.minor()
        self.assert_only(result, "META-05")
        self.assertIn(".github/workflows/inner.yml", self.reason(result, "META-05"))

    def test_new_caller_workflow_needs_major(self):
        self.put(".github/workflows/other.yml", "on: pull_request\n")
        result = self.minor(caller=".github/workflows/other.yml")
        self.assert_only(result, "META-05")
        self.assertIn(".github/workflows/other.yml", self.reason(result, "META-05"))

    # ---------- 改設定指到的檔案 ----------

    def test_must_cite_file_needs_major(self):
        self.put("knowledge/rules.md", "規則放寬了")
        result = self.minor()
        self.assert_only(result, "META-05")
        self.assertIn("knowledge/rules.md", self.reason(result, "META-05"))

    def test_error_history_file_needs_major(self):
        self.put("changes/error-history.json", {"errors": []})
        self.assert_only(self.minor(), "META-05")

    def repeat_error(self, **options):
        """這次又犯 E-1，但沒有補自動檢查。"""
        settings = self.repo / "project-gate.json"
        present = settings.exists()
        if not present:
            self.put("project-gate.json", CONFIG)
        scenarios.fill_major(self.repo)
        if not present:
            settings.unlink()
        self.put("changes/current/gate4-error-shift-left.json", {
            "change_id": "c-1", "no_errors_confirmed": False,
            "errors": [{"id": "E-1", "trigger_condition": "重複借閱", "root_cause": "沒檢查", "category": "P3",
                        "occurrence_count": 1, "high_loss": False, "upgraded_to_check": False,
                        "new_check_or_test_ref": ""}]})
        return self.check(**options)

    def test_error_history_cannot_be_reset_in_the_same_change(self):
        self.assert_only(self.repeat_error(), "G4-03")
        self.put("changes/error-history.json", {"errors": []})
        self.assert_only(self.repeat_error(), "G4-03")
        self.assertIn("歷史次數", self.report)
        self.patch(error_history_path=None)
        self.assert_only(self.repeat_error(), "G4-03")
        self.put("changes/other-history.json", {"errors": []})
        self.patch(error_history_path="changes/other-history.json")
        self.assert_only(self.repeat_error(), "G4-03")

    # ---------- 讓改動從清單上消失 ----------

    def test_submodule_change_cannot_be_hidden(self):
        self.put(".gitmodules", '[submodule "v"]\n\tpath = src/vendor\n\turl = ../v\n\tignore = all\n')
        self.git("add", "-A")
        self.git("update-index", "--add", "--cacheinfo", "160000,%s,src/vendor" % self.git("rev-parse", "HEAD"))
        (self.repo / "src/vendor").mkdir()
        result = self.minor()
        self.assert_only(result, "META-05")
        self.assertIn("src/vendor", self.reason(result, "META-05"))

    def test_odd_file_names_cannot_dodge_the_list(self):
        self.put('src/a"b.py', "x = 1\n")
        self.assert_only(self.minor(), "META-05")

    def test_odd_file_names_cannot_fake_an_updated_artifact(self):
        scenarios.fill_minor(self.repo)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "old card")
        self.git("branch", "-f", "main")
        self.put("x\u2028" + scenarios.MINOR_FILES[0], "x")
        self.put("x\u2028" + scenarios.MINOR_FILES[1], "x")
        self.assert_only(self.check(), "META-04")

    # ---------- 不經過目標分支比對 ----------

    def test_other_events_are_not_green(self):
        for event in ("push", "pull_request_target", "workflow_dispatch"):
            with self.subTest(event=event):
                self.assert_only(self.minor(event=event), "META-12")
        self.assert_only(self.major(event="push"), "META-12")

    def test_merge_queue_keeps_working_with_a_note(self):
        self.assert_only(self.minor(event="merge_group"))
        self.assertIn("合併佇列", self.report)

    def test_other_target_branch_is_pointed_out(self):
        self.assert_only(self.minor(base_ref="easy"))
        self.assertIn("`easy`", self.report)
        self.assertIn("不是預設分支", self.report)


class FirstWiringTests(FlowCase):
    config = None

    def test_first_wiring_uses_this_version_and_says_so(self):
        self.branch()
        self.put("project-gate.json", CONFIG)
        self.put("src/loan.py", "days = 21\n")
        self.assert_only(self.major())
        self.assertIn("目標分支還沒有 `project-gate.json`", self.report)
        self.assertIn("第一次接線", self.report)
        result = self.minor()
        self.assert_only(result, "META-05")
        self.assertIn("src/loan.py", self.reason(result, "META-05"))


class LinkedFolderTests(FlowCase):
    """設定檔放在連結資料夾裡：目標分支讀不到，但不可以當成第一次接線。"""
    def prepare(self):
        self.put("real/gate.json", CONFIG)
        (self.repo / "conf").symlink_to("real")

    def test_not_mistaken_for_first_wiring(self):
        self.branch()
        self.put("real/gate.json", dict(CONFIG, major_only_paths=[]))
        self.put("src/loan.py", "days = 99\n")
        self.assertIn("META-12", scenarios.failed(self.minor(config_path="conf/gate.json")))


class BrokenTargetTests(FlowCase):
    def prepare(self):
        self.put("project-gate.json", self.broken)

    broken = "{壞掉"

    def test_blocked_even_when_this_change_repairs_it(self):
        self.branch()
        self.patch()
        for run in (self.minor, self.major):
            result = run()
            self.assertIn("META-12", scenarios.failed(result))
            self.assertIn("目標分支", self.reason(result, "META-12"))


class WrongTypeTargetTests(BrokenTargetTests):
    broken = json.dumps(dict(CONFIG, major_only_paths="src/"))


class NotObjectTargetTests(BrokenTargetTests):
    broken = "[]"


class LinkTargetTests(BrokenTargetTests):
    """git 裡連結檔的內容就是目標檔名；檔名取成 {} 時，不可以被讀成一份空設定。"""
    def prepare(self):
        self.put("{}", CONFIG)
        (self.repo / "project-gate.json").unlink()
        (self.repo / "project-gate.json").symlink_to("{}")

    def patch(self, **changes):
        self.put("README.md", "改字")


class EngineInputTests(base.GateCase):
    """不經過流程、直接呼叫引擎。"""
    CARDS = ["changes/current/change-meta.json", "changes/current/short-card.json"]

    def test_wrong_types_in_this_version_are_blocked(self):
        for changes in ({"major_only_paths": "src/"}, {"major_only_paths": [1]}, {"must_cite": "knowledge/rules.md"},
                        {"knowledge_dir": ["knowledge"]}, {"error_history_path": 3}):
            with self.subTest(changes=changes):
                (self.repo / "project-gate.json").write_text(json.dumps(changes), encoding="utf-8")
                self.assert_blocked(self.minor(), "META-00")

    def test_unreadable_base_data_is_blocked(self):
        (self.repo / "project-gate.json").write_text("{}", encoding="utf-8")
        for data in ({}, [], "x", {"status": "ok"}, {"status": "ok", "config": []}, {"status": "error"}, {"status": []}):
            with self.subTest(data=data):
                self.assert_blocked(self.minor(changed_files=self.CARDS, base_data=data), "META-12")

    def test_command_line_blocks_missing_base_file(self):
        self.minor()
        out = self.repo / "r.json"
        code = vg.main(["--repo-root", str(self.repo), "--pr-dir", str(self.pr), "--json-out", str(out),
                        "--base-config-json", str(self.repo / "none.json")])
        self.assertEqual((code, self.failed(json.loads(out.read_text(encoding="utf-8")))), (1, {"META-12"}))

    def test_quoted_names_in_changed_files(self):
        self.assertEqual(vg.parse_changed_files('a.py\n"src/\\tb\\"\\\\.py"\r\n\n"\\350\\246\\217.md"\nx\u2028y\n'),
                         ["a.py", 'src/\tb"\\.py', "規.md", "x\u2028y"])

    def test_report_explains_what_green_means(self):
        for result in (self.minor(), self.major()):
            self.assertIn(vg.GREEN_NOTE, vg.to_markdown(result))
        for phrase in ("欄位齊全", "分級正確", "不代表", "由人負責"):
            self.assertIn(phrase, vg.GREEN_NOTE)


class WorkflowFileTests(unittest.TestCase):
    def test_third_party_actions_are_pinned(self):
        files = sorted((ROOT / ".github/workflows").glob("*.yml")) + sorted((ROOT / "actions").glob("*/action.yml"))
        texts = {str(path): path.read_text(encoding="utf-8") for path in files}
        texts["init_project"] = init_project.GATES_YML.replace("@SHA@", "0" * 40).replace("@REPO@", "owner/engine")
        found = 0
        for name, text in texts.items():
            for used in re.findall(r"^\s*(?:- )?uses:\s*(\S+)", text, re.MULTILINE):
                with self.subTest(file=name, uses=used):
                    found += 1
                    self.assertRegex(used, r"^(?:\$/|\./).+|@[0-9a-f]{40}$")
        self.assertGreaterEqual(found, 7)

    def test_shared_workflow_feeds_the_action(self):
        workflow = (ROOT / ".github/workflows/four-gates-check.yml").read_text(encoding="utf-8")
        action = (ROOT / "actions/verify/action.yml").read_text(encoding="utf-8")
        self.assertIn("fetch-depth: 2", workflow)
        for name, value in (("base_branch", "github.base_ref"), ("default_branch", "github.event.repository.default_branch")):
            self.assertIn("%s: ${{ %s }}" % (name, value), workflow)
            self.assertIn("%s: ${{ inputs.%s }}" % (name.upper(), name), action)

    def test_new_projects_recheck_when_the_target_branch_changes(self):
        self.assertIn("types: [opened, synchronize, reopened, edited]", init_project.GATES_YML)


if __name__ == "__main__":
    unittest.main()
