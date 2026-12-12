# SWNT 文献结构化抽取 Agent — 项目文档

> 本目录包含项目的完整技术文档，涵盖执行规则、工作流、项目进度、文件索引与更新思路。

## 文档索引

| 文档 | 说明 |
|------|------|
| [执行规则](./EXECUTION_RULES.md) | 项目运行、构建、测试等需要遵循的规则与约定 |
| [工作流](./WORKFLOW.md) | 从开发到提交、部署等环节的标准流程 |
| [项目进度](./PROJECT_PROGRESS.md) | 现阶段已实现、更新或完成的功能 |
| [文件索引](./FILE_INDEX.md) | 项目目录结构、主要文件及其作用说明 |
| [更新思路](./UPDATE_IDEAS.md) | 后续可优化、重构或扩展的方向与建议 |
| [打包方案](./PACKAGING.md) | exe 打包完整方案（步骤、配置、venv 说明、故障排查） |
| [性能诊断](./PERFORMANCE.md) | API 调用性能诊断与优化方案（瓶颈定位、并发/缓存策略、监控指标） |
| [设计文档](./设计文档.md) | 系统设计文档（架构、模块、关键技术难点、扩展性） |

## 项目简介

本项目是一个 **SWNT（单壁碳纳米管）文献结构化抽取 Agent**，基于 FastAPI 构建 Web 后端，利用大语言模型（LLM）从科研 PDF 论文中自动提取与 SWNT 合成相关的结构化数据。

核心能力包括：

- **PDF 文本/图像抽取**：使用 PyMuPDF 从 PDF 中提取纯文本或按页渲染图像（供多模态 LLM 使用）
- **三阶段流水线**：candidate（候选证据抽取）→ resolve（结构化解析）→ review（审核修正），逐步提升抽取质量
- **OCR 预处理（可选）**：抽取前先调用 OpenAI 兼容的 OCR/视觉模型把 PDF 逐页转写为文本（`_ocr.txt`），适配扫描版文献；失败自动回退本地取文
- **JSON 解析自愈**：兼容代码围栏/截断/占位符/尾逗号等异常输出，解析失败自动纠错重试，避免 candidate/resolve/review/QA 因格式问题整篇失败
- **批量处理**：遍历文件夹内所有 PDF，逐个执行三阶段流水线，通过 NDJSON 流式推送进度
- **QA 数据集生成**：基于结构化抽取结果，生成碳纳米管合成相关的总结性问答对；强制覆盖"什么样的催化剂对应什么样的手性 / 直径 / 密度"映射问答（`catalyst_to_chirality` / `catalyst_to_diameter` / `catalyst_to_density`），LLM 遗漏时由结构化字段确定性补齐
- **实验假设 Agent**：基于前序 Agent 产出的结构化数据与 QA 问答对，每轮提出 5 个可实验验证的假设，经四维评分筛选出最优 2 个，再通过批评-改进循环迭代优化
- **RAG 检索模块**：将结构化数据与问答对数据集构建为 BM25 可检索知识库，支持独立关键词检索，并可增强实验假设 Agent 的各阶段证据 grounding
- **exe 打包发布**：通过 PyInstaller 打包为独立 exe（约 31 MB），目标机器无需安装 Python，双击即可运行并自动打开浏览器，全部功能与源码运行一致
- **桌面版原生 GUI**：Tkinter 原生界面 exe（约 33 MB，非网页），导航式四页面布局（文件处理 / JSON 列表 / 实验假设 / 文献对话）+ 蓝白视觉规范（主色 #1F6FC4、卡片式容器、标准 ✓ 复选框、主/次两级圆角按钮）；支持模型选择、最大页数设置（留空=全篇）、批量遍历文件夹（递归/QA 勾选）、JSON 索引表格查看、模拟实验输出筛选后的实验方案，以及带 RAG 检索与引用来源标注的文献对话
- **形貌自动分类**：按 SWNT morphology 将结果归入四类（SWNT powder / random network / horizontally aligned SWNT / Vertically aligned SWNT）
- **多 LLM 提供方**：支持通过 OpenAI 兼容接口接入多种模型（DeepSeek、Qwen、GLM 等），可配置纯文本或多模态模式
- **Web 前端**：提供单页 HTML 界面，支持路径输入、文件上传、批量处理、结果可视化与下载

## 技术栈

- **后端**：Python 3.x、FastAPI、Uvicorn、PyMuPDF、OpenAI Python SDK、PyYAML
- **前端**：原生 HTML / CSS / JavaScript（单文件，无构建步骤）
- **LLM 接口**：OpenAI 兼容的 `/v1/chat/completions` 协议
