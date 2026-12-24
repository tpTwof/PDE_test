# 渝兴汽车 · 企业知识助手

用同一入口查询考勤和报销。前端使用 React 19、TypeScript 和 Vite，生产构建由 FastAPI 同源提供。开发环境使用 Python 3.14、Node.js 24 和 npm 11。

## 代码分层

[backend/main.py](backend/main.py) 组装 FastAPI 应用。根目录的 [pyproject.toml](pyproject.toml) 将入口指向 `backend.main:app`，从根目录运行即可。

| 位置 | 职责 |
| --- | --- |
| [backend/agent](backend/agent) | 智能问答。chat.py 接收提问并推送回答，service.py 串联拆问、检索、生成和会话保存，prompts.py 存放提示词 |
| [backend/conversation](backend/conversation) | 会话历史、重命名、删除、查看引用和检索记录。会话保存在当前登录会话的内存中 |
| [backend/auth](backend/auth) | 注册、登录、退出和身份校验。dependencies.py 提供登录和管理员权限检查 |
| [backend/document](backend/document) | 文档上传、访问权限、下架、后台任务和 SQLite 存储 |
| [backend/rag/offline](backend/rag/offline) | parser.py 解析 Word 和校验封面，splitter.py 按段落和表格行切分，indexing.py 构建并发布索引 |
| [backend/rag/online](backend/rag/online) | retrieval.py 检索，ranking.py 合并排名，evidence.py 筛选证据并记录引用 |
| [backend/rag](backend/rag) | 离线和在线共用的分词、向量化、向量存储和切片模型 |
| [backend/common](backend/common) | 请求模型基类、错误响应、中间件、脱敏和 ID 生成 |
| [backend/config](backend/config) | settings.py 读取环境变量，paths.py 定位文件，business.py 加载[检索与生成参数](config/retrieval.toml) |
| [frontend/src](frontend/src) | main.tsx 挂载 App.tsx，features 按 auth、chat、admin 分组，api 封装请求与流事件，components 存放通用组件 |
| [tests](tests) | unit 检查分层和接口契约，integration 验证注册与业务流程，evaluation 评测质量和延迟，e2e 验证桌面和移动端 |

改功能时先找业务目录。通常从 `router.py` 看接口，从 `model.py` 看参数，从 `service.py` 看业务处理，从 `crud.py` 看数据读写。流式问答的接口在 [agent/chat.py](backend/agent/chat.py)。

- **修改文档切分**。从 [文档上传](backend/document/service.py) 跟到 [Word 解析](backend/rag/offline/parser.py) 和 [切分规则](backend/rag/offline/splitter.py)。管理员重建索引时再由 [索引发布](backend/rag/offline/indexing.py) 处理。
- **修改问答**。从 [问答流程](backend/agent/service.py) 跟到 [拆问规则](backend/agent/query.py) 和 [回答生成](backend/agent/generation.py)。生成时只检索用户有权读取的文档，支持本地关键词检索以及可选的向量检索。回答完成后由 [会话存储](backend/conversation/crud.py) 保存。

### LangChain 问答流程

- 关键词检索使用 LangChain `BM25Retriever` 和 jieba，根据授权范围构建语料，保留流程表词权重、稳定排序和正分过滤。
- `RunnableParallel` 并行执行关键词和向量分支。`EnsembleRetriever` 按片段 ID 做加权 RRF，原文相同但来源不同的片段分别保留。检索通道、原始名次和融合分数可在有权限的账号中查看。
- 向量分支使用 LangChain `OpenAIEmbeddings` 调用**百炼的兼容端点**，只需要百炼密钥。项目的 `Embeddings` 适配器负责脱敏和向量校验。Chroma 保留原生读写接口，以复用已有索引、批次过滤和授权控制。
- 允许生成时，说明类问题走 `ChatPromptTemplate | ChatDeepSeek | StrOutputParser`。只接受原文中连续出现的内容。流程表仍由本地规则抽取。检索与生成均禁用 LangSmith 追踪。

## 在 Windows 上运行

### 首次安装

仓库不包含比赛知识库及本地数据库。首次克隆后，请将获授权的 22 份人力资源部和 23 份财务部 DOCX 分别放入 `knowledge/hr/` 和 `knowledge/finance/`。对应新目录不存在时沿用原有的 `比赛知识库/人力资源部/` 和 `比赛知识库/财务部/`。缺少原始文件时无法初始化空库。

安装 uv 和 Node.js 后，在项目根目录执行以下命令。uv 根据 `.python-version` 选择 Python 3.14，自动管理 `.venv`，并按 `uv.lock` 安装依赖。

```powershell
uv sync --locked
npm --prefix frontend ci
npm --prefix frontend run build
```

### 日常启动

```powershell
uv run fastapi dev
```

后端启动时自动加载项目根目录的 `.env`。首次配置可复制 [.env.example](.env.example)，已有同名进程环境变量优先。缺少文件时使用环境变量和内置默认值。修改后重启后端。也可在 PowerShell 运行 `./scripts/dev.ps1`，启用云端依赖时加 `-Cloud`。

打开 [本机页面](http://127.0.0.1:8000/)。开发模式会自动重载后端。FastAPI 直接提供 `frontend/dist` 中的页面和静态资源。前端代码更新后需重新运行 `npm --prefix frontend run build`。构建目录和依赖不提交到 Git。

### 前端热更新

保持 FastAPI 在 8000 端口运行，另开终端执行 `npm --prefix frontend run dev`。访问 [Vite 开发页面](http://127.0.0.1:5173/)，请求通过 Vite 转发到后端。使用同一主机名可保留 Cookie。

## 演示账号

首次启动自动导入 45 份 DOCX，SQLite 在 data 下按部门保存原件、片段和策略。会话、任务状态、对话和引用绑定只存在当前进程，重启后需要重新登录。运行单个 worker。只有本机 HTTP 演示使用默认密码 `Yuxing2026!`。

| 账号 | 阅读范围 | 额外功能 |
| --- | --- | --- |
| demo_employee | 两份考勤手册和报销指引 | 提问与查原文 |
| demo_hr | 员工范围及全部人事文件 | 查排名 |
| demo_finance | 员工范围及全部财务文件 | 查排名 |
| demo_test | 同普通员工 | 查排名，支持评测 |
| demo_admin | 同普通员工 | 查排名、维护两部门 |

可以先问“考勤作业手册里的申请要多久？”，选择“两江工厂版”，再追问“换成未标工厂的那份呢？”。新对话中可问“两江版考勤手册和报销工作指引的申请时限各是多少？”。点击来源核对原文。未指定具体表号的流程问题默认按第 1 章首表解释。未指定资料类型时考勤优先手册，报销优先指引。个人进度不在范围内。

## 注册普通员工账号

在登录页选择“注册账号”，填写用户名、密码和确认密码，然后点击“注册并自动登录”。本机 HTTP 演示默认可留空邀请码。用户名以英文字母开头，允许英文字母、数字和下划线，共 3–32 位，不区分大小写，保留 `demo_` 前缀。密码 8–128 个字符，不能全为空白。

新安装默认用 `data/database/` 保存账号库 `accounts.sqlite` 和部门库。已有库继续使用 `data/`，显式设置 `KB_DATA` 时直接使用指定目录。账号库中只保存 Argon2id 哈希。重启后用注册时的用户名和密码重新登录。授予的阅读范围与 demo_employee 相同，注册接口不接受角色或权限。该功能不核验真实员工身份。

在服务器设置 `KB_INVITE_CODE` 后，所有注册都需要匹配该共享邀请码。非本机访问或 `KB_HTTPS=1` 时未配置邀请码会关闭自助注册。只在本机演示使用 HTTP，反代部署请开启 HTTPS 并正确传递客户端信息。邀请码可以重复使用。

## 维护与外部服务

- 上传仅支持与比赛文件相同结构的 DOCX，最大 10 MB。封面需有部门、「主题」、文种、文件编号与版本，正文使用标题 1 的“第N章 …”。两江版文件名保留“两江”。替换时同时修改封面版本和表单版本。
- 新版本待发布，需选择角色、保存策略并重建该部门。撤回和收紧立即生效。放宽授权要等重建成功。重建期间修改同部门策略会取消该次发布。撤回后旧文件仍留在本地存储，访问由当前版本与权限控制。
- 默认关闭外发，使用 jieba、BM25 和流程表字段抽取。说明类问题显示匹配原文。口语别名和步骤映射属于规则检索。无模型时界面显示降级。首批演示文档有两项文档级许可，新增版本默认均关闭。
### 开启混合检索

1. 在根目录 `.env` 设置 `KB_CLOUD=1` 和 `DASHSCOPE_API_KEY`。默认采用百炼 `text-embedding-v4`，维度为 1024。仅使用混合检索时可留空 `DEEPSEEK_API_KEY`，填写后还可为获准的资料启用回答生成。
2. 从根目录执行 `uv run --locked --extra cloud fastapi dev`，或运行 `./scripts/dev.ps1 -Cloud`。后续也请使用带云端依赖的命令。
3. 用 `demo_admin` 进入「文档维护」，核实文档外发许可和费用。在「策略」中确认「允许发送到百炼生成向量」，保存后按部门点击「重建人力资源部索引」和「重建财务部索引」。等待任务成功。首次构建会分批发送获准的片段，查询时会发送问题。系统会先替换长号码和邮箱，仍需人工检查。
4. 用有阅读和排名权限的账号提问，确认显示「混合检索」，打开「查看检索排名」查看向量名次。系统用 RRF 融合 BM25 和向量排名。某次查询选中的文档必须全部获准向量化且具有已发布索引，否则该次查询会回退到关键词检索。超时和索引不可用也会回退。

### 部署

- 正式部署应在同源 HTTPS 反代后启用 `KB_HTTPS=1`，关闭代理响应缓冲，分别设置 `KB_PASSWORD_EMPLOYEE`、`KB_PASSWORD_HR`、`KB_PASSWORD_FINANCE`、`KB_PASSWORD_TEST`、`KB_PASSWORD_ADMIN`，未配置密码的账号在此模式下不可用。不要公开演示密码、原始知识库或 data 目录。当前是比赛单进程演示，尚未对接企业身份系统。

## 验证

```powershell
uv run --locked python -X utf8 -m tests.evaluation.evaluate
uv run --locked python -X utf8 -m tests.integration.smoke
uv run --locked python -X utf8 -m tests.evaluation.latency
uv run --locked python -X utf8 -m unittest discover
```

第一项针对未改动的初始库生成 tests/outputs/results.json，含标准证据、答案、排名、耗时。第二项在临时库测试鉴权、替换、撤回与模型故障。第三项在进程内测首个 SSE 回答片段耗时。第四项检查依赖方向和接口路径、方法及注册流程。默认本地配置即可复测。详见[评测报告](docs/reports/评测报告.md)和[接口契约](docs/api/接口文档.md)。

安装云端依赖后可运行 `uv run --locked --extra cloud python -m unittest tests.integration.test_langchain`。测试在内存中创建 Chroma 集合，模拟百炼 SDK 与 DeepSeek 返回结果，无需配置真实密钥。

### React 验证

```powershell
npm --prefix frontend test
npm --prefix frontend run build
uv run --locked --group browser python -X utf8 -m tests.e2e.browser
```

前端单测覆盖 SSE 的中文分片、连续事件、连接中断和错误。浏览器测试依赖本机 Chrome，使用临时账号与知识库。Playwright 把页面请求转发给进程内 FastAPI 测试客户端，不监听网络端口。测试会在 tests/outputs/screenshots 目录生成桌面和移动端截图。流式传输时序请在实际部署环境另测。
