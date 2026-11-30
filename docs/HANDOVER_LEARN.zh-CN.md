# 交接说明：Learn 阶段 + token 统计修复 + 学习收件箱

> 基于 `main`（95c69e8）的本地改动，尚未提交。详细设计见 [LEARN_DESIGN.zh-CN.md](LEARN_DESIGN.zh-CN.md)，开发文档见 [DEVELOPMENT.zh-CN.md](DEVELOPMENT.zh-CN.md) §4.2。

## 1. 一句话总结

系统现在能**跨案件学习**：
- 审阅人在检查点上的纠正，以及运行中暴露的问题，会被提炼成“经验”；
- 经验经人工批准后，注入到下一个案件对应 Agent 的提示词中；
- 效果可以用 `diligence learn-eval` 量化对比。

对应作业的 **Learn 阶段**（in-context learning / few-shot），以及加分项 **Agent Evaluation**、**Self-learning**、**Observability**。

## 2. 新增内容一览

| 类别 | 内容 | 位置 |
|---|---|---|
| A 经验库（Learning Gate） | 从审阅反馈提炼“偏好”，人工批准后生效 | `learning/gate.py`、`signals.py`、`prompts.py` |
| B few-shot 示例 | 手写种子示例 + 人工批准的计划（匿名化）作为示例 | `learning/exemplars.py`、`seeds.py` |
| C 过程复盘 + 来源信誉 | critic 意见、核查失败等转为“战术”提案；按核查结果给网站打分 | `learning/signals.py`、`reputation.py` |
| 注入 | 每次 Agent 运行时追加已批准内容，记录 `learning_applied` 事件 | `learning/inject.py`（`roles/runner.py` 中 1 行调用） |
| 评测 | 同一 Brief 上 Planner 学习关/开对比打分 | `learning/evaluate.py`、`diligence learn-eval` |
| 收件箱 | 顶栏学士帽按钮，批准/编辑/拒绝/停用 | `frontend/src/components/LearningDialog.tsx`、`api/learning.py` |
| token 修复 | `litellm` 模式下 token 统计原为 0 | `llm.py`（1 行：`include_usage`） |
| 配置 | `[learning]` 段 | `config.toml`、`config.py` |
| 测试 | 8 个新测试；FakeModel 增加 `learner` 角色 | `tests/test_learning.py`、`tests/fakes.py` |

对已有代码只加了挂钩，共约 10 处小改动：
- `run_agent` 中 1 行；
- 报告 accept 后调用 `_learn`；
- 配置、CLI、API 注册；
- 前端的 store、api、TopBar。

**没有修改数据库表结构**，沿用了已有的 `learnings` 表。

## 3. 整体流程

```mermaid
flowchart TD
    subgraph 案件运行
        A[Brief 检查点] -->|审阅人修订/确认| B[Plan 检查点]
        B -->|修订/删减任务/批准| C[Research ⇄ Critic]
        C --> D[Verifier 核查]
        D --> E[Report 检查点]
    end

    E -->|accept 自动触发<br/>或 diligence learn / 网页按钮| F[signals.py<br/>收集信号（不调用 LLM）]
    F --> G1[审阅信号 A<br/>修订意见、删减任务、直接编辑]
    F --> G2[过程信号 C<br/>critic 意见、unsupported 结论、被拒引文]
    B -->|人工批准的计划| X[exemplars.py<br/>匿名化后存为 few-shot 示例 B]

    G1 & G2 --> H[learning analyst<br/>1 次 LLM 调用，起草 ≤3 条经验]
    H --> I{确定性筛查}
    I -->|含本案名称 / PII / 重复 / case_specific| J[丢弃]
    I -->|通过| K[(learnings 表<br/>status = proposed)]
    K --> L{{学习收件箱<br/>人工审核}}
    L -->|批准 / 编辑后批准| M[(approved)]
    L -->|拒绝| N[(rejected)]

    M & X --> P[inject.py]
    R[reputation.py<br/>网站信誉 Beta 后验] --> P
    P -->|追加到对应角色提示词| Q[下一个案件的 Agent]
    Q -.->|learning_applied 事件 + uses 计数| K
```

## 4. 注入了什么、注入给谁

```mermaid
flowchart LR
    L1[已批准经验<br/>preference / tactic] -->|按 scope| R1[planner / researcher / ... 或 global]
    L2[few-shot 示例] --> R2[intake：4 条种子示例]
    L2 --> R3[planner：种子示例 + 最相似的已批准计划]
    L3[来源信誉提示] --> R4[brief / researcher / verifier]
```

## 5. 安全与人工把关（视频“负责任 AI”可用）

| 风险 | 对策 |
|---|---|
| 学到错误或有害的规则 | 默认 `require_approval = true`，只有人工批准的经验才会生效，并且可以随时停用 |
| 网页中的提示注入变成长期规则 | 信号只来自审阅人输入和系统自身的判定，**不使用网页原文** |
| 上一个案件的事实混进新报告 | 示例中的主体名、简称、代码、关联人替换为占位符；提到本案名称的经验直接丢弃 |
| 个人信息 | 经验中出现邮箱或电话时丢弃 |
| 提示词膨胀 | 每个角色最多 5 条经验、1 个示例（可配置） |
| 可追溯 | 每条经验记录来源案件、理由和使用次数，每次注入都记一条 `learning_applied` 事件 |

## 6. 实测结果（Gemini `gemini-3.5-flash-lite`）

**场景**：
- 案件 1（Hyflux，供应商筛查）中，审阅人要求“去掉 ESG、声誉和业务运营，聚焦偿债、诉讼和监管”。
- 系统提炼出的经验：*“When the investigation purpose is supplier screening, prioritize solvency, litigation, and regulatory actions, and omit broader topics like ESG or general reputation unless specifically requested.”*
- 这条经验批准后，对另外两家公司运行 `learn-eval`，同一 Brief 上分别关闭和开启学习：

```mermaid
xychart-beta
    title "learn-eval：学习关闭 vs 开启（2 个案件平均）"
    x-axis ["想要的维度覆盖 (满分3)", "应排除维度出现次数"]
    y-axis "数量" 0 --> 3
    bar [2.5, 1.5]
    bar [3.0, 0]
```

| 指标 | 关闭学习 | 开启学习 |
|---|---|---|
| 想要的维度覆盖（满分 3） | 2.5 | **3.0** |
| 应排除的维度仍然出现 | 1.5 | **0** |
| Planner token / 次 | 2,890 | 3,660（+27%） |

（图中第一组柱为关闭学习，第二组为开启学习。）

**解读**：学习之后，计划完全符合审阅人的偏好，不用再人工修订；代价是 Planner 提示词多出约 27% 的 token。

## 7. 怎么用

```bash
cd backend
uv run diligence learn <case_id>              # 手动对某案件运行学习（accept 报告时会自动运行）
uv run diligence learnings                    # 收件箱列表
uv run diligence learnings approve 3          # 批准（可加 --content "修改后的文本"）
uv run diligence learnings reject 4 / disable 2
uv run diligence learn-eval --case <case_id>  # 前后对比；不加参数则跑默认 3 个供应商请求
uv run diligence serve                        # 网页：顶栏学士帽 = 学习收件箱
```

**视频演示建议**（约 1.5 分钟，只跑到计划阶段以节省额度）：
1. 案件 1 在计划检查点要求去掉 ESG → 批准计划；
2. 在收件箱点“Learn from this case” → 批准提案；
3. 案件 2 的计划直接符合偏好，在活动日志里能看到 `learning_applied` 事件；
4. 展示 `learn-eval` 的对比表。

## 8. 给组员的注意事项

- **切换到 Gemini 时**，`structured_output` 不能用 `json_object`（LiteLLM 会因 `response_format` 被重复传入而报错），要改用 `prompt`；token 统计问题已修复。我本机是通过 `data/settings.override.toml` 配置的，团队共用的 `config.toml` 仍是 DeepSeek。
- 学习只在**人工审阅**的案件上触发示例收集；`--auto` 运行的计划不会进入示例库。
- 演示数据在 `data/learn-smoke`（被 git 忽略），可以通过 `DILIGENCE_STORAGE__DATA_DIR=data/learn-smoke` 使用。
- 测试：在 `backend/` 下运行 `uv run pytest -q`，结果是 60 个通过。在 Windows 上需要 `PYTHONUTF8=1`，另有 3 个已知的 Windows 专属失败，与本次改动无关。
- 新增 Agent 角色时，要在 `tests/fakes.py` 的 marker 表中登记（`learning analyst` 已放在第一位）。
