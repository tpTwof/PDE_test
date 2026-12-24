# 渝兴汽车 · 企业知识助手

用同一入口查询考勤和报销。前端使用 React 19、TypeScript 和 Vite，生产构建由 FastAPI 同源提供。开发环境使用 Python 3.14、Node.js 24 和 npm 11。

## 代码分层

[main.py](main.py) 负责 FastAPI 初始化、路由注册、中间件和静态文件。后端按职责拆分，修改业务规则时可以独立运行测试。

| 位置 | 职责 | 修改示例 |
| --- | --- | --- |
| [backend/api](backend/api) | 请求校验、鉴权依赖、Cookie 和 SSE 编码 | 调整请求字段看 schemas.py，调整流式协议看 chat.py |
| [backend/services](backend/services) | 会话、问答、检索、答案与文档发布流程 | 调整检索融合看 retrieval.py，调整证据选择看 answers.py |
| [backend/domain](backend/domain) | 拆问与追问、权限规则和业务错误 | 新增口语别名看 query.py，修改权限收紧规则看 documents.py |
| [backend/infra](backend/infra) | SQLite 存储、Word 解析与外部模型 | 调整表格解析看 word.py，更换模型看 cloud.py |
| [tests](tests) | 分层与接口契约检查、集成测试、评测和延迟测量 | 从项目根目录用模块方式执行 |

以一轮问答为例，[路由](backend/api/chat.py)接收问题，[会话流程](backend/services/chat.py)调用[拆问规则](backend/domain/query.py)，再由[答案模块](backend/services/answers.py)选择允许读取的资料并调用[检索模块](backend/services/retrieval.py)。回答事件返回路由后才编码为 SSE。领域模块不依赖 FastAPI、数据库或模型 SDK。业务模块仍使用单进程内存状态。

前端入口是 [frontend/src/main.tsx](frontend/src/main.tsx)。[Auth](frontend/src/Auth.tsx) 管理登录注册，[Chat](frontend/src/Chat.tsx) 和 [useChat](frontend/src/useChat.ts) 管理对话和追问，[Evidence](frontend/src/Evidence.tsx) 展示原文与排名，[Admin](frontend/src/Admin.tsx) 负责文档维护与任务轮询。[api.ts](frontend/src/api.ts) 统一处理请求、登录失效和流事件解析。

## 在 Windows 上运行

### 首次安装

仓库不包含比赛知识库及本地数据库。首次克隆后，请将获授权的 22 份人力资源部和 23 份财务部 DOCX 分别放入项目根目录的 `比赛知识库/人力资源部/` 和 `比赛知识库/财务部/`。缺少原始文件时无法初始化空库。

安装 uv 和 Node.js 后，在项目根目录执行以下命令。uv 根据 `.python-version` 选择 Python 3.14，自动管理 `.venv`，并按 `uv.lock` 安装依赖。

```powershell
uv sync --locked
npm --prefix frontend ci
npm --prefix frontend run build
```

### 日常启动

```powershell
uv run --locked uvicorn main:app --host 127.0.0.1 --port 8765
```

打开 [本机页面](http://127.0.0.1:8765/)。FastAPI 直接提供 `frontend/dist` 中的页面和静态资源。前端代码更新后需重新运行 `npm --prefix frontend run build`。构建目录和依赖不提交到 Git。

### 前端热更新

保持 FastAPI 在 8765 端口运行，另开终端执行 `npm --prefix frontend run dev`。访问 [Vite 开发页面](http://127.0.0.1:5173/)，请求通过 Vite 转发到后端。使用同一主机名可保留 Cookie。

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

账号保存在 `data/accounts.sqlite`，只保存 Argon2id 哈希。重启后用注册时的用户名和密码重新登录。授予的阅读范围与 demo_employee 相同，注册接口不接受角色或权限。该功能不核验真实员工身份。

在服务器设置 `KB_INVITE_CODE` 后，所有注册都需要匹配该共享邀请码。非本机访问或 `KB_HTTPS=1` 时未配置邀请码会关闭自助注册。只在本机演示使用 HTTP，反代部署请开启 HTTPS 并正确传递客户端信息。邀请码可以重复使用。

## 维护与外部服务

- 上传仅支持与比赛文件相同结构的 DOCX，最大 10 MB。封面需有部门、「主题」、文种、文件编号与版本，正文使用标题 1 的“第N章 …”。两江版文件名保留“两江”。替换时同时修改封面版本和表单版本。
- 新版本待发布，需选择角色、保存策略并重建该部门。撤回和收紧立即生效。放宽授权要等重建成功。重建期间修改同部门策略会取消该次发布。撤回后旧文件仍留在本地存储，访问由当前版本与权限控制。
- 默认关闭外发，使用 jieba、BM25 和流程表字段抽取。说明类问题显示匹配原文。口语别名和步骤映射属于规则检索。无模型时界面显示降级。首批演示文档有两项文档级许可，新增版本默认均关闭。
- 云端为可选配置。启动时将上方命令中的 `uv run --locked` 改为 `uv run --locked --extra cloud`，uv 会自动安装云端依赖。核实文档外发许可、脱敏和费用后，在服务端设置 `KB_CLOUD=1`、`DASHSCOPE_API_KEY` 与 `DEEPSEEK_API_KEY`，重启后在维护页分别重建两个部门。首次会分批向百炼发送获准的片段，生成 1024 维向量。重建复用未变版本的向量。查询按授权文档与批次过滤 Chroma，再通过 RRF 合并前十名。正文由 LangChain 调用 DeepSeek，校验返回文字属于授权原文后分片发送。外发前正则替换长号码和邮箱，不能替代人工检查。
- 正式部署应在同源 HTTPS 反代后启用 `KB_HTTPS=1`，关闭代理响应缓冲，分别设置 `KB_PASSWORD_EMPLOYEE`、`KB_PASSWORD_HR`、`KB_PASSWORD_FINANCE`、`KB_PASSWORD_TEST`、`KB_PASSWORD_ADMIN`，未配置密码的账号在此模式下不可用。不要公开演示密码、原始知识库或 data 目录。当前是比赛单进程演示，尚未对接企业身份系统。

## 验证

```powershell
uv run --locked python -X utf8 -m tests.evaluate
uv run --locked python -X utf8 -m tests.smoke
uv run --locked python -X utf8 -m tests.latency
uv run --locked python -X utf8 -m unittest tests.test_layers tests.test_registration
```

第一项针对未改动的初始库生成 data/results.json，含标准证据、答案、排名、耗时。第二项在临时库测试鉴权、替换、撤回与模型故障。第三项在进程内测首个 SSE 回答片段耗时。第四项检查依赖方向和接口路径、方法及注册流程。默认本地配置即可复测。详见[评测报告](docs/评测报告.md)和[接口契约](docs/接口文档.md)。

### React 验证

```powershell
npm --prefix frontend test
npm --prefix frontend run build
uv run --locked --group browser python -X utf8 -m tests.browser
```

前端单测覆盖 SSE 的中文分片、连续事件、连接中断和错误。浏览器测试依赖本机 Chrome，使用临时账号与知识库。Playwright 把页面请求转发给进程内 FastAPI 测试客户端，不监听网络端口。测试会在 data 目录生成桌面和移动端截图。流式传输时序请在实际部署环境另测。
