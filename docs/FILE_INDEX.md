# 文件索引

> 本文档对项目目录结构、主要文件及其作用进行说明。

---

## 1. 顶层目录结构

```
d:\PycharmProjects\SWNT agent-107\
│
├── agent/                          # 应用主目录（Python 后端 + 前端静态文件）
├── CNT Growth pdfs(all kind)/     # CNT 生长相关 PDF 论文库（168 篇）
├── SWNT Growth demo/              # SWNT 抽取演示输出（2 篇论文完整结果）
├── other work example/            # 扩展 Schema 示例（Cu-ZSM-5 催化剂体系）
├── SWNT_schema.json               # 主 Schema 文件（SWNT 合成数据结构定义）
├── SWNT-schema.txt                # Schema 的纯文本说明（人工编写）
└── docs/                          # 项目文档（本目录）
```

---

## 2. `agent/` 目录 — 应用主目录

```
agent/
├── app.py              # FastAPI 后端入口，定义所有 API 端点
├── pipeline.py         # 三阶段流水线编排器
├── hypothesis_agent.py # 实验假设 Agent（提出→筛选→迭代优化，支持 RAG 增强）
├── rag_retriever.py    # RAG 检索模块（BM25 索引 + 检索 + 上下文构建）
├── llm_client.py       # LLM 调用与结构化 JSON 解析（含截断修复/自愈重试/性能日志）
├── ocr_client.py       # OCR 预处理模块（OpenAI 协议，PDF 逐页转文本）
├── pdf_extractor.py    # PDF 文本/图像抽取（PyMuPDF）
├── schema_loader.py    # Schema 加载、字段说明文本生成与轻量结构校验
├── runtime_config.py   # 共享配置加载与派生解析（Web/桌面/脚本共用）
├── io_utils.py         # 原子写工具（防中断截断文件）
├── validators.py       # 领域确定性校验（手性金属性/百分比/直径区间）
├── tests/              # unittest 回归测试（JSON/校验/流水线 mock/API 冒烟）
├── run_exe.py          # Web 版 exe 启动入口（资源准备 + 启动服务 + 自动开浏览器）
├── config.example.yaml # 配置模板（脱敏，可安全入库/分发）
├── desktop_app.py      # 桌面版原生 Tkinter GUI（模型/页数/批量/模拟实验窗口）
├── run_desktop.py      # 桌面版 exe 启动入口（资源准备 + 启动 GUI）
├── build_exe.py        # exe 打包脚本（PyInstaller，Web 版/桌面版 × onefile/onedir）
├── config.yaml         # 应用配置（LLM 提供方、Schema 路径等）
├── requirements.txt    # Python 依赖清单
├── static/
│   └── index.html      # Web 前端单页应用
├── dist/               # 打包产物（SWNT-Agent.exe / SWNT-Agent-Desktop.exe）
└── build/              # PyInstaller 中间产物（可删除）
```

### 2.1 `app.py` — FastAPI 后端入口

**路径**：`agent/app.py`

**职责**：
- 创建 FastAPI 应用实例
- 加载 `config.yaml` 配置与 `SWNT_schema.json`
- 定义所有 HTTP API 端点
- 提供 Web 前端静态文件服务

**关键组件**：

| 组件 | 行号范围 | 说明 |
|------|----------|------|
| 配置加载 | 29–38 | 读取 `config.yaml`，加载 Schema，生成 `SCHEMA_TEXT` |
| `ExtractRequest` | 44–47 | 单篇抽取请求模型 |
| `BatchRequest` | 50–57 | 批量处理请求模型 |
| `PipelineRequest` | 59–65 | 三阶段流水线请求模型 |
| `QARequest` | 67–73 | QA 生成请求模型 |
| `HypothesisRequest` | 75–96 | 实验假设 Agent 请求模型（literature_dir 或显式文件列表，含 RAG 参数） |
| `RagSearchRequest` | 99–110 | RAG 检索请求模型 |
| `_extract_one()` | 113–120 | 单篇抽取内部函数（根据 modal 选择 text/vision） |
| `GET /` | 123–128 | 返回前端 HTML |
| `GET /api/configs` | 131–140 | 返回 LLM 提供方列表 |
| `GET /api/schema` | 143–145 | 返回当前 Schema |
| `POST /api/extract` | 148–160 | 按路径单篇抽取（单次模式） |
| `POST /api/extract_upload` | 163–186 | 上传文件单篇抽取 |
| `POST /api/extract_pipeline` | 188–229 | 按路径单篇三阶段流水线 |
| `POST /api/extract_batch` | 231–311 | 批量处理（NDJSON 流） |
| `_find_sibling_extract()` | 313–330 | 按同名规则查找该 PDF 已生成的结构化抽取结果（深度受限） |
| `_load_sibling_extract()` | 332–343 | 加载同名抽取结果，供单篇 QA 生成复用；失败返回 (None, None) |
| `POST /api/generate_qa` | 345–387 | 按路径生成 QA 数据集（自动复用同名抽取结果，启用催化剂→性质映射） |
| `POST /api/generate_qa_upload` | 389–423 | 上传文件生成 QA |
| `POST /api/hypothesis/run` | 425–513 | 实验假设 Agent（提出 5 个 → 筛选 2 个 → 迭代优化，可选 RAG 增强） |
| `POST /api/rag/search` | 515–567 | RAG 检索（BM25，可持久化索引） |
| `_select_provider()` | 569–580 | 按名称选择 LLM 提供方配置 |
| `__main__` | 614–616 | 启动 Uvicorn 服务（127.0.0.1:8002） |

### 2.2 `pipeline.py` — 三阶段流水线编排器

**路径**：`agent/pipeline.py`

**职责**：
- 对单个 PDF 执行 candidate → resolve → review 三阶段流水线
- 按"每篇一个文件夹"落盘各阶段输出
- 按 SWNT morphology 自动分类
- 可选追加 QA 数据集生成阶段

**关键组件**：

| 组件 | 行号范围 | 说明 |
|------|----------|------|
| `_safe_title()` | 32–46 | 从 PDF 文件名生成安全文件夹名（截断+哈希） |
| `_write()` | 49–51 | UTF-8 写文件工具函数 |
| `MORPHOLOGY_CATEGORIES` | 54–59 | 四类形貌分类关键词映射 |
| `_morphology_category()` | 62–78 | 从抽取结果判断形貌分类 |
| `_classify_by_morphology()` | 81–89 | 复制结果到分类文件夹 |
| `pick_stage_provider()` | 92–104 | 分层模型选择（性能优化）：candidate/review/qa 可映射快模型，未配置回退主模型 |
| `_run_module()` | 106–132 | 单模块 candidate→resolve→review（模块内顺序），供串行/并发复用 |
| `run_pipeline()` | 134–168 | 主函数：生成器事件流；支持 `stage_providers`（分层）与 `max_module_workers`（模块并发，默认 1=串行与原行为一致） |

**输出文件结构**（每篇 PDF）：

```
<output_base>/<title>/
├── schema.json
├── candidate_<module>.json + .raw.txt    # 每个模块一组
├── resolve_<module>.raw.txt
├── review_<module>.raw.txt
├── <title>_extract.json                  # 最终合并结果
├── <title>_qa.json + .raw.txt            # QA 数据集（可选，含 grounded 标记）
└── _manifest.json                        # 运行清单（schema 哈希/模型/PDF 指纹，用于断点续传）
```

### 2.3 `llm_client.py` — LLM 调用与 JSON 解析

**路径**：`agent/llm_client.py`

**职责**：
- 封装 OpenAI 兼容 API 调用
- 提供单次抽取与三阶段流水线两套函数
- JSON 解析、截断修复、自动重试
- QA 数据集生成

**关键组件**：

| 组件 | 行号范围 | 说明 |
|------|----------|------|
| `_CLIENT_CACHE` | 16–17 | 客户端实例缓存字典 |
| `_get_client()` | 19–30 | 获取/创建缓存的 OpenAI 客户端 |
| `set_perf_meta()` | 36–42 | 性能日志：为当前线程下一次调用设置阶段/模块元数据 |
| `_consume_perf_meta()` | 44–52 | 取走并清空调用点元数据 |
| `_perf_write()` | 54–66 | 把调用记录追加到 `llm_perf.ndjson`（耗时/usage/重试） |
| `SINGLE_SYSTEM_PROMPT` | 79–97 | 单次抽取系统提示词 |
| `_build_paper_content()` | 99–113 | 将 PDF 内容组装为多模态 content 列表 |
| `_repair_truncated_json()` | 115–203 | 修复被 max_tokens 截断的 JSON |
| `_chat()` | 206–324 | 底层调用：重试、截断修复、JSON 解析；内置性能打点（status/elapsed/usage/attempt） |
| `call_llm()` | 326–336 | 单次整篇抽取 |
| `CANDIDATE_SYSTEM` / `RESOLVE_SYSTEM` / `REVIEW_SYSTEM` | 338–366 | 三阶段系统提示词 |
| `extract_candidate()` | 366–379 | 阶段1：候选证据抽取（附 stage/module 元数据） |
| `resolve_module()` | 381–398 | 阶段2：结构化解析 |
| `review_module()` | 400–415 | 阶段3：审核 |
| `apply_review()` | 417–424 | 根据 review 结果决定最终数据 |
| `parse_json()` / `parse_json_array()` | 426–451 | JSON 对象/数组提取 |
| `QA_SYSTEM_PROMPT` | 601–664 | QA 生成系统提示词（含强制模式 3：催化剂 → 手性 / 直径 / 密度映射） |
| `_PROPERTY_QA_SPECS` | 666–701 | 手性 / 直径 / 密度三类映射 QA 的字段、关键词与问句模板 |
| `_fmt_field_value()` / `_get_structured_field()` | 703–721 | 结构化字段读取与格式化（模块内取值，顶层兜底） |
| `_catalyst_descriptor()` | 723–746 | 由 catalyst_property / support_material / synthesis_process 拼出催化剂描述 |
| `_has_property_qa()` | 748–759 | 判断已有 QA 是否已覆盖某性质映射（category 或"性质词+catalyst"命中） |
| `_mapping_qa_from_spec()` | 761–782 | 按 spec 由结构化数据构造单条映射 QA（缺字段返回 None） |
| `_augment_property_mapping_qa()` | 784–798 | 兜底补齐 LLM 遗漏的映射 QA（数值全部来自结构化字段，不虚构；受 num_pairs 上限约束） |
| `generate_qa_dataset()` | 800–864 | 生成问答对（结构化数据为核心 + 全文补充；含映射 QA 与兜底） |

### 2.4 `hypothesis_agent.py` — 实验假设 Agent

**路径**：`agent/hypothesis_agent.py`

**职责**：与前序 Agent 协同工作，消费三阶段流水线产出的结构化抽取结果（`<title>_extract.json`）与 QA 数据集（`<title>_qa.json`），执行"提出假设 → 筛选假设 → 迭代优化"三步闭环，产出可实验验证的科学假设。

**关键组件**：

| 组件 | 行号范围 | 说明 |
|------|----------|------|
| `DEFAULT_NUM_HYPOTHESES` / `DEFAULT_TOP_K` / `DEFAULT_REFINE_ROUNDS` | 29–31 | 默认参数：每轮 5 个假设 / 筛选 2 个 / 迭代 2 轮 |
| `load_literature_files()` | 41–69 | 加载 extract/QA JSON 文件，单个失败自动跳过 |
| `collect_literature()` | 72–83 | 扫描目录收集 `*_extract.json` 与 `*_qa.json` |
| `build_literature_context()` | 86–133 | 把结构化数据 + QA 问答对拼装为文献证据上下文 |
| `DEFAULT_RAG_FOCUS_QUERY` | 139–143 | RAG 增强模式下 propose 阶段的默认检索主题 |
| `_rag_block_for_hypotheses()` | 145–163 | 按每条假设分别检索 RAG 证据并合并为提示词块 |
| `PROPOSE_SYSTEM` | 167–189 | 假设提出阶段系统提示词 |
| `propose_hypotheses()` | 191–217 | 阶段1：提出 N 个实验假设（可选 `rag_index` 检索增强） |
| `_normalize_hypothesis()` | 219–237 | 规范化单条假设记录 |
| `SELECT_SYSTEM` | 241–257 | 假设筛选阶段系统提示词（四维评分） |
| `select_top_hypotheses()` | 259–317 | 阶段2：多维度评分并筛选 Top-K（可选 RAG 证据支撑评分） |
| `REFINE_SYSTEM` | 321–341 | 假设迭代优化阶段系统提示词（批评-改进循环） |
| `refine_hypotheses()` | 343–381 | 阶段3：迭代优化（可选 RAG 证据支撑批评与改进） |
| `_normalize_refined()` | 383–393 | 规范化迭代优化后的假设记录 |
| `run_hypothesis_agent()` | 397–485 | 编排器：生成器事件流，可选 RAG 增强（含检索日志落盘） |

**三步闭环流程**：

```
文献知识库（extract.json + qa.json）
        ↓
阶段1: propose — 每轮提出 5 个可实验验证的假设
       （假设/动机/实验设计/预期结果/预测指标/文献证据/风险）
        ↓
阶段2: select — 四维评分（新颖性/可行性/影响力/证据支撑，各 0-10 分）
       筛选出总得分最高的 2 个假设（含评分依据）
        ↓
阶段3: refine — 对 2 个假设执行批评-改进迭代（默认 2 轮）
       每轮输出：批评意见 / 改进说明 / 证伪标准 / 备选设计
       上一轮结果作为下一轮输入，形成迭代闭环
        ↓
hypotheses_final.json（最终优化后的 2 个假设）
```

**RAG 检索增强（可选）**：三个阶段函数与 `run_hypothesis_agent()` 均接受可选
参数 `rag_index`（默认 `None`，行为与无 RAG 时完全一致）。启用后：
- propose 阶段按 `focus_query`（或默认主题）检索最相关文献证据拼入提示词
- select / refine 阶段按每条假设内容分别检索证据，支撑评分与批评-改进
- 检索日志落盘为 `rag_retrieval_log.json`（记录各阶段查询与命中单元）

**输出文件结构**：

```
<output_dir>/hypothesis_agent/
├── hypotheses_proposed.json + .raw.txt          # 5 个初始假设
├── hypotheses_selected.json + .raw.txt          # 筛选出的 2 个 + 评分依据
├── hypotheses_refined_round1.json + .raw.txt    # 第 1 轮迭代优化
├── hypotheses_refined_round2.json + .raw.txt    # 第 2 轮迭代优化
├── rag_retrieval_log.json                       # RAG 检索日志（启用 RAG 时生成）
└── hypotheses_final.json                        # 最终结果（选中项 + 优化后假设）
```

### 2.5 `rag_retriever.py` — RAG 检索模块

**路径**：`agent/rag_retriever.py`

**职责**：把前序 Agent 产出的结构化抽取结果（`<title>_extract.json`）与 QA 数据集（`<title>_qa.json`）构建为可检索的知识库（BM25 索引），支持关键词检索，并为实验假设 Agent 提供证据检索增强（RAG）。

**知识单元粒度**：

| 数据来源 | 粒度 | 说明 |
|----------|------|------|
| 结构化抽取结果 | 每个顶层模块一个单元 | 如 `catalyst_property` / `synthesis_process` / `swnt_property` |
| QA 数据集 | 每条问答对一个单元 | 含 category、question、answer、evidence 原文 |

**关键组件**：

| 组件 | 行号范围 | 说明 |
|------|----------|------|
| `_tokenize()` | 29–31 | 简易分词（小写化 + 字母数字串提取） |
| `_units_from_extracts()` | 34–49 | 结构化数据按顶层模块拆分为检索单元 |
| `_units_from_qa_sets()` | 51–70 | QA 问答对按条拆分为检索单元 |
| `RagIndex` | 72–149 | BM25 索引类（k1=1.5, b=0.75） |
| `RagIndex.search()` | 106–129 | BM25 检索，返回附加 rank/score 的单元列表 |
| `RagIndex.save()` / `load()` | 131–149 | 索引持久化为 JSON / 从文件加载（统计量重建） |
| `build_rag_index()` | 151–159 | 从已加载的文献数据构建索引 |
| `build_rag_index_from_dir()` | 161–193 | 扫描目录收集 `*_extract.json` / `*_qa.json` 并构建索引 |
| `format_rag_results()` | 195–203 | 检索结果格式化为可拼入提示词的文本 |
| `build_rag_context()` | 206–213 | 检索结果转为 LLM 多模态 content 块列表 |

**与其他模块的协同**：

```
三阶段流水线（extract.json）──┐
                              ├─→ RAG 索引（BM25）─→ /api/rag/search（独立检索）
QA Agent（qa.json）───────────┘         │
                                       └─→ 实验假设 Agent（rag_index 可选参数）
                                           propose / select / refine 三阶段
                                           自动检索相关证据增强提示词
```

**检索算法**：BM25（纯 Python 实现，无额外依赖），公式参数 k1=1.5、b=0.75，IDF 采用平滑变体。索引持久化只保存单元列表，加载时重建词频与 IDF 统计量。

### 2.6 `pdf_extractor.py` — PDF 处理

**路径**：`agent/pdf_extractor.py`

**职责**：使用 PyMuPDF 从 PDF 抽取文本或渲染图像

| 函数 | 行号 | 说明 |
|------|------|------|
| `extract_text()` | 6–16 | 按页提取纯文本，返回 `[{'page': int, 'text': str}, ...]` |
| `render_page_images()` | 19–33 | 按页渲染 PNG（默认 150 DPI），转 base64，返回 `[{'page': int, 'b64': str}, ...]` |

### 2.7 `schema_loader.py` — Schema 处理

**路径**：`agent/schema_loader.py`

**职责**：加载 JSON Schema 并转为可拼入 LLM 提示词的字段说明文本

| 函数 | 行号 | 说明 |
|------|------|------|
| `load_schema()` | 6–9 | 从 JSON 文件加载 Schema |
| `describe_schema()` | 12–49 | 递归将 Schema 节点转为带缩进的字段说明文本 |
| `top_level_modules()` | 52–63 | 返回 `{模块名: 模块节点}` 字典 |

### 2.8 `config.yaml` — 应用配置

**路径**：`agent/config.yaml`

**内容**：

| 配置项 | 说明 |
|--------|------|
| `schema_path` | Schema 文件路径（相对于配置文件目录），当前为 `../SWNT_schema.json` |
| `default_provider` | 默认 LLM 提供方名称 |
| `llm_providers` | LLM 提供方列表（9 个预配置） |
| `stage_providers` | 分层模型（性能）：candidate/review/qa 可指向快模型，resolve 留主模型；省略即回退 |
| `pipeline_module_workers` | 模块并发线程数（默认 4；改 1 回串行） |
| `pipeline_schedule` | 并发调度：`batch`=三批(candidate→resolve→review)并发；`module`=模块整体并发 |
| `ocr` | OCR 预处理（可选）：enabled/base_url/api_key/model/dpi/max_pages 等，启用后先 OCR 再抽取 |

**预配置的 LLM 提供方**：

| 名称 | 模型 | 模式 |
|------|------|------|
| deepseek-v4-pro (USTC 107) | deepseek-v4-pro | text |
| deepseek-v4-flash (USTC 107) | deepseek-v4-flash | text |
| deepseek-v4-flash-ascend (USTC 107) | deepseek-v4-flash-ascend | text |
| deepseek-v4-flash-ascend1 (USTC 107) | deepseek-v4-flash-ascend1 | text |
| qwen3.8-reasoner (USTC 107) | qwen3.8-reasoner | vision |
| qwen3.8-chat (USTC 107) | qwen3.8-chat | vision |
| glm-5.3-flash (USTC 107) | glm-5.3-flash | vision |
| glm-5.2-107 (USTC 107) | glm-5.2-107 | text |
| ollama-local | qwen2.5:7b | text |

所有 USTC 提供方使用同一 `base_url`（`https://api.llm.ustc.edu.cn/v1`）和同一 `api_key`。

### 2.9 `requirements.txt` — Python 依赖

**路径**：`agent/requirements.txt`

```
fastapi>=0.110
uvicorn[standard]>=0.27
openai>=1.12
PyMuPDF>=1.24
PyYAML>=6.0
python-multipart>=0.0.9
```

### 2.10 `static/index.html` — Web 前端

**路径**：`agent/static/index.html`

**职责**：单页应用，提供完整的用户交互界面

**主要功能区域**：

| 区域 | 说明 |
|------|------|
| 区域 1：选择文献与模型 | LLM 提供方下拉选择、最大页数输入、PDF 路径输入/文件上传、三阶段流水线开关、QA 生成按钮 |
| 区域 2：批量遍历文件夹 | 文件夹路径输入、输出目录、递归选项、同时生成 QA 选项、开始/中断按钮、实时进度 |
| 区域 3：结构化结果 | JSON 树视图（可折叠）+ 原始 LLM 输出、复制/下载 JSON |
| 区域 4：问答对数据集 | 卡片式 QA 列表，显示分类/问题/答案/证据 |
| Schema 查看 | 可折叠区域，显示当前生效的 schema JSON |

**前端 JavaScript 主要函数**：

| 函数 | 说明 |
|------|------|
| `loadConfigs()` | 加载 LLM 配置列表 |
| `extractByPath()` / `extractByUpload()` | 单篇抽取（路径/上传） |
| `runExtract()` | 执行抽取请求并展示结果 |
| `showResult()` | 渲染 JSON 树视图 |
| `buildTree()` | 递归构建可折叠 JSON 树 |
| `generateQaByPath()` / `generateQaByUpload()` | QA 数据集生成 |
| `runQA()` / `showQAResult()` | 执行 QA 请求并展示 |
| `runBatch()` / `stopBatch()` | 批量处理启动/中断 |
| `readBatchStream()` | 解析 NDJSON 流，实时更新进度 |
| `addBatchRow()` / `updateBatchStage()` / `finishBatchRow()` | 批量处理列表行管理 |

### 2.11 `run_exe.py` / `build_exe.py` — exe 打包与启动

**路径**：`agent/run_exe.py`、`agent/build_exe.py`

**职责**：将项目打包为无需 Python 环境即可双击运行的独立 exe（PyInstaller），
现有 `app.py` 及其他模块零修改，全部功能保持一致。

**`run_exe.py`（exe 启动入口）关键组件**：

| 组件 | 行号范围 | 说明 |
|------|----------|------|
| `_write_redacted_config()` | 28–53 | 把内置 config.yaml 脱敏（api_key → `YOUR_API_KEY_HERE`）后写成 `config.example.yaml` 模板，**绝不向磁盘写出真实密钥** |
| `_prepare_resources()` | 56–117 | frozen 模式下把 config/schema 放到 app.py 期望路径；配置优先级：`SWNT_CONFIG` 环境变量 → exe 同目录 `config.yaml` → 内置配置 |
| `_port_in_use()` | 70–75 | 端口占用检测（8002 被占时友好提示） |
| `_open_browser_when_ready()` | 77–91 | 后台轮询服务就绪后自动打开浏览器（最长 90 秒） |
| `main()` | 93–116 | freeze_support → 资源准备 → 启动 Uvicorn（loop=asyncio / http=h11，避免 frozen 模式动态导入失败） |

**`build_exe.py`（打包脚本）关键组件**：

| 组件 | 行号范围 | 说明 |
|------|----------|------|
| `EXCLUDES` | 31–35 | 排除无关大模块（tkinter/matplotlib 等），控制体积 |
| `_ensure_pyinstaller()` | 37–46 | PyInstaller 缺失时自动安装 |
| `build()` | 48–99 | 组装 PyInstaller 参数并执行（数据文件/uvicorn 子模块收集/排除项） |

**打包内容**：`run_exe.py`（入口）+ 全部 Python 依赖 + `static/index.html` +
`config.yaml` + `SWNT_schema.json`。产物：`dist/SWNT-Agent.exe`（onefile，约 31 MB）。

**体积与启动速度**：onefile 单文件分发最简、首次启动需解压（3–10 秒）；
`--mode onedir` 启动快 2–5 倍但需整文件夹分发。详见 `EXECUTION_RULES.md` 3.2 节。

### 2.12 `desktop_app.py` / `run_desktop.py` — 桌面版（导航式四页面原生 GUI）

**路径**：`agent/desktop_app.py`、`agent/run_desktop.py`

**职责**：原生 Tkinter 桌面界面（非网页），**导航式四页面布局 + 蓝白视觉规范**，
复用现有模块（pipeline / hypothesis_agent / rag_retriever / llm_client），
不修改任何非 UI 代码。打包为 `SWNT-Agent-Desktop.exe` 后双击直接运行。

**界面结构**（标题栏 + 导航栏 + 四页面 + 状态栏）：

```
┌──────────────────────────────────────────────┐
│ 标题栏（主色 #1F6FC4 底白字）                   │
├──────────────────────────────────────────────┤
│ 导航栏：文件处理 | JSON 列表 | 实验假设 | 文献对话│
│         （选中高亮，同一时刻只显示一个页面）      │
├──────────────────────────────────────────────┤
│ 主内容区（卡片式容器，1px 边框 #D9E2EC）        │
│  · 文件处理页：模型/最大页数/文件夹/输出目录/     │
│    递归/QA/续传复选框/开始·停止·刷新/处理日志     │
│  · JSON 列表页：文件列表 + 索引表格             │
│    （名称/字段 · 值/内容 · 类型）               │
│  · 实验假设页：RAG 复选框/流程说明/假设输入框/    │
│    运行模拟实验/结果展示                        │
│  · 文献对话页：RAG 问答（气泡消息历史/输入框/    │
│    发送/清空/刷新知识库，回车发送，引用来源标注，│
│    提取更新后知识库自动重建）                    │
├──────────────────────────────────────────────┤
│ 状态栏（进度条 + 状态文字）                      │
└──────────────────────────────────────────────┘
```

**视觉规范**：主色 `#1F6FC4` / 窗口背景 `#F5F7FA` / 卡片 `#FFFFFF` / 边框 `#D9E2EC` /
主文字 `#1F2937` / 次文字 `#6B7280`；表头深蓝底白字；间距 8/12/16px 网格；
按钮分级——主操作（开始批量处理/发送/运行模拟实验）主色实底白字、次操作
（浏览/刷新/清空/停止）白底主色描边、禁用态灰色，均为圆角样式；
复选框为标准勾选型（未勾选=空框，勾选=框内"✓"，无 ✖/☒ 符号）。

**`desktop_app.py` 关键组件**：

| 组件 | 行号范围 | 说明 |
|------|----------|------|
| 视觉规范常量 | 40–78 | 配色/字体定义；`CHAT_SYSTEM_PROMPT`（文献对话系统提示词） |
| 高 DPI 适配 | 81–123 | `UI_SCALE` 全局、`_set_dpi_awareness()`（Windows DPI 感知，避免位图拉伸发虚）、`_apply_dpi_scaling()`（按实际 DPI 设 tk 缩放 + 像素级控件缩放） |
| `make_card()` | 127–136 | 卡片式容器（1px 边框 + 内边距 + 可选标题） |
| `BlueCheck` | 139–171 | 标准勾选型复选框（空框 / 主色底白"✓"；方框边长随 `UI_SCALE` 缩放） |
| `RoundedButton` | 174–248 | 圆角按钮（画布尺寸随 DPI 缩放）：primary/secondary/禁用灰 |
| `NavButton` | 251–266 | 导航选项按钮（内边距随 DPI 缩放，选中主色底白字高亮） |
| `DesktopApp._init_style()` | 314–343 | ttk 全局样式（表头深蓝底白字、行高随 DPI 缩放、主色进度条） |
| `DesktopApp._build_page_files()` | 409–489 | 文件处理页（模型/页数/文件夹/输出目录/递归·QA·续传复选框/按钮/日志） |
| `DesktopApp._build_page_json()` | 491–527 | JSON 列表页（文件列表 + 索引表格） |
| `DesktopApp._build_page_hypothesis()` | 529–573 | 实验假设页（RAG 复选框/流程说明/假设输入框/运行/结果） |
| `DesktopApp._build_page_chat()` | 575–628 | 文献对话页（气泡历史/输入框/发送/清空/刷新知识库，回车发送） |
| `DesktopApp._switch_page()` | 630–650 | 导航切换（单页面显示 + 联动刷新/文献库状态） |
| `DesktopApp._literature_dir()` | 652–664 | 文献目录解析优先级：显式「输出目录」输入框 > 上次批量记忆 `out_dir` > PDF 文件夹 |
| `DesktopApp._settings_path()` / `_load_settings()` / `_save_settings()` / `_on_close()` | 680–726 | 设置持久化（`desktop_settings.json` 便携存储），重启后恢复文件夹/输出目录，修复"文献库未设置" |
| `DesktopApp._on_fields_changed()` | 728–736 | 文件夹/输出目录输入变化时实时刷新两页面的文献库状态提示 |
| `DesktopApp._log_startup_config()` | 763–782 | 启动日志：标明生效的 config.yaml 来源（exe 同目录覆盖/内置打包）与模型数量，便于排查模型下拉未更新 |
| `DesktopApp._check_literature_dir()` | 738–760 | 文献目录五类诊断：未设置 / 目录不存在 / 无读取权限 / 无抽取数据 / 正常 |
| `DesktopApp._refresh_json_list()` / `_on_json_select()` / `_render_json_node()` | 870–957 | JSON 列表扫描 / 点击加载 / 树形表格渲染 |
| `DesktopApp._start_batch()` | 959–998 | 输出目录创建+写权限检查；**批量启动即记录 `out_dir`**（中断也保留）+ 保存设置 |
| `DesktopApp._already_done()` | 1005–1020 | 断点续传判定：`<out_dir>/<title>/<title>_extract.json`（勾选 QA 时还需 `_qa.json`）存在即视为已处理，可跳过 |
| `DesktopApp._batch_worker()` | 1022–1076 | 后台线程批量三阶段流水线（支持中断；按 `resume` 跳过已处理文献，统计 成功/跳过/失败） |
| `DesktopApp._run_experiment()` / `_exp_worker()` | 1078–1125 | 实验假设：先经 `_check_literature_dir()` 精确诊断，再运行（调用处传入 `focus_query`） |
| `DesktopApp._format_plans()` | 1127–1170 | 最终 2 个优化后假设格式化 |
| `DesktopApp._chat_signature()` | 1172–1186 | 知识库指纹（文献路径+亚秒精度修改时间+大小），新增/更新/删除文献均会触发重建 |
| `DesktopApp._get_chat_index()` | 1188–1210 | 对话用 RAG 索引构建/缓存（复用 rag_retriever）：目录或指纹变化时自动重建，`force=True` 强制刷新 |
| `DesktopApp._refresh_chat_index()` / `_refresh_index_worker()` | 1212–1227 | 手动"刷新知识库"按钮 → 后台线程重建并回报单元数 |
| `DesktopApp._update_chat_index_status()` | 1229–1248 | 对话页状态标签（文献目录 + 索引单元数 + 诊断：未设置/目录不存在/无权限/无数据） |
| `DesktopApp._send_chat()` / `_chat_worker()` | 1250–1331 | 文献对话：检索片段拼上下文 → 调用 `_chat`（与模型选择同一接口），后台线程 |
| `DesktopApp._finish_chat_bubble()` | 1333–1351 | 回答气泡 + 引用来源（文件名/类型/字段）+ 未用 RAG 时注明 |
| `main()` | 1361–1365 | 启动入口：先 `_set_dpi_awareness()` → 创建 Tk → `_apply_dpi_scaling()` → 主循环 |

**`run_desktop.py` 关键组件**：

| 组件 | 行号 | 说明 |
|------|------|------|
| `_log_error()` | 17–24 | 启动失败堆栈写入 exe 同目录 `desktop_app_error.log` |
| `main()` | 26–35 | frozen 资源准备（复用 `run_exe._prepare_resources`）→ 启动 GUI |

**打包命令**：`.venv-build\Scripts\python.exe build_exe.py --desktop`
（桌面版自动 `--noconsole`，排除 FastAPI/Uvicorn，产物
`dist/SWNT-Agent-Desktop.exe`）。

### 2.13 `ocr_client.py` — OCR 预处理模块

**路径**：`agent/ocr_client.py`

**职责**：在结构化抽取之前，把 PDF 逐页通过 **OpenAI 兼容的 OCR/视觉模型** 转写为
纯文本，产出 `<title>_ocr.txt`（含页标记）与 `<title>_ocr.raw.txt`，再交给
candidate/resolve/review/QA 使用。适用于扫描版/图片版 PDF，并统一表格与公式的文本质量。

**配置**（`config.yaml` 的 `ocr` 段，显式设置入口/模型/API Key）：

```yaml
ocr:
  enabled: true              # 开启后所有 PDF 先 OCR；失败自动回退 PyMuPDF 取文
  base_url: https://api.llm.ustc.edu.cn/v1
  api_key: sk-xxxx
  model: glm-5.3-flash       # 你的 OCR / 视觉模型名
  modal: vision
  dpi: 150                   # 页面渲染分辨率
  max_pages: null            # 仅 OCR 前 N 页（null=遵循批次最大页数设置）
  timeout: 300 / max_retries: 2
```

**与流水线的协同**（`pipeline.run_pipeline(ocr_cfg=…)`）：事件流中先发
`{"module":"ocr","stage":"preprocess"}`；成功则用 OCR 文本抽取并在 done 事件标记
`ocr_used=True`；失败发 `ocr_error` 事件并回退本地文本/图像，不中断批量。

**关键组件**：

| 组件 | 行号范围 | 说明 |
|------|----------|------|
| `OCR_SYSTEM_PROMPT` | 33–46 | 忠实转写提示词（保留表格/公式、禁止省略号与总结） |
| `is_enabled()` | 48–51 | 判断 `ocr.enabled` 是否开启 |
| `build_ocr_provider()` | 53–69 | 由 `ocr` 段构造独立 provider（不依赖 `llm_providers`，校验入口/Key/模型） |
| `_page_text()` | 71–81 | 单页 OCR（复用 `_chat` 的视觉多模态、重试与性能打点，stage=ocr） |
| `ocr_pdf()` | 83–101 | 逐页 OCR，返回 `(pages_text, raw_log)` |
| `pages_to_text()` | 103–106 | 汇总为带 `--- Page N ---` 标记的纯文本（写入 `_ocr.txt`） |

---

## 3. `SWNT_schema.json` — 主 Schema 文件

**路径**：`SWNT_schema.json`

**说明**：定义 SWNT 合成文献的结构化抽取目标，包含 4 个顶层模块：

| 模块 | 说明 | 主要字段 |
|------|------|----------|
| `catalyst_property` | 催化剂信息 | `catalyst_identification`（催化剂名称）、`active_species`（活性物种数组：element/role/state） |
| `support_material` | 载体材料 | `name`、`substrate_bulk_support`、`chemical_composition` |
| `synthesis_process` | 合成工艺 | `synthesis_strategy`（如 CVD/PECVD/CoMoCAT）、`precursor_molecule_species`（碳源前驱体）、`reaction_temperature_celsius`、`inlet_gas_component`（进气组分：component_name/pressure/flowrate） |
| `swnt_property` | SWNT 性质 | `swnt_morphology`（形貌）、`swnt_diameter_nm`（**直径，nm**）、`swnt_diameter_range_nm`（**直径分布范围，nm**）、`swnt_density_tubes_per_um`（面密度）、`swnt_chirality`（手性数组：chirality_label/chirality_index_n/chirality_index_m/nanotube_type/percentage） |

每个字段含 `type`、`description`、`required`、`introduced_in_round` 等元数据。

---

## 4. `SWNT-schema.txt` — Schema 纯文本说明

**路径**：`SWNT-schema.txt`

**说明**：人工编写的 Schema 结构概要，以纯文本形式描述 4 个模块及其包含的字段。可能是 Schema 设计阶段的草案文档。

---

## 5. `CNT Growth pdfs(all kind)/` — PDF 论文库

**路径**：`CNT Growth pdfs(all kind)/`

**内容**：
- **168 篇 PDF 论文**：涵盖碳纳米管生长相关的各类研究方向（催化剂设计、手性控制、形貌调控、生长机理等）
- **2 个文本文件**：
  - `54 pdfs：CNT Growth pdfs to text.txt` — 可能是早期对 54 篇 PDF 的文本提取汇总
  - `54 pdfs：CNT Growth pdfs to text2.0.txt` — 同上的更新版本

**用途**：作为批量处理的输入论文库，可用于大规模结构化抽取。

---

## 6. `SWNT Growth demo/` — 演示输出

**路径**：`SWNT Growth demo/`

**内容**：2 篇论文的完整三阶段流水线处理结果

### 6.1 论文 1：li-et-al-2022（CoRe4 催化剂）

```
li-et-al-2022-kinetics-controlled-growth-of-metallic-single-_5a11a61e/
├── schema.json                                    # Schema 副本
├── candidate_catalyst_property.json + .raw.txt    # 候选阶段
├── candidate_support_material.json + .raw.txt
├── candidate_synthesis_process.json + .raw.txt
├── candidate_swnt_property.json + .raw.txt
├── resolve_catalyst_property.raw.txt              # 解析阶段
├── resolve_support_material.raw.txt
├── resolve_synthesis_process.raw.txt
├── resolve_swnt_property.raw.txt
├── review_catalyst_property.raw.txt               # 审核阶段
├── review_support_material.raw.txt
├── review_synthesis_process.raw.txt
├── review_swnt_property.raw.txt
├── li-et-al-2022-..._extract.json                 # 最终合并结果
├── li-et-al-2022-..._qa.json                      # QA 数据集（8 条）
└── li-et-al-2022-..._qa.raw.txt
```

**抽取结果摘要**：
- 催化剂：CoRe4 合金纳米粒子（Co=active_site, Re=promoter）
- 载体：Si/SiO2 基底 + 氮化硅薄膜
- 合成：CVD，乙醇为碳源，760°C，Ar+H2 载气
- SWNT 性质：12 种手性（8 种金属型 + 4 种半导体型）

### 6.2 论文 2：sciadv.adn6519（Ru/SiO2 催化剂）

```
sciadv.adn6519/
├── schema.json
├── candidate_*.json + .raw.txt（4 个模块）
├── resolve_*.raw.txt（4 个模块）
├── review_*.raw.txt（4 个模块）
├── sciadv.adn6519_extract.json
├── sciadv.adn6519_qa.json + .raw.txt
```

**抽取结果摘要**：
- 催化剂：Ru/SiO2（Ru=active_site, cluster 态）
- 载体：介孔 SiO2
- 合成：CO-CVD，CO 为碳源，650°C，Ar+CO 载气
- SWNT 性质：粉末形貌，10 种手性（均为半导体型）

### 6.3 `_by_morphology/` — 形貌分类结果

```
_by_morphology/
├── SWNT powder/
│   ├── sciadv.adn6519_extract.json
│   ├── sciadv.adn6519_qa.json
│   └── sciadv.adn6519.pdf
└── unknown/
    ├── li-et-al-2022-..._extract.json
    ├── li-et-al-2022-..._qa.json
    └── li-et-al-2022-..._wall-carbon-nanotubes-from-corex-nanoparticles.pdf
```

- `sciadv.adn6519` 的 morphology 为 "powder"，归入 "SWNT powder" 类
- `li-et-al-2022` 的 morphology 为 "sparse, short (~5 μm) SWCNTs with perpendicular growth mode"，关键词未匹配四类，归入 "unknown"

---

## 7. `other work example/` — 扩展 Schema 示例

**路径**：`other work example/`

**内容**：使用扩展 Schema（`schema.final.json`）处理的非 SWNT 领域论文示例

### 7.1 `schema.final.json` — 扩展 Schema

**路径**：`other work example/schema.final.json`

**说明**：面向更广泛催化研究的 Schema，包含 6 个顶层模块：

| 模块 | 说明 |
|------|------|
| `catalyst_identity` | 催化剂标识（名称、活性物种、载体材料、硅铝比等） |
| `synthesis_procedure` | 合成步骤（方法类型、关键步骤：温度/时间/气氛/试剂） |
| `physicochemical_characterization` | 物理化学表征（形貌、晶态、局部结构、酸性、缺陷） |
| `catalytic_performance` | 催化性能（反应类型、条件、指标、稳定性） |
| `reaction_kinetics` | 反应动力学（表观速率系数、动力学模型） |
| `reaction_mechanism` | 反应机理（机理路径、基元步骤、同位素标记、计算细节、光谱证据） |

该 Schema 比 `SWNT_schema.json` 更复杂，字段更多，包含 `introduced_in_round` 元数据（标注字段在哪一轮迭代中引入），以及 `deprecated` 标记。

### 7.2 Cu-ZSM-5 论文处理结果

```
[Cu2O]2+ Active Site Formation in Cu−ZSM-5 .../
├── schema.json
├── candidate_catalyst_identity.json + .raw.txt
├── candidate_catalytic_performance.json + .raw.txt
├── candidate_physicochemical_characterization.json + .raw.txt
├── candidate_reaction_kinetics.json + .raw.txt
├── candidate_reaction_mechanism.json + .raw.txt
├── candidate_synthesis_procedure.json + .raw.txt
├── resolve_*.raw.txt（6 个模块）
├── review_*.raw.txt（6 个模块）
```

**注意**：此示例未包含最终 `_extract.json` 和 QA 数据集文件，可能仅完成了三阶段流水线的中间步骤。

---

## 8. `docs/` — 项目文档

**路径**：`docs/`

| 文件 | 说明 |
|------|------|
| `README.md` | 文档总索引与项目简介 |
| `EXECUTION_RULES.md` | 执行规则（环境、安装、运行、构建、测试、编码约定） |
| `WORKFLOW.md` | 工作流（开发、数据处理、提交、部署、LLM 调用机制） |
| `PROJECT_PROGRESS.md` | 项目进度（已实现功能、各模块进度、示例数据、限制） |
| `FILE_INDEX.md` | 文件索引（本文件） |
| `UPDATE_IDEAS.md` | 更新思路（优化、重构、扩展建议） |
| `PACKAGING.md` | exe 打包完整方案（步骤、配置详解、venv 与 Anaconda 关系、故障排查） |
| `设计文档.md` | 系统设计文档（架构、模块详述、关键技术难点、扩展性考虑） |
