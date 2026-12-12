"""SWNT 文献结构化抽取 Agent —— FastAPI 后端入口。

启动： python app.py  （或 uvicorn app:app --reload）
打开： http://127.0.0.1:8002     接口文档： http://127.0.0.1:8002/docs
配置： SWNT_CONFIG 环境变量可指向外部 config.yaml（默认 agent/config.yaml）
"""
import glob
import json
import os
import queue
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Iterator, Optional

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from pydantic import BaseModel

import runtime_config
from hypothesis_agent import (
    build_literature_context,
    collect_literature,
    load_literature_files,
    run_hypothesis_agent,
)
from io_utils import write_json_atomic
from llm_client import _build_paper_content, call_llm, generate_qa_dataset
from pdf_extractor import extract_text, render_page_images
from pipeline import (
    assign_unique_titles,
    build_fingerprint,
    paper_status,
    run_pipeline,
)
from rag_retriever import RagIndex, build_rag_index, build_rag_index_from_dir
from schema_loader import describe_schema, load_schema

BASE_DIR = Path(__file__).resolve().parent
CONFIG, CONFIG_PATH = runtime_config.load_app_config()

SCHEMA_PATH = runtime_config.schema_path(CONFIG, CONFIG_PATH.parent)
SCHEMA = load_schema(SCHEMA_PATH)
SCHEMA_TEXT = describe_schema(SCHEMA, is_root=True)
assert SCHEMA_TEXT.strip(), "SCHEMA_TEXT is empty: schema was not converted into a prompt. Check schema_loader / schema_path."

app = FastAPI(title="SWNT Literature Extraction Agent")


class ExtractRequest(BaseModel):
    pdf_path: str
    provider: Optional[str] = None
    max_pages: Optional[int] = None


class BatchRequest(BaseModel):
    folder_path: str
    provider: Optional[str] = None
    max_pages: Optional[int] = None
    output_dir: Optional[str] = None
    recursive: bool = False
    generate_qa: Optional[bool] = None
    resume: bool = True  # 跳过已完成且指纹一致（manifest）的文献


class PipelineRequest(BaseModel):
    pdf_path: str
    provider: Optional[str] = None
    max_pages: Optional[int] = None
    output_dir: Optional[str] = None
    generate_qa: Optional[bool] = None


class QARequest(BaseModel):
    pdf_path: str
    provider: Optional[str] = None
    max_pages: Optional[int] = None
    num_pairs: Optional[int] = None
    output_dir: Optional[str] = None


class HypothesisRequest(BaseModel):
    """实验假设 Agent 请求：基于此前 agent 产出的结构化数据与 QA 问答对。

    literature_dir 与 extract_files/qa_files 二选一：
      - literature_dir：扫描该目录下的 *_extract.json 与 *_qa.json
      - extract_files / qa_files：显式指定文件路径列表
    """
    literature_dir: Optional[str] = None
    extract_files: Optional[list] = None
    qa_files: Optional[list] = None
    provider: Optional[str] = None
    num_hypotheses: int = 5
    top_k: int = 2
    refine_rounds: int = 0  # 0=快速模式（5→2 直接出方案，默认）；>0 为迭代优化轮数
    output_dir: Optional[str] = None
    recursive: bool = False
    max_papers: Optional[int] = None
    # ---- RAG 检索增强（可选，默认关闭，不影响原有行为）----
    use_rag: bool = False
    rag_top_k: int = 8
    rag_index_file: Optional[str] = None
    focus_query: Optional[str] = None


class RagSearchRequest(BaseModel):
    """RAG 检索请求：在已抽取的结构化数据与 QA 数据集上执行 BM25 检索。

    literature_dir 与 extract_files/qa_files 二选一（同 HypothesisRequest）。
    """
    literature_dir: Optional[str] = None
    extract_files: Optional[list] = None
    qa_files: Optional[list] = None
    recursive: bool = False
    query: str
    top_k: int = 8
    output_dir: Optional[str] = None


def _extract_one(provider, pdf_path, max_pages=None):
    """对单个 PDF 执行抽取，返回 (result_dict, raw_text)。"""
    modal = provider.get("modal", "text")
    if modal == "vision":
        images = render_page_images(pdf_path, max_pages=max_pages)
        return call_llm(provider, SCHEMA_TEXT, page_images=images)
    pages = extract_text(pdf_path, max_pages=max_pages)
    return call_llm(provider, SCHEMA_TEXT, pages_text=pages)


_UPLOAD_CHUNK = 1024 * 1024


async def _save_upload_limited(file: UploadFile, tmp_path: str):
    """分块写出上传文件并强制大小上限（防止一次性读入内存 / 超大文件）。"""
    max_bytes = runtime_config.upload_max_mb(CONFIG) * 1024 * 1024
    total = 0
    with open(tmp_path, "wb") as out:
        while True:
            chunk = await file.read(_UPLOAD_CHUNK)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise HTTPException(
                    status_code=413,
                    detail=f"上传文件超过大小限制（{max_bytes // (1024 * 1024)} MB），"
                           "可在 config.yaml 调整 upload_max_mb。",
                )
            out.write(chunk)


@app.get("/", response_class=HTMLResponse)
def index():
    return FileResponse(
        BASE_DIR / "static" / "index.html",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/api/configs")
def get_configs():
    providers = CONFIG.get("llm_providers", [])
    return {
        "providers": [
            {"name": p["name"], "modal": p.get("modal", "text"), "model": p["model"]}
            for p in providers
        ],
        "default_provider": CONFIG.get("default_provider"),
    }


@app.get("/api/schema")
def get_schema():
    return SCHEMA


@app.post("/api/extract")
def extract(req: ExtractRequest):
    pdf_path = req.pdf_path.strip().strip('"').strip("'")
    if not os.path.isfile(pdf_path):
        raise HTTPException(status_code=400, detail=f"PDF not found: {pdf_path}")
    provider = _select_provider(req.provider)
    try:
        result, raw = _extract_one(provider, pdf_path, max_pages=req.max_pages)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    return {"result": result, "provider": provider["name"], "pdf_path": pdf_path, "raw": raw}


@app.post("/api/extract_upload")
async def extract_upload(
    file: UploadFile = File(...),
    provider: Optional[str] = Form(None),
    max_pages: Optional[int] = Form(None),
):
    provider_cfg = _select_provider(provider)
    suffix = Path(file.filename or "upload.pdf").suffix or ".pdf"
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    tmp.close()
    try:
        await _save_upload_limited(file, tmp.name)
        result, raw = _extract_one(provider_cfg, tmp.name, max_pages=max_pages)
        return {"result": result, "provider": provider_cfg["name"], "pdf_path": file.filename, "raw": raw}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass


@app.post("/api/extract_pipeline")
def extract_pipeline(req: PipelineRequest):
    """对单个 PDF 跑三阶段流水线，返回最终合并结果与输出文件夹。"""
    pdf_path = req.pdf_path.strip().strip('"').strip("'")
    if not os.path.isfile(pdf_path):
        raise HTTPException(status_code=400, detail=f"PDF not found: {pdf_path}")
    provider = _select_provider(req.provider)
    out_base = req.output_dir.strip().strip('"').strip("'") if req.output_dir else os.path.dirname(os.path.abspath(pdf_path))
    if not os.path.isdir(out_base):
        os.makedirs(out_base, exist_ok=True)
    gen_qa = req.generate_qa if req.generate_qa is not None else True
    result = None
    folder = None
    extract_file = None
    morphology_category = None
    classify_dir = None
    qa_file = None
    qa_pairs = None
    try:
        for ev in run_pipeline(provider, pdf_path, SCHEMA, out_base,
                               max_pages=req.max_pages, generate_qa=gen_qa,
                               stage_providers=_stage_providers_map(),
                               max_module_workers=_module_workers(),
                               schedule=_pipeline_schedule(),
                               ocr_cfg=_ocr_config()):
            if ev["event"] == "done":
                result = ev["result"]
                folder = ev["folder"]
                extract_file = ev["extract_file"]
                morphology_category = ev.get("morphology_category")
                classify_dir = ev.get("classify_dir")
                qa_file = ev.get("qa_file")
                qa_pairs = ev.get("qa_pairs")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    return {"result": result, "provider": provider["name"], "pdf_path": pdf_path,
            "folder": folder, "extract_file": extract_file,
            "morphology_category": morphology_category, "classify_dir": classify_dir,
            "qa_file": qa_file, "qa_pairs": qa_pairs}


@app.post("/api/extract_batch")
def extract_batch(req: BatchRequest):
    """遍历指定文件夹内所有 PDF，逐个跑三阶段流水线，按"每篇一个文件夹"保存。

    返回 NDJSON 流：start / pdf_start / stage / validation / pdf_done / done。
    - resume=True 时用 manifest 指纹跳过已完成且 schema/模型未变化的文献；
    - batch_paper_workers > 1（config.yaml）时跨论文并发处理。
    单个 PDF 失败不影响后续；错误信息写入该行 error 字段。
    """
    folder = req.folder_path.strip().strip('"').strip("'")
    if not os.path.isdir(folder):
        raise HTTPException(status_code=400, detail=f"Not a folder: {folder}")

    provider = _select_provider(req.provider)
    gen_qa = req.generate_qa if req.generate_qa is not None else True
    stage_map = _stage_providers_map()
    module_workers = _module_workers()
    schedule = _pipeline_schedule()
    ocr_cfg = _ocr_config()
    paper_workers = runtime_config.batch_paper_workers(CONFIG)
    resume = bool(req.resume)

    output_dir = req.output_dir.strip().strip('"').strip("'") if req.output_dir else folder
    if not os.path.isdir(output_dir):
        os.makedirs(output_dir, exist_ok=True)

    pattern = "**/*.pdf" if req.recursive else "*.pdf"
    pdfs = sorted(
        set(glob.glob(os.path.join(folder, pattern), recursive=req.recursive))
        | set(glob.glob(os.path.join(folder, pattern.upper()), recursive=req.recursive))
    )
    if not pdfs:
        raise HTTPException(status_code=400, detail=f"No PDF files found in: {folder}")

    total = len(pdfs)
    titles = assign_unique_titles(pdfs)
    fingerprint = build_fingerprint(SCHEMA, provider, stage_map, gen_qa)

    def stream() -> Iterator[bytes]:
        def emit(record):
            return (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")

        yield emit({"type": "start", "total": total, "folder": folder,
                    "output_dir": os.path.abspath(output_dir), "provider": provider["name"],
                    "resume": resume, "paper_workers": paper_workers})

        counters = {"ok": 0, "fail": 0, "skipped": 0}
        event_queue = queue.Queue()
        cancel = threading.Event()

        def run_one(index, pdf_path):
            title = titles[pdf_path]
            try:
                if resume:
                    done, reason = paper_status(output_dir, title, fingerprint,
                                                require_qa=gen_qa)
                    if done:
                        event_queue.put((index, pdf_path, {"event": "__skip__", "reason": reason}))
                        return
                event_queue.put((index, pdf_path, {"event": "__begin__"}))
                done_ev = None
                for ev in run_pipeline(provider, pdf_path, SCHEMA, output_dir,
                                       max_pages=req.max_pages, generate_qa=gen_qa,
                                       stage_providers=stage_map,
                                       max_module_workers=module_workers,
                                       schedule=schedule, ocr_cfg=ocr_cfg, title=title):
                    if cancel.is_set():
                        break
                    event_queue.put((index, pdf_path, ev))
                    if ev["event"] == "done":
                        done_ev = ev
                event_queue.put((index, pdf_path, {"event": "__end__", "done": done_ev}))
            except Exception as e:
                event_queue.put((index, pdf_path, {"event": "__end__", "done": None, "error": str(e)}))

        pool = ThreadPoolExecutor(max_workers=paper_workers)
        try:
            for index, pdf_path in enumerate(pdfs, 1):
                pool.submit(run_one, index, pdf_path)
            pending = total
            while pending > 0:
                index, pdf_path, ev = event_queue.get()
                etype = ev.get("event")
                name = os.path.basename(pdf_path)
                if etype == "__begin__":
                    yield emit({"type": "pdf_start", "index": index, "total": total,
                                "name": name, "pdf_path": pdf_path})
                elif etype == "__skip__":
                    pending -= 1
                    counters["skipped"] += 1
                    yield emit({"type": "pdf_done", "index": index, "total": total,
                                "name": name, "status": "skipped",
                                "reason": ev.get("reason", "")})
                elif etype == "__end__":
                    pending -= 1
                    done_ev = ev.get("done")
                    if done_ev:
                        counters["ok"] += 1
                        qa_count = len(done_ev.get("qa_pairs") or [])
                        yield emit({"type": "pdf_done", "index": index, "total": total,
                                    "name": name, "status": "ok",
                                    "folder": done_ev["folder"],
                                    "extract_file": done_ev["extract_file"],
                                    "morphology_category": done_ev.get("morphology_category"),
                                    "classify_dir": done_ev.get("classify_dir"),
                                    "qa_file": done_ev.get("qa_file"),
                                    "qa_count": qa_count})
                    else:
                        counters["fail"] += 1
                        yield emit({"type": "pdf_done", "index": index, "total": total,
                                    "name": name, "status": "error",
                                    "error": ev.get("error", "unknown error")})
                elif etype == "stage":
                    yield emit({"type": "stage", "index": index,
                                "module": ev["module"], "stage": ev["stage"]})
                elif etype == "validate":
                    yield emit({"type": "validation", "index": index,
                                "module": ev.get("module"),
                                "warnings": ev.get("warnings") or []})
                elif etype in ("ocr_error", "qa_error"):
                    yield emit({"type": etype, "index": index, "name": name,
                                "error": ev.get("error", "")})
        finally:
            cancel.set()
            pool.shutdown(wait=False, cancel_futures=True)

        yield emit({"type": "done", "total": total, "ok": counters["ok"],
                    "fail": counters["fail"], "skipped": counters["skipped"]})

    return StreamingResponse(stream(), media_type="application/x-ndjson")


def _find_sibling_extract(pdf_path):
    """查找与 PDF 同名的已抽取结构化结果文件（批量流水线的产物）。

    仅按同名规则匹配（<stem>_extract.json），避免误用其它文献的数据。
    找不到返回 None。
    """
    stem = os.path.splitext(os.path.basename(pdf_path))[0]
    base = os.path.dirname(os.path.abspath(pdf_path))
    direct = os.path.join(base, f"{stem}_extract.json")
    if os.path.isfile(direct):
        return direct
    for root, dirs, files in os.walk(base):
        if root[len(base):].count(os.sep) >= 2:
            dirs[:] = []  # 限制深度，避免在大目录树上长时间遍历
        if f"{stem}_extract.json" in files:
            return os.path.join(root, f"{stem}_extract.json")
    return None


def _load_sibling_extract(pdf_path):
    """返回 (extracted_data, path)：复用同名结构化抽取结果；无则 (None, None)。"""
    path = _find_sibling_extract(pdf_path)
    if not path:
        return None, None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return (data if isinstance(data, dict) and data else None), path
    except Exception:
        return None, None


@app.post("/api/generate_qa")
def generate_qa(req: QARequest):
    """对单个 PDF 生成碳纳米管合成相关问答对数据集（不跑三阶段流水线）。

    若该 PDF 旁存在同名结构化抽取结果（<stem>_extract.json，批量流水线产物），
    会自动作为生成依据传入，使问答对包含"什么样的催化剂 → 什么样的手性/直径/密度"
    映射（否则仅凭全文生成，无结构化字段兜底）。

    返回 qa_pairs 列表，可选保存到 output_dir。
    """
    pdf_path = req.pdf_path.strip().strip('"').strip("'")
    if not os.path.isfile(pdf_path):
        raise HTTPException(status_code=400, detail=f"PDF not found: {pdf_path}")
    provider = _select_provider(req.provider)
    try:
        modal = provider.get("modal", "text")
        ground_text = None
        if modal == "vision":
            images = render_page_images(pdf_path, max_pages=req.max_pages)
            paper_content = _build_paper_content(page_images=images)
        else:
            pages = extract_text(pdf_path, max_pages=req.max_pages)
            paper_content = _build_paper_content(pages_text=pages)
            ground_text = "\n".join(p.get("text") or "" for p in pages)
        extracted_data, extracted_path = _load_sibling_extract(pdf_path)
        qa_pairs, raw = generate_qa_dataset(provider, paper_content,
                                            num_pairs=req.num_pairs,
                                            extracted_data=extracted_data,
                                            paper_text=ground_text)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    qa_file = None
    if req.output_dir:
        out_dir = req.output_dir.strip().strip('"').strip("'")
        if not os.path.isdir(out_dir):
            os.makedirs(out_dir, exist_ok=True)
        name = os.path.splitext(os.path.basename(pdf_path))[0]
        qa_file = os.path.join(out_dir, f"{name}_qa.json")
        write_json_atomic(qa_file, qa_pairs)
    return {"qa_pairs": qa_pairs, "qa_count": len(qa_pairs), "provider": provider["name"],
            "pdf_path": pdf_path, "qa_file": qa_file, "raw": raw,
            "structured_source": extracted_path}


@app.post("/api/generate_qa_upload")
async def generate_qa_upload(
    file: UploadFile = File(...),
    provider: Optional[str] = Form(None),
    max_pages: Optional[int] = Form(None),
    num_pairs: Optional[int] = Form(None),
):
    """上传 PDF 并生成碳纳米管合成相关问答对数据集。"""
    provider_cfg = _select_provider(provider)
    suffix = Path(file.filename or "upload.pdf").suffix or ".pdf"
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    tmp.close()
    try:
        await _save_upload_limited(file, tmp.name)
        modal = provider_cfg.get("modal", "text")
        ground_text = None
        if modal == "vision":
            images = render_page_images(tmp.name, max_pages=max_pages)
            paper_content = _build_paper_content(page_images=images)
        else:
            pages = extract_text(tmp.name, max_pages=max_pages)
            paper_content = _build_paper_content(pages_text=pages)
            ground_text = "\n".join(p.get("text") or "" for p in pages)
        qa_pairs, raw = generate_qa_dataset(provider_cfg, paper_content,
                                            num_pairs=num_pairs, paper_text=ground_text)
        return {"qa_pairs": qa_pairs, "qa_count": len(qa_pairs),
                "provider": provider_cfg["name"], "pdf_path": file.filename,
                "qa_file": None, "raw": raw}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass


@app.post("/api/hypothesis/run")
def hypothesis_run(req: HypothesisRequest):
    """实验假设 Agent：基于此前 agent 的结构化抽取结果与 QA 问答对，
    执行"提出 5 个假设 → 筛选最优 2 个 → 迭代优化"闭环。

    输入来源二选一：literature_dir（扫描目录）或 extract_files + qa_files（显式列表）。
    输出保存至 <output_dir>/hypothesis_agent/ 文件夹。
    """
    # ---- 解析文献来源 ----
    if req.literature_dir:
        lit_dir = req.literature_dir.strip().strip('"').strip("'")
        try:
            extract_files, qa_files = collect_literature(lit_dir, recursive=req.recursive)
        except FileNotFoundError as e:
            raise HTTPException(status_code=400, detail=str(e))
    else:
        extract_files = req.extract_files or []
        qa_files = req.qa_files or []

    if not extract_files and not qa_files:
        raise HTTPException(
            status_code=400,
            detail="No literature data found. Provide literature_dir with "
                   "*_extract.json/*_qa.json files, or explicit extract_files/qa_files.",
        )

    extracts, qa_sets = load_literature_files(extract_files, qa_files)
    if not extracts and not qa_sets:
        raise HTTPException(status_code=400, detail="Failed to load any literature data files.")

    provider = _select_provider(req.provider)
    # 分层模型（可选）：config.yaml stage_providers.hypothesis 命中时整体用该模型
    _smap = _stage_providers_map()
    if _smap and "hypothesis" in _smap:
        provider = _smap["hypothesis"]

    out_dir = (req.output_dir.strip().strip('"').strip("'") if req.output_dir
               else (req.literature_dir.strip().strip('"').strip("'") if req.literature_dir
                     else os.path.dirname(os.path.abspath(extract_files[0] if extract_files else qa_files[0]))))
    if not os.path.isdir(out_dir):
        os.makedirs(out_dir, exist_ok=True)

    literature_context = build_literature_context(
        extracts, qa_sets, max_papers=req.max_papers or 20
    )

    # ---- RAG 检索增强（可选）----
    rag_index = None
    if req.rag_index_file:
        idx_path = req.rag_index_file.strip().strip('"').strip("'")
        try:
            rag_index = RagIndex.load(idx_path)
        except (FileNotFoundError, ValueError) as e:
            raise HTTPException(status_code=400, detail=f"Failed to load RAG index: {e}")
    elif req.use_rag:
        rag_index = build_rag_index(extracts, qa_sets)

    done_ev = None
    try:
        for ev in run_hypothesis_agent(
            provider, literature_context, out_dir,
            num_hypotheses=req.num_hypotheses, top_k=req.top_k,
            refine_rounds=req.refine_rounds,
            rag_index=rag_index, rag_top_k=req.rag_top_k,
            focus_query=req.focus_query,
        ):
            if ev["event"] == "done":
                done_ev = ev
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

    if done_ev is None:
        raise HTTPException(status_code=500, detail="Hypothesis agent produced no result.")

    return {
        "provider": provider["name"],
        "num_papers_extract": len(extracts),
        "num_papers_qa": len(qa_sets),
        "use_rag": rag_index is not None,
        "rag_units": rag_index.size if rag_index is not None else 0,
        "folder": done_ev["folder"],
        "final_file": done_ev["final_file"],
        "proposed_count": len(done_ev.get("proposed") or []),
        "selected": done_ev.get("selected"),
        "refined": done_ev.get("refined"),
    }


@app.post("/api/rag/search")
def rag_search(req: RagSearchRequest):
    """RAG 检索：在结构化抽取结果与 QA 数据集构建的知识库上执行 BM25 检索。

    支持 literature_dir（扫描目录）或显式 extract_files/qa_files 列表。
    可选把构建的索引持久化到 <output_dir>/rag_index.json，供后续
    实验假设 Agent 通过 rag_index_file 复用。
    """
    query = req.query.strip()
    if not query:
        raise HTTPException(status_code=400, detail="query must not be empty")

    # ---- 解析文献来源并构建索引 ----
    if req.literature_dir:
        lit_dir = req.literature_dir.strip().strip('"').strip("'")
        try:
            rag_index = build_rag_index_from_dir(lit_dir, recursive=req.recursive)
        except FileNotFoundError as e:
            raise HTTPException(status_code=400, detail=str(e))
    else:
        extract_files = req.extract_files or []
        qa_files = req.qa_files or []
        if not extract_files and not qa_files:
            raise HTTPException(
                status_code=400,
                detail="No literature data provided. Use literature_dir or "
                       "extract_files/qa_files.",
            )
        extracts, qa_sets = load_literature_files(extract_files, qa_files)
        rag_index = build_rag_index(extracts, qa_sets)

    if rag_index.size == 0:
        raise HTTPException(status_code=400, detail="RAG index is empty: no usable literature data.")

    results = rag_index.search(query, top_k=req.top_k)

    # ---- 可选：索引持久化 ----
    index_file = None
    if req.output_dir:
        out_dir = req.output_dir.strip().strip('"').strip("'")
        if not os.path.isdir(out_dir):
            os.makedirs(out_dir, exist_ok=True)
        index_file = os.path.join(out_dir, "rag_index.json")
        rag_index.save(index_file)

    return {
        "query": query,
        "total_units": rag_index.size,
        "top_k": req.top_k,
        "results": results,
        "index_file": index_file,
    }


def _select_provider(name: Optional[str]):
    try:
        return runtime_config.select_provider(CONFIG, name)
    except KeyError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=500, detail=str(e))


def _stage_providers_map():
    """从 config.yaml 的 stage_providers 解析分层模型映射（性能优化，可回退）。"""
    return runtime_config.stage_providers_map(CONFIG)


def _module_workers():
    """模块并发数：config.yaml pipeline_module_workers（默认 1 = 串行）。"""
    return runtime_config.module_workers(CONFIG)


def _pipeline_schedule():
    """调度模式：config.yaml pipeline_schedule（batch=三批并发 / module=模块并发）。"""
    return runtime_config.pipeline_schedule(CONFIG)


def _ocr_config():
    """OCR 预处理配置：config.yaml 的 ocr 段（未启用返回 None）。"""
    return runtime_config.ocr_config(CONFIG)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8002)
