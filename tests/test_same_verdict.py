"""沒有啟用每張資料夾時，和 main 的規則與判定逐項比對。

把現有測試（含這次新增的訊息測試）全部重跑一遍，每一次檢查都同時交給 main 的引擎，
逐條比對規則代號、屬於哪一關、過或不過，連順序都要一樣。

以後如果刻意要改判定，請把 BASELINE 換成改判定之後的 commit，並在 PR 說明寫清楚改了什麼。
"""
import contextlib
import io
import json
import os
import re
import subprocess
import types
import unittest
from pathlib import Path
from unittest import mock

import test_base_config as flow
import test_engine as base
import test_exception_scenarios as scenarios
import test_messages as messages

import verify_gates as vg

ROOT = Path(__file__).resolve().parent.parent
BASELINE = "13c323190b54d80acaed9d4be1599f9e0548e053"


def load_baseline():
    done = subprocess.run(["git", "-C", str(ROOT), "show", BASELINE + ":engine/verify_gates.py"], capture_output=True)
    if done.returncode:
        return None
    module = types.ModuleType("verify_gates_before")
    module.source = done.stdout.decode("utf-8")
    exec(compile(module.source, "verify_gates_before.py", "exec"), module.__dict__)
    return module


OLD = load_baseline()


def verdict(result):
    return (result["result"], result["mode"], result["total_checks"], result["failed_checks"],
            [(c["rule_id"], c["gate"], c["passed"]) for c in result["checks"]])


class DuplicateWorkflowVerdict(flow.FlowCase):
    def prepare(self):
        self.put(flow.WORKFLOW, flow.GATES + "  other:\n    env:\n      pr_dir: changes/*\n      pr_dir: changes/*\n")

    def test_repair_workflow_with_major_change(self):
        self.branch()
        self.put(flow.WORKFLOW, flow.GATES + "  other:\n    env:\n      pr_dir: changes/*\n")
        self.assert_only(self.major())


# 雲端一定要比到；本機若是淺層簽出、沒有舊版，才可以略過。
@unittest.skipIf(OLD is None and not os.environ.get("CI"), "這份 repo 沒有完整紀錄，拿不到舊版引擎")
class SameVerdictTests(unittest.TestCase):
    def replay(self, *cases, at_least):
        """重跑測試；seen 收集每次比對的結果，回報有幾次、涵蓋哪些沒過的規則。"""
        self.assertIsNotNone(OLD, "拿不到舊版引擎，無法對照")
        seen, different, new_run, new_check = [], [], vg.run, flow.FlowCase.check
        new_init = scenarios.TempCase.init

        def compare(new, old, what):
            seen.append(new)
            if verdict(new) != verdict(old):
                different.append((what, sorted(set(verdict(new)[4]) ^ set(verdict(old)[4]))))

        def run(*args, **kwargs):
            result = new_run(*args, **kwargs)
            compare(result, OLD.run(*args, **kwargs), "直接呼叫")
            return result

        def check(case, event="pull_request", config_path="project-gate.json", **options):
            """整段雲端流程：用同一份取出的專案與同一批暫存檔，再跑一次舊引擎。"""
            result = new_check(case, event=event, config_path=config_path, **options)
            temp, target = case.top / "temp", case.top / "target"
            args = ["--repo-root", str(target), "--pr-dir", str(target / "changes/current"),
                    "--config", str(target / config_path), "--base-config-json", str(temp / "base-config.json"),
                    "--json-out", str(case.top / "old.json")]
            if event == "pull_request":
                args += ["--changed-files", str(temp / "changed-files.txt"), "--head-branch", "feat/a", "--pr-number", "7"]
                if (temp / "handoff-issue.json").exists():
                    args += ["--handoff-issue-json", str(temp / "handoff-issue.json")]
            with contextlib.redirect_stdout(io.StringIO()):
                OLD.main(args)
            compare(result, json.loads((case.top / "old.json").read_text(encoding="utf-8")), case.id())
            return result

        def init(case, *extra, target=None, **options):
            """新專案預設改用一筆一檔的錯誤歷史，舊引擎看不懂；對照時換回單一檔案，比的是同一份設定。"""
            outcome = new_init(case, *extra, target=target, **options)
            repo = Path(target or case.repo)
            if outcome[0] == 0:
                config = json.loads((repo / "project-gate.json").read_text(encoding="utf-8"))
                config["error_history_path"] = "changes/error-history.json"
                scenarios.write_json(repo / "project-gate.json", config)
                scenarios.write_json(repo / "changes/error-history.json", {"errors": []})
            return outcome

        suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(c) for c in cases)
        outcome = unittest.TestResult()
        with mock.patch.object(vg, "run", run), mock.patch.object(flow.FlowCase, "check", check), \
                mock.patch.object(scenarios.TempCase, "init", init), \
                contextlib.redirect_stdout(io.StringIO()):
            suite.run(outcome)
        self.assertEqual(different, [])
        self.assertEqual([text for _, text in outcome.failures + outcome.errors], [])
        self.assertGreaterEqual(len(seen), at_least)
        return {c["rule_id"] for r in seen for c in r["checks"] if not c["passed"]}

    def test_every_field_and_input(self):
        failed = self.replay(base.RoutingTests, base.FieldRuleTests, base.Gate1Tests, base.Gate2Tests, base.Gate3Tests,
                             base.Gate4Tests, base.ErrorHistoryTests, base.HandoffTests, base.OutputTests, base.TemplateTests,
                             flow.EngineInputTests, messages.WhereTests, messages.WordingTests,
                             scenarios.S1RepeatErrorAcrossPullRequests, scenarios.S2NewProjectFromZero,
                             scenarios.S3SwapMethodAndEntry, scenarios.S4MinorModeBypass, scenarios.S5StaleArtifacts,
                             scenarios.S6IrreversibleSchema, scenarios.S7KnowledgeWriteBack, at_least=500)
        # 舊引擎的每一條規則都至少有一次沒過的對照，否則「一樣」只是沒測到。
        rules = set(re.findall(r'"((?:META|MINOR|G[1-4])-\d\d[A-Z]?)"', OLD.source))
        self.assertGreater(len(rules), 60)
        self.assertEqual(rules - failed, set())

    def test_whole_flow(self):
        failed = self.replay(flow.FlowTests, flow.FirstWiringTests, flow.BrokenTargetTests, flow.UnusedDefaultTests,
                             flow.UnusedHistoryCountTests, flow.ListedPathTests, messages.StaleSheetTests,
                             messages.StaleMinorSheetTests, messages.RemovedItemTests, messages.StrictFileTests,
                             at_least=80)
        self.assertLessEqual({"META-04", "META-05", "META-12", "META-13", "G4-03"}, failed)

    def test_duplicate_workflow_does_not_enable_folders(self):
        self.replay(DuplicateWorkflowVerdict, at_least=1)

    def test_unreadable_standards(self):
        self.assertLessEqual({"META-00", "META-12", "META-13", "G4-00H"}, self.replay(flow.TableTests, at_least=40))


if __name__ == "__main__":
    unittest.main()
