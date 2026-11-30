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
| Action（工具调用） | DDGS 搜索、HTTPX+Trafilatura/pypdf/Playwright 抓取、FTS5 文档库检索、证据/数据点记录、独立 Docker 沙箱中的 shell/python/文件读写、Matplotlib/Graphviz 制图、证据截图、Wikimedia 图片、HTML 模板 + WeasyPrint 出版（HTML/PDF） |
| Learn（上下文学习） | `learning/`：Learning Gate 从检查点反馈与过程信号提炼经验，经人工批准后注入对应角色提示词；few-shot 示例库（种子示例 + 人工批准的计划，匿名化后按相似度检索）；按已核验证据计算的来源信誉（Beta 后验，bandit 式）。见 4.2 |
| 人机协作 | 状态机中的 interrupt 检查点：确认 Brief、审批计划、审阅报告（可修订/补充研究/退回 Brief） |
| 负责任 AI | 证据链与引文校验、事实/指控区分、来源分级、免责声明、网页内容视为不可信数据、沙箱隔离与环境变量清理、按角色的工具/回合预算、完整 token 记录与日志；图表只用已核验数据并可追溯（G#→D#→E#→S#）、防误导制图规则、图片许可证白名单与署名、默认排除人物图像、替代文本、AI 生成声明 |
| Bonus | Agentic RAG（案件文档库）、可观测性（events/llm_runs/spans）、离线可复现测试、多模态视觉审阅（通用接口）、Word/PDF 报告；后续：评测集、MCP、高级护栏 |

## 2. 总体架构

```
Web UI (React, frontend/) ──AG-UI/SSE + REST──► FastAPI (api/)：RunManager 后台运行、LiveHub 实时事件
CLI (Typer) ─────────────────────────────────┐        │
                                             ▼        ▼
                                Orchestrator (workflow/orchestrator.py, 持久化状态机)
                   │  每个阶段调用一个/一组 agent（roles/*）
                   ▼
              run_agent (roles/runner.py): 统一运行包装
                   │  实时 token 计数 / 事件 hook / 瞬时错误重试与续跑 / max_turns 兜底 / 输出错误重试
                   ▼
              OpenAI Agents SDK (Runner, Agent, SandboxAgent)
                   │ function tools (roles/tools.py)
                   ▼
  web/ (search, fetch)   storage/ (CaseStore, DocumentLibrary)   sandbox/ (Docker 容器)
  report/ (图表、图标、图片、HTML 模板/PDF)   vision.py (多模态通用接口)
                   ▼
  SQLite: data/cases.db (业务)   data/sessions.db (对话记忆)   data/cases/<id>/ (文档库、报告、工作区)
```

`Services`（`services.py`）是依赖容器：settings、db、store、library、searcher、fetcher、events、sandbox、
`live`（实时事件中心）、可选的 `model_provider`（测试时注入假模型）和 `vision`。`reconfigure()` 用于网页修改设置后
重建与设置绑定的组件（数据库、事件总线和事件中心保持不变）。所有 agent 通过 `AgentContext`（`roles/context.py`）拿到它。

## 3. 工作流与状态机

状态定义见 `storage/store.py::CaseStatus`，流转逻辑见 `workflow/orchestrator.py`。

```
new → briefing → await_brief_confirmation ─confirm→ planning → await_plan_approval ─approve→ researching
                    └─revise→ briefing            └─revise→ planning
researching → verifying → synthesizing → illustrating → publishing → await_report_review
await_report_review ─accept→ done（重新发布一次，文档状态改为 Reviewed）
                    ─revise→ synthesizing：editor 先判断——局部修改直接改块 → publishing（沿用图表）；
                             影响全文的修改 → synthesizer 重写（带修订指令和上一版报告）→ illustrating
                    ─figures→ illustrating（只重做图表，带审阅意见）
                    ─research→ planner 扩展新任务 → researching（只核查新增 draft findings）
                    ─rebrief→ 清空 tasks/findings（保留文档库和证据）→ briefing
```

- `Orchestrator.start(request)`：Intake 分类 + 建案；越界请求抛 `OutOfScope`。
- `Orchestrator.advance(case_id, response=None)`：一直运行到需要人工输入、`stop_after` 暂停或完成。
  每个阶段结果都已落库，因此任意时刻中断后可 `resume`。
- `auto=True` 时自动通过所有检查点；`config.toml [workflow]` 中 `confirm_brief/approve_plan/review_report` 可单独关闭。
- `stop_after ∈ {brief, plan, research, verify, report}` 用于分阶段调试。
- `pause_check`：每个阶段开始前调用，返回 True 时在阶段边界暂停（网页的“暂停”按钮）。
- `requeue_tasks(case_id)`：把 failed / partial / skipped 的研究任务重新置为 pending，案件回到 researching
  （网页“Retry failed tasks”，`POST /control {"action":"retry_tasks"}`）。如有待处理检查点则一并关闭；已有报告时，
  后续生成的新版本会整合重跑任务的结果。存档来源和证据保留，重跑时可直接复用。

### 3.1 HITL 协议（CLI 与 Web 共用）

`advance()` 返回 `Outcome`；若 `outcome.interrupt` 非空，展示 `interrupt.payload` 并把用户决定作为 `response` 回传：

| interrupt.kind | payload | response |
|---|---|---|
| `confirm_brief` | `version`, `brief`(ResearchBrief JSON), `markdown` | `{"action":"confirm","notes":"…","brief":{…可选，人工修改后的完整 brief，存为新版本}}` 或 `{"action":"revise","feedback":"…"}`（选择歧义候选实体即为带说明的 revise） |
| `approve_plan` | `version`, `plan`(ResearchPlan JSON), `markdown` | `{"action":"approve","drop_tasks":["T3"],"tasks":[…可选，人工编辑/新增后的任务列表，存为新版本计划]}` 或 `{"action":"revise","feedback":"…"}` |
| `review_report` | `version`, `markdown`, `overall_risk`, `files`（md/html/pdf 路径）, `figures`（已选图表）, `layout_review`（版面检查结果） | `{"action":"accept"}` / `{"action":"revise","instructions":"…","annotation_ids":["N1"]}` / `{"action":"figures","feedback":"…","annotation_ids":[…]}` / `{"action":"research","questions":["…"]}` / `{"action":"rebrief","feedback":"…"}` |

`revise` / `figures` 会带上批注（见 10.4）：不传 `annotation_ids` 时取当前版本全部 open 批注（`question` 类除外；`figures` 只取图表批注）。
批注被整理成编号清单附在修订指令后面，并标记为 `submitted`（记录在哪个版本提交）。有批注时 instructions 可以为空。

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
| `editor.py` | revision_editor | 报告块清单（块 id + 当前文字）+ 批注 + 审阅意见 + 已核查 findings → `ReportEditPlan`（route = edit / rewrite，块级修改列表） | 无（单次调用） |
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
5. Synthesizer / editor 只能引用 supported/partial 的 finding；`clean_citations` 删除未知引用；`render.py` 生成证据索引和来源列表。

来源分级（`web/source_tier.py`）：official > major_media > reference > other，是透明的启发式规则，可按需扩充域名表。

### 4.2 Learn 阶段（`learning/`）

跨案件的上下文学习。三种机制共用 `learnings` 表（kind = preference / tactic / exemplar），不改动表结构：

| 模块 | 作用 | 是否用 LLM | 生效条件 |
|---|---|---|---|
| `signals.py` | 从 events / tasks / findings 收集信号：审阅人修订、删减任务、直接编辑（A）；critic 意见、unsupported 结论、被拒引文、轮数用尽（C） | 否 | — |
| `gate.py` | learning analyst 一次无工具调用，起草 ≤N 条经验（preference 来自审阅信号，tactic 来自过程信号）；确定性筛查：剔除 case_specific、含本案名称、含 PII、与已有经验重复的提案 | 是（每案 1 次，无信号时不调用） | 人工批准（`require_approval`） |
| `exemplars.py` + `seeds.py` | few-shot：Intake/Planner 的手写种子示例；人工批准的计划匿名化后存为 planner 示例，按画像（主体类型/行业/法域/用途/关注点）Jaccard 相似度取 top-k | 否 | 计划由人工批准（非 auto） |
| `reputation.py` | 每个域名：引用的证据进入 supported/partial 结论记为奖励，unsupported/contradicted 记为惩罚；score = (s+1)/(s+r+2)；反复抓取却没有证据的域名标为低产出 | 否 | 自动（只是提示） |
| `inject.py` | `run_agent` 开头一行 `with_learnings(ctx, agent)`：把该角色已批准的经验、示例、来源提示追加到 instructions；`uses` 计数并记录 `learning_applied` 事件 | 否 | `learning.enabled` |

- 触发：报告 accept 后 `Orchestrator._learn` 自动运行（失败只记 warning，不影响主流程）；也可 `diligence learn <case_id>` 或 `POST /api/cases/{id}/learn` 手动运行（例如只跑到计划阶段的演示）。
- 收件箱：顶栏学士帽按钮（`frontend/src/components/LearningDialog.tsx`，角标为待审数量）；CLI `diligence learnings [show|approve|reject|disable <id>] [--content 修改后的文本]`；API：`GET /api/learnings`、`POST /api/learnings/{id}`。
- 评测（`evaluate.py`，`diligence learn-eval`）：同一 Brief 上 planner 关闭/开启学习各跑一次，按审阅偏好打分（想要的维度覆盖数、应排除维度出现数）并记录 planner token；结果写入 `data/evals/`。默认用 3 个供应商筛查请求，`--case` 复用已有 Brief 以节省额度。
- 安全：经验只来自审阅人输入和系统自身判定，不从网页原文提炼（防止提示注入被“学”成长期规则）；示例与经验中的本案名称/标识/关联人替换为占位符或被拒绝。
- 测试：`tests/test_learning.py`（FakeModel 中的 `learner` 角色）。

## 5. 运行包装 `run_agent`

- Token 只记录、不设上限：`ToolEventHooks.on_llm_end` 在每次模型响应后把用量累加到 `cases.total_tokens`；
  `CaseStore.on_tokens` 回调由 `LiveHub.publish_tokens` 推送 AG-UI `STATE_DELTA`（JSON Patch `replace /total_tokens`），
  网页实时更新。视觉调用和案件助手也走 `add_tokens`，同样实时推送。每次运行结束后另写一行 `llm_runs` 明细
  （requests、tokens、耗时、成败），按 agent 汇总显示在概览页。
- 瞬时错误分两层处理：
  1. `llm.model_settings` 为所有角色设置 SDK 官方的 `ModelSettings.retry`（`ModelRetrySettings`：网络错误/超时、
     408/409/429/5xx、服务端 retry-after，指数退避，次数 `llm.retry_attempts`）。SDK 只在流还没有输出时重试，不会重放已输出的内容。
  2. 仍然失败且属于瞬时错误（`openai.APIConnectionError`/`RateLimitError`/`InternalServerError`、`httpx.TransportError`，
     例如流式响应中途断线）时，`_stream` 把部分结果挂在异常上，`_attempts` 用 `to_input_list()`（已完成的步骤和工具结果）
     在 agent 的新副本上续跑，剩余回合数相应扣减，最多 `llm.resume_attempts` 次；使用 session 的运行（QA）不续跑。
- Worker 的每一轮把最新草稿和 critic 评审记在进度对象里。之后的某次运行失败时（critic 或第二轮），只要已有草稿，
  就落库其中有证据的 finding，任务状态为 `partial`（错误写入 `tasks.error`），不再整任务丢弃。
- 达到 `max_turns` 时由 `error_handlers["max_turns"]` 兜底：以 `tool_choice="none"` 追加一轮，强制基于已有信息输出结构化结果。
- `ModelBehaviorError`（输出格式错误）自动重试一次。
- `ToolEventHooks` 把每次工具调用写成 `tool_call` 事件（持久化，CLI 实时显示，网页事件日志）。
- 主运行改为 `Runner.run_streamed`，流事件经官方 `ag_ui_openai_agents.AGUITranslator` 转成 AG-UI 事件（文本、推理、工具调用），
  打上 `subagent_run_id` 后推送到 `services.live`；每次 `run_agent` 前后发 `SUBAGENT_STARTED` / `SUBAGENT_FINISHED`（失败时 `SUBAGENT_ERROR`）。
  没有案件 id 时（如 intake）只消费流，不推送。补救轮、JSON 修复等内部追加调用仍用非流式 `Runner.run`。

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
| `annotations` | 审阅批注（N#）：按报告版本，`block`（data-block id）+ quote/prefix/suffix 锚点，状态 open/submitted/resolved/orphaned |
| `chat_threads` | 案件助手的对话历史（AG-UI 消息列表，取自 MESSAGES_SNAPSHOT） |
| `events` / `llm_runs` / `spans` | 可观测性：工作流事件、token 用量、SDK trace span |
| `learnings` | 学习门控预留（kind/scope/status：proposed/approved/rejected） |

对话记忆单独存于 `sessions.db`（SDK `SQLiteSession`），只通过 `case_id` 与业务库关联，实现两者解耦。

文档库全文按 `data/cases/<id>/library/S#.txt` 解析（不依赖记录中的绝对路径），因此容器内（/app/data）与宿主机（./data）创建的案件可以互相读取。

schema 版本 3（新增 `annotations`、`chat_threads`）；`CREATE TABLE IF NOT EXISTS` 保证旧库自动补表。

文件布局：`data/cases/<case_id>/library/S#.txt|json`、`reports/report_vN.md|html|pdf`、`figures/vN/G#.png`、`assets/A#.*`、`workspaces/<task>/`（沙箱工作区：unix_local 下实时写入，docker 下在任务结束后导出）；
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
   Markdown（含图）→ HTML（html_builder.py + templates/）→ WeasyPrint 转 PDF（pdf.py）→ 视觉版面检查（可选）
```

### 9.2 数据点与图表的可追溯性

- `record_datapoint`（researcher 工具）：数值必须出现在所引用证据 E# 的原文中（`roles/tools.py::value_in_quote`，
  支持千分位、括号负数和 million/bn 等量级词换算），否则拒绝。
- 图表只能由 D#/F# 生成；`make_chart` 的规格经过校验：指标图单位必须一致（禁止双 y 轴）、最多 3 个系列、柱图从 0 起；
  多系列柱图加 45°/135° 同色调斜纹，保证灰度打印可分辨。
- 配色来自经过 CVD 校验的调色板（`report/style.py`）：分类色固定顺序；风险等级使用保留的状态色，且总是与图标和文字标签一起出现。
- 每张图的图注下方附来源行，附录 C 列出图表使用的数据点和外部图片的许可证。

### 9.3 HTML 报告模板（`report/html_builder.py`、`report/templates/`）

报告只渲染一次：`build_html` 用 Jinja2 模板 `report.html.j2` 和样式表 `report.css` 生成 `reports/report_vN.html`，
同一页面既是网页审阅视图，也是 PDF 的源（WeasyPrint，CSS Paged Media）。之前的 DOCX/LibreOffice 链路已删除。

- 结构：封面（风险徽章、元数据、免责声明）→ 目录 → 执行摘要 → 主体概况表 → 关键风险表 → 各主题章节（插图）→ 时间线 → 信息缺口
  → 附录 A 证据索引 / B 来源 / C 数据与图片署名 / D 方法与负责任 AI 声明。
- 打印规则（`@media print`）：`@page` 页边距与页眉页脚（`string-set` 取主体名称和草稿/已审阅状态，`counter(page)`/`counter(pages)` 页码），
  封面不带页眉页脚，目录页码用 `target-counter()` 自动计算（不再需要“更新域”），表头跨页重复，图表不跨页拆分。
- 屏幕规则（`@media screen`）：纸张式居中排版，以及批注高亮等交互样式。
- 引用：`[F#]` 链接到附录 A 的锚点，`[S#]` 链接到来源表；图片带 `alt`；图标为内联 SVG（Lucide，WeasyPrint 直接渲染）。
- **块标识**：每个可批注元素带稳定的 `data-block`：`exec.pN`（执行摘要）、`sK.pN`（第 K 节第 N 段/列表项）、`risk.N`、`tl.N`、`gap.N`、
  `glance.N`、`fig.G#`、`cover.title`。`block_texts(html)` 把 HTML 解析为 块 id → 纯文本，用于批注校验、助手读取报告和版本对比。
- PDF 生成在线程中执行并加锁（`html_to_pdf`）；`pdf_available()` 检查 WeasyPrint 的系统库（Pango）。生成时开启 `pdf_tags`（带标签 PDF）。

图标：`report/icons.py` 内置 Lucide 1.84（ISC 许可，2151 个，压缩 JSON），支持按名称和标签搜索。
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
所有图片在上传前缩放（`max_image_px`）并重新编码；图片中的文字视为不可信数据。视觉调用计入 `llm_runs`（agent=`vision`）和案件 token 总量。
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
| Pango（WeasyPrint） | PDF | 不生成 PDF（HTML 照常生成） |
| Playwright Chromium | 证据截图 | 不截图 |

后端镜像已包含全部依赖；沙箱镜像包含 matplotlib、Graphviz 和字体，供 illustrator 在沙箱中自由制图（默认 2 GB 内存、2 CPU、512 进程）。

## 10. Web API 与前端（`api/`、`live.py`、`frontend/`）

启动：`uv run diligence serve`（默认 `127.0.0.1:8765`，单用户，无认证；`[api]` 可改）。前端开发用 `pnpm dev`（5173 端口，代理 `/api`）；
`pnpm build` 生成的 `frontend/dist` 由 FastAPI 直接提供（容器镜像已包含）。

### 10.1 后端结构

| 模块 | 作用 |
|---|---|
| `api/app.py` | `create_app(services)`：挂载路由、托管前端静态文件；lifespan 中创建 `RunManager` 并给事件中心设置状态快照函数 |
| `api/runs.py` | `RunManager`：每个案件一个 asyncio 任务驱动 `Orchestrator.advance`，与 HTTP 连接解耦；`start / pause / cancel`；运行结束发 `RunEnded` |
| `live.py` | `LiveHub`：事件总线的持久事件 → `CUSTOM case_event`；`stage` 事件 → `STEP_STARTED/FINISHED`；状态相关事件 → `STATE_SNAPSHOT`；agent 流事件直接转发 |
| `api/agui_workflow.py` | `POST /api/agui/workflow`：工作流的 AG-UI 端点（见 10.2） |
| `api/copilot.py` | `POST /api/agui/copilot`：案件助手（见 10.3） |
| `api/routes.py` | REST：案件增删改查与运行控制、事件、brief/plan/tasks、证据库各表与存档原文、发现的人工判定、报告版本/块文本/重新发布/版本对比、批注、对话历史、案件文件、系统检查 |
| `api/settings_api.py` | 运行时设置（见 10.5） |
| `api/state.py` | 案件状态快照（阶段进度、计数、任务、当前检查点）；检查点 → AG-UI `Interrupt`（带 `response_schema`） |

### 10.2 工作流的 AG-UI 映射

一次 AG-UI run = 一次“附着”到案件（`threadId` = case id）：

1. `RUN_STARTED` → `STATE_SNAPSHOT` → 回放 `forwardedProps.after_seq` 之后的持久事件（`CUSTOM case_event`，页面刷新后补齐）；
2. 请求带 `resume`（回答当前检查点，`interruptId` 必须是当前 open 的 interrupt）或 `forwardedProps.command = "start"` 时，启动后台运行；
3. 后台运行期间实时转发：阶段 `STEP_*`；每个 agent 运行一个 `SUBAGENT_*` 窗口，内含其文本/推理/工具调用事件；空闲时每 15 秒发一次心跳；
4. 后台运行结束时：先补发关闭事件，再 `STATE_SNAPSHOT` → `RUN_FINISHED`。`outcome` 为 `interrupt`（检查点，带 `reason = diligence:<kind>`、
   `response_schema`、`metadata.payload`）、`success`（暂停/完成）或 `cancelled`；失败时为 `RUN_ERROR`。

客户端可以在任意时刻连接（运行中途、刷新后），而 `@ag-ui/client` 会严格校验事件顺序（例如 CONTENT 之前必须有 START，
RUN_FINISHED 之前所有窗口必须关闭）。因此 `live.Subscription` 为每个连接单独记录状态：
连接时补发正在运行的 subagent 和阶段的开始事件；丢弃该连接没见过开始事件的窗口的后续事件；结束前为仍打开的窗口补发 END 事件。
`frontend/scripts/agui-check.mjs` 用官方客户端（开启校验）跑完三个检查点和一次助手审批，作为协议回归测试。

### 10.3 案件助手（官方集成）

使用 AG-UI 官方的 OpenAI Agents SDK 集成 `ag-ui-openai-agents`（`AGUITranslator`，AG-UI 仓库 `integrations/openai-agents/python`）：

- 只读工具：案件状态、发现检索与详情（含证据原文和来源）、存档全文检索、报告块大纲与全文、批注列表。
- 动作工具：`add_annotation`（直接执行）；`respond_to_checkpoint`、`control_run` 声明 `needs_approval=True`：SDK 在执行前暂停，
  集成把它转成 `reason = tool_approval` 的 AG-UI interrupt；用户在面板中批准后，`resume_tool_calls` 校验服务器签名（HMAC，单次有效）后执行。
  签名密钥优先取环境变量 `AG_UI_OPENAI_AGENTS_APPROVAL_SECRET`，否则自动生成并保存在 `data/.copilot_approval_secret`，重启后审批仍有效。
- 页面当前选中的内容（报告块、finding、来源、图表）作为 AG-UI `context` 发送，并附加到指令中。
- 对话历史取自 `MESSAGES_SNAPSHOT` 存入 `chat_threads`；token 记入 `llm_runs`（agent=`copilot`）和案件总量。模型可用 `[llm.role_models] copilot` 单独指定。
- 前端发送新消息时，如果还有未处理的审批，会自动以 `cancelled` 回复（AG-UI 规定每个 open interrupt 都必须有 resume 条目）。

### 10.4 批注与修订

- 前端在同源 iframe 中显示报告 HTML：选中文字（必须在同一个块内）或点击段落后添加批注，类型为
  factual_error / wording / missing / remove / figure / question / other；高亮使用 CSS Custom Highlight API，不修改报告 DOM。
- 服务端校验块 id 存在且引文确实出现在块文本中（忽略空白差异）。
- 修订（`revise`）先交给 editor（`roles/editor.py`，`workflow.light_revisions = true` 时）。它看到报告的全部块
  （块 id + 当前文字，风险和时间线带 evidence 列表）、批注、审阅意见和已核查 findings，自行判断走哪条路：
  - `edit`：局部修改（改写、纠错、删减、增补段落/列表项/风险/时间线/信息缺口、修正风险或时间线的 finding_ids、
    改图注或删图）。修改由 `report/blocks.py::apply_edits` 按块确定性地写回 `FinalReport` 的副本，
    未修改的块逐字不变；之后清理引用、保存新版本、把上一版选中的图表复制成新版本的记录（同一文件，图注按修改更新），
    直接进入 publishing，不再运行 synthesizer 和 illustrator。处理不了的批注（需要新研究、提问）列入 unresolved，记为 warning 事件。
  - `rewrite`：修改影响全文（总体风险评级或主要结论、章节增删重组、全文语气/篇幅/语言）时，交给 synthesizer 重写
    （批注按 `[N#] 类型 at 块 (节标题) on "引文": 意见` 的格式附在修订指令后），之后照常重做图表。
    editor 调用失败或没有任何修改能成功应用时也回退到重写。
- 块编号由 `report/blocks.py` 统一定义，HTML 渲染（`html_builder`）和 `apply_edits` 共用同一个 Markdown 分块函数，
  `risk.N` 按显示顺序（按严重程度稳定排序）对应。`research` 动作和任务重试带来新 findings，始终走 synthesizer 重写。
- 新版本生成后，旧版本中已提交的批注出现在“Check in this version”中，由审阅者确认后标记为 resolved。
- 版本对比 `GET /reports/diff?a=&b=`：按块比较，并给出词级差异；图表块按出现顺序对齐（每个版本的 G# 编号不同）。

### 10.5 运行时设置

- 优先级：初始化参数 > 环境变量 > `.env.local` > `data/settings.override.toml`（网页写入）> `config.toml` > 代码默认值。
- 只有白名单内的非敏感字段可以在网页上修改（`settings_api.FIELDS`）：模型与思考强度（含各角色）、视觉、检查点开关、轻量修订开关、各角色回合数、检索、报告、沙箱、助手回合数。
  API key 在网页上不可读也不可写，只显示“已配置/缺失”。
- 保存前先校验（构造 `Settings()`，失败时回滚文件）；保存后调用 `Services.reconfigure` 立即生效。有案件正在运行时拒绝修改（409）。

### 10.6 前端结构（`frontend/src/`）

| 文件 | 内容 |
|---|---|
| `lib/live.ts` | 工作流连接：`HttpAgent` 附着、reducer（把 AG-UI 事件整理成 subagent 卡片、事件列表、状态）、断线重连、空闲时轮询、`resumeCheckpoint` |
| `lib/store.ts` | zustand：当前案件、标签页、选中内容（focus，同时作为助手上下文）、实时状态 |
| `components/layout/*` | 顶栏（状态、实时 token 用量、暂停/取消/继续）、左栏（案件与报告下载）、主栏标签、右栏 |
| `components/interrupts/CheckpointCard.tsx` | 三种检查点表单（brief 可直接编辑；plan 可编辑/删减/新增任务；报告审阅的各个动作） |
| `components/CopilotPanel.tsx` | 助手对话、工具调用展开、审批卡片 |
| `views/*` | 概览、过程（agent 卡片 / 事件日志）、计划、证据库（+ 抽屉：证据链图、原文高亮、人工判定）、图表、报告审阅、版本对比 |

## 11. 配置

`config.toml`（默认值）→ `data/settings.override.toml`（网页修改的运行时设置）→ `.env.local`（密钥）→ 环境变量 `DILIGENCE_<SECTION>__<KEY>`（优先级最高）。
加载逻辑在 `config.py`：从 cwd 向上查找含 `config.toml` 的目录作为项目根，也可用 `DILIGENCE_ROOT` 指定。

常用参数：

- `[llm]`：`base_url`、`model`、`api`（`chat_completions` 兼容任意 OpenAI 兼容端点；`responses` 仅限官方）、`temperature`（推理模型请留空）、`max_retries`（HTTP 客户端重试）、`retry_attempts`（SDK 模型重试）、`resume_attempts`（断线续跑次数）、`[llm.role_models]`（含 `editor`）。
  - `structured_output`：`json_schema` 使用原生 `response_format=json_schema`；`json_object` / `prompt` 把 JSON Schema 写进提示词，由 `run_agent` 本地解析和校验，失败时把错误发回模型重写，最多 2 次（DeepSeek 等不支持 json_schema 的服务用这两种）。
  - `reasoning_effort` 与 `[llm.role_reasoning_effort]`：思考强度，取值 none/minimal/low/medium/high/xhigh/max，`""` 表示不发送该参数（使用服务端默认）。Chat Completions 下作为 `reasoning_effort` 发送，Responses 下作为 `reasoning.effort` 发送。角色级设置优先于全局设置。实现在 `llm.model_settings(settings, role)`。
  - `[llm.extra_body]`：厂商特有字段，原样合并进请求体，例如思考开关。
- `[workflow]`：检查点开关、各角色 `max_turns`、`max_tasks`、`max_parallel_workers`、`worker_max_rounds`、`light_revisions`、
  `search_budget`/`fetch_budget`（按角色设置单次运行的工具预算）、`dimensions`（规划维度）、`report_language`。
- `[llm.vision]`：见 9.4；`[report]`：输出格式（md/html/pdf）、纸张大小、是否运行 illustrator、图表/证据图/参考图/沙箱自由制图数量上限、许可证白名单、版面检查页数。
- `[api]`：Web 服务的 host/port、助手最大回合数、前端构建目录。
  开发调试可用 `diligence illustrate <case_id> [--feedback "..."]` 对最新报告版本重新配图并重新发布。
- `llm.api = "litellm"`：所有 agent 经 LiteLLM 调用供应商原生 API（`llm.model_provider_for` 返回 `LitellmKeyProvider`）。
- `[fetch]`/`[search]`/`[sandbox]`：见文件内注释。

Tracing：`llm.configure_llm` 用 `SqliteTraceProcessor` 替换 SDK 默认的 OpenAI 上传器，trace 只写本地 `spans` 表。

## 12. 测试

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
- `test_workflow.py`：自动全流程、HITL 全流程（选择歧义实体、删减任务、补充研究、局部修订走 editor 且沿用图表、
  全文修订走 synthesizer、接受）、`stop_after` 与 `resume`。
- `test_revision.py`：块解析往返一致、`apply_edits`（按显示顺序定位风险、插入/删除/替换、非法块、未修改字段保持不变）、
  断线后从已完成步骤续跑（并验证 token 按响应实时累加）、关闭续跑时直接失败、critic 失败时保留草稿（partial）与重试任务。
- `test_runner.py`：所有 `output_type` 和工具 schema 都兼容 strict JSON schema；验证 max_turns 兜底。
- `test_cli.py`：用模拟键盘输入驱动交互式 CLI。
- `test_units.py`：引文定位、存储、规划归一化、来源分级、HTTP 抓取（respx）与安全拦截。
- `test_report.py`：图表渲染与校验、数据点数值校验、图标、许可证策略（模拟 Commons API）、视觉三种模式（假视觉后端）、
  带图表的全流程 + HTML 结构（锚点、替代文本、data-block）、illustrator 失败回退、`figures` 审阅动作、PDF 导出（目录页码与页脚）。
- `test_api.py`：经 AG-UI 端点完成检查点流程（中途附着、resume、拒绝错误的 interrupt id）、REST 视图与文件访问限制、批注 → 修订 → 版本对比、
  发现的人工判定；助手的只读回答、需要审批的动作（批准前不执行，批准后执行）；运行控制、设置白名单与校验、删除案件。
- 假模型支持流式（`stream_from_response`），所以测试走的是与生产相同的 `run_streamed` + 翻译路径。

联网冒烟测试：`uv run diligence check`、`search`、`fetch`。真实 LLM 全流程：`run … --auto --stop-after brief` 逐段验证。

新增 agent 时，在 `FakeModel` 中加对应的 `_<role>` 脚本，并在 `_role` 的 marker 表里登记提示词片段。

## 13. 开发路线（剩余模块）

| 优先级 | 模块 | 要点 |
|---|---|---|
| P0 | 真实模型联调 | 填好 key/model 后逐段运行，按实际行为调提示词与预算 |
| P1 | 评测 | 黄金实体集（有已知风险事件的公司与"干净"的公司），指标包括实体识别、已知风险召回、引文精确率、unsupported 比例、token 用量与耗时 |
| P2 | 前端增强 | trace 浏览、暗色主题 |
| P2 | 护栏增强 / MCP | 注入检测、PII 脱敏；把结构化公开数据源（GLEIF、SEC EDGAR、Wikidata）封装成 MCP server |

## 14. 已知限制

- 来源分级是基于域名表的启发式规则；DDGS 结果受上游搜索引擎限流影响。
- 引文模糊匹配阈值为 0.85，对极短引文（<8 字符）一律拒绝，工具层要求 ≥20 字符。
- `unix_local` 没有 OS 级隔离；`docker` 沙箱依赖宿主机 docker.sock。
- researcher 的 token 消耗较高（实测单个任务约 80 万 token，主要是输入上下文）；可以调低 `researcher_max_turns`、`search_budget` / `fetch_budget`，或把 researcher 换成更便宜的模型。
- 报告与整个程序目前按英文设计。
- 宿主机运行时，结构图需要安装 Graphviz、PDF 需要 Pango（WeasyPrint）；容器内已包含。
- Web 服务为单用户、无认证，只应监听本机（compose 中端口只映射到 127.0.0.1）。
- 证据截图来自页面的实时版本，可能与存档时内容不同（找不到引文时会在图注中注明）。
- WeasyPrint 的带标签 PDF（无障碍）不保证完全符合 PDF/UA。
- 批注高亮依赖 CSS Custom Highlight API（Chrome 105+、Safari 17.2+、Firefox 140+）；旧浏览器只显示块级标记。
