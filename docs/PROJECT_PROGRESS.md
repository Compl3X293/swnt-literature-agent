# 项目进度

> 本文档记录现阶段已实现、更新或完成的功能。

---

## 1. 已实现功能总览

| 功能模块 | 状态 | 说明 |
|----------|------|------|
| FastAPI 后端框架 | ✅ 已完成 | 基于 FastAPI + Uvicorn 的 Web 服务，端口 8002 |
| PDF 文本抽取 | ✅ 已完成 | 使用 PyMuPDF 按页提取纯文本 |
| PDF 图像渲染 | ✅ 已完成 | 使用 PyMuPDF 按页渲染 PNG（150 DPI），转 base64 供多模态 LLM |
| Schema 加载与描述 | ✅ 已完成 | 递归将 JSON Schema 转为带缩进的字段说明文本 |
| 单次整篇抽取 | ✅ 已完成 | `call_llm()` 一次性抽取全部字段（向后兼容模式） |
| 三阶段流水线 | ✅ 已完成 | candidate → resolve → review，按模块逐个处理 |
| 批量处理 | ✅ 已完成 | 遍历文件夹，NDJSON 流式推送进度 |
| QA 数据集生成 | ✅ 已完成 | 基于结构化结果生成总结性问答对，含"催化剂 → 手性/直径/密度"映射问答（LLM 遗漏时确定性兜底） |
| 实验假设 Agent | ✅ 已完成 | 基于结构化数据 + QA 对，提出 5 个假设 → 筛选 2 个 → 迭代优化 |
| RAG 检索模块 | ✅ 已完成 | 结构化数据 + QA 对构建 BM25 知识库，支持独立检索与假设 Agent 增强 |
| exe 打包发布 | ✅ 已完成 | PyInstaller 打包为独立 exe（~31 MB），双击即用、免装 Python，功能完全一致 |
| 桌面版原生 GUI | ✅ 已完成 | Tkinter 原生界面 exe（~33 MB）：模型选择/最大页数/批量递归/QA 勾选/模拟实验窗口 |
| 形貌自动分类 | ✅ 已完成 | 按 SWNT morphology 归类为四类 + unknown |
| 多 LLM 提供方 | ✅ 已完成 | 支持 9 个预配置提供方（DeepSeek/Qwen/GLM/Ollama） |
| 多模态支持 | ✅ 已完成 | text 模式与 vision 模式均可用 |
| Web 前端界面 | ✅ 已完成 | 单页 HTML，支持路径输入/文件上传/批量处理/结果可视化 |
| JSON 截断修复 | ✅ 已完成 | 自动修复被 max_tokens 截断的 LLM 输出 |
| 自动重试机制 | ✅ 已完成 | 超时/连接错误指数退避重试；截断时追加精简提示重试 |
| 客户端缓存 | ✅ 已完成 | 按 (base_url, api_key) 缓存 OpenAI 客户端实例 |
| 文件上传处理 | ✅ 已完成 | 临时文件写入+处理完自动删除 |
| API 文档 | ✅ 已完成 | FastAPI 自动生成 Swagger 文档（/docs） |

---

## 2. 各模块详细进度

### 2.1 后端 API 端点

| 端点 | 方法 | 功能 | 状态 |
|------|------|------|------|
| `/` | GET | 返回 Web 前端页面 | ✅ |
| `/api/configs` | GET | 获取 LLM 提供方列表与默认配置 | ✅ |
| `/api/schema` | GET | 获取当前生效的 Schema | ✅ |
| `/api/extract` | POST | 按路径单篇抽取（单次模式） | ✅ |
| `/api/extract_upload` | POST | 上传文件单篇抽取（单次模式） | ✅ |
| `/api/extract_pipeline` | POST | 按路径单篇抽取（三阶段流水线） | ✅ |
| `/api/extract_batch` | POST | 批量遍历文件夹（三阶段流水线，NDJSON 流） | ✅ |
| `/api/generate_qa` | POST | 按路径生成 QA 数据集 | ✅ |
| `/api/generate_qa_upload` | POST | 上传文件生成 QA 数据集 | ✅ |
| `/api/hypothesis/run` | POST | 实验假设 Agent（提出 5 个 → 筛选 2 个 → 迭代优化，可选 RAG 增强） | ✅ |
| `/api/rag/search` | POST | RAG 检索（BM25，支持索引持久化） | ✅ |

### 2.2 三阶段流水线（`pipeline.py`）

- **阶段 1 — Candidate（候选证据抽取）**：✅ 已实现
  - LLM 从论文中为每个字段收集最多 5 条原文片段
  - 输出 `candidate_<module>.json`（结构化）+ `.raw.txt`（原始返回）

- **阶段 2 — Resolve（结构化解析）**：✅ 已实现
  - LLM 将候选片段合并、去重、解析单位，生成符合 schema 的 JSON
  - 输出 `resolve_<module>.raw.txt`

- **阶段 3 — Review（审核修正）**：✅ 已实现
  - LLM 审核结构化结果，返回 verdict（PASS/FAIL）、issues、fixed_json
  - 若 FAIL 且有 fixed_json，则用修正后的数据替换
  - 输出 `review_<module>.raw.txt`

- **结果合并**：✅ 已实现
  - 所有模块的最终结果合并为 `<title>_extract.json`

- **形貌分类**：✅ 已实现
  - 读取 `swnt_property.swnt_morphology`，关键词匹配归类
  - 四类：SWNT powder / random network / horizontally aligned SWNT / Vertically aligned SWNT
  - 无法识别时归为 "unknown"
  - 复制结果 JSON 与原 PDF 到 `_by_morphology/<类别>/`

- **QA 数据集生成（附加阶段）**：✅ 已实现
  - 在三阶段流水线完成后追加执行
  - 以结构化抽取结果为核心基础，论文全文为补充上下文
  - 生成 6-14 条问答对，含 id/category/question/answer/evidence
  - **催化剂 → 性质映射（本模块重点）**：
    - 提示词新增强制模式 3：为论文报告的每种性质单独生成一条"什么样的催化剂 → 什么样的"问答
      - `catalyst_to_chirality`：哪个催化剂/支撑体/条带兑现出哪些 (n,m) 或半导体/金属型及丰度
      - `catalyst_to_diameter`：哪个催化剂对应什么直径（均值 + 范围/分布）
      - `catalyst_to_density`：哪个催化剂对应什么密度（tubes/µm）
      - 多催化剂对比时额外生成一条并排对比问答
    - **确定性兜底**：若 LLM 遗漏而结构化数据中存在 `swnt_chirality` / `swnt_diameter_nm` /
      `swnt_diameter_range_nm` / `swnt_density_tubes_per_um`，则由 `_augment_property_mapping_qa()`
      直接由结构化字段生成映射问答（数值全部来自抽取结果，不虚构），并遵守 `num_pairs` 上限
    - 已覆盖时不重复添加（按 category 或"性质关键词 + catalyst"联合判定）
  - QA 生成失败不影响抽取结果（捕获异常并推送 `qa_error` 事件）

### 2.3 LLM 客户端（`llm_client.py`）

- **单次抽取模式**：✅ `call_llm()` — 一次性整篇抽取
- **三阶段函数**：✅ `extract_candidate()` / `resolve_module()` / `review_module()` / `apply_review()`
- **QA 生成**：✅ `generate_qa_dataset()` — 生成总结性问答对（含催化剂→手性/直径/密度映射与确定性兜底）
- **JSON 解析**：✅ `parse_json()` / `parse_json_array()` — 兼容 markdown 代码块与前后多余文本
- **截断修复**：✅ `_repair_truncated_json()` — 逐字符扫描+补齐括号
- **重试机制**：✅ 超时/连接错误指数退避；截断时追加精简提示重试
- **客户端缓存**：✅ `_get_client()` 按 (base_url, api_key) 缓存

### 2.4 PDF 处理（`pdf_extractor.py`）

- **文本抽取**：✅ `extract_text()` — 按页提取纯文本，支持 `max_pages` 限制
- **图像渲染**：✅ `render_page_images()` — 按页渲染 PNG（默认 150 DPI），转 base64

### 2.5 Schema 处理（`schema_loader.py`）

- **加载 Schema**：✅ `load_schema()` — 从 JSON 文件加载
- **描述 Schema**：✅ `describe_schema()` — 递归转为带缩进的字段说明文本
- **提取顶层模块**：✅ `top_level_modules()` — 返回 {模块名: 模块节点} 字典

### 2.6 前端界面（`static/index.html`）

- **LLM 配置加载与选择**：✅ 下拉列表显示所有提供方，提示当前模式（text/vision）
- **单篇抽取（路径/上传）**：✅ 支持单次模式与三阶段流水线切换
- **批量处理**：✅ NDJSON 流式解析，实时进度条与状态列表，支持中断
- **QA 数据集生成**：✅ 独立按钮，不跑三阶段流水线
- **结果可视化**：✅ JSON 树视图（可折叠）+ 原始 LLM 输出
- **QA 结果展示**：✅ 卡片式列表，显示分类/问题/答案/证据
- **结果导出**：✅ 复制 JSON / 下载 JSON
- **Schema 查看**：✅ 可折叠区域显示当前生效的 schema
- **递归子文件夹**：✅ 批量处理时可选递归
- **同时生成 QA**：✅ 批量处理时可选同时生成 QA 数据集

### 2.7 实验假设 Agent（`hypothesis_agent.py`）

- **文献数据加载**：✅ 已实现
  - `collect_literature()` 扫描目录收集 `*_extract.json` 与 `*_qa.json`
  - `load_literature_files()` 支持显式文件列表，单个文件失败自动跳过
  - `build_literature_context()` 拼装文献证据上下文（结构化数据优先 + QA 问答对补充）
- **阶段 1 — Propose（提出假设）**：✅ 已实现
  - 每轮提出 5 个可实验验证的科学假设（默认 `num_hypotheses=5`）
  - 每条假设含：假设陈述/动机/实验设计/预期结果/预测指标/文献证据/风险
  - 输出 `hypotheses_proposed.json` + `.raw.txt`
- **阶段 2 — Select（筛选假设）**：✅ 已实现
  - 四维评分（0-10 分）：科学新颖性 / 可行性 / 影响力 / 证据支撑
  - 筛选出总得分最高的 2 个假设（默认 `top_k=2`），附评分依据
  - LLM 选择失败时兜底取前 2 个，保证流程不中断
  - 输出 `hypotheses_selected.json` + `.raw.txt`
- **阶段 3 — Refine（迭代优化）**：✅ 已实现
  - 对筛选出的 2 个假设执行批评-改进循环（默认 `refine_rounds=2` 轮）
  - 每轮输出：批评意见 / 改进说明 / 证伪标准 / 备选实验设计
  - 上一轮优化结果作为下一轮输入，形成迭代闭环
  - 输出 `hypotheses_refined_round{N}.json` + `.raw.txt`、最终 `hypotheses_final.json`
- **协同工作**：✅ 已实现
  - 消费前序 Agent（三阶段流水线 + QA 生成）的产出作为文献知识库
  - `run_hypothesis_agent()` 生成器事件流与 `run_pipeline` 风格一致
  - 通过 `POST /api/hypothesis/run` 端点调用，复用 `config.yaml` 中的 LLM 提供方
- **RAG 检索增强（可选）**：✅ 已实现
  - 三个阶段函数与编排器均接受可选参数 `rag_index`（默认 `None`，行为不变）
  - propose 阶段按 `focus_query` 或默认主题检索相关文献证据
  - select / refine 阶段按每条假设分别检索证据，支撑评分与批评-改进
  - 检索日志落盘为 `rag_retrieval_log.json`
  - API 层通过 `use_rag` / `rag_index_file` / `rag_top_k` / `focus_query` 参数启用

### 2.8 RAG 检索模块（`rag_retriever.py`）

- **知识库构建**：✅ 已实现
  - 结构化抽取结果按顶层模块拆分为检索单元
  - QA 问答对按条拆分为检索单元（含 category 与 evidence 原文）
  - `build_rag_index()` 从已加载数据构建；`build_rag_index_from_dir()` 扫描目录构建
- **BM25 检索**：✅ 已实现
  - 纯 Python 实现（k1=1.5, b=0.75），无额外依赖
  - `RagIndex.search()` 返回按相关度降序的单元列表（附加 rank/score）
- **索引持久化**：✅ 已实现
  - `RagIndex.save()` / `RagIndex.load()`：单元列表存取，加载时重建统计量
  - `POST /api/rag/search` 可选把索引保存为 `rag_index.json` 复用
- **独立检索端点**：✅ 已实现
  - `POST /api/rag/search`：query → Top-K 命中单元（含 source/type/module/text）
- **与实验假设 Agent 集成**：✅ 已实现
  - 假设 Agent 三阶段（propose/select/refine）均支持 `rag_index` 增强参数
  - 未启用时（默认）假设 Agent 行为与集成前完全一致

### 2.9 exe 打包发布（`run_exe.py` / `build_exe.py`）

- **启动入口 `run_exe.py`**：✅ 已实现
  - frozen 模式资源准备：内置 config.yaml / SWNT_schema.json / static 放到 app.py 期望路径
  - exe 同目录用户文件优先（免重打包修改 LLM 配置与 Schema）
  - 端口占用检测、服务就绪后自动打开浏览器
  - 显式指定 loop=asyncio / http=h11，规避 frozen 模式动态导入问题
  - 开发模式下 `python run_exe.py` 行为与 `python app.py` 一致
- **打包脚本 `build_exe.py`**：✅ 已实现
  - 支持 onefile（默认）/ onedir / --noconsole 三种选项
  - PyInstaller 缺失时自动安装；排除无关模块控制体积
  - `--collect-submodules uvicorn` 确保 frozen 模式下 uvicorn 子模块完整
- **产物验证**：✅ 已实测
  - `dist/SWNT-Agent.exe`（onefile，约 31 MB）
  - 启动后 `/api/configs`（9 个提供方）、`/`（前端页面）、`/api/schema`（4 模块）均返回 200
  - 现有模块零修改，功能与源码运行完全一致

### 2.10 桌面版原生 GUI（`desktop_app.py` / `run_desktop.py`，导航式四页面）

- **导航式四页面布局**：✅ 已实现
  - 标题栏下方导航栏：「文件处理」「JSON 列表」「实验假设」「文献对话」，点击切换主内容区，同一时刻只显示一个面板，选中按钮高亮
  - 文件处理页：模型选择、最大页数（留空=全篇）、PDF 文件夹/输出目录、递归与 QA 复选框、开始/停止/刷新按钮、处理日志
  - JSON 列表页：输出 JSON 文件列表 + 点击文件展示的索引表格（名称/字段 · 值/内容 · 类型）
  - 实验假设页：RAG 复选框、"启用迭代优化 refine"开关（默认关闭=快速模式，5→2 直接出方案，仅 2 次 LLM 调用；勾选则含 1 轮 refine）、流程说明、假设聚焦输入框（传 `focus_query`）、运行/中止按钮、结果展示
  - 文献对话页（新增）：RAG 问答——气泡消息历史（用户/助手区分）、输入框、发送/清空按钮、回车发送
- **文献对话（RAG 问答）**：✅ 已实现
  - 发送时复用 `rag_retriever` 现有检索函数从已收集的结构化 JSON 与 QA 数据集检索片段，拼入上下文后调用 `llm_client._chat`（与模型选择同一接口）
  - 检索无命中或 RAG 关闭时直接用模型自身知识回答并注明
  - 回答末尾附引用来源（文件名/类型/字段）；对话在后台线程执行，不阻塞 UI
- **视觉规范（全局统一）**：✅ 已实现
  - 配色：主色 #1F6FC4、窗口背景 #F5F7FA、卡片 #FFFFFF、边框 #D9E2EC、主文字 #1F2937、次文字 #6B7280；表头深蓝底白字
  - 卡片式容器（1px 边框 + 内边距）；间距 8/12/16px 网格；输入框与按钮高度 ≥30px
  - 按钮分级：主操作（开始批量处理/发送/运行模拟实验）主色实底白字；次操作（浏览/刷新/清空/停止）白底主色描边；禁用态灰色；均为圆角样式
- **复选框规范化**：✅ 已实现（`BlueCheck` 控件）
  - 未勾选 = 空框，勾选 = 框内"✓"（主色底白勾）；勾选=启用、未勾选=关闭；无 ✖/☒ 符号
  - 覆盖全部 4 个复选框：递归子文件夹、同时生成 QA 数据集、RAG 检索增强（实验假设页）、RAG 检索增强（文献对话页）
- **非 UI 代码零改动**：✅ 已确认
  - 批量抽取、JSON 读写、QA 生成、RAG 检索、假设模拟、LLM 调用等函数的函数体与签名一律不变；假设聚焦仅在调用处传参
- **打包与实测**：✅ 已完成
  - `dist/SWNT-Agent-Desktop.exe`（onefile，约 33 MB，PE 头 `MZ`）
  - 实测：双击启动后原生窗口正常创建驻留，无错误日志
  - GUI 冒烟测试通过：四页面切换、复选框联动、JSON 列表 9 文件、索引表格渲染、对话 RAG 索引 48 单元、检索命中正确、气泡/清空、按钮状态
- **config.yaml 覆盖与透明化**：✅ 已实现
  - 机制说明：exe 内嵌打包时的 config.yaml；exe 同目录存在 config.yaml 时自动覆盖（免重打包新增/修改 API，需重启生效）
  - 新增：exe 首次启动自动把内置默认 config.yaml 导出到同目录，用户可直接编辑
  - 新增：启动日志标明生效配置来源与模型数量（如"共 10 个模型"），便于排查模型下拉未更新
  - 实测：新增第 10 个模型后重新打包，启动日志/导出 config 均含 10 个模型
- **文献库/输出目录健壮性修复**：✅ 已实现
  - 根因 1：`out_dir` 仅在批量完整结束才记录，中断（停止）后丢失 → **改为批量启动即记录**，被中断也能在实验假设/文献对话页正确定位输出目录
  - 根因 2：重启后目录丢失 → **设置持久化**（`desktop_settings.json`，exe 同目录便携存储，不可写时退回用户主目录），启动恢复文件夹/输出目录/最近输出目录
  - 根因 3：提示笼统 → **`_check_literature_dir()` 五类诊断**（未设置 / 目录不存在 / 无读取权限 / 无抽取数据 / 正常），模拟实验前精确报错并给出修复指引；对话页状态标签同步显示诊断
  - 根因 4：手动输入被记忆目录覆盖 → **目录解析优先级修正**：显式「输出目录」输入框 > 上次批量记忆 `out_dir` > PDF 文件夹
  - 附带：输出目录创建失败/无写入权限检查；文件夹/输出目录输入变化实时刷新文献库状态；关闭软件自动保存设置
  - 冒烟实测：五类诊断、中断保留 out_dir、持久化恢复、字段优先级、状态标签全部通过
- **抽取结果 JSON 解析加固与自愈**：✅ 已修复
  - 复现的报错：`QA generation produced invalid JSON`，RAW 为 ```` ```json ```` 围栏内只有 `………………` 占位符
  - 解析加固（`llm_client`）：兼容①未闭合代码围栏 ②前后杂文本 ③字符串内含括号 ④尾逗号 ⑤包装纠正（对象套数组/单元素数组套对象）
  - 自愈重试：任意阶段（candidate/resolve/review/qa）解析失败时，自动追加"必须返回完整合法 JSON、禁止省略号/围栏/占位符"的纠错提示重试（最多 max_retries 次），并写 `retry_unparsed` 性能日志
  - 提示词加固：四个阶段系统提示词显式禁止省略号/占位符
  - 离线回归：7 类对象/4 类数组兼容用例、占位符判定、占位符→纠错→成功 的自愈链路全部通过
- **OCR 预处理模块（可选）**：✅ 已实现
  - 新增 `agent/ocr_client.py`：抽取前用 OpenAI 兼容的 OCR/视觉模型逐页转写 PDF → `<title>_ocr.txt` + `.raw.txt`，再进入结构化抽取
  - config.yaml 新增 `ocr` 段，显式配置入口（base_url）/模型/API Key/DPI/页数上限；默认 `enabled: false`
  - OCR 失败自动回退 PyMuPDF 本地取文（`ocr_error` 事件），不中断批量；桌面版日志与 Web NDJSON 流均已上报
  - 离线回归：OCR 开启时事件顺序（ocr→三批抽取）、抽取使用 OCR 文本、产物落盘；OCR 失败时回退本地文本均通过
- **密钥安全与运行文件治理**：✅ 已修复
  - 修复：旧版 exe 在任何目录运行都会在同目录写出含真实 API Key 的 `config.yaml` → 现改为只生成**脱敏模板** `config.example.yaml`（`api_key → YOUR_API_KEY_HERE`），绝不落盘真实密钥
  - 支持环境变量注入：provider/OCR 可用 `api_key_env: SWNT_API_KEY` 或 `api_key: "${SWNT_API_KEY}"`，密钥无需写入配置文件
  - 配置来源优先级：`SWNT_CONFIG` 环境变量 → exe 同目录 config.yaml → 内置配置
  - 运行时文件迁移：`desktop_settings.json`、`llm_perf.ndjson` 在 exe 模式写入 `%LOCALAPPDATA%\SWNT-Agent\`，不再散落在 exe 目录
  - 新增可入库的脱敏模板 `agent/config.example.yaml`；`.gitignore` 补充 `.env`/`*.pem`/`*.key`/`config.local.yaml` 等规则
- **Schema 新增 SWNT 直径字段**：✅ 已实现
  - `swnt_property` 增加 `swnt_diameter_nm`（number，代表/平均直径）与 `swnt_diameter_range_nm`（number 数组，直径分布范围 [min,max]）
  - `SWNT-schema.txt` 同步更新；回归验证 `schema_loader` 渲染提示词包含新字段
- **API 性能优化（分层模型 / 模块并发 / 性能日志）**：✅ 已实现（详见 `PERFORMANCE.md` 第 6 节）
  - 分层模型：`config.yaml > stage_providers` 将 candidate/review/qa 映射到 flash 快模型，resolve 保留主模型（质量关键）；未配置时回退主模型（行为不变）
  - 模块并发（默认开启）：`config.yaml > pipeline_module_workers: 4` + `pipeline_schedule: batch`——把一篇 PDF 的四个特性模块（catalyst/support_material/synthesis_process/swnt_property）**分成三批（candidate→resolve→review）并发**调用 LLM 结构化处理，批内按模块顺序上报事件；离线回归：batch 峰值并发 4、三批顺序正确、分层模型生效、旧串行事件顺序不变
  - 性能日志：`llm_client` 每次 LLM 调用追加 `llm_perf.ndjson`（ts/model/stage/status/elapsed_s/attempt/prompt/completion_tokens 等），各阶段自动带元数据；桌面/Web/实验假设已全覆盖
  - 离线回归 R1–R5 全绿；真实最小调用端到端验证日志；桌面版与 Web 版 exe 已重新打包并实测
- **RAG 知识库随提取更新自动刷新**：✅ 已实现
  - 知识库指纹机制：`_chat_signature()` 记录全部 extract/qa 文件的路径 + 亚秒精度修改时间 + 大小；任一篇文献新增、更新或删除都会触发索引重建（修复了原先"同目录缓存不失效、新文献检索不到"的问题）
  - 批量提取完成后自动作废缓存并后台重建 RAG 知识库（新文献立即可被对话检索）
  - 文献对话页新增"刷新知识库"按钮（后台线程重建，不阻塞 UI）与状态标签（文献目录 + 索引单元数）
  - 切换到文献对话页时若知识库未构建则自动后台构建
  - 实验假设页无需此机制：每次运行本就重新构建索引（始终新鲜）
  - 冒烟实测：2 篇建库 4 单元 → 新增 1 篇自动重建 6 单元 → 同秒内修改文献也能检测（亚秒精度）→ 强制刷新/后台队列回报/状态标签全部通过
- **断点续传（跳过已处理文献）**：✅ 已实现
  - 文件处理页新增"跳过已处理文献（断点续传）"复选框（标准 ✓ 勾选型，默认开启）
  - 判定规则：`_already_done()` 检查输出目录中是否已有 `<title>_extract.json`；勾选"同时生成 QA 数据集"时还要求 `<title>_qa.json` 存在，否则会重跑以补齐 QA
  - 被中断的文献（只有 candidate/resolve/review 中间文件、无 `_extract.json`）仍会被重新完整处理，避免残缺结果
  - 日志与结束汇总区分 成功 / 跳过 / 失败 三类计数；判定复用 `pipeline._safe_title`（长文件名截断+哈希场景也能正确匹配）
  - 实现仅在 UI 层决定"是否调用抽取"，`pipeline` / `hypothesis_agent` 等业务函数签名与函数体未改动
- **高 DPI 适配**：✅ 已实现（仅 UI）
  - 启动时声明 Windows DPI 感知（`SetProcessDpiAwareness(2)`），消除高缩放屏幕（如本机 125%）上位图拉伸导致的界面发虚模糊
  - 按显示器实际 DPI 设 `tk scaling`（字体磅→像素，渲染清晰锐利）+ `UI_SCALE` 缩放像素级自绘控件（圆角按钮画布/复选框方框/导航按钮内边距/表格行高/窗口尺寸）
  - 实测：本机 DPI=120 → `UI_SCALE=1.25`、`tk scaling≈1.667`，圆角按钮 120→149px 自适应，无文字溢出或裁剪
  - 非 UI 代码零改动；DPI 流程仅在 `main()` 入口调用，业务逻辑不受影响

---

## 3. 已验证的示例数据

### 3.1 SWNT Growth demo（2 篇论文完整处理）

| 论文 | 催化剂 | 形貌分类 | QA 对数 |
|------|--------|----------|---------|
| li-et-al-2022 (CoRe4 nanoparticles) | CoRe4 合金纳米粒子 | unknown | 8 条 |
| sciadv.adn6519 (Ru/SiO2) | Ru/SiO2 | SWNT powder | 已生成 |

两篇论文均完成了完整的三阶段流水线，产出了：
- 4 个模块的 candidate/resolve/review 各阶段文件
- 最终合并的 `_extract.json`
- QA 数据集 `_qa.json`

### 3.2 other work example（扩展 Schema 验证）

- 使用 `schema.final.json`（6 个模块：catalyst_identity / synthesis_procedure / physicochemical_characterization / catalytic_performance / reaction_kinetics / reaction_mechanism）
- 处理了 Cu-ZSM-5 催化剂相关论文
- 验证了项目对非 SWNT 领域 schema 的兼容性

### 3.3 CNT Growth pdfs(all kind)

- 收集了 **168 篇** CNT 生长相关 PDF 论文，作为批量处理的输入库
- 包含 2 个文本文件（`54 pdfs：CNT Growth pdfs to text.txt` / `to text2.0.txt`），可能为早期文本提取的汇总

---

## 4. 当前限制与已知问题

1. **自动化测试**：已有 unittest 回归集（`agent/tests/`），覆盖核心解析/校验/流水线（mock）/API 冒烟；尚无覆盖真实 LLM 的集成测试
2. **Git 版本控制**：已初始化并配置 `.gitignore`（密钥/环境/打包产物/大体量语料均被忽略）
3. **API 密钥**：`config.yaml` 已被忽略；支持 `api_key_env` 与构建护栏。工作区与 dist 历史产物中的旧密钥建议轮换
4. **无鉴权机制**：所有 API 端点无认证，仅适合本机使用（默认绑定 127.0.0.1）；上传已有大小上限
5. **并发**：单篇内模块并发默认开启；跨论文并发通过 `batch_paper_workers` 配置（默认 1 = 串行）
6. **端口硬编码**：默认端口 8002 硬编码在 `app.py` 中
7. **日志**：LLM 调用性能日志写入 `llm_perf.ndjson`（无轮转）；每篇输出目录新增 `_manifest.json` 运行清单
8. **前端无错误重试**：前端 fetch 请求失败后不会自动重试
9. **形貌分类**：关键词匹配已排除 "catalyst powder" 等误判语境，仍建议结合人工抽检
10. **`other work example` 中 schema 文件名为 `schema.final.json`**：与主项目 `SWNT_schema.json` 不同，需手动切换 `config.yaml` 中的 `schema_path`

---

## 5. 2026-12 工程加固（本轮改动）

- **抽取正确性**
  - review 阶段注入 candidate 逐字证据 + 确定性校验 warnings，从"只查格式"变为"可核对事实"
  - `apply_review` 对 `fixed_json` 先做 schema 轻量校验，不合法则保留 resolve 结果
  - 新增 `validators.py`：手性金属性 `(n-m)%3` 规则自动修正、百分比范围告警、直径区间升序
  - QA 新增 evidence grounding 标记（`grounded` 字段，基于原文比对）
- **数据完整性**
  - 所有结果文件改为原子写（`io_utils.write_text_atomic`），中断不产生截断 JSON
  - 每篇输出 `_manifest.json`（schema 哈希 / 各阶段模型 / PDF 指纹 / 校验告警）
  - 断点续传改为指纹判定：schema 或模型变化后自动重跑；Web 与桌面行为一致
  - 递归批量同名 PDF 自动追加路径哈希，输出目录不再互相覆盖；分类归档 PDF 副本按唯一标题命名
- **稳定性与性能**
  - 重试扩展至 429 / 5xx（保留超时/连接重试）；provider 支持 `max_concurrency` 限流
  - 批量跨论文并发（`batch_paper_workers`，Web NDJSON 流与桌面版均支持）
  - 假设 Agent 文献上下文增加字符预算（默认 12 万字符），超限截断并注明
  - 支持 provider `json_mode`（网关兼容时启用 `response_format=json_object`）
  - 抽取类请求 temperature 统一为 0.0
- **安全与工程**
  - 上传接口分块落盘 + `upload_max_mb` 上限（默认 200MB）
  - `build_exe.py` 密钥护栏（`--allow-live-keys` 才允许携带真实 Key 打包）
  - `SWNT_CONFIG` 环境变量在源码模式同样生效；配置解析统一到 `runtime_config.py`
  - Web 前端状态栏改为 `textContent`（消除 HTML 注入面）；批量进度/跳过/校验提醒展示
  - 新增 `agent/tests/`（27 个用例）并修复 README、文档过期信息
