# 滴滴陪诊教学演示

滴滴陪诊教学演示是一个覆盖**就诊人预约、陪诊师履约、家属查进度**的全栈项目。三个入口共用一套 FastAPI 服务和本地 PostgreSQL 数据库。同一笔订单从预约到完成，状态和服务记录可以按角色在不同入口查询。

内置长者就医、孕产陪诊、异地就医三组演示案例。预约端模拟滴滴 App 的陪诊入口，陪诊师档案和账号均使用教学数据。挂号、缴费、检查和取药在系统中体现为陪同记录，实际诊疗和费用由线下医疗机构处理。 [查看陪诊 PRD](docs/滴滴陪诊教学_PRD.md)

## 项目功能

| 入口 | 角色 | 功能与数据范围 |
| --- | --- | --- |
| 预约端 `/pad/` | 就诊人 | 使用演示设备编号登录，填写医院和科室，选择可预约陪诊师、日期、时段和服务环节。下单时可授权已绑定家属查看。可查看本人订单和时间线，并在开始陪诊前取消。 |
| 陪诊工作台 `/console/` | 陪诊师 | 查看分配给自己的订单，按状态筛选，执行接单、拒单、开始陪诊、记录服务环节和完成陪诊。 |
| 陪诊工作台 `/console/` | 管理员 | 查看全部教学订单及服务进度，按状态筛选。订单履约操作由分配到该单的陪诊师执行。 |
| 家属端 `/family/` | 家属 | 登录后只读查看订单详情及服务时间线。就诊人仍有效、家属绑定仍有效且下单时已授权共享，订单才会出现在家属端。家属可手动刷新进度。 |

### 预约与履约规则

- **服务环节**包括挂号协助、缴费协助、检查陪同、取药协助、医患沟通协助和情感陪伴。预约时至少选择一项，陪诊师逐项记录已选服务。
- **预约时段**按北京时间安排，从 `08:00`、`10:00`、`13:00`、`15:00` 中选择未来的开始时间，每段两小时。同一陪诊师在同一时段只能有一笔处于待接单、已接单或陪诊中的预约。
- **订单流转**为待接单 → 已接单 → 陪诊中 → 已完成。陪诊师可在待接单时拒单，就诊人可在待接单或已接单时取消。全部已选环节都有记录后，订单才可完成。
- **订单与进度**由后端统一校验和保存。同一就诊人用相同 `request_id` 重试同一笔请求时返回原订单。用原请求编号提交不同内容会返回 `409`。重复记录已完成的环节会返回当前订单，时间线保留一条记录。
- **家属共享**默认关闭，以订单为单位授权。预约端和家属端可以通过「刷新进度」查看工作台刚写入的状态和时间线。

### 拍照识药功能分支

`main` 中的 `.local/medicine-ocr` 是一个 macOS arm64 OCR 可执行文件。预约端页面、识别和核对接口、Swift 源码、教学样图及测试位于 `feat/medicine-photo-recognition` 分支。按下方步骤运行 `main` 时，可体验陪诊预约、履约和家属查看流程。

功能分支支持上传药盒照片进行本机文字识别，也支持手工填写药名和规格。用户确认药盒信息后，可与录入的医嘱文字做一致性核对。教学目录覆盖对乙酰氨基酚片和布洛芬片。照片识别需要 macOS 13 或更高版本及本机 OCR 助手。 [查看拍照识药分支及运行说明](https://github.com/Shea0116/didi-escort/tree/feat/medicine-photo-recognition#拍照识药)

## 技术架构与仓库结构

| 层级 | 技术与职责 |
| --- | --- |
| 前端 | React 19、TypeScript、Vite 7。三个 HTML 入口共用 React 启动文件、订单组件与请求封装。Vite 开发服务器将 `/api` 请求代理到本地 FastAPI。 |
| API 与会话 | Python 3.12、FastAPI、Pydantic。API 负责会话、角色校验、请求和响应。预约端使用设备会话，陪诊师、管理员和家属使用手机号与密码。受保护的接口使用 JWT Bearer 凭证。 |
| 业务与持久化 | 服务层处理订单权限、状态和写入。SQLAlchemy 2 与 `asyncpg` 访问 PostgreSQL 16，Alembic 管理数据库迁移。预约和服务时间线保存在同一笔订单上。 |
| 本地环境与验证 | Docker Compose 启动数据库，uv 与 pnpm 使用锁文件安装依赖。pytest 覆盖接口、业务规则与数据库集成流程。 |

| 路径 | 内容 |
| --- | --- |
| [`frontend/`](frontend/) | 三端入口 `index.html`、`console.html`、`family.html`，以及 Vite 配置、前端依赖和构建脚本。 |
| [`frontend/src/`](frontend/src/) | `main.tsx` 管理入口与登录会话。`escort/` 包含预约表单、工作台、家属页、共享订单视图、接口类型和样式。 |
| [`app/main.py`](app/main.py)、[`app/db.py`](app/db.py) | FastAPI 应用入口、路由注册、请求追踪、健康接口与数据库会话管理。 |
| [`app/api/`](app/api/) | 会话、陪诊师列表、下单、取消、工作台动作及家属查询接口。 |
| [`app/core/`](app/core/) | 环境配置、密码校验、令牌及身份权限依赖。 |
| [`app/services/`](app/services/) | `auth_service.py` 负责登录和续期，`escort_service.py` 负责可见范围、预约时段、幂等创建和履约流转。 |
| [`app/models/`](app/models/) | 教学账号、就诊人、设备、家属绑定、陪诊师档案和陪诊订单的数据模型。 |
| [`alembic/`](alembic/) | 迁移配置与 `0001_escort.py` 初始表结构。 |
| [`scripts/seed_demo.py`](scripts/seed_demo.py) | 初始化本地演示就诊人、设备、陪诊师、管理员和家属。 |
| [`tests/`](tests/) | 健康检查、会话类型、订单状态与三端权限的自动化测试。 |
| [`docs/`](docs/) | 陪诊业务 PRD 与交付计划。 |
| [`.env.example`](.env.example)、[`docker-compose.yml`](docker-compose.yml) | 本地环境变量模板与 PostgreSQL 容器配置。 |
| [`pyproject.toml`](pyproject.toml)、[`uv.lock`](uv.lock)、[`frontend/pnpm-lock.yaml`](frontend/pnpm-lock.yaml) | 后端运行要求、开发工具配置和前后端依赖锁文件。 |

## 本地启动

准备 **Python 3.12、uv、Node.js 22.12+、pnpm 和 Docker Compose**。以下命令从仓库根目录运行。

### 1. 安装依赖并配置环境

```bash
git clone https://github.com/Shea0116/didi-escort.git
cd didi-escort
cp .env.example .env
uv sync --locked
pnpm --dir frontend install --frozen-lockfile
```

| `.env` 变量 | 配置 |
| --- | --- |
| `APP_ENV` | 本地演示保留 `local`，初始化脚本仅在此环境运行。 |
| `POSTGRES_PASSWORD` | 为本地数据库设置口令，并同步修改 `DATABASE_URL` 中的口令。连接串中的 URL 保留字符需百分号编码。 |
| `DATABASE_URL` | 后端与 Alembic 使用的连接串。Compose 默认监听 `127.0.0.1:5544`，用户名和库名均为 `didi_escort`。 |
| `JWT_SECRET` | 至少 32 字节的本地随机密钥，可用 `openssl rand -hex 32` 生成。 |
| `DATABASE_URL_TEST` | 单独的集成测试库连接串。仅运行演示时可留空。 |

### 2. 启动数据库并初始化演示数据

```bash
docker compose up -d --wait postgres
uv run alembic upgrade head
uv run python -m scripts.seed_demo
```

初始化脚本会输出三个演示设备编号和账号共用的随机密码。首次运行时请保存这些信息，数据库已有演示数据时请沿用原凭证。

### 3. 启动前后端

在两个终端分别运行以下命令。

```bash
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

```bash
pnpm --dir frontend dev
```

| 入口 | 本机地址 | 演示登录 |
| --- | --- | --- |
| 预约端 | [打开预约端](http://127.0.0.1:5173/pad/) | 使用对应案例的设备编号。 |
| 陪诊工作台 | [打开工作台](http://127.0.0.1:5173/console/) | 刘晓芸 `13800000001`、周明远 `13800000003`、管理员 `13800000000`。 |
| 家属端 | [打开家属端](http://127.0.0.1:5173/family/) | 许文婷 `13900000000`，预先绑定长者案例。 |
| 后端接口 | [Swagger UI](http://127.0.0.1:8000/docs) · [健康检查](http://127.0.0.1:8000/health) | 健康接口返回服务状态、版本与请求追踪编号 `trace_id`。 |

## API 概览

| 接口 | 作用 |
| --- | --- |
| `POST /api/device-sessions` | 预约端按设备编号建立会话。 |
| `POST /api/sessions`、`POST /api/sessions/refresh`、`GET /api/sessions/current` | 账号登录、访问令牌续期、查询当前身份。 |
| `GET /api/escort/companions` | 查询可预约的陪诊师档案。 |
| `GET /api/escort/patient/bookings`、`POST /api/escort/patient/bookings` | 查看本人订单、提交预约。 |
| `POST /api/escort/patient/bookings/{booking_id}/cancel` | 取消本人尚未开始的预约。 |
| `GET /api/escort/staff/bookings` | 陪诊师查看本人待办与历史订单，管理员查看全部订单。 |
| `POST /api/escort/staff/bookings/{booking_id}/actions` | 对应陪诊师执行 `accept`、`decline`、`start`、`step` 或 `finish`。 |
| `GET /api/escort/family/bookings` | 家属查询有权查看的共享订单及时间线。 |

## 验收与开发检查

### 手动验收

1. 在预约端用长者案例设备编号登录。填写教学医院和科室，选择刘晓芸、一个未来时段及「缴费协助」「医患沟通协助」，勾选家属共享后提交。新订单应显示「待接单」。
2. 在工作台用刘晓芸账号接单并开始陪诊。记录两项服务后完成订单，核对状态为「已完成」且时间线包含预约、接单、开始、两项服务和完成记录。
3. 在家属端用许文婷账号登录并刷新。应看到共享预约及完整时间线。用周明远账号登录工作台，确认其列表中没有该单。再用管理员账号查看同一订单和状态筛选结果。
4. 用同一长者设备提交另一笔预约，选不同的未来时段并保持家属共享关闭。确认本人和对应陪诊师可以查看，家属列表中没有该单。开始陪诊前从预约端取消，随后在工作台刷新并核对状态。

### 构建与自动化测试

```bash
pnpm --dir frontend build
uv run pytest -q
```

前端构建执行 TypeScript 类型检查，并将三个 HTML 入口输出到 `frontend/dist/`。pytest 的独立用例可直接运行。要同时执行 PostgreSQL 集成用例，请在 Compose 数据库中创建单独的测试库，再为它执行迁移。

```bash
docker compose exec postgres createdb -U didi_escort didi_escort_test
TEST_DB_URL='postgresql+asyncpg://didi_escort:<本地口令>@127.0.0.1:5544/didi_escort_test'
DATABASE_URL="$TEST_DB_URL" uv run alembic upgrade head
DATABASE_URL_TEST="$TEST_DB_URL" uv run pytest -q
```

将 `<本地口令>` 替换为本机数据库口令。测试连接必须使用回环地址，库名必须以 `_test` 结尾。未配置 `DATABASE_URL_TEST` 时，数据库集成用例会跳过。集成用例在结束时回滚测试数据。
