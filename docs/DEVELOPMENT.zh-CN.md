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
| Action（工具调用） | DDGS 搜索、HTTPX+Trafilatura/pypdf/Playwright 抓取、FTS5 文档库检索、证据记录、沙箱 shell |
| Learn | （待开发）学习门控代理：从用户反馈/工作过程提炼 skill/preference，经人工审核后注入提示词 |
| 人机协作 | 状态机中的 interrupt 检查点：确认 Brief、审批计划、审阅报告（可修订/补充研究/退回 Brief） |
| 负责任 AI | 证据链与引文校验、事实/指控区分、来源分级、免责声明、网页内容视为不可信数据、沙箱隔离与环境变量清理、预算上限、完整日志 |
| Bonus | Agentic RAG（案件文档库）、可观测性（events/llm_runs/spans）、离线可复现测试；后续：评测集、MCP、高级护栏 |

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
  web/ (search, fetch)   storage/ (CaseStore, DocumentLibrary)   sandbox.py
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
researching → verifying → synthesizing → await_report_review
await_report_review ─accept→ done
                    ─revise→ synthesizing（带修订指令和上一版报告）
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
| `review_report` | `version`, `markdown`, `overall_risk` | `{"action":"accept"}` / `{"action":"revise","instructions":"…"}` / `{"action":"research","questions":["…"]}` / `{"action":"rebrief","feedback":"…"}` |

interrupt 存于 `interrupts` 表（open/resolved，含 response），可审计。

## 4. 各 Agent 说明（`roles/`）

| 模块 | Agent | 输入 → 输出 | 工具 |
|---|---|---|---|
| `intake.py` | intake_router | 用户消息 → `IntakeDecision` | 无 |
| `brief.py` | brief_analyst | 请求+intake(+反馈+上一版) → `ResearchBrief` | search/fetch/read/find/search_library |
| `planner.py` | research_planner | Brief(+备注/追加问题/已有任务) → `ResearchPlan` | 无；`_normalise_plan` 统一编号、去重、按优先级截断 |
| `worker.py` | researcher + critic | Brief 摘要 + 任务 → `SubReportDraft` → `CriticReview`，最多 `worker_max_rounds` 轮 | researcher：全部研究工具（启用沙箱时为 `SandboxAgent`，多一个 `exec_command`） |
| `verifier.py` | fact_checker | 关键 findings + 证据引文 → `VerificationBatch` | 研究工具（用于补充佐证） |
| `synthesizer.py` | report_editor | 已核查 findings + 任务摘要(+修订指令) → `FinalReport` | 无 |
| `qa.py` | case_qa | 追问 → 文本答案；`SQLiteSession` 记忆存于 sessions.db | library 优先，必要时联网 |

提示词集中在 `roles/prompts.py`：`PRINCIPLES`（所有角色共享）+ 角色流程；`build_instructions()` 负责拼接日期等动态上下文。
**改提示词时同步检查 `tests/fakes.py` 中按提示词片段识别角色的 marker。**

### 4.1 证据链（防幻觉核心）

```
Source(S#, 存档全文+元数据+来源分级) ─► Evidence(E#, 原文引文, 字符位置) ─► Finding(F#, 陈述, kind, 置信度, 状态) ─► Report [F#]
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
| `interrupts` | 人工检查点 |
| `events` / `llm_runs` / `spans` | 可观测性：工作流事件、token 用量、SDK trace span |
| `learnings` | 学习门控预留（kind/scope/status：proposed/approved/rejected） |

对话记忆单独存于 `sessions.db`（SDK `SQLiteSession`），只通过 `case_id` 与业务库关联，实现两者解耦。

文件布局：`data/cases/<case_id>/library/S#.txt|json`、`reports/report_vN.md`、`workspaces/<task>/`（unix_local 沙箱）；
`data/cache/fetch/` 是抓取缓存（TTL 见配置）。

## 7. Web 工具层（`web/`）

- `search.py`：DDGS `text`/`news`，放到线程中执行；全局限速（`min_interval_s`）+ 退避重试；结果标准化去重。
- `fetch.py`：安全检查（只允许 http/https；拒绝 localhost、私网 IP、`blocked_domains`）→ 磁盘缓存 → HTTPX 流式下载（有大小上限）
  → 按类型提取（HTML 用 Trafilatura，PDF 用 pypdf，纯文本直接使用）→ 文本过短或 HTTP 出错时回退 Playwright 渲染
  → 截断到 `max_chars`。最终状态码 ≥400 视为失败。
  `domain_user_agents` 用于按域名覆盖 UA（SEC 要求 UA 中包含联系方式）。
- Playwright 只在需要时启动，整个进程共享一个浏览器实例；启动失败后本次进程内不再尝试。

## 8. 执行沙箱（`sandbox.py`）

`[sandbox] backend`：

- `none`（默认）：不启用。
- `unix_local`：SDK `UnixLocalSandboxClient(inherit_host_environment=False)`，工作区为 `data/cases/<id>/workspaces/<task>/`，
  其中 `library/` 是文档库快照，`work/` 供 agent 写文件。**没有 OS 级隔离，仅用于开发。**
  已验证：shell 中看不到宿主机的 API key。
- `docker`：SDK `DockerSandboxClient`，每次运行创建独立容器，默认 `network_mode=none`。
  需要宿主机提供 Docker（WSL 下需开启 Docker Desktop 的 WSL integration）。**此模式尚未在本机验证。**
  后端将来跑在 compose 中时，需要挂载 `/var/run/docker.sock`，并注意文档库路径要与宿主机一致。
- 只启用 `Shell` capability（`exec_command`），因为 `apply_patch` 依赖 Responses API。
- SDK 只允许物化 cwd 下或已授权的宿主目录，因此代码为文档库添加了只读的 `SandboxPathGrant`。

## 9. 配置

`config.toml`（默认值）→ `.env.local`（密钥）→ 环境变量 `DILIGENCE_<SECTION>__<KEY>`（优先级最高）。
加载逻辑在 `config.py`：从 cwd 向上查找含 `config.toml` 的目录作为项目根，也可用 `DILIGENCE_ROOT` 指定。

常用参数：

- `[llm]`：`base_url`、`model`、`api`（`chat_completions` 兼容任意 OpenAI 兼容端点；`responses` 仅限官方）、`temperature`（推理模型请留空）、`[llm.role_models]`。
  - `structured_output`：`json_schema` 使用原生 `response_format=json_schema`；`json_object` / `prompt` 把 JSON Schema 写进提示词，由 `run_agent` 本地解析和校验，失败时把错误发回模型重写，最多 2 次（DeepSeek 等不支持 json_schema 的服务用这两种）。
  - `reasoning_effort` 与 `[llm.role_reasoning_effort]`：思考强度，取值 none/minimal/low/medium/high/xhigh/max，`""` 表示不发送该参数（使用服务端默认）。Chat Completions 下作为 `reasoning_effort` 发送，Responses 下作为 `reasoning.effort` 发送。角色级设置优先于全局设置。实现在 `llm.model_settings(settings, role)`。
  - `[llm.extra_body]`：厂商特有字段，原样合并进请求体，例如思考开关。
- `[workflow]`：检查点开关、各角色 `max_turns`、`max_tasks`、`max_parallel_workers`、`worker_max_rounds`、`max_case_tokens`、
  `search_budget`/`fetch_budget`（按角色设置单次运行的工具预算）、`dimensions`（规划维度）、`report_language`。
- `[fetch]`/`[search]`/`[sandbox]`：见文件内注释。

Tracing：`llm.configure_llm` 用 `SqliteTraceProcessor` 替换 SDK 默认的 OpenAI 上传器，trace 只写本地 `spans` 表。

## 10. 测试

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

联网冒烟测试：`uv run diligence check`、`search`、`fetch`。真实 LLM 全流程：`run … --auto --stop-after brief` 逐段验证。

新增 agent 时，在 `FakeModel` 中加对应的 `_<role>` 脚本，并在 `_role` 的 marker 表里登记提示词片段。

## 11. 开发路线（剩余模块）

| 优先级 | 模块 | 要点 |
|---|---|---|
| P0 | 真实模型联调 | 填好 key/model 后逐段运行，按实际行为调提示词与预算 |
| P1 | 学习门控（Learning Gate） | 监听 `events`/`interrupts`（用户修订、拒绝、反复纠正、成功检索路径）→ 先用规则触发，再由 LLM 起草 `learnings` 提案 → 用户同意/拒绝/修改 → 按 scope 注入 `build_instructions(extra=…)` |
| P1 | 评测 | 黄金实体集（有已知风险事件的公司与"干净"的公司），指标包括实体识别、已知风险召回、引文精确率、unsupported 比例、token 用量与耗时 |
| P1 | FastAPI + SSE | 直接包装 `Orchestrator.start/advance`；`EventBus.subscribe` 推流；interrupt 协议见 3.1 |
| P2 | React 前端（pnpm） | 案件列表、Brief 确认、计划审批、实时进度、报告审阅（引文悬浮显示证据）、学习收件箱、trace |
| P2 | Docker Compose | backend（含 Playwright 浏览器）、frontend、沙箱镜像；挂载 docker.sock 供 `DockerSandboxClient` 使用 |
| P2 | 护栏增强 / MCP | 注入检测、PII 脱敏；把结构化公开数据源（GLEIF、SEC EDGAR、Wikidata）封装成 MCP server |

## 12. 已知限制

- 来源分级是基于域名表的启发式规则；DDGS 结果受上游搜索引擎限流影响。
- 引文模糊匹配阈值为 0.85，对极短引文（<8 字符）一律拒绝，工具层要求 ≥20 字符。
- `docker` 沙箱尚未实测；`unix_local` 没有 OS 级隔离。
- 报告语言由 `workflow.report_language` 控制，提示词本身是英文。
