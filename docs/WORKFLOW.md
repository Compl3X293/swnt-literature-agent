# 工作流

> 本文档描述从开发到提交、部署等环节的标准流程。

---

## 1. 开发流程

### 1.1 本地开发环境搭建

```
1. 克隆/打开项目
   ↓
2. cd agent && pip install -r requirements.txt
   ↓
3. 编辑 config.yaml，配置 LLM 提供方（base_url / api_key / model）
   ↓
4. 确认 SWNT_schema.json 路径正确（config.yaml 中 schema_path）
   ↓
5. python app.py  启动开发服务器
   ↓
6. 浏览器打开 http://127.0.0.1:8002 进行调试
```

### 1.2 开发调试模式

```powershell
cd "d:\PycharmProjects\SWNT agent demo\agent"
uvicorn app:app --reload --host 127.0.0.1 --port 8002
```

`--reload` 启用热重载，修改 Python 文件后自动重启服务。

### 1.3 前端开发

- 前端文件位于 `agent/static/index.html`，为单文件 SPA（HTML + CSS + JS 内联）。
- 修改后刷新浏览器即可生效（`FileResponse` 设置了 `Cache-Control: no-cache`）。
- 无需 npm/webpack 等前端构建工具。

### 1.4 添加新 LLM 提供方

1. 编辑 `agent/config.yaml`
2. 在 `llm_providers` 列表中新增一项：

```yaml
  - name: 新模型名称
    base_url: https://api.example.com/v1
    api_key: sk-your-api-key
    model: model-name
    modal: text          # 或 vision
    temperature: 0.1
    max_tokens: 16000
    timeout: 300
    max_retries: 3
```

3. 重启服务，前端下拉列表将自动显示新提供方。

### 1.5 修改/扩展 Schema

1. 编辑 `SWNT_schema.json`（或创建新的 schema 文件）
2. 修改 `config.yaml` 中的 `schema_path` 指向新文件
3. 重启服务生效
4. Schema 结构说明：
   - 顶层每个 key 是一个"模块"（module），对应三阶段流水线中的一个处理单元
   - 每个模块为 JSON Schema 格式，含 `type: "object"`、`properties`、`description` 等
   - `schema_loader.py` 会递归将 schema 转为带缩进的字段说明文本，拼入 LLM 提示词

---

## 2. 数据处理流程

### 2.1 单篇 PDF 抽取（三阶段流水线）

```
用户提交 PDF 路径/文件
        ↓
┌─────────────────────────────────────────┐
│  OCR 预处理（可选，config.yaml > ocr）    │
│  · enabled: 逐页调用 OCR/视觉模型转文本   │
│    输出 <title>_ocr.txt / .raw.txt       │
│  · 失败则发 ocr_error 并回退本地取文      │
└─────────────────────────────────────────┘
        ↓
┌─────────────────────────────────────────┐
│  PDF 内容准备（未启用/回退时）             │
│  · text 模式: PyMuPDF 提取每页纯文本      │
│  · vision 模式: PyMuPDF 渲染每页为 PNG    │
└─────────────────────────────────────────┘
        ↓
┌─────────────────────────────────────────┐
│  遍历 Schema 顶层模块                     │
│  (catalyst_property, support_material,   │
│   synthesis_process, swnt_property)      │
└─────────────────────────────────────────┘
        ↓
  对每个模块执行三阶段:
        │
        ├─ 阶段1: candidate（候选证据抽取）
        │    LLM 从论文中提取该模块各字段的原文片段
        │    输出: candidate_<module>.json + .raw.txt
        │
        ├─ 阶段2: resolve（结构化解析）
        │    LLM 将候选片段整合为符合 schema 的结构化 JSON
        │    输出: resolve_<module>.raw.txt
        │
        └─ 阶段3: review（审核修正）
             LLM 审核结构化结果是否符合 schema 和原文
             若 FAIL 则提供修正后的 JSON
             输出: review_<module>.raw.txt
        ↓
┌─────────────────────────────────────────┐
│  合并所有模块结果 → <title>_extract.json  │
└─────────────────────────────────────────┘
        ↓
┌─────────────────────────────────────────┐
│  形貌自动分类                             │
│  读取 swnt_property.swnt_morphology      │
│  归类为: SWNT powder / random network /  │
│  horizontally aligned SWNT /             │
│  Vertically aligned SWNT / unknown       │
│  复制结果 JSON 与原 PDF 到分类文件夹       │
└─────────────────────────────────────────┘
        ↓
┌─────────────────────────────────────────┐
│  QA 数据集生成（可选）                     │
│  基于结构化抽取结果 + 论文全文             │
│  生成 6-14 条总结性问答对                 │
│  · 强制模式3：催化剂 → 手性/直径/密度映射   │
│    （category: catalyst_to_chirality /   │
│     catalyst_to_diameter/density）       │
│  · 兜底：LLM 遗漏时由结构化字段确定性补齐    │
│  输出: <title>_qa.json + .raw.txt        │
└─────────────────────────────────────────┘
```

### 2.2 批量处理流程

```
用户输入文件夹路径
        ↓
扫描文件夹内所有 .pdf 文件（可选递归子文件夹）
        ↓
【桌面版】断点续传判定（默认开启）：
  输出目录已有 <title>_extract.json（勾选QA时还需 <title>_qa.json）
  → 跳过该文献；被中断的文献（无 _extract.json）重新处理
        ↓
返回 NDJSON 流（每行一个 JSON 事件）:
  · {"type": "start", "total": N, ...}
  · {"type": "pdf_start", "index": i, "name": "...", ...}
  · {"type": "stage", "index": i, "module": "...", "stage": "..."}
  · {"type": "pdf_done", "index": i, "status": "ok/error", ...}
  · {"type": "done", "total": N, "ok": M, "fail": K}
        ↓
前端实时解析流，更新进度条与状态列表
单个 PDF 失败不影响后续处理
```

### 2.3 输出目录结构

每篇 PDF 生成一个同名文件夹：

```
<output_base>/
├── <title>/
│   ├── schema.json                          # Schema 副本
│   ├── candidate_catalyst_property.json     # 候选阶段-催化剂模块
│   ├── candidate_catalyst_property.raw.txt
│   ├── candidate_support_material.json
│   ├── candidate_support_material.raw.txt
│   ├── candidate_synthesis_process.json
│   ├── candidate_synthesis_process.raw.txt
│   ├── candidate_swnt_property.json
│   ├── candidate_swnt_property.raw.txt
│   ├── resolve_catalyst_property.raw.txt    # 解析阶段原始输出
│   ├── resolve_support_material.raw.txt
│   ├── resolve_synthesis_process.raw.txt
│   ├── resolve_swnt_property.raw.txt
│   ├── review_catalyst_property.raw.txt     # 审核阶段原始输出
│   ├── review_support_material.raw.txt
│   ├── review_synthesis_process.raw.txt
│   ├── review_swnt_property.raw.txt
│   ├── <title>_extract.json                 # 最终合并结果
│   ├── <title>_qa.json                      # QA 数据集
│   └── <title>_qa.raw.txt
├── _by_morphology/                          # 形貌分类目录
│   ├── SWNT powder/
│   │   ├── <title>_extract.json
│   │   ├── <title>_qa.json
│   │   └── <title>.pdf
│   ├── random network/
│   ├── horizontally aligned SWNT/
│   ├── Vertically aligned SWNT/
│   └── unknown/
│       └── ...
└── hypothesis_agent/                        # 实验假设 Agent 输出目录
    ├── hypotheses_proposed.json + .raw.txt   # 每轮提出的 5 个假设
    ├── hypotheses_selected.json + .raw.txt   # 筛选出的 2 个 + 评分依据
    ├── hypotheses_refined_round{N}.json + .raw.txt  # 迭代优化（每轮一组）
    ├── rag_retrieval_log.json                # RAG 检索日志（启用 RAG 时生成）
    └── hypotheses_final.json                 # 最终优化后的 2 个假设
```

### 2.4 实验假设生成流程（实验假设 Agent）

实验假设 Agent（`hypothesis_agent.py`）与前序 Agent 协同工作：
其输入为三阶段流水线与 QA Agent 的产出（`<title>_extract.json` 结构化数据 +
`<title>_qa.json` 问答对），输出为可实验验证的科学假设。

```
此前 Agent 的产出（文献知识库）
  · <title>_extract.json   三阶段流水线结构化抽取结果
  · <title>_qa.json        QA 数据集（方法→结果因果叙事）
        ↓
collect_literature() 扫描目录 / load_literature_files() 显式加载
        ↓
build_literature_context() 拼装文献证据上下文
（结构化数据优先 + QA 问答对补充，默认最多 20 篇）
        ↓
┌─────────────────────────────────────────┐
│  阶段1: propose（提出假设）               │
│  每轮提出 5 个可实验验证的假设            │
│  每条含：假设陈述/动机/实验设计/           │
│  预期结果/预测指标/文献证据/风险           │
│  输出: hypotheses_proposed.json           │
└─────────────────────────────────────────┘
        ↓
┌─────────────────────────────────────────┐
│  阶段2: select（筛选假设）               │
│  四维评分（0-10）：新颖性/可行性/          │
│  影响力/证据支撑                          │
│  筛选出总得分最高的 2 个假设              │
│  输出: hypotheses_selected.json           │
└─────────────────────────────────────────┘
        ↓
┌─────────────────────────────────────────┐
│  阶段3: refine（迭代优化，默认 2 轮）     │
│  批评-改进循环：                          │
│  · 批评：找出弱点/混杂变量/缺失对照        │
│  · 改进：量化假设/具体实验方案/            │
│    证伪标准/备选设计                      │
│  上一轮结果作为下一轮输入                  │
│  输出: hypotheses_refined_round{N}.json   │
└─────────────────────────────────────────┘
        ↓
hypotheses_final.json（最终优化后的 2 个假设）
```

**调用方式**：

```
POST /api/hypothesis/run
{
  "literature_dir": "SWNT Growth demo",   # 或显式 extract_files / qa_files 列表
  "provider": "deepseek-v4-pro (USTC 107)",
  "num_hypotheses": 5,      # 每轮提出 5 个假设（默认）
  "top_k": 2,               # 筛选最优 2 个（默认）
  "refine_rounds": 2,       # 迭代优化 2 轮（默认）
  "recursive": false,
  "use_rag": false          # 可选：启用 RAG 检索增强（见 2.5 节）
}
```

`run_hypothesis_agent()` 为生成器，逐阶段 yield 事件字典
（`start` / `stage(propose|select|refine)` / `done`），与 `run_pipeline` 风格一致，
供上层流式推送进度。

**RAG 检索增强（可选）**：请求中设置 `"use_rag": true`（或提供 `rag_index_file`
复用已持久化的索引）后，三个阶段自动检索相关文献证据拼入提示词：
- propose 阶段按 `focus_query`（可选参数）或默认主题检索
- select / refine 阶段按每条假设内容分别检索（支撑评分与批评-改进）
- 检索日志落盘为 `hypothesis_agent/rag_retrieval_log.json`
- 未启用时（默认），行为与无 RAG 时完全一致

### 2.5 RAG 检索流程（RAG 检索模块）

RAG 检索模块（`rag_retriever.py`）把此前 Agent 产出的结构化数据与问答对
数据集集成为可检索知识库，既可独立检索，也为实验假设 Agent 提供证据增强。

```
此前 Agent 的产出
  · <title>_extract.json   结构化抽取结果（按顶层模块拆分单元）
  · <title>_qa.json        QA 问答对（每条一个单元）
        ↓
build_rag_index() / build_rag_index_from_dir()
        ↓
┌─────────────────────────────────────────┐
│  RAG 索引（BM25，k1=1.5 / b=0.75）       │
│  · 词频表 + 逆文档频率（IDF）             │
│  · 可持久化：rag_index.json              │
│  · 加载时重建统计量                       │
└─────────────────────────────────────────┘
        ↓
┌──────────────────────┐   ┌──────────────────────────────┐
│  独立检索             │   │  实验假设 Agent 增强（可选）    │
│  POST /api/rag/search│   │  POST /api/hypothesis/run     │
│  query → Top-K 结果  │   │  + {"use_rag": true}          │
│  （含 rank/score/    │   │  propose/select/refine 三阶段  │
│   source/type）      │   │  自动检索证据增强提示词         │
└──────────────────────┘   └──────────────────────────────┘
```

**调用方式**：

```
POST /api/rag/search
{
  "literature_dir": "SWNT Growth demo",
  "query": "chirality selectivity metallic SWNT catalyst",
  "top_k": 8,
  "recursive": true,
  "output_dir": "SWNT Growth demo"   # 可选：持久化索引为 rag_index.json
}
```

返回按相关度降序的命中单元列表（rank/score/source/type/module/text），
以及索引单元总数。持久化的 `rag_index.json` 可供后续
`POST /api/hypothesis/run` 通过 `rag_index_file` 参数直接复用，无需重建。

---

## 3. 提交规范

### 3.1 版本控制

- 项目已初始化 Git 仓库，`.gitignore` 覆盖密钥/虚拟环境/打包产物/大体量语料。
- 提交前自查（不要提交 `config.yaml`、`*.rar`、PDF 语料与抽取产物）：

```bash
git status --short
python -m unittest discover -s tests -v   # 在 agent/ 目录下运行
```

### 3.2 提交前检查清单

- [ ] 代码能正常启动（`python app.py` 无报错）
- [ ] 修改后的 schema 能被 `schema_loader.py` 正确解析（`SCHEMA_TEXT` 非空）
- [ ] 新增/修改的 API 端点在前端 `index.html` 中有对应调用
- [ ] `config.yaml` 中的 API 密钥未提交到版本库
- [ ] 输出文件编码为 UTF-8，JSON 使用 `ensure_ascii=False`

---

## 4. 部署流程

### 4.1 本地部署（当前模式）

```powershell
cd "d:\PycharmProjects\SWNT agent-107\agent"
python app.py
```

服务监听 `127.0.0.1:8002`，仅本机可访问。

### 4.2 局域网部署

修改 `app.py` 最后一行：

```python
uvicorn.run(app, host="0.0.0.0", port=8002)
```

或使用命令行：

```powershell
uvicorn app:app --host 0.0.0.0 --port 8002
```

### 4.3 生产部署建议

当前项目为研究/演示用途，未包含生产级部署配置。如需生产部署，建议：

1. **反向代理**：使用 Nginx 反向代理，处理 HTTPS、负载均衡
2. **进程管理**：使用 `gunicorn`（Linux）或 `pm2` 管理进程
3. **环境变量**：将 `config.yaml` 中的敏感信息（API 密钥）改为环境变量读取
4. **鉴权**：增加 API 鉴权（当前所有接口无认证）
5. **路径限制**：限制可访问的 PDF 路径范围，防止任意文件读取
6. **速率限制**：对 LLM 调用增加速率限制，避免 API 配额耗尽

```powershell
# Linux 生产部署示例
gunicorn app:app -w 4 -k uvicorn.workers.UvicornWorker -b 0.0.0.0:8002
```

### 4.4 打包为独立 exe（PyInstaller）

适用于向**未安装 Python** 的 Windows 机器分发：生成的 exe 双击即可运行，
自动启动服务（127.0.0.1:8002）并打开浏览器，全部现有功能保持一致。

```powershell
cd "d:\PycharmProjects\SWNT agent-107\agent"
python build_exe.py                  # onefile 单文件（默认，~31 MB）
python build_exe.py --mode onedir    # onedir 单目录（启动更快）
```

**启动流程（exe 双击后）**：

```
双击 SWNT-Agent.exe
        ↓
run_exe.py（exe 入口）
  · frozen 模式：解压内置资源到临时目录
  · exe 同目录 config.yaml / SWNT_schema.json 优先覆盖内置版本
  · 端口占用检测（8002 被占时给出友好提示）
        ↓
启动 Uvicorn（127.0.0.1:8002，loop=asyncio / http=h11）
        ↓
服务就绪后自动打开默认浏览器
        ↓
使用方式与 python app.py 完全一致
```

**注意事项**：

- 产物位置：`agent/dist/SWNT-Agent.exe`；`build/`、`SWNT-Agent.spec` 为中间产物
- 修改 LLM 配置（API 密钥等）：把编辑后的 `config.yaml` 放到 exe 同目录即可，无需重新打包
- exe 内置打包时的 `config.yaml`（含 API 密钥），**不要把 exe 分发给不可信对象**
- 部分杀毒软件可能对 PyInstaller 单文件 exe 误报，onedir 模式可显著缓解

---

## 5. LLM 调用与重试机制

### 5.1 调用流程

```
_chat(provider, system_prompt, user_content)
    ↓
    构造 messages = [system, user]
    ↓
    循环 max_retries 次:
        ↓
        调用 OpenAI client.chat.completions.create()
        ↓
        尝试解析返回的 JSON
        ├─ 解析成功 → 返回 (parsed, raw)
        │
        ├─ 解析失败 + finish_reason == "length"（输出被截断）
        │   ├─ 尝试 _repair_truncated_json() 修复
        │   │   ├─ 修复成功 → 返回 (parsed, raw)
        │   │   └─ 修复失败 → 追加"请精简输出"提示，重试
        │   └─ 重试次数用尽 → 返回 (None, raw)
        │
        └─ 解析失败（非截断原因）→ 返回 (None, raw)
        
        异常处理:
        ├─ 超时/连接错误 → 指数退避重试（wait = 2^(attempt-1) 秒）
        └─ 其他错误（如鉴权失败）→ 直接抛出
```

### 5.2 客户端缓存

- `llm_client.py` 按 `(base_url, api_key)` 缓存 OpenAI 客户端实例（`_CLIENT_CACHE`），避免重复 TCP/TLS 握手。
- 缓存在进程生命周期内有效，重启服务后清空。

### 5.3 JSON 修复策略

`_repair_truncated_json()` 函数处理 LLM 输出被 `max_tokens` 截断的情况：

1. 去除 markdown 代码块标记（` ```json ... ``` `）
2. 逐字符扫描，找到最后一个"安全截断点"（值结束后的逗号或闭合括号）
3. 截断残余内容，去除尾逗号
4. 重新计算 `{}` 和 `[]` 的嵌套深度，补齐缺少的右括号
