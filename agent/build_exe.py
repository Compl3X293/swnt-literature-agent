"""把 SWNT 文献结构化抽取 Agent 打包为可直接运行的 exe（PyInstaller）。

用法（在 agent/ 目录下执行）：

    python build_exe.py                  # Web 版 onefile（默认）：双击启动服务+浏览器
    python build_exe.py --mode onedir    # Web 版 onedir（启动更快）
    python build_exe.py --desktop        # 桌面版 onefile：原生 Tkinter 界面（非网页）
    python build_exe.py --desktop --mode onedir
    python build_exe.py --noconsole      # 附加选项：Web 版不显示控制台窗口

体积与启动速度的权衡：
  - onefile：单个 exe 文件，分发最简单；每次启动需解压到临时目录，首次约 3-10 秒
  - onedir：一个文件夹（内含 exe 与依赖，总体积相近）；无需解压，启动快约 2-5 倍

两种产物的区别：
  - Web 版 SWNT-Agent.exe：入口 run_exe.py，启动 FastAPI 服务(127.0.0.1:8002)
    并自动打开浏览器；打包 static/index.html 与 FastAPI/Uvicorn
  - 桌面版 SWNT-Agent-Desktop.exe：入口 run_desktop.py，直接启动原生 Tkinter
    桌面界面（模型选择/最大页数/批量递归/QA 勾选/模拟实验窗口），无网页；
    不打包 FastAPI/Uvicorn，体积更小

共同点：均内置 config.yaml 与 SWNT_schema.json；exe 同目录放置同名文件可覆盖。
产物位置：agent/dist/
"""
import subprocess
import sys
from pathlib import Path

AGENT_DIR = Path(__file__).resolve().parent
EXE_NAME = "SWNT-Agent"
DESKTOP_EXE_NAME = "SWNT-Agent-Desktop"

# 排除与本项目无关的大体积模块（未安装时排除也无副作用），减小 exe 体积
EXCLUDES = [
    "matplotlib", "pandas", "scipy", "IPython",
    "pytest", "PySide6", "PyQt5", "PIL",
]

# 桌面版额外排除：原生界面不需要 Web 服务栈与 uvicorn
DESKTOP_EXTRA_EXCLUDES = ["fastapi", "uvicorn", "starlette", "python_multipart"]

# 视为“非真实密钥”的占位值（允许打包）
_PLACEHOLDER_KEYS = {"", "ollama", "your_api_key_here", "${swnt_api_key}"}


def _live_api_keys():
    """扫描待打包的 config.yaml，返回包含真实 API Key 的位置列表。

    防止把开发机上的真实密钥随 exe 分发给他人（见 docs/EXECUTION_RULES.md）。
    仅检查 api_key 字段；api_key_env / ${VAR} 占位符视为安全。
    """
    cfg_path = AGENT_DIR / "config.yaml"
    try:
        import yaml
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
    except Exception:
        return []
    hits = []

    def scan(node, label):
        if not isinstance(node, dict):
            return
        key = node.get("api_key")
        if isinstance(key, str):
            value = key.strip()
            if value and "${" not in value and value.lower() not in _PLACEHOLDER_KEYS:
                hits.append(label)

    for i, provider in enumerate(cfg.get("llm_providers") or [], 1):
        scan(provider, f"llm_providers[{i}]({provider.get('name') or 'unnamed'})")
    scan(cfg.get("ocr"), "ocr")
    return hits


def _ensure_pyinstaller():
    """确保 PyInstaller 可用，缺失时自动安装。"""
    try:
        import PyInstaller  # noqa: F401
        return
    except ImportError:
        pass
    print("PyInstaller 未安装，正在自动安装...")
    subprocess.check_call([sys.executable, "-m", "pip", "install", "pyinstaller>=6.0"])


def build(mode="onefile", noconsole=False, desktop=False, allow_live_keys=False):
    live = _live_api_keys()
    if live and not allow_live_keys:
        print("[拒绝打包] config.yaml 中存在真实 API Key：")
        for item in live:
            print(f"  - {item}")
        print("对外分发 exe 会泄露密钥。请先改为环境变量方式（api_key_env: SWNT_API_KEY）")
        print("或清空 api_key；确需用当前配置打包本地自用，请追加 --allow-live-keys。")
        sys.exit(1)

    _ensure_pyinstaller()
    import PyInstaller.__main__

    entry = AGENT_DIR / ("run_desktop.py" if desktop else "run_exe.py")
    name = DESKTOP_EXE_NAME if desktop else EXE_NAME
    excludes = EXCLUDES + (DESKTOP_EXTRA_EXCLUDES if desktop else [])

    args = [
        # 入口：exe 启动器
        str(entry),
        # 产物命名与位置
        "--name", name,
        "--distpath", str(AGENT_DIR / "dist"),
        "--workpath", str(AGENT_DIR / "build"),
        "--specpath", str(AGENT_DIR),
        # 数据文件：(源路径 ; 打包内目标目录)  —— Windows 分隔符为分号
        "--add-data", f"{AGENT_DIR / 'config.yaml'};.",
        "--add-data", f"{AGENT_DIR.parent / 'SWNT_schema.json'};.",
    ]

    if desktop:
        # 桌面版：原生界面，不显示控制台
        args.append("--noconsole")
    else:
        # Web 版：打包前端页面 + 收集 uvicorn 子模块（frozen 模式动态导入需要）
        args += [
            "--add-data", f"{AGENT_DIR / 'static' / 'index.html'};static",
            "--collect-submodules", "uvicorn",
        ]

    # 排除无关模块，控制体积
    args += [opt for mod in excludes for opt in ("--exclude-module", mod)]
    # 通用选项
    args += ["--noconfirm", "--clean"]

    if mode == "onedir":
        args.append("--onedir")
    else:
        args.append("--onefile")

    if not desktop and noconsole:
        args.append("--noconsole")

    print(f"开始打包（variant={'desktop' if desktop else 'web'}, mode={mode}）...")
    PyInstaller.__main__.run(args)

    out = AGENT_DIR / "dist" / (name if mode == "onedir" else f"{name}.exe")
    if mode == "onedir":
        out = out / f"{name}.exe"
    size_mb = out.stat().st_size / 1024 / 1024 if out.exists() else 0
    if out.exists():
        print(f"\n打包完成: {out}")
        print(f"exe 体积: {size_mb:.1f} MB")
        if desktop:
            print("双击即可打开原生桌面界面（模型选择/批量处理/模拟实验），无需安装 Python。")
        else:
            print("双击即可运行（自动启动服务并打开浏览器），无需安装 Python。")
        print("提示：exe 同目录放置自定义 config.yaml / SWNT_schema.json 可覆盖内置配置。")
    else:
        print("\n[警告] 未找到产物，请检查上方 PyInstaller 日志。")
        sys.exit(1)


if __name__ == "__main__":
    cli_mode = "onefile"
    cli_noconsole = False
    cli_desktop = False
    cli_allow_live_keys = False
    for arg in sys.argv[1:]:
        if arg == "--mode":
            continue
        if arg in ("onedir", "--mode=onedir"):
            cli_mode = "onedir"
        elif arg == "--noconsole":
            cli_noconsole = True
        elif arg == "--desktop":
            cli_desktop = True
        elif arg == "--allow-live-keys":
            cli_allow_live_keys = True
        elif arg in ("onefile", "--mode=onefile"):
            cli_mode = "onefile"
    build(mode=cli_mode, noconsole=cli_noconsole, desktop=cli_desktop,
          allow_live_keys=cli_allow_live_keys)
