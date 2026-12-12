# 执行规则

> 本文档描述项目运行、构建、测试等需要遵循的规则与约定。

---

## 1. 环境要求

### 1.1 Python 版本

- Python **3.9+**（代码使用了 `typing.Optional`、f-string 等特性，`dict | dict` 类型合并语法未使用，3.8 理论可行但建议 3.9+）

### 1.2 系统依赖

- **PyMuPDF (fitz)**：需要系统安装 MuPDF 运行时（pip 安装的 `PyMuPDF` wheel 已自带，一般无需额外系统依赖）
- **操作系统**：Windows / macOS / Linux 均可；当前开发环境为 Windows（PowerShell）

### 1.3 Python 依赖

依赖清单见 `agent/requirements.txt`：

```
fastapi>=0.110
uvicorn[standard]>=0.27
openai>=1.12
PyMuPDF>=1.24
PyYAML>=6.0
python-multipart>=0.0.9
```

---

## 2. 安装与运行

### 2.1 安装依赖

```powershell
cd "d:\PycharmProjects\SWNT agent-107\agent"
pip install -r requirements.txt
```

### 2.2 配置 LLM 提供方

编辑 `agent/config.yaml`，配置 `llm_providers` 列表。每个提供方需包含：

| 字段 | 说明 |
|------|------|
| `name` | 提供方名称（唯一标识，前端下拉列表显示） |
| `base_url` | OpenAI 兼容 API 地址 |
| `api_key` | API 密钥 |
| `model` | 模型名称 |
| `modal` | `text`（纯文本模式）或 `vision`（多模态，发送页面图像） |
| `temperature` | 采样温度（建议 0.0–0.1，保证抽取一致性） |
| `max_tokens` | 单次响应最大 token 数（建议 16000，避免输出截断） |
| `timeout` | 请求超时秒数（建议 300 以上，长论文需更久） |
| `max_retries` | 超时/连接错误自动重试次数（默认 3） |

`default_provider` 指定默认使用的提供方名称。

### 2.3 配置 Schema

`config.yaml` 中的 `schema_path` 指向抽取目标结构文件（相对于配置文件所在目录）：

```yaml
schema_path: ../SWNT_schema.json
```

当前使用项目根目录下的 `SWNT_schema.json`，包含 4 个顶层模块：`catalyst_property`、`support_material`、`synthesis_process`、`swnt_property`。

### 2.4 启动服务

```powershell
cd "d:\PycharmProjects\SWNT agent-107\agent"
python app.py
```

或使用 uvicorn：

```powershell
uvicorn app:app --reload --host 127.0.0.1 --port 8002
```

启动后：

- **Web 界面**：http://127.0.0.1:8002
- **API 文档（Swagger）**：http://127.0.0.1:8002/docs

### 2.5 端口约定

- 默认端口 **8002**（硬编码在 `app.py` 的 `__main__` 块中）

### 2.6 OCR 预处理配置（可选）

在 `config.yaml` 的 `ocr` 段显式配置 OCR/视觉模型入口、模型名与 API Key：

```yaml
ocr:
  enabled: true                 # 开启后所有 PDF 先 OCR 再抽取（失败自动回退本地取文）
  base_url: https://api.llm.ustc.edu.cn/v1
  api_key: sk-xxxx
  model: glm-5.3-flash          # 你的 OCR / 视觉模型名
  modal: vision
  temperature: 0.0
  max_tokens: 8000
  timeout: 300
  max_retries: 2
  dpi: 150                      # 页面渲染分辨率
  max_pages: null               # 仅 OCR 前 N 页；null = 遵循批次最大页数
```

- 启用后产物：`<title>_ocr.txt`（带页标记的 OCR 文本）、`<title>_ocr.raw.txt`（原始返回）
- OCR 失败会发出 `ocr_error` 事件并回退 PyMuPDF 本地取文，不中断批量处理
- 默认 `enabled: false`；确认模型与 Key 可用后再开启

### 2.7 密钥与配置来源（安全约定）

**配置来源优先级**（`run_exe._prepare_resources`）：

```
SWNT_CONFIG 环境变量（指向外部 config.yaml）
        ↓ 未设置
exe 同目录 config.yaml（用户自备）
        ↓ 不存在
exe 内置 config.yaml（打包时）
```

**密钥禁止落盘/入库**：

- exe **不会**在磁盘写出含真实密钥的 `config.yaml`；同目录只会生成脱敏模板
  `config.example.yaml`（`api_key → YOUR_API_KEY_HERE`）
- 仓库中 `agent/config.yaml`、`.env`、`*.pem`、`*.key` 已被 `.gitignore` 忽略；
  `agent/config.example.yaml` 为可入库的脱敏模板
- 推荐把密钥放在环境变量：provider 配置 `api_key_env: SWNT_API_KEY`（或
  `api_key: "${SWNT_API_KEY}"`），`llm_client._resolve_api_key()` 启动时解析；
  OCR 段同样支持 `api_key_env`
- 运行时非敏感文件（`desktop_settings.json`、`llm_perf.ndjson`）在 exe 模式下写入
  `%LOCALAPPDATA%\SWNT-Agent\`，不污染 exe 所在目录
- **对外分发 exe 前**：用脱敏配置（密钥置空/占位）打包，或直接分发
  `config.example.yaml` + 让使用者自备密钥

---

## 3. 构建规则

### 3.1 无独立构建步骤（源码运行）

- 本项目为纯 Python 后端 + 静态 HTML 前端，源码运行时**无编译/打包步骤**。
- 前端 `agent/static/index.html` 为单文件 SPA，由 FastAPI 直接通过 `FileResponse` 返回，无需构建工具。

### 3.2 exe 打包（PyInstaller）

将项目打包为**无需 Python 环境即可双击运行**的独立 exe：

```powershell
cd "d:\PycharmProjects\SWNT agent-107\agent"
python build_exe.py                  # Web 版 onefile（默认）
python build_exe.py --mode onedir    # Web 版 onedir（启动更快）
python build_exe.py --noconsole      # 附加选项：Web 版不显示控制台窗口
python build_exe.py --desktop        # 桌面版 onefile（原生 Tkinter 界面，自动 noconsole）
```

**打包要点**：

- **密钥护栏**：`build_exe.py` 会扫描 `config.yaml`，发现真实 `api_key` 时拒绝打包；
  如需携带当前配置本地自用，追加 `--allow-live-keys`。对外分发请改用
  `api_key_env` / 脱敏配置。
- 入口为 `run_exe.py`（非 `app.py`）：负责 frozen 模式下的资源准备、启动 Uvicorn 服务（127.0.0.1:8002，与 `python app.py` 行为一致）、服务就绪后自动打开浏览器
- 打包内容：全部 Python 依赖 + `static/index.html` + `config.yaml` + `SWNT_schema.json`，所有现有功能（界面/交互/数据处理/全部 API）保持一致
- `app.py` 及其他现有模块**零修改**：exe 模式下由 `run_exe.py` 把资源放到 `app.py` 期望的路径上
- **配置覆盖**：exe 同目录放置自定义 `config.yaml` 或 `SWNT_schema.json` 可覆盖内置版本，无需重新打包
- PyInstaller 缺失时 `build_exe.py` 自动安装；若系统 Python 环境存在冲突包（如过时的 `pathlib` backport），建议在干净 venv 中执行打包
- 产物：`agent/dist/SWNT-Agent.exe`（onefile，约 31 MB）；`build/` 与 `SWNT-Agent.spec` 为中间产物，可删除

**体积与启动速度的权衡**：

| 模式 | 产物形态 | 体积 | 启动速度 | 适用场景 |
|------|----------|------|----------|----------|
| onefile（默认） | 单个 exe | ~31 MB | 首次 3–10 秒（需解压） | 分发最简单，双击即用 |
| onedir | 文件夹内含 exe | 相近 | 快 2–5 倍 | 高频使用，整文件夹拷贝 |

### 3.3 目录结构约定

- `agent/` 目录为应用主目录，所有 Python 模块与配置文件均在此目录下。
- `agent/static/` 存放前端静态文件。
- Schema 文件（`SWNT_schema.json`）位于项目根目录，通过 `config.yaml` 中的相对路径引用。

---

## 4. 测试规则

### 4.1 自动化测试（已建立）

- 回归测试位于 `agent/tests/`，使用标准库 `unittest`（无额外依赖）：

```powershell
cd agent
python -m unittest discover -s tests -v
```

- 覆盖范围：JSON 解析/截断修复、重试分类、领域确定性校验（手性/百分比/直径区间）、
  schema 轻量校验、标题唯一化、假设上下文预算、三阶段流水线端到端（mock LLM，
  不访问网络）、FastAPI 端点冒烟（TestClient + SWNT_CONFIG 临时配置）。
- 修改 `pipeline` / `llm_client` / `validators` / API 层后必须先跑通测试再提交。

### 4.2 手动验证流程

1. 启动服务后打开 http://127.0.0.1:8002
2. 在"1. 选择文献与模型"区域选择 LLM 提供方
3. 输入 PDF 绝对路径或上传 PDF 文件
4. 勾选/不勾选"三阶段流水线"，点击抽取按钮
5. 检查返回的 JSON 结果是否符合 `SWNT_schema.json` 定义的结构
6. 可在"2. 批量遍历文件夹"区域输入 `SWNT Growth demo` 文件夹路径进行批量测试

### 4.3 验证用例

- `SWNT Growth demo/` 目录下已有 2 篇论文的完整抽取结果，可作为参照：
  - `li-et-al-2022-kinetics-controlled-growth-of-metallic-single-_5a11a61e/` — CoRe4 催化剂生长金属型 SWNT
  - `sciadv.adn6519/` — Ru/SiO2 催化剂生长 SWNT 粉末
- `other work example/` 目录下有使用扩展 schema（`schema.final.json`）的抽取示例（Cu-ZSM-5 催化剂体系）

---

## 5. 编码约定

### 5.1 Python 代码风格

- 使用中文 docstring 描述模块/函数用途
- 类型注解：使用 `typing.Optional`、`typing.Iterator` 等
- 错误处理：API 层捕获异常并转换为 `HTTPException`；LLM 调用层有自动重试机制
- 日志：使用 Python `logging` 模块（`llm_client.py` 中定义了 `logger`）

### 5.2 JSON 输出约定

- 所有 JSON 输出使用 `ensure_ascii=False`，保留中文/特殊字符
- 缩进格式：`indent=2`
- 文件编码：UTF-8

### 5.3 文件命名约定

- 抽取结果文件夹名由 PDF 文件名生成（`_safe_title` 函数）：
  - 替换非法字符 `<>:"/\|?*` 为 `_`
  - 截断到 60 字符并追加 8 字符 MD5 哈希后缀（避免 Windows MAX_PATH 限制）
- 每篇论文的输出文件命名模式：
  - `schema.json` — Schema 副本
  - `candidate_<module>.json` / `candidate_<module>.raw.txt` — 候选阶段输出
  - `resolve_<module>.raw.txt` — 解析阶段原始输出
  - `review_<module>.raw.txt` — 审核阶段原始输出
  - `<title>_extract.json` — 最终合并抽取结果
  - `<title>_qa.json` / `<title>_qa.raw.txt` — QA 数据集

---

## 6. 安全注意事项

### 6.1 API 密钥

- `config.yaml` 中包含明文 API 密钥，**不应提交到公开版本控制系统**。
- 如需公开项目，应将 `config.yaml` 加入 `.gitignore`，并提供 `config.yaml.example` 模板。

### 6.2 文件路径访问

- `/api/extract` 和 `/api/extract_batch` 接受服务端本机文件路径，**仅限本机使用**。
- 如部署到公网，需增加路径白名单或鉴权机制，防止任意文件读取。

### 6.3 临时文件

- 上传的 PDF 文件会写入系统临时目录，处理完成后立即删除（`os.unlink`）。
- 删除操作在 `finally` 块中执行，确保异常时也能清理。
