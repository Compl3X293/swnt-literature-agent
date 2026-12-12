"""三阶段流水线编排器。

对一个 PDF 执行 candidate -> resolve -> review，按"每篇一个文件夹"落盘：

    <output_base>/<title>/
    ├── schema.json
    ├── candidate_<module>.json
    ├── candidate_<module>.raw.txt
    ├── resolve_<module>.raw.txt
    ├── review_<module>.raw.txt
    └── <title>_extract.json

run_pipeline 是生成器，逐阶段 yield 事件字典，供上层流式推送进度。
"""
import hashlib
import json
import os
import shutil
import time

from io_utils import write_text_atomic
from llm_client import (
    _build_paper_content,
    apply_review,
    extract_candidate,
    generate_qa_dataset,
    resolve_module,
    review_module,
)
from ocr_client import is_enabled as ocr_is_enabled, ocr_pdf, pages_to_text
from pdf_extractor import extract_text, render_page_images
from schema_loader import describe_schema, top_level_modules
from validators import validate_module


def _safe_title(pdf_path):
    """从 PDF 文件名生成安全的文件夹/文件名。

    截断到 60 字符并追加 8 字符哈希后缀，避免 Windows 路径超长（MAX_PATH=260）。
    """
    name = os.path.splitext(os.path.basename(pdf_path))[0]
    for ch in '<>:"/\\|?*':
        name = name.replace(ch, "_")
    name = name.strip(" ._") or "untitled"
    # 截断超长文件名：保留前 60 字符 + 8 字符哈希，保证唯一性且总路径不超限
    if len(name) > 60:
        short = name[:60]
        digest = hashlib.md5(name.encode("utf-8")).hexdigest()[:8]
        name = f"{short}_{digest}"
    return name


def assign_unique_titles(pdf_paths):
    """为一批 PDF 生成唯一输出标题。

    递归批量时不同子目录可能存在同名 PDF；此时对重名者追加路径哈希后缀，
    避免落到同一输出文件夹互相覆盖。返回 {pdf_path: title}。
    """
    titles = {}
    used = {}
    for pdf in pdf_paths:
        title = _safe_title(pdf)
        abspath = os.path.abspath(pdf)
        candidate = title
        while candidate in used and used[candidate] != abspath:
            digest = hashlib.md5(abspath.encode("utf-8")).hexdigest()[:8]
            candidate = f"{title}_{digest}"
            if candidate in used and used[candidate] != abspath:
                # 极端情况（不同路径同哈希前缀）继续加长哈希
                digest = hashlib.md5(abspath.encode("utf-8")).hexdigest()[:12]
                candidate = f"{title}_{digest}"
        used[candidate] = abspath
        titles[pdf] = candidate
    return titles


def _write(path, text):
    write_text_atomic(path, text)


# ===================== 运行清单（manifest）与断点续传 =====================

MANIFEST_NAME = "_manifest.json"


def schema_fingerprint(schema):
    return hashlib.sha256(
        json.dumps(schema, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def _provider_name(provider):
    provider = provider or {}
    return provider.get("name") or provider.get("model") or ""


def build_fingerprint(schema, provider, stage_providers=None, gen_qa=True):
    """本次运行的关键指纹：schema 哈希 + 各阶段生效模型 + 是否生成 QA。

    断点续传据此判断既有结果是否仍然“新鲜”；model/schema 变化后旧结果会被重跑。
    """
    return {
        "schema_sha256": schema_fingerprint(schema),
        "models": {
            "default": _provider_name(provider),
            "candidate": _provider_name(pick_stage_provider(provider, stage_providers, "candidate")),
            "resolve": _provider_name(pick_stage_provider(provider, stage_providers, "resolve")),
            "review": _provider_name(pick_stage_provider(provider, stage_providers, "review")),
            "qa": _provider_name(pick_stage_provider(provider, stage_providers, "qa")),
        },
        "gen_qa": bool(gen_qa),
    }


def _write_manifest(folder, title, pdf_path, fingerprint, extra=None):
    try:
        stat = os.stat(pdf_path)
        pdf_size, pdf_mtime = stat.st_size, round(stat.st_mtime, 3)
    except OSError:
        pdf_size, pdf_mtime = None, None
    manifest = {
        "format_version": 1,
        "title": title,
        "pdf_path": os.path.abspath(pdf_path),
        "pdf_size": pdf_size,
        "pdf_mtime": pdf_mtime,
        "created_at": round(time.time(), 3),
        "fingerprint": fingerprint,
    }
    if isinstance(extra, dict):
        manifest.update(extra)
    _write(os.path.join(folder, MANIFEST_NAME),
           json.dumps(manifest, ensure_ascii=False, indent=2))


def paper_status(out_base_dir, title, fingerprint, require_qa=True):
    """断点续传判定，返回 (done, reason)。

    - 缺少 extract（或要求 QA 时缺 qa）→ 未完成；
    - 有 manifest 且指纹一致 → done/go；
    - 有 manifest 但指纹不一致 → 未完成（stale，schema/模型已变化需重跑）；
    - 无 manifest（旧版本产物）→ 视为完成（legacy，保持旧行为兼容）。
    """
    folder = os.path.join(out_base_dir, title)
    if not os.path.isfile(os.path.join(folder, f"{title}_extract.json")):
        return False, "missing"
    if require_qa and not os.path.isfile(os.path.join(folder, f"{title}_qa.json")):
        return False, "missing_qa"
    manifest_path = os.path.join(folder, MANIFEST_NAME)
    if not os.path.isfile(manifest_path):
        return True, "legacy"
    try:
        with open(manifest_path, "r", encoding="utf-8") as f:
            manifest = json.load(f)
    except Exception:
        return False, "manifest_unreadable"
    if isinstance(manifest, dict) and manifest.get("fingerprint") == fingerprint:
        return True, "ok"
    return False, "stale"


MORPHOLOGY_CATEGORIES = [
    ("SWNT powder", ["powder"]),
    ("random network", ["random"]),
    ("horizontally aligned SWNT", ["horizontally", "horizontal"]),
    ("Vertically aligned SWNT", ["vertically", "vertical"]),
]

# "powder" 的排除语境：这些表述描述的是催化剂/前驱体粉末，而非 SWNT 形貌
_POWDER_NEGATIVE_CONTEXT = (
    "catalyst powder", "metal powder", "precursor powder",
    "support powder", "powder catalyst", "powder precursor",
)


def _morphology_category(finals):
    """从抽取结果取 SWNT morphology 并规范化为四个固定分类之一。

    四类：SWNT powder / random network / horizontally aligned SWNT / Vertically aligned SWNT。
    缺失/为空/无法识别 -> "unknown"。
    """
    morph = None
    sp = finals.get("swnt_property") if isinstance(finals, dict) else None
    if isinstance(sp, dict):
        morph = sp.get("swnt_morphology")
    if not morph or not isinstance(morph, str) or not morph.strip():
        return "unknown"
    text = morph.strip().lower()
    for canonical, keywords in MORPHOLOGY_CATEGORIES:
        for kw in keywords:
            if kw not in text:
                continue
            if kw == "powder" and any(neg in text for neg in _POWDER_NEGATIVE_CONTEXT):
                continue  # "catalyst powder" 之类是催化剂形态，不是 SWNT 形貌
            return canonical
    return "unknown"


def _classify_by_morphology(out_base_dir, category, extract_file, pdf_path, title=None):
    """把抽取结果 JSON 与原 PDF 复制到 morphology 分类文件夹，返回该文件夹路径。

    PDF 副本以 title（唯一）命名，避免不同子目录同名 PDF 在分类目录中互相覆盖。
    """
    cls_dir = os.path.join(out_base_dir, "_by_morphology", category)
    os.makedirs(cls_dir, exist_ok=True)
    if extract_file and os.path.isfile(extract_file):
        shutil.copy2(extract_file, os.path.join(cls_dir, os.path.basename(extract_file)))
    if pdf_path and os.path.isfile(pdf_path):
        dst_name = ((title or _safe_title(pdf_path)) + os.path.splitext(pdf_path)[1])
        shutil.copy2(pdf_path, os.path.join(cls_dir, dst_name))
    return cls_dir


def pick_stage_provider(provider, stage_providers, stage):
    """分层模型选择（性能优化，可回退）。

    stage_providers: {阶段名: 提供方配置 dict}（由调用方从 config.yaml 解析）。
    命中则本阶段使用该（更快的）模型，否则回退到主 provider —— 未配置时
    行为与改造前完全一致。
    """
    if isinstance(stage_providers, dict):
        mapped = stage_providers.get(stage)
        if isinstance(mapped, dict):
            return mapped
    return provider


def _stage_candidate(provider, stage_providers, mname, mnode, paper_content, folder):
    """阶段函数 1/3：candidate（候选证据）——把某模块的字段从原文抽取为片段并落盘。"""
    candidate, craw = extract_candidate(
        pick_stage_provider(provider, stage_providers, "candidate"), mname,
        describe_schema(mnode), paper_content)
    _write(os.path.join(folder, f"candidate_{mname}.json"), json.dumps(candidate, ensure_ascii=False, indent=2))
    _write(os.path.join(folder, f"candidate_{mname}.raw.txt"), craw)
    return candidate


def _stage_resolve(provider, stage_providers, mname, mnode, candidate, paper_content, folder):
    """阶段函数 2/3：resolve（结构化解析）——依赖 candidate，输出符合 schema 的 JSON。"""
    resolved, rraw = resolve_module(
        pick_stage_provider(provider, stage_providers, "resolve"), mname, mnode, candidate, paper_content)
    _write(os.path.join(folder, f"resolve_{mname}.raw.txt"), rraw)
    return resolved


def _stage_review(provider, stage_providers, mname, mnode, resolved, candidate, folder):
    """阶段函数 3/3：review（审核纠错）——依赖 resolve。

    审核输入包含 candidate 阶段的逐字证据片段与确定性校验 warnings，
    使审核能核对事实而不仅是检查格式。返回 (review, warnings)。
    """
    warnings = validate_module(mname, resolved)
    review, vraw = review_module(
        pick_stage_provider(provider, stage_providers, "review"),
        mname, mnode, resolved, candidate=candidate, warnings=warnings)
    _write(os.path.join(folder, f"review_{mname}.raw.txt"), vraw)
    return review, warnings


def _run_module(provider, stage_providers, mname, mnode, paper_content, folder):
    """单个顶层模块顺序执行 candidate -> resolve -> review。

    三阶段之间存在严格依赖（resolve 依赖 candidate、review 依赖 resolve），
    单模块内必须顺序；不同模块相互独立，供 "module" 调度串行或并发复用。
    返回 (事件列表, 最终数据)。
    """
    events = [
        {"event": "stage", "module": mname, "stage": "candidate"},
        {"event": "stage", "module": mname, "stage": "resolve"},
        {"event": "stage", "module": mname, "stage": "review"},
    ]
    candidate = _stage_candidate(provider, stage_providers, mname, mnode, paper_content, folder)
    resolved = _stage_resolve(provider, stage_providers, mname, mnode,
                              candidate, paper_content, folder)
    review, warnings = _stage_review(provider, stage_providers, mname, mnode,
                                     resolved, candidate, folder)
    if warnings:
        events.append({"event": "validate", "module": mname, "warnings": warnings})
    return events, apply_review(resolved, review, module_schema_node=mnode), warnings


def run_pipeline(provider, pdf_path, schema, out_base_dir, max_pages=None, generate_qa=True,
                 stage_providers=None, max_module_workers=1, schedule="module", ocr_cfg=None,
                 title=None):
    """对单个 PDF 跑三阶段流水线；生成器，yield 事件字典。

    最终事件 {"event":"done", "folder", "extract_file", "result"}。
    当 generate_qa=True 时，在三阶段流水线完成后追加一个 QA 数据集生成阶段，
    产出 <title>_qa.json 与 <title>_qa.raw.txt，并在 done 事件中携带 qa_file / qa_pairs。

    性能优化参数（均可回退，默认与旧行为一致）：
      - stage_providers: {candidate|resolve|review|qa: 提供方配置}，实现分层模型
      - max_module_workers: 并发线程数（>1 生效）
      - schedule:
          "module"（默认）：四个顶层模块整体并发，各自内部 candidate→resolve→review
          "batch"      ：三个全局批次（先四模块 candidate 并发 → 再 resolve 并发 → 再 review 并发），
                         批间以 LLM 依赖为界，同一批内按模块顺序上报事件
      - ocr_cfg: config.yaml 的 `ocr` 段；enabled 时先 OCR 转文本再抽取（失败自动回退本地取文）
      - title: 显式指定输出标题（批量处理时由 assign_unique_titles 去重）；默认由文件名生成
    """
    title = title or _safe_title(pdf_path)
    folder = os.path.join(out_base_dir, title)
    os.makedirs(folder, exist_ok=True)

    modules = top_level_modules(schema)

    # 一次性准备 PDF 内容：优先 OCR 预处理（可选），失败回退本地文本/图像
    modal = provider.get("modal", "text")
    ocr_used = False
    ground_text = None  # 供 QA grounding 校验的论文纯文本（vision 且未 OCR 时为 None）
    if ocr_is_enabled(ocr_cfg):
        yield {"event": "stage", "module": "ocr", "stage": "preprocess"}
        try:
            ocr_pages, ocr_raw = ocr_pdf(pdf_path, ocr_cfg, max_pages=max_pages)
            paper_content = _build_paper_content(pages_text=ocr_pages)
            _write(os.path.join(folder, f"{title}_ocr.txt"), pages_to_text(ocr_pages))
            _write(os.path.join(folder, f"{title}_ocr.raw.txt"), ocr_raw)
            ground_text = pages_to_text(ocr_pages)
            ocr_used = True
        except Exception as e:
            yield {"event": "ocr_error", "module": "ocr", "error": str(e)}
    if not ocr_used:
        if modal == "vision":
            images = render_page_images(pdf_path, max_pages=max_pages)
            paper_content = _build_paper_content(page_images=images)
        else:
            pages = extract_text(pdf_path, max_pages=max_pages)
            paper_content = _build_paper_content(pages_text=pages)
            ground_text = "\n".join(p.get("text") or "" for p in pages)

    # 拷贝 schema 副本
    _write(os.path.join(folder, "schema.json"), json.dumps(schema, ensure_ascii=False, indent=2))

    yield {"event": "start", "title": title, "folder": folder, "modules": list(modules)}

    # ---- 逐模块三阶段（调度：serial/module 并发 / batch 三批并发）----
    finals = {}
    all_warnings = {}
    module_names = list(modules.keys())
    workers = max(1, int(max_module_workers or 1))
    if schedule == "batch":
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=workers) as pool:
            # 批1 candidate：四模块并发
            cand = {}
            futs = {m: pool.submit(_stage_candidate, provider, stage_providers,
                                   m, modules[m], paper_content, folder) for m in module_names}
            for m in module_names:
                cand[m] = futs[m].result()
                yield {"event": "stage", "module": m, "stage": "candidate"}
            # 批2 resolve：依赖本模块 candidate，四模块并发
            res = {}
            futs = {m: pool.submit(_stage_resolve, provider, stage_providers,
                                   m, modules[m], cand[m], paper_content, folder) for m in module_names}
            for m in module_names:
                res[m] = futs[m].result()
                yield {"event": "stage", "module": m, "stage": "resolve"}
            # 批3 review：依赖本模块 resolve，四模块并发
            rev = {}
            futs = {m: pool.submit(_stage_review, provider, stage_providers,
                                   m, modules[m], res[m], cand[m], folder) for m in module_names}
            for m in module_names:
                review, warnings = futs[m].result()
                yield {"event": "stage", "module": m, "stage": "review"}
                if warnings:
                    all_warnings[m] = warnings
                    yield {"event": "validate", "module": m, "warnings": warnings}
                finals[m] = apply_review(res[m], review, module_schema_node=modules[m])
    elif workers > 1:  # schedule == "module" 且并发开启
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {mname: pool.submit(_run_module, provider, stage_providers,
                                          mname, modules[mname], paper_content, folder)
                       for mname in module_names}
            # 仍按模块顺序消费并 yield，保证 UI/日志顺序稳定
            for mname in module_names:
                events, final, warnings = futures[mname].result()
                for ev in events:
                    yield ev
                if warnings:
                    all_warnings[mname] = warnings
                finals[mname] = final
    else:  # 默认串行（与改造前行为一致）
        for mname in module_names:
            events, final, warnings = _run_module(provider, stage_providers,
                                                  mname, modules[mname], paper_content, folder)
            for ev in events:
                yield ev
            if warnings:
                all_warnings[mname] = warnings
            finals[mname] = final

    extract_file = os.path.join(folder, f"{title}_extract.json")
    _write(extract_file, json.dumps(finals, ensure_ascii=False, indent=2))

    # 按 SWNT morphology 分类整理：复制结果 JSON 与原 PDF 到分类文件夹
    category = _morphology_category(finals)
    classify_dir = _classify_by_morphology(out_base_dir, category, extract_file, pdf_path, title)

    # ---- 问答对数据集生成（可选附加阶段，不影响原有抽取结果）----
    qa_file = None
    qa_pairs = None
    if generate_qa:
        yield {"event": "stage", "module": "qa_dataset", "stage": "generate"}
        try:
            qa_pairs, qa_raw = generate_qa_dataset(
                pick_stage_provider(provider, stage_providers, "qa"),
                paper_content, extracted_data=finals, paper_text=ground_text
            )
            qa_file = os.path.join(folder, f"{title}_qa.json")
            _write(qa_file, json.dumps(qa_pairs, ensure_ascii=False, indent=2))
            _write(os.path.join(folder, f"{title}_qa.raw.txt"), qa_raw)
            # 同步复制到 morphology 分类文件夹
            if classify_dir and os.path.isdir(classify_dir):
                shutil.copy2(qa_file, os.path.join(classify_dir, os.path.basename(qa_file)))
        except Exception as e:
            yield {"event": "qa_error", "module": "qa_dataset", "error": str(e)}

    # ---- 运行清单：记录指纹供断点续传判断结果是否过期 ----
    fingerprint = build_fingerprint(schema, provider, stage_providers, generate_qa)
    _write_manifest(folder, title, pdf_path, fingerprint, extra={
        "morphology_category": category,
        "qa_count": len(qa_pairs) if isinstance(qa_pairs, list) else 0,
        "ocr_used": ocr_used,
        "page_limit": max_pages,
        "validation_warnings": all_warnings,
    })

    yield {"event": "done", "title": title, "folder": folder,
           "extract_file": extract_file, "result": finals,
           "morphology_category": category, "classify_dir": classify_dir,
           "qa_file": qa_file, "qa_pairs": qa_pairs, "ocr_used": ocr_used,
           "validation_warnings": all_warnings}
