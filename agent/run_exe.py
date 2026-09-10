"""SWNT 文献结构化抽取 Agent — exe 启动入口（PyInstaller 打包用）。

职责（均不改动 app.py 及其他现有模块，保持全部现有功能一致）：
  1. frozen（exe）模式下准备运行资源：把打包内置的 config.yaml /
     SWNT_schema.json / static/index.html 放到 app.py 期望的路径上；
     exe 同目录下若存在用户自定义 config.yaml / SWNT_schema.json，优先使用
     （无需重新打包即可修改 LLM 配置或 Schema）
  2. 启动 Uvicorn 服务（与 `python app.py` 完全一致：127.0.0.1:8002）
  3. 服务就绪后自动打开默认浏览器（双击 exe 即用的体验）

开发模式下也可直接运行：python run_exe.py（跳过资源准备，行为同 app.py）。
"""
import multiprocessing
import os
import shutil
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path

HOST = "127.0.0.1"
PORT = 8002
BASE_URL = f"http://{HOST}:{PORT}"


def _write_redacted_config(bundled_cfg: Path, dst: Path):
    """把内置 config.yaml 脱敏后写成模板（api_key → 占位符），供用户复制修改。

    安全要点：exe 绝不在磁盘上写出包含真实 API Key 的 config.yaml。
    """
    try:
        import yaml
        with open(bundled_cfg, "r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}

        def _scrub(node):
            if isinstance(node, dict):
                for k, v in list(node.items()):
                    if k == "api_key" and isinstance(v, str) and v.strip():
                        node[k] = "YOUR_API_KEY_HERE"
                    elif isinstance(v, (dict, list)):
                        _scrub(v)
            elif isinstance(node, list):
                for item in node:
                    _scrub(item)

        _scrub(cfg)
        with open(dst, "w", encoding="utf-8") as f:
            yaml.safe_dump(cfg, f, allow_unicode=True, sort_keys=False)
    except Exception:
        pass


def _prepare_resources():
    """PyInstaller onefile 模式下，把资源放到 app.py 期望的路径上。

    app.py 的路径逻辑（不修改，保持行为一致）：
      - BASE_DIR    = app.py 所在目录（frozen 时即 sys._MEIPASS 临时解压目录）
      - config.yaml -> BASE_DIR/config.yaml            （随包打入 _MEIPASS）
      - static      -> BASE_DIR/static/index.html      （随包打入 _MEIPASS）
      - schema_path -> ../SWNT_schema.json（相对 BASE_DIR，即 _MEIPASS 的上级目录）

    配置优先级（高 → 低）：
      1. 环境变量 SWNT_CONFIG 指向的 config.yaml（推荐，完全不落盘密钥）
      2. exe 同目录的 config.yaml（用户自备，免重打包）
      3. 包内内置 config.yaml（打包时的默认值）
    安全约束：本函数**不会**把内置配置（可能含 API Key）写出到 exe 同目录，
    只在同目录生成脱敏模板 `config.example.yaml` 供用户参考。
    """
    if not getattr(sys, "frozen", False):
        return  # 开发模式：资源已在源码目录，无需处理

    meipass = Path(sys._MEIPASS)
    exe_dir = Path(sys.executable).resolve().parent
    bundled_cfg = meipass / "config.yaml"

    # 1) config.yaml：SWNT_CONFIG > exe 同目录 > 内置
    user_cfg = exe_dir / "config.yaml"
    env_cfg = os.environ.get("SWNT_CONFIG", "").strip().strip('"').strip("'")
    chosen = None
    if env_cfg and Path(env_cfg).is_file():
        chosen = Path(env_cfg)
    elif user_cfg.is_file():
        chosen = user_cfg
    if chosen is not None:
        try:
            shutil.copy2(chosen, bundled_cfg)
        except OSError:
            pass

    # 1b) 仅在 exe 同目录没有 config.yaml 时，生成**脱敏**模板（不含真实密钥）
    try:
        example = exe_dir / "config.example.yaml"
        if not user_cfg.is_file() and not example.is_file() and bundled_cfg.is_file():
            _write_redacted_config(bundled_cfg, example)
    except OSError:
        pass

    # 2) SWNT_schema.json：放到 app.py 期望的 BASE_DIR/../ 位置
    expected = (meipass / ".." / "SWNT_schema.json").resolve()
    user_schema = exe_dir / "SWNT_schema.json"
    bundled_schema = meipass / "SWNT_schema.json"
    src = None
    if user_schema.is_file():
        src = user_schema
    elif bundled_schema.is_file():
        src = bundled_schema
    if src is not None:
        try:
            # 用户文件总是覆盖；包内文件仅在目标缺失时补齐（避免多实例竞争）
            if src == user_schema or not expected.is_file():
                shutil.copy2(src, expected)
        except OSError:
            pass


def _port_in_use(host, port):
    """检测端口是否已被占用（用于给出友好提示而非堆栈报错）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1.0)
        return s.connect_ex((host, port)) == 0


def _open_browser_when_ready():
    """后台线程：轮询服务直至就绪，然后打开默认浏览器。"""
    def worker():
        import webbrowser
        for _ in range(300):  # 最多等待 90 秒（onefile 首次启动解压较慢）
            try:
                with urllib.request.urlopen(f"{BASE_URL}/api/configs", timeout=1) as resp:
                    if resp.status == 200:
                        webbrowser.open(BASE_URL)
                        return
            except Exception:
                pass
            time.sleep(0.3)
    threading.Thread(target=worker, daemon=True).start()


def main():
    multiprocessing.freeze_support()  # PyInstaller frozen 模式必需

    # 编码容错：输出流被重定向或代码页不支持中文时，用替换字符代替，避免崩溃
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(errors="replace")
        except Exception:
            pass

    _prepare_resources()

    if _port_in_use(HOST, PORT):
        print(f"[错误] 端口 {PORT} 已被占用。")
        print(f"  可能已有一个 SWNT Agent 实例在运行，请先关闭它（或在浏览器直接访问 {BASE_URL}）。")
        input("按回车键退出...")
        sys.exit(1)

    print(f"SWNT Literature Extraction Agent 启动中...")
    print(f"  Web 界面   : {BASE_URL}")
    print(f"  接口文档   : {BASE_URL}/docs")
    print(f"  关闭方式   : 关闭本窗口或按 Ctrl+C")
    _open_browser_when_ready()

    # 必须在资源准备完成之后再导入 app（导入时即读取 config.yaml 与 schema）
    import uvicorn
    from app import app  # noqa: E402

    # 显式指定 loop/http 实现，避免 uvicorn 运行时动态导入在 frozen 模式下失败
    uvicorn.run(app, host=HOST, port=PORT, loop="asyncio", http="h11", workers=1)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n已停止（Ctrl+C）。")
    except SystemExit:
        raise
    except Exception:
        # 防闪退：致命错误打印完整堆栈并等待用户确认后再关闭窗口
        import traceback
        print("\n[致命错误] 启动失败，详细信息如下：")
        traceback.print_exc()
        input("按回车键退出...")
        sys.exit(1)
