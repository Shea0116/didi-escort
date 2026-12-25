# 滴滴陪诊教学演示

一个面向陪诊预约、到院陪同和家属进度的三端教学项目。演示案例包括长者就医、孕产陪诊和异地就医。用户预约模拟陪诊师后，工作台按订单记录挂号、缴费、检查、取药、医患沟通协助和情感陪伴。家属只能查看就诊人授权共享的预约。

订单与进度写入本地 PostgreSQL。预约端模拟滴滴 App 的入口，陪诊师资质和线下服务环节使用教学数据。 [陪诊 PRD](docs/滴滴陪诊教学_PRD.md)

## 本地运行

需要 Python 3.12、uv、Node.js 22、pnpm 和 Docker Compose。

```bash
cp .env.example .env
uv sync --locked
pnpm --dir frontend install --frozen-lockfile
```

编辑 `.env`。将 `POSTGRES_PASSWORD` 和 `DATABASE_URL` 中的占位口令替换为同一个本地口令。将 `JWT_SECRET` 设为至少 32 字节的随机值，例如使用 `openssl rand -hex 32` 生成。

```bash
docker compose up -d --wait postgres
uv run alembic upgrade head
uv run python -m scripts.seed_demo
```

在两个终端分别运行 `uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload` 和 `pnpm --dir frontend dev`。初始化命令会输出演示设备编号和账号密码，供本机登录使用。

| 入口 | 本地地址 | 演示登录 |
| --- | --- | --- |
| 预约端 | [127.0.0.1:5173/pad/](http://127.0.0.1:5173/pad/) | 初始化生成的演示设备编号 |
| 陪诊工作台 | [127.0.0.1:5173/console/](http://127.0.0.1:5173/console/) | 刘晓芸 `13800000001`、周明远 `13800000003`、管理员 `13800000000` |
| 家属端 | [127.0.0.1:5173/family/](http://127.0.0.1:5173/family/) | `13900000000`，绑定长者案例 |
| API | [127.0.0.1:8000/docs](http://127.0.0.1:8000/docs) | 查看本机 OpenAPI |

## 拍照识药

使用 macOS 13 或更高版本运行后端时，安装 Xcode 命令行工具，然后在仓库根目录编译本机 OCR 助手。其余平台可使用手工核对。

```bash
rtk proxy mkdir -p .local
rtk proxy swiftc -O scripts/medicine_ocr.swift -o .local/medicine-ocr
```

预约端登录后，选择 **拍照识药**。手机可尝试打开摄像头，电脑可选择本地 JPG、PNG 或 HEIC 图片。上传样图并确认药盒药名和每片含量。勾选 **对照已有医嘱**，分别填写药盒含量 `0.2g` 和虚构医嘱含量 `200mg`，提交后两项均显示一致。把医嘱含量改为 `100mg`，再次提交后规格显示有差异。 [布洛芬片教学药盒图](docs/examples/medicine-label-demo.png)

教学目录仅收录对乙酰氨基酚片和布洛芬片。照片和医嘱均在本机临时处理。完整禁忌以实际药品说明书和医生或药师确认为准。

## 验收

1. 预约端使用长者案例的设备登录，提交一笔未来预约并勾选允许绑定家属查看。
2. 使用对应陪诊师账号接单、开始陪诊、记录已选环节，再完成陪诊。
3. 使用家属账号刷新进度，查看已共享订单的时间线。另一位陪诊师看不到该订单。
4. 再创建一笔未授权共享的订单，确认它只在预约端和对应工作台可见。

`pnpm --dir frontend build` 构建三端，`uv run pytest -q` 执行测试。数据库用例需要先在本地容器创建名为 `didi_escort_test` 的独立库，再以该库作为 `DATABASE_URL` 执行 `uv run alembic upgrade head`，并在测试时将 `DATABASE_URL_TEST` 指向该库。测试数据在每个用例结束后回滚。
