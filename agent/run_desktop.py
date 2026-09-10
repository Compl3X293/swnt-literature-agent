"""SWNT 文献结构化抽取 Agent — 桌面版 exe 启动入口（PyInstaller 打包用）。

启动流程：
  1. frozen（exe）模式下准备运行资源（复用 run_exe._prepare_resources，
     不修改任何现有模块）
  2. 启动原生 Tkinter 桌面界面（desktop_app，非网页）

启动失败的诊断信息写入 exe 同目录 desktop_app_error.log。
开发模式下可直接运行：python run_desktop.py
"""
import multiprocessing
import sys
import traceback
from pathlib import Path


def _log_error(text):
    """把启动失败的堆栈写入日志，便于无控制台时排障。"""
    try:
        d = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent
        (d / "desktop_app_error.log").write_text(text, encoding="utf-8")
    except Exception:
        pass


def main():
    multiprocessing.freeze_support()
    if getattr(sys, "frozen", False):
        # frozen 模式：把 config.yaml / SWNT_schema.json 放到 desktop_app.py
        # 期望的路径上（与 Web 版 exe 相同的资源准备逻辑）
        from run_exe import _prepare_resources
        _prepare_resources()
    from desktop_app import main as gui_main
    gui_main()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        msg = traceback.format_exc()
        _log_error(msg)
        try:
            import tkinter as tk
            from tkinter import messagebox
            r = tk.Tk()
            r.withdraw()
            messagebox.showerror("启动失败", msg[-1500:])
            r.destroy()
        except Exception:
            pass
        sys.exit(1)
