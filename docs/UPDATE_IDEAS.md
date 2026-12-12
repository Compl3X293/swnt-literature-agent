# 更新思路

> 本文档提出后续可优化、重构或扩展的方向与建议。

---

## 1. 工程化改进

### 1.1 版本控制

**现状**：项目已初始化 Git 仓库，`.gitignore` 已覆盖密钥、虚拟环境、打包产物与大体量语料；
`config.yaml` 已被忽略（密钥不再入库），并提供脱敏模板 `config.example.yaml`。
构建脚本新增密钥护栏（检测到真实 `api_key` 时拒绝打包，可用 `--allow-live-keys` 覆盖）。

**建议**：
- 建立分支策略（main / develop / feature-*）
- 在 CI 中运行 `python -m unittest discover -s tests` 与密钥扫描

### 1.2 自动化测试

**现状**：无任何自动化测试。

**建议**：
- 使用 `pytest` 搭建测试框架
- **单元测试**：
  - `schema_loader.py`：测试 `describe_schema()`、`top_level_modules()` 对各种 schema 结构的输出
  - `llm_client.py`：测试 `parse_json()` / `parse_json_array()` 对各种格式（纯 JSON、markdown 代码块、前后多余文本）的解析
  - `llm_client.py`：测试 `_repair_truncated_json()` 对各种截断场景的修复
  - `pipeline.py`：测试 `_safe_title()` 文件名生成、`_morphology_category()` 分类逻辑
- **集成测试**：
  - 使用 `httpx` + FastAPI `TestClient` 测试各 API 端点
  - Mock LLM 返回，验证三阶段流水线端到端流程
- **测试覆盖率**：使用 `pytest-cov`，目标覆盖率 > 80%

### 1.3 日志系统

**现状**：仅 `llm_client.py` 使用 `logging` 模块，日志输出到控制台。

**建议**：
- 统一配置 logging（格式、级别、输出位置）
- 增加文件日志（按日期轮转）
- 记录关键事件：API 请求/响应、LLM 调用耗时、重试次数、截断修复、批量处理进度
- 可选：接入结构化日志（如 `structlog`）便于后续分析

### 1.4 配置管理

**现状**：所有配置在 `config.yaml` 中，API 密钥明文存储。

**建议**：
- 敏感信息（API 密钥）改为环境变量读取：
  ```python
  import os
  api_key = os.getenv("LLM_API_KEY", provider.get("api_key"))
  ```
- 支持多环境配置（dev / prod）：`config.dev.yaml` / `config.prod.yaml`
- 端口、主机等运行参数支持命令行参数或环境变量覆盖

### 1.5 错误处理与监控

**现状**：API 层捕获异常返回 `HTTPException`，无全局错误监控。

**建议**：
- 增加全局异常处理中间件，统一错误响应格式
- 对 LLM 调用失败、JSON 解析失败等常见错误增加更详细的错误码与提示
- 可选：接入 Sentry 等错误监控服务

---

## 2. 性能优化

### 2.1 批量处理并行化

**现状**：单篇内的四个模块已支持并发（`pipeline_module_workers` + `batch` 三批调度）；
跨论文并发已提供 `batch_paper_workers`（默认 1 = 逐篇，建议按网关限速调为 2-4）。
批量处理已支持 manifest 指纹断点续传（Web 与桌面版一致）。

**建议**：
- 使用 asyncio + httpx 替代线程池，降低线程开销
- 基于 provider 的 `max_concurrency` 做全局限流（已支持，可按网关实测调整）
- 进度推送改为异步队列（当前为线程队列 + NDJSON 流）

### 2.2 PDF 内容缓存

**现状**：每次抽取都重新从 PDF 提取文本/图像。

**建议**：
- 对已处理过的 PDF 缓存提取结果（基于文件路径 + 修改时间 + 文件大小的哈希）
- 避免重复处理同一 PDF（尤其调试时频繁重试）

### 2.3 LLM 调用优化

**现状**：三阶段流水线中 resolve 和 review 阶段都会传入完整的 paper_content（全文/全图），token 消耗大。

**建议**：
- resolve 阶段：仅传入 candidate 阶段提取的片段 + schema，不再传全文（candidate 已包含相关原文）
- review 阶段：仅传入 resolved JSON + schema，不传全文（审核结构合规性，不需要原文）
- 对 vision 模式：降低图像 DPI 或仅发送关键页面（含图表的页面）
- 支持 LLM 流式返回（`stream=True`），提前解析部分 JSON

### 2.4 前端性能

**现状**：批量处理时所有进度行都渲染到 DOM，大量 PDF 时可能卡顿。

**建议**：
- 限制显示行数（虚拟滚动）
- 批量处理结果支持导出为 CSV/Excel 汇总报告

---

## 3. 功能扩展

### 3.1 多 Schema 支持

**现状**：仅支持单一 Schema（`SWNT_schema.json`），切换需手动修改 `config.yaml`。`other work example/` 中有扩展 Schema `schema.final.json` 但未集成。

**建议**：
- 支持多 Schema 管理：在 `config.yaml` 中配置多个 schema，前端可选择
- API 端点增加 `schema_name` 参数，动态加载对应 Schema
- Schema 版本管理：记录 schema 变更历史，支持按版本抽取

### 3.2 结果存储与查询

**现状**：抽取结果以 JSON 文件形式存储在文件夹中，无统一索引或查询能力。

**建议**：
- 将抽取结果存入数据库（SQLite / PostgreSQL / MongoDB），便于查询与统计
- 建立论文-催化剂-手性-形貌的关联索引
- 支持按催化剂类型、手性、形貌、温度等条件检索
- 提供 REST API 查询接口

### 3.3 结果可视化与导出

**现状**：前端仅展示 JSON 树视图和 QA 卡片。

**建议**：
- 增加统计图表：手性分布饼图、温度分布直方图、催化剂类型统计
- 支持导出为 Excel/CSV 汇总表（多篇论文的关键字段对比）
- 支持导出为知识图谱（催化剂-条件-产物关系图）

### 3.4 论文去重与增量处理

**现状**：批量处理会重复处理已处理过的 PDF。

**建议**：
- 记录已处理 PDF 列表（基于文件哈希）
- 批量处理时自动跳过已处理的 PDF（可选强制重新处理）
- 支持增量处理：仅处理新增的 PDF

### 3.5 抽取质量评估

**现状**：三阶段流水线的 review 阶段由 LLM 自行审核，无人工校验机制。

**建议**：
- 增加 confidence score：LLM 返回中要求标注各字段的置信度
- 支持人工审核界面：展示抽取结果与原文对照，标记正确/错误
- 抽取质量统计：按模块/字段统计 PASS 率、常见错误类型

### 3.6 多论文对比分析

**现状**：每篇论文独立处理，无跨论文分析。

**建议**：
- 提取完成后支持多篇论文结果对比（同一催化剂不同条件、同一手性不同催化剂等）
- 生成综述性统计报告
- 支持基于抽取数据的文献聚类分析

---

## 4. 代码重构

### 4.1 模块化拆分

**现状**：`app.py` 包含所有 API 端点定义（342 行），`llm_client.py` 包含所有 LLM 相关逻辑（458 行）。

**建议**：
- `app.py` 拆分为 `main.py`（应用创建）+ `routers/` 目录（按功能分组路由）
- `llm_client.py` 拆分为：
  - `client.py` — OpenAI 客户端管理
  - `prompts.py` — 系统提示词常量
  - `single_extract.py` — 单次抽取
  - `pipeline_stages.py` — 三阶段函数
  - `qa_generator.py` — QA 生成
  - `json_utils.py` — JSON 解析与修复

### 4.2 数据模型规范化

**现状**：请求模型定义在 `app.py` 中，响应无统一模型。

**建议**：
- 使用 Pydantic 定义统一的请求/响应模型
- 将 Schema 相关的数据模型抽象为 Pydantic 类
- 增加响应模型定义，改善 API 文档质量

### 4.3 配置验证

**现状**：`config.yaml` 加载后无结构验证，配置错误在运行时才暴露。

**建议**：
- 使用 Pydantic Settings 或 `pydantic.BaseModel` 定义配置 schema
- 启动时验证配置完整性（必填字段、URL 格式、模型名称等）
- 提供清晰的配置错误提示

### 4.4 前端模块化

**现状**：`index.html` 为单文件（645 行），HTML/CSS/JS 全部内联。

**建议**：
- 将 JavaScript 提取为独立 `.js` 文件
- 将 CSS 提取为独立 `.css` 文件
- 可选：引入轻量前端框架（如 Vue 3 CDN 版）改善可维护性
- 增加前端构建步骤（可选，使用 Vite/esbuild）

---

## 5. 部署与运维

### 5.1 容器化

**现状**：无 Docker 支持。

**建议**：
- 添加 `Dockerfile`：
  ```dockerfile
  FROM python:3.11-slim
  WORKDIR /app
  COPY agent/requirements.txt .
  RUN pip install --no-cache-dir -r requirements.txt
  COPY agent/ .
  COPY SWNT_schema.json ../SWNT_schema.json
  EXPOSE 8002
  CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8002"]
  ```
- 添加 `docker-compose.yml`，支持一键启动
- 使用 `.env` 文件管理 API 密钥

### 5.2 CI/CD

**现状**：无 CI/CD 配置。

**建议**：
- GitHub Actions 配置：
  - lint（ruff / flake8）
  - type check（mypy）
  - test（pytest）
  - build Docker image
- 自动部署到测试/生产环境

### 5.3 鉴权与安全

**现状**：所有 API 无鉴权，PDF 路径接口可读取服务端任意文件。

**建议**：
- 增加 API Key 鉴权（Header / Bearer Token）
- PDF 路径接口增加路径白名单（仅允许指定根目录下的文件）
- 上传接口增加文件大小限制与类型校验
- 增加 CORS 配置（当前未配置，生产环境需限制来源）

---

## 6. 优先级建议

| 优先级 | 改进项 | 理由 |
|--------|--------|------|
| P0（紧急） | ~~API 密钥改为环境变量~~（已完成：api_key_env + 构建护栏；建议轮换已出现在工作区的旧密钥） | 安全风险 |
| P0（紧急） | ~~初始化 Git + .gitignore~~（已完成） | 基础工程化 |
| P1（高） | ~~批量处理并行化~~（已完成：篇内并发 + 可选跨论文并发） | 168 篇论文串行处理耗时过长 |
| P1（高） | ~~自动化测试框架~~（已完成：unittest 回归集） | 保证代码质量与重构安全 |
| P1（高） | LLM 调用 token 优化（resolve 仍传全文，可改为只传 candidate 片段 + 关键页） | 降低成本 |
| P2（中） | 多 Schema 支持 | 已有扩展 Schema 需求（other work example） |
| P2（中） | 结果存入数据库 | 便于查询与统计分析 |
| P2（中） | Docker 容器化 | 简化部署 |
| P2（中） | 代码模块化拆分 | 提升可维护性 |
| P3（低） | 前端模块化 | 当前单文件可维护，规模增大后再拆 |
| P3（低） | 结果可视化图表 | 增强用户体验 |
| P3（低） | 多论文对比分析 | 高级分析功能 |
