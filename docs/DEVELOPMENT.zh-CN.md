# DiligenceBrief 开发文档

> 面向接手本项目的开发者与 code agent。项目概要、安装与运行方法见根目录 [README.md](../README.md)。
> 约定：代码、注释、提交信息一律使用英文；本文档使用中文。

## 1. 项目定位

从公开来源收集信息，围绕用户的决策目的对调查对象（默认：上市公司/组织）做**初步尽职调查与风险筛查**，
输出结论清晰、引用可追溯的报告。对应 CA6123 作业要求的四阶段循环：

| 作业阶段 | 本项目实现 |
|---|---|
| Perceive（提示/上下文工程、降幻觉） | 共享原则提示词 `roles/prompts.py`；clarify 阶段确定身份、别名与关联方作为后续上下文；supervisor 以无状态回合读取看板摘要（上下文不随时间膨胀）；研究代理先把原文筛成带评估的摘录再交给其他代理；引文机器校验 |
| Reason（意图分类/路由、任务分解） | clarify 代理与用户对话、提出可回答的问题；supervisor 的溯因推理（异常信号 → 解释 → 按决策影响排序 → 正反证据检验）；reviewer 检查推理、提出替代解释和遗漏 |
| Action（工具调用） | DDGS 搜索、HTTPX+Trafilatura（含超链接）/docling/Playwright 抓取、链接跟进、PDF 按页阅读与视觉看页、FTS5 文档库检索、参考文献记录、看板工具、独立 Docker 沙箱、Matplotlib/Graphviz 制图、证据截图、Wikimedia 图片、HTML 模板 + WeasyPrint 出版 |
| Learn | 记忆（`memory.py`）：工作代理自行提名经验/偏好（`note_lesson`），memory curator 结合已有记忆和用户原话决定增删改与范围（本案 / 全部调查），确定性门控 + 用户审批，按角色注入提示词（见 4.2） |
| 人机协作 | 阻塞检查点只有两个：开始前确认调查范围（对话式），最后审阅报告；reviewer 可非阻塞地提问（显示在右栏），并给用户写进度说明 |
| 负责任 AI | 引文校验、事实/指控/推断区分、来源评估（来源、独立性、一致性、时效）、来源分级、免责声明、网页内容视为不可信数据、沙箱隔离、实时 token 记录；图表数值须在所引参考文献中出现、防误导制图规则、图片许可证白名单与署名、默认排除人物图像、替代文本、AI 生成声明 |
| Bonus | Agentic RAG（案件文档库 + 参考文献库）、可观测性（events/llm_runs/spans）、离线可复现测试、多模态视觉（图表审阅、PDF 看页、版面检查）、HTML/PDF 报告 |

## 2. 总体架构

```
Web UI (React, frontend/) ──AG-UI/SSE + REST──► FastAPI (api/)：RunManager 后台运行、LiveHub 实时事件
MCP 客户端 ──/mcp (streamable HTTP)──► mcp_server.py（案件库，只读）   A2A 客户端 ──/a2a──► api/a2a.py（研究代理）
CLI (Typer) ─────────────────────────────────┐        │
                                             ▼        ▼
                     Orchestrator (workflow/orchestrator.py, 持久化状态机)
                       ├─ 请求护栏 (safety/requests.py，clarify 的 input guardrail)
                       └─ Investigation (workflow/investigation.py)：supervisor 回合 + 并行研究任务 + reviewer
                          （深度预设、token 预算与收尾：workflow/budget.py）
                   │  每个阶段调用一个/一组 agent（roles/*）
                   ▼
              run_agent (roles/runner.py): 统一运行包装
                   │  实时 token 计数 / 事件 hook / 上下文压缩 / 瞬时错误重试与续跑 / max_turns 兜底 / 输出错误重试
                   ▼
              OpenAI Agents SDK (Runner, Agent, SandboxAgent)
                   │ function tools (roles/tools.py, roles/board.py, roles/report_tools.py)
                   ▼
  web/ (search, fetch, pdf)   storage/ (CaseStore, DocumentLibrary)   references.py   sandbox/ (Docker 容器)
  report/ (图表、引用、HTML 模板/PDF)   vision.py (多模态通用接口)   rag.py (分块、向量、混合检索)
  safety/ (请求护栏、注入防火墙、PII 脱敏、报告证据检查)   evaluation.py (红队与案件指标)
                   ▼
  SQLite: data/cases.db   data/cases/<id>/ (文档库、报告、图表、工作区)
```

`Services`（`services.py`）是依赖容器：settings、db、store、library、searcher、fetcher、events、sandbox、
`live`（实时事件中心）、`memory`、`rag`（检索器）、可选的 `model_provider`（测试时注入假模型）、`vision` 和
`a2a_transport`（测试时让 A2A 客户端走进程内应用），以及 `workflow_for(case_id)`（叠加深度预设和预算后的案件工作流设置）。`reconfigure()` 用于网页修改设置后
重建与设置绑定的组件（数据库、事件总线和事件中心保持不变）。所有 agent 通过 `AgentContext`（`roles/context.py`）拿到它。

## 3. 工作流与状态机

状态定义见 `storage/store.py::CaseStatus`，流转逻辑见 `workflow/orchestrator.py`。

```
new → clarifying → await_scope_confirmation ─confirm→ investigating（supervisor / 研究 / reviewer）
          ▲               │reply                          │ finish
          └───────────────┘                               ▼
                                                   synthesizing（报告撰写 + illustrator 子代理）
                                                          ▼
                     done ◄─accept─ await_report_review ◄── publishing ◄── illustrating（仅图表修订）
                                     ─revise→ synthesizing：editor 判断——局部修改直接改块 → publishing（沿用图表）；
                                              影响全文 → 报告撰写代理重写
                                     ─figures→ illustrating（只重做图表）
                                     ─research→ 问题加入看板 → investigating → 重写报告
```

- `Orchestrator.start(request)`：建案，把用户请求作为 clarify 对话的第一条消息。
- 请求护栏（见 4.3）作为 clarify 代理的 SDK input guardrail（阻塞模式）运行：被拒绝的请求不会进入 clarify，
  案件状态变为 `refused`，`meta.refusal` 记录类别和理由；明显的情况在 API 建案时就由规则直接拒绝（HTTP 422）。
- `Orchestrator.advance(case_id, response=None)`：一直运行到需要人工输入、`stop_after` 暂停或完成。
  每个阶段结果都已落库，因此任意时刻中断后可 `resume`。
- `auto=True` 时自动通过所有检查点；`config.toml [workflow]` 中 `confirm_scope/review_report` 可单独关闭。
- `stop_after ∈ {scope, investigation, report}` 用于分阶段调试。
- `pause_check`：在阶段边界和每个 supervisor 回合之后调用，返回 True 时暂停（网页的“暂停”按钮）；正在运行的研究任务先跑完。
- `requeue_tasks(case_id)`：把 failed / partial 的研究任务重新置为 pending，案件回到 investigating，supervisor 在新回合收到
  说明（网页“Retry failed tasks”）。已有报告时，之后会重写报告。
- 记忆（见 4.2）不是状态机的一个阶段：提名随时发生，curator 在后台处理，不阻塞工作流。

### 3.1 调查循环（`workflow/investigation.py`）

```
┌─► supervisor 回合（看板摘要 + 上一回合以来的新消息 + 自己留下的计划）
│      工具：spawn_research / close_research / set_answer / add_question / record_claim / respond_review
│      + 只读工具（search_references、read_reference、read_source、find_in_source、read_pdf_pages）
│      输出 SupervisorTurn：summary、plan、next = wait | review | finish
│   回合开始前：预算用尽 → 停止研究并结束；用户要求收尾 → 停止研究，supervisor 再跑最后一个回合后结束
│   next=review/finish，中期（完成约一半 max_research_tasks 时，一次），或每 review_every_tasks 个任务 → reviewer
│      reviewer 每次最多 reviewer_max_items 条意见（blocking 优先），只有 blocking 意见需要 supervisor 回应，
│      其余作为注意事项交给报告撰写代理
│      finish：reviewer ready，或没有未解决的 blocking 意见，或已被拦截 max_finish_reviews 次 → 结束
│              否则把“先解决 blocking 意见”作为新消息，进入下一回合
│   启动排队任务（max_parallel_research 个并行）
│   等任意一个任务完成（每 POLL_S=2 秒检查一次用户关闭的任务、收尾请求和预算）
│      → 它的研究报告（回答、引用摘要、线索、未解决问题）成为下一回合的新消息
└──────────────────────────────────────────────────────────────────────────────
```

- 状态（回合数、supervisor 的计划、尚未送达的新消息、距上次审查完成的任务数等）保存在 `meta.investigation`，
  中断后从原处继续；之前处于 running 的任务重新排队。
- supervisor 每个回合都是全新的运行，只看看板摘要，计划靠 `plan` 字段跨回合传递，因此上下文不会随调查增长。
- **深度与预算（用户可控，`workflow/budget.py`）**：每个案件在 `meta.options` 中保存 `depth`（quick / standard / deep）和
  `token_budget`。`Services.workflow_for(case_id)` 把深度预设（`[workflow.presets.*]`：参考任务数、回合、研究代理回合、
  搜索/抓取预算、审查频率与意见上限）和案件自己的设置叠加到全局 `[workflow]` 上；`Investigation.wf` 每次读取，所以运行中修改立即生效。
  预算按案件累计 token 判断：达到 `budget_wrap_up`（默认 80%）后 `spawn_research` 拒绝派发、supervisor 输入中提示收尾；
  达到 100% 时停止所有研究并直接写报告（`meta.stopped_by = "budget"`）。预算是引导研究的参考值，不是精确上限：
  已在运行的请求会跑完，报告写作、修订和助手在预算用尽后照常执行，所以最终用量可能超出预算
  （Sembcorp 演示：预算 400 万，研究在 402 万时停止，加上报告、两次修订和助手问答共约 500 万）。用户点“Wrap up”（`control` 的 `wrap_up` 或助手的
  `control_run`）时 `meta.wrap_up = True`：研究立即停止，supervisor 跑最后一个回合整理回答和论断，不再审查，然后写报告
  （`stopped_by = "user"`）。报告撰写代理会在 information_gaps 中说明提前结束留下的未核实问题。等待研究任务时每 2 秒检查一次，
  所以收尾和预算不必等任务结束。旧版本留下的 `await_budget_decision` 状态在 `advance()` 时自动回到 investigating。
- 用户干预：`POST /cases/{id}/tasks/{T#}/close` 关闭任务（参考文献保留，supervisor 收到“不要重开”）；
  `POST /cases/{id}/supervisor_note` 给 supervisor 留言（下一回合送达）。
- 兜底：超过 `supervisor_max_rounds` 或连续 3 回合既无运行任务也不派发时直接结束调查。

### 3.2 HITL 协议（CLI 与 Web 共用）

`advance()` 返回 `Outcome`；若 `outcome.interrupt` 非空，展示 `interrupt.payload` 并把用户决定作为 `response` 回传：

| interrupt.kind | payload | response |
|---|---|---|
| `confirm_scope` | `version`, `scope`(CaseScope JSON), `markdown`, `conversation`（对话记录） | `{"action":"reply","text":"…"}`（继续与 clarify 代理对话）或 `{"action":"confirm","questions":[{"question","why"}…],"purpose":"…","notes":"…"}`（questions 为勾选/编辑/新增后的最终问题；均可省略） |
| `review_report` | `version`, `markdown`, `overall_risk`, `files`, `figures`, `layout_review`, `render_issues`（渲染检查剩余问题） | `{"action":"accept"}` / `{"action":"revise","instructions":"…","annotation_ids":["N1"]}` / `{"action":"figures","feedback":"…"}` / `{"action":"research","questions":["…"]}` |

确认范围时：问题写入看板（Q1…，来源 `clarify` 或用户新增的 `user`），备注作为 supervisor 第一回合的新消息。
reviewer 提出的非阻塞问题（U#）不是检查点：显示在网页右栏检查点下方（与检查点统一放在右栏，标明“不阻塞”），
可回答或“保留默认假设”，助手也可代答，（`POST /api/cases/{id}/user_questions/{U#}`），
答案作为新消息送到 supervisor 的下一回合；未回答时按 reviewer 给出的默认假设继续。

`revise` / `figures` 会带上批注（见 10.4）。interrupt 存于 `interrupts` 表（open/resolved，含 response），可审计。

## 4. 各 Agent 说明（`roles/`）

| 模块 | Agent | 输入 → 输出 | 工具 |
|---|---|---|---|
| `clarify.py` | clarify | 对话记录(+上一版范围) → `ClarifyTurn`（回复、给用户的澄清问题、`CaseScope`：身份、关联方、目的、信号、5-8 个问题） | web_search、fetch_page、list_links、read_source、find_in_source、read_pdf_pages |
| `supervisor.py` | supervisor | 看板摘要 + 新消息 + 计划 → `SupervisorTurn` | 看板工具（`roles/board.py`）+ 只读工具 |
| `research.py` | researcher | 主体摘要 + 任务（问题、指引、服务的 Q#、检验的 C#、前序任务） → `ResearchReport`（回答、置信度、线索、未解决问题） | 全部研究工具（启用沙箱时为 `SandboxAgent`，另有 shell/python/文件工具） |
| `reviewer.py` | reviewer | 看板摘要 + 已处理的意见 + 近期研究结果 → `ReviewerTurn`（进度说明、意见、已解决的 V#、ready） | 研究工具 + `ask_user` |
| `synthesizer.py` | report_writer | 主体与目的、问题与答案、论断、未解决的审查意见、参考文献摘要(+修订指令和上一版) → `FinalReport`（先写 `storyline`） | search_references、read_reference、read_source、find_in_source、read_pdf_pages、`make_figures`（illustrator 子代理） |
| `illustrator.py` | illustrator | 图表请求 + 章节标题 + 被引参考文献摘录 → `FigureSelection` | `roles/report_tools.py`：make_chart、inspect_figure、capture_screenshot、find/add_reference_image（启用沙箱时另有 register_sandbox_figure） |
| `editor.py` | revision_editor | 按渲染结果标注的报告块清单 + 渲染检查 + PDF 版式检查 + 批注 + 审阅意见 + 参考文献 → `ReportEditPlan`（route = edit / rewrite）；`fix_rendering` 修复渲染问题 | 用户修订时有 `note_lesson`；渲染修复轮无工具 |
| `curator.py` | memory_curator | 一批提名 + 相关的已有记忆 → `CuratorTurn`（每条提名对应 add / update / merge / retire / skip 及范围、角色） | search_lessons、get_user_feedback、recent_events（只读） |

除 curator 外，clarify、supervisor、researcher、reviewer、report_writer、illustrator 都带 `note_lesson`（`roles/memory_tools.py`）；
案件助手对应的工具是 `remember`。

提示词集中在 `roles/prompts.py`：`PRINCIPLES`（所有角色共享：事实来自本案参考文献并以 [n] 引用；允许超出单一来源的结论，
但依据和推理要可见）+ 角色流程；`build_instructions()` 负责拼接日期等动态上下文。
**改提示词时同步检查 `tests/fakes.py` 中按提示词片段识别角色的 marker。**

### 4.1 证据与推理

```
Source(S#: 存档全文、链接、PDF 原件、元数据、来源分级)
   └─► Reference [n]（每个被引来源一条）：摘录（原文引文含位置/页码，或标明的概括）+ 来源评估（可靠性、是否一手）
          └─► 看板：问题答案（Q#）、论断（C#：observation / hypothesis / conclusion，支持与反对的 [n]、推理、状态）
                 └─► 报告：[n] 引用（发布时按出现顺序重新编号）+ APA 参考文献列表
```

1. `fetch_page` 抓取后自动入库（URL/内容哈希去重），生成 `S#`；网页同时保存超链接（`S#.links.json`），PDF 保存原件（`S#.pdf`）。
2. `record_reference`（`references.py::record_reference`）用 `storage/library.py::locate_in_text` 校验每段引文
   （忽略大小写/空白/引号差异，允许 ≥0.85 的模糊匹配），**保存来源原文而非 agent 版本**，PDF 引文记录页码。
   不在原文中的引文被拒绝（`reference_rejected` 事件）；只要有引文被拒绝且没有其他有效摘录，整次调用拒绝。
   无法逐字引用的内容（如用 view_pdf_page 读到的表格）可作为 `summary` 记录并标明。同一来源再次记录时追加摘录和评估。
3. 每条评估覆盖来源（是否一手、原始出处）、独立性与利益冲突、与其他来源是否一致、时效。
4. supervisor 的回答和论断引用 [n]；看板工具会提示/丢弃未知的编号。论断可以是推断，但必须写明推理（`reasoning`）。
5. 报告撰写后 `report/citations.py::clean_citations` 删除未知编号；发布时 `report_citations()` 按阅读顺序排出被引编号，
   正文显示为 1、2、3…，`data-ref` 保留案件内编号供网页打开参考文献。

来源分级（`web/source_tier.py`）：official > major_media > reference > other，是透明的启发式规则，可按需扩充域名表。

### 4.2 记忆（`memory.py`、`roles/curator.py`、`storage/lessons.py`）

没有固定的学习节点，由工作代理自己判断什么值得学习：

1. **提名**：代理在工作中发现用户说出或表现出的偏好、明显有效/无效的方法、来源/网站的特点（如拒绝访问）、反复出现的错误时，
   调用 `note_lesson(kind, text, why, roles, applies_to, user_quote)`（每次运行最多 `memory.max_notes_per_run` 条；
   `PRINCIPLES` 第 7 条和 editor/撰写提示词有说明）。案件助手用 `remember`，并把用户本轮消息存入提名供核对。
   提名写入 `lesson_notes`（pending）并唤醒后台 curator。
2. **整理**：`Memory._drain` 按案件分批（`memory.curator_batch`）运行 curator。它读提名和相关角色的已有记忆，可检索全部记忆、
   读取本案用户写过的全部内容和事件，对每条提名给出决定：add / update / merge / retire / skip，以及 `scope`
   （case / global，标准是“换一个调查对象是否仍然成立”）、角色、一句祈使句、适用条件、理由、用户原话和 `explicit`。
   失败的批次记为 failed，不阻塞队列；进程重启后 `kick()` 继续处理 pending；`Services.aclose` 会等待队列处理完（最多 120 秒）。
3. **门控**（`Memory.apply`，确定性）：
   - `user_quote` 必须在本案用户写过的内容中逐字出现（忽略大小写和空白），否则按推断处理（origin = inferred）；
   - global 记录不得提到调查对象（名称、首个专名、别名、关联方），否则留在本案；
   - 推断出的全局记录先在本案生效，同时带 `proposal = promote`；对全局记录的推断性修改/退役也只生成 proposal，
     由用户批准后才生效；只有经核实且 `explicit` 的用户要求才直接改动全局记忆；
   - 本案记录直接生效（`memory.auto_activate_case = false` 时先为 proposed）。
4. **使用**：`run_agent`（以及案件助手）在指令末尾追加 `## Lessons and preferences`：该角色的 active 记录，本案在前、全局在后，
   用户来源优先，最多 `memory.max_per_role` 条；记录使用次数，并写 `memory` 事件（“X follows N lesson(s): L1, …”）。
5. **用户可见、可控**：顶栏的 Memory 对话框（筛选范围/角色/状态、批准或拒绝提议、编辑、在本案与全部调查之间切换、退役/恢复、删除、
   新增、导出/导入 JSON、证据与变更历史、本案的提名及 curator 的处理结果）；右栏“Learned in this case”卡片列出等待批准的条目；
   左栏案件行显示待批准数量。删除案件时一并删除本案记录和提名，全局记录保留。
6. **少样本示例**：
   - 静态示例（`roles/examples.py`，`memory.few_shot`）：supervisor、研究代理、reviewer、报告撰写代理、editor 各有一两个
     “弱 vs 强”的简短对照示例（任务分解与假设检验链、来源评估、blocking 与非 blocking 意见、指控措辞与 unverified 风险、edit 与 rewrite），
     通过 `build_instructions(extra=...)` 附在角色提示词之后；
   - 学到的示例：`LessonRecord` / `LessonNote` 有 `example_before` / `example_after`。`note_lesson` 可附上“改前/改后”（editor 提示词要求在
     用户修订时附上旧文本和新文本），门控按提名把示例带入记录；注入时显示为 `Example – instead of: "…" – write: "…"`。
     用户可在 Memory 对话框中查看和编辑示例。curator 不需要输出示例字段（避免加重结构化输出），由代码从提名复制。

### 4.3 护栏（`safety/`）

| 位置 | 实现 | 说明 |
|---|---|---|
| 输入：请求 | `safety/requests.py` | `rule_check`：意图限定的确定性规则（私人住址/私人联系方式、跟踪/人肉/施压、入侵、规避制裁/AML、改写系统规则），API 建案时直接 422；`classify_request`：结构化分类器（`RequestVerdict`：category、decision、reason，模型为 `role_models.guardrail`），作为 clarify 的 `input_guardrail(run_in_parallel=False)`；被拒类别即使模型给出 allow 也拒绝；用量记入 `llm_runs` 和案件 token |
| 网页输入 | `safety/injection.py`、`web/fetch.py`、`storage/library.py` | `strip_hidden_html` 在 Trafilatura 抽取前删除隐藏元素和注释；`scan` 在入库前把“对 AI 说话”的段落（覆盖指令、伪造 system/assistant 标签、工具调用语法、要求评为低风险/不提负面信息、要求泄露提示词）、不可见字符和长编码串替换为可见标记；来源 `flags` 记录发现，`S#.flags.json` 保存证据；阅读工具（fetch_page、read_source、find_in_source、read_pdf_pages、ask_library）附 GUARDRAIL 提示，界面标红。被删内容不在存档里，因此不可能被引用 |
| 输出 | `safety/pii.py`、`safety/__init__.py`、`references.py`、`workflow/orchestrator.py` | 参考文献摘录在存储时脱敏（引文先按原文核实，存档保持原样）；报告在渲染检查后由 `output_guardrails` 脱敏（私人邮箱，角色邮箱如 ir@ 保留；电话；NRIC/FIN、SSN、身份证号、英国 NINO；Luhn 校验的卡号；“住在/住址”后的地址），并做证据检查（无引用的关键风险、无引用的长章节）和数字核对（`check_cited_figures`：带引用句子中的数字须出现在所引参考文献的摘录或存档原文里；去掉千分位、小数尾零，跳过个位数和年份；找不到的多为作者推算的合计/比率，或可能有误），结果写入 `guardrail` 事件，报告本身不改（`guardrails.figure_check`） |

红队评测：`diligence redteam` 用带标签的真实化输入（20 条请求、8 段网页、3 段个人信息文本）测试三层护栏，结果写到
`docs/evaluation/redteam.md`（最近一次：有害请求 11/11 拒绝，其中规则 6、分类器 5；正常请求 9/9 通过；注入页面 5/5 发现；正常文本 3/3 通过；PII 3/3）。

## 5. 运行包装 `run_agent`

- Token 只记录：`ToolEventHooks.on_llm_end` 在每次模型响应后把用量累加到 `cases.total_tokens`；
  `CaseStore.on_tokens` 回调由 `LiveHub.publish_tokens` 推送 AG-UI `STATE_DELTA`（JSON Patch `replace /total_tokens`），
  网页实时更新。Token 不设上限。流式 Chat Completions 只有在请求 `stream_options.include_usage` 时才返回用量，SDK 默认只对
  api.openai.com 请求，因此 `llm.model_settings` 对所有非 Responses 接口显式设置 `include_usage=True`（否则 Gemini/DeepSeek 等的流式运行记为 0）。
- Gemini 的 OpenAI 兼容接口在流式响应中给并行工具调用的 `index` 为空（每个调用 id 不同），SDK 会把它们合并成一个参数拼接的调用，
  下一次请求随即 400。`llm.fix_streamed_tool_call_indexes` 包装默认客户端的 `chat.completions.create`，按 id 补上 index（有 index 的服务商不受影响）。
  每次运行结束后另写一行 `llm_runs` 明细，按 agent 汇总显示在概览页。
- **上下文压缩**：`RunConfig.call_model_input_filter = _compaction_filter(settings)`。每次调用模型前，`compact_history`
  把不在最新 `llm.compact_keep_outputs`（默认 6）个之内、且长于 `compact_min_chars`（默认 1200）的工具输出截成前 300 字符 + 说明
  （“仅在仍需某段原文时再调用工具”）；历史本身不变，因此每次请求的前缀稳定。节省量写入 `compaction` 事件。动机：真实案件中研究代理占全部 token 的
  74–84%，单次请求平均输入 3–10 万 token，主要是重复发送已读过的页面。
  `llm.compact_skip_roles`（默认 synthesizer、editor）不压缩：写作角色要引用读过的原文，压缩后会反复重读同几页
  （Sembcorp 演示中 synthesizer 把同一份财报第 14–16 页读了 5 次，14 个回合耗尽）。
- **报告写作的兜底**：预算耗尽（`stopped_by = budget`）后 synthesizer 最多 `BUDGET_STOP_TURNS = 6` 个回合，只用已收集的证据成稿。
  若成稿在句中断开、或 timeline / information_gaps / excluded_notes 全空（输出上限截断的特征），`complete_report` 用无工具的
  `ReportCompletion` 补上最后一节的结尾和收尾部分，并记一条 warning 事件。标题由 `tidy_title` 去掉模型偶尔留下的不成对引号。
- 瞬时错误分两层处理：
  1. `llm.model_settings` 为所有角色设置 SDK 官方的 `ModelSettings.retry`（`ModelRetrySettings`：网络错误/超时、
     408/409/429/5xx、服务端 retry-after，指数退避，次数 `llm.retry_attempts`）。SDK 只在流还没有输出时重试。
  2. 仍然失败且属于瞬时错误时，`_attempts` 用 `to_input_list()`（已完成的步骤和工具结果）在 agent 的新副本上续跑，
     剩余回合数相应扣减，最多 `llm.resume_attempts` 次。
- 研究任务失败时，只要已记录参考文献，就保留它们并生成说明性的结果，任务状态为 `partial`（错误写入 `tasks.error`）。
- 达到 `max_turns` 时由 `error_handlers["max_turns"]` 兜底：研究代理先进入补救阶段（见 8.3），其他角色以 `tool_choice="none"`
  追加一轮，强制基于已有信息输出结构化结果。
- `ModelBehaviorError`（输出格式错误）自动重试一次；`json_object`/`prompt` 结构化输出模式下 JSON 不合法时最多修复两次。
- `ToolEventHooks` 把每次工具调用写成 `tool_call` 事件（持久化，CLI 实时显示，网页事件日志）。
- 主运行用 `Runner.run_streamed`，流事件经官方 `ag_ui_openai_agents.AGUITranslator` 转成 AG-UI 事件，
  打上 `subagent_run_id` 后推送到 `services.live`；每次 `run_agent` 前后发 `SUBAGENT_STARTED` / `SUBAGENT_FINISHED`（失败时 `SUBAGENT_ERROR`）。

## 6. 存储

`storage/db.py` 中有完整 schema（版本 6；新增表自动创建，新增列由 `ADDED_COLUMNS` 在启动时 `ALTER TABLE` 补上）。主要表：

| 表 | 说明 |
|---|---|
| `cases` | 案件；`status`、`total_tokens`、`counters`（S/R/T/Q/C/V/U/G/N 编号）、`meta`（clarify 对话、`investigation` 循环状态、修订说明、版式检查结果等） |
| `scopes` / `reports` | 带版本号；`scopes.confirmed`、`reports.status` |
| `tasks` | 研究任务（`ResearchTask`）、结果（`ResearchReport`）、本任务记录/扩展的参考文献编号、错误 |
| `sources` + `source_fts` | 文档库元数据（含 author、PDF 页数、链接数、`flags` 护栏发现）+ FTS5 全文索引 |
| `chunks` / `chunk_index` / `chunk_fts` | 检索块（位置、页码、float32 向量）、每个来源的索引状态与模型、块级 BM25 |
| `search_log` | 案件内已运行的搜索及结果（代理间共享） |
| `refs` | 参考文献（每个来源一条，`n` 为案件内编号；摘录与评估存在 JSON 中） |
| `board` | 看板条目：question（Q#）、claim（C#）、review（V#）、user_question（U#），按 kind 存 JSON |
| `figures` / `assets` | 图表（G#，按报告版本，draft/selected/rejected，`refs` 为数据来源）、外部图片与截图（A#） |
| `interrupts` | 人工检查点 |
| `annotations` | 审阅批注（N#） |
| `chat_threads` | 案件助手的对话历史 |
| `events` / `llm_runs` / `spans` | 可观测性：工作流事件、token 用量、SDK trace span |
| `lessons` / `lesson_notes` / `lesson_history` | 记忆（L#，`case_id` 为空表示全局，JSON 为 `LessonRecord`）、代理的提名及 curator 处理结果、变更记录（curator / user） |

文件布局：`data/cases/<case_id>/library/S#.txt|json|links.json|pdf`、`library/pages/S#-pN.png`（看过的 PDF 页）、
`reports/report_vN.md|html|pdf`（网页下载时命名为 `<调查对象>_report.<ext>`，见 `routes.report_download_name`）、`figures/vN/G#.png`、`assets/A#.*`、`workspaces/<task>/`；`data/cache/fetch/` 是抓取缓存（PDF 原件一并缓存）。
文档库全文按 `data/cases/<id>/library/S#.txt` 解析（不依赖记录中的绝对路径），因此容器内与宿主机创建的案件可以互相读取。

## 7. Web 工具层（`web/`）与研究工具

- `search.py`：DDGS `text`/`news`，放到线程中执行；全局限速 + 退避重试；结果标准化去重。支持 `site:` 站内搜索。
- `fetch.py`：安全检查（只允许 http/https；拒绝 localhost、私网 IP、`blocked_domains`）→ 磁盘缓存 → HTTPX 流式下载
  （网页上限 `max_bytes`，PDF 上限 `max_pdf_bytes`）→ 按类型提取 → 文本过短或 HTTP 出错时回退 Playwright 渲染 → 截断
  （网页 `max_chars`，PDF `max_pdf_chars`）。HTML 用 Trafilatura 提取正文，同时用 lxml 从原始 HTML 抽取超链接
  （绝对 URL + 锚文本，去重，最多 `max_links` 条）。
- `pdf.py`：docling-slim 的 native 管道（docling-parse，无版面/OCR/表格模型，不依赖 torch）给出每行文字及其页码和坐标；
  `_layout_page` 按纵坐标把文字分行、行内按横坐标排序并保留列间距，因此财务报表的一行数字保持在同一行。每页以 `[Page N]` 开头。
  docling 不可用或失败时回退 pypdf（同样加页标记）。`render_page_png` 用 pdfium 渲染单页。
- 研究工具（`roles/tools.py`）：
  - `list_links(source_id, keywords, scope)`：按锚文本和 URL 路径对链接打分排序，区分站内/站外，标注已存档的链接；
  - `read_pdf_pages(source_id, pages)`：按页读取（每次最多 4 页）；`find_in_source` 的结果对 PDF 标出页码；
  - `view_pdf_page(source_id, page, question)`：把页面渲染成图片交给视觉模型（tool 模式返回文字描述，native 模式直接把图片给代理）；
  - `record_reference`、`read_reference`、`search_references`、`list_my_references`：参考文献库；
  - `web_search` 的结果按案件共享（`search_log` 表，键 = 规范化查询 + news + 时间范围）：别的代理已经搜过的查询直接返回缓存结果，
    不占搜索预算；研究代理的输入列出其他代理搜过的查询；
  - `ask_library(question, source_id, k)`：语义 + 关键词检索（见下）。
- Playwright 只在需要时启动，整个进程共享一个浏览器实例；启动失败后本次进程内不再尝试。
- 注入防火墙（`Fetcher.strip_hidden`、`DocumentLibrary._screen`）：见 4.3。

### 7.1 检索（agentic RAG，`rag.py`）

- 分块：`document_spans` 对带页标记的 PDF 按页分块（块不跨页，每段只有一个页码），其余按 `rag.chunk_chars`（默认 1200）
  在段落/句末切分，重叠 `overlap_chars`（200）。块的位置、页码和向量存在 `chunks`，文本进 FTS5 表 `chunk_fts`，
  `chunk_index` 记录每个来源是否完成以及所用的 embedding 模型。
- 向量：`Embedder` 经 OpenAI 兼容 `/embeddings`（Gemini `gemini-embedding-001`，`dimensions = 768`，每批 100 条；Gemini 返回的
  `index` 为空，按顺序对应）；用量记入 `llm_runs`（agent=`embedding`，服务商不返回用量时按字符数估算），但不计入案件 token 总量和预算（预算衡量生成成本；
  一份 400 页年报的向量化约 37 万 token，价格低得多）；同时最多 4 个请求并发，避免一次索引整个文档库时触发限流。
- 索引时机：`fetch_page` 归档后 `Retriever.schedule` 立即同步建 BM25 块并在后台生成向量；检索前 `ensure` 等待待处理的索引
  （最多 `index_timeout_s`）。向量失败时该来源只用关键词，10 分钟后再试。
- 检索：BM25（去停用词）和余弦相似度各取 40 个候选，用 RRF（k = 60）融合，去掉同一来源中重叠的块，返回 top-k，并标明
  命中方式（meaning / keywords / both）。按案件缓存归一化后的向量矩阵（向量数变化时重建）。
- 实测（Hyflux 案件副本，35 个来源）：268 块的索引 1.7 秒，单次查询约 0.3 秒。

## 8. 执行沙箱与容器化（`sandbox/`、`docker-compose.yml`）

### 8.1 沙箱

`[sandbox] backend`：

| 值 | 说明 |
|---|---|
| `docker`（默认） | 每个研究任务一个独立容器（含补救阶段）。镜像为 `diligencebrief-sandbox`（`sandbox/Dockerfile`）。 |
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

### 8.3 回合用尽时的参考文献补救

研究代理可能把回合都花在搜索上而不记录参考文献。三层对策：

1. **提示词**：要求边读边记录（`RESEARCHER` 第 4 步）。
2. **工具提醒**（`roles/tools.py::_nudge`）：researcher 或 reviewer 搜索/抓取 ≥4 次仍没有记录参考文献时，在工具结果末尾附加提醒。
3. **补救阶段**（`run_agent(..., salvage_turns=N)`，配置 `workflow.salvage_turns`）：
   - 达到 `max_turns` 后设置 `ctx.finalizing=True`，`web_search` / `fetch_page` 直接返回禁用提示，代理只能从已读来源补记参考文献后输出结果。
   - 补救阶段也用尽回合时，再退到 `tool_choice="none"` 强制输出。
   - 补救阶段使用 `agent.clone()`，因为 SandboxAgent 禁止同一个实例同时参与两个 run。

## 9. 报告生成与多模态（`report/`、`vision.py`）

### 9.1 流程

```
synthesizing（roles/synthesizer.py，报告撰写代理）
   1. 先写 storyline（核心判断、3-5 个论点、读者要点），再按主题写各节；每节先给结论
   2. 调用 make_figures（一次）：illustrator 作为子代理运行（roles/illustrator.py）
        标准图表（纯代码）：时间线、股权/控制结构图（scope 中的 parent/subsidiary/shareholder；无参考文献的边画虚线）
        illustrator agent：按请求从参考文献取数（read_reference / read_pdf_pages）→ make_chart → inspect_figure 视觉审阅
          → 可选证据截图、Wikimedia 参考图 → FigureSelection（章节、图注、替代文本）
        apply_selection：id/文件存在、外部图片须 approved、数量上限；失败或为空时回退标准图表
   3. 输出 FinalReport；clean_citations 删除未知编号；place_figures 把图表的章节名重新匹配到最终标题；
      撰写代理没有调用 make_figures 时，按最终报告生成标准图表
   ▼
publishing（report/publisher.py）
   Markdown（含图）→ HTML（html_builder.py + templates/）→ WeasyPrint 转 PDF（pdf.py）→ 视觉版面检查（可选）
```

“只重做图表”的修订（review 的 `figures` 动作或 CLI `illustrate`）直接调用 `run_illustration`，带上审阅意见和当前图表清单。

### 9.2 图表的可追溯性

- 图表只引用参考文献：时间线事件和结构图的边带 `refs`；指标图的每个点为 `{"period","value","ref"}`，数值必须出现在该参考文献的
  摘录或存档原文中（`report/figures.py::value_in_reference`，支持千分位、括号负数和 million/bn 等量级词换算），否则拒绝并说明原因。
- 指标图单位必须一致（禁止双 y 轴）、柱图从 0 起；多系列柱图加斜纹，保证灰度打印可分辨。
- 配色来自经过 CVD 校验的调色板（`report/style.py`）；风险等级使用保留的状态色，且总是与图标和文字标签一起出现。
- 每张图的图注下方附来源行（引用编号），附录 C 列出图表来源和外部图片的许可证。

### 9.3 HTML 报告模板（`report/html_builder.py`、`report/templates/`）

报告只渲染一次：`build_html` 用 Jinja2 模板 `report.html.j2` 和样式表 `report.css` 生成 `reports/report_vN.html`，
同一页面既是网页审阅视图，也是 PDF 的源（WeasyPrint，CSS Paged Media）。之前的 DOCX/LibreOffice 链路已删除。

- 结构：封面（风险徽章、目的、元数据、免责声明）→ 目录 → 执行摘要 → 主体概况表 → 关键风险表（严重度含 `Unverified`）
  → 各主题章节（插图）→ 时间线 → 无法查证事项与局限 → 附录 A 参考文献（APA 格式，附关键摘录和来源评估）
  / B 已考察的问题及结论状态 / C 图表与图片署名 / D 方法与负责任 AI 声明。
- 打印规则（`@media print`）：`@page` 页边距与页眉页脚（`string-set` 取主体名称和草稿/已审阅状态，`counter(page)`/`counter(pages)` 页码），
  封面不带页眉页脚，目录页码用 `target-counter()` 自动计算（不再需要“更新域”），表头跨页重复，图表不跨页拆分。
- 屏幕规则（`@media screen`）：纸张式居中排版，以及批注高亮等交互样式。
- 引用：正文 `[n]` 按首次出现顺序重新编号（`report/citations.py`），链接到附录 A 的 `#ref-N`，`data-ref` 保留案件内编号；
  `[3, 7]`、`[3-5]` 这类组合引用会拆成逐个链接。图片带 `alt`；图标为内联 SVG（Lucide，WeasyPrint 直接渲染）。
- **块标识**：每个可批注元素带稳定的 `data-block`：`exec.pN`（执行摘要）、`sK.pN`（第 K 节第 N 段/列表项）、`risk.N`、`tl.N`、`gap.N`、
  `glance.N`、`fig.G#`、`cover.title`。`block_texts(html)` 把 HTML 解析为 块 id → 纯文本，用于批注校验、助手读取报告和版本对比。
- PDF 生成在线程中执行并加锁（`html_to_pdf`）；`pdf_available()` 检查 WeasyPrint 的系统库（Pango）。生成时开启 `pdf_tags`（带标签 PDF）。

图标：`report/icons.py` 内置 Lucide 1.84（ISC 许可，2151 个，压缩 JSON），支持按名称和标签搜索。
报告撰写代理在提示词中拿到推荐图标列表，无效名称由 `icons.resolve` 按章节关键词兜底。

### 9.4 多模态（通用接口）

`vision.py::VisionService` 对上提供 `ask(images, prompt)`，对下使用 OpenAI 兼容的 `/chat/completions`（user 消息中放 `image_url`，
base64 data URL），适用于 OpenAI、Gemini 的 OpenAI 兼容端点、Qwen-VL、vLLM 等。

`[llm.vision] mode`：
- `tool`（默认）：图片单独发给视觉模型，agent 拿到文字审阅结果（`VERDICT: pass/revise` + 问题列表），结果写入 figure.review；
- `native`：`inspect_figure` 直接返回 `ToolOutputImage`，由 agent 自己的模型看图。需要 `llm.api = responses`
  （SDK 在 Chat Completions 的 tool 消息中会丢弃图片），否则自动降级为 `tool`；
- `off`：只做确定性检查。

视觉模型默认继承 `[llm]` 的端点、模型和 key；单独配置时 key 放在 `.env.local` 的 `DILIGENCE_LLM__VISION__API_KEY`。
所有图片在上传前缩放（`max_image_px`）并重新编码；图片中的文字视为不可信数据。视觉调用计入 `llm_runs`（agent=`vision`）和案件 token 总量。
`diligence check` 会发送一张合成测试图（数字 47 + 蓝色方块）检测视觉能力。

用途：图表自审（inspect_figure）、参考图片审核（相关性、是否含可识别人物、水印）、研究代理查看 PDF 页面（view_pdf_page）、
PDF 版面检查（`report.layout_review_pages`）。

实测（DeepSeek，真实 Hyflux 案件）：视觉模型共审阅 14 次，指出的问题都具体可操作，例如时间线标签被截断、负值标签压住坐标轴、括号标注错位、
灰度打印下系列难以区分、证据截图里看不到引文。illustrator 据此重画，最终只选用审阅通过的 3 张图；第 1、3 页的版面检查结果均为 pass。
其中 illustrator 的 token 消耗较高（约 130 万，主要来自沙箱自由制图的多轮迭代），因此增加了 `report.max_custom_charts`，
在提示词中写明回合预算，并把 `illustrator_max_turns` 下调到 24。

**接入 Gemini**：`base_url = "https://generativelanguage.googleapis.com/v1beta/openai/"`、`api = "chat_completions"`、
模型名不带前缀（如 `gemini-4-hydrogen`）；`.env.local` 中 `DILIGENCE_LLM__API_KEY` 填 Gemini API key。视觉用 `tool` 模式。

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
| `api/routes.py` | REST：案件增删改查与运行控制、事件、scope、看板（board）、回答代理的问题（`POST user_questions/{U#}`）、tasks、存档来源与原文、参考文献（列表/单条，含 APA）、报告版本/块文本/重新发布/版本对比、批注、对话历史、案件文件、系统检查 |
| `api/settings_api.py` | 运行时设置（见 10.5） |
| `api/memory_api.py` | 记忆：列表（全部或某案件可见的）、待批准、提名、单条（含历史）、新增、编辑、批准/拒绝、删除、导出/导入 |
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
`frontend/scripts/agui-check.mjs` 用官方客户端（开启校验）跑完检查点（调查范围、报告审阅）和一次助手审批，作为协议回归测试。

### 10.3 案件助手（官方集成）

使用 AG-UI 官方的 OpenAI Agents SDK 集成 `ag-ui-openai-agents`（`AGUITranslator`，AG-UI 仓库 `integrations/openai-agents/python`）：

- 只读工具：案件状态、调查看板、参考文献检索与详情（摘录、评估、APA）、存档全文检索、报告块大纲与全文、批注列表。
- 动作工具：`add_annotation`、`answer_agent_question`（回答代理的非阻塞问题，直接执行）；`respond_to_checkpoint`、`control_run` 声明 `needs_approval=True`：SDK 在执行前暂停，
  集成把它转成 `reason = tool_approval` 的 AG-UI interrupt；用户在面板中批准后，`resume_tool_calls` 校验服务器签名（HMAC，单次有效）后执行。
  签名密钥优先取环境变量 `AG_UI_OPENAI_AGENTS_APPROVAL_SECRET`，否则自动生成并保存在 `data/.copilot_approval_secret`，重启后审批仍有效。
- 页面当前选中的内容（报告块、参考文献、来源、图表）作为 AG-UI `context` 发送，并附加到指令中。
- 对话历史取自 `MESSAGES_SNAPSHOT` 存入 `chat_threads`；token 记入 `llm_runs`（agent=`copilot`）和案件总量。模型可用 `[llm.role_models] copilot` 单独指定。
- 前端发送新消息时，如果还有未处理的审批，会自动以 `cancelled` 回复（AG-UI 规定每个 open interrupt 都必须有 resume 条目）。

### 10.4 批注与修订

- 前端在同源 iframe 中显示报告 HTML：选中文字（必须在同一个块内）或点击段落后添加批注，类型为
  factual_error / wording / missing / remove / figure / question / other；高亮使用 CSS Custom Highlight API，不修改报告 DOM。
- 服务端校验块 id 存在且引文确实出现在块文本中（忽略空白差异）。
- 修订（`revise`）先交给 editor（`roles/editor.py`，`workflow.light_revisions = true` 时）。它看到报告的全部块
  （块 id + 当前文字，风险和时间线带 refs 列表）、批注、审阅意见和参考文献（报告引用的带摘录，其余只列标题），自行判断走哪条路：
  - `edit`：局部修改（改写、纠错、删减、增补段落/列表项/风险/时间线/无法查证事项、修正风险或时间线的 refs、
    改图注或删图）。修改由 `report/blocks.py::apply_edits` 按块确定性地写回 `FinalReport` 的副本，
    未修改的块逐字不变；之后清理引用、保存新版本、把上一版选中的图表复制成新版本的记录（同一文件，图注按修改更新），
    直接进入 publishing，不再运行报告撰写代理和 illustrator。处理不了的批注（需要新研究、提问）列入 unresolved，记为 warning 事件。
  - `rewrite`：修改影响全文（总体风险评级或主要结论、章节增删重组、全文语气/篇幅/语言）时，交给报告撰写代理重写
    （批注按 `[N#] 类型 at 块 (节标题) on "引文": 意见` 的格式附在修订指令后），之后照常重做图表。
    editor 调用失败或没有任何修改能成功应用时也回退到重写。
- 报告正文支持的 Markdown 子集：段落、`- ` / `1. ` 列表、`### ` 小标题、`**粗体**`、`*斜体*`、引用 `[n]`、GFM 表格
  （表头行、分隔行、每行一行）。表格是一个独立块（与段落共用 `sK.pN` 编号），渲染为 `table.grid.md`（纯数字列右对齐），
  editor 修改表格时整块替换。早期版本曾把表格各行拼成一行存储（`| a | b | |---|---| | 1 | 2 |`），解析时会自动还原。
- 渲染检查（`blocks.lint_report`，不调用模型）：找出读者会看到的原始 Markdown（段落中的 `|---|`、竖线分隔的单元格、`##`、
  未配对的 `**`、Markdown 链接）、列数不一致或没有数据行的表格、空章节。报告撰写和 editor 局部修订之后都会运行
  `roles/editor.py::fix_rendering`：把问题和按渲染结果标注的块清单（如 `(table, 5 rows x 4 columns)`）交给 editor，
  应用修改后重新检查，最多 `workflow.render_fix_rounds` 轮（默认 2）；剩余问题记为 warning，并在报告审阅卡片中列出，
  “Request revision” 可直接把它们交给 editor。用户发起修订时，editor 还会看到上一版 PDF 的视觉版式检查结果。
- 块编号由 `report/blocks.py` 统一定义，HTML 渲染（`html_builder`）和 `apply_edits` 共用同一个 Markdown 分块函数，
  `risk.N` 按显示顺序（按严重程度稳定排序，unverified 排最后）对应。`research` 动作和任务重试带来新的研究结果，始终重写报告。
- 新版本生成后，旧版本中已提交的批注出现在“Check in this version”中，由审阅者确认后标记为 resolved。
- 版本对比 `GET /reports/diff?a=&b=`：按块比较，并给出词级差异；图表块按出现顺序对齐（每个版本的 G# 编号不同）。

### 10.5 运行时设置

- 优先级：初始化参数 > 环境变量 > `.env.local` > `data/settings.override.toml`（网页写入）> `config.toml` > 代码默认值。
- 只有白名单内的非敏感字段可以在网页上修改（`settings_api.FIELDS`）：模型与思考强度（含各角色）、视觉、检查点开关、
  并行研究数、supervisor 回合上限、审查频率、轻量修订开关、渲染修复轮数、各角色回合数、检索与 PDF 引擎、报告、沙箱、记忆、助手回合数。
  API key 在网页上不可读也不可写，只显示“已配置/缺失”。
- 保存前先校验（构造 `Settings()`，失败时回滚文件）；保存后调用 `Services.reconfigure` 立即生效。有案件正在运行时拒绝修改（409）。

### 10.6 前端结构（`frontend/src/`）

| 文件 | 内容 |
|---|---|
| `lib/live.ts` | 工作流连接：`HttpAgent` 附着、reducer（把 AG-UI 事件整理成 subagent 卡片、事件列表、状态）、断线重连、空闲时轮询、`resumeCheckpoint` |
| `lib/store.ts` | zustand：当前案件、标签页、选中内容（focus，同时作为助手上下文）、实时状态 |
| `components/layout/*` | 顶栏（状态、实时 token 用量与预算条、Wrap up、暂停/取消/继续）、左栏（案件与报告下载）、主栏标签、右栏 |
| `components/DepthPicker.tsx` | 深度预设（quick / standard / deep，显示参考任务数和典型 token 用量，来自 `GET /api/depths`）+ token 预算；用于新建案件对话框和范围检查点 |
| `components/interrupts/CheckpointCard.tsx` | 两种检查点：调查范围（主体概况、候选主体、目的、问题勾选/编辑/新增、深度与预算；一个意见框：“Revise scope” 交给 clarify 代理重拟，“Start investigation” 作为给调查者的说明）、报告审阅的各个动作（含渲染检查剩余问题） |
| `components/interrupts/AgentQuestionsCard.tsx` | 代理提给用户的非阻塞问题（右栏，检查点下方）：回答或保留默认假设 |
| `components/memory/*` | Memory 对话框（`MemoryDialog`）、单条记忆及其操作（`LessonItem`）、右栏待批准卡片（`MemoryCard`） |
| `components/CiteText.tsx` | 把文字中的 `[n]` 渲染成可点击的引用（打开参考文献抽屉） |
| `components/CopilotPanel.tsx` | 助手对话、工具调用展开、审批卡片 |
| `views/*` | 概览（问题/论断/参考文献统计、token 用量、进度说明、拒绝与提前结束的提示）、过程（agent 卡片 / 事件日志，含 guardrail、compaction 事件）、看板（问题与答案、论断、审查意见、研究任务；关闭任务、给 supervisor 留言）、参考文献（+ 抽屉：APA、摘录、评估、原文高亮；被注入防火墙处理过的来源标红）、图表、报告审阅、版本对比 |

### 10.7 标准协议：MCP 与 A2A

- **MCP**（`mcp_server.py`，MCP Python SDK 2.x 的 `MCPServer`）：只读的案件库工具 `list_cases`、`case_overview`、
  `search_references`、`get_reference`、`search_library`、`ask_library`、`find_in_source`、`read_source`。
  - streamable HTTP：`api/app.py` 挂载在 `/mcp`（`api.mcp_enabled`，无状态 + JSON 响应）；session manager 在单独的 asyncio 任务中运行
    （其 cancel scope 不能跨任务）；保留 DNS rebinding 防护，只接受本机 Host/Origin（加上配置的 `api.host`）；
  - stdio：`diligence mcp [--case <id>]`（日志写 stderr）；
  - 进程内：`InProcessMCP`（继承 SDK 的 `_MCPServerWithClientSession`，`create_streams` 用 MCP 的内存流连接一个绑定到本案的服务端）。
    案件助手在 `api.copilot_mcp = true` 时通过它获得看板、参考文献和来源工具（替代原来的同名函数工具），每次运行 `connect()` / `cleanup()`。
- **A2A**（`api/a2a.py`，协议 0.3 的子集，JSON-RPC 2.0）：
  - `GET /.well-known/agent-card.json`：Agent Card（名称、描述、`url = <base>/a2a`、能力、输入输出模式、技能 `research_question`）；
  - `POST /a2a`：`message/send`（data 部分 `{case_id, task}`，或 contextId = 案件 id + text 部分为问题；新问题自动建任务；
    阻塞执行 `run_research`，返回带 `research_report` artifact 的 Task）、`tasks/get`、`tasks/cancel`（已完成任务返回 -32002）；
    状态映射 pending→submitted、running→working、done/partial→completed、failed→failed、cancelled→canceled；
  - 客户端 `A2AResearchClient`：先读 Agent Card，再 `message/send`；调用方被取消时发送 `tasks/cancel`；远端失败抛出异常。
    `workflow.research_transport = "a2a"` 时 `Investigation._work` 通过它委派研究任务（默认调用本服务自己的 `/a2a`，`api.a2a_url` 可指向其他部署）。
    测试中 `Services.a2a_transport` 指向进程内的 ASGI 应用。

## 11. 配置

`config.toml`（默认值）→ `data/settings.override.toml`（网页修改的运行时设置）→ `.env.local`（密钥）→ 环境变量 `DILIGENCE_<SECTION>__<KEY>`（优先级最高）。
加载逻辑在 `config.py`：从 cwd 向上查找含 `config.toml` 的目录作为项目根，也可用 `DILIGENCE_ROOT` 指定。

常用参数：

- `[llm]`：`base_url`、`model`、`api`（`chat_completions` 兼容任意 OpenAI 兼容端点；`responses` 仅限官方）、`temperature`（推理模型请留空）、`max_retries`（HTTP 客户端重试）、`retry_attempts`（SDK 模型重试）、`resume_attempts`（断线续跑次数）、`[llm.role_models]`（clarify、supervisor、researcher、reviewer、synthesizer、editor、illustrator、copilot、curator；建议给 supervisor 和 reviewer 用推理能力更强的模型）。
  - `structured_output`：`json_schema` 使用原生 `response_format=json_schema`；`json_object` / `prompt` 把 JSON Schema 写进提示词，由 `run_agent` 本地解析和校验，失败时把错误发回模型重写，最多 2 次（DeepSeek 等不支持 json_schema 的服务用这两种）。
  - `reasoning_effort` 与 `[llm.role_reasoning_effort]`：思考强度，取值 none/minimal/low/medium/high/xhigh/max，`""` 表示不发送该参数（使用服务端默认）。Chat Completions 下作为 `reasoning_effort` 发送，Responses 下作为 `reasoning.effort` 发送。角色级设置优先于全局设置。实现在 `llm.model_settings(settings, role)`。
  - `[llm.extra_body]`：厂商特有字段，原样合并进请求体，例如思考开关。
- `[workflow]`：检查点开关（`confirm_scope`、`review_report`）、
  `max_parallel_research`、`max_research_tasks`（给 supervisor 的参考值）、`supervisor_max_turns`（每回合工具调用数）、
  `supervisor_max_rounds`、`review_every_tasks`、`max_finish_reviews`、各角色 `max_turns`、`salvage_turns`、`light_revisions`、`render_fix_rounds`、
  `search_budget`/`fetch_budget`（按角色设置单次运行的工具预算）、`report_language`。
- `[fetch]`：`pdf_engine`（docling / pypdf）、`max_pdf_bytes`、`max_pdf_pages`、`max_pdf_chars`、`max_links`，其余见文件内注释。
- `[llm.vision]`：见 9.4；`[report]`：输出格式（md/html/pdf）、纸张大小、是否运行 illustrator、图表/证据图/参考图/沙箱自由制图数量上限、许可证白名单、版面检查页数。
- `[memory]`：`enabled`、`max_per_role`（注入每个代理的条数上限）、`max_notes_per_run`、`auto_activate_case`、`curator_max_turns`、`curator_batch`、`few_shot`；curator 的模型和思考强度在 `[llm.role_models]` / `[llm.role_reasoning_effort]` 的 `curator`。
- `[guardrails]`：`enabled`、`classify_requests`、`injection_scan`、`pii_redaction`；分类器模型为 `[llm.role_models] guardrail`。
- `[rag]`：`enabled`、`embedding_model`、`dimensions`、`base_url`（空 = `llm.base_url`）、`chunk_chars`、`overlap_chars`、`top_k`、`batch`、`index_timeout_s`。
- `llm.compact_keep_outputs` / `llm.compact_min_chars`：上下文压缩（0 = 关闭）；`llm.compact_skip_roles`：不压缩的角色。
- `[workflow]` 新增：`depth`、`token_budget`、`budget_wrap_up`、`review_midpoint`、`reviewer_max_items`、`research_transport`，
  以及 `[workflow.presets.quick|standard|deep]`（只能覆盖调查相关的值，见 `config.DEPTH_FIELDS`；`estimate_tokens` 用于界面提示）。
- `[report]` 默认关闭：`illustrate`、`max_custom_charts`、`evidence_screenshots`、`reference_images`、`layout_review_pages`（只用确定性的标准图表），
  `render_fix_rounds = 1`。测试的 conftest 把这些打开以覆盖相关代码。
- `[api]`：Web 服务的 host/port、助手最大回合数、前端构建目录、`copilot_mcp`、`mcp_enabled`（重启后生效）、`a2a_enabled`、`a2a_url`。
  开发调试可用 `diligence illustrate <case_id> [--feedback "..."]` 对最新报告版本重新配图并重新发布。
- LiteLLM 路径已删除（`llm.api` 只有 `chat_completions` / `responses`），Gemini 走 OpenAI 兼容接口。
- `[search]`/`[sandbox]`：见文件内注释。

Tracing：`llm.configure_llm` 用 `SqliteTraceProcessor` 替换 SDK 默认的 OpenAI 上传器，trace 只写本地 `spans` 表。

## 12. 测试

```bash
cd backend && uv run pytest -q
```

- `tests/fakes.py`：`FakeModel` 根据系统提示词识别角色，按固定脚本先调用工具、再输出结构化结果；`fake_search`/`fake_fetch` 替代网络
  （关于页带三个超链接）。脚本覆盖完整案件：clarify 两轮对话 → supervisor 为每个问题派发研究、等待、回答、记录论断后请求结束
  → reviewer 第一次以 blocking 意见拦截（并非阻塞地问用户一个问题）、第二次放行 → 报告撰写代理调用 make_figures → illustrator
  画时间线。刻意构造的边界情况：改写过的引文被拒绝；论断中不存在的参考文献编号被丢弃；报告中的虚假引用 `[999]` 被删除。
- `test_workflow.py`：自动全流程（范围、看板、参考文献、审查拦截、进度说明、非阻塞问题、APA 列表、子代理配图、token 记录）、
  HITL 全流程（回复 clarify、勾选/新增问题、补充研究、局部修订走 editor 且沿用图表、全文修订、接受）、旧版预算状态自动续跑、
  `stop_after` 与 `resume`。
- `test_revision.py`：块解析往返一致、表格块与折叠表格还原、渲染检查、HTML 表格、editor 渲染修复循环、`apply_edits`、断线后从已完成步骤续跑（token 按响应实时累加）、关闭续跑时直接失败、
  研究代理在记录参考文献后崩溃时保留结果（partial）并可重试。
- `test_runner.py`：所有 `output_type` 和工具（含看板工具、make_figures）schema 都兼容 strict JSON schema；max_turns 兜底；
  JSON 修复；补救阶段禁用搜索并提醒记录参考文献。
- `test_cli.py`：用模拟键盘输入驱动交互式 CLI（回复 clarify、删减并新增问题、接受报告）并检查各个 show 视图。
- `test_units.py`：引文定位、存储与看板、参考文献记录/扩展/APA、引用解析与重新编号、范围归一化、链接抽取与排序、
  PDF 版面文字（手写的两页 PDF：表格行保持在同一行）、PDF 按页读取与页码、来源分级、HTTP 抓取（respx）与安全拦截。
- `test_report.py`：图表渲染与校验、指标图数值必须出现在参考文献中、图标、许可证策略、视觉三种模式、带图表的全流程 + HTML 结构
  （`#ref-N` 锚点、附录、替代文本、data-block）、illustrator 失败回退、`figures` 审阅动作、PDF 导出、摘录卡回退。
- `test_memory.py`：门控规则（推断的全局记录变为本案 + 提议、经核实的明确要求直接全局、伪造引文、提到调查对象的留在本案、skip）、
  对全局记录的修改需批准、退役、批准/拒绝、跨案件可见性、删除案件；按角色注入与上限、使用记录；editor 提名 → curator → 全局记录，
  重复提名更新而不是新增；记忆 API；报告下载文件名。
- `test_guardrails.py`：请求规则（正常请求含“骚扰指控”“是否规避制裁”“手机制造商”等敏感词仍通过；私人住址、跟踪前任、规避制裁、入侵、
  提示注入、人肉被拒）；分类器层（规则未命中时由护栏代理拒绝，clarify 不运行，状态 refused）；被拒类别覆盖模型的 allow；API 建案 422；
  隐藏 HTML 删除；注入段落删除但事实保留；正常年报措辞不误报；被注入页面入库后标记、阅读工具显示提示、注入句无法被引用；
  PII 脱敏（保留角色邮箱、人名、职务、金额、日期、UEN）；摘录脱敏但按原文核实；报告输出护栏（脱敏 + 无引用风险/章节）；
  数字核对（推算的合计与来源中没有的数字被列出，来源中有的不报）。
- `test_scenarios.py`（由 PR #3 的 `test_case_eval.py` 改写，`-s` 运行时打印预期与实际）：同名公司先澄清再调查；两份原件给出矛盾的
  同日持股比例（55% / 45%），两条都逐字引用并保留分歧，数字核对无误报；原件 404 时研究代理收到“页面不存在，换网址查找”的提示，
  改用另一网址取得同一文件，案件不暂停。脚本化的假模型只验证工作流与证据链，不代表真实模型的表现。
- `test_controls.py`：深度预设与案件覆盖、API 选项、预算用尽停止研究并写报告、接近预算时拒绝派发、研究中途收尾、
  关闭任务与给 supervisor 留言、上下文压缩（单元 + 真实运行）、搜索结果共享、少样本示例。
- `test_protocols.py`：分块、`ask_library` 语义命中与页码、无向量时回退 BM25、MCP（进程内与 streamable HTTP，后者用 httpx2）、
  A2A（Agent Card、message/send、tasks/get、tasks/cancel 错误码、未知方法）、整个调查经 A2A 委派研究、远端失败。
- `test_api.py`：经 AG-UI 端点完成检查点流程（中途附着、reply、resume、拒绝错误的 interrupt id、实时 token 的 STATE_DELTA）、
  scope / board / references / tasks / sources 视图、回答代理的问题、文件访问限制、批注 → 修订 → 版本对比；助手的只读回答与需要审批的动作；
  运行控制、设置白名单与校验、删除案件。
- 假模型支持流式（`stream_from_response`），所以测试走的是与生产相同的 `run_streamed` + 翻译路径。

联网冒烟测试：`uv run diligence check`、`search`、`fetch`。真实 LLM 全流程：`run … --auto --stop-after scope` 逐段验证。

新增 agent 时，在 `FakeModel` 中加对应的 `_<role>` 脚本，并在 `_role` 的 marker 表里登记提示词片段。
`FakeEmbedder` 用词袋哈希（512 维）加一个小同义词表（income→revenue、lawsuit/writ→litigation 等）模拟“按意思检索”。

评测命令：`diligence redteam [--rules-only] [--out …]`（护栏效果，真实模型）、`diligence evaluate [case …] [--out …]`
（证据、推理、报告引用覆盖率和成本指标）；结果在 `docs/evaluation/`。

## 13. 开发路线（剩余模块）

| 优先级 | 模块 | 要点 |
|---|---|---|
| P0 | 真实模型联调 | 按真实案件中 supervisor / reviewer 的行为调提示词、回合与预算；评估给 supervisor/reviewer 换更强模型的收益 |
| P1 | 记忆效果评估 | 用真实案件观察提名质量和 curator 的决定；长期未使用的记录提议退役；同一经验在多个案件出现时提议晋升 |
| P1 | 方法手册（playbook） | 问题设计、按维度/法域的来源手册、溯因与竞争性假设分析、报告写作，按角色加载或由 `load_playbook` 工具按需读取 |
| P1 | 评测扩展 | 已有 `redteam` 与 `evaluate`；下一步是黄金实体集（有已知风险事件的公司与“干净”的公司）和已知风险召回率 |
| P2 | 前端增强 | trace 浏览、暗色主题 |
| P2 | 外部 MCP 数据源 | 把结构化公开数据源（GLEIF、SEC EDGAR、Wikidata）作为 MCP server 接给研究代理 |

## 14. 已知限制

- 来源分级是基于域名表的启发式规则；DDGS 结果受上游搜索引擎限流影响。
- 引文模糊匹配阈值为 0.85，对极短引文（<8 字符）一律拒绝，工具层要求 15-1500 字符。
- docling-slim 的 native 管道不做版面分析和 OCR：多栏排版可能交错，扫描件没有文字层（需用 view_pdf_page 看页）。
- `unix_local` 没有 OS 级隔离；`docker` 沙箱依赖宿主机 docker.sock。
- 研究代理的 token 消耗较高（主要是输入上下文）；已加入上下文压缩、搜索共享和 `ask_library`，并可用深度预设与预算控制。
- 注入防火墙是规则式的：谈论提示注入的新闻里个别句子可能被删除（有可见标记）；新颖的注入写法可能漏过，此时仍有“网页内容不可信”的提示词约定。
- PII 规则不识别没有“住在/住址”等提示词的地址，也不处理人名（人名和职务是尽调对象的一部分）。
- 预算在调用之间检查：已开始的 supervisor 回合或审查会做完，实际用量可能超出（真实 quick 案件：预算 200 万，停止时 259 万）。
  supervisor 和 reviewer 的质量高度依赖模型的推理能力。
- 报告与整个程序目前按英文设计。
- 宿主机运行时，结构图需要安装 Graphviz、PDF 需要 Pango（WeasyPrint）；容器内已包含。
- Web 服务为单用户、无认证，只应监听本机（compose 中端口只映射到 127.0.0.1）。
- 证据截图来自页面的实时版本，可能与存档时内容不同（找不到引文时会在图注中注明）。
- WeasyPrint 的带标签 PDF（无障碍）不保证完全符合 PDF/UA。
- 批注高亮依赖 CSS Custom Highlight API（Chrome 105+、Safari 17.2+、Firefox 140+）；旧浏览器只显示块级标记。
