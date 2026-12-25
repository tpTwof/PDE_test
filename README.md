# 企业知识问答

P1 已实现人事、财务两库单问题多轮问答。[实施方案](docs/design/P1实施方案.md) · [前端设计](docs/design/P1前端设计.md) · [验收记录](docs/test/P1_工程与业务验收测试报告.md)

[P1.2 多账号注册与授权](docs/design/P1.2多账号注册与授权.md) 已完成开发与本地回归测试，支持邀请码注册、管理员审核、部门成员与动态角色授权。

[P2 问答质量与混合检索](docs/design/P2_实施.md) 已完成开发，支持本地 BGE 向量检索、RRF 融合、单轮多问拆分、跨库指代、检索诊断接口与离线评测。[测试报告索引](docs/test/README.md)

## 本地启动

在根目录使用 PowerShell、uv、Python 3.12–3.14 和 Node.js 24。首次准备时保留原始的 `比赛知识库/人力资源部`、`比赛知识库/财务部` 两个目录及文件名。

```powershell
# 首次安装、导入、生成类型、构建前端并启动
.\scripts\dev.ps1 -Setup
# 已准备好环境时直接启动
.\scripts\dev.ps1
```

访问 [知页](http://127.0.0.1:8060/)。首次启动为 `employee`、`hr`、`finance` 分别生成随机密码，保存在仅供本机开发使用的 `data/accounts.txt`，请妥善保管。服务只监听本机，使用单个 Uvicorn 进程。帐号密码在数据库中使用 Argon2 哈希。使用 HTTPS 时设 `COOKIE_SECURE=true`。

业务库和 LangGraph 检查点分别使用 `data/business.sqlite` 和 `data/context.sqlite`。重复导入跳过相同版本，发现同版本内容变化会回滚。不要将旧数据库放进该目录。

默认只做本地精确定位和 BM25 检索。按字段回答表格问题，解释类问题优先返回可核对的原文。模型密钥不会自动启用外发。`ALLOW_EXTERNAL_QUERY` 仅控制问题外发，每个文档版本另有独立的生成与向量化许可，初始均关闭。P1 不执行向量化。

## 开发与测试

```powershell
.\.venv-app\Scripts\python.exe -m pytest -q
.\.venv-app\Scripts\ruff.exe check backend scripts tests
npm.cmd --prefix frontend test
npm.cmd --prefix frontend run generate
npm.cmd --prefix frontend run build
# 开发热更新，另开终端并保持后端运行
npm.cmd --prefix frontend run dev
```

自动测试在临时目录重新导入 DOCX，不需要模型密钥。仅在获准访问外部模型时使用 `python -m scripts.check_model` 验证合成数据，使用项目虚拟环境并按 `.env.example` 配置。实际资料验收与默认测试隔离。

## 设计依据

| 要解决的问题 | 查阅 |
|---|---|
| 谁在使用、痛点是什么、怎样验收 | [需求分析与验收场景](docs/requirements/需求规格说明书.md) |
| 本阶段包含哪些业务 | [P1–P5 落地路线](docs/design/企业知识问答落地路线图.md) |
| 如何选库、生成、鉴权与发布 | [技术架构](docs/design/技术方案设计文档.md) |
| 功能放在哪个目录、模块能否互相调用 | [目录分层](docs/design/目录分层.md) |
| 前后端如何联调 | [HTTP 与 SSE](docs/api/接口文档.md) · [字段字典](docs/api/字段字典.md) · [OpenAPI 3.1](docs/api/openapi.json) |
| 后端各层如何交接 | [内部接口与状态类型](docs/api/内部接口.md) |

需求编号 R01–R10 用于关联用例，阶段 P1–P5 表示能力首次开放时间。HTTP 字段、类型和状态码以 OpenAPI 为准，业务行为和事件顺序见调用手册。

[比赛说明](docs/比赛项目说明.html)和[课程安排](docs/课程安排.html)为原始材料。投标模拟稿与[旧版评测](docs/test/P0_历史旧版基线评测报告.md)仅供历史参考。
