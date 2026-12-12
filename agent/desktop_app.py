"""SWNT 文献结构化抽取 Agent — 桌面版（原生 Tkinter GUI，导航式四页面）。

界面结构：
    ┌──────────────────────────────────────────────┐
    │ 标题栏（主色底白字）                            │
    ├──────────────────────────────────────────────┤
    │ 导航栏：文件处理 | JSON 列表 | 实验假设 | 文献对话 │
    ├──────────────────────────────────────────────┤
    │ 主内容区（同一时刻只显示一个页面，卡片式容器）     │
    ├──────────────────────────────────────────────┤
    │ 状态栏（进度条 + 状态文字）                      │
    └──────────────────────────────────────────────┘

视觉规范：主色 #1F6FC4 / 窗口背景 #F5F7FA / 卡片 #FFFFFF / 边框 #D9E2EC；
复选框为标准勾选型（未勾选=空框，勾选=框内"✓"）；按钮分主操作（主色实底白字）
与次操作（白底主色描边）两级，均为圆角样式。

页面归属：
  - 文件处理页：模型选择、最大页数、PDF 文件夹、输出目录、递归/QA 复选框、
    开始批量处理/停止/刷新按钮、处理日志
  - JSON 列表页：输出 JSON 文件列表 + 点击文件展示的索引表格
  - 实验假设页：RAG 复选框、流程说明、假设输入框、运行模拟实验、结果展示
  - 文献对话页：RAG 问答（消息气泡历史、输入框、发送/清空，回车发送）

业务逻辑全部复用现有模块（pipeline / hypothesis_agent / rag_retriever /
llm_client），不修改任何非 UI 代码；后台线程执行任务，队列安全更新界面。
"""
import glob
import json
import os
import queue
import sys
import threading
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk

import runtime_config
from hypothesis_agent import (
    build_literature_context,
    collect_literature,
    load_literature_files,
    run_hypothesis_agent,
)
from llm_client import _chat, user_data_dir
from pipeline import (
    assign_unique_titles,
    build_fingerprint,
    paper_status,
    run_pipeline,
)
from rag_retriever import build_rag_index, format_rag_results
from schema_loader import load_schema

BASE_DIR = Path(__file__).resolve().parent
CONFIG, CONFIG_PATH = runtime_config.load_app_config()

SCHEMA_PATH = runtime_config.schema_path(CONFIG, CONFIG_PATH.parent)
SCHEMA = load_schema(SCHEMA_PATH)

# ===================== 视觉规范（全局统一） =====================

PRIMARY = "#1F6FC4"        # 主色
PRIMARY_DARK = "#17569B"   # 主色 hover
PRIMARY_LIGHT = "#EAF2FB"  # 主色浅底
WINDOW_BG = "#F5F7FA"      # 窗口背景
CARD_BG = "#FFFFFF"        # 卡片背景
BORDER = "#D9E2EC"         # 边框
TEXT = "#1F2937"           # 主文字
TEXT_2 = "#6B7280"         # 次文字
DISABLED_BG = "#E5E7EB"    # 禁用态底
DISABLED_FG = "#9CA3AF"    # 禁用态字

FONT_TITLE = ("Microsoft YaHei", 14, "bold")
FONT_NAV = ("Microsoft YaHei", 11)
FONT_CARD_TITLE = ("Microsoft YaHei", 12, "bold")
FONT_BODY = ("Microsoft YaHei", 10)
FONT_BODY_L = ("Microsoft YaHei", 11)
FONT_SMALL = ("Microsoft YaHei", 9)
FONT_MONO = ("Consolas", 9)
FONT_CHECK = ("Segoe UI Symbol", 10, "bold")  # "✓" 字形

# ---- 高 DPI 适配（仅 UI）：默认 1.0，启动时按显示器实际 DPI 设置 ----
UI_SCALE = 1.0


def _set_dpi_awareness():
    """告知 Windows 本进程支持高 DPI。

    未声明 DPI 感知时，Windows 在高缩放屏幕（125%/150%）上会对窗口做
    位图拉伸，导致界面整体发虚、文字模糊（即"分辨率低"的观感）。
    必须在创建 Tk 根窗口之前调用。
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes
        try:
            # Per-Monitor DPI Aware（Windows 8.1+，Win10 1703+ 效果最佳）
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except Exception:
                ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def _apply_dpi_scaling(root):
    """按显示器实际 DPI 设置 tk 缩放与像素级控件缩放（仅 UI，不影响业务逻辑）。

    - tk scaling：让以"磅"为单位的字体按真实 DPI 渲染（96dpi -> 1.333，
      144dpi -> 2.0），字体清晰锐利；
    - UI_SCALE：等比放大以"像素"为单位的自绘控件（圆角按钮/复选框方框/
      导航按钮内边距/表格行高/窗口尺寸），避免高 DPI 下文字溢出或控件过小。
    """
    global UI_SCALE
    try:
        dpi = float(root.winfo_fpixels("1i"))
        root.tk.call("tk", "scaling", dpi / 72.0)
        if dpi > 96.0:
            UI_SCALE = dpi / 96.0
    except Exception:
        pass

CHAT_SYSTEM_PROMPT = (
    "You are a research assistant expert in single-walled carbon nanotube (SWNT) "
    "synthesis and catalysis. Answer the user's question IN CHINESE. "
    "If literature excerpts from the collected knowledge base are provided, ground "
    "your answer in them and cite quantitative values (temperature, chirality, "
    "abundance, density) when available. If they are not provided or insufficient, "
    "answer from your own knowledge and clearly note that. Be concise and accurate. "
    "Do not fabricate citations."
)


def _providers():
    return {p["name"]: p for p in CONFIG.get("llm_providers", [])}


# ===================== 通用卡片容器 =====================

def make_card(parent, title=None):
    """卡片式容器：1px 边框 + 内边距，可选卡片标题。"""
    card = tk.Frame(parent, bg=CARD_BG, highlightbackground=BORDER,
                    highlightthickness=1)
    if title:
        tk.Label(card, text=title, bg=CARD_BG, fg=PRIMARY,
                 font=FONT_CARD_TITLE).pack(anchor="w", padx=16, pady=(12, 4))
    return card


# ===================== 复选框（标准勾选型） =====================

class BlueCheck(tk.Frame):
    """标准勾选型复选框：未勾选 = 空框；勾选 = 主色底 + 框内白色"✓"。

    通过 tk.BooleanVar 与现有逻辑交互（var.get()/var.set()），
    程序化修改变量时自动同步显示。禁止出现 ✖/☒ 等符号。
    """

    def __init__(self, parent, text="", variable=None, **kwargs):
        super().__init__(parent, bg=CARD_BG, **kwargs)
        self.var = variable if variable is not None else tk.BooleanVar()
        self._bs = int(18 * UI_SCALE)  # 方框边长（随 DPI 缩放）
        self.box = tk.Canvas(self, width=self._bs, height=self._bs, bg=CARD_BG,
                             highlightthickness=0, cursor="hand2")
        self.box.pack(side="left", padx=(0, 6))
        self.label = tk.Label(self, text=text, bg=CARD_BG, fg=TEXT,
                              font=FONT_BODY, cursor="hand2")
        self.label.pack(side="left")
        for w in (self, self.box, self.label):
            w.bind("<Button-1>", self._toggle)
        self.var.trace_add("write", lambda *_: self._redraw())
        self._redraw()

    def _toggle(self, _event=None):
        self.var.set(not self.var.get())

    def _redraw(self):
        self.box.delete("all")
        s = self._bs
        if bool(self.var.get()):
            self.box.create_rectangle(1, 1, s - 1, s - 1, fill=PRIMARY, outline=PRIMARY)
            self.box.create_text(s / 2, s / 2 + 1, text="\u2713", fill="#FFFFFF", font=FONT_CHECK)
        else:
            self.box.create_rectangle(1, 1, s - 1, s - 1, fill=CARD_BG, outline=BORDER, width=1)


# ===================== 圆角按钮（主操作/次操作两级） =====================

class RoundedButton(tk.Canvas):
    """圆弧边缘按钮。

    style="primary"   主操作：主色实底白字（开始批量处理/发送/运行模拟实验）
    style="secondary" 次操作：白底主色描边（浏览/刷新/清空/停止）
    禁用态：灰色。状态切换：set_state("normal"/"disabled")。
    """

    def __init__(self, parent, text="", command=None, width=120, height=32,
                 radius=16, style="primary", **kwargs):
        bg = kwargs.pop("bg", CARD_BG)
        super().__init__(parent, width=width, height=height, bg=bg,
                         highlightthickness=0, bd=0, cursor="hand2", **kwargs)
        self._bw, self._bh, self._br = (int(width * UI_SCALE), int(height * UI_SCALE),
                                         int(radius * UI_SCALE))
        # 画布实际尺寸同步放大，避免缩放后的圆角矩形被裁剪
        self.configure(width=self._bw, height=self._bh)
        self._style = style
        self._text = text
        self._command = command
        self._state = "normal"
        self._hovering = False
        self._draw()
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        self.bind("<Button-1>", self._on_click)

    @staticmethod
    def _round_points(x1, y1, x2, y2, r):
        return [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
                x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]

    def _set_hover(self, on):
        self._hovering = on
        self._draw()

    def _draw(self):
        self.delete("all")
        w, h, r = self._bw, self._bh, self._br
        pts = self._round_points(2, 2, w - 2, h - 2, r)
        disabled = self._state == "disabled"
        if self._style == "secondary":
            fill = PRIMARY_LIGHT if (self._hovering and not disabled) else CARD_BG
            if disabled:
                fill = DISABLED_BG
            outline = DISABLED_FG if disabled else PRIMARY
            fg = DISABLED_FG if disabled else PRIMARY
            self.create_polygon(pts, smooth=True, fill=fill, outline=outline, width=1)
            self.create_text(w / 2, h / 2, text=self._text, fill=fg, font=FONT_BODY)
        else:
            fill = PRIMARY
            fg = "#FFFFFF"
            if disabled:
                fill, fg = DISABLED_BG, DISABLED_FG
            elif self._hovering:
                fill = PRIMARY_DARK
            self.create_polygon(pts, smooth=True, fill=fill, outline="")
            self.create_text(w / 2, h / 2, text=self._text, fill=fg, font=FONT_BODY)

    def set_state(self, state):
        if state != self._state:
            self._state = state
            self._draw()

    def _on_click(self, _event):
        if self._state == "normal" and self._command:
            self._command()


# ===================== 导航按钮 =====================

class NavButton(tk.Label):
    """顶部导航选项：选中高亮（主色底白字），未选中默认态。"""

    def __init__(self, parent, text, command):
        super().__init__(parent, text=f" {text} ", bg=WINDOW_BG, fg=TEXT,
                         font=FONT_NAV, cursor="hand2",
                         padx=int(20 * UI_SCALE), pady=int(9 * UI_SCALE))
        self._command = command
        self.bind("<Button-1>", lambda e: self._command())

    def set_selected(self, selected):
        if selected:
            self.configure(bg=PRIMARY, fg="#FFFFFF")
        else:
            self.configure(bg=WINDOW_BG, fg=TEXT)


# ===================== 主窗口 =====================

class DesktopApp:
    """主窗口：标题栏 + 导航栏 + 四页面主内容区 + 状态栏。"""

    PAGE_FILES = "files"
    PAGE_JSON = "json"
    PAGE_HYPOTHESIS = "hypothesis"
    PAGE_CHAT = "chat"

    def __init__(self, root):
        self.root = root
        root.title("SWNT literature structured extraction Agent (desktop)")
        root.geometry(f"{int(1120 * UI_SCALE)}x{int(780 * UI_SCALE)}")
        root.minsize(int(980 * UI_SCALE), int(700 * UI_SCALE))
        root.configure(bg=WINDOW_BG)

        self.providers = _providers()
        self.stop_event = threading.Event()
        self.ui_queue = queue.Queue()
        self.out_dir = None          # 最近一次批量处理的输出目录
        self.json_paths = {}         # JSON 列表 item_id -> 文件绝对路径
        self.chat_history = []       # 文献对话历史 [(role, text), ...]
        self._chat_index = None      # 对话用 RAG 索引缓存
        self._chat_index_dir = None
        self._chat_index_sig = None  # 建库时的文献指纹（路径+修改时间+大小），用于判断是否过期
        self._pending_mark = None    # 对话"生成中"占位气泡的起始位置

        self._init_style()
        self._build_widgets()
        self._load_settings()          # 恢复上次会话的文件夹/输出目录（修复重启后"文献库未设置"）
        self._switch_page(self.PAGE_FILES)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(100, self._poll_queue)
        self._log_startup_config()     # 启动日志：标明当前生效的 config.yaml 来源与模型数量
        # 文件夹/输出目录输入变化时，实时刷新实验假设与文献对话页的文献库状态
        self.folder_var.trace_add("write", lambda *_: self._on_fields_changed())
        self.outdir_var.trace_add("write", lambda *_: self._on_fields_changed())

    # ---------- 主题样式 ----------

    def _init_style(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", background=CARD_BG, foreground=TEXT, font=FONT_BODY)
        style.configure("TFrame", background=CARD_BG)
        style.configure("TLabel", background=CARD_BG, foreground=TEXT)
        # Treeview：白底，表头深蓝底白字
        style.configure("Treeview", background=CARD_BG, fieldbackground=CARD_BG,
                        foreground=TEXT, rowheight=int(26 * UI_SCALE), font=FONT_BODY,
                        bordercolor=BORDER)
        style.configure("Treeview.Heading", background=PRIMARY,
                        foreground="#FFFFFF", font=("Microsoft YaHei", 10, "bold"),
                        relief="flat", padding=(6, 6))
        style.map("Treeview.Heading", background=[("active", PRIMARY_DARK)])
        style.map("Treeview", background=[("selected", PRIMARY_LIGHT)],
                  foreground=[("selected", TEXT)])
        # 进度条（主色）
        style.configure("Blue.Horizontal.TProgressbar", troughcolor=CARD_BG,
                        background=PRIMARY, bordercolor=BORDER,
                        lightcolor=PRIMARY, darkcolor=PRIMARY)
        # 下拉框 / 输入框
        style.configure("TCombobox", fieldbackground=CARD_BG, background=PRIMARY_LIGHT,
                        arrowcolor=PRIMARY, foreground=TEXT, padding=(6, 5))
        root_opt = self.root.option_get  # noqa: F841
        self.root.option_add("*TCombobox*Listbox.background", CARD_BG)
        self.root.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.root.option_add("*TCombobox*Listbox.selectBackground", PRIMARY_LIGHT)
        self.root.option_add("*TCombobox*Listbox.selectForeground", TEXT)

    # ---------- 界面构建 ----------

    def _build_widgets(self):
        # 标题栏
        header = tk.Frame(self.root, bg=PRIMARY, height=56)
        header.pack(fill="x")
        header.pack_propagate(False)
        dot = tk.Canvas(header, width=12, height=12, bg=PRIMARY, highlightthickness=0)
        dot.pack(side="left", padx=(20, 10), pady=22)
        dot.create_oval(0, 0, 12, 12, fill="#FFFFFF", outline="")
        tk.Label(header, text="SWNT literature structured extraction Agent", bg=PRIMARY,
                 fg="#FFFFFF", font=FONT_TITLE).pack(side="left", pady=10)
        tk.Label(header, text="v1.0", bg=PRIMARY,
                 fg=PRIMARY_LIGHT, font=FONT_BODY).pack(side="right", padx=20)

        # 导航栏
        navbar = tk.Frame(self.root, bg=WINDOW_BG)
        navbar.pack(fill="x", padx=16, pady=(12, 0))
        self.nav_buttons = {}
        for key, label in ((self.PAGE_FILES, "File Processing"),
                           (self.PAGE_JSON, "JSON List"),
                           (self.PAGE_HYPOTHESIS, "Experimental Hypothesis"),
                           (self.PAGE_CHAT, "Literature Conversation")):
            btn = NavButton(navbar, label, lambda k=key: self._switch_page(k))
            btn.pack(side="left", padx=(0, 8))
            self.nav_buttons[key] = btn
        sep = tk.Frame(navbar, bg=BORDER, height=1)
        sep.pack(fill="x", side="bottom", pady=(8, 0), ipady=0)

        # 主内容区（四页面叠放，同一时刻只显示一个）
        self.container = tk.Frame(self.root, bg=WINDOW_BG)
        self.container.pack(fill="both", expand=True, padx=16, pady=12)
        self.container.grid_rowconfigure(0, weight=1)
        self.container.grid_columnconfigure(0, weight=1)
        self.pages = {
            self.PAGE_FILES: self._build_page_files(self.container),
            self.PAGE_JSON: self._build_page_json(self.container),
            self.PAGE_HYPOTHESIS: self._build_page_hypothesis(self.container),
            self.PAGE_CHAT: self._build_page_chat(self.container),
        }
        for page in self.pages.values():
            page.grid(row=0, column=0, sticky="nsew")

        # 状态栏
        sep2 = tk.Frame(self.root, bg=BORDER, height=1)
        sep2.pack(fill="x", side="bottom")
        status = tk.Frame(self.root, bg=CARD_BG, height=32)
        status.pack(fill="x", side="bottom")
        status.pack_propagate(False)
        self.progress = ttk.Progressbar(status, mode="determinate", maximum=1,
                                        style="Blue.Horizontal.TProgressbar", length=260)
        self.progress.pack(side="left", padx=14, pady=6)
        self.progress_label = tk.Label(status, text="就绪", bg=CARD_BG,
                                       fg=TEXT_2, font=FONT_BODY, width=48, anchor="w")
        self.progress_label.pack(side="left")
        tk.Label(status, text="文献对话与实验假设共用文件处理页选择的模型", bg=CARD_BG,
                 fg=TEXT_2, font=FONT_SMALL).pack(side="right", padx=14)

    # ---------- 页面一：文件处理 ----------

    def _build_page_files(self, parent):
        page = tk.Frame(parent, bg=WINDOW_BG)

        # 卡片：处理参数
        card1 = make_card(page, "处理参数")
        card1.pack(fill="x")
        row0 = tk.Frame(card1, bg=CARD_BG)
        row0.pack(fill="x", padx=16, pady=(4, 12))
        tk.Label(row0, text="模型选择", bg=CARD_BG, fg=TEXT, font=FONT_BODY).pack(side="left")
        self.provider_var = tk.StringVar(
            value=CONFIG.get("default_provider") or (list(self.providers)[0] if self.providers else ""))
        self.provider_combo = ttk.Combobox(row0, textvariable=self.provider_var,
                                           values=list(self.providers), state="readonly", width=36)
        self.provider_combo.pack(side="left", padx=(8, 24))
        tk.Label(row0, text="最大页数", bg=CARD_BG, fg=TEXT, font=FONT_BODY).pack(side="left")
        self.max_pages_var = tk.StringVar()
        ent = tk.Entry(row0, textvariable=self.max_pages_var, width=8, font=FONT_BODY_L,
                       bg=CARD_BG, fg=TEXT, relief="solid", bd=1,
                       highlightthickness=1, highlightbackground=BORDER,
                       highlightcolor=PRIMARY, insertbackground=TEXT)
        ent.pack(side="left", padx=8, ipady=4)
        tk.Label(row0, text="留空 = 处理全篇", bg=CARD_BG, fg=TEXT_2,
                 font=FONT_SMALL).pack(side="left")

        # 卡片：批量遍历文件夹
        card2 = make_card(page, "批量遍历文件夹")
        card2.pack(fill="x", pady=(12, 0))
        r1 = tk.Frame(card2, bg=CARD_BG)
        r1.pack(fill="x", padx=16, pady=(4, 4))
        tk.Label(r1, text="PDF 文件夹", bg=CARD_BG, fg=TEXT, font=FONT_BODY).pack(side="left")
        self.folder_var = tk.StringVar()
        e1 = tk.Entry(r1, textvariable=self.folder_var, font=FONT_BODY_L,
                      bg=CARD_BG, fg=TEXT, relief="solid", bd=1,
                      highlightthickness=1, highlightbackground=BORDER,
                      highlightcolor=PRIMARY, insertbackground=TEXT)
        e1.pack(side="left", fill="x", expand=True, padx=8, ipady=4)
        RoundedButton(r1, text="浏览", command=self._browse_folder,
                      width=76, height=32, style="secondary").pack(side="left", padx=(0, 4))
        r2 = tk.Frame(card2, bg=CARD_BG)
        r2.pack(fill="x", padx=16, pady=4)
        tk.Label(r2, text="输出目录", bg=CARD_BG, fg=TEXT, font=FONT_BODY).pack(side="left")
        self.outdir_var = tk.StringVar()
        e2 = tk.Entry(r2, textvariable=self.outdir_var, font=FONT_BODY_L,
                      bg=CARD_BG, fg=TEXT, relief="solid", bd=1,
                      highlightthickness=1, highlightbackground=BORDER,
                      highlightcolor=PRIMARY, insertbackground=TEXT)
        e2.pack(side="left", fill="x", expand=True, padx=8, ipady=4)
        tk.Label(r2, text="留空 = 与 PDF 文件夹相同", bg=CARD_BG, fg=TEXT_2,
                 font=FONT_SMALL).pack(side="left")
        RoundedButton(r2, text="浏览", command=self._browse_outdir,
                      width=76, height=32, style="secondary").pack(side="left", padx=(0, 4))
        r3 = tk.Frame(card2, bg=CARD_BG)
        r3.pack(fill="x", padx=16, pady=(4, 12))
        self.recursive_var = tk.BooleanVar(value=False)
        self.gen_qa_var = tk.BooleanVar(value=True)
        self.resume_var = tk.BooleanVar(value=True)
        BlueCheck(r3, text="递归子文件夹", variable=self.recursive_var).pack(side="left")
        BlueCheck(r3, text="同时生成 QA 数据集", variable=self.gen_qa_var).pack(side="left", padx=(16, 0))
        BlueCheck(r3, text="跳过已处理文献（断点续传）",
                  variable=self.resume_var).pack(side="left", padx=(16, 0))
        self.start_btn = RoundedButton(r3, text="开始批量处理", command=self._start_batch,
                                       width=120, height=34)
        self.start_btn.pack(side="left", padx=(24, 6))
        self.stop_btn = RoundedButton(r3, text="停止", command=self._stop_batch,
                                      width=72, height=34, style="secondary")
        self.stop_btn.set_state("disabled")
        self.stop_btn.pack(side="left", padx=6)
        self.refresh_btn = RoundedButton(r3, text="刷新 JSON 列表", command=self._refresh_json_list,
                                         width=112, height=34, style="secondary")
        self.refresh_btn.pack(side="left", padx=6)

        # 卡片：处理日志
        card3 = make_card(page, "处理日志")
        card3.pack(fill="both", expand=True, pady=(12, 0))
        self.log = scrolledtext.ScrolledText(card3, state="disabled", font=FONT_MONO,
                                             bg=CARD_BG, fg=TEXT, relief="flat",
                                             highlightthickness=1, highlightbackground=BORDER)
        self.log.pack(fill="both", expand=True, padx=16, pady=(4, 16))
        return page

    # ---------- 页面二：JSON 列表 ----------

    def _build_page_json(self, parent):
        page = tk.Frame(parent, bg=WINDOW_BG)

        left = make_card(page, "输出 JSON 文件")
        left.pack(side="left", fill="y", padx=(0, 12))
        left.configure(width=320)
        left.pack_propagate(False)
        self.json_list = ttk.Treeview(left, columns=("类型",), show="tree headings")
        self.json_list.heading("#0", text="文件名")
        self.json_list.heading("类型", text="类型")
        self.json_list.column("#0", width=200, minwidth=130, stretch=True)
        self.json_list.column("类型", width=84, minwidth=60, stretch=False, anchor="w")
        vs = ttk.Scrollbar(left, orient="vertical", command=self.json_list.yview)
        self.json_list.configure(yscrollcommand=vs.set)
        self.json_list.pack(side="left", fill="both", expand=True, padx=(12, 0), pady=(4, 12))
        vs.pack(side="right", fill="y", pady=(4, 12), padx=(0, 12))
        self.json_list.bind("<<TreeviewSelect>>", self._on_json_select)

        right = make_card(page, "JSON 索引表格")
        right.pack(side="left", fill="both", expand=True)
        tk.Label(right, text="点击左侧列表中的文件，此处以表格展示其内容",
                 bg=CARD_BG, fg=TEXT_2, font=FONT_SMALL).pack(anchor="w", padx=16, pady=(0, 4))
        cols = ("值 / 内容", "类型")
        self.json_tree = ttk.Treeview(right, columns=cols, show="tree headings")
        self.json_tree.heading("#0", text="名称 / 字段")
        self.json_tree.heading("值 / 内容", text="值 / 内容")
        self.json_tree.heading("类型", text="类型")
        self.json_tree.column("#0", width=300, minwidth=160, stretch=True)
        self.json_tree.column("值 / 内容", width=400, minwidth=180, stretch=True)
        self.json_tree.column("类型", width=80, minwidth=60, stretch=False, anchor="w")
        vs2 = ttk.Scrollbar(right, orient="vertical", command=self.json_tree.yview)
        self.json_tree.configure(yscrollcommand=vs2.set)
        self.json_tree.pack(side="left", fill="both", expand=True, padx=(12, 0), pady=(0, 12))
        vs2.pack(side="right", fill="y", pady=(0, 12), padx=(0, 12))
        return page

    # ---------- 页面三：实验假设 ----------

    def _build_page_hypothesis(self, parent):
        page = tk.Frame(parent, bg=WINDOW_BG)
        card = make_card(page, "实验假设")
        card.pack(fill="both", expand=True)

        top = tk.Frame(card, bg=CARD_BG)
        top.pack(fill="x", padx=16, pady=(4, 4))
        self.rag_var = tk.BooleanVar(value=True)
        BlueCheck(top, text="RAG 检索增强（按假设检索相关文献证据）",
                  variable=self.rag_var).pack(side="left")
        self.refine_var = tk.BooleanVar(value=False)
        BlueCheck(top, text="启用迭代优化 refine（关闭=快速模式，直接 5→2 出方案）",
                  variable=self.refine_var).pack(side="left", padx=(16, 0))
        self.hyp_dir_label = tk.Label(top, text="", bg=CARD_BG, fg=TEXT_2,
                                      font=FONT_SMALL)
        self.hyp_dir_label.pack(side="right")

        tk.Label(card, text="流程：基于已收集的结构化数据与 QA 数据集，提出 5 个实验假设 → "
                            "四维评分（新颖性/可行性/影响力/证据支撑）筛选最优 2 个；"
                            "勾选「启用迭代优化 refine」后追加 1 轮批评-改进（默认快速模式，5→2 直接出方案）",
                 bg=CARD_BG, fg=TEXT_2, font=FONT_SMALL, wraplength=760,
                 justify="left").pack(anchor="w", padx=16, pady=(2, 6))

        mid = tk.Frame(card, bg=CARD_BG)
        mid.pack(fill="x", padx=16, pady=(0, 8))
        tk.Label(mid, text="假设聚焦方向", bg=CARD_BG, fg=TEXT, font=FONT_BODY).pack(side="left")
        self.focus_var = tk.StringVar()
        ef = tk.Entry(mid, textvariable=self.focus_var, font=FONT_BODY_L,
                      bg=CARD_BG, fg=TEXT, relief="solid", bd=1,
                      highlightthickness=1, highlightbackground=BORDER,
                      highlightcolor=PRIMARY, insertbackground=TEXT)
        ef.pack(side="left", fill="x", expand=True, padx=8, ipady=5)
        tk.Label(mid, text="留空 = 自动聚焦", bg=CARD_BG, fg=TEXT_2,
                 font=FONT_SMALL).pack(side="left", padx=(0, 16))
        self.exp_btn = RoundedButton(mid, text="运行模拟实验", command=self._run_experiment,
                                     width=118, height=34)
        self.exp_btn.pack(side="left", padx=6)
        self.exp_stop_btn = RoundedButton(mid, text="中止实验", command=self._stop_experiment,
                                          width=88, height=34, style="secondary")
        self.exp_stop_btn.set_state("disabled")
        self.exp_stop_btn.pack(side="left", padx=6)
        self.exp_progress = ttk.Progressbar(mid, mode="indeterminate", length=170,
                                            style="Blue.Horizontal.TProgressbar")
        self.exp_progress.pack(side="left", padx=8)

        self.result = scrolledtext.ScrolledText(card, state="disabled",
                                                font=("Microsoft YaHei", 10), wrap="word",
                                                bg=CARD_BG, fg=TEXT, relief="flat",
                                                highlightthickness=1, highlightbackground=BORDER)
        self.result.pack(fill="both", expand=True, padx=16, pady=(0, 16))
        return page

    # ---------- 页面四：文献对话 ----------

    def _build_page_chat(self, parent):
        page = tk.Frame(parent, bg=WINDOW_BG)
        card = make_card(page, "文献对话（RAG 问答）")
        card.pack(fill="both", expand=True)

        top = tk.Frame(card, bg=CARD_BG)
        top.pack(fill="x", padx=16, pady=(4, 4))
        self.chat_rag_var = tk.BooleanVar(value=True)
        BlueCheck(top, text="RAG 检索增强（从已收集文献库检索相关片段）",
                  variable=self.chat_rag_var).pack(side="left")
        self.chat_refresh_btn = RoundedButton(top, text="刷新知识库",
                                              command=self._refresh_chat_index,
                                              width=100, height=30, style="secondary")
        self.chat_refresh_btn.pack(side="right")
        self.chat_dir_label = tk.Label(top, text="", bg=CARD_BG, fg=TEXT_2,
                                       font=FONT_SMALL)
        self.chat_dir_label.pack(side="right", padx=(0, 12))

        # 消息历史区（气泡区分：用户=主色底白字右对齐；助手=白底左对齐）
        self.chat_log = tk.Text(card, state="disabled", wrap="word", bd=0,
                                bg=WINDOW_BG, fg=TEXT, font=FONT_BODY_L,
                                highlightthickness=1, highlightbackground=BORDER,
                                spacing1=4, spacing3=4, padx=14, pady=10,
                                cursor="arrow")
        self.chat_log.tag_configure("user", background=PRIMARY, foreground="#FFFFFF",
                                    justify="right", font=FONT_BODY_L,
                                    lmargin1=120, lmargin2=120, rmargin=16)
        self.chat_log.tag_configure("assistant", background=CARD_BG, foreground=TEXT,
                                    justify="left", font=FONT_BODY_L,
                                    lmargin1=16, lmargin2=16, rmargin=120)
        self.chat_log.tag_configure("meta", foreground=TEXT_2, justify="left",
                                    font=FONT_SMALL, lmargin1=16, lmargin2=16)
        vs = ttk.Scrollbar(card, orient="vertical", command=self.chat_log.yview)
        self.chat_log.configure(yscrollcommand=vs.set)
        self.chat_log.pack(side="left", fill="both", expand=True, padx=(12, 0), pady=(4, 8))
        vs.pack(side="right", fill="y", pady=(4, 8), padx=(0, 12))

        bottom = tk.Frame(card, bg=CARD_BG)
        bottom.pack(fill="x", padx=16, pady=(0, 16))
        self.chat_input_var = tk.StringVar()
        ei = tk.Entry(bottom, textvariable=self.chat_input_var, font=FONT_BODY_L,
                      bg=CARD_BG, fg=TEXT, relief="solid", bd=1,
                      highlightthickness=1, highlightbackground=BORDER,
                      highlightcolor=PRIMARY, insertbackground=TEXT)
        ei.pack(side="left", fill="x", expand=True, padx=(0, 8), ipady=6)
        ei.bind("<Return>", lambda e: self._send_chat())
        self.chat_send_btn = RoundedButton(bottom, text="发送", command=self._send_chat,
                                           width=84, height=34)
        self.chat_send_btn.pack(side="left", padx=4)
        RoundedButton(bottom, text="清空对话", command=self._clear_chat,
                      width=92, height=34, style="secondary").pack(side="left", padx=4)
        return page

    # ---------- 导航切换 ----------

    def _switch_page(self, key):
        for k, btn in self.nav_buttons.items():
            btn.set_selected(k == key)
        self.pages[key].lift()
        if key == self.PAGE_JSON and not self.json_list.get_children():
            base = self._literature_dir()
            if base and os.path.isdir(base):
                self._refresh_json_list()
        if key in (self.PAGE_HYPOTHESIS, self.PAGE_CHAT):
            base = self._literature_dir() or "（未设置，使用文件处理页的文件夹/输出目录）"
            label = f"文献库: {base}"
            if key == self.PAGE_HYPOTHESIS:
                self.hyp_dir_label.configure(text=label)
            else:
                self._update_chat_index_status()
                # 切到对话页时若知识库未构建，则后台自动构建（不阻塞界面）
                real_base = self._literature_dir()
                if self._chat_index is None and real_base and os.path.isdir(real_base):
                    threading.Thread(target=self._refresh_index_worker, daemon=True).start()

    # ---------- 工具 ----------

    def _literature_dir(self):
        """文献数据目录解析（优先级从高到低）：

        1. 「输出目录」输入框中显式填写的路径（用户手动指定优先）；
        2. 最近一次批量处理记录的输出目录 self.out_dir（即使中断也会记录）；
        3. 「PDF 文件夹」输入框（批量处理未填输出目录时结果就落在其中）。
        """
        outdir = self.outdir_var.get().strip().strip('"').strip("'")
        if outdir:
            return outdir
        if self.out_dir:
            return self.out_dir
        return self.folder_var.get().strip().strip('"').strip("'")

    def _browse_folder(self):
        d = filedialog.askdirectory(title="选择 PDF 所在文件夹")
        if d:
            self.folder_var.set(d)
            self._save_settings()

    def _browse_outdir(self):
        d = filedialog.askdirectory(title="选择输出目录")
        if d:
            self.outdir_var.set(d)
            self._save_settings()

    # ---------- 设置持久化（修复重启后文献库丢失） ----------

    def _settings_path(self):
        """设置文件位置：exe 模式写入用户数据目录（%LOCALAPPDATA%\\SWNT-Agent），
        避免在 exe 所在目录散落文件；开发模式仍写入源码目录便于调试。
        """
        base = Path(user_data_dir()) if getattr(sys, "frozen", False) else BASE_DIR
        path = base / "desktop_settings.json"
        try:
            with open(path, "a", encoding="utf-8"):
                pass
            return path
        except OSError:
            return Path.home() / "swnt_desktop_settings.json"

    def _load_settings(self):
        """启动时恢复上次会话的 PDF 文件夹 / 输出目录 / 最近输出目录。"""
        try:
            with open(self._settings_path(), "r", encoding="utf-8") as f:
                s = json.load(f)
        except Exception:
            return
        if not isinstance(s, dict):
            return
        folder = str(s.get("folder") or "")
        outdir = str(s.get("outdir") or "")
        last_out = str(s.get("last_out_dir") or "")
        if folder and os.path.isdir(folder):
            self.folder_var.set(folder)
        if outdir and os.path.isdir(outdir):
            self.outdir_var.set(outdir)
        if last_out and os.path.isdir(last_out):
            self.out_dir = last_out

    def _save_settings(self):
        """保存当前文件夹/输出目录，供下次启动恢复（写入失败静默忽略）。"""
        try:
            data = {"folder": self.folder_var.get().strip(),
                    "outdir": self.outdir_var.get().strip(),
                    "last_out_dir": self.out_dir or ""}
            with open(self._settings_path(), "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _on_close(self):
        self._save_settings()
        self.root.destroy()

    def _on_fields_changed(self):
        """文件夹/输出目录输入变化时，实时刷新两个页面的文献库状态提示。"""
        if getattr(self, "hyp_dir_label", None) is not None:
            base = self._literature_dir() or "（未设置，使用文件处理页的文件夹/输出目录）"
            self.hyp_dir_label.configure(text=f"文献库: {base}")
        if getattr(self, "chat_dir_label", None) is not None:
            self._update_chat_index_status()

    # ---------- 文献数据目录诊断 ----------

    def _check_literature_dir(self):
        """诊断文献数据目录，返回 (是否可用, 诊断信息)。

        覆盖五类情况：未设置 / 目录不存在 / 无读取权限 / 目录中无抽取结果 / 正常。
        """
        base = self._literature_dir()
        if not base:
            return False, ("未设置数据目录。\n"
                           "请先在「文件处理」页完成批量处理（输出目录会自动记忆），"
                           "或在「输出目录」输入框填写已产出 *_extract.json/*_qa.json 的目录。")
        if not os.path.isdir(base):
            return False, (f"目录不存在: {base}\n"
                           "请检查路径拼写（可点击「浏览…」重新选择），"
                           "或先在「文件处理」页运行批量处理。")
        if not os.access(base, os.R_OK):
            return False, (f"目录无读取权限: {base}\n"
                           "请检查文件夹权限（右键 → 属性 → 安全），或更换目录。")
        extract_files, qa_files = collect_literature(base, recursive=True)
        if not extract_files and not qa_files:
            return False, (f"目录中没有已抽取的数据（未找到 *_extract.json / *_qa.json）: {base}\n"
                           "请先在「文件处理」页对 PDF 运行批量处理，并确认输出目录指向该目录；"
                           "若批量处理被中断，请重新点击「开始批量处理」（断点续传会跳过已完成部分）。")
        return True, f"结构化 {len(extract_files)} 篇 + QA {len(qa_files)} 篇（{base}）"

    def _log_startup_config(self):
        """启动日志：标明当前生效的配置文件来源与模型数量（便于排查"模型下拉为何没更新"）。

        关键机制：exe 内嵌打包时的 config.yaml；exe 同目录存在 config.yaml 时会
        覆盖内嵌版本（免重打包修改配置）；配置仅在启动时加载一次，需重启生效。
        """
        try:
            frozen = getattr(sys, "frozen", False)
            env_cfg = os.environ.get("SWNT_CONFIG", "").strip()
            source = "SWNT_CONFIG 环境变量" if env_cfg and Path(env_cfg).is_file() else \
                     ("exe 同目录 config.yaml" if frozen and (Path(sys.executable).parent / "config.yaml").is_file()
                      else "内置/默认 config.yaml")
            self._log(f"[配置] 生效配置（{source}，共 {len(self.providers)} 个模型）: {CONFIG_PATH}")
            if frozen:
                self._log("[配置] 新增模型方法: ① 修改 exe 同目录 config.yaml；② 或用 SWNT_CONFIG 指向外部配置；修改后重启生效。")
        except Exception:
            pass

    def _log(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _poll_queue(self):
        """后台线程 -> 界面：从队列取消息并更新控件（线程安全）。"""
        try:
            while True:
                kind, payload = self.ui_queue.get_nowait()
                if kind == "log":
                    self._log(str(payload))
                elif kind == "progress":
                    cur, total, name = payload
                    self.progress.configure(maximum=max(total, 1), value=cur)
                    self.progress_label.configure(text=f"{cur}/{total}  {name}"[:44])
                elif kind == "batch_done":
                    self.out_dir = payload
                    self.progress_label.configure(text="批量处理完成")
                    self.start_btn.set_state("normal")
                    self.stop_btn.set_state("disabled")
                    self._refresh_json_list()
                    self._switch_page(self.PAGE_JSON)
                    # 提取更新后自动重建 RAG 知识库，使新文献可被检索
                    self._chat_index = None
                    self._chat_index_sig = None
                    self.chat_dir_label.configure(text="检测到新数据，正在重建 RAG 知识库…")
                    threading.Thread(target=self._refresh_index_worker, daemon=True).start()
                    messagebox.showinfo("完成", "数据集收集完成！\n已切换到 JSON 列表页，并自动重建 RAG 知识库（新文献可被检索）。")
                elif kind == "batch_error":
                    self._log(f"[错误] {payload}")
                    self.start_btn.set_state("normal")
                    self.stop_btn.set_state("disabled")
                elif kind == "exp_start":
                    self.exp_btn.set_state("disabled")
                    self.exp_stop_btn.set_state("normal")
                    self.exp_progress.start(120)
                elif kind == "exp_done":
                    self.exp_progress.stop()
                    self.exp_btn.set_state("normal")
                    self.exp_stop_btn.set_state("disabled")
                    self._refresh_json_list()
                    self.result.configure(state="normal")
                    self.result.delete("1.0", "end")
                    self.result.insert("end", payload)
                    self.result.configure(state="disabled")
                elif kind == "exp_error":
                    self.exp_progress.stop()
                    self.exp_btn.set_state("normal")
                    self.exp_stop_btn.set_state("disabled")
                    self._log(f"[错误] {payload}")
                    messagebox.showerror("模拟实验失败", str(payload))
                elif kind == "exp_aborted":
                    self.exp_progress.stop()
                    self.exp_btn.set_state("normal")
                    self.exp_stop_btn.set_state("disabled")
                    self._log("===== 模拟实验已中止 =====")
                elif kind == "chat_done":
                    self._finish_chat_bubble(payload)
                elif kind == "chat_error":
                    self._replace_pending_bubble(f"[出错了] {payload}", [])
                elif kind == "chat_index_ready":
                    self.chat_refresh_btn.set_state("normal")
                    self._update_chat_index_status()
                    if isinstance(payload, int):
                        self._log(f"RAG 知识库已更新：{payload} 个检索单元")
                    else:
                        self._log(f"[错误] 知识库刷新失败: {payload}")
        except queue.Empty:
            pass
        self.root.after(100, self._poll_queue)

    def _select_provider(self):
        name = self.provider_var.get()
        if name not in self.providers:
            messagebox.showerror("错误", f"未知模型: {name}")
            return None
        return self.providers[name]

    def _max_pages(self):
        raw = self.max_pages_var.get().strip()
        if not raw:
            return None
        try:
            n = int(raw)
            if n <= 0:
                raise ValueError
            return n
        except ValueError:
            messagebox.showerror("错误", "最大页数必须为正整数或留空（处理全篇）。")
            return "invalid"

    # ---------- JSON 列表与索引表格 ----------

    def _refresh_json_list(self):
        base = self._literature_dir()
        self.json_list.delete(*self.json_list.get_children())
        self.json_paths.clear()
        if not base or not os.path.isdir(base):
            self._log(f"JSON 列表：目录不存在或未设置（{base or '空'}）")
            return
        seen = set()
        found = []
        for root, dirs, files in os.walk(base):
            if "_by_morphology" in root.split(os.sep):
                continue
            for fn in sorted(files):
                if not fn.endswith(".json") or fn in seen:
                    continue
                seen.add(fn)
                found.append((os.path.join(root, fn), self._json_type_tag(fn, root)))
        found.sort(key=lambda x: x[0])
        for path, tag in found:
            item = self.json_list.insert("", "end", text=os.path.basename(path), values=(tag,))
            self.json_paths[item] = path
        self._log(f"JSON 列表已刷新：{len(found)} 个文件（目录: {base}）")

    @staticmethod
    def _json_type_tag(fn, root):
        if fn.endswith("_extract.json"):
            return "结构化抽取"
        if fn.endswith("_qa.json"):
            return "QA 数据集"
        if "hypoth" in fn or "hypoth" in root:
            return "实验假设"
        if fn == "schema.json":
            return "Schema"
        if fn.startswith("candidate_"):
            return "候选证据"
        return "其他"

    def _on_json_select(self, _event=None):
        sel = self.json_list.selection()
        if not sel:
            return
        path = self.json_paths.get(sel[0])
        if not path:
            return
        self.json_tree.delete(*self.json_tree.get_children())
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            messagebox.showerror("错误", f"读取 JSON 失败: {path}\n{e}")
            return
        root_node = self.json_tree.insert("", "end", text=os.path.basename(path),
                                          values=("", "JSON"))
        self._render_json_node(root_node, data)
        self.json_tree.item(root_node, open=True)
        self.progress_label.configure(text=os.path.basename(path)[:44])

    def _render_json_node(self, parent, data):
        if isinstance(data, dict):
            for k, v in data.items():
                if isinstance(v, (dict, list)):
                    node = self.json_tree.insert(parent, "end", text=str(k),
                                                 values=("", "object" if isinstance(v, dict) else "array"))
                    self._render_json_node(node, v)
                else:
                    self.json_tree.insert(parent, "end", text=str(k),
                                          values=(self._json_leaf(v), type(v).__name__))
        elif isinstance(data, list):
            for i, item in enumerate(data):
                label = f"[{i}]"
                if isinstance(item, dict) and (item.get("id") or item.get("title")):
                    label = str(item.get("id") or item.get("title"))
                if isinstance(item, (dict, list)):
                    node = self.json_tree.insert(parent, "end", text=label,
                                                 values=("", "object" if isinstance(item, dict) else "array"))
                    self._render_json_node(node, item)
                else:
                    self.json_tree.insert(parent, "end", text=label,
                                          values=(self._json_leaf(item), type(item).__name__))

    @staticmethod
    def _json_leaf(v):
        if v is None:
            return "null"
        s = json.dumps(v, ensure_ascii=False)
        return s[:120] + "…" if len(s) > 120 else s

    # ---------- 文件处理：批量 ----------

    def _start_batch(self):
        folder = self.folder_var.get().strip().strip('"').strip("'")
        if not folder or not os.path.isdir(folder):
            messagebox.showerror("错误", f"PDF 文件夹不存在: {folder}")
            return
        provider = self._select_provider()
        if provider is None:
            return
        mp = self._max_pages()
        if mp == "invalid":
            return
        out_dir = self.outdir_var.get().strip().strip('"').strip("'") or folder
        # 输出目录创建 + 写入权限检查
        try:
            if not os.path.isdir(out_dir):
                os.makedirs(out_dir, exist_ok=True)
            if not os.access(out_dir, os.W_OK):
                messagebox.showerror("错误", f"输出目录无写入权限: {out_dir}\n请更换目录或检查文件夹权限。")
                return
        except OSError as e:
            messagebox.showerror("错误", f"输出目录创建失败: {out_dir}\n{e}")
            return
        # 立即记录输出目录：即使中途中断/失败，实验假设与文献对话也能正确定位文献数据
        self.out_dir = out_dir
        self._save_settings()

        self.stop_event.clear()
        self.start_btn.set_state("disabled")
        self.stop_btn.set_state("normal")
        # 性能优化配置：分层模型 + 模块并发（来自 config.yaml，均可回退）
        stage_map = self._stage_providers_map()
        module_workers = self._module_workers()
        schedule = self._pipeline_schedule()
        ocr_cfg = self._ocr_config()
        self._log("===== 开始批量处理 =====")
        self._log(f"模型: {provider['name']} | 最大页数: {mp or '全篇'} | "
                  f"递归: {'是' if self.recursive_var.get() else '否'} | "
                  f"生成QA: {'是' if self.gen_qa_var.get() else '否'} | "
                  f"断点续传: {'开' if self.resume_var.get() else '关'}")
        self._log(f"OCR 预处理: {'开（' + str(ocr_cfg.get('model')) + '）' if ocr_cfg else '关'}")
        if stage_map:
            self._log("分层模型: " + "，".join(f"{k}→{v['name']}" for k, v in stage_map.items()))
        if module_workers > 1:
            desc = ("三批并发 candidate→resolve→review" if schedule == "batch"
                    else "模块整体并发（模块内顺序）")
            self._log(f"模块并发: {module_workers} 线程 · {desc}（加速单篇处理）")
        threading.Thread(
            target=self._batch_worker,
            args=(provider, folder, out_dir, mp, self.recursive_var.get(),
                  self.gen_qa_var.get(), self.resume_var.get(),
                  stage_map, module_workers, schedule, ocr_cfg),
            daemon=True,
        ).start()

    def _stage_providers_map(self):
        """从 config.yaml 的 stage_providers 解析分层模型映射（仅保留可解析项）。"""
        return runtime_config.stage_providers_map(CONFIG, self.providers)

    def _module_workers(self):
        """模块并发数：config.yaml pipeline_module_workers（默认 1 = 串行）。"""
        return runtime_config.module_workers(CONFIG)

    def _pipeline_schedule(self):
        """三批/模块调度：config.yaml pipeline_schedule（默认 batch 三批并发）。"""
        return runtime_config.pipeline_schedule(CONFIG)

    def _ocr_config(self):
        """OCR 预处理配置：config.yaml 的 ocr 段（未启用返回 None）。"""
        return runtime_config.ocr_config(CONFIG)

    def _stop_batch(self):
        self.stop_event.set()
        self._log("停止请求已发出（将在当前阶段结束后中断）…")

    def _batch_worker(self, provider, folder, out_dir, max_pages, recursive, gen_qa, resume,
                      stage_providers=None, module_workers=1, schedule="batch", ocr_cfg=None):
        try:
            pattern = "**/*.pdf" if recursive else "*.pdf"
            pdfs = sorted(
                set(glob.glob(os.path.join(folder, pattern), recursive=recursive))
                | set(glob.glob(os.path.join(folder, pattern.upper()), recursive=recursive))
            )
            total = len(pdfs)
            if total == 0:
                self.ui_queue.put(("batch_error", f"文件夹内未找到 PDF: {folder}"))
                return
            titles = assign_unique_titles(pdfs)
            fingerprint = build_fingerprint(SCHEMA, provider, stage_providers, gen_qa)
            paper_workers = runtime_config.batch_paper_workers(CONFIG)
            self.ui_queue.put(("log", f"共找到 {total} 个 PDF，输出目录: {out_dir}"))
            if paper_workers > 1:
                self.ui_queue.put(("log", f"跨论文并发: {paper_workers} 篇同时处理（config: batch_paper_workers）"))

            counters = {"ok": 0, "fail": 0, "skipped": 0}
            counters_lock = threading.Lock()

            def process(index, pdf):
                name = os.path.basename(pdf)
                self.ui_queue.put(("progress", (index - 1, total, name)))
                # 断点续传：manifest 指纹一致（schema/模型未变）才跳过；旧版无 manifest 产物按旧行为跳过
                if resume:
                    done, reason = paper_status(out_dir, titles[pdf], fingerprint, require_qa=gen_qa)
                    if done:
                        with counters_lock:
                            counters["skipped"] += 1
                        note = "已完成，指纹一致" if reason == "ok" else "旧版产物（无 manifest）"
                        self.ui_queue.put(("log", f"[跳过] {name}（{note}）"))
                        self.ui_queue.put(("progress", (index, total, name)))
                        return
                try:
                    done_ev = None
                    for ev in run_pipeline(provider, pdf, SCHEMA, out_dir,
                                           max_pages=max_pages, generate_qa=gen_qa,
                                           stage_providers=stage_providers,
                                           max_module_workers=module_workers,
                                           schedule=schedule, ocr_cfg=ocr_cfg,
                                           title=titles[pdf]):
                        if self.stop_event.is_set():
                            return
                        if ev["event"] == "stage":
                            self.ui_queue.put(("log", f"[{index}/{total}] {name} · {ev['module']} · {ev['stage']}"))
                        elif ev["event"] == "validate":
                            self.ui_queue.put(("log", f"[{index}/{total}] {name} · 校验提醒: "
                                                      + "；".join(ev.get("warnings") or [])))
                        elif ev["event"] == "ocr_error":
                            self.ui_queue.put(("log", f"[{index}/{total}] {name} · OCR 失败，已回退本地取文: {ev.get('error', '')}"))
                        elif ev["event"] == "qa_error":
                            self.ui_queue.put(("log", f"[{index}/{total}] {name} · QA 生成失败: {ev.get('error', '')}"))
                        elif ev["event"] == "done":
                            done_ev = ev
                    if self.stop_event.is_set():
                        return
                    with counters_lock:
                        counters["ok"] += 1
                    qa_n = len(done_ev.get("qa_pairs") or []) if done_ev else 0
                    self.ui_queue.put(("log",
                                       f"[完成] {name} · 形貌分类: {done_ev.get('morphology_category')}"
                                       + (f" · QA: {qa_n} 条" if gen_qa else "")))
                except Exception as e:
                    with counters_lock:
                        counters["fail"] += 1
                    self.ui_queue.put(("log", f"[失败] {name}: {e}"))
                finally:
                    self.ui_queue.put(("progress", (index, total, name)))

            if paper_workers <= 1:
                for i, pdf in enumerate(pdfs, 1):
                    if self.stop_event.is_set():
                        break
                    process(i, pdf)
            else:
                with ThreadPoolExecutor(max_workers=paper_workers) as pool:
                    list(pool.map(lambda t: process(*t), enumerate(pdfs, 1)))

            if self.stop_event.is_set():
                self.ui_queue.put(("log", "批量处理已中断。"))
                self.ui_queue.put(("batch_error", "用户中断"))
                return
            with counters_lock:
                ok, fail, skipped = counters["ok"], counters["fail"], counters["skipped"]
            self.ui_queue.put(("log", f"===== 批量处理结束: 成功 {ok} / 跳过 {skipped} / 失败 {fail} ====="))
            self.ui_queue.put(("batch_done", out_dir))
        except Exception as e:
            self.ui_queue.put(("batch_error", str(e)))

    # ---------- 实验假设 ----------

    def _run_experiment(self):
        ok, detail = self._check_literature_dir()
        if not ok:
            messagebox.showerror("数据目录检查", detail)
            return
        lit_dir = self._literature_dir()
        name = self.provider_var.get()
        if name not in self.providers:
            messagebox.showerror("错误", f"未知模型: {name}")
            return
        provider = self.providers[name]
        # 分层模型（可选）：config.yaml stage_providers.hypothesis 命中时模拟实验整体用快模型
        _smap = self._stage_providers_map()
        if _smap and "hypothesis" in _smap:
            provider = _smap["hypothesis"]
            self._log(f"模拟实验使用分层模型: {provider['name']}")
        self.exp_stop = threading.Event()   # 实验中止事件（阶段边界生效）
        # 快速模式（默认）：refine_rounds=0 → 仅 propose(5)→select(2)，两次 LLM 调用
        refine_rounds = 1 if self.refine_var.get() else 0
        self.ui_queue.put(("exp_start", None))
        self._log("===== 模拟实验开始 =====")
        self._log("运行模式: " + ("快速（5 假设 → 筛选 2，跳过 refine 迭代）"
                                  if refine_rounds == 0 else "标准（含 1 轮 refine 迭代）"))
        threading.Thread(
            target=self._exp_worker,
            args=(provider, lit_dir, self.rag_var.get(),
                  self.focus_var.get().strip() or None, self.exp_stop, refine_rounds),
            daemon=True,
        ).start()

    def _stop_experiment(self):
        """中止进行中的模拟实验。

        说明：在阶段边界生效——正在进行的单次 LLM 调用会执行完返回后停止，
        不继续进入后续阶段（select/refine）。仅 UI 层中止，不改任何业务函数。
        """
        ev = getattr(self, "exp_stop", None)
        if ev is not None:
            ev.set()
            self._log("中止请求已发出（将在当前阶段结束后中断）…")

    def _exp_worker(self, provider, lit_dir, use_rag, focus_query, stop=None, refine_rounds=0):
        try:
            extract_files, qa_files = collect_literature(lit_dir, recursive=True)
            extracts, qa_sets = load_literature_files(extract_files, qa_files)
            if not extracts and not qa_sets:
                self.ui_queue.put(("exp_error", "目录中未找到可用的 *_extract.json / *_qa.json，请先完成数据集收集。"))
                return
            self.ui_queue.put(("log", f"文献知识库: 结构化 {len(extracts)} 篇 / QA {len(qa_sets)} 篇"))
            context = build_literature_context(extracts, qa_sets)
            rag_index = build_rag_index(extracts, qa_sets) if use_rag else None
            if rag_index is not None:
                self.ui_queue.put(("log", f"RAG 索引: {rag_index.size} 个检索单元"))
            done_ev = None
            for ev in run_hypothesis_agent(provider, context, lit_dir,
                                           rag_index=rag_index, focus_query=focus_query,
                                           refine_rounds=refine_rounds):
                if stop is not None and stop.is_set():
                    self.ui_queue.put(("log", "模拟实验已中止（不再进入后续阶段）。"))
                    self.ui_queue.put(("exp_aborted", None))
                    return
                if ev["event"] == "stage":
                    extra = f"（第 {ev['round']} 轮）" if ev["stage"] == "refine" else ""
                    self.ui_queue.put(("log", f"阶段: {ev['stage']}{extra}"))
                elif ev["event"] == "done":
                    done_ev = ev
            if done_ev is None:
                self.ui_queue.put(("exp_error", "实验假设 Agent 未返回结果。"))
                return
            self.ui_queue.put(("log", f"结果已保存: {done_ev['final_file']}"))
            self.ui_queue.put(("exp_done", self._format_plans(done_ev)))
        except Exception as e:
            self.ui_queue.put(("exp_error", str(e)))

    @staticmethod
    def _format_plans(done_ev):
        """把实验假设 Agent 的最终结果格式化为可读文本。"""
        selected = (done_ev.get("selected") or {}).get("selected") or []
        summary = (done_ev.get("selected") or {}).get("evaluation_summary") or ""
        refined = done_ev.get("refined") or []
        sel_map = {s.get("id"): s for s in selected if isinstance(s, dict)}

        lines = []
        if summary:
            lines.append(f"【总体评估】{summary}")
            lines.append("")
        for i, h in enumerate(refined, 1):
            if not isinstance(h, dict):
                continue
            s = sel_map.get(h.get("id"), {})
            lines.append(f"━━━━━━ 实验方案 {i}：{h.get('title', '')} ━━━━━━")
            if s.get("total_score") is not None:
                lines.append(f"筛选得分: {s.get('total_score')} 分 | 排名: {s.get('rank')}")
            if s.get("selection_rationale"):
                lines.append(f"筛选依据: {s['selection_rationale']}")
            lines.append(f"\n【核心假设】{h.get('hypothesis', '')}")
            if h.get("motivation"):
                lines.append(f"\n【研究动机】{h['motivation']}")
            design = h.get("experiment_design")
            if isinstance(design, dict) and design:
                lines.append("\n【实验设计】")
                for k, v in design.items():
                    lines.append(f"  · {k}: {v}")
            if h.get("expected_outcome"):
                lines.append(f"\n【预期结果】{h['expected_outcome']}")
            if h.get("predicted_indicators"):
                lines.append(f"【预测指标】{'；'.join(str(x) for x in h['predicted_indicators'])}")
            if h.get("improvements"):
                lines.append(f"\n【迭代优化说明】{h['improvements']}")
            if h.get("falsification_criteria"):
                lines.append(f"\n【证伪标准】{h['falsification_criteria']}")
            if h.get("alternative_design"):
                lines.append(f"\n【备选设计】{h['alternative_design']}")
            lines.append("")
        lines.append(f"（完整结果已保存至: {done_ev.get('final_file', '')}）")
        return "\n".join(lines)

    # ---------- 文献对话（RAG 问答） ----------

    @staticmethod
    def _chat_signature(extract_files, qa_files):
        """知识库指纹：文献文件路径 + 修改时间 + 大小。

        任一篇 extract/qa 文件新增、更新或删除，指纹都会变化，从而触发重建，
        保证每次文献提取更新后 RAG 知识库都能同步（不会出现检索不到新文献的陈旧索引）。
        """
        sig = []
        for p in sorted(set(extract_files) | set(qa_files)):
            try:
                st = os.stat(p)
                # 用亚秒精度的修改时间（保留 3 位小数），避免同一秒内的更新被漏检
                sig.append((p, round(st.st_mtime, 3), st.st_size))
            except OSError:
                sig.append((p, 0, 0))
        return tuple(sig)

    def _get_chat_index(self, force=False):
        """获取对话用 RAG 索引（复用 rag_retriever 现有函数）。

        force=True 时强制重建；否则仅当目录变化或文献指纹变化（新增/更新/删除）
        时才重建，命中缓存直接复用。
        """
        base = self._literature_dir()
        if not base or not os.path.isdir(base):
            return None
        extract_files, qa_files = collect_literature(base, recursive=True)
        sig = self._chat_signature(extract_files, qa_files)
        if (not force) and self._chat_index is not None \
                and self._chat_index_dir == base and self._chat_index_sig == sig:
            return self._chat_index  # 文献无变化，复用缓存

        extracts, qa_sets = load_literature_files(extract_files, qa_files)
        self._chat_index_dir = base
        self._chat_index_sig = sig
        if not extracts and not qa_sets:
            self._chat_index = None
            return None
        self._chat_index = build_rag_index(extracts, qa_sets)
        return self._chat_index

    def _refresh_chat_index(self):
        """手动刷新 RAG 知识库（后台线程重建，避免卡界面）。"""
        if not self._literature_dir() or not os.path.isdir(self._literature_dir()):
            messagebox.showinfo("刷新知识库", "请先在文件处理页设置 PDF 文件夹或输出目录。")
            return
        self.chat_refresh_btn.set_state("disabled")
        self.chat_dir_label.configure(text="RAG 知识库刷新中…")
        threading.Thread(target=self._refresh_index_worker, daemon=True).start()

    def _refresh_index_worker(self):
        """后台重建知识库并回报单元数。"""
        try:
            index = self._get_chat_index(force=True)
            self.ui_queue.put(("chat_index_ready", index.size if index is not None else 0))
        except Exception as e:
            self.ui_queue.put(("chat_index_ready", f"error:{e}"))

    def _update_chat_index_status(self):
        """更新文献对话页的知识库状态（目录 + 索引单元数 + 诊断提示）。"""
        full = self._literature_dir() or ""
        base = full if len(full) <= 46 else "…" + full[-46:]
        n = self._chat_index.size if self._chat_index is not None else 0
        if n:
            state = f"{n} 单元"
        elif not full:
            state = "未设置（请到文件处理页配置/批量处理）"
        elif not os.path.isdir(full):
            state = "目录不存在"
        elif not os.access(full, os.R_OK):
            state = "无读取权限"
        else:
            ext, qa = collect_literature(full, recursive=True)
            if not ext and not qa:
                state = "无抽取数据（先运行批量处理）"
            else:
                state = "未构建（提问/刷新时自动构建）"
        self.chat_dir_label.configure(text=f"文献库: {base or '（未设置）'} | RAG 知识库: {state}")

    def _send_chat(self):
        question = self.chat_input_var.get().strip()
        if not question:
            return
        provider = self._select_provider()
        if provider is None:
            return
        self.chat_input_var.set("")
        self.chat_history.append(("user", question))
        self._append_chat_bubble("user", question)
        self._show_pending_bubble()
        self.chat_send_btn.set_state("disabled")
        threading.Thread(
            target=self._chat_worker,
            args=(provider, question, self.chat_rag_var.get(),
                  list(self.chat_history[:-1][-6:])),
            daemon=True,
        ).start()

    def _chat_worker(self, provider, question, use_rag, history):
        """后台线程：检索文献片段 -> 拼上下文 -> 调用现有 LLM 接口生成回答。"""
        try:
            citations = []
            user_content = []
            if history:
                hist_text = "\n".join(("用户：" + q if r == "user" else "助手：" + q)
                                      for r, q in history)
                user_content.append({"type": "text",
                                     "text": f"--- 对话历史（上下文参考） ---\n{hist_text}"})
            if use_rag:
                index = self._get_chat_index()
                results = index.search(question, top_k=6) if index is not None else []
                if results:
                    user_content.append({
                        "type": "text",
                        "text": "--- 文献库检索片段（来自已收集的结构化 JSON 与 QA 数据集） ---\n"
                                + format_rag_results(results),
                    })
                    citations = [{"source": r.get("source"),
                                  "type": r.get("type"),
                                  "module": r.get("module")} for r in results]
            user_content.append({
                "type": "text",
                "text": f"用户问题：{question}\n请用中文回答。",
            })
            # 复用现有 LLM 调用函数（与模型选择同一接口，非流式）
            parsed, raw = _chat(provider, CHAT_SYSTEM_PROMPT, user_content,
                                parse_fn=lambda r: r)
            answer = parsed if isinstance(parsed, str) else raw
            self.ui_queue.put(("chat_done", {"answer": answer,
                                             "citations": citations,
                                             "rag_used": bool(citations)}))
        except Exception as e:
            self.ui_queue.put(("chat_error", str(e)))

    def _append_chat_bubble(self, tag, text):
        self.chat_log.configure(state="normal")
        self.chat_log.insert("end", "\n", "meta")
        self.chat_log.insert("end", f" {text} ", tag)
        self.chat_log.insert("end", "\n", "meta")
        self.chat_log.see("end")
        self.chat_log.configure(state="disabled")

    def _show_pending_bubble(self):
        self.chat_log.configure(state="normal")
        self._pending_mark = self.chat_log.index("end - 1c")
        self.chat_log.insert("end", "\n", "meta")
        self.chat_log.insert("end", " 正在检索文献并生成回答… ", "meta")
        self.chat_log.insert("end", "\n", "meta")
        self.chat_log.see("end")
        self.chat_log.configure(state="disabled")

    def _replace_pending_bubble(self, answer, citations):
        self.chat_log.configure(state="normal")
        if self._pending_mark is not None:
            self.chat_log.delete(self._pending_mark, "end - 1c")
            self._pending_mark = None
        self.chat_log.insert("end", "\n", "meta")
        self.chat_log.insert("end", f" {answer} ", "assistant")
        self.chat_log.insert("end", "\n", "meta")
        self.chat_log.see("end")
        self.chat_log.configure(state="disabled")

    def _finish_chat_bubble(self, payload):
        """队列回调：写入回答气泡 + 引用来源，恢复发送按钮。"""
        self.chat_send_btn.set_state("normal")
        answer = payload.get("answer", "")
        citations = payload.get("citations") or []
        rag_used = payload.get("rag_used", False)
        self.chat_history.append(("assistant", answer))
        self._replace_pending_bubble(answer, citations)
        self.chat_log.configure(state="normal")
        if not rag_used:
            self.chat_log.insert("end", "\n（注：本次回答基于模型自身知识，未使用文献库检索片段）\n", "meta")
        if citations:
            self.chat_log.insert("end", "\n引用来源：\n", "meta")
            for c in citations:
                self.chat_log.insert("end",
                                     f"  · {c.get('source')}（{c.get('type')} · {c.get('module')}）\n",
                                     "meta")
        self.chat_log.see("end")
        self.chat_log.configure(state="disabled")

    def _clear_chat(self):
        self.chat_history.clear()
        self._pending_mark = None
        self.chat_log.configure(state="normal")
        self.chat_log.delete("1.0", "end")
        self.chat_log.configure(state="disabled")


def main():
    _set_dpi_awareness()          # 高 DPI 适配：必须在创建 Tk 根窗口之前调用
    root = tk.Tk()
    _apply_dpi_scaling(root)      # 按实际 DPI 设置字体与像素级控件缩放
    DesktopApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
