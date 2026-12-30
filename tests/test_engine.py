"""引擎測試：每條規則都同時驗證「該過的過」與「該擋的擋」。"""
import contextlib
import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine"))

import scan_leaks  # noqa: E402
import verify_gates as vg  # noqa: E402
import weekly_antirot as wa  # noqa: E402

GATE1 = {
    "change_id": "c-1",
    "business_problem": "校稿後改單沒有紀錄，造成重印",
    "p1_success": {
        "primary_metric": "無紀錄改單從每週 5 次降到 0 次",
        "counter_metrics": ["一般改單處理時間不超過 2 分鐘"],
        "stop_loss_line": "處理時間超過 5 分鐘就關閉",
        "exception_escape_hatch": "主管特批",
        "error_and_edge_handling": "缺少核准人就擋下",
        "verification_timing": "上線後第 14 天",
        "if_p_then_q": "若改單都有紀錄，則重印會減少",
        "out_of_scope": ["線上付款"],
        "stakeholder_win_win": "業務少重印，客戶拿到對的成品",
    },
    "p2_direction": {
        "restated_problem": "要先擋住沒有紀錄的改單",
        "conversation_alignment_confirmed": True,
        "unasked_assumptions_treated_as_decided": [],
    },
    "risk_classification": {
        "technical_feasibility": {"assessed": True, "hurts_core_or_irreversible_schema": False,
                                  "owner": "bot", "reviewer_model": "gemini-x"},
        "routine_usability": {"assessed": True, "owner": "bot", "reviewer_model": "gemini-x"},
        "new_flow_usability": {"touched": False, "owner": "ceo"},
        "business_value": {"touched": False, "owner": "ceo"},
        "business_viability_irreversible": {"touched": False, "owner": "ceo"},
    },
    "ceo_approvals": [],
    "premortem_unknowns": {
        "author_model": "claude-x",
        "reviewer_model": "gemini-x",
        "premortem_reviewed_by_other_model": True,
        "premortem_review_summary": "已審，指出同時改單的風險",
        "four_roles": {"frontline_opponent": "太慢", "extreme_edge_tester": "同時改單",
                       "system_reality_checker": "舊單沒有版本", "business_guardrail_auditor": "特批被濫用"},
        "top_unknowns": [{"concrete_case": "客戶在校稿確認後 10 分鐘要求加印 500 張",
                          "consequence_if_ignored": "印錯", "options_ab_and_recommendation": "A 擋 B 特批，建議 B"}],
    },
}
GATE2 = {
    "change_id": "c-1",
    "spec_summary": "改單前檢查狀態",
    "out_of_scope": ["付款"],
    "system_impact_table": [{"module": "改單", "status": "modify", "conflict_notes": "無"}],
    "knowledge_citations": [{"rule_id": "R1", "file_path": "knowledge/rules.md", "recorded_sha256": ""}],
    "p1_p2_knowledge_baseline": {"knowledge/rules.md": ""},
    "triggers_external_benchmark": True,
    "external_benchmark": {
        "benchmarks": [{"name": n, "source_ref": "https://example.com", "similarities": "同", "differences": "異",
                        "why_they_do_it": "因"} for n in ("甲", "乙")],
        "track_switch_alternative": "改為重開新單",
        "prototype_stress_test": {"prototype_path": "prototype/p.html", "normal_cases": ["1", "2", "3"],
                                  "tricky_edge_cases": ["1", "2"]},
    },
}
GATE3 = {
    "change_id": "c-1",
    "author_model": "claude-x",
    "reviewer_model": "gemini-x",
    "empirical_evidence": [{"item": "測試", "status": "verified", "proof_ref": "tests/guard.py"}],
    "senior_pm_perspective": "先看誰會繞過流程",
    "blind_review": {
        "blind_inputs_only": True, "fake_compliance_checked": True, "raw_verdict": "PASS",
        "raw_report_excerpt": "原文",
        "drift_findings": [{"type": "missing", "description": "缺", "resolution_status": "resolved",
                            "resolution_note": "已補"}],
    },
    "reconciliation_table": [{"ceo_requirement": "擋", "delivered_evidence": "有擋", "status": "pass"}],
    "indirect_design_metrics": {"ceo_spot_check_status": "completed", "ceo_spot_check_bugs_found": 0, "ceo_decision_rounds": 1,
                                "design_items_mapped_to_goal_ratio": 1.0},
}
GATE4 = {
    "change_id": "c-1",
    "no_errors_confirmed": False,
    "errors": [{"id": "E1", "trigger_condition": "校稿後改單", "root_cause": "沒檢查", "category": "P1",
                "occurrence_count": 1, "high_loss": True, "upgraded_to_check": True,
                "new_check_or_test_ref": "tests/guard.py"}],
}
CARD = {"change_id": "c-1", "change_summary": "改字", "author_model": "claude-x", "touches_ceo_risks": False,
        "verification_evidence": "已開啟頁面確認"}


def put(data, path, value):
    """依 a.b.0.c 路徑改值；value 為 DROP 時刪除。"""
    keys = [int(k) if k.isdigit() else k for k in path.split(".")]
    for key in keys[:-1]:
        data = data[key]
    if value is DROP:
        del data[keys[-1]]
    else:
        data[keys[-1]] = value


DROP = object()


class GateCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name)
        self.pr = self.repo / "changes" / "current"
        for name, text in (("knowledge/rules.md", "規則一"), ("knowledge/other.md", "其他"),
                           ("prototype/p.html", "<html>"), ("tests/guard.py", "pass")):
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.pr.mkdir(parents=True)
        self.gates = [copy.deepcopy(g) for g in (GATE1, GATE2, GATE3, GATE4)]
        digest = vg.sha256_of(self.repo / "knowledge/rules.md")
        self.gates[1]["knowledge_citations"][0]["recorded_sha256"] = digest
        self.gates[1]["p1_p2_knowledge_baseline"]["knowledge/rules.md"] = digest

    def write(self, name, data):
        (self.pr / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def major(self, meta=None, **kwargs):
        self.write("change-meta.json", dict({"change_id": "c-1", "mode": "major", "handoff_issue": 1}, **(meta or {})))
        for name, data in zip(vg.GATE_FILES.values(), self.gates):
            self.write(name, data)
        return vg.run(self.repo, self.pr, **kwargs)

    def minor(self, card=None, **kwargs):
        self.write("change-meta.json", {"change_id": "c-1", "mode": "minor"})
        self.write("short-card.json", dict(CARD, **(card or {})))
        return vg.run(self.repo, self.pr, **kwargs)

    def failed(self, result):
        return {c["rule_id"] for c in result["checks"] if not c["passed"]}

    def assert_blocked(self, result, rule):
        self.assertEqual(result["result"], "FAIL")
        self.assertIn(rule, self.failed(result))


class RoutingTests(GateCase):
    def test_valid_major_passes(self):
        result = self.major()
        self.assertEqual(self.failed(result), set())
        self.assertEqual(result["result"], "PASS")

    def test_valid_minor_passes(self):
        self.assertEqual(self.minor()["result"], "PASS")

    def test_minor_rules(self):
        for key, value, rule in (("change_summary", "", "MINOR-02"), ("author_model", " ", "MINOR-03"),
                                 ("touches_ceo_risks", True, "MINOR-04"), ("touches_ceo_risks", None, "MINOR-04"),
                                 ("verification_evidence", [], "MINOR-05")):
            with self.subTest(rule=rule, value=value):
                self.assert_blocked(self.minor({key: value}), rule)

    def test_missing_or_bad_meta(self):
        self.assert_blocked(vg.run(self.repo, self.pr), "META-01")
        self.write("change-meta.json", {"mode": "tiny"})
        self.assert_blocked(vg.run(self.repo, self.pr), "META-02")
        (self.pr / "change-meta.json").write_text("{壞掉", encoding="utf-8")
        self.assert_blocked(vg.run(self.repo, self.pr), "META-01")

    def test_cannot_downgrade_major(self):
        self.assert_blocked(self.major(mode="minor"), "META-03")

    def test_force_major_on_minor(self):
        self.assert_blocked(self.minor(mode="major"), "G1-00")

    def test_each_gate_file_is_required(self):
        for number, name in enumerate(vg.GATE_FILES.values(), 1):
            with self.subTest(name=name):
                self.major()
                (self.pr / name).unlink()
                self.assert_blocked(vg.run(self.repo, self.pr), "G%d-00" % number)

    def test_changed_files_block_stale_artifacts(self):
        folder = "changes/current/"
        for run, names in ((self.minor, ["change-meta.json", "short-card.json"]),
                           (self.major, ["change-meta.json"] + list(vg.GATE_FILES.values()))):
            changed = [folder + n for n in names]
            self.assertEqual(run(changed_files=changed)["result"], "PASS")
            for missing in changed:
                with self.subTest(missing=missing):
                    self.assert_blocked(run(changed_files=[c for c in changed if c != missing]), "META-04")

    def test_change_id_must_exist_and_match_everywhere(self):
        for gate in self.gates:
            for value in ("c-0", None):
                gate["change_id"] = value
                self.assert_blocked(self.major(), "META-07")
            gate["change_id"] = "c-1"
        self.assert_blocked(self.minor({"change_id": "c-0"}), "META-07")
        self.write("change-meta.json", {"mode": "minor", "change_id": "  "})
        self.assert_blocked(vg.run(self.repo, self.pr), "META-06")

    def test_major_only_paths_block_minor(self):
        config = self.repo / "project-gate.json"
        config.write_text(json.dumps({"major_only_paths": ["knowledge/"]}), encoding="utf-8")
        self.assert_blocked(self.minor(changed_files=["changes/current/change-meta.json",
                                                       "changes/current/short-card.json", "knowledge/rules.md"]),
                            "META-05")

    def test_missing_config_is_reported(self):
        self.assert_blocked(self.minor(config_path=self.repo / "none.json"), "META-00")


class FieldRuleTests(GateCase):
    """逐條把合格資料改壞一處，確認對應規則會擋。"""
    CASES = [
        (0, "business_problem", "", "G1-01"),
        (0, "p1_success.primary_metric", "", "G1-02"),
        (0, "p1_success.primary_metric", "優化體驗", "G1-03"),
        (0, "p1_success.primary_metric", "提升效率 V2", "G1-03"),
        (0, "p1_success.counter_metrics", [], "G1-04"),
        (0, "p1_success.counter_metrics", DROP, "G1-04"),
        (0, "p1_success.stop_loss_line", "", "G1-05"),
        (0, "p1_success.exception_escape_hatch", "", "G1-06"),
        (0, "p1_success.error_and_edge_handling", "", "G1-07"),
        (0, "p1_success.verification_timing", "", "G1-08"),
        (0, "p1_success.if_p_then_q", "", "G1-09"),
        (0, "p1_success.out_of_scope", [], "G1-10"),
        (0, "p2_direction.restated_problem", "", "G1-11"),
        (0, "p2_direction.conversation_alignment_confirmed", "true", "G1-12"),
        (0, "p2_direction.unasked_assumptions_treated_as_decided", ["假設"], "G1-13"),
        (0, "p2_direction.unasked_assumptions_treated_as_decided", DROP, "G1-13"),
        (0, "premortem_unknowns.reviewer_model", "claude-other", "G1-14"),
        (0, "premortem_unknowns.top_unknowns", [], "G1-15"),
        (0, "premortem_unknowns.top_unknowns", GATE1["premortem_unknowns"]["top_unknowns"] * 4, "G1-15"),
        (0, "premortem_unknowns.top_unknowns.0.concrete_case", "可能出錯", "G1-16"),
        (0, "premortem_unknowns.top_unknowns.0.consequence_if_ignored", "", "G1-17"),
        (0, "premortem_unknowns.top_unknowns.0.options_ab_and_recommendation", "", "G1-18"),
        (0, "risk_classification.technical_feasibility.assessed", False, "G1-RISK-technical_feasibility"),
        (0, "risk_classification.routine_usability.owner", "ceo", "G1-RISK-routine_usability"),
        (0, "risk_classification.new_flow_usability.touched", DROP, "G1-RISK-new_flow_usability"),
        (0, "risk_classification.business_value.owner", "bot", "G1-RISK-business_value"),
        (0, "risk_classification.business_viability_irreversible", DROP, "G1-RISK-business_viability_irreversible"),
        # L1：清單裡塞空白或非文字
        (0, "p1_success.counter_metrics", ["   "], "G1-04"),
        (0, "p1_success.counter_metrics", [False], "G1-04"),
        (0, "p1_success.out_of_scope", [123], "G1-10"),
        (0, "p1_success.out_of_scope", ["有效", {}], "G1-10"),
        (1, "out_of_scope", ["\u200b"], "G2-02"),
        (1, "external_benchmark.prototype_stress_test.normal_cases", ["一", "二", "。"], "G2-16"),
        (1, "external_benchmark.prototype_stress_test.tricky_edge_cases", ["一", " "], "G2-17"),
        (1, "system_impact_table", ["文字"], "G2-03"),
        # L3：風險審查者要是另一家模型
        (0, "risk_classification.technical_feasibility.reviewer_model", "claude-other", "G1-23"),
        (0, "risk_classification.routine_usability.reviewer_model", "隨便寫", "G1-23"),
        (0, "risk_classification.technical_feasibility.hurts_core_or_irreversible_schema", True, "G1-22"),
        # L4：事前驗屍完成鎖
        (0, "premortem_unknowns.premortem_reviewed_by_other_model", False, "G1-19"),
        (0, "premortem_unknowns.premortem_reviewed_by_other_model", DROP, "G1-19"),
        (0, "premortem_unknowns.premortem_review_summary", " ", "G1-20"),
        (0, "p1_success.stakeholder_win_win", "", "G1-21"),
        # L7：標竿欄位要是文字
        (1, "external_benchmark.benchmarks.0.similarities", False, "G2-13"),
        (1, "external_benchmark.benchmarks.0.differences", {}, "G2-13"),
        (1, "external_benchmark.benchmarks.0.why_they_do_it", "   ", "G2-13"),
        (1, "spec_summary", "", "G2-01"),
        (1, "out_of_scope", [], "G2-02"),
        (1, "system_impact_table", [], "G2-03"),
        (1, "system_impact_table.0.status", "new", "G2-04"),
        (1, "knowledge_citations", [], "G2-05"),
        (1, "knowledge_citations.0.rule_id", "", "G2-06"),
        (1, "knowledge_citations.0.file_path", "knowledge/none.md", "G2-07"),
        (1, "knowledge_citations.0.file_path", "../outside.md", "G2-07"),
        (1, "knowledge_citations.0.recorded_sha256", "0" * 64, "G2-08"),
        (1, "p1_p2_knowledge_baseline", {}, "G2-08"),
        (1, "triggers_external_benchmark", DROP, "G2-11"),
        (1, "external_benchmark.benchmarks", [{"name": "只有一個"}], "G2-12"),
        (1, "external_benchmark.benchmarks.0.source_ref", "", "G2-13"),
        (1, "external_benchmark.track_switch_alternative", "", "G2-14"),
        (1, "external_benchmark.prototype_stress_test.prototype_path", "none.html", "G2-15"),
        (1, "external_benchmark.prototype_stress_test.normal_cases", ["1", "2"], "G2-16"),
        (1, "external_benchmark.prototype_stress_test.tricky_edge_cases", ["1"], "G2-17"),
        (2, "reviewer_model", "anthropic/claude-other", "G3-01"),
        (2, "reviewer_model", "unknown-model", "G3-01"),
        (2, "empirical_evidence", [], "G3-02"),
        (2, "empirical_evidence.0.status", "maybe", "G3-03"),
        (2, "empirical_evidence.0.proof_ref", "", "G3-03"),
        (2, "blind_review.blind_inputs_only", False, "G3-04"),
        (2, "blind_review.fake_compliance_checked", False, "G3-05"),
        (2, "blind_review.drift_findings", DROP, "G3-06"),
        (2, "blind_review.drift_findings.0.resolution_status", "open", "G3-07"),
        (2, "blind_review.drift_findings.0.type", "other", "G3-07"),
        (2, "blind_review.raw_verdict", "PENDING", "G3-08"),
        (2, "blind_review.raw_report_excerpt", "", "G3-09"),
        (2, "reconciliation_table", [], "G3-10"),
        (2, "reconciliation_table.0.status", "fail", "G3-11"),
        (2, "indirect_design_metrics.ceo_spot_check_bugs_found", True, "G3-12"),
        (2, "indirect_design_metrics.ceo_decision_rounds", 0, "G3-13"),
        (2, "indirect_design_metrics.design_items_mapped_to_goal_ratio", 0.9, "G3-14"),
        (2, "senior_pm_perspective", "", "G3-15"),
        (2, "indirect_design_metrics.ceo_spot_check_status", DROP, "G3-16"),
        (2, "indirect_design_metrics.ceo_spot_check_bugs_found", None, "G3-12"),
        (3, "errors", [], "G4-01"),
        (3, "no_errors_confirmed", True, "G4-01"),
        (3, "errors.0.category", "其他", "G4-02"),
        (3, "errors.0.occurrence_count", 0, "G4-02"),
        (3, "errors.0.upgraded_to_check", False, "G4-03"),
        (3, "errors.0.new_check_or_test_ref", "tests/none.py", "G4-03"),
    ]

    def test_every_field_rule_blocks(self):
        for gate, path, value, rule in self.CASES:
            with self.subTest(path=path, rule=rule):
                original = copy.deepcopy(self.gates)
                put(self.gates[gate], path, copy.deepcopy(value) if value is not DROP else DROP)
                self.assert_blocked(self.major(), rule)
                self.gates = original

    def test_each_premortem_role_required(self):
        for role in vg.PREMORTEM_ROLES:
            with self.subTest(role=role):
                original = copy.deepcopy(self.gates)
                put(self.gates[0], "premortem_unknowns.four_roles." + role, "")
                self.assert_blocked(self.major(), "G1-ROLE-" + role)
                self.gates = original

    def test_wrong_shapes_never_crash(self):
        for index in range(4):
            for value in ("字串", 1, None, [1, "x"], {}):
                for key in list(self.gates[index]):
                    with self.subTest(gate=index + 1, key=key, value=value):
                        original = copy.deepcopy(self.gates)
                        self.gates[index][key] = value
                        self.assertIn(self.major()["result"], ("PASS", "FAIL"))
                        self.gates = original


class Gate1Tests(GateCase):
    def test_measurable_metrics(self):
        for text in ("錯誤率低於 1%", "處理時間 ≤ 30", "３０ 秒內完成", "提升效率：從 10 分鐘變 5 分鐘",
                     "2026 年底前，退件從每週 8 件降到 2 件", "客單價達到 2000 元", "3 個月內退件少於 5 件"):
            with self.subTest(text=text):
                self.gates[0]["p1_success"]["primary_metric"] = text
                self.assertEqual(self.major()["result"], "PASS")

    def test_dates_and_years_are_not_measurements(self):
        for text in ("2026年優化體驗", "2026 優化體驗", "在 2026-12-27 前優化體驗", "2026/12/27 優化體驗", "2026年12月27日優化體驗",
                     "達到 2026 年標準", "12 月優化體驗", "民國 115 年優化體驗", "第 2 天優化體驗", "２０２６年度優化體驗"):
            with self.subTest(text=text):
                self.gates[0]["p1_success"]["primary_metric"] = text
                self.assert_blocked(self.major(), "G1-03")

    def test_every_ceo_risk_needs_its_own_approval(self):
        for name, flag in vg.CEO_RISK_FLAGS:
            with self.subTest(name=name):
                original = copy.deepcopy(self.gates)
                self.gates[0]["risk_classification"][name].update({flag: True, "owner": "ceo"})
                rule = "G1-CEO-" + name
                self.assert_blocked(self.major(), rule)
                good = {"risk_categories": [name], "decision_quote": "同意", "approved_date": "2026-01-02"}
                for bad in ({"decision_quote": ""}, {"approved_date": "2026-13-01"}, {"approved_date": "2999-01-01"},
                            {"risk_categories": ["routine_usability"]}):
                    self.gates[0]["ceo_approvals"] = [dict(good, **bad)]
                    self.assert_blocked(self.major(), rule)
                self.gates[0]["ceo_approvals"] = [good]
                self.assertEqual(self.major()["result"], "PASS")
                self.gates = original

    def test_model_families(self):
        for name, family in (("claude-opus-5", "claude"), ("anthropic/claude-x", "claude"), ("Gemini-Pro", "gemini"),
                             ("gpt5", "openai"), ("openai/o3-mini", "openai"), ("grok-4", "grok"),
                             ("deepseek-v3", "deepseek"), ("mystery", None), ("claude-gemini", None), ("", None)):
            self.assertEqual(vg.model_family(name), family, name)


class Gate2Tests(GateCase):
    def test_changed_knowledge_expires_goal_and_direction(self):
        (self.repo / "knowledge/rules.md").write_text("規則改了", encoding="utf-8")
        result = self.major()
        self.assert_blocked(result, "G2-08")
        self.assertIn("P1（目標）與 P2（方向）就過期", vg.to_markdown(result))

    def test_baseline_covers_files_that_are_not_cited(self):
        other = self.repo / "knowledge/other.md"
        self.gates[1]["p1_p2_knowledge_baseline"]["knowledge/other.md"] = vg.sha256_of(other)
        self.assertEqual(self.major()["result"], "PASS")
        other.write_text("改了", encoding="utf-8")
        self.assert_blocked(self.major(), "G2-08")
        other.unlink()
        self.assert_blocked(self.major(), "G2-08")

    def test_markers_blocked_in_meta_and_card(self):
        self.major()
        self.write("change-meta.json", {"change_id": "c-1", "mode": "major", "handoff_issue": 1, "title": "待確認"})
        self.assert_blocked(vg.run(self.repo, self.pr), "G2-09")
        self.assert_blocked(self.minor({"verification_evidence": "尚未查證"}), "MINOR-06")

    def test_markers_blocked_in_evidence_fields(self):
        self.gates[2]["empirical_evidence"][0]["proof_ref"] = "TBD"
        self.assert_blocked(self.major(), "G2-09")
        self.gates[2]["empirical_evidence"][0]["proof_ref"] = "有"
        self.gates[2]["reconciliation_table"][0]["delivered_evidence"] = "UNVERIFIED"
        self.assert_blocked(self.major(), "G2-09")

    def test_unresolved_markers_in_every_gate(self):
        for gate, marker in ((0, "尚未查證"), (1, "待確認"), (2, "unverified"), (3, "TBD"), (1, "尚未 查證"), (0, "ＴＢＤ")):
            with self.subTest(marker=marker):
                original = copy.deepcopy(self.gates)
                self.gates[gate]["extra"] = {"deep": ["前提" + marker]}
                self.assert_blocked(self.major(), "G2-09")
                self.gates = original

    def test_policy_text_is_exempt(self):
        self.gates[1]["rule_description"] = "出現 TBD 就擋"
        self.gates[1]["notes_about_policy"] = {"note": "待確認"}
        self.assertEqual(self.major()["result"], "PASS")

    def test_benchmark_not_needed(self):
        self.gates[1]["triggers_external_benchmark"] = False
        del self.gates[1]["external_benchmark"]
        self.assert_blocked(self.major(), "G2-18")
        self.gates[1]["skip_reason"] = "只改文字"
        self.assertEqual(self.major()["result"], "PASS")

    def test_big_risk_needs_explicit_skip_reason(self):
        self.gates[1]["triggers_external_benchmark"] = False
        for name in ("new_flow_usability", "business_viability_irreversible"):
            with self.subTest(name=name):
                original = copy.deepcopy(self.gates)
                self.gates[0]["risk_classification"][name]["touched"] = True
                self.gates[0]["ceo_approvals"] = [{"risk_categories": [name], "decision_quote": "同意",
                                                   "approved_date": "2026-01-02"}]
                self.gates[1]["skip_reason"] = "趕時間"
                self.assert_blocked(self.major(), "G2-19")
                self.gates[1]["skip_reason"] = "這不是新流程，只是把既有步驟換順序"
                self.assertEqual(self.major()["result"], "PASS")
                self.gates = original

    def test_config_limits_citations(self):
        config = self.repo / "project-gate.json"
        config.write_text(json.dumps({"knowledge_dir": "knowledge", "must_cite": ["knowledge/other.md"]}),
                          encoding="utf-8")
        self.assert_blocked(self.major(), "G2-10")
        config.write_text(json.dumps({"knowledge_dir": "prototype"}), encoding="utf-8")
        self.assert_blocked(self.major(), "G2-07")


class Gate3Tests(GateCase):
    def test_pending_spot_check_may_be_null(self):
        self.gates[2]["indirect_design_metrics"].update(ceo_spot_check_status="pending", ceo_spot_check_bugs_found=None)
        self.assertEqual(self.major()["result"], "PASS")

    def test_spot_check_count_must_match_status(self):
        for status, bugs, ok in (("pending", None, True), ("pending", 0, False), ("pending", 2, False),
                                 ("pending", -1, False), ("pending", "0", False), ("pending", False, False),
                                 ("completed", 0, True), ("completed", 3, True), ("completed", None, False),
                                 ("completed", -1, False), ("completed", "0", False), ("completed", True, False),
                                 ("later", None, False), (None, 0, False)):
            with self.subTest(status=status, bugs=bugs):
                self.gates[2]["indirect_design_metrics"].update(ceo_spot_check_status=status,
                                                                ceo_spot_check_bugs_found=bugs)
                result = self.major()
                if ok:
                    self.assertEqual(result["result"], "PASS")
                else:
                    self.assert_blocked(result, "G3-12")


class Gate4Tests(GateCase):
    def error(self, **changes):
        self.gates[3]["errors"][0].update(changes)

    def test_no_errors(self):
        self.gates[3] = {"change_id": "c-1", "no_errors_confirmed": True, "errors": []}
        self.assertEqual(self.major()["result"], "PASS")

    def test_first_low_loss_error_only_needs_log(self):
        self.error(high_loss=False, upgraded_to_check=False, new_check_or_test_ref="")
        self.assertEqual(self.major()["result"], "PASS")

    def test_false_upgrade_claim(self):
        self.error(high_loss=False, new_check_or_test_ref="tests/none.py")
        self.assert_blocked(self.major(), "G4-04")

    def test_repeat_needs_check(self):
        self.error(high_loss=False, occurrence_count=2, upgraded_to_check=False)
        self.assert_blocked(self.major(), "G4-03")

    def test_repeat_split_into_two_rows(self):
        self.error(high_loss=False, upgraded_to_check=False, new_check_or_test_ref="")
        for variant in ("E1", "E1 ", " e1", "Ｅ1"):
            with self.subTest(variant=variant):
                self.gates[3]["errors"][1:] = [dict(self.gates[3]["errors"][0], id=variant)]
                self.assert_blocked(self.major(), "G4-03")

    def test_check_must_be_executable(self):
        for name, content, ok in (("docs/rule.md", "x", False), ("tests/notes.txt", "x", False), ("tests/readme.md", "x", False),
                                  ("tests/empty.py", "", False), ("data/a.json", "{}", False),
                                  ("scripts/check.sh", "true", True), (".github/workflows/a.yml", "on: push", True),
                                  ("tests/cases.json", "{}", True)):
            with self.subTest(name=name):
                path = self.repo / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
                self.error(new_check_or_test_ref=name)
                result = self.major()
                if ok:
                    self.assertEqual(result["result"], "PASS")
                else:
                    self.assert_blocked(result, "G4-03")


class ErrorHistoryTests(GateCase):
    def history(self, content, path="changes/error-history.json"):
        self.config = self.repo / "project-gate.json"
        self.config.write_text(json.dumps({"error_history_path": path}), encoding="utf-8")
        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
        (self.repo / "changes/error-history.json").write_text(text, encoding="utf-8")
        self.gates[3]["errors"][0].update(high_loss=False, upgraded_to_check=False, new_check_or_test_ref="")

    def test_past_and_current_counts_are_added(self):
        for past_id in ("E1", " e1 ", "Ｅ１"):
            with self.subTest(past_id=past_id):
                self.history({"errors": [{"id": past_id, "occurrence_count": 2}]})
                result = self.major()
                self.assert_blocked(result, "G4-03")
                self.assertIn("歷史累計 2 次 + 本次 1 次 = 共 3 次", vg.to_markdown(result))
        self.gates[3]["errors"][0].update(upgraded_to_check=True, new_check_or_test_ref="tests/guard.py")
        self.assertEqual(self.major()["result"], "PASS")

    def test_unrelated_or_empty_history_passes(self):
        for errors in ([], [{"id": "E9", "occurrence_count": 5}]):
            self.history({"errors": errors})
            self.assertEqual(self.major()["result"], "PASS")

    def test_bad_history_is_blocked_without_crashing(self):
        for content in ("{壞掉", [], {}, {"errors": {}}, {"errors": ["x"]}, {"errors": [{"id": " ", "occurrence_count": 1}]},
                        {"errors": [{"id": "E1"}]}, {"errors": [{"id": "E1", "occurrence_count": 0}]},
                        {"errors": [{"id": "E1", "occurrence_count": True}]}):
            with self.subTest(content=content):
                self.history(content)
                self.assert_blocked(self.major(), "G4-00H")
        for path in ("../error-history.json", "/error-history.json", "changes/none.json", "changes", "", 3):
            with self.subTest(path=path):
                self.history({"errors": []}, path)
                self.assert_blocked(self.major(), "G4-00H")

    def test_projects_without_history_are_unchanged(self):
        rules = {c["rule_id"] for c in self.major()["checks"]}
        self.assertNotIn("G4-00H", rules)


CARD_BODY = "\n\n".join("### %d. %s\n- 內容 %d" % (n, name, n) for n, name in enumerate(vg.HANDOFF_FIELDS, 1))
PLACE = "- 內容 3"


def issue(**changes):
    return dict({"status": "ok", "number": 1, "state": "open", "is_pull_request": False, "body": CARD_BODY}, **changes)


class HandoffTests(GateCase):
    def check(self, body=CARD_BODY, **kwargs):
        return self.major(handoff_issue_data=issue(body=body), **kwargs)

    def reason(self, result, rule):
        return next(c["reason"] for c in result["checks"] if c["rule_id"] == rule)

    def test_issue_must_be_filled(self):
        base = "https://github.com/owner/repo/"
        for value in ("", "  ", None, 0, -1, True, 1.0, "1", [1], base + "pull/1", base + "issues/0", base + "issues/1/",
                      base + "issues/1#x", base + "issues/1\n", "http://github.com/owner/repo/issues/1"):
            with self.subTest(value=value):
                self.assert_blocked(self.major({"handoff_issue": value}), "META-08")
        self.major()
        self.write("change-meta.json", {"change_id": "c-1", "mode": "major"})
        self.assert_blocked(vg.run(self.repo, self.pr), "META-08")
        for value in (1, 27, base + "issues/27"):
            with self.subTest(value=value):
                self.assertEqual(self.major({"handoff_issue": value})["result"], "PASS")
        self.assertEqual(vg.parse_handoff_issue(base + "issues/27"), ("owner/repo", 27))
        self.assertEqual(vg.parse_handoff_issue(3), (None, 3))

    def test_minor_does_not_need_an_issue(self):
        result = self.minor(handoff_issue_data={"status": "not_found"}, head_branch="x", pr_number="1")
        self.assertEqual(result["result"], "PASS")

    def test_issue_must_be_usable(self):
        self.assertEqual(self.major(handoff_issue_data=issue())["result"], "PASS")
        reasons = set()
        for data in ({"status": "not_found"}, {"status": "wrong_repo"}, {"status": "error"}, issue(is_pull_request=True),
                     issue(state="closed"), {}):
            with self.subTest(data=data):
                result = self.major(handoff_issue_data=data)
                self.assertEqual(self.failed(result), {"META-09"})
                reasons.add(self.reason(result, "META-09"))
        self.assertEqual(len(reasons), 6)
        for data in ([], "x", {"status": []}, issue(is_pull_request=None), issue(state=None)):
            with self.subTest(data=data):
                self.assertEqual(self.failed(self.major(handoff_issue_data=data)), {"META-09"})

    def test_missing_fields_are_named(self):
        for name in vg.HANDOFF_FIELDS:
            with self.subTest(name=name):
                result = self.check(CARD_BODY.replace(name, "別的標題"))
                self.assertEqual(self.failed(result), {"META-10"})
                self.assertIn("缺少欄位：「%s」" % name, self.reason(result, "META-10"))
        for body in ("", None, 3):
            self.assertEqual(self.failed(self.check(body)), {"META-10"})

    def test_empty_fields_are_named(self):
        for text in ("", "<!-- 之後補 -->", "<!--\n多行\n-->", "-", "- \n*\n+", "1.", "- [ ]\n- [x]", "---", "***", "。"):
            with self.subTest(text=text):
                result = self.check(CARD_BODY.replace("- 內容 5", text))
                self.assertEqual(self.failed(result), {"META-10"})
                self.assertIn("沒有內容：「未完成項目與下一步」", self.reason(result, "META-10"))

    def test_unresolved_fields_are_named(self):
        for marker in ("尚未查證", "待確認", "UNVERIFIED", "TBD"):
            with self.subTest(marker=marker):
                result = self.check(CARD_BODY.replace("- 內容 6", "- 原因" + marker))
                self.assertEqual(self.failed(result), {"META-10"})
                self.assertIn("未查證的內容：「已踩過的坑與排除方案」", self.reason(result, "META-10"))

    def test_heading_styles(self):
        plain = "\n".join("## %s\n內容" % name for name in vg.HANDOFF_FIELDS)
        nested = "\n".join("## %d、%s\n### 小標\n內容" % (n, name) for n, name in enumerate(vg.HANDOFF_FIELDS, 1))
        for body in (plain, nested, "前言\n\n" + CARD_BODY, CARD_BODY.replace("\n", "\r\n"), CARD_BODY + "\n## 附錄\nTBD"):
            with self.subTest(body=body[:20]):
                self.assertEqual(self.failed(self.check(body)), set())

    def test_hidden_or_quoted_card_does_not_count(self):
        for body in ("<!--\n%s\n-->" % CARD_BODY, "```\n%s\n```" % CARD_BODY, "<!-- " + CARD_BODY):
            with self.subTest(body=body[:5]):
                self.assertEqual(self.failed(self.check(body)), {"META-10"})

    def test_card_must_point_to_this_change(self):
        for text, ok in (("分支 `feat/a`", True), ("分支feat/a。", True), ("PR #12", True),
                         ("https://github.com/o/r/pull/12", True), ("分支 feat/b", False), ("feat/a-old", False),
                         ("PR #123", False), ("PR #1", False), ("/pull/120", False)):
            with self.subTest(text=text):
                result = self.check(CARD_BODY.replace(PLACE, text), head_branch="feat/a", pr_number="12")
                self.assertEqual(self.failed(result), set() if ok else {"META-11"})
        self.assertEqual(self.failed(self.check(CARD_BODY.replace(PLACE, "feat/a"), head_branch="feat/a")), set())
        self.assertEqual(self.failed(self.check(CARD_BODY.replace(PLACE, "#12"), pr_number=12)), set())
        self.assertEqual(self.failed(self.check(head_branch="(", pr_number="")), {"META-11"})

    def test_command_line(self):
        self.major()
        path = self.repo / "issue.json"
        args = ["--repo-root", str(self.repo), "--pr-dir", str(self.pr), "--json-out", str(self.repo / "r.json"),
                "--handoff-issue-json", str(path), "--head-branch", "feat/a", "--pr-number", "12"]
        good = json.dumps(issue(body=CARD_BODY.replace(PLACE, "#12")), ensure_ascii=False)
        for text, rules in ((good, set()), ("{壞掉", {"META-09"}), ("null", {"META-09"}), (None, {"META-09"})):
            with self.subTest(text=text):
                path.unlink() if text is None else path.write_text(text, encoding="utf-8")
                self.assertEqual(vg.main(args), 1 if rules else 0)
                self.assertEqual(self.failed(json.loads((self.repo / "r.json").read_text(encoding="utf-8"))), rules)


class FetchIssueTests(GateCase):
    """用假的 gh 指令驗證雲端讀取步驟，不連網。"""

    def fetch(self, stdout="", stderr="", code=0, meta=None):
        folder = self.repo / "bin"
        folder.mkdir(exist_ok=True)
        (folder / "out").write_text(stdout, encoding="utf-8")
        (folder / "err").write_text(stderr, encoding="utf-8")
        gh = folder / "gh"
        gh.write_text('#!/bin/sh\necho "$@" > "$0.args"\ncat "${0%%/*}/out"\ncat "${0%%/*}/err" >&2\nexit %d\n' % code,
                      encoding="utf-8")
        gh.chmod(0o755)
        self.write("change-meta.json", dict({"mode": "major", "handoff_issue": 7}, **(meta or {})))
        out = self.repo / "issue.json"
        if out.exists():
            out.unlink()
        subprocess.run([sys.executable, "-I", str(ROOT / "engine/fetch_handoff_issue.py"), "--meta",
                        str(self.pr / "change-meta.json"), "--repo", "Owner/repo", "--out", str(out)], check=True,
                       env=dict(os.environ, PATH=str(folder) + os.pathsep + os.environ["PATH"]))
        return json.loads(out.read_text(encoding="utf-8")) if out.exists() else None

    def test_fetch(self):
        raw = {"number": 7, "state": "open", "body": None, "repository_url": "https://api.github.com/repos/owner/repo"}
        url = "https://github.com/%s/issues/7"
        self.assertEqual(self.fetch(json.dumps(raw)),
                         {"status": "ok", "number": 7, "state": "open", "is_pull_request": False, "body": ""})
        self.assertEqual((self.repo / "bin/gh.args").read_text(encoding="utf-8").strip(), "api repos/Owner/repo/issues/7")
        self.assertTrue(self.fetch(json.dumps(dict(raw, pull_request={})))["is_pull_request"])
        self.assertEqual(self.fetch(json.dumps(raw), meta={"handoff_issue": url % "owner/REPO"})["status"], "ok")
        for expected, options in (
                ("wrong_repo", {"meta": {"handoff_issue": url % "other/repo"}}),
                ("wrong_repo", {"stdout": json.dumps(dict(raw, repository_url="https://api.github.com/repos/owner/moved"))}),
                ("not_found", {"stderr": "gh: Not Found (HTTP 404)", "code": 1}),
                ("error", {"stderr": "gh: Server Error (HTTP 500)", "code": 1}),
                ("error", {"stdout": "<html>"}), ("error", {"stdout": "[]"})):
            with self.subTest(expected=expected, options=options):
                self.assertEqual(self.fetch(**options), {"status": expected})

    def test_nothing_is_fetched_when_not_needed(self):
        for meta in ({"mode": "minor"}, {"handoff_issue": 0}, {"handoff_issue": "x"}):
            self.assertIsNone(self.fetch(meta=meta))


class OutputTests(GateCase):
    def test_cli_exit_codes_and_files(self):
        self.minor()
        args = ["--repo-root", str(self.repo), "--pr-dir", str(self.pr),
                "--json-out", str(self.repo / "r.json"), "--md-out", str(self.repo / "r.md")]
        self.assertEqual(vg.main(args), 0)
        self.assertEqual(json.loads((self.repo / "r.json").read_text(encoding="utf-8"))["result"], "PASS")
        self.minor({"touches_ceo_risks": True})
        self.assertEqual(vg.main(args), 1)
        self.assertIn("未通過", (self.repo / "r.md").read_text(encoding="utf-8"))

    def test_major_report_states_model_limit(self):
        self.assertIn(vg.MODEL_LIMIT_NOTE, vg.to_markdown(self.major()))

    def test_user_text_cannot_break_out_of_code(self):
        self.assertEqual(vg.show("a`b\n@someone"), "`a'b @someone`")


class TemplateTests(unittest.TestCase):
    def test_templates_are_valid_json_and_blank_ones_fail(self):
        names = {p.name for p in (ROOT / "templates").glob("*.json")}
        self.assertTrue(set(vg.GATE_FILES.values()) | {"change-meta.json", "short-card.json"} <= names)
        for path in (ROOT / "templates").glob("*.json"):
            json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(vg.run(ROOT, ROOT / "templates", mode="major")["result"], "FAIL")


class LeakTests(unittest.TestCase):
    def scan_text(self, text, name="a.txt"):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / name).write_text(text, encoding="utf-8")
            return {f["rule_id"] for f in scan_leaks.scan(folder)}

    def test_blocks(self):
        # 樣本用拼接組成，避免測試檔自己被掃到。
        for text, rule in (("someone" + "@" + "company.com.tw", "EMAIL"), ("/" + "Users/someone/x", "LOCAL_PATH"),
                           ("/" + "home/someone", "LOCAL_PATH"), ("C:" + "\\Users\\x", "LOCAL_PATH"),
                           ("gh" + "p_abc", "TOKEN"), ("gh" + "o_abc", "TOKEN"), ("github" + "_pat_abc", "TOKEN"),
                           ("s" + "k-abcdefgh1234", "TOKEN"), ("AK" + "IAABCDEFGH1234", "TOKEN"),
                           ("AI" + "za" + "a" * 35, "TOKEN"), ("ma" + "tt", "FRAMEWORK_LOCK"), ("use ps" + "tack", "FRAMEWORK_LOCK")):
            with self.subTest(rule=rule, text=text):
                self.assertIn(rule, self.scan_text(text))

    def test_allows(self):
        for text in ("a@example.com", "a@mail.example.org", "risk-classification", "format matter matte", "actions/checkout@v4"):
            with self.subTest(text=text):
                self.assertEqual(self.scan_text(text), set())

    def test_denylist_and_masking(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "a.txt").write_text("屬於機密公司的檔案", encoding="utf-8")
            deny = Path(folder) / "deny"
            deny.write_text("機密公司\n", encoding="utf-8")
            hits = scan_leaks.scan(folder, scan_leaks.load_denylist(deny))
            self.assertIn("DENYLIST", {h["rule_id"] for h in hits})
        self.assertEqual(scan_leaks.mask("abcdefgh"), "abcd***")

    def test_git_log(self):
        def commit(author, committer, message):
            folder = tempfile.TemporaryDirectory()
            self.addCleanup(folder.cleanup)
            for args in (["init", "-q"], ["-c", "user.name=c", "-c", "user.email=" + committer, "-c", "commit.gpgsign=false",
                                          "commit", "-q", "--allow-empty", "--author=a <%s>" % author, "-m", message]):
                subprocess.run(["git", "-C", folder.name] + args, check=True)
            return scan_leaks.scan_git_log(folder.name)

        safe, personal = "noreply" + "@users.noreply.github.com", "someone" + "@gmail.com"
        self.assertEqual(commit(safe, safe, "x\n\nCo-Authored-By: AI <noreply" + "@anthropic.com>"), [])
        self.assertEqual(len(commit(personal, safe, "x")), 1)
        self.assertEqual(len(commit(safe, personal, "x")), 1)
        self.assertEqual(len(commit(safe, safe, "x\n\nCo-Authored-By: a <%s>" % personal)), 1)

    def test_only_the_author_of_the_listed_commit_is_skipped(self):
        """放行的只有那一筆的作者欄位；同一筆的提交者與訊息、其他每一筆，都照樣要查。"""
        safe, personal = "noreply" + "@users.noreply.github.com", "someone" + "@gmail.com"
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)

        def git(*args):
            return subprocess.run(["git", "-C", folder.name, "-c", "user.name=c", "-c", "commit.gpgsign=false"] + list(args),
                                  check=True, capture_output=True).stdout.decode("utf-8").strip()

        def commit(author, committer, message):
            git("-c", "user.email=" + committer, "commit", "-q", "--allow-empty", "--author=a <%s>" % author, "-m", message)
            return git("rev-parse", "HEAD")

        def scan(*listed):
            """回傳有問題的 commit，以及印出來的字。"""
            printed = io.StringIO()
            with mock.patch.object(scan_leaks, "LEGACY_AUTHOR_EMAIL_SHAS", frozenset(listed)), \
                    contextlib.redirect_stdout(printed):
                found = [f["file"] for f in scan_leaks.scan_git_log(folder.name)]
            return found, printed.getvalue()

        git("init", "-q")
        first = commit(personal, safe, "舊的合併紀錄")
        name = "commit " + first[:10]
        self.assertEqual(scan()[0], [name])
        found, printed = scan(first)
        self.assertEqual(found, [])
        self.assertIn(first, printed)
        self.assertNotIn("@", printed)
        for close in (first[:10], first[:39], first.upper(), ""):
            self.assertEqual(scan(close), ([name], ""), close)
        for author, committer, message in ((personal, safe, "新的一筆"), (personal, personal, "x"),
                                           (personal, safe, "Co-Authored-By: a <%s>" % personal)):
            newest = commit(author, committer, message)
            self.assertEqual(scan(first)[0], ["commit " + newest[:10]], message)
            # 就算把這一筆也放行，提交者或訊息裡的信箱還是要擋
            self.assertEqual(scan(first, newest)[0], [] if message == "新的一筆" else ["commit " + newest[:10]], message)
            git("reset", "-q", "--hard", first)

    def test_listed_commits_are_exactly_the_accepted_one(self):
        self.assertEqual(scan_leaks.LEGACY_AUTHOR_EMAIL_SHAS, {"548bb4046cde85aaa534a564ca29d9e5a1fcd7e3"})

    def test_history_of_this_repo_is_clean(self):
        """實際掃到那一筆的時候要過，而且要看得到提醒。"""
        sha = "548bb4046cde85aaa534a564ca29d9e5a1fcd7e3"
        there = subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e", sha], capture_output=True).returncode == 0
        if not there and not os.environ.get("CI"):
            self.skipTest("這份 repo 沒有完整紀錄")
        with tempfile.TemporaryDirectory() as folder:
            for args in (["clone", "-q", "--no-checkout", str(ROOT), folder], ["-C", folder, "update-ref", "--no-deref", "HEAD", sha]):
                subprocess.run(["git"] + args, check=True, capture_output=True)
            printed = io.StringIO()
            with contextlib.redirect_stdout(printed):
                self.assertEqual(scan_leaks.scan_git_log(folder), [])
            self.assertEqual(printed.getvalue().count(sha), 1)

    def test_this_repo_is_clean(self):
        self.assertEqual(scan_leaks.scan(ROOT), [])


class AntirotTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.ledgers = {
            "p_errors.json": {"errors": [{"category": "reporting", "occurrence_count": 2}]},
            "check_roi.json": {"rules": [self.rule("A", 3, 0, 0, True), self.rule("B", 0, 0, 4),
                                         self.rule("C", 1, 5, 0), self.rule("D", 0, 2, 1)]},
            "ceo_attention.json": {"interruptions": [{"risk_category": "routine_usability", "count": 3},
                                                     {"risk_category": "business_value", "count": 1}],
                                   "ceo_caught_misses": 1},
            "model_quota.json": {"tasks": [
                {"family": "claude", "task_type": "bulk_coding", "risk_level": "low", "count": 3},
                {"family": "gemini", "task_type": "bulk_coding", "risk_level": "low", "description": "改字"}]},
        }

    @staticmethod
    def rule(name, catches, false_hits, idle, added=False):
        return {"rule_id": name, "description": name, "true_catches_30d": catches, "false_positives_30d": false_hits,
                "consecutive_zero_catch_weeks": idle, "added_this_week": added}

    def analyze(self):
        for name, data in self.ledgers.items():
            (self.dir / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return wa.analyze(self.dir)

    def test_proposals_and_delta(self):
        data = self.analyze()
        ids = {k: [i["rule_id"] for i in v] for k, v in data["proposals"].items()}
        self.assertEqual(ids, {"KEEP": ["A"], "MERGE": ["C"], "DELETE": ["B", "D"]})
        self.assertEqual(data["net_check_delta"], {"added": 1, "removable": 3, "net": -2, "on_target": True})

    def test_simulated_rules_do_not_count(self):
        self.ledgers["check_roi.json"]["rules"] = [self.rule("A", 1, 0, 0, True), dict(self.rule("S", 0, 0, 9), simulated=True),
                                                    dict(self.rule("T", 1, 0, 0, True), simulated=True)]
        data = self.analyze()
        self.assertEqual(data["net_check_delta"], {"added": 1, "removable": 0, "net": 1, "on_target": False})
        self.assertEqual([i["rule_id"] for i in data["simulated_proposals"]["DELETE"]], ["S"])
        self.assertIn("| 模擬示範（不計入上列數字） | KEEP", wa.to_markdown(data, "x").replace("T → ", ""))

    def test_widen_needs_three_and_majority(self):
        for low, high, expected in ((1, 0, False), (2, 0, False), (3, 2, True), (3, 3, False)):
            self.ledgers["ceo_attention.json"]["interruptions"] = [
                {"risk_category": "routine_usability", "count": low}, {"risk_category": "business_value", "count": high}]
            self.assertEqual(self.analyze()["attention"]["widen_bot_autonomy"], expected, (low, high))

    def test_scarce_quota_rules(self):
        for kind, risk, wasted in (("bulk_coding", "low", True), ("copywriting", "low", True), (None, "low", True),
                                   ("review", "low", False), ("blind_review", "low", False), ("architecture", "low", False),
                                   ("coordination", "low", False), ("copywriting", "high", False)):
            self.ledgers["model_quota.json"]["tasks"] = [{"family": "gemini", "task_type": kind, "risk_level": risk}]
            self.assertEqual(bool(self.analyze()["model_quota"]["scarce_quota_wasted_on"]), wasted, (kind, risk))

    def test_boundaries(self):
        self.assertEqual(wa.judge_rule(self.rule("X", 0, 0, 3))[0], "KEEP")
        self.assertEqual(wa.judge_rule(self.rule("X", 2, 2, 0))[0], "KEEP")

    def test_attention_and_quota(self):
        data = self.analyze()
        self.assertTrue(data["attention"]["widen_bot_autonomy"])
        self.assertTrue(data["attention"]["patch_premortem_roles"])
        self.assertEqual(data["model_quota"]["scarce_quota_wasted_on"], ["改字"])
        text = wa.to_markdown(data, "2026-01-05")
        for phrase in ("調寬 Bot 放行權限", "補洞至四角色事前驗屍視角", "改派給 Claude"):
            self.assertIn(phrase, text)

    def test_no_findings(self):
        self.ledgers["ceo_attention.json"] = {"interruptions": [{"risk_category": "business_value"}],
                                              "ceo_caught_misses": 0}
        self.ledgers["model_quota.json"]["tasks"].pop()
        data = self.analyze()
        self.assertFalse(data["attention"]["widen_bot_autonomy"])
        self.assertFalse(data["attention"]["patch_premortem_roles"])
        self.assertEqual(data["model_quota"]["scarce_quota_wasted_on"], [])

    def test_cli_and_bad_ledger(self):
        self.analyze()
        args = ["--ledgers-dir", str(self.dir), "--md-out", str(self.dir / "o.md"), "--json-out", str(self.dir / "o.json")]
        self.assertEqual(wa.main(args), 0)
        self.assertTrue((self.dir / "o.md").read_text(encoding="utf-8").startswith("## 每週防腐化健檢"))
        (self.dir / "check_roi.json").unlink()
        self.assertEqual(wa.main(args), 1)


if __name__ == "__main__":
    unittest.main()
