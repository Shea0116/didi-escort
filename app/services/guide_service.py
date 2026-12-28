"""Local retrieval over a teaching corpus. Only trusted location fields can be displayed."""

import datetime as dt
import json
import re
from pathlib import Path

GUIDES = json.loads((Path(__file__).parents[1] / "corpus/campus_guides.json").read_text())
CAMPUSES = ("东院区", "西院区")
ALIASES = {
    "检验报告领取": ("报告", "化验单", "检验单", "化验结果", "打印结果"),
    "门诊缴费窗口": ("缴费", "付钱", "交钱", "交费", "付款", "收费"),
    "异地医保备案": ("医保", "备案", "跨省报销"),
    "门诊药房取药": ("药房", "取药", "领药", "拿药"),
    "挂号报到": ("挂号", "报到", "签到", "分诊"),
    "轮椅借用": ("轮椅", "代步椅"),
}


def grams(text: str) -> set[str]:
    return {text[i : i + 2] for i in range(len(text) - 1)}


def retrieve(query: str, campus: str, day: dt.date, *, mode: str = "hybrid") -> dict | None:
    pool = GUIDES
    if mode != "full":
        pool = [
            g
            for g in pool
            if g["campus"] == campus
            and g["active"]
            and g["effective_from"] <= day.isoformat() <= g["effective_to"]
        ]
    terms = grams(query)
    scores = []
    for guide in pool:
        title = guide["title"]
        score = len(terms & grams(title + guide["location"] + guide["body"]))
        if mode == "hybrid":
            # Domain synonyms expand recall. Prefer a matching service over generic building words.
            match = any(word in query for word in ALIASES[title])
            if not match and not (terms & grams(title) - {"门诊", "窗口"}):
                continue
            score += 10 * match + 2 * len(terms & grams(title))
        if score:
            scores.append((score, guide))
    return max(scores, key=lambda pair: pair[0])[1] if scores else None


def answer(query: str, campus: str | None, day: dt.date) -> dict:
    names = [c for c in CAMPUSES if c[:2] in query]
    if re.search(r"医院", query.replace("示例市中心医院", "")):
        return {"message": "仅收录示例市中心医院的教学指南。", "citation": None}
    if (
        len(names) > 1
        or (not names and campus is None)
        or (names and campus and names[0] != campus)
    ):
        return {"message": "请问您去的是东院区还是西院区？", "citation": None, "choices": CAMPUSES}
    target = names[0] if names else campus
    guide = retrieve(query, target, day)
    if not guide:
        return {"message": "没有找到有效指南，请向院区服务台核实。", "citation": None}
    return {
        "message": f"{guide['title']}请到{guide['location']}。",
        "citation": {
            "campus": target,
            "doc_title": guide["title"],
            "version": guide["version"],
            "effective_date": guide["effective_from"],
        },
    }
