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
from tests.agent_support import CASES, NOW


def run(mode: str, trials: int) -> list[list[dict]]:
    ids = {key for key in CASES if mode == "local" or key.startswith("B")}
    if len(ids) != (24 if mode == "local" else 11):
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
        "- 两院区各查询六项业务，固定教学日。未命中计为错误，过期和跨区可重叠。",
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
        f"教学时钟从 {NOW:%Y-%m-%d %H:%M}（北京时间）开始。Python 3.12、本机隔离 PostgreSQL、HTTPX ASGI。每次样例重新创建并清理教学数据。预约走本地规则或真实意图模型，其余功能全程在本地执行。",
        "",
        "场景耗时含夹具、请求、断言与清理。连接占用按 SQLAlchemy 取出到归还计算，包含事务外时间。分位数采用最近秩。模型用量来自网关，未按费率推算金额。",
        "",
    ]
    for mode, batches in tracks.items():
        label = (
            "固定回放"
            if mode == "local"
            else f"真实模型 {get_settings().agent_model} · {PROMPT_VERSION}"
        )
        rows = [r for batch in batches for r in batch]
        ids = sorted({r["id"] for r in rows})
        ok = {key: sum(r["passed"] for r in rows if r["id"] == key) for key in ids}
        n = len(batches)
        success = sum(ok.values())
        first = sum(r["passed"] for r in batches[0])
        stable = sum(k == n for k in ok.values())
        core = [key for key in ids if key[0] in "BF"]
        scope = "预约与权限" if mode == "local" else "预约"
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
                f"- 授权事件来源与时间、指南版本与位置可追溯 {sum(facts)}/{len(facts)}。按返回的事件或引用计数，不评价自由文本。"
            )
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
