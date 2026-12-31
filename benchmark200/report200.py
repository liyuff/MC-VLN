"""Summarize persisted decisions, keeping the first candidate distinct from retries."""

import csv
import json
import os
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .plan200 import create

_ROOT = Path(__file__).resolve().parents[1]


def now():
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def read(p):
    return json.loads(Path(p).read_bytes())


def write(p, data):
    p = Path(p).resolve()
    if p.is_relative_to(_ROOT):
        raise ValueError("Choose an output directory outside the source tree")
    temp = p.with_name(p.name + ".tmp")
    temp.write_text(data, encoding="utf8")
    os.replace(temp, p)


def save(p, data):
    write(p, json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n")


def events(base, t):
    """Read completed attempts in order. Gaps could change the first-candidate metric."""
    finished = False
    for number, path in enumerate(sorted((base / t["id"]).glob("a*/result.json")), 1):
        row = read(path)
        if row["task"] != t or row["attempt"] != number or path.parent.name != f"a{number:03}":
            raise ValueError(f"Unexpected identity in {path}")
        if finished or row["status"] not in {"pass", "rejected", "no_route", "unverified"}:
            raise ValueError(f"Unexpected outcome in {path}")
        if type(row["candidate"]) is not bool or (
            row["status"] in {"pass", "rejected"} and not row["candidate"]
        ):
            raise ValueError(f"Unexpected candidate flag in {path}")
        finished = row["status"] == "pass"
        yield row


def rate(a, b):
    return f"{a}/{b} ({100 * a / b:.2f}%)" if b else "无可判定数据"


def stats(tasks, ledger):
    """An unverified first candidate stays unknown even if a later one passes."""
    rows = [x for t in tasks for x in ledger[t["id"]]]
    initial = [next((x for x in ledger[t["id"]] if x["candidate"]), None) for t in tasks]
    seen = Counter(x["status"] if x else "no_candidate" for x in initial)
    a = seen["pass"]
    b = a + seen["rejected"]
    c = Counter(x["status"] for x in rows)
    first = sum(bool(ledger[t["id"]]) and ledger[t["id"]][0]["status"] == "pass" for t in tasks)
    return dict(
        planned=len(tasks),
        world_attempts=len(rows),
        candidates=sum(x["candidate"] for x in rows),
        first_world_pass=first,
        first_candidate_pass=a,
        first_candidate_rejected=seen["rejected"],
        first_candidate_over_planned=a / len(tasks) if tasks else None,
        first_candidate_evaluable=b,
        first_candidate_unknown=len(tasks) - b,
        slots_without_candidate=seen["no_candidate"],
        first_candidate_rate=a / b if b else None,
        all_candidate_rejected=c["rejected"],
        all_inconclusive=c["unverified"],
        replacement_pass=c["pass"] - a,
        accepted=c["pass"],
        unresolved=len(tasks) - c["pass"],
        outcomes=dict(c),
    )


def summary(base, tasks):
    base = Path(base).resolve()
    if base.is_relative_to(_ROOT):
        raise ValueError("Choose an output directory outside the source tree")
    if not tasks or len({t["id"] for t in tasks}) != len(tasks):
        raise ValueError("Expected a non-empty plan with unique task IDs")
    official_plan = tasks == create()
    if (base / "plan.json").exists() and read(base / "plan.json") != tasks:
        raise ValueError("Requested plan differs from the persisted plan")
    ledger = {t["id"]: list(events(base, t)) for t in tasks}

    def group(key):
        return {
            s: stats([t for t in tasks if t[key] == s], ledger) for s in dict.fromkeys(t[key] for t in tasks)
        }

    total = stats(tasks, ledger)
    selected = [row for t in tasks for row in ledger[t["id"]] if row["status"] == "pass"]
    count = total["accepted"]
    if (
        len({x["task"]["id"] for x in selected}) != count
        or len({x["map_check"]["fingerprint"] for x in selected}) != count
        or len({x["seed"] for x in selected}) != count
    ):
        raise ValueError("Duplicate accepted route, seed or slot")
    if any(
        not (Path(x["capture"]) / "index.jsonl").is_file()
        or not (Path(x["map"]) / "routes/batch_000001/.complete").is_file()
        for x in selected
    ):
        raise ValueError("Missing accepted trajectory or source")
    index = [
        dict(
            **x["task"],
            seed=x["seed"],
            attempt=x["attempt"],
            map=x["map"],
            capture=x["capture"],
            text=x["map_check"]["text"],
            fingerprint=x["map_check"]["fingerprint"],
            steps=x["map_check"]["steps"],
            turns=x["map_check"]["turns"],
            frames=x["replay"]["frames"],
            evidence=f"{x['task']['id']}/a{x['attempt']:03}/result.json",
        )
        for x in selected
    ]
    write(base / "accepted.jsonl", "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in index))
    with (base / "attempts.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames="id attempt seed candidate status stage message".split())
        w.writeheader()
        for t in tasks:
            for x in ledger[t["id"]]:
                w.writerow(
                    dict(
                        id=t["id"],
                        attempt=x["attempt"],
                        seed=x["seed"],
                        candidate=x["candidate"],
                        status=x["status"],
                        stage=x["stage"],
                        message=x.get("reason", ""),
                    )
                )
    pending = [t["id"] for t in tasks if not any(e["status"] == "pass" for e in ledger[t["id"]])]
    doc = dict(
        batch=base.name,
        work=str(_ROOT),
        time_bjt=now(),
        official_plan=official_plan,
        complete=not pending,
        totals=total,
        by_level=group("level"),
        by_slot=group("slot"),
        unfilled=pending,
        frames=sum(x["frames"] for x in index),
        styles=dict(Counter(x["style"] for x in index)),
        returning=sum("F" in x["skills"] for x in index),
        combinations=len({x["skills"] for x in index if len(x["skills"]) > 1}),
    )
    save(base / "summary.json", doc)
    assert len(read(base / "summary.json")["unfilled"]) == total["unresolved"]
    assert len((base / "accepted.jsonl").read_text(encoding="utf8").splitlines()) == count
    paper(base, doc)
    return doc


def paper(base, doc):
    t = doc["totals"]
    title = "MC-VLN 数据生成质量" if doc["official_plan"] else "开发样例，仅验证流程，禁止计入论文"
    if not doc["complete"]:
        title += "（未补齐，以下是阶段统计）"

    def measured(g):
        return rate(g["first_candidate_pass"], g["first_candidate_evaluable"])

    section = "论文结果段落" if doc["official_plan"] and doc["complete"] else "自动验收摘要"
    lines = [
        f"# {title}",
        "",
        f"批次 {doc['batch']}，北京时间 {doc['time_bjt']}。",
        "",
        f"## {section}",
        "",
        f"我们为 {t['planned']} 个预先分配的任务各计划生成一条独立路线，每条路线配一份英文指令。"
        "我们对通过生成器内部约束的首条候选做独立自动验收，复核世界存档、路线、英文指令与任务标签，"
        "再通过 Minecraft 参考轨迹检查实际通行、动作与指令对齐、地标可见性及适用的动态机关证据。"
        f"首条候选中有 {t['first_candidate_evaluable']} 条可判定，自动验收通过率为 {measured(t)}。"
        f"另有 {t['first_candidate_unknown']} 个任务缺少可判定的首条候选，其中 {t['slots_without_candidate']} 个没有生成完整候选。"
        f"同条件补采后，共有 {t['accepted']} 条独立路线通过验收，含补采通过的 {t['replacement_pass']} 条。",
        "",
        f"按全部计划任务计算，首条候选通过的比例为 {rate(t['first_candidate_pass'], t['planned'])}。"
        "首条候选自动验收通过率仅以可判定的样本为分母。生成器在发布候选前筛掉的路径保留在采样记录中。"
        "该指标衡量自动规则下的一致性与可执行性，不能推断人类语义判断准确率、地标识别率或模型导航成功率。",
        "",
        "## 生成与补采",
        "",
        f"- 首个世界种子直接通过的任务占 {rate(t['first_world_pass'], t['planned'])}。",
        f"- 共尝试 {t['world_attempts']} 个世界种子，产出 {t['candidates']} 条完整候选，"
        f"其中 {t['world_attempts'] - t['candidates']} 次尝试未产出完整候选。"
        f"全部轮次中明确未通过 {t['all_candidate_rejected']} 条，缺少检验证据或运行异常 {t['all_inconclusive']} 次。",
        f"- 最终配额完成率为 {rate(t['accepted'], t['planned'])}，缺口 {t['unresolved']} 条，往返 {doc['returning']} 条。",
        "",
        "| 难度或任务 | 计划 | 首条候选通过率 | 首条不可判定或缺失 | 补采通过 | 最终通过 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for name, g in [("合计", t), *doc["by_level"].items(), *doc["by_slot"].items()]:
        if g["planned"]:
            lines.append(
                f"| {name} | {g['planned']} | {measured(g)} | {g['first_candidate_unknown']} | {g['replacement_pass']} | {g['accepted']} |"
            )
    lines += [
        "",
        "01 至 06 依次为基础、空间、计数、静态障碍、动态障碍、环境交互。M07 和 H07 为记忆返回。"
        "E07、M08、H08、H09 分别组合 2、3、4、5 种能力。",
        "",
        "逐次证据见 attempts.csv 和各次 result.json。通过样本见 accepted.jsonl。",
        "",
    ]
    write(base / "paper_results.md", "\n".join(lines))
