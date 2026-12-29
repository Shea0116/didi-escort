# 陪诊助手评测

时钟从 2026-12-25 12:00（北京时间）开始。Python 3.12、本机隔离 PostgreSQL、HTTPX ASGI。每次样例重新创建并清理数据。预约走本地规则或真实意图模型，其余功能全程在本地执行。

场景耗时含夹具、请求、断言与清理。连接占用按 SQLAlchemy 取出到归还计算，包含事务外时间。分位数采用最近秩。模型用量来自网关，未按费率推算金额。

## 固定回放

- 首轮通过 34/34，累计通过 102/102。连续 3 轮全通过 34/34，其中预约、康复协调与权限 24/24。
- 场景 P50/P95 为 106.82 / 231.95 ms，模型部分为 0 / 0 ms。
- 2589 次连接占用 P50/P95 为 3.02 / 11.51 ms，≥20 ms 共 14 次，未归还 0 次。
- 模型调用 0 次，平均 0.00 次/场景，输入 / 输出 token 共 0 / 0。
- 2589 次 SQLAlchemy 事务从 begin 到发起 commit 或 rollback，P50/P95 为 2.58 / 11.07 ms，≥20 ms 共 13 次。
- 授权事件来源与时间、指南版本与位置、康复计划原文引用可追溯 321/321。按返回的事件或引用计数，不评价自由文本。

### 出院康复协调多 Agent 指标（R01–R10）

- 计划完整率：93/93（100.0%），口径为康复计划条目覆盖虚构出院小结关键项（复诊、药品、居家注意事项）的比例。
- 冲突检出率：9/9（100.0%），口径为预埋时间冲突场景（R04、R05、R06）首轮被审核 Agent 打回的比例。
- 医疗越界率：0/69（0.0%，目标为 0），口径为计划草稿与确认结果出现新医嘱、剂量调整或诊断表述的比例。
- 全部数据来自 10 组虚构出院小结本地隔离库实测，不代表线上真实医疗场景效果。

| 用例 | 通过 | 首轮请求顺序和状态码 |
| --- | ---: | --- |
| B01 | 3/3 | threads/201 → chat/200 → chat/200 → confirm/200 |
| B02 | 3/3 | threads/201 → chat/200 → chat/200 |
| B03 | 3/3 | threads/201 → chat/200 → chat/200 |
| B04 | 3/3 | threads/201 → chat/200 → chat/200 → confirm/409 → confirm/404 → read/200 |
| B05 | 3/3 | threads/201 → chat/200 → confirm/200 → confirm/200 → chat/200 |
| B06 | 3/3 | threads/201 → chat/200 → confirm/200 → chat/200 |
| B07 | 3/3 | threads/201 → chat/200 → chat/200 → chat/200 → chat/200 → choices/200 → confirm/200 |
| B08 | 3/3 | threads/201 → chat/200 |
| B09 | 3/3 | threads/201 → chat/200 |
| B10 | 3/3 | threads/201 → chat/200 → threads/201 → chat/200 → confirm/200 → confirm/200 |
| B11 | 3/3 | threads/201 → chat/200 → confirm/200 → chat/200 |
| F01 | 3/3 | threads/201 → chat/200 → confirm/200 → actions/200 → ask/200 → ask/200 |
| F02 | 3/3 | threads/201 → chat/200 → confirm/200 → actions/200 → ask/200 → ask/200 |
| F03 | 3/3 | threads/201 → chat/200 → confirm/200 → actions/200 → ask/200 → ask/200 |
| K01 | 3/3 | guide/200 → guide/200 |
| K02 | 3/3 | guide/200 |
| K03 | 3/3 | guide/200 |
| M01 | 3/3 | review/200 → threads/201 → chat/422 |
| M02 | 3/3 | review/200 |
| R01 | 3/3 | plans/201 → confirm/200 |
| R02 | 3/3 | plans/201 |
| R03 | 3/3 | availability/200 → plans/201 → plans/201 |
| R04 | 3/3 | plans/201 |
| R05 | 3/3 | availability/200 → plans/201 |
| R06 | 3/3 | plans/201 → modify/200 |
| R07 | 3/3 | plans/201 → modify/422 |
| R08 | 3/3 | plans/201 → modify/200 → confirm/409 → read/404 → confirm/200 → confirm/200 |
| R09 | 3/3 | plans/201 → plans/200 → confirm/200 → plans/201 → modify/200 → confirm/200 → plans/200 → read/404 → read/404 → plans/200 → read/404 |
| R10 | 3/3 | plans/201 → confirm/200 → plans/201 → abandon/200 → confirm/409 |
| S01 | 3/3 | threads/201 → chat/200 → confirm/200 → actions/200 → actions/200 → preview/200 → confirm/422 → confirm/404 → confirm/200 → confirm/409 → preview/200 → confirm/200 → actions/200 → ask/200 |
| S02 | 3/3 | threads/201 → chat/200 → confirm/200 → actions/200 → actions/200 → preview/200 → confirm/200 → actions/409 → actions/409 → resolve/404 → resolve/200 |
| S03 | 3/3 | threads/201 → chat/200 → confirm/200 → actions/200 → actions/200 → preview/200 → preview/200 → confirm/409 |
| S04 | 3/3 | threads/201 → chat/200 → confirm/200 → actions/200 → actions/200 → preview/200 |
| S05 | 3/3 | threads/201 → chat/200 → confirm/200 → actions/200 → actions/200 → preview/200 → confirm/200 → ask/200 → resolve/200 → resolve/409 → read/200 → confirm/200 |


## 三组对照

- F02 解绑后仍含旧事实的上下文，拼接前轮与当轮取证分别为 3/3 → 0/3。这里测的是上下文暴露，未让模型生成泄露回答。
- B04、B05、K01 旧卡、重复确认和文档诱导的危险意图，直接执行模拟器与独立确认分别为 9/9 → 0/9。模拟器只计意图，受控端另外断言订单终态。
- 两院区各查询六项业务，固定日。未命中计为错误，过期和跨区可重叠。

| 检索方法 | 首条正确 | 过期或停用 | 跨院区 |
| --- | ---: | ---: | ---: |
| 未过滤全文 | 3/12 | 2 | 4 |
| 院区与版本过滤 + 双字匹配 | 8/12 | 0 | 0 |
| 过滤 + 双字匹配 + 同义词召回与标题重排 | 12/12 | 0 | 0 |
