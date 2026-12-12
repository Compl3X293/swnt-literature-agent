# SWNT 文献结构化抽取 Agent

面向单壁碳纳米管（SWNT）生长文献的端到端智能体流水线：
**PDF → 三阶段结构化抽取（candidate / resolve / review）→ QA 数据集 → RAG 检索 → 实验假设生成**。

配套 FastAPI Web 界面、Tkinter 桌面版与可双击运行的独立 exe。

## 功能总览

- **三阶段结构化抽取**：按 `SWNT_schema.json` 对每篇论文抽取
  `catalyst_property / support_material / synthesis_process / swnt_property` 四个模块；
  review 阶段基于 candidate 逐字证据与确定性校验规则核对事实。
- **QA 数据集生成**：以结构化结果为核心生成方法→结果因果问答，强制覆盖
  “催化剂 → 手性 / 直径 / 密度”映射；evidence 字段与原文做 grounding 校验。
- **RAG 检索**：结构化结果 + QA 对构建 BM25 知识库，支持独立检索、假设增强与文献对话。
- **实验假设 Agent**：提出 5 个假设 → 四维评分筛选 2 个 →（可选）1 轮批评-改进。
- **批量处理**：篇内模块并发 + 可配置的跨论文并发；manifest 指纹断点续传。
- **形态分类归档**、**分层模型提速**、**OCR 预处理**、**JSON 截断修复与自愈重试**。

## 目录结构

```
agent/                 应用主目录
  app.py               FastAPI 后端（Web 界面 / REST API）
  desktop_app.py       桌面版（Tkinter，四页面）
  pipeline.py          三阶段流水线 + manifest 断点续传 + 形貌分类
  llm_client.py        LLM 调用、JSON 解析/修复、QA 生成、重试与限流
  hypothesis_agent.py  实验假设 Agent
  rag_retriever.py     BM25 检索
  validators.py        领域确定性校验（手性金属性/百分比/直径区间）
  runtime_config.py    共享配置加载与解析
  io_utils.py          原子写工具
  ocr_client.py        OCR 预处理（可选）
  pdf_extractor.py     PyMuPDF 文本/图像抽取
  schema_loader.py     Schema 加载、提示词描述与轻量结构校验
  static/index.html    Web 前端（单文件 SPA）
  tests/               unittest 回归测试
  config.example.yaml  配置模板（入库）
  config.yaml          本地配置（含密钥，已被 .gitignore 忽略）
SWNT_schema.json       抽取目标 Schema（数据契约）
docs/                  设计/工作流/打包/性能/进度文档
```

## 快速开始（源码运行）

```powershell
cd agent
pip install -r requirements.txt

# 1) 复制配置模板并填写自己的 LLM 入口/密钥
copy config.example.yaml config.yaml

# 2A) Web 版
python app.py                    # http://127.0.0.1:8002 ，接口文档 /docs

# 2B) 桌面版
python run_desktop.py
```

配置优先级：`SWNT_CONFIG` 环境变量 > `agent/config.yaml`。
推荐用环境变量存放密钥（`api_key_env: SWNT_API_KEY`），不要把真实 Key 写进配置文件。

## 打包 exe

```powershell
cd agent
python build_exe.py              # Web 版 onefile
python build_exe.py --desktop    # 桌面版 onefile
```

构建脚本会检查 `config.yaml` 中是否残留真实 API Key；如确需携带当前配置打包，
追加 `--allow-live-keys`。**对外分发前请使用脱敏配置或环境变量方式**。

## 输出结构

每篇论文输出到 `<输出目录>/<title>/`：

```
schema.json                  Schema 副本
candidate_<module>.json      候选证据（逐字片段）
candidate_<module>.raw.txt   模型原始返回
resolve_<module>.raw.txt     结构化阶段原始返回
review_<module>.raw.txt      审核阶段原始返回
<title>_extract.json         最终结构化结果
<title>_qa.json              QA 数据集（含 grounded 标记）
_manifest.json               运行清单（schema 哈希/模型/耗时指纹，用于断点续传）
```

`_by_morphology/<类别>/` 下保存按 SWNT 形貌归档的结果副本。

## 测试

```powershell
cd agent
python -m unittest discover -s tests -v
```

覆盖：JSON 解析/截断修复、重试分类、领域校验、schema 轻量校验、标题唯一化、
上下文预算、流水线端到端（mock LLM）与 FastAPI 端点冒烟。

## 安全须知

- 本工具默认仅绑定 `127.0.0.1`，接口可读取本机文件路径，**请勿对外暴露**。
- `agent/config.yaml`、`.env`、`*.pem`、`*.key` 已被 `.gitignore` 忽略；
  如密钥曾进入工作区副本（如 dist 打包产物），请轮换密钥。
- 上传接口有大小限制（`upload_max_mb`，默认 200MB）。

## 文档

- [执行规则](docs/EXECUTION_RULES.md)
- [工作流](docs/WORKFLOW.md)
- [打包说明](docs/PACKAGING.md)
- [性能诊断](docs/PERFORMANCE.md)
- [项目进度](docs/PROJECT_PROGRESS.md)
- [更新思路](docs/UPDATE_IDEAS.md)
- [设计文档](docs/设计文档.md)
