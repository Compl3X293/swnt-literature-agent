"""OCR 预处理模块：把文献 PDF 逐页转写为文本（OpenAI 兼容协议）。

设计目标
--------
在结构化抽取（candidate/resolve/review/QA）之前，先把 PDF 通过 OCR 服务转为
plain text，再交给 LLM 抽取，从而：
  - 解决扫描版/图片版 PDF 无法直接取文的问题；
  - 统一不同来源 PDF 的文本质量（含表格/公式）。

配置（config.yaml 的 `ocr` 段，显式设置入口/模型/API Key）：
    ocr:
      enabled: true
      base_url: https://api.llm.ustc.edu.cn/v1
      api_key: sk-xxxx
      model: glm-4v-flash        # 你的 OCR/视觉模型
      modal: vision
      temperature: 0.0
      max_tokens: 8000
      timeout: 300
      max_retries: 2
      dpi: 150
      max_pages: null

调用链：pdf_extractor.render_page_images → llm_client._chat（视觉多模态）
        → 逐页纯文本 → pipeline 写入 <title>_ocr.txt 并用于后续抽取。
"""
import os
import sys

from llm_client import _chat, _build_paper_content, set_perf_meta
from pdf_extractor import render_page_images

OCR_SYSTEM_PROMPT = (
    "You are a precise OCR / document transcription engine for scientific papers. "
    "Transcribe the given page image into plain text FAITHFULLY.\n"
    "Rules:\n"
    "  1. Keep the reading order: title, authors, abstract, section headings, paragraphs, "
    "figure/table captions.\n"
    "  2. Render tables as Markdown tables; keep all numbers, units, chemical formulae "
    "(e.g., CoRe4, (6,5) SWNTs, 750 °C) exactly as printed.\n"
    "  3. Do NOT summarize, explain, translate or comment. Do NOT add your own words.\n"
    "  4. Never output ellipsis or placeholders such as \"……\"; transcribe completely. "
    "If a region is genuinely unreadable, write [illegible].\n"
    "  5. Return ONLY the transcribed text (no markdown code fences, no preamble)."
)


def is_enabled(ocr_cfg):
    """ocr 段是否启用（未配置/未开启返回 False）。"""
    return bool(isinstance(ocr_cfg, dict) and ocr_cfg.get("enabled"))


def build_ocr_provider(ocr_cfg):
    """由 config.yaml 的 ocr 段构造 provider 配置（独立于 llm_providers 列表）。

    API Key 支持 `api_key_env` 环境变量或 `api_key: "${VAR}"` 占位符，
    便于把密钥放在环境变量中而不写进配置文件。
    """
    missing = [k for k in ("base_url", "model") if not ocr_cfg.get(k)]
    if not ocr_cfg.get("api_key") and not ocr_cfg.get("api_key_env"):
        missing.append("api_key（或 api_key_env）")
    if missing:
        raise ValueError(f"OCR 配置缺少字段: {', '.join(missing)}（请在 config.yaml 的 ocr 段填写）")
    return {
        "name": ocr_cfg.get("name") or f"ocr:{ocr_cfg['model']}",
        "base_url": ocr_cfg["base_url"],
        "api_key": ocr_cfg.get("api_key", ""),
        "api_key_env": ocr_cfg.get("api_key_env"),
        "model": ocr_cfg["model"],
        "modal": ocr_cfg.get("modal", "vision"),
        "temperature": ocr_cfg.get("temperature", 0.0),
        "max_tokens": ocr_cfg.get("max_tokens", 8000),
        "timeout": ocr_cfg.get("timeout", 300),
        "max_retries": ocr_cfg.get("max_retries", 2),
    }


def _page_text(provider, image):
    """对单页图像做 OCR，返回 (page_text, raw)。复用现有 LLM 调用与重试/打点。"""
    set_perf_meta(stage="ocr", module=f"page_{image['page']}")
    content = [
        {"type": "text", "text": f"--- Page {image['page']} (image) ---\n"
                                 "Transcribe this page completely."},
    ] + _build_paper_content(page_images=[image])
    parsed, raw = _chat(provider, OCR_SYSTEM_PROMPT, content, parse_fn=lambda r: r)
    text = parsed if isinstance(parsed, str) else raw
    return (text or "").strip(), (raw or "")


def ocr_pdf(pdf_path, ocr_cfg, max_pages=None):
    """把 PDF 逐页 OCR 为文本。

    返回 (pages_text, raw_log)：
      pages_text: [{"page": int, "text": str}, ...]（与 pdf_extractor.extract_text 同构，
                  可直接喂给 llm_client._build_paper_content）
      raw_log   : 各页原始返回拼接文本（用于落盘排查）
    """
    provider = build_ocr_provider(ocr_cfg)
    limit = max_pages if max_pages is not None else ocr_cfg.get("max_pages")
    images = render_page_images(pdf_path, dpi=int(ocr_cfg.get("dpi", 150)), max_pages=limit)
    pages_text = []
    raw_parts = []
    for img in images:
        text, raw = _page_text(provider, img)
        pages_text.append({"page": img["page"], "text": text})
        raw_parts.append(f"===== Page {img['page']} =====\n{raw}\n")
    return pages_text, "\n".join(raw_parts)


def pages_to_text(pages_text):
    """把 pages_text 汇总为带页标记的纯文本（用于写入 <title>_ocr.txt）。"""
    return "".join(f"\n--- Page {p['page']} ---\n{p['text']}\n" for p in pages_text)


def ocr_settings_path():
    """预留：OCR 结果缓存的目录（当前与调用方输出目录一致，无需独立路径）。"""
    return os.path.dirname(sys.executable) if getattr(sys, "frozen", False) \
        else os.path.dirname(os.path.abspath(__file__))
