# exe 打包方案（PyInstaller）

> 本文档提供把 SWNT 文献结构化抽取 Agent 打包为**独立 Windows 可执行文件**的完整方案：
> 双击即可运行，无需安装 Python 或任何依赖，全部现有功能（Web 界面、交互逻辑、
> 数据处理、全部 API）与源码运行完全一致。

---

## 1. 方案概览

### 1.1 打包产物

| 产物 | 位置 | 说明 |
|------|------|------|
| `SWNT-Agent.exe` | `agent/dist/` | **Web 版**：双击启动服务并自动打开浏览器（约 31 MB） |
| `SWNT-Agent-Desktop.exe` | `agent/dist/` | **桌面版**：双击直接打开原生 Tkinter 界面（非网页，约 33 MB） |

两个产物均为真正的 Windows PE 可执行文件（文件头 `MZ`），内置 Python
解释器 + 依赖 + 资源文件，目标机器无需安装 Python。

**桌面版界面功能**（`desktop_app.py`，原生 GUI，导航式四页面 + 蓝白视觉规范）：

- 导航栏四页面（同一时刻只显示一个，选中高亮）：文件处理 / JSON 列表 / 实验假设 / 文献对话
- 文件处理页：模型选择、最大页数（留空=全篇）、批量文件夹（递归与 QA 复选框）、开始/停止/刷新、处理日志
- JSON 列表页：输出 JSON 文件列表 + 点击文件展示的索引表格（名称/字段 · 值/内容 · 类型）
- 实验假设页：RAG 复选框、假设聚焦输入框、运行模拟实验（提出 5 个假设 → 筛选最优 2 个 → 迭代优化），输出筛选后的实验方案
- 文献对话页：带 RAG 的问答（气泡消息历史、输入框、发送/清空、回车发送），检索已收集文献库拼入上下文生成回答，附引用来源；无命中或 RAG 关闭时用模型自身知识回答并注明
- 视觉规范：主色 #1F6FC4 / 窗口背景 #F5F7FA / 卡片 #FFFFFF / 边框 #D9E2EC；标准 ✓ 复选框；主操作主色实底白字、次操作白底主色描边的圆角按钮
- 高 DPI 适配：启动时声明 Windows DPI 感知 + 按实际 DPI 设 `tk scaling` 与 `UI_SCALE`，高缩放屏幕（125%/150%）下字体清晰、自绘控件自适应放大，无发虚模糊

**桌面版打包命令**：

```powershell
.venv-build\Scripts\python.exe build_exe.py --desktop                # onefile（默认）
.venv-build\Scripts\python.exe build_exe.py --desktop --mode onedir  # onedir
```

桌面版自动 `--noconsole`（无控制台窗口），并排除 FastAPI/Uvicorn 等 Web
栈（桌面版直接调用 pipeline/hypothesis_agent，不需要 Web 服务器），启动失败
的堆栈写入 exe 同目录 `desktop_app_error.log` 便于排障。

> **如何区分真正的 exe 与"改后缀的假 exe"**：改后缀的 `.py` 文件只有几 KB，
> 双击报"不是有效的 Win32 应用程序"；真正的 PyInstaller 产物为几十 MB 且
> 文件头两个字节为 `MZ`（可用 `Get-Content dist\SWNT-Agent.exe -TotalCount 0 -Encoding Byte` 或
> 十六进制查看器验证）。

### 1.2 运行形态（本 Agent 属于哪种程序）

本 Agent 是 **Web 应用**（FastAPI 后端 + 浏览器前端），不是桌面 GUI，也不是纯命令行程序：

```
双击 SWNT-Agent.exe
   ↓
控制台窗口显示启动日志（窗口持续驻留，不会闪退）
   ↓
后台启动 Uvicorn 服务（127.0.0.1:8002）
   ↓
服务就绪后自动打开默认浏览器（无需手动输入网址）
   ↓
关闭控制台窗口或按 Ctrl+C 即停止服务
```

防闪退与窗口驻留机制见 [5.3 节](#53-防闪退与窗口驻留)。

### 1.3 涉及文件

| 文件 | 角色 | 是否修改现有功能 |
|------|------|------------------|
| `agent/run_exe.py` | exe 启动入口（新增）：资源准备、启动服务、自动开浏览器、防闪退 | 否 |
| `agent/build_exe.py` | 打包脚本（新增）：组装 PyInstaller 参数并执行 | 否 |
| `agent/app.py` 等 | 现有全部模块 | **零修改** |

---

## 2. 为什么必须在独立 venv 中构建（与 Anaconda 的关系）

### 2.1 本项目实测遇到的问题

在 Anaconda base 环境直接运行 PyInstaller 时**构建直接失败**：

```
ERROR: The 'pathlib' package is an obsolete backport of a standard library
package and is incompatible with PyInstaller. Please remove this package
(located in D:\Anaconda\lib\site-packages) using `conda remove`, then try again.
```

原因：Anaconda base 环境中残留了一个面向 Python 2/3.3 的过时 `pathlib` backport，
它遮蔽（shadow）了标准库 `pathlib`，PyInstaller 检测到后拒绝构建。

### 2.2 venv 与 Anaconda 环境的关系

```
D:\Anaconda（base 环境，日常开发用）
    │  python -m venv .venv-build
    ▼
agent/.venv-build（构建专用虚拟环境）
    · 基于 Anaconda 的 Python 3.9 解释器创建（共用解释器，不复制整个环境）
    · 拥有独立、干净的 site-packages
    · 仅安装 requirements.txt + pyinstaller
```

| 维度 | 说明 |
|------|------|
| **关系** | venv 是 Anaconda Python 的轻量隔离副本：共用解释器与标准库，但拥有独立的 site-packages |
| **对 Anaconda 的影响** | **零影响**。venv 内的安装/卸载不触碰 `D:\Anaconda`；删除 `.venv-build` 文件夹即完全移除 |
| **为何能解决冲突** | venv 的 site-packages 中没有 `pathlib` backport 等残留包，PyInstaller 只扫描 venv 的包路径 |
| **体积收益** | 干净 venv 只含项目实际依赖，exe 约 31 MB；若用 Anaconda 全环境打包，会混入大量无关包的钩子与二进制，体积显著膨胀且更易出现依赖缺失 |
| **潜在冲突** | 构建时必须**激活/使用 venv 的 python**（`.venv-build\Scripts\python.exe`）。若误用 `python`（指向 Anaconda base），会复现 pathlib 冲突或打进无关包 |

### 2.3 何时可以不用 venv

仅当系统 Python 环境本身干净（无 backport 残留、无 conda 特有包）时可直接打包。
本项目环境已实测存在冲突，**请始终使用 `.venv-build` 构建**。

---

## 3. 打包步骤（完整可复制）

### 3.1 创建构建 venv（一次性）

```powershell
cd "d:\PycharmProjects\SWNT agent-107\agent"

# 1. 创建独立构建环境（基于当前 Python 3.9，不影响 Anaconda）
python -m venv .venv-build

# 2. 安装项目依赖 + PyInstaller（wheels 均来自 pip 缓存/官方源）
.venv-build\Scripts\python.exe -m pip install -r requirements.txt "pyinstaller>=6.0"

# 3. 验证依赖完整
.venv-build\Scripts\python.exe -c "import PyInstaller, fitz, fastapi, uvicorn, openai, yaml; print('OK')"
```

> 注意：若 pip 安装被中断，site-packages 可能残留半安装的包导致后续
> `OSError: [safe-delete]`。处理方式：删除 `.venv-build` 后从 3.1 重新执行。

### 3.2 执行打包

```powershell
cd "d:\PycharmProjects\SWNT agent-107\agent"

# 方式一：默认 onefile 单文件（推荐分发用，~31 MB）
.venv-build\Scripts\python.exe build_exe.py

# 方式二：onedir 单目录（启动快 2–5 倍，需整文件夹分发）
.venv-build\Scripts\python.exe build_exe.py --mode onedir

# 方式三：无控制台窗口（纯后台运行，排障时不建议）
.venv-build\Scripts\python.exe build_exe.py --noconsole
```

`build_exe.py` 已内置：PyInstaller 缺失自动安装、失败时非零退出码。

### 3.3 验证产物

```powershell
cd "d:\PycharmProjects\SWNT agent-107\agent"

# 1. 确认是真正的 PE 可执行文件（输出应为 MZ，体积约 31 MB）
Get-Item dist\SWNT-Agent.exe | Select-Object Name, @{N='MB';E={[math]::Round($_.Length/1MB,1)}}

# 2. 双击 dist\SWNT-Agent.exe（或在资源管理器中打开）
#    预期：控制台窗口出现 → 约 3–10 秒后浏览器自动打开 http://127.0.0.1:8002

# 3. 接口冒烟测试（另开一个 PowerShell）
Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8002/api/configs   # 200 + providers 列表
Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8002/              # 200 + 前端 HTML
Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8002/api/schema    # 200 + 4 模块
```

### 3.4 分发

只需拷贝 **一个文件** `SWNT-Agent.exe` 到目标 Windows 机器（Win10/11 x64），
双击即可运行。目标机器**不需要**安装 Python、Anaconda、任何 pip 包。

可选：在 exe 同目录放置自定义 `config.yaml`（改 API 密钥/增删 LLM 提供方）或
`SWNT_schema.json`（换 Schema），无需重新打包。

> **注意**：exe 读取的是**打包时内嵌**的 `config.yaml`（不是源码目录里的那份）。
> 修改源码 `agent/config.yaml` 必须重新打包才会生效；不想重打包时，把修改后的
> `config.yaml` 复制到 exe 同目录并重启即可覆盖。exe 首次运行会自动把内置默认
> `config.yaml` 导出到同目录，启动日志会标明当前生效的是哪份配置与模型数量，
> 便于排查"模型下拉没有新选项"。
>
> **升级提示（重要）**：exe 同目录已存在的旧 `config.yaml` **会覆盖新版内置配置**。
> 升级 exe 后若发现新增配置项（如 `ocr`、`stage_providers`、`pipeline_schedule`）不生效，
> 请删除或手动合并该目录下的 `config.yaml`，再重启 exe。

### 1.2 密钥安全（防止 config.yaml 泄露 API Key）

| 风险 | 说明与规避 |
|------|-----------|
| exe 内嵌密钥 | exe 打包时会把 `config.yaml` 一起打入，**任何拿到 exe 的人都能提取其中密钥**。对外分发请使用脱敏配置打包，或让使用者自备配置 |
| 运行时写出密钥 | **旧版** exe 会在同目录自动导出含真实密钥的 `config.yaml`；**现已修复**：只生成脱敏模板 `config.example.yaml`（`api_key → YOUR_API_KEY_HERE`），绝不再写出真实密钥 |
| 密钥写入仓库 | `.gitignore` 已忽略 `agent/config.yaml`、`.env`、`*.pem`、`*.key` 等；`agent/config.example.yaml` 为脱敏模板可安全入库 |
| 本地文件残留 | `desktop_settings.json`（仅路径）与 `llm_perf.ndjson`（调用统计，无密钥）现写入 `%LOCALAPPDATA%\SWNT-Agent\`，不再散落在 exe 目录 |

**推荐的密钥管理方式（三选一）**：

```yaml
# 方式 A（推荐）：密钥只放环境变量，配置文件不含密钥
llm_providers:
  - name: my-llm
    base_url: https://.../v1
    api_key_env: SWNT_API_KEY
```
```yaml
# 方式 B：占位符，启动时从环境变量展开
    api_key: "${SWNT_API_KEY}"
```
```powershell
# 方式 C：exe 启动前指定外部配置文件（优先级最高，可放在仓库外）
$env:SWNT_CONFIG = "D:\secrets\swnt-config.yaml"
.\SWNT-Agent-Desktop.exe
```

**配置来源优先级**：`SWNT_CONFIG` 环境变量 → exe 同目录 `config.yaml` → exe 内置配置。

---

## 4. 打包配置详解（build_exe.py 做了什么）

| 配置 | 值 | 作用 |
|------|-----|------|
| 入口脚本 | `run_exe.py` | 而非 `app.py`：需在导入 app 前完成 frozen 资源准备 |
| `--add-data` | `static/index.html → static/`、`config.yaml → .`、`../SWNT_schema.json → .` | 前端页面、LLM 配置、Schema 打进 exe |
| `--collect-submodules uvicorn` | 全部 uvicorn 子模块 | uvicorn 按需动态导入（loops/protocols 等），frozen 模式下静态分析检测不到，缺此项会运行时 `ImportError` |
| `--exclude-module` | tkinter/matplotlib/pandas/scipy/PyQt 等 | 排除无关大模块，控制体积 |
| `--onefile` / `--onedir` | 默认 onefile | 体积与启动速度的权衡（见下表） |
| `loop="asyncio"` / `http="h11"` | `run_exe.py` 中显式指定 | 避免 uvicorn 的 auto 自动选择机制在 frozen 模式下动态导入失败 |
| `multiprocessing.freeze_support()` | `run_exe.py` 首行调用 | PyInstaller frozen 模式下多进程安全必需 |

**onefile 与 onedir 权衡**：

| 模式 | 产物 | 体积 | 启动 | 适用 |
|------|------|------|------|------|
| onefile（默认） | 单个 exe | ~31 MB | 首次 3–10 秒（解压到临时目录） | 分发最简单 |
| onedir | `SWNT-Agent\` 文件夹 | 相近 | 快 2–5 倍 | 高频本机使用；杀毒误报更少 |

---

## 5. 关键问题的处理机制

### 5.1 路径问题

**问题**：`app.py` 以 `BASE_DIR = Path(__file__).parent` 定位
`config.yaml`、`static/index.html`、`../SWNT_schema.json`；PyInstaller onefile
运行时文件解压在临时目录 `sys._MEIPASS`，与源码目录结构不同。

**处理**（全部在 `run_exe.py` 中完成，`app.py` 零修改）：

1. frozen 模式下 `app.py` 的 `__file__` 自动位于 `_MEIPASS` 内，
   `config.yaml` 与 `static/` 按 `--add-data` 目标位置放入即被正确找到
2. `SWNT_schema.json` 按 `app.py` 期望的 `BASE_DIR/../SWNT_schema.json`
   （即 `_MEIPASS` 上级）由 `_prepare_resources()` 复制到位
3. exe 同目录的用户文件（`config.yaml` / `SWNT_schema.json`）优先级最高，
   实现免重打包的配置覆盖
4. 路径含空格（如本项目 `SWNT agent-107`）已实测无影响：所有路径均按绝对路径处理

### 5.2 编码问题

**问题**：Windows 控制台默认代码页（GBK/cp1252）下，中文输出或重定向流
可能触发 `UnicodeEncodeError`；JSON 输出需保持 UTF-8。

**处理**：

- `run_exe.py` 启动即对 `sys.stdout/stderr` 执行 `reconfigure(errors="replace")`：
  无法编码的字符用替换符显示，**宁可显示异常也不崩溃**
- 全部 JSON 落盘使用 `ensure_ascii=False` + UTF-8（既有约定，不变）
- API 响应由 FastAPI/Starlette 统一按 UTF-8 处理，与源码运行一致

### 5.3 防闪退与窗口驻留

本 Agent 为 Web 服务型程序，控制台窗口即为服务进程本体，正常情况下**永不自动退出**。
异常场景的处理：

| 场景 | 行为 |
|------|------|
| 正常运行 | 窗口驻留显示 Uvicorn 日志，关闭窗口/Ctrl+C 停止 |
| 端口 8002 被占用 | 打印友好提示 + `input()` 等待回车，**窗口不关闭** |
| 启动时致命异常（依赖缺失等） | 打印完整堆栈 + `input()` 等待回车，**窗口不关闭** |
| Ctrl+C | 优雅退出，打印"已停止" |

### 5.4 依赖缺失问题

| 措施 | 说明 |
|------|------|
| `--collect-submodules uvicorn` | 解决 uvicorn 动态导入子模块在 frozen 下缺失（最高频问题） |
| 显式 `loop="asyncio"` / `http="h11"` | 避免运行时 auto 选择触发未打包模块 |
| PyInstaller hooks-contrib | 自带 PyMuPDF(fitz)/pydantic v2/openai 的收集钩子 |
| 干净 venv 构建 | 从源头避免 Anaconda 残留包被打包或冲突 |
| 实测冒烟验证 | 每次打包后执行 3.3 节验证（configs/page/schema 三接口 200） |

### 5.5 杀毒软件 / SmartScreen 误报

PyInstaller 单文件 exe 是误报重灾区（自解压 + 嵌入解释器的特征类似加壳）：

1. **Windows SmartScreen**（首次运行"已保护你的电脑"）→ 点击"更多信息"→"仍要运行"
2. **杀毒软件拦截/隔离** → 将 `SWNT-Agent.exe` 加入白名单/信任区
3. **根治方案**：改用 `--mode onedir`（误报率显著下降），或对 exe 做代码签名

---

## 6. 常见故障排查

| 现象 | 原因 | 解决 |
|------|------|------|
| 双击报"不是有效的 Win32 应用程序" | 拿到的是改后缀的 `.py`，不是 PyInstaller 产物 | 使用 `agent/dist/SWNT-Agent.exe`（31 MB、文件头 `MZ`） |
| 双击后窗口一闪而过 | 旧版本无防闪退保护，或被杀毒软件终止 | 用本方案重新打包（已内置 `input()` 等待）；检查杀毒白名单 |
| 打包时报 pathlib 不兼容 | 在 Anaconda base 环境直接构建 | 使用 `.venv-build\Scripts\python.exe build_exe.py` |
| 打包时报 `[safe-delete] OSError` | venv 中 pip 安装曾被中断，残留半安装包 | 删除 `.venv-build` 重建（见 3.1） |
| 运行报 uvicorn 相关 ImportError | 缺 `--collect-submodules uvicorn` | 使用 `build_exe.py`（已内置），勿手敲精简命令 |
| 端口被占用提示 | 已有实例在运行 | 关闭旧窗口，或直接访问 http://127.0.0.1:8002 |
| 浏览器未自动打开 | 服务启动超过 90 秒（老机器+杀毒扫描） | 手动访问 http://127.0.0.1:8002 |
| 修改了 exe 同目录 config.yaml 不生效 | 改错了位置/文件名 | 必须与 exe 同目录且名为 `config.yaml` |

---

## 7. 维护与更新

- **修改了源码/前端/config 后**：重新执行 3.2 节打包命令即可（约 1 分钟）
- **中间产物**：`agent/build/`、`agent/SWNT-Agent.spec`、`agent/build_log.txt` 可随时删除，
  不影响 exe 运行
- **`.venv-build` 建议保留**：保留可秒级重建；删除后按 3.1 节重建即可
- **安全提醒**：exe 内置打包时的 `config.yaml`（含 API 密钥），仅分发给可信对象；
  对外分发建议先制作一份脱敏 config 并重新打包
