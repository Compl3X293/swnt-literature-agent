"""性能探针（诊断工具）：量化 API 调用慢的瓶颈环节。

用法：.venv-build\\Scripts\\python.exe perf_probe.py [PDF 目录]

测量内容：
  1. 本地 PDF 文本解析耗时（验证 PDF 解析是否瓶颈）
  2. 各 LLM 提供方"最小请求"往返延迟（网络 + 网关排队 + 推理基线，
     不携带大上下文）——差异巨大即说明是 API 网关/模型端问题

说明：最小请求仅返回几个字符；真实抽取请求携带数万字符上下文且要求
长 JSON 输出，耗时往往是这里的 10~100 倍（详见 docs/PERFORMANCE.md）。
"""
import glob
import os
import sys
import time

import yaml

from pdf_extractor import extract_text

PDF_DIR = (sys.argv[1] if len(sys.argv) > 1
           else r"d:\PycharmProjects\SWNT agent-107\CNT Growth pdfs(all kind)")


def main():
    pdfs = sorted(glob.glob(os.path.join(PDF_DIR, "*.pdf")))
    print(f"PDF 总数: {len(pdfs)}")

    # 1) 本地 PDF 文本解析耗时（抽样前 3 篇）
    for pdf in pdfs[:3]:
        t0 = time.time()
        pages = extract_text(pdf, max_pages=None)
        dt = time.time() - t0
        nchars = sum(len(p["text"]) for p in pages)
        print(f"[PDF] {os.path.basename(pdf)[:50]} | 页数 {len(pages)} | "
              f"字符 {nchars} | 解析 {dt:.2f}s")

    # 2) 各模型"最小请求"往返延迟基线
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "config.yaml"), encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    providers = {p["name"]: p for p in cfg.get("llm_providers", [])}
    from llm_client import _chat
    for name in ["deepseek-v4-flash (USTC 107)", "qwen3.8-chat (USTC 107)",
                 "glm-5.3-flash (USTC 107)"]:
        provider = providers.get(name)
        if provider is None:
            continue
        t0 = time.time()
        try:
            parsed, raw = _chat(provider, "You are terse.",
                                [{"type": "text", "text": "Reply with exactly: OK"}],
                                parse_fn=lambda r: r)
            dt = time.time() - t0
            print(f"[LLM] {name} | 往返 {dt:.2f}s | 返回 {len(str(raw))} 字符")
        except Exception as e:
            print(f"[LLM] {name} | 失败: {type(e).__name__} {e}")


if __name__ == "__main__":
    main()
