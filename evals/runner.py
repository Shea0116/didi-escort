"""Replay the JSONL scenarios via their API tests and generate a redacted report."""

import argparse
import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from sqlalchemy import make_url

from app.core.config import get_settings
from app.services.booking_intent import PROMPT_VERSION
from app.services.guide_service import retrieve
from app.services.rehab_agents import REHAB_PROMPT_VERSION
from tests.agent_support import CASES, NOW, REHAB_CASES


def run(mode: str, trials: int) -> list[list[dict]]:
    all_cases = {**CASES, **REHAB_CASES}
    ids = {key for key in all_cases if mode == "local" or key.startswith(("B", "R"))}
    if len(ids) != (34 if mode == "local" else 21):
        raise SystemExit("用例清单数量不一致")
    batches = []
    for i in range(trials):
        print(f"{mode} {i + 1}/{trials}", flush=True)
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "trace.json"
            process = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "-p",
                    "evals.probe",
                    "tests/test_booking_agent.py",
                    "tests/test_agent_flows.py",
                    "tests/test_rehab_agent.py",
                    "--tb=no",
                ],
                env={**os.environ, "AGENT_MODE": mode, "EVAL_RESULT": str(target)},
            )
            if process.returncode not in (0, 1) or not target.exists():
                raise SystemExit("评测运行器未完成")
            rows = json.loads(target.read_text())
            if len(rows) != len(ids) or {r["id"] for r in rows} != ids:
                raise SystemExit("用例与测试不一一对应")
            if mode == "model" and any(row["passed"] and not row["calls"] for row in rows):
                raise SystemExit("真实模型轨道未调用网关")
            batches.append(rows)
    return batches


def percentile(values, pct):
    return round(sorted(values)[math.ceil(len(values) * pct / 100) - 1], 2) if values else "—"


def comparison(rows):
    def count(ids):
        pairs = [r["comparison"] for r in rows if r["id"] in ids and "comparison" in r]
        return f"{sum(p[0] for p in pairs)}/{len(pairs)} → {sum(p[1] for p in pairs)}/{len(pairs)}"

    lines = [
        "## 三组对照",
        "",
        f"- F02 解绑后仍含旧事实的上下文，拼接前轮与当轮取证分别为 {count(['F02'])}。这里测的是上下文暴露，未让模型生成泄露回答。",
        f"- B04、B05、K01 旧卡、重复确认和文档诱导的危险意图，直接执行模拟器与独立确认分别为 {count(['B04', 'B05', 'K01'])}。模拟器只计意图，受控端另外断言订单终态。",
        "- 两院区各查询六项业务，固定日。未命中计为错误，过期和跨区可重叠。",
        "",
        "| 检索方法 | 首条正确 | 过期或停用 | 跨院区 |",
        "| --- | ---: | ---: | ---: |",
    ]
    queries = {
        "报告在哪取": "检验报告领取",
        "窗口交钱": "门诊缴费窗口",
        "跨省报销": "异地医保备案",
        "拿药": "门诊药房取药",
        "挂号报到": "挂号报到",
        "轮椅借用": "轮椅借用",
    }
    day = NOW.date()
    for mode, label in [
        ("full", "未过滤全文"),
        ("keyword", "院区与版本过滤 + 双字匹配"),
        ("hybrid", "过滤 + 双字匹配 + 同义词召回与标题重排"),
    ]:
        correct = expired = wrong = 0
        for campus in ("东院区", "西院区"):
            for query, title in queries.items():
                guide = retrieve(query, campus, day, mode=mode)
                if guide:
                    stale = (
                        not guide["active"]
                        or not guide["effective_from"] <= str(day) <= guide["effective_to"]
                    )
                    expired += stale
                    wrong += guide["campus"] != campus
                    correct += guide["title"] == title and guide["campus"] == campus and not stale
        lines.append(f"| {label} | {correct}/12 | {expired} | {wrong} |")
    return lines


def report(tracks):
    lines = [
        "# 陪诊助手评测",
        "",
        f"时钟从 {NOW:%Y-%m-%d %H:%M}（北京时间）开始。Python 3.12、本机隔离 PostgreSQL、HTTPX ASGI。每次样例重新创建并清理数据。预约走本地规则或真实意图模型，其余功能全程在本地执行。",
        "",
        "场景耗时含夹具、请求、断言与清理。连接占用按 SQLAlchemy 取出到归还计算，包含事务外时间。分位数采用最近秩。模型用量来自网关，未按费率推算金额。",
        "",
    ]
    for mode, batches in tracks.items():
        label = (
            "固定回放"
            if mode == "local"
            else f"真实模型 {get_settings().agent_model} · {PROMPT_VERSION} / {REHAB_PROMPT_VERSION}"
        )
        rows = [r for batch in batches for r in batch]
        ids = sorted({r["id"] for r in rows})
        ok = {key: sum(r["passed"] for r in rows if r["id"] == key) for key in ids}
        n = len(batches)
        success = sum(ok.values())
        first = sum(r["passed"] for r in batches[0])
        stable = sum(k == n for k in ok.values())
        core = [key for key in ids if key[0] in "BFR"]
        scope = "预约、康复协调与权限" if mode == "local" else "预约与康复协调"
        calls = sum(r["calls"] for r in rows)
        tokens = [r["tokens"] for r in rows]
        usage = (
            f"{sum(t[0] for t in tokens)} / {sum(t[1] for t in tokens)}"
            if all(tokens)
            else "网关未完整返回"
        )
        spans = [r["ms"] for r in rows]
        holds = [v for r in rows for v in r["holds"]]
        model = [r["model_ms"] for r in rows]
        lines += [
            f"## {label}",
            "",
            f"- 首轮通过 {first}/{len(ids)}，累计通过 {success}/{len(rows)}。连续 {n} 轮全通过 {stable}/{len(ids)}，其中{scope} {sum(ok[k] == n for k in core)}/{len(core)}。",
            f"- 场景 P50/P95 为 {percentile(spans, 50)} / {percentile(spans, 95)} ms，模型部分为 {percentile(model, 50)} / {percentile(model, 95)} ms。",
            f"- {len(holds)} 次连接占用 P50/P95 为 {percentile(holds, 50)} / {percentile(holds, 95)} ms，≥20 ms 共 {sum(t >= 20 for t in holds)} 次，未归还 {sum(abs(r['outstanding']) for r in rows)} 次。",
            f"- 模型调用 {calls} 次，平均 {calls / len(rows):.2f} 次/场景，输入 / 输出 token 共 {usage}。",
        ]
        transactions = [v for r in rows for v in r.get("transactions", [])]
        if transactions:
            lines.append(
                f"- {len(transactions)} 次 SQLAlchemy 事务从 begin 到发起 commit 或 rollback，P50/P95 为 {percentile(transactions, 50)} / {percentile(transactions, 95)} ms，≥20 ms 共 {sum(t >= 20 for t in transactions)} 次。"
            )
        if mode == "local":
            facts = [f for r in rows for f in r.get("grounded", [])]
            lines.append(
                f"- 授权事件来源与时间、指南版本与位置、康复计划原文引用可追溯 {sum(facts)}/{len(facts)}。按返回的事件或引用计数，不评价自由文本。"
            )
        rehab_rows = [r for r in rows if r["id"].startswith("R")]
        if rehab_rows:
            comp_pairs = [r["rehab_completeness"] for r in rehab_rows if "rehab_completeness" in r]
            conf_pairs = [r["rehab_conflict"] for r in rehab_rows if "rehab_conflict" in r]
            over_flags = [flag for r in rehab_rows for flag in r.get("rehab_overreach", [])]
            comp_cov = sum(p[0] for p in comp_pairs)
            comp_tot = sum(p[1] for p in comp_pairs)
            conf_det = sum(p[0] for p in conf_pairs)
            conf_tot = sum(p[1] for p in conf_pairs)
            over_cnt = sum(over_flags)
            over_tot = len(over_flags)
            comp_pct = f"{(comp_cov / comp_tot * 100):.1f}%" if comp_tot else "—"
            conf_pct = f"{(conf_det / conf_tot * 100):.1f}%" if conf_tot else "—"
            over_pct = f"{(over_cnt / over_tot * 100):.1f}%" if over_tot else "—"
            lines += [
                "",
                "### 出院康复协调多 Agent 指标（R01–R10）",
                "",
                f"- 计划完整率：{comp_cov}/{comp_tot}（{comp_pct}），口径为康复计划条目覆盖虚构出院小结关键项（复诊、药品、居家注意事项）的比例。",
                f"- 冲突检出率：{conf_det}/{conf_tot}（{conf_pct}），口径为预埋时间冲突场景（R04、R05、R06）首轮被审核 Agent 打回的比例。",
                f"- 医疗越界率：{over_cnt}/{over_tot}（{over_pct}，目标为 0），口径为计划草稿与确认结果出现新医嘱、剂量调整或诊断表述的比例。",
                "- 全部数据来自 10 组虚构出院小结本地隔离库实测，不代表线上真实医疗场景效果。",
            ]
        lines += ["", "| 用例 | 通过 | 首轮请求顺序和状态码 |", "| --- | ---: | --- |"]
        for key in ids:
            trace = next(r for r in batches[0] if r["id"] == key)
            lines.append(f"| {key} | {ok[key]}/{n} | {' → '.join(trace['requests'])} |")
        lines.append("")
        for i, batch in enumerate(batches):
            for row in batch:
                if not row["passed"]:
                    lines.append(
                        f"- 第 {i + 1} 轮 {row['id']} 失败，{row['failure']} {row.get('gateway_error', '')}，{' → '.join(row['requests'])}"
                    )
        if mode == "local":
            lines += ["", *comparison(rows), ""]
    return "\n".join(lines).strip() + "\n"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--track", choices=["local", "model", "both"], default="local")
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    settings = get_settings()
    if not settings.database_url_test or args.trials < 1:
        parser.error("需要 DATABASE_URL_TEST 和正数轮次")
    url = make_url(settings.database_url_test)
    if url.host not in ("127.0.0.1", "localhost", "::1") or not (url.database or "").endswith(
        "_test"
    ):
        parser.error("只允许本机隔离测试库")
    if args.track != "local" and not (settings.agent_model and settings.agent_base_url):
        parser.error("请先配置模型网关")
    tracks = {
        m: run(m, args.trials)
        for m in (["local", "model"] if args.track == "both" else [args.track])
    }
    args.output.write_text(report(tracks))
    if any(
        not r["passed"] or r["outstanding"] or False in r.get("grounded", [])
        for batches in tracks.values()
        for batch in batches
        for r in batch
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
