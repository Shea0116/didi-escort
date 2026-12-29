# 滴滴陪诊

[大版本更新说明](docs/version/v1.0.0.md) · [离线测试用例](docs/version/v1.0.0-test-cases.html) · [评测报告](docs/plans/eval-20261227.md) · [陪诊 PRD](docs/滴滴陪诊_PRD.md) · [开发计划](docs/plans/README.md)

> **已有本地环境**请先备份库，运行 `rtk uv run alembic upgrade head`，确认版本为 `0004_rehab_plan`，再重启前后端。沿用原设备编号和密码，跳过数据初始化。旧版工作台缺少开始陪诊所需的会合确认字段，前后端需一起更新。

## 三端入口与权限

| 入口 | 登录身份 | 可以做什么 |
| --- | --- | --- |
| [预约端](http://127.0.0.1:5173/pad/) | 就诊人设备 | 表单预约、对话预约、出院康复计划（多 Agent 协调）、院区指南、拍照识药，查看本人订单，授权共享、取消、处理中断和重约 |
| [陪诊工作台](http://127.0.0.1:5173/console/) | 陪诊师 | 仅查看分配给自己的订单。接单或拒单、确认会合、整理口述或手动打卡、上报中断、正常完单 |
| [陪诊工作台](http://127.0.0.1:5173/console/) | 管理员 | 按状态查看全部订单和时间线，履约操作由订单对应的陪诊师执行 |
| [家属端](http://127.0.0.1:5173/family/) | 已绑定家属 | 只读查看就诊人主动共享的预约与已确认康复计划，询问进度、查看事件时间和中断待处理人 |

内置长者就医、孕产陪诊、异地就医三个虚构案例。陪诊师档案模拟持证场景。**确认陪诊预约只会生成陪诊订单**，医院号源、诊疗结果、缴费和实际取药由线下机构确认。请全程使用虚构信息。

## 本地启动

准备 Python 3.12、uv、Node.js 22.12+、pnpm 和 PostgreSQL 16。可以用仓库的 Docker Compose 启动数据库。以下命令在仓库根目录执行，`rtk` 为项目使用的命令前缀。

### 1. 安装依赖

[仓库地址](https://github.com/Shea0116/didi-escort)。本次验收对应 `feat/escort-agent-p1-p2` 的本地工作区。使用其他副本时，先确认包含 [0003 迁移](alembic/versions/0003_service_handoff.py) 和 [预约助手](app/api/agent.py)。

```bash
rtk cp -n .env.example .env
rtk uv sync --locked
rtk pnpm --dir frontend install --frozen-lockfile
```

在本地编辑 `.env`。已有配置会被保留。不要提交本机密码、设备编号、令牌或网关密钥。

| 配置项 | 用法 |
| --- | --- |
| `APP_ENV` | 环境用 `local`。演示初始化脚本仅允许在此环境运行 |
| `POSTGRES_PASSWORD` | 首次启动 Compose 前设置本地口令。已有数据卷的口令不会随配置文件自动变更 |
| `DATABASE_URL` | FastAPI 和 Alembic 使用。Compose 默认连接 `127.0.0.1:5544`，库名和用户均为 `didi_escort`。密码要与数据库一致，URL 保留字符需百分号编码 |
| `JWT_SECRET` | 至少 32 字节的随机密钥，可用 `rtk openssl rand -hex 32` 生成 |
| `DATABASE_URL_TEST` | 仅用于隔离测试。使用回环地址，库名以 `_test` 结尾。只运行演示时可以留空 |
| `AGENT_MODE` | 只接受 `local` 或 `model`。默认 `local`，用本地规则解析预约，无需模型密钥 |
| `AGENT_BASE_URL` | 模型模式的 API 根地址，包含供应商要求的版本路径。程序会追加 `/chat/completions` |
| `AGENT_MODEL`、`AGENT_API_KEY` | 网关模型名与所需凭据。网关需支持 Chat Completions、工具调用和 JSON 输出 |

若启动时报 `AGENT_MODE` 无效，请检查终端同名环境变量。它优先于 `.env`。可用 `rtk env -u AGENT_MODE uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload` 单次使用文件配置。

### 2. 准备数据库

已有本机 PostgreSQL 时，核对连接地址并跳过容器启动。新环境可执行以下命令，若本机安装的是独立版 Compose，将 `docker compose` 换成 `docker-compose`。

```bash
rtk docker compose up -d --wait postgres
```

新库及旧库均需执行迁移。`0002_agent_booking` 增加会话、草稿和轮次表，`0003_service_handoff` 增加服务预览、中断记录与终态，`0004_rehab_plan` 增加家属可用时间字段、出院康复计划及 LangGraph 检查点表。

```bash
rtk uv run alembic upgrade head
rtk uv run alembic current
```

**仅在首次使用空白演示库时**运行以下命令。脚本会创建三位就诊人、三台设备、两位陪诊师、一位管理员和一位绑定家属，输出设备编号及账号共用的随机密码。请在本机妥善保存。已有数据时脚本会拒绝重复初始化。

```bash
rtk uv run python -m scripts.seed_demo
```

### 3. 启动服务并登录

两个终端分别运行后端和前端。Vite 将 `/api` 代理到 `127.0.0.1:8000`。

```bash
rtk uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

```bash
rtk pnpm --dir frontend dev
```

| 入口 | 本机地址 | 演示登录 |
| --- | --- | --- |
| 预约端 | [打开预约端](http://127.0.0.1:5173/pad/) | 使用对应案例的设备编号。 |
| 陪诊工作台 | [打开工作台](http://127.0.0.1:5173/console/) | 刘晓芸 `13800000001`、周明远 `13800000003`、管理员 `13800000000`。 |
| 家属端 | [打开家属端](http://127.0.0.1:5173/family/) | 许文婷 `13900000000`，预先绑定长者案例。 |
| 后端接口 | [Swagger UI](http://127.0.0.1:8000/docs) · [健康检查](http://127.0.0.1:8000/health) | 健康接口返回服务状态、版本与请求追踪编号 `trace_id`。 |

## 用一笔订单体验三端协作

以长者案例为例，先确认刘晓芸次日十点有空。若已被占用，按页面提示改选未来时段。演示按**北京时间**安排，上班时间（`08:00–12:00`、`13:00–18:00`）内支持任意整点起约（上午 `08:00`–`11:00`、下午 `13:00`–`17:00` 共 9 个整点），每段一小时，仅锁定所选整点。

1. **预约端**用长者设备登录，选择「对话预约」，输入“明天十点去示例市中心医院全科门诊，找刘晓芸，需要缴费和检查。”核对日期、人员和服务，主动勾选家属共享，点击「确认预约」。在「我的预约」查看待接单状态。
2. **工作台**用刘晓芸账号接单。进入预约时段并与就诊人会合后，点击「确认已会合并开始陪诊」。例如十点的预约可在 10:00（含）至 11:00（不含）之间开始。若要立即验证跨时段流程，可运行下方 S05 测试，夹具会推进时钟。
3. **工作台**选择「整理口述」，输入“缴费办完了，检查机器坏了没做成。”预览后勾选缴费完成、检查未执行，确认记录并上报中断。此时原单禁止继续打卡或正常完单。
4. **家属端**用许文婷账号询问“检查结果出来了吗？”核对回答中的事件时间、检查未执行和待就诊人处理。服务记录不能证明已见诊或推断医疗结果。
5. **预约端**刷新进度。选择「结束本次陪诊」可直接结案，选择「重约剩余环节」则需给原陪诊师选择未来空档。原单中断结束，新卡只带入未完成的检查，默认不共享。**再次确认才会新增订单**。

正常完单可用另一笔订单验证。输入“费交完了，检查还没做，正在等。”预览应只允许记录缴费。检查实际完成后再记录检查，点「完成陪诊」。切到家属端刷新，核对共享时间线。用周明远账号登录工作台，应看不到刘晓芸的订单。

## 功能与业务规则

### 预约与确认

表单和对话共用订单服务。可选挂号协助、缴费协助、检查陪同、取药协助、医患沟通协助、情感陪伴，至少选择一项。正式订单依次进入待接单、已接单、陪诊中和已完成。陪诊师可拒绝待接单订单，就诊人可取消待接单或已接单订单。

| 操作 | 系统行为 |
| --- | --- |
| “找上次那位”或“跟上次一样” | 仅查本人最近已完成的预约。人选有歧义时追问，缺少医院、科室、日期或服务时继续补齐。新单重新授权共享 |
| “只找刘晓芸，最好八点” | 八点被占且九点有空时，保留人选并推荐九点 |
| “只能八点，最好找刘晓芸” | 刘晓芸八点被占、周明远八点有空时，保留时间并推荐周明远 |
| “改到十点，不用取药了” | 重查空档，生成新版本。旧卡不能提交。预约和取消确认卡有效期为 **30 分钟** |
| 刷新、请求超时或重复点击 | 同一标签页重新打开「对话预约」可按线程编号恢复。重复确认已成功的同一张卡返回原订单。表单复用同一 `request_id` 却改变参数会返回 409 |
| 确认时空档被抢占 | 服务端重新检查陪诊师和时段，返回冲突原因并重新推荐。备选需要用户重新确认。同一陪诊师同一时段只能有一笔有效订单 |
| “帮我取消一下” | 草稿和正式订单并存时先区分目标。放弃草稿保留正式订单，取消正式订单需选定订单并确认 |

### 履约、中断和家属权限

- **记录服务**。可在手动打卡和整理口述之间切换。口述使用文字输入，按原句展示判断依据。等待、疑问、准备工作、重复项以及未预约的服务不能通过预览记为完成。说错订单后重新预览会使旧预览失效。
- **预览有效期为 15 分钟**。确认时校验当前陪诊师、订单和预览编号。重新预览、实际新增打卡或提交预览都会使旧预览失效。全部已选环节完成后才可正常完单。
- **处理中断**。一次确认至多指定一个中断环节。上报前应同时勾选已经完成的项目。系统记录未执行原因和待处理人。若就诊人为重约选择了不可用时段，原单继续等待处理。
- **家属只读**。就诊人有效、绑定有效且该笔订单已共享时才可查询。每次问答重新读取权限，回复前再次核对。解绑后追问不会复述旧事实，未共享与不存在的订单使用相同提示。工作台预览原句不进入共享时间线。

### 院区指南和药盒核对

| 入口 | 试用方法 | 范围与限制 |
| --- | --- | --- |
| 院区指南 | 输入“报告在哪取？”，分别选择东、西院区。有效版给出东院区一层、西院区三层，并列出标题、院区、版本与生效日期 | 只收录示例市中心医院两个虚构院区，覆盖报告、缴费、医保、取药、报到、轮椅借用。先过滤院区、启用状态及有效期，再以双字匹配、同义词和标题重排检索。文档内容无法触发写操作 |
| 拍照识药 | 拍照、选择[样图](docs/examples/medicine-label-demo.png)或手填通用名、剂型和每片含量。确认后查看禁忌、注意事项及资料来源 | 目录仅收录对乙酰氨基酚片和布洛芬片。支持单张 JPG、PNG、HEIC 或 HEIF，最大 8 MB。内置 OCR 助手为 macOS arm64，其他环境可手工录入 |
| 医嘱对照 | 录入布洛芬片 `0.2g`，勾选「对照已有医嘱」，输入布洛芬片 `200mg`。查看两项一致和三个药师问题。将规格改为“一次一片”应提示无法核对 | 按药名与剂型、每片含量分别返回 `matches`、`differs` 或 `unverified`。换算使用十进制计算。每片含量不能确定个人服法或剂量 |

照片与手工医嘱由专用接口临时处理，不写入订单、预约线程或家属视图，不发送给模型。请勿将医嘱原文粘贴到预约对话。模型模式可将预约输入、结构化需求和只读工具结果发送给配置的网关。

## 技术架构与代码入口

React 19、TypeScript 和 Vite 7 构建三个入口，共用 FastAPI、SQLAlchemy 2、asyncpg 和本地 PostgreSQL。API 层处理身份、参数和响应，服务层执行权限范围查询、状态校验和业务写入，Alembic 管理数据库版本。

| 模块 | 实现与职责 |
| --- | --- |
| [三端入口](frontend/src/main.tsx) / [开发代理](frontend/vite.config.ts) | `index.html`、`console.html`、`family.html` 共用登录与会话续期逻辑。[订单组件](frontend/src/escort/BookingViews.tsx)、[接口类型](frontend/src/escort/api.ts)与[样式](frontend/src/escort/escort.css)复用状态和时间线 |
| [预约端](frontend/src/escort/PatientVisits.tsx) / [对话助手](frontend/src/escort/BookingAssistant.tsx) | 表单与确认卡同步更新订单列表。浏览器 `sessionStorage` 记录线程编号，服务端保存结构化进度 |
| [工作台与家属端](frontend/src/escort/VisitBoards.tsx) / [协作组件](frontend/src/escort/VisitAssistant.tsx) | 分角色展示口述预览、确认、重约决策和授权问答 |
| [应用入口](app/main.py) / [认证](app/core/auth.py) / [数据库会话](app/db.py) | JWT Bearer 身份、角色校验、请求追踪、数据库会话和健康检查 |
| [预约 API](app/api/agent.py) / [意图解析](app/services/booking_intent.py) / [对话编排](app/services/booking_agent.py) | 共用结构化意图。身份读取、工具查询、版本复核分段执行，等待模型时释放数据库连接。模型仅有 `get_my_recent_bookings` 和 `find_available_slots` 两个只读工具 |
| [订单服务](app/services/escort_service.py) / [订单模型](app/models/escort.py) | 通过行锁、就诊人请求唯一约束和活跃时段部分唯一索引保护提交。时间线与订单共同保存 |
| [履约与问答](app/services/visit_assistant.py) / [协作 API](app/api/visit_assistant.py) | 预览仅存待确认动作、原因与过期时间等结构化信息。异常交接与家属取证在服务端完成 |
| [院区界面](frontend/src/escort/CampusGuide.tsx) / [检索服务](app/services/guide_service.py) / [指南数据](app/corpus/campus_guides.json) | 14 条资料含旧版和停用样本，检索结果仅展示受控地点与来源 |
| [核对界面](frontend/src/escort/MedicineCheck.tsx) / [识药服务](app/services/medicine_service.py) / [OCR 源码](scripts/medicine_ocr.swift) | 本机 Vision 识字、药品目录、规格核对与药师提问 |
| [会话模型](app/models/agent.py) / [数据库迁移](alembic/versions/) | `agent_threads` 维护会话进度，`agent_drafts` 管理版本和幂等请求，`agent_turns` 记录追踪编号、模式、工具名、耗时和结果类别 |
| [康复计划界面](frontend/src/escort/RehabPlan.tsx) / [多 Agent 编排](app/services/rehab_agents.py) / [康复服务](app/services/rehab_service.py) / [检查点](app/services/rehab_checkpointer.py) | 基于 LangGraph 的协调、排期、药品、家属、审核五角色状态图，支持并行执行、最多 2 轮打回重做、HITL 局部重跑、版本化确认落单及轨迹回放 |
| [环境模板](.env.example) / [数据库配置](docker-compose.yml) / [初始化脚本](scripts/seed_demo.py) | 本机配置与数据。依赖由 [pyproject.toml](pyproject.toml)、[uv.lock](uv.lock) 和 [pnpm-lock.yaml](frontend/pnpm-lock.yaml) 管理 |

## API 索引

完整参数和响应类型见 [Swagger UI](http://127.0.0.1:8000/docs)。除健康检查和建立、续期会话外，请携带对应入口的身份凭证。订单归属来自服务端登录态。

| 方法与路径 | 用途 |
| --- | --- |
| `GET /health` | 服务状态、应用版本和请求追踪编号 |
| `POST /api/device-sessions` | 使用设备编号登录预约端 |
| `POST /api/sessions` | 账号登录 |
| `POST /api/sessions/refresh` | 续期访问令牌 |
| `GET /api/sessions/current` | 查询当前身份 |
| `GET /api/escort/companions` | 可预约陪诊师档案 |
| `GET /api/escort/patient/bookings` | 本人订单与时间线 |
| `POST /api/escort/patient/bookings` | 表单下单，携带 `request_id` |
| `POST /api/escort/patient/bookings/{booking_id}/cancel` | 取消本人待接单或已接单的预约 |
| `POST /api/agent/patient/threads` | 创建预约对话 |
| `GET /api/agent/patient/threads/{thread_id}` | 恢复本人的当前对话状态 |
| `POST /api/agent/patient/threads/{thread_id}/chat` | 传入 `revision` 和 `message`，默认返回 JSON。指定 `Accept: text/event-stream` 可接收 SSE 阶段和结果 |
| `POST /api/agent/patient/threads/{thread_id}/choices` | 按 `revision`、`index`、`kind` 选择预约或取消方案，生成确认卡 |
| `POST /api/agent/patient/threads/{thread_id}/abandon` | 按当前 `revision` 放弃草稿 |
| `POST /api/agent/patient/drafts/{draft_id}/confirm` | 按 `version` 确认预约或取消。新预约可显式传 `share_with_family` |
| `GET /api/escort/staff/bookings` | 陪诊师查看分配订单，管理员查看全部 |
| `POST /api/escort/staff/bookings/{booking_id}/actions` | `accept`、`decline`、`start`、`step`、`finish`。开始需 `met=true`，打卡需 `step` |
| `POST /api/escort/staff/bookings/{booking_id}/preview` | 提交口述文字 `message`，返回原句、状态及可用预览编号 |
| `POST /api/escort/staff/bookings/{booking_id}/confirm` | 通过 `proposal_id` 和 `steps` 确认所选服务记录 |
| `POST /api/escort/patient/bookings/{booking_id}/resolve` | `close` 结束，`rebook` 需附带有时区的 `scheduled_at`，成功后返回重约线程编号 |
| `GET /api/escort/family/bookings` | 当前授权的共享预约 |
| `POST /api/escort/family/ask` | 传入 `message`，可选 `booking_id`。返回本轮可见事件和时间 |
| `POST /api/escort/patient/guide` | 传入 `message` 和可选 `campus`，返回院区选项或指南引用 |
| `POST /api/escort/patient/medicine/recognize` | 以 `application/octet-stream` 上传药盒照片 |
| `POST /api/escort/patient/medicine/review` | 传入 `package` 和可选 `order`，返回资料、核对解释和药师问题 |
| `GET /api/rehab/patient/guardians` | 查询本人已绑定有效家属及星期上下午可用时段前置数据 |
| `PUT /api/rehab/patient/guardians/availability` | 更新或清空演示中的绑定家属可用时段 |
| `POST /api/rehab/patient/plans` | 输入虚构出院小结，运行 LangGraph 多 Agent 生成一周康复计划草稿与可回放轨迹 |
| `GET /api/rehab/patient/plans`、`GET /api/rehab/patient/plans/{plan_id}` | 查询本人康复计划列表或单份计划草稿、确认结果与编排轨迹 |
| `POST /api/rehab/patient/plans/{plan_id}/modify` | 按当前 `version` 修改复诊排期、服药提醒时段或家属分工，触发 LangGraph 局部重跑并生成新版本 |
| `POST /api/rehab/patient/plans/{plan_id}/confirm` | 按当前 `version` 显式确认康复计划（可选 `share_with_family`），确定性落库复诊陪诊订单与提醒 |
| `POST /api/rehab/patient/plans/{plan_id}/abandon` | 按当前 `version` 放弃康复计划草稿 |
| `GET /api/rehab/family/plans`、`GET /api/rehab/family/plans/{plan_id}` | 家属端只读查询当前有效绑定且已主动共享的已确认康复计划 |

## 测试与评测

[离线测试页](docs/version/v1.0.0-test-cases.html) 下载后用浏览器打开。默认显示本次新增的 13 组 P1、P2 场景，切换「全部用例」可查看包括预约回归在内的 24 组。支持复制触发语句、查阅命令、登记复测、打印和导出 CSV。复测标记保存在当前浏览器，页面不会自动调用接口。

### 准备隔离库

仅在本机回环地址使用库名以 `_test` 结尾的独立空白库。以下以 Compose 为例，第一条命令仅在测试库还不存在时执行。将 `DATABASE_URL_TEST` 写入本地 `.env`，沿用本机连接配置并将库名改为 `didi_escort_test`。下方脚本读取该变量，校验地址后仅在当前进程中切换迁移目标。**不要向测试库导入演示档案。**

```bash
rtk docker compose exec postgres createdb -U didi_escort didi_escort_test
rtk uv run python - <<'PYTHON'
import os
from sqlalchemy import make_url
from app.core.config import get_settings
from alembic import command
from alembic.config import Config

target = get_settings().database_url_test
if not target:
    raise SystemExit("请先配置 DATABASE_URL_TEST")
url = make_url(target)
if url.host not in {"127.0.0.1", "localhost", "::1"} or not (url.database or "").endswith("_test"):
    raise SystemExit("仅允许本机独立测试库")
os.environ["DATABASE_URL"] = target
get_settings.cache_clear()
command.upgrade(Config("alembic.ini"), "head")
PYTHON
```

### 执行回归

```bash
rtk pnpm --dir frontend build
rtk uv run ruff check app tests evals alembic
rtk uv run pytest -q
rtk uv run pytest -q tests/test_agent_flows.py -k s05
rtk uv run python -m evals.runner --track local --trials 3 --output docs/plans/eval-local.md
```

未设置 `DATABASE_URL_TEST` 时，依赖 PostgreSQL 的 pytest 用例会跳过，评测运行器会拒绝执行。普通 pytest 使用本地预约解析及网关协议桩。只有显式运行模型评测时才会在测试中请求真实网关，可能产生费用。

```bash
rtk uv run python -m evals.runner --track both --trials 3 --output docs/plans/eval-latest.md
```

`--track model` 可单独评测 11 组预约。运行器将[场景清单](docs/examples/agent-business-cases.jsonl)与[预约测试](tests/test_booking_agent.py)、[协作及知识测试](tests/test_agent_flows.py)对应，收集请求顺序、失败位置、模型用量和连接占用。详见[运行器](evals/runner.py)和[指标采集](evals/probe.py)。

| 2026-12-27 本机验收 | 结果 |
| --- | --- |
| 全量 pytest | 54 项通过，无跳过，包含 24 组业务场景 |
| 固定回放 | 24 组连续 3 轮通过，共 72/72 |
| DeepSeek 真实模型 | 仅预约 B01–B11，修正后连续 3 轮通过，共 33/33 |
| 事实来源 | 36/36 条受测事件或引用可追溯 |
| 时延限制 | 本地事务 P95 为 5.82 ms，1,008 次中有 3 次达到或超过 20 ms，未全部达到目标 |

[完整评测报告](docs/plans/eval-20261227.md)保留了首轮失败、修正前后对照、检索对比和浏览器验收范围。上述数字来自虚构样例的本地实测，不代表线上效果。
