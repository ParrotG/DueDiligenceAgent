# Learn 阶段设计方案（草案，供小组讨论）

> 基于 `main`（6d0535c）。代码、注释、提交信息仍用英文；本文档用中文。

## 0. 目标与评分对应

作业第 3 节第 5 点：Learn stage 要讲清 **in-context learning（如 few-shot prompting）** 的设计、实现和功能；
加分项包括 agent observability、agent evaluation、reinforcement learning（self-learning）。
评分表里 Learn 主要落在三项上：Technical Competency、Correctness & Clarity（要有现场演示）、Responsible AI（人工监督、日志、评测）。

所以 Learn 阶段至少要在视频里演示清楚三件事：

1. 系统**从哪里学**：学习信号的来源；
2. **学到的东西怎么回到提示词里**：in-context learning；
3. **学了之后行为确实变了**：前后对比，最好有数字。

另外要让人始终有控制权：学到的内容经人工批准才生效，并且可以撤销。

## 1. 现有可复用的挂接点

| 类别 | 位置 | 说明 |
|---|---|---|
| 人工反馈 | `workflow/orchestrator.py::_on_brief_response / _on_plan_response / _on_review_response` | 修订 Brief、修订计划或删减任务（`drop_tasks`），以及报告审阅时的 revise / figures / research / rebrief，都会写进 `events`（kind=`human`），原文在 `data.feedback / instructions` |
| 一次通过 | 同上，动作是 `confirm` / `approve` / `accept` | 可以当作“正样本” |
| Critic 意见 | `roles/worker.py`，`SubReport.critic_issues` | 研究过程中的自我批评 |
| 核查结果 | `roles/verifier.py` | 每个 finding 的判定：supported / partial / unsupported / contradicted |
| 证据被拒 | `events` 中的 `evidence_rejected` | 引文和原文对不上，算是幻觉信号 |
| 来源与抓取 | `sources` 表（domain、tier）、fetch 失败事件 | 哪些域名可靠、可抓取 |
| 资源消耗 | `llm_runs`（每个角色的 token、轮数） | 学习效果的成本指标 |
| 注入点 | `roles/prompts.py::build_instructions(role_prompt, extra=...)` | 所有 agent 都通过它拼接提示词，`extra` 参数现在没人用 |
| 存储 | `storage/db.py` 中的 `learnings` 表 | 已经预留了 kind / scope / status（proposed/approved/rejected）/ uses / source_case_id |

结论：**学习信号已经全部记在 SQLite 里了**，缺的只是“提炼 → 审批 → 注入 → 度量”这条链路。

---

## 2. 设计选项

### 选项 A：人工审批的经验库（Learning Gate）

把用户的纠正提炼成可复用的**规则或偏好**，经人工批准后，在以后的案件中注入对应角色的提示词。

```
案件结束 / 用户给出修订意见
   │
   ▼
触发规则（确定性）：
  - 同一阶段被 revise ≥1 次
  - 计划中删减了任务
  - 报告被要求 revise / figures / rebrief
   │
   ▼
Learning Drafter（单次 LLM 调用、无工具）：
  输入：反馈原文 + 修订前后的差异摘要 + 相关角色
  输出：LearningProposal{kind, scope(role), title, content(一两句可执行规则), rationale, generality}
  → 过滤：只针对本案主体的内容（如某公司名）判为 case-specific，不生成经验
   │
   ▼
[HUMAN] 学习收件箱：approve / edit / reject      （CLI: diligence learnings ...）
   │
   ▼
注入：build_instructions(..., extra=render_learnings(role))
      “## Lessons from previous cases (approved by reviewers)” + 编号列表
      每次注入 uses += 1，并记录 learning_applied 事件
```

- **数据**：直接用现有的 `learnings` 表，另加 `trigger_event_id`、`last_used_at` 两列；scope 取角色名或 `global`。
- **例子**：用户在计划审批时说“别查 ESG，我们只关心偿债能力”，系统生成提案：*planner / preference: “当用途为供应商信用评估时，优先 financial_health 与 legal_litigation，ESG 降为低优先级。”*
- **优点**：完全贴合课程的 “in-context learning（instructions）”；有人工审批，是负责任 AI 的好素材；`DEVELOPMENT.zh-CN.md` §12 已经按这个思路规划；token 成本很低，每个案件只多一次小调用。
- **缺点**：要靠用户真的给反馈。演示时要准备“先纠正、再看到改进”的两段流程。
- **工作量**：约 1～1.5 人天（Drafter + store 方法 + CLI 子命令 + 注入 + 测试）。

### 选项 B：动态 few-shot 示例库（Exemplar Bank）

把人工通过的**高质量中间产物**存成示例，下一个案件按相似度检索 top-k，作为 few-shot 示例放进提示词。

```
人工 confirm / approve / accept（且没有 revise）的产物
   │  例如：Brief 片段、ResearchPlan、被 critic 一轮通过的 SubReport finding
   ▼
Exemplar 表：role, input_digest(主体类型/行业/用途/维度), output_json(裁剪过), quality_signal, source_case_id
   │
   ▼
新案件运行某角色前：用 FTS5 按 用途 + 行业 + 维度 检索 top-k（k=1～2）
   → 以 “Example input / Example output” 的形式注入 extra
   → 冷启动：附 2～3 条手写的种子示例（seed exemplars，放进 repo）
```

- **适用角色**：Intake（意图分类：少样本对边界情况最有效）、Planner（任务拆分的粒度）、Synthesizer（行文风格）。
- **优点**：字面上就是 “few-shot prompting”，最容易在视频里对应课程概念；和 Agentic RAG 一脉相承，可以复用 FTS5。
- **缺点**：示例很长，会增加 token（Planner 的一个示例大约 1～2k token）；要做裁剪，并对示例做脱敏（主体名换成占位符），防止把上一个公司的事实“串”进新报告。这一点本身也是负责任 AI 的亮点。
- **工作量**：约 1 人天；只做种子示例（静态 few-shot）的话约 0.3 人天。

### 选项 C：过程复盘 + 来源信誉学习（Reflexion + 轻量强化）

案件结束后自动复盘**过程数据**，学的是“怎么查”而不是“写什么”。

```
案件完成
   │
   ├─ 确定性统计（无 LLM，自动生效）：
   │    domain_stats：每个域名的 抓取成功率 / 被引证据数 / supported 比例 / evidence_rejected 次数
   │    → 更新 source_reputation（Beta(α,β) 计数 ≈ 多臂老虎机的信念）
   │    → 下一案件 researcher 提示里给出 “Reliable sources so far / Often unreadable: …”
   │    → 也可在 search 结果排序时把高信誉域名排前面
   │
   └─ Retrospective agent（单次 LLM）：
        输入：critic_issues、unsupported/contradicted 的 finding、被拒引文、轮数/token 超支的任务
        输出：最多 3 条 “research tactics” 提案（如 “查新加坡公司先查 ACRA/SGX 公告”）
        → 走选项 A 的人工审批收件箱
```

- **优点**：能对应加分项 “Agent Reinforcement Learning（self-learning）”（奖励 = supported 证据，动作 = 选哪个来源），也自然展示了 observability 数据的用处；确定性部分不花 token。
- **缺点**：要跑过多个案件才看得出效果，演示时得预先跑几个；“强化学习”只能称作 bandit 式的信誉更新，视频里措辞要准确，不能夸大。
- **工作量**：约 1～1.5 人天。

### 横向对比

| 维度 | A 经验库 | B few-shot 示例库 | C 复盘 + 信誉 |
|---|---|---|---|
| 对应课程概念 | In-context learning（instructions） | Few-shot prompting（作业原文举例） | Self-learning / RL（加分） |
| 学习信号 | 人工修订意见 | 人工通过的产物 | 过程日志 + 核查结果 |
| 人工审批 | 每条都审 | 产物本身经过人工通过 | 统计自动生效，文字战术要审 |
| 每案额外 token | 很低 | 中（注入示例） | 低 |
| 演示难度 | 低（两轮对比） | 低 | 中（需要多案积累） |
| 工作量 | 1～1.5 天 | 0.3～1 天 | 1～1.5 天 |

---

## 3. 推荐：A 为主，B（种子 + 动态）为辅，C 只做确定性部分

理由：截止时间是 12 月 4 日，用的是 Gemini 额度。

1. **A（必做）**：Learning Gate 是 Learn 阶段的主线，人工审批同时给负责任 AI 提供素材。
2. **B（必做，先做种子）**：给 Intake 和 Planner 各加 2～3 条手写 few-shot 示例，0.3 天，直接覆盖作业原文的 “few-shots prompting”。时间够的话，再把人工通过的计划自动加入示例库（动态检索）。
3. **C 只做 `source_reputation` 统计和注入（可选）**：纯代码、零 token，作为加分项 “self-learning” 的佐证；Retrospective agent 视时间决定，它的产物直接进 A 的收件箱。

统一的数据流：

```
信号（events / interrupts / verdicts / sources）
   → 提炼（规则触发 + Drafter / Retrospective，或者确定性统计）
   → 收件箱（proposed）→ [HUMAN] 审批 → approved
   → 注入（build_instructions extra：lessons + few-shot + 来源提示）
   → 度量（learning_applied 事件、uses、前后指标）
```

## 4. 负责任 AI 设计（视频里可以讲的点）

- **人工把关**：所有文字类经验默认 `proposed`，批准后才生效；可以随时 `disable` / `delete`；每条注入都记 `learning_applied` 事件，能追溯到来源案件和触发的那条反馈。
- **防止学到攻击内容**：经验只从**用户反馈和系统内部的判定**里提炼，**不从网页内容提炼**，避免网页里的提示注入被“学”成长期规则；Drafter 的输入里网页原文一律不放。
- **防止跨案件污染**：few-shot 示例中的主体名、人名、数字换成占位符；Drafter 遇到针对特定公司的内容判为 case-specific，不生成经验。
- **上限**：每个角色最多注入 N 条（如 5 条）经验、k 条示例，防止提示词膨胀和 token 失控；按 `uses` 和最近使用时间排序。
- **不学 PII**：入库前过一遍 PII 正则（邮箱、电话、证件号），和护栏模块共用。

## 5. 如何证明“学到了”（评测与演示）

在视频里放一段对照实验，用同一个或同类的请求：

| 指标 | 来源 | 学习前 | 学习后 |
|---|---|---|---|
| 人工修订次数 | `events` kind=human | 例如 2 | 例如 0 |
| 计划被删减的任务数 | `drop_tasks` | | |
| evidence_rejected 次数 | `events` | | |
| unsupported finding 占比 | verifier | | |
| researcher token | `llm_runs` | | |

演示脚本（约 1.5 分钟）：

1. 案件 1（甲公司，作为供应商）：在计划审批时说“不要 ESG，重点看偿债和诉讼”，然后 revise。
2. 案件结束后，`diligence learnings list` 显示系统提炼出的提案 → `approve`。
3. 案件 2（乙公司，同样是供应商用途）：Planner 直接生成偏重偿债和诉讼的计划，无需修订；`show <case> events` 中可以看到 `learning_applied`。
4. 展示对比表；离线测试里也用假 LLM 断言注入确实发生（可复现）。

为了省 Gemini 额度，演示案件可以用 `--stop-after plan`：Learn 效果在 Brief 和 Plan 阶段就能体现，不必每次都跑完整个研究。

## 6. 实现情况（已实现：A + B + C）

代码在 `backend/src/diligence/learning/`，说明见 `DEVELOPMENT.zh-CN.md` §4.2。

| 文件 | 内容 |
|---|---|
| `learning/repo.py` | `learnings` 表的增删改查（沿用已有表，不改表结构） |
| `learning/signals.py` | 审阅信号（A）与过程信号（C），确定性收集 |
| `learning/gate.py` + `prompts.py` | learning analyst 起草经验 → 确定性筛查 → `proposed` |
| `learning/exemplars.py` + `seeds.py` | few-shot：种子示例 + 人工批准计划（匿名化、相似度检索） |
| `learning/reputation.py` | 来源信誉（Beta 后验）与低产出域名 |
| `learning/inject.py` | 按角色拼接注入内容，`learning_applied` 事件 |
| 已有代码的改动 | `roles/runner.py` 1 行注入；`workflow/orchestrator.py` accept 后调用 `_learn`；`config.py` + `config.toml` 的 `[learning]`；`cli.py` 的 `learn` / `learnings`；`api/learning.py` + `app.py` 注册 |
| 测试 | `tests/test_learning.py`（6 个）；`tests/fakes.py` 新增 `learner` 角色 |

## 7. 接 Gemini 的配置（联调时用）

API key 放在**项目根目录的 `.env.local`**（已被 git 忽略）：

```
DILIGENCE_LLM__API_KEY=<你的 Gemini key>
```

`config.toml` 中改成：

```toml
[llm]
base_url = ""
api = "litellm"
model = "gemini/gemini-3.5-flash-lite"   # 以课程 notebook 中可用的模型为准
structured_output = "prompt"             # litellm 下 "json_object" 会报错（response_format 重复）
[llm.vision]
mode = "native"
```

然后先运行 `uv run diligence check`，再用 `run ... --auto --stop-after brief` 分段验证。
