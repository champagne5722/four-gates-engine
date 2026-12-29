"""八種例外情境的端到端測試：每一種都走完「先擋下、修好後放行」的完整過程。"""
import contextlib
import copy
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import test_engine as base

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine"))

import init_project  # noqa: E402
import verify_gates as vg  # noqa: E402
import weekly_antirot as wa  # noqa: E402

FOLDER = "changes/current/"
MINOR_FILES = [FOLDER + "change-meta.json", FOLDER + "short-card.json"]
MAJOR_FILES = [FOLDER + "change-meta.json"] + [FOLDER + n for n in vg.GATE_FILES.values()]
SHA = "0123456789abcdef0123456789abcdef01234567"


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def fill_major(repo, change_id="c-1"):
    """在專案裡填一份合格的大改動交件，引用該專案自己的知識檔。"""
    config = json.loads((repo / "project-gate.json").read_text(encoding="utf-8"))
    gates = [copy.deepcopy(g) for g in (base.GATE1, base.GATE2, base.GATE3, base.GATE4)]
    prints = {name: vg.sha256_of(repo / name) for name in config["must_cite"]}
    gates[1]["knowledge_citations"] = [{"rule_id": "R1", "file_path": n, "recorded_sha256": h} for n, h in prints.items()]
    gates[1]["p1_p2_knowledge_baseline"] = prints
    prototype = repo / "prototype/p.html"
    prototype.parent.mkdir(exist_ok=True)
    prototype.write_text("<html>", encoding="utf-8")
    gates[3] = {"no_errors_confirmed": True, "errors": []}
    pr = repo / "changes/current"
    write_json(pr / "change-meta.json", {"change_id": change_id, "mode": "major", "handoff_issue": 1})
    for name, data in zip(vg.GATE_FILES.values(), gates):
        write_json(pr / name, dict(data, change_id=change_id))


def fill_minor(repo, change_id="c-1"):
    write_json(repo / MINOR_FILES[0], {"change_id": change_id, "mode": "minor"})
    write_json(repo / MINOR_FILES[1], dict(base.CARD, change_id=change_id))


def check(repo, changed=None):
    return vg.run(repo, repo / "changes/current", changed_files=changed)


def failed(result):
    return {c["rule_id"] for c in result["checks"] if not c["passed"]}


class TempCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name) / "project"

    def init(self, *extra, target=None, name="庫存盤點提醒系統", sha=SHA):
        """用真正的指令列執行，回傳 (結束碼, 錯誤訊息)。"""
        done = subprocess.run(
            [sys.executable, str(ROOT / "engine/init_project.py"), "--target", str(target or self.repo),
             "--project-name", name, "--engine-repo", "owner/four-gates-engine", "--engine-sha", sha] + list(extra),
            capture_output=True, env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        return done.returncode, done.stderr.decode("utf-8")


class S1RepeatErrorAcrossPullRequests(base.GateCase):
    """同一個錯誤跨 PR 再犯：從留紀錄，升級成真的會擋的測試。"""
    PREVENT_TEST = (
        "import sys, unittest\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'src'))\n"
        "import tax\n"
        "class T(unittest.TestCase):\n"
        "    def test_tax_is_added_once(self):\n"
        "        self.assertEqual(tax.total([(1000, False), (1050, True)]), 2100)\n"
        "        self.assertEqual(tax.total([(10, False)]), 11)\n"
        "unittest.main()\n")
    BROKEN = "def total(lines):\n    return sum(amount for amount, taxed in lines)\n"
    FIXED = ("def total(lines):\n"
             "    return sum(amount if taxed else (amount * 105 + 50) // 100 for amount, taxed in lines)\n")

    def run_prevent_test(self, tax_code):
        (self.repo / "src").mkdir(exist_ok=True)
        (self.repo / "src/tax.py").write_text(tax_code, encoding="utf-8")
        return subprocess.run([sys.executable, "-B", str(self.repo / "tests/test_prevent_tax_01.py")],
                              capture_output=True).returncode

    def test_four_step_chain(self):
        history = self.repo / "changes/error-history.json"
        write_json(self.repo / "project-gate.json", {"error_history_path": "changes/error-history.json"})
        write_json(history, {"errors": []})
        error = {"id": "E-TAX-01", "trigger_condition": "含稅與未稅小計相加", "root_cause": "沒有先統一成含稅",
                 "category": "P3", "occurrence_count": 1, "high_loss": False, "upgraded_to_check": False,
                 "new_check_or_test_ref": ""}
        # 1. 第一次發生：留紀錄就好
        self.gates[3]["errors"] = [error]
        self.assertEqual(self.major()["result"], "PASS")
        # 2. 合併後寫進歷史
        write_json(history, {"errors": [{"id": "E-TAX-01", "occurrence_count": 1}]})
        # 3. 下一個 PR 再犯，沒有補測試：擋下
        result = self.major()
        self.assert_blocked(result, "G4-03")
        self.assertEqual(self.failed(result), {"G4-03"})
        self.assertIn("歷史累計 1 次 + 本次 1 次 = 共 2 次", vg.to_markdown(result))
        # 只宣稱有補、檔案不存在：一樣擋下
        error.update(upgraded_to_check=True, new_check_or_test_ref="tests/test_prevent_tax_01.py")
        self.assert_blocked(self.major(), "G4-03")
        # 4. 補上真的會執行的測試：放行，而且這個測試真的抓得到錯
        (self.repo / "tests/test_prevent_tax_01.py").write_text(self.PREVENT_TEST, encoding="utf-8")
        self.assertEqual(self.major()["result"], "PASS")
        self.assertNotEqual(self.run_prevent_test(self.BROKEN), 0)
        self.assertEqual(self.run_prevent_test(self.FIXED), 0)


class S2NewProjectFromZero(TempCase):
    def test_init_then_first_changes(self):
        self.assertEqual(self.init()[0], 0)
        engine_files = {p.name for p in (ROOT / "engine").glob("*.py")}
        self.assertTrue({"verify_gates.py", "weekly_antirot.py", "scan_leaks.py", "init_project.py"} <= engine_files)
        created = {p.relative_to(self.repo).as_posix() for p in self.repo.rglob("*") if p.is_file()}
        self.assertFalse(engine_files & {Path(name).name for name in created})
        self.assertEqual({n for n in created if n.endswith(".py")}, {"tests/test_smoke.py"})
        self.assertEqual({n for n in created if n.startswith("changes/templates/")},
                         {"changes/templates/" + p.name for p in (ROOT / "templates").glob("*.json")})
        workflow = (self.repo / ".github/workflows/gates.yml").read_text(encoding="utf-8")
        self.assertIn("uses: owner/four-gates-engine/.github/workflows/four-gates-check.yml@%s\n" % SHA, workflow)
        self.assertIn("engine_ref: %s\n" % SHA, workflow)
        self.assertIn("  issues: read\n", workflow)
        guide = (self.repo / "AGENTS.md").read_text(encoding="utf-8")
        template = guide.split("```markdown\n", 1)[1].split("```", 1)[0]
        self.assertEqual(list(vg.parse_handoff_card(template)), list(vg.HANDOFF_FIELDS))
        self.assertEqual(json.loads((self.repo / "project-gate.json").read_text(encoding="utf-8"))["project_name"],
                         "庫存盤點提醒系統")
        smoke = subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests"], cwd=str(self.repo),
                               capture_output=True)
        self.assertEqual(smoke.returncode, 0, smoke.stderr)

        # 只複製空白範本、沒有填：擋下
        for template in (self.repo / "changes/templates").glob("*.json"):
            write_json(self.repo / "changes/current" / template.name,
                       dict(json.loads(template.read_text(encoding="utf-8")), mode="major"))
        self.assertEqual(check(self.repo)["result"], "FAIL")
        # 合格的小改動與大改動：放行
        fill_minor(self.repo)
        self.assertEqual(failed(check(self.repo, MINOR_FILES + ["README.md"])), set())
        fill_major(self.repo)
        result = check(self.repo, MAJOR_FILES + ["src/reminder.py"])
        self.assertEqual((result["result"], result["mode"], failed(result)), ("PASS", "major", set()))

    def test_existing_files_are_never_overwritten_silently(self):
        self.assertEqual(self.init()[0], 0)
        rules = self.repo / "knowledge/business-rules.md"
        rules.write_text("使用者寫好的規則", encoding="utf-8")
        code, message = self.init()
        self.assertNotEqual(code, 0)
        self.assertIn("knowledge/business-rules.md", message)
        self.assertEqual(rules.read_text(encoding="utf-8"), "使用者寫好的規則")
        self.assertEqual(self.init("--force")[0], 0)
        self.assertNotEqual(rules.read_text(encoding="utf-8"), "使用者寫好的規則")

    def test_one_conflict_writes_nothing(self):
        self.repo.mkdir()
        (self.repo / "AGENTS.md").write_text("原本的內容", encoding="utf-8")
        self.assertNotEqual(self.init()[0], 0)
        self.assertEqual([p.name for p in self.repo.iterdir()], ["AGENTS.md"])

    def test_bad_arguments_write_nothing(self):
        for options in ({"sha": "main"}, {"sha": SHA[:39]}, {"sha": SHA.upper()}, {"sha": SHA + "\n"},
                        {"name": " "}, {"name": "甲\n乙"}):
            with self.subTest(options=options):
                self.assertNotEqual(self.init(**options)[0], 0)
                self.assertFalse(self.repo.exists())


class S3SwapMethodAndEntry(TempCase):
    def test_same_engine_accepts_every_method_and_entry(self):
        before = vg.sha256_of(ROOT / "engine/verify_gates.py")
        for method in init_project.METHODS:
            for entry in ("desktop-orchestrator", "cloud-editor", "chat-bot"):
                with self.subTest(method=method, entry=entry):
                    repo = self.repo / method / entry
                    self.assertEqual(self.init("--method", method, target=repo)[0], 0)
                    config = json.loads((repo / "project-gate.json").read_text(encoding="utf-8"))
                    self.assertEqual(config["work_method"], method)
                    self.assertIn(init_project.METHODS[method][0], (repo / "AGENTS.md").read_text(encoding="utf-8"))
                    # 換入口：入口檔換成別的工具讀的那一種，交件註明從哪裡接手
                    (repo / "CLAUDE.md").unlink()
                    (repo / "ENTRY.md").write_text("規則見 AGENTS.md（%s）\n" % entry, encoding="utf-8")
                    fill_major(repo)
                    meta = {"change_id": "c-1", "mode": "major", "handoff_issue": 1, "handoff_source": entry}
                    write_json(repo / MAJOR_FILES[0], meta)
                    self.assertEqual(failed(check(repo, MAJOR_FILES)), set())
                    # 標準沒有跟著放寬：缺盲審一樣擋下
                    gate3 = json.loads((repo / MAJOR_FILES[3]).read_text(encoding="utf-8"))
                    gate3["blind_review"]["raw_verdict"] = "PENDING"
                    write_json(repo / MAJOR_FILES[3], gate3)
                    self.assertEqual(failed(check(repo, MAJOR_FILES)), {"G3-08"})
        self.assertEqual(vg.sha256_of(ROOT / "engine/verify_gates.py"), before)


class S4MinorModeBypass(TempCase):
    def git(self, *args):
        done = subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
                               "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
                               "-c", "core.quotePath=false"] + list(args),
                              check=True, capture_output=True)
        return done.stdout.decode("utf-8").splitlines()

    def test_renaming_core_file_out_is_blocked(self):
        self.init()
        source = self.repo / "src/order_change_guard.py"
        source.parent.mkdir()
        source.write_text("def allowed(status):\n    return status == 'draft'\n" * 5, encoding="utf-8")
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        self.git("checkout", "-q", "-b", "sneak")
        self.git("mv", "src/order_change_guard.py", "moved_guard.py")
        fill_minor(self.repo)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "sneak")

        # 直接取用正式流程裡的那一行指令，流程改壞時這個測試會跟著失敗。
        action = (ROOT / "actions/verify/action.yml").read_text(encoding="utf-8")
        options = re.search(r"core\.quotePath=false (diff .+?) >", action).group(1).split()
        self.assertEqual(options, ["diff", "--no-renames", "--name-only", "HEAD^1", "HEAD"])
        changed = self.git(*options)
        self.assertIn("src/order_change_guard.py", changed)
        self.assertIn("moved_guard.py", changed)
        result = check(self.repo, changed)
        self.assertEqual(result["result"], "FAIL")
        self.assertEqual(failed(result), {"META-05"})
        # 對照組：沒有 --no-renames 時，舊路徑會消失，這正是原本的漏洞。
        self.assertNotIn("src/order_change_guard.py", self.git("diff", "-M", "--name-only", "HEAD^1", "HEAD"))

    def test_error_history_needs_major(self):
        self.init()
        fill_minor(self.repo)
        path = json.loads((self.repo / "project-gate.json").read_text(encoding="utf-8"))["error_history_path"]
        name = path + "x.json" if path.endswith("/") else path
        self.assertEqual(failed(check(self.repo, MINOR_FILES + [name])), {"META-05"})

    def test_touching_ceo_risk_is_blocked(self):
        self.init()
        fill_minor(self.repo)
        write_json(self.repo / MINOR_FILES[1], dict(base.CARD, touches_ceo_risks=True))
        self.assertEqual(failed(check(self.repo, MINOR_FILES)), {"MINOR-04"})

    def test_command_line_cannot_downgrade(self):
        self.init()
        fill_major(self.repo)
        out = self.repo / "r.json"
        with contextlib.redirect_stdout(io.StringIO()):
            code = vg.main(["--repo-root", str(self.repo), "--pr-dir", str(self.repo / FOLDER), "--mode", "minor",
                            "--json-out", str(out)])
        result = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual((code, result["result"], failed(result)), (1, "FAIL", {"META-03"}))


class S5StaleArtifacts(TempCase):
    def test_reused_artifacts_are_blocked(self):
        self.init()
        fill_major(self.repo)
        self.assertEqual(failed(check(self.repo, MAJOR_FILES + ["src/a.py"])), set())
        # 改了程式，只更新其中一份交件
        self.assertEqual(failed(check(self.repo, ["src/a.py", MAJOR_FILES[0]])), {"META-04"})
        # 全部都碰過，但其中一份還是上一次的代號
        gate2 = json.loads((self.repo / MAJOR_FILES[2]).read_text(encoding="utf-8"))
        write_json(self.repo / MAJOR_FILES[2], dict(gate2, change_id="c-0"))
        self.assertEqual(failed(check(self.repo, MAJOR_FILES + ["src/a.py"])), {"META-07"})


class S6IrreversibleSchema(TempCase):
    def test_bot_cannot_decide_alone(self):
        self.init()
        fill_major(self.repo)
        path = self.repo / MAJOR_FILES[1]
        gate1 = json.loads(path.read_text(encoding="utf-8"))
        tech = gate1["risk_classification"]["technical_feasibility"]
        tech.update(hurts_core_or_irreversible_schema=True, owner="bot")
        write_json(path, gate1)
        self.assertEqual(failed(check(self.repo)), {"G1-22", "G1-CEO-technical_feasibility"})
        # 只改負責人、沒有核准紀錄：還是擋下
        tech["owner"] = "ceo"
        write_json(path, gate1)
        self.assertEqual(failed(check(self.repo)), {"G1-CEO-technical_feasibility"})
        gate1["ceo_approvals"] = [{"risk_categories": ["technical_feasibility"], "decision_quote": "測試用的核准文字",
                                   "approved_date": "2026-01-02"}]
        write_json(path, gate1)
        self.assertEqual(check(self.repo)["result"], "PASS")


class S7KnowledgeWriteBack(TempCase):
    def test_new_rule_expires_goal_and_direction(self):
        self.init()
        fill_major(self.repo)
        self.assertEqual(check(self.repo)["result"], "PASS")
        name = "knowledge/business-rules.md"
        with (self.repo / name).open("a", encoding="utf-8") as rules:
            rules.write("| R2 | 開發中發現的新規則 | 無 | 實測 |\n")
        self.assertEqual(failed(check(self.repo)), {"G2-08"})
        path = self.repo / MAJOR_FILES[2]
        gate2 = json.loads(path.read_text(encoding="utf-8"))
        fresh = vg.sha256_of(self.repo / name)
        # 只更新其中一處指紋：還是擋下
        for item in gate2["knowledge_citations"]:
            if item["file_path"] == name:
                item["recorded_sha256"] = fresh
        write_json(path, gate2)
        self.assertEqual(failed(check(self.repo)), {"G2-08"})
        gate2["p1_p2_knowledge_baseline"][name] = fresh
        write_json(path, gate2)
        self.assertEqual(check(self.repo)["result"], "PASS")


class S8WeeklyHealthUnderStress(TempCase):
    def test_every_proposal_triggers_and_nothing_is_applied(self):
        rule = base.AntirotTests.rule
        ledgers = {
            "p_errors.json": {"errors": [{"category": "P1", "occurrence_count": 1}, {"category": "P3", "occurrence_count": 2},
                                         {"category": "reporting", "occurrence_count": 1}]},
            "check_roi.json": {"rules": [rule("new", 2, 0, 0, True), rule("idle", 0, 0, 4), rule("wrong", 0, 3, 1),
                                         rule("noisy", 1, 5, 0)]},
            "ceo_attention.json": {"interruptions": [{"risk_category": "routine_usability", "count": 3},
                                                     {"risk_category": "technical_feasibility", "count": 1},
                                                     {"risk_category": "business_value", "count": 1}],
                                   "ceo_caught_misses": 1},
            "model_quota.json": {"tasks": [
                {"family": "gemini", "task_type": "formatting", "risk_level": "low", "description": "整理表格格式"},
                {"family": "gemini", "task_type": "blind_review", "risk_level": "high"},
                {"family": "claude", "task_type": "bulk_coding", "risk_level": "low", "count": 5}]},
        }
        folder = self.repo / "ledgers"
        for name, data in ledgers.items():
            write_json(folder / name, data)
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        with contextlib.redirect_stdout(io.StringIO()):
            code = wa.main(["--ledgers-dir", str(folder), "--md-out", str(self.repo / "o.md"),
                            "--json-out", str(self.repo / "o.json")])
        self.assertEqual(code, 0)
        data = json.loads((self.repo / "o.json").read_text(encoding="utf-8"))
        self.assertEqual((data["attention"]["low_risk"], data["attention"]["high_risk"]), (4, 1))
        self.assertTrue(data["attention"]["widen_bot_autonomy"])
        self.assertTrue(data["attention"]["patch_premortem_roles"])
        self.assertEqual(data["model_quota"]["scarce_quota_wasted_on"], ["整理表格格式"])
        self.assertEqual({k: len(v) for k, v in data["proposals"].items()}, {"KEEP": 1, "MERGE": 1, "DELETE": 2})
        self.assertEqual(data["net_check_delta"], {"added": 1, "removable": 3, "net": -2, "on_target": True})
        self.assertIn("不會自動刪除或合併任何規則", (self.repo / "o.md").read_text(encoding="utf-8"))
        # 健檢只提建議：帳本內容一個字都沒有被改
        self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()}, before)


if __name__ == "__main__":
    unittest.main()
