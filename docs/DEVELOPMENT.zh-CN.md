# DiligenceBrief 开发文档

> 面向接手本项目的开发者与 code agent。项目概要、安装与运行方法见根目录 [README.md](../README.md)。
> 约定：代码、注释、提交信息一律使用英文；本文档使用中文。

## 1. 项目定位

从公开来源收集信息，对调查对象（默认：上市公司/组织）做**初步尽职调查与风险筛查**，输出带证据链的报告。
对应 CA6123 作业要求的四阶段循环：

| 作业阶段 | 本项目实现 |
|---|---|
| Perceive（提示/上下文工程、降幻觉） | 共享原则提示词 `roles/prompts.py`；Brief 阶段扩展别名/控制结构作为后续上下文；按角色裁剪上下文（`brief_digest`）；证据必须为原文引文并机器校验 |
| Reason（意图分类/路由、任务分解） | Intake 路由（`roles/intake.py`）；Planner 分解子问题（`roles/planner.py`）；Researcher⇄Critic 反思循环 |
| Action（工具调用） | DDGS 搜索、HTTPX+Trafilatura/pypdf/Playwright 抓取、FTS5 文档库检索、证据/数据点记录、独立 Docker 沙箱中的 shell/python/文件读写、Matplotlib/Graphviz 制图、证据截图、Wikimedia 图片、python-docx/LibreOffice 出版 |
| Learn | （待开发）学习门控代理：从用户反馈/工作过程提炼 skill/preference，经人工审核后注入提示词 |
| 人机协作 | 状态机中的 interrupt 检查点：确认 Brief、审批计划、审阅报告（可修订/补充研究/退回 Brief） |
| 负责任 AI | 证据链与引文校验、事实/指控区分、来源分级、免责声明、网页内容视为不可信数据、沙箱隔离与环境变量清理、预算上限、完整日志；图表只用已核验数据并可追溯（G#→D#→E#→S#）、防误导制图规则、图片许可证白名单与署名、默认排除人物图像、替代文本、AI 生成声明 |
| Bonus | Agentic RAG（案件文档库）、可观测性（events/llm_runs/spans）、离线可复现测试、多模态视觉审阅（通用接口）、Word/PDF 报告；后续：评测集、MCP、高级护栏 |

## 2. 总体架构

```
CLI (Typer) ──► Orchestrator (workflow/orchestrator.py, 持久化状态机)
                   │  每个阶段调用一个/一组 agent（roles/*）
                   ▼
              run_agent (roles/runner.py): 统一运行包装
                   │  usage 记录 / 事件 hook / 预算检查 / max_turns 兜底 / 输出错误重试
                   ▼
              OpenAI Agents SDK (Runner, Agent, SandboxAgent)
                   │ function tools (roles/tools.py)
                   ▼
  web/ (search, fetch)   storage/ (CaseStore, DocumentLibrary)   sandbox/ (Docker 容器)
  report/ (图表、图标、图片、Word/PDF)   vision.py (多模态通用接口)
                   ▼
  SQLite: data/cases.db (业务)   data/sessions.db (对话记忆)   data/cases/<id>/ (文档库、报告、工作区)
```

`Services`（`services.py`）是依赖容器：settings、db、store、library、searcher、fetcher、events、sandbox、
可选的 `model_provider`（测试时注入假模型）。所有 agent 通过 `AgentContext`（`roles/context.py`）拿到它。

## 3. 工作流与状态机

状态定义见 `storage/store.py::CaseStatus`，流转逻辑见 `workflow/orchestrator.py`。

```
new → briefing → await_brief_confirmation ─confirm→ planning → await_plan_approval ─approve→ researching
                    └─revise→ briefing            └─revise→ planning
researching → verifying → synthesizing → illustrating → publishing → await_report_review
await_report_review ─accept→ done（重新发布一次，文档状态改为 Reviewed）
                    ─revise→ synthesizing（带修订指令和上一版报告）
                    ─figures→ illustrating（只重做图表，带审阅意见）
                    ─research→ planner 扩展新任务 → researching（只核查新增 draft findings）
                    ─rebrief→ 清空 tasks/findings（保留文档库和证据）→ briefing
```

- `Orchestrator.start(request)`：Intake 分类 + 建案；越界请求抛 `OutOfScope`。
- `Orchestrator.advance(case_id, response=None)`：一直运行到需要人工输入、`stop_after` 暂停或完成。
  每个阶段结果都已落库，因此任意时刻中断后可 `resume`。
- `auto=True` 时自动通过所有检查点；`config.toml [workflow]` 中 `confirm_brief/approve_plan/review_report` 可单独关闭。
- `stop_after ∈ {brief, plan, research, verify, report}` 用于分阶段调试。

### 3.1 HITL 协议（后续 API/前端直接复用）

`advance()` 返回 `Outcome`；若 `outcome.interrupt` 非空，展示 `interrupt.payload` 并把用户决定作为 `response` 回传：

| interrupt.kind | payload | response |
|---|---|---|
| `confirm_brief` | `version`, `brief`(ResearchBrief JSON), `markdown` | `{"action":"confirm","notes":"…"}` 或 `{"action":"revise","feedback":"…"}`（选择歧义候选实体即为带说明的 revise） |
| `approve_plan` | `version`, `plan`(ResearchPlan JSON), `markdown` | `{"action":"approve","drop_tasks":["T3"]}` 或 `{"action":"revise","feedback":"…"}` |
| `review_report` | `version`, `markdown`, `overall_risk`, `files`（md/docx/pdf 路径）, `figures`（已选图表）, `layout_review`（版面检查结果） | `{"action":"accept"}` / `{"action":"revise","instructions":"…"}` / `{"action":"figures","feedback":"…"}` / `{"action":"research","questions":["…"]}` / `{"action":"rebrief","feedback":"…"}` |

interrupt 存于 `interrupts` 表（open/resolved，含 response），可审计。

## 4. 各 Agent 说明（`roles/`）

| 模块 | Agent | 输入 → 输出 | 工具 |
|---|---|---|---|
| `intake.py` | intake_router | 用户消息 → `IntakeDecision` | 无 |
| `brief.py` | brief_analyst | 请求+intake(+反馈+上一版) → `ResearchBrief` | search/fetch/read/find/search_library |
| `planner.py` | research_planner | Brief(+备注/追加问题/已有任务) → `ResearchPlan` | 无；`_normalise_plan` 统一编号、去重、按优先级截断 |
| `worker.py` | researcher + critic | Brief 摘要 + 任务 → `SubReportDraft` → `CriticReview`，最多 `worker_max_rounds` 轮 | researcher：全部研究工具（启用沙箱时为 `SandboxAgent`，另有 exec_command/run_python/文件读写工具） |
| `verifier.py` | fact_checker | 关键 findings + 证据引文 → `VerificationBatch` | 研究工具（用于补充佐证） |
| `synthesizer.py` | report_editor | 已核查 findings + 数据点 + 任务摘要(+修订指令) → `FinalReport`（含各节 Lucide 图标与 `figure_plan`） | 无 |
| `illustrator.py` | illustrator | 报告提纲 + figure_plan + 标准图表 + 数据点 + 关键证据 → `FigureSelection` | `roles/report_tools.py`：make_chart、inspect_figure、capture_screenshot、find/add_reference_image（启用沙箱时另有 matplotlib 自由制图 + register_sandbox_figure） |
| `qa.py` | case_qa | 追问 → 文本答案；`SQLiteSession` 记忆存于 sessions.db | library 优先，必要时联网 |

提示词集中在 `roles/prompts.py`：`PRINCIPLES`（所有角色共享）+ 角色流程；`build_instructions()` 负责拼接日期等动态上下文。
**改提示词时同步检查 `tests/fakes.py` 中按提示词片段识别角色的 marker。**

### 4.1 证据链（防幻觉核心）

```
Source(S#, 存档全文+元数据+来源分级) ─► Evidence(E#, 原文引文, 字符位置) ─► Finding(F#, 陈述, kind, 置信度, 状态) ─► Report [F#]
                                         └─► Datapoint(D#, 指标/数值/单位/期间) ─► Figure(G#) ─► 报告图表
```

1. `fetch_page` 抓取后自动入库（URL/内容哈希去重），生成 `S#`。
2. `record_evidence` 用 `storage/library.py::locate_in_text` 校验引文（忽略大小写/空白/引号差异，允许 ≥0.85 的模糊匹配），
   **保存的是来源原文而非 agent 版本**；校验失败返回 REJECTED，并记录 `evidence_rejected` 事件。
3. Worker 落库时丢弃不存在的证据 id，以及没有证据的 finding。
4. Verifier 先做确定性复核（无 LLM），再把关键 finding（高重要性/风险标记/指控）交给 LLM 判定 supported/partial/unsupported/contradicted；
   一般 finding 自动接受，但仅有低等级来源时置信度降为 low。
5. Synthesizer 只能引用 supported/partial 的 finding；`_clean_citations` 删除未知引用；`render.py` 生成证据索引和来源列表。

来源分级（`web/source_tier.py`）：official > major_media > reference > other，是透明的启发式规则，可按需扩充域名表。

## 5. 运行包装 `run_agent`

- 每次运行写入 `llm_runs`（requests、tokens、耗时、成败），并累加 `cases.total_tokens`。
- `max_case_tokens` 超限时，新的研究任务抛 `BudgetExceeded`（任务标记为 skipped）。核查与综合不受此限制，保证仍能产出部分报告。
- 达到 `max_turns` 时由 `error_handlers["max_turns"]` 兜底：以 `tool_choice="none"` 追加一轮，强制基于已有信息输出结构化结果。
- `ModelBehaviorError`（输出格式错误）自动重试一次。
- `ToolEventHooks` 把每次工具调用写成 `tool_call` 事件（CLI 实时显示；后续 SSE 推送）。

## 6. 存储

`storage/db.py` 中有完整 schema。主要表：

| 表 | 说明 |
|---|---|
| `cases` | 案件；`status`、`total_tokens`、`counters`（S/E/F 编号）、`meta`（intake 结果、用户备注、待处理反馈） |
| `briefs` / `plans` / `reports` | 带版本号；`briefs.confirmed`、`plans.approved`、`reports.status` |
| `tasks` | 研究任务及 `SubReport` 结果、轮数、错误 |
| `sources` + `source_fts` | 文档库元数据 + FTS5 全文索引 |
| `evidence` / `findings` | 证据与论断 |
| `datapoints` / `figures` / `assets` | 数据点（D#）、图表（G#，按报告版本，draft/selected/rejected）、外部图片与截图（A#，含许可证与署名） |
| `interrupts` | 人工检查点 |
| `events` / `llm_runs` / `spans` | 可观测性：工作流事件、token 用量、SDK trace span |
| `learnings` | 学习门控预留（kind/scope/status：proposed/approved/rejected） |

对话记忆单独存于 `sessions.db`（SDK `SQLiteSession`），只通过 `case_id` 与业务库关联，实现两者解耦。

文档库全文按 `data/cases/<id>/library/S#.txt` 解析（不依赖记录中的绝对路径），因此容器内（/app/data）与宿主机（./data）创建的案件可以互相读取。

文件布局：`data/cases/<case_id>/library/S#.txt|json`、`reports/report_vN.md|docx|pdf`、`figures/vN/G#.png`、`assets/A#.*`、`workspaces/<task>/`（沙箱工作区：unix_local 下实时写入，docker 下在任务结束后导出）；
`data/cache/fetch/` 是抓取缓存（TTL 见配置）。

## 7. Web 工具层（`web/`）

- `search.py`：DDGS `text`/`news`，放到线程中执行；全局限速（`min_interval_s`）+ 退避重试；结果标准化去重。
- `fetch.py`：安全检查（只允许 http/https；拒绝 localhost、私网 IP、`blocked_domains`）→ 磁盘缓存 → HTTPX 流式下载（有大小上限）
  → 按类型提取（HTML 用 Trafilatura，PDF 用 pypdf，纯文本直接使用）→ 文本过短或 HTTP 出错时回退 Playwright 渲染
  → 截断到 `max_chars`。最终状态码 ≥400 视为失败。
  `domain_user_agents` 用于按域名覆盖 UA（SEC 要求 UA 中包含联系方式）。
- Playwright 只在需要时启动，整个进程共享一个浏览器实例；启动失败后本次进程内不再尝试。

## 8. 执行沙箱与容器化（`sandbox/`、`docker-compose.yml`）

### 8.1 沙箱

`[sandbox] backend`：

| 值 | 说明 |
|---|---|
| `docker`（默认） | 每个研究任务一个独立容器，该任务的多轮 researcher 共用。镜像为 `diligencebrief-sandbox`（`sandbox/Dockerfile`）。 |
| `unix_local` | 在宿主机目录中执行，环境变量已清空，但**没有 OS 级隔离**，仅供开发使用。 |
| `none` | 不启用沙箱。 |

沙箱启动失败（Docker 不可用、镜像缺失）时，`SandboxProvider.open` 返回 `None`，researcher 退回无沙箱模式继续运行，同时记录 warning 事件。

模块组成：

- `sandbox/docker_client.py::HardenedDockerSandboxClient`：继承 SDK 的 `DockerSandboxClient`，重写 `_create_container`，加入以下设置：
  - 资源限制：`mem_limit`（`docker_memory`）、`nano_cpus`（`docker_cpus`）、`pids_limit`；
  - 安全设置：`no-new-privileges`，`cap_drop ALL` 后只加回少量必要权限，默认 `network_mode=none`；
  - 不会自动拉取镜像，镜像缺失时给出构建提示。
- `sandbox/tools.py::WorkspaceTools`（SDK `Capability`）：提供 `run_python`、`read_file`、`write_file`、`list_files`、`sync_library`。再加上 SDK `Shell` capability 提供的 `exec_command`，共 6 个工具。
  - 所有路径都相对于工作区根目录；越界路径（`../`、绝对路径）由 SDK 拒绝。
  - `library/` 按策略只读，写入请求会被拒绝。
  - 没有使用 SDK 的 `Filesystem` capability，因为它的 `apply_patch` 依赖 Responses API。
- `sandbox/provider.py`：
  - `SandboxProvider.open()` 是一个异步上下文管理器，负责创建并启动 session，退出时导出 `work/`，然后删除容器。
  - `AgentSandbox.run_config()` 返回 `SandboxRunConfig(session=…)`，SDK 不会接管这个 session 的生命周期。
  - `build_agent()` 生成带有上述 capability 的 `SandboxAgent`。
- 工作区布局：`/workspace/library/`（启动时复制的文档库快照，之后由 `sync_library` 增量同步）和 `/workspace/work/`。
  文档库是通过容器内进程复制进去的，不是 bind mount，因此后端运行在 compose 中时也能正常工作。
  SDK 只允许复制 cwd 之下或已授权的目录，所以代码为文档库添加了只读的 `SandboxPathGrant`（不带 `host_path`，因此不会触发 bind mount）。
- Worker 集成（`roles/worker.py::run_task`）：每个任务打开一个沙箱，每轮研究开始前执行一次 `sync_library`。
- 自检命令：`diligence sandbox-test [--llm]`，检查用户、网络、内存/进程数限制、环境变量中是否有密钥、文档库同步，以及工作区导出。

### 8.2 Docker Compose

| 文件 | 作用 |
|---|---|
| `backend/Dockerfile` | 基于 python:3.12-slim，用 uv 安装依赖并安装 Playwright Chromium（需要 `libatomic1`）；`ENTRYPOINT ["diligence"]` |
| `sandbox/Dockerfile` | 预装 pandas、numpy、pypdf、bs4、rapidfuzz、ripgrep、jq、poppler-utils，以非 root 用户 `sandbox`（UID 1000）运行 |
| `docker-compose.yml` | 见下 |
| `scripts/compose-env.sh` | 生成 compose 用的 `.env`：`HOST_UID`、`HOST_GID`、`DOCKER_GID` |

`docker-compose.yml` 包含两个服务：

- `sandbox`：只用于构建镜像。运行时打印一行后退出；`backend` 通过 `depends_on: service_completed_successfully` 依赖它，从而保证镜像已就绪。
- `backend`：
  - 挂载 `config.toml`（只读）、`./data` 和 `/var/run/docker.sock`；
  - 通过 `env_file` 读取 `.env.local`；
  - 以宿主机 UID/GID 运行，并加入 docker.sock 所属的组（`group_add`），这样宿主机 CLI 和容器可以共用 `./data`。

注意事项：

- 挂载 docker.sock 相当于赋予宿主机 root 权限，只能运行可信的后端代码。
- 将来增加 API 服务时，在 `backend` 服务上改 `command`，或新增一个 `api` 服务，并开放端口。

### 8.3 回合用尽时的证据补救

实测发现：researcher 可能把所有回合都花在搜索上而不记录证据，结果所有 finding 都因为没有证据被丢弃。现在有三层对策：

1. **提示词**：要求边读边记录证据（`RESEARCHER` 第 4 步）。
2. **工具提醒**（`roles/tools.py::_evidence_nudge`）：researcher 或 verifier 搜索/抓取 ≥3 次仍没有证据时，在工具结果末尾附加提醒。
3. **补救阶段**（`run_agent(..., salvage_turns=N)`，对应配置 `workflow.salvage_turns`）：
   - 达到 `max_turns` 后，设置 `ctx.finalizing=True`。此时 `web_search` / `fetch_page` 直接返回禁用提示，agent 只能补记证据后输出结果。
   - 补救阶段如果也用尽回合，再退到 `tool_choice="none"` 强制输出。
   - 补救阶段使用 `agent.clone()`，因为 SandboxAgent 禁止同一个实例同时参与两个 run。

## 9. 报告生成与多模态（`report/`、`vision.py`）

### 9.1 流程

```
synthesizer ─► FinalReport(+figure_plan, 各节 icon)
   ▼
illustrating（roles/illustrator.py）
   1. 标准图表（report/figures.py，纯代码）：时间线（≥3 个可解析日期）、风险热力图（≥2 个风险 finding）、
      股权/控制结构图（brief 中的 parent/subsidiary/shareholder；虚线 = 未独立核验）、指标图（同一指标/单位 ≥2 期）
   2. illustrator agent（report.illustrate=true）：inspect_figure 视觉审阅 → make_chart 修正或补图 →
      可选证据截图、Wikimedia 参考图 → 输出 FigureSelection（位置、图注、替代文本）
   3. apply_selection 确定性校验：id/文件存在、章节名模糊匹配、外部图片须 approved、数量上限；
      agent 失败或选择为空时回退到标准图表
   ▼
publishing（report/publisher.py）
   Markdown（含图）→ python-docx（docx_builder.py）→ LibreOffice 转 PDF（pdf.py）→ 视觉版面检查（可选）
```

### 9.2 数据点与图表的可追溯性

- `record_datapoint`（researcher 工具）：数值必须出现在所引用证据 E# 的原文中（`roles/tools.py::value_in_quote`，
  支持千分位、括号负数和 million/bn 等量级词换算），否则拒绝。
- 图表只能由 D#/F# 生成；`make_chart` 的规格经过校验：指标图单位必须一致（禁止双 y 轴）、最多 3 个系列、柱图从 0 起；
  多系列柱图加 45°/135° 同色调斜纹，保证灰度打印可分辨。
- 配色来自经过 CVD 校验的调色板（`report/style.py`）：分类色固定顺序；风险等级使用保留的状态色，且总是与图标和文字标签一起出现。
- 每张图的图注下方附来源行，附录 C 列出图表使用的数据点和外部图片的许可证。

### 9.3 Word 模板（`report/docx_builder.py`）

样式由代码设定（A4、Calibri/Carlito、标题色、Caption、Evidence Quote 等），结构为：封面（风险徽章、元数据、免责声明）
→ 目录（TOC 域，Word 打开时刷新；LibreOffice 转 PDF 时用 UNO 脚本 `report/scripts/lo_convert.py` 更新页码）
→ 执行摘要 → 主体概况表 → 关键风险表 → 各主题章节（插图）→ 时间线 → 信息缺口 → 附录 A 证据索引 / B 来源 / C 数据与图片署名 / D 方法与负责任 AI 声明。
`[F#]` 为指向证据索引书签的内部超链接，证据中的 `[S#]` 链接到来源表；图片带替代文本（docPr descr）。

图标：`report/icons.py` 内置 Lucide 1.84（ISC 许可，2151 个，压缩 JSON），支持按名称和标签搜索；cairosvg 着色后栅格化。
synthesizer 在提示词中拿到推荐图标列表，无效名称由 `icons.resolve` 按章节关键词兜底。

### 9.4 多模态（通用接口）

`vision.py::VisionService` 对上提供 `ask(images, prompt)`，对下有两种传输方式：

| 传输方式 | 适用 | 说明 |
|---|---|---|
| `chat_completions` | DeepSeek、OpenAI、Gemini 的 OpenAI 兼容端点、Qwen-VL、vLLM … | user 消息中放 `image_url`（base64 data URL） |
| `litellm` | Gemini 原生 API 等 | `litellm.acompletion`，由 LiteLLM 转为供应商原生格式 |

`[llm.vision] mode`：
- `tool`（默认）：图片单独发给视觉模型，agent 拿到文字审阅结果（`VERDICT: pass/revise` + 问题列表），结果写入 figure.review；
- `native`：`inspect_figure` 直接返回 `ToolOutputImage`，由 agent 自己的模型看图。需要 `llm.api = responses` 或 `litellm`
  （SDK 在 Chat Completions 的 tool 消息中会丢弃图片），否则自动降级为 `tool`；
- `off`：只做确定性检查。

视觉模型默认继承 `[llm]` 的端点、模型和 key；单独配置时 key 放在 `.env.local` 的 `DILIGENCE_LLM__VISION__API_KEY`。
所有图片在上传前缩放（`max_image_px`）并重新编码；图片中的文字视为不可信数据。视觉调用计入 `llm_runs`（agent=`vision`）和案件 token 预算。
`diligence check` 会发送一张合成测试图（数字 47 + 蓝色方块）检测视觉能力。

用途：图表自审（inspect_figure）、参考图片审核（相关性、是否含可识别人物、水印）、PDF 版面检查（`report.layout_review_pages`）。

实测（DeepSeek，真实 Hyflux 案件）：视觉模型共审阅 14 次，指出的问题都具体可操作，例如时间线标签被截断、负值标签压住坐标轴、括号标注错位、
灰度打印下系列难以区分、证据截图里看不到引文。illustrator 据此重画，最终只选用审阅通过的 3 张图；第 1、3 页的版面检查结果均为 pass。
其中 illustrator 的 token 消耗较高（约 130 万，主要来自沙箱自由制图的多轮迭代），因此增加了 `report.max_custom_charts`，
在提示词中写明回合预算，并把 `illustrator_max_turns` 下调到 24。

**接入 Gemini（原生）**：`config.toml` 中设 `llm.api = "litellm"`、`llm.model = "gemini/<模型名>"`、`base_url = ""`、
`llm.vision.mode = "native"`；`.env.local` 中 `DILIGENCE_LLM__API_KEY` 填 Gemini API key。结构化输出若遇到 schema 兼容问题，改用 `structured_output = "prompt"`。

### 9.5 外部图片（保守策略，`report/images.py`）

- 参考图片只来自 Wikimedia Commons API（带许可证、作者、限制等元数据）：许可证必须在 `allowed_image_licenses` 白名单内，
  NonFree 拒绝，`personality` 限制（可识别人物）默认拒绝；导入时再用视觉模型确认相关性、是否有人物；没有视觉模型时只接受 logo。
- 证据图（`capture_screenshot`）：先用 Playwright 打开来源的实时页面（先展开 `<details>` 折叠内容），用 `window.find` 定位引文并叠加高亮框，截取引文附近区域；
  如果页面是 PDF、引文已不在实时页面上或无法截图，则改为用**存档原文**渲染“证据摘录卡”（引文高亮 + 前后文 + 来源与访问日期，`charts.evidence_card`），
  这种图可以离线核查，不受网页后续改动影响。
- 下载走抓取器的 SSRF 检查（含重定向后的地址），并用 Pillow 校验和重新编码（去除元数据和活动内容），按 sha256 去重。

### 9.6 运行环境

| 依赖 | 用途 | 缺失时 |
|---|---|---|
| Graphviz `dot` | 结构图 | 跳过结构图（`check` 中提示） |
| LibreOffice（+ python3-uno） | PDF（+ 目录页码） | 不生成 PDF / 目录无页码 |
| libcairo | 图标栅格化 | 文档不带图标 |
| Playwright Chromium | 证据截图 | 不截图 |

后端镜像已包含全部依赖；沙箱镜像包含 matplotlib、Graphviz 和字体，供 illustrator 在沙箱中自由制图（默认 2 GB 内存、2 CPU、512 进程）。

## 10. 配置

`config.toml`（默认值）→ `.env.local`（密钥）→ 环境变量 `DILIGENCE_<SECTION>__<KEY>`（优先级最高）。
加载逻辑在 `config.py`：从 cwd 向上查找含 `config.toml` 的目录作为项目根，也可用 `DILIGENCE_ROOT` 指定。

常用参数：

- `[llm]`：`base_url`、`model`、`api`（`chat_completions` 兼容任意 OpenAI 兼容端点；`responses` 仅限官方）、`temperature`（推理模型请留空）、`[llm.role_models]`。
  - `structured_output`：`json_schema` 使用原生 `response_format=json_schema`；`json_object` / `prompt` 把 JSON Schema 写进提示词，由 `run_agent` 本地解析和校验，失败时把错误发回模型重写，最多 2 次（DeepSeek 等不支持 json_schema 的服务用这两种）。
  - `reasoning_effort` 与 `[llm.role_reasoning_effort]`：思考强度，取值 none/minimal/low/medium/high/xhigh/max，`""` 表示不发送该参数（使用服务端默认）。Chat Completions 下作为 `reasoning_effort` 发送，Responses 下作为 `reasoning.effort` 发送。角色级设置优先于全局设置。实现在 `llm.model_settings(settings, role)`。
  - `[llm.extra_body]`：厂商特有字段，原样合并进请求体，例如思考开关。
- `[workflow]`：检查点开关、各角色 `max_turns`、`max_tasks`、`max_parallel_workers`、`worker_max_rounds`、`max_case_tokens`、
  `search_budget`/`fetch_budget`（按角色设置单次运行的工具预算）、`dimensions`（规划维度）、`report_language`。
- `[llm.vision]`：见 9.4；`[report]`：输出格式、是否运行 illustrator、图表/证据图/参考图/沙箱自由制图数量上限、许可证白名单、PDF 引擎、版面检查页数。
  开发调试可用 `diligence illustrate <case_id> [--feedback "..."]` 对最新报告版本重新配图并重新发布。
- `llm.api = "litellm"`：所有 agent 经 LiteLLM 调用供应商原生 API（`llm.model_provider_for` 返回 `LitellmKeyProvider`）。
- `[fetch]`/`[search]`/`[sandbox]`：见文件内注释。

Tracing：`llm.configure_llm` 用 `SqliteTraceProcessor` 替换 SDK 默认的 OpenAI 上传器，trace 只写本地 `spans` 表。

## 11. 测试

```bash
cd backend && uv run pytest -q
```

- `tests/fakes.py`：`FakeModel` 根据系统提示词识别角色，按固定脚本先调用工具、再输出结构化结果；`fake_search`/`fake_fetch` 替代网络。
  测试覆盖全流程，并刻意构造以下边界情况：
  - 改写过的引文会被拒绝；
  - 不存在的证据 id 会被剔除；
  - 没有证据的 finding 会被丢弃；
  - 报告中的虚假引用会被删除；
  - Critic 会强制第二轮。
- `test_workflow.py`：自动全流程、HITL 全流程（选择歧义实体、删减任务、补充研究、修订、接受）、`stop_after` 与 `resume`。
- `test_runner.py`：所有 `output_type` 和工具 schema 都兼容 strict JSON schema；验证 max_turns 兜底。
- `test_cli.py`：用模拟键盘输入驱动交互式 CLI。
- `test_units.py`：引文定位、存储、规划归一化、来源分级、HTTP 抓取（respx）与安全拦截。
- `test_report.py`：图表渲染与校验、数据点数值校验、图标、许可证策略（模拟 Commons API）、视觉三种模式（假视觉后端）、
  带图表的全流程 + docx 结构（书签、超链接、替代文本）、illustrator 失败回退、`figures` 审阅动作、PDF 导出（有 LibreOffice 时）。

联网冒烟测试：`uv run diligence check`、`search`、`fetch`。真实 LLM 全流程：`run … --auto --stop-after brief` 逐段验证。

新增 agent 时，在 `FakeModel` 中加对应的 `_<role>` 脚本，并在 `_role` 的 marker 表里登记提示词片段。

## 12. 开发路线（剩余模块）

| 优先级 | 模块 | 要点 |
|---|---|---|
| P0 | 真实模型联调 | 填好 key/model 后逐段运行，按实际行为调提示词与预算 |
| P1 | 学习门控（Learning Gate） | 监听 `events`/`interrupts`（用户修订、拒绝、反复纠正、成功检索路径）→ 先用规则触发，再由 LLM 起草 `learnings` 提案 → 用户同意/拒绝/修改 → 按 scope 注入 `build_instructions(extra=…)` |
| P1 | 评测 | 黄金实体集（有已知风险事件的公司与"干净"的公司），指标包括实体识别、已知风险召回、引文精确率、unsupported 比例、token 用量与耗时 |
| P1 | FastAPI + SSE | 直接包装 `Orchestrator.start/advance`；`EventBus.subscribe` 推流；interrupt 协议见 3.1 |
| P2 | React 前端（pnpm） | 案件列表、Brief 确认、计划审批、实时进度、报告审阅（引文悬浮显示证据）、学习收件箱、trace |
| P2 | 护栏增强 / MCP | 注入检测、PII 脱敏；把结构化公开数据源（GLEIF、SEC EDGAR、Wikidata）封装成 MCP server |

## 13. 已知限制

- 来源分级是基于域名表的启发式规则；DDGS 结果受上游搜索引擎限流影响。
- 引文模糊匹配阈值为 0.85，对极短引文（<8 字符）一律拒绝，工具层要求 ≥20 字符。
- `unix_local` 没有 OS 级隔离；`docker` 沙箱依赖宿主机 docker.sock。
- researcher 的 token 消耗较高（实测单个任务约 80 万 token，主要是输入上下文）；可以调低 `researcher_max_turns`、`search_budget` / `fetch_budget`，或把 researcher 换成更便宜的模型。
- 报告与整个程序目前按英文设计。
- 宿主机运行时，结构图需要安装 Graphviz、PDF 需要 LibreOffice；容器内已包含。
- 证据截图来自页面的实时版本，可能与存档时内容不同（找不到引文时会在图注中注明）。
- DOCX 打开时 Word 会提示更新域（用于刷新目录页码）。
