#!/usr/bin/env python3
"""每週防腐化健檢：讀 4 本帳，輸出一張白話摘要表。只提建議，不會自動刪規則。

用法：python3 engine/weekly_antirot.py --ledgers-dir <path> --md-out <file> --json-out <file>
"""
import argparse
import datetime
import json
import sys
from pathlib import Path

LOW_RISK = ("technical_feasibility", "routine_usability")
HIGH_RISK = ("new_flow_usability", "business_value", "business_viability_irreversible")
# 低風險打斷要累積到這個次數才建議放權，避免單一事件就改規則。
WIDEN_MIN_LOW_RISK = 3
# 稀缺額度可以用在這些工作，即使風險低。
SCARCE_MODEL_TASKS = ("review", "blind_review", "architecture", "coordination")
CATEGORY_LABELS = {"P1": "目標", "P2": "方向", "P3": "知識", "reporting": "匯報"}


class LedgerError(Exception):
    pass


def load(folder, name, list_key):
    path = Path(folder) / name
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise LedgerError("找不到帳本 %s" % name)
    except ValueError as error:
        raise LedgerError("帳本 %s 不是有效的 JSON：%s" % (name, error))
    if not isinstance(data, dict) or not isinstance(data.get(list_key), list):
        raise LedgerError("帳本 %s 缺少清單欄位 %s" % (name, list_key))
    return data


def count_of(item, key="count", default=1):
    value = item.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise LedgerError("欄位 %s 必須是 0 以上的整數：%s" % (key, json.dumps(item, ensure_ascii=False)[:80]))
    return value


def judge_rule(rule):
    """回傳 (KEEP|MERGE|DELETE, 原因)。"""
    catches = count_of(rule, "true_catches_30d", None)
    false_hits = count_of(rule, "false_positives_30d", None)
    idle = count_of(rule, "consecutive_zero_catch_weeks", None)
    if idle >= 4:
        return "DELETE", "連續 %d 週沒抓到任何問題" % idle
    if false_hits > catches:
        reason = "30 天內誤擋 %d 次，多於真正抓到的 %d 次" % (false_hits, catches)
        return ("MERGE" if catches else "DELETE"), reason
    return "KEEP", "30 天內抓到 %d 次、誤擋 %d 次" % (catches, false_hits)


def analyze(folder):
    errors = load(folder, "p_errors.json", "errors")["errors"]
    rules = load(folder, "check_roi.json", "rules")["rules"]
    attention = load(folder, "ceo_attention.json", "interruptions")
    tasks = load(folder, "model_quota.json", "tasks")["tasks"]

    distribution = {key: 0 for key in CATEGORY_LABELS}
    for item in errors:
        if item.get("category") not in distribution:
            raise LedgerError("p_errors.json 有未知分類：%s" % item.get("category"))
        distribution[item["category"]] += count_of(item, "occurrence_count")

    # 模擬規則只用來示範判斷，另外列出，不計入真實的檢查數。
    proposals = {"KEEP": [], "MERGE": [], "DELETE": []}
    simulated = {"KEEP": [], "MERGE": [], "DELETE": []}
    for rule in rules:
        if not rule.get("rule_id"):
            raise LedgerError("check_roi.json 有規則缺少 rule_id")
        action, reason = judge_rule(rule)
        group = simulated if rule.get("simulated") is True else proposals
        group[action].append({"rule_id": rule["rule_id"], "description": rule.get("description", ""), "reason": reason})
    added = [r["rule_id"] for r in rules if r.get("added_this_week") is True and r.get("simulated") is not True]
    removable = len(proposals["DELETE"]) + len(proposals["MERGE"])

    by_risk = {key: 0 for key in LOW_RISK + HIGH_RISK}
    for item in attention["interruptions"]:
        if item.get("risk_category") not in by_risk:
            raise LedgerError("ceo_attention.json 有未知風險分類：%s" % item.get("risk_category"))
        by_risk[item["risk_category"]] += count_of(item)
    low, high = sum(by_risk[k] for k in LOW_RISK), sum(by_risk[k] for k in HIGH_RISK)
    misses = count_of(attention, "ceo_caught_misses", 0)

    usage, wasted = {}, []
    for task in tasks:
        family = task.get("family")
        if not family:
            raise LedgerError("model_quota.json 有任務缺少 family")
        usage[family] = usage.get(family, 0) + count_of(task)
        if family == "gemini" and task.get("risk_level") == "low" and task.get("task_type") not in SCARCE_MODEL_TASKS:
            wasted.append(task.get("description", "未命名任務"))

    return {
        "error_distribution": distribution,
        "added_this_week": added,
        "proposals": proposals,
        "simulated_proposals": simulated,
        "net_check_delta": {"added": len(added), "removable": removable, "net": len(added) - removable,
                            "on_target": len(added) <= removable},
        "attention": {"by_risk": by_risk, "low_risk": low, "high_risk": high, "ceo_caught_misses": misses,
                      "widen_bot_autonomy": low >= WIDEN_MIN_LOW_RISK and low > high, "patch_premortem_roles": misses > 0},
        "model_quota": {"usage": usage, "scarce_quota_wasted_on": wasted},
    }


def cell(text):
    return str(text).replace("|", "／").replace("\n", " ")


def to_markdown(data, today):
    def names(items):
        return "<br>".join("%s：%s" % (i["rule_id"], i["reason"]) for i in items) or "無"

    keep = [i["rule_id"] for i in data["proposals"]["KEEP"]]
    delta, attention, quota = data["net_check_delta"], data["attention"], data["model_quota"]
    total = sum(data["error_distribution"].values())
    top = max(data["error_distribution"], key=data["error_distribution"].get)
    wasted = quota["scarce_quota_wasted_on"]
    demo = "<br>".join("%s → %s：%s" % (i["rule_id"], action, i["reason"])
                       for action in ("KEEP", "MERGE", "DELETE") for i in data["simulated_proposals"][action]) or "無"
    if attention["widen_bot_autonomy"]:
        autonomy = "**調寬 Bot 放行權限**：低風險問題由 Bot 自行決定"
    elif attention["low_risk"] > attention["high_risk"]:
        autonomy = "低風險打斷偏多，但未滿 %d 次，先觀察" % WIDEN_MIN_LOW_RISK
    else:
        autonomy = "維持現狀"
    rows = [
        ("本週錯誤", "、".join("%s %d 次" % (CATEGORY_LABELS[k], v) for k, v in data["error_distribution"].items()),
         "先處理「%s」類錯誤" % CATEGORY_LABELS[top] if total else "維持現狀"),
        ("本週新增檢查", "%d 條：%s" % (delta["added"], "、".join(data["added_this_week"]) or "無"), "下週起開始看有沒有抓到問題"),
        ("保留（KEEP）", "%d 條：%s" % (len(keep), "、".join(keep) or "無"), "不用動"),
        ("合併（MERGE）", names(data["proposals"]["MERGE"]), "併入相近規則，減少誤擋" if data["proposals"]["MERGE"] else "不用動"),
        ("刪除（DELETE）", names(data["proposals"]["DELETE"]), "同意後移除" if data["proposals"]["DELETE"] else "不用動"),
        ("檢查總數淨變化", "新增 %d、可減少 %d，淨變化 %+d" % (delta["added"], delta["removable"], delta["net"]),
         "符合持平或減少的目標" if delta["on_target"] else "超過目標（應持平或減少），下週先減後加"),
        ("模擬示範（不計入上列數字）", demo, "只用來驗證判斷，不用處理"),
        ("CEO 被打斷", "低風險 %d 次、高風險 %d 次" % (attention["low_risk"], attention["high_risk"]),
         autonomy),
        ("CEO 親自抓到的漏洞", "%d 個" % attention["ceo_caught_misses"],
         "**補洞至四角色事前驗屍視角**" if attention["patch_premortem_roles"] else "維持現狀"),
        ("模型用量", "、".join("%s %d 件" % (k, v) for k, v in sorted(quota["usage"].items())) or "無",
         "Gemini 額度用在低風險雜務：%s。改派給 Claude" % "、".join(wasted) if wasted else "分工正確"),
    ]
    lines = ["## 每週防腐化健檢（%s）" % today, "", "| 項目 | 本週結果 | 建議 |", "| --- | --- | --- |"]
    lines += ["| %s | %s | %s |" % tuple(cell(c) for c in row) for row in rows]
    lines += ["", "以上都是建議，不會自動刪除或合併任何規則。"]
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description="每週防腐化健檢")
    parser.add_argument("--ledgers-dir", required=True)
    parser.add_argument("--md-out", required=True)
    parser.add_argument("--json-out", required=True)
    args = parser.parse_args(argv)
    try:
        data = analyze(args.ledgers_dir)
    except LedgerError as error:
        print("健檢無法完成：%s" % error, file=sys.stderr)
        return 1
    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).date().isoformat()
    data["report_date"] = today
    markdown = to_markdown(data, today)
    Path(args.md_out).write_text(markdown, encoding="utf-8")
    Path(args.json_out).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(markdown)
    return 0


if __name__ == "__main__":
    sys.exit(main())
