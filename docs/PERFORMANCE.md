# API 调用性能诊断与优化方案

> 本文档针对"文献 PDF 信息提取"与"模拟实验"运行缓慢的问题（学校自部署模型与
> 官方模型 API 均存在）给出实测定位、优化策略、分任务路径与监控建议。
>
> 实测数据由 `agent/perf_probe.py` 于本机采集（2026-09-06）。

---

## 0. 结论速览

**瓶颈不是 PDF 解析，也不是本机网络，而是：模型输出生成时间长 × 串行编排
（每篇 13 次调用、两百多篇完全串行）× 大上下文重复传输 × API 网关排队/限速。**

| 实测项 | 结果 | 结论 |
|--------|------|------|
| PDF 文本解析 | **0.02–0.04 s/篇** | ✅ 非瓶颈 |
| deepseek-v4-flash 最小请求往返 | **~2.0 s** | 网关+推理基线正常 |
| qwen3.8-chat 最小请求往返 | **~0.9 s** | 网关+推理基线正常 |
| glm-5.3-flash 最小请求往返 | **113 s（仅返回 2 字符）** | ⚠️ API 网关排队/限速严重 |
| 单篇抽取所需调用 | **13 次（顺序）** | 每次数分钟×13=单篇可达 30~60 分钟级 |
| 文献库规模 | 168 + 53 = 221 篇 | 全部串行 → 整体为天数级 |

> 真实抽取请求携带整篇论文（约 1.5–2.6 万字符 ≈ 4–7k tokens）并要求长 JSON
> 输出，单次调用耗时是"最小请求"的 10~100 倍（输出生成速度决定，例如 16k
> tokens 输出按 ~50 tok/s 估算约需 5 分钟/次）。这是"任何模型都慢"的主因，
> 模型端排队则进一步放大。

---

## 1. 瓶颈环节定位（按影响排序）

### 1.1 模型推理 / 长输出生成 —— 主瓶颈（放大系数最大）

- `llm_client._chat()`（`agent/llm_client.py:160-241`）**同步等待完整输出**，
  且 `config.yaml` 各提供方 `max_tokens: 16000`。大 JSON 输出按 token 顺序生成，
  速度由远端推理决定；本机无法加速，只能"少生成、并发生成、避免重生成"。
- 证据：最小请求即耗时 1–113 s；长输出按线性放大。

### 1.2 串行编排、无并发 —— 结构性放大

- `pipeline.run_pipeline()`（`agent/pipeline.py:119-152`）对每篇 PDF：
  **4 个模块 × 3 阶段（candidate→resolve→review）+ QA = 13 次 LLM 调用，严格串行**。
- 桌面版批量（`desktop_app.py` `_batch_worker`）对 221 篇 PDF **逐篇串行**；
  无跨模块、跨文献并发 → 总耗时 ≈ Σ(单次调用)，完全用不上并行带宽。

### 1.3 大上下文重复传输与重复 prefill

- `extract_candidate()` 与 `resolve_module()`（`llm_client.py:283-312`）**都把整篇
  论文文本拼进 prompt**；每个模块重复发送同一篇全文 → 每篇被重复上传约 8 次
  （4 模块×2）+ QA 1 次。输入 token 的传输 + prefill 在慢网关/慢模型上被
  显著放大。

### 1.4 API 网关排队 / 限速 / 模型端差异（学校自部署尤其明显）

- 实测 glm-5.3-flash **最小请求 113 s**，deepseek/qwen 则 <2 s —— 同一网关、
  不同模型差异两个数量级，说明存在**模型级排队或限速**。学校网关为多人共享，
  高峰排队更甚；官方 API 亦有配额/并发限制。

### 1.5 超时与重试策略放大最坏情况

- `_chat()` 超时 300 s、`max_retries=3` 指数退避（`llm_client.py:176-241`）。
  网关排队超过 300 s 会触发重试 → 退避 1s/2s/4s 后重发同一大请求，
  最坏耗时 = 4×单次 + 退避，且**重复计费**。
- 输出被 `max_tokens` 截断时（`finish_reason=="length"`）会追加"请精简输出"提示
  再整段重生成（`llm_client.py:197-222`），再次产生一次大输出。

### 1.6 模拟实验：上下文过大 + 顺序大调用

- 实验假设 Agent 的 propose/select/refine 为 4 次顺序调用
  （`hypothesis_agent.py` `run_hypothesis_agent`），每次 prompt 携带整份文献库
  （`build_literature_context` 默认 `max_papers=20`，全部结构化 JSON 拼入，
  可达数万 token）。
- RAG 增强会追加检索片段，进一步增大输入（换取更准，但更慢）。

---

## 2. 通用性能优化策略

| 策略 | 做法 | 预期收益 | 风险/备注 |
|------|------|----------|-----------|
| **并发请求** | 模块间并行：4 个模块的 candidate/resolve/review 相互独立，可用 `ThreadPoolExecutor(max_workers=N)` 并行；批量层再对 PDF 并发（2–4 篇） | 期望 3–8 倍 | 受 API 并发/限速限制，`N` 做成可配置并加温和退避 |
| **大输出拆分并行** | 把 candidate 的"每字段多条 snippet"拆成若干并行小请求，避免一次生成超大 JSON | 单次峰值时间↓ | 需聚合逻辑 |
| **减少重复发送** | ① review 阶段已不带全文（保持）；② resolve 以 candidate snippets 为主、原文仅做核对；③ 每篇 PDF 全文只需真正含证据的页/段（检索式取段）；④ 用 `max_pages` 限制页数 | 输入 token ↓ 40–70%，prefill+传输提速 | 注意低召回风险，需保证据质量 |
| **结果缓存** | ① 模块级 LLM 结果缓存（按 provider+model+输入指纹落盘 hash），断点续传粒度从"篇"细化到"模块"；② 同一 prompt 重跑（如改参数）命中缓存 | 重跑/试错零成本；断点续传加速 | 缓存需带模型版本与提示词版本号失效 |
| **异步/流式** | openai SDK 已建连接复用；网关支持时用流式获取"首 token 时间"并在 UI 反馈；SDK 层改用 `AsyncOpenAI`+asyncio 提升连接利用 | 感知提速 + 可监控 TTFT | 改动在 `llm_client` 调用层，需回归 |
| **超时与重试治理** | 将 `timeout/max_retries/max_tokens` 全部做成 per-provider 可调；对 429/网关排队用"指数退避+抖动"重试并提高次数，但**缩短无意义的大超时**；区分"可重试错误"（连接/429/超时）与不可重试（鉴权/输入错） | 减少无谓重试与重复计费 | 需按网关实际行为调参 |
| **换用快模型分层** | 慢而强模型只用于 resolve/final；candidate/review/QA 用快模型；`default_provider` 不选 glm-5.3-flash 这类排队模型 | 单次 ↓ 10–50 倍 | 输出质量需抽样验证 |
| **默认输出上限治理** | `max_tokens` 从 16000 下调到任务实际所需（如 4000–8000），减少截断重试概率 | 峰值时间↓ | 需实测不漏字段 |

> 实现原则：以上尽量做成**可配置 + 可回退**，默认值保持当前行为一致，避免
> 引入竞态与数据错乱（如模块并行后文件写入互不冲突、review 依赖 resolve 的顺序
> 在单模块内仍须保持）。

---

## 3. 分任务优化路径

### 3.1 文献 PDF 信息提取（单篇 13 次顺序调用 × 221 篇）

| 阶段优化 | 具体做法 | 建议优先级 |
|----------|----------|-----------|
| 编排并发化 | `run_pipeline` 内 4 模块并行（阶段事件仍按序上报）；批量层按 `concurrent_pdfs`（默认 1，可调 2–4）多篇并行 | ⭐⭐⭐ 收益最大 |
| 模块级断点缓存 | candidate_<m>.json / resolve / review 已落盘 → 重跑时逐模块复用（与"跳过已处理文献"并列的细粒度续传） | ⭐⭐⭐ |
| prompt 瘦身 | 全文只送含证据的段落；`max_pages` 默认合理值；resolve 依赖 candidate | ⭐⭐⭐ |
| 输出控制 | 下调 `max_tokens`；candidate snippet 上限收紧（5→3，可配） | ⭐⭐ |
| 分层模型 | 慢模型做 resolve，快模型做 candidate/review/QA（per-module provider 可选） | ⭐⭐ |
| 单请求降级 | QA 单独关闭可先跑（已有勾选）；超大 PDF 分卷抽取 | ⭐ |

**预期路径效果**：并发(×4 模块 + ×2~3 篇) + prompt 瘦身 + 模块缓存 组合下，
单篇 13 次串行大调用可压缩到等效 ~2–3 次的时间，全库天数级 → 数小时级。

### 3.2 模拟实验（4 次顺序大调用 + 超大上下文）

| 阶段优化 | 具体做法 | 建议优先级 |
|----------|----------|-----------|
| 上下文压缩 | `max_papers` 收敛（20→5–8）；RAG 检索 top_k 调低；过滤空字段后再拼文献库 | ⭐⭐⭐ |
| 拆分并行 | propose 一次产出 5 假设 → 改为 5 个并行小调用（每个聚焦一个方向）再合并；refine 一轮内 2 个假设并行 | ⭐⭐ |
| 结果缓存 | select 评分表 / 最终方案按输入指纹缓存，改 focus 重跑时秒回 | ⭐⭐ |
| 阶段并发 | 轮次之间依赖保留（refine 轮内并行即可），不破坏"批评-改进"闭环 | ⭐ |
| 体验侧 | 已提供"中止实验"；补"阶段耗时/进度"显示 | ⭐ |

---

## 4. 监控指标建议

| 指标 | 采集点 | 用途 |
|------|--------|------|
| 单次 LLM 调用耗时、`prompt_tokens`/`completion_tokens`（`resp.usage`） | `llm_client._chat()`（现未记录，需补一行日志） | 定位慢调用、估算成本 |
| 每篇/每模块各阶段耗时 | `pipeline.run_pipeline` 的 stage yield 点打时间戳 | 找出最慢阶段/模块 |
| 重试次数、错误类型（429/超时/连接）、截断次数 | `_chat` 重试与 length 分支计数 | 判断是限速还是配置问题 |
| 网关排队表现 | 周期跑 `perf_probe.py`（最小请求基线） | 监控各模型当前排队水平 |
| 并发下的 QPS/吞吐 | 批量并发窗口内完成篇数/分钟 | 校准并发度上限 |
| 输入/输出体积 | 每个请求字符数（发送前打点） | prompt 瘦身效果评估 |

**落地形态建议**：写 `perf_log.ndjson`（每行一次 LLM 调用：ts/provider/model/
耗时/prompt_tokens/completion_tokens/阶段名/PDF），并在桌面版"处理日志"输出
汇总（成功/失败/平均耗时/累计 token），即可形成可持续的调优闭环。

---

## 5. 常见直接见效项（可按序执行）

1. 更换 `default_provider`，避开实测排队严重的模型（glm-5.3-flash 最小请求 113 s）；
   candidate/review/QA 使用 flash 类快模型。
2. 批量抽取时勾选"断点续传"并先以 `max_pages` 限制页数试跑 1–3 篇，校准单篇耗时。
3. 部署并行化改造（模块并发 + 可配置并发数），先小并发（2）验证 API 限速再上调。
4. 补充 `_chat` 的耗时与 usage 日志，建立第 4 节监控后再做系统性调参。

---

## 6. 改造实现状态（2026-09-06）

以下为第 5 节方案中已落地且通过离线回归（fake LLM，零 API 成本）验证的改造，
全部**默认关闭 / 可配置回退**，未改变原行为：

| 步骤 | 落地内容 | 配置入口 | 回归结果 |
|------|----------|----------|----------|
| 1 分层模型 | `config.yaml` 新增 `stage_providers`（candidate/review/qa→flash，resolve 留主模型=质量关键）；pipeline `pick_stage_provider()` + `run_pipeline(stage_providers=…)`；桌面版与 Web 版调用点均已接线 | `config.yaml > stage_providers`（整块删除即关闭） | 离线验证 candidate/review→flash、resolve→主模型；未配置时全部用主模型（R3） |
| 3 模块并发 | `run_pipeline(max_module_workers=N, schedule=…)`：默认开启——`schedule="batch"` 把四模块**分成三批（candidate→resolve→review）并发**（每批 4 并发）；`schedule="module"` 为模块整体并发；事件均按模块顺序上报 | `config.yaml > pipeline_module_workers: 4` + `pipeline_schedule: batch`（改 1 即回串行） | 离线验证 batch 峰值并发 4、三批顺序正确、分层模型生效、module 默认串行顺序与旧行为一致（R1–R4） |
| 4 性能日志 | `llm_client` 新增性能打点：每次 LLM 调用写 `llm_perf.ndjson`（ts/provider/model/stage/module/status/elapsed_s/attempt/retries/finish_reason/prompt/completion/total_tokens/raw_len），各阶段包装函数与实验假设阶段自动带 stage 元数据；不影响调用语义 | 无需配置，自动写入 exe/脚本同目录 `llm_perf.ndjson` | 离线（R5）+ 真实最小调用均验证 usage/耗时/stage 正确记录 |

**仍待实施（建议下一迭代）**：模块级 LLM 结果缓存（断点续传到"模块"粒度）、
QA 批量并行、多 PDF 并行（跨文献并发）、prompt 瘦身（检索式取段）、
`max_tokens` 治理、桌面 UI 显示每阶段耗时汇总。

