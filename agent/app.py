"""SWNT 文献结构化抽取 Agent —— FastAPI 后端入口。

启动： python app.py  （或 uvicorn app:app --reload）
打开： http://127.0.0.1:8002     接口文档： http://127.0.0.1:8002/docs
"""
import glob
import json
import os
import tempfile
from pathlib import Path
from typing import Iterator, Optional

import yaml
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from pydantic import BaseModel

from hypothesis_agent import (
    build_literature_context,
    collect_literature,
    load_literature_files,
    run_hypothesis_agent,
)
from llm_client import _build_paper_content, call_llm, generate_qa_dataset
from pdf_extractor import extract_text, render_page_images
from pipeline import run_pipeline
from rag_retriever import RagIndex, build_rag_index, build_rag_index_from_dir
from schema_loader import describe_schema, load_schema

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.yaml"

with open(CONFIG_PATH, "r", encoding="utf-8") as f:
    CONFIG = yaml.safe_load(f)

SCHEMA_PATH = (BASE_DIR / CONFIG.get("schema_path", "../SWNT_schema.json")).resolve()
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
    try:
        tmp.write(await file.read())
        tmp.close()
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

    返回 NDJSON 流：start / pdf_start / stage / pdf_done / done。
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

    def stream() -> Iterator[bytes]:
        yield (json.dumps(
            {"type": "start", "total": total, "folder": folder,
             "output_dir": os.path.abspath(output_dir), "provider": provider["name"]},
            ensure_ascii=False,
        ) + "\n").encode("utf-8")

        ok = 0
        fail = 0
        for i, pdf in enumerate(pdfs, 1):
            name = os.path.basename(pdf)
            yield (json.dumps({"type": "pdf_start", "index": i, "total": total, "name": name, "pdf_path": pdf}, ensure_ascii=False) + "\n").encode("utf-8")
            try:
                done_ev = None
                for ev in run_pipeline(provider, pdf, SCHEMA, output_dir,
                                       max_pages=req.max_pages, generate_qa=gen_qa,
                                       stage_providers=stage_map,
                                       max_module_workers=module_workers,
                                       schedule=schedule,
                                       ocr_cfg=ocr_cfg):
                    if ev["event"] == "stage":
                        yield (json.dumps({"type": "stage", "index": i, "module": ev["module"], "stage": ev["stage"]}, ensure_ascii=False) + "\n").encode("utf-8")
                    elif ev["event"] == "ocr_error":
                        yield (json.dumps({"type": "ocr_error", "index": i, "name": name, "error": ev.get("error", "")}, ensure_ascii=False) + "\n").encode("utf-8")
                    elif ev["event"] == "qa_error":
                        yield (json.dumps({"type": "qa_error", "index": i, "name": name, "error": ev.get("error", "")}, ensure_ascii=False) + "\n").encode("utf-8")
                    elif ev["event"] == "done":
                        done_ev = ev
                ok += 1
                qa_count = len(done_ev.get("qa_pairs") or []) if done_ev else 0
                yield (json.dumps({"type": "pdf_done", "index": i, "total": total, "name": name,
                                   "status": "ok", "folder": done_ev["folder"],
                                   "extract_file": done_ev["extract_file"],
                                   "morphology_category": done_ev.get("morphology_category"),
                                   "classify_dir": done_ev.get("classify_dir"),
                                   "qa_file": done_ev.get("qa_file"),
                                   "qa_count": qa_count}, ensure_ascii=False) + "\n").encode("utf-8")
            except Exception as e:
                fail += 1
                yield (json.dumps({"type": "pdf_done", "index": i, "total": total, "name": name,
                                   "status": "error", "error": str(e)}, ensure_ascii=False) + "\n").encode("utf-8")

        yield (json.dumps(
            {"type": "done", "total": total, "ok": ok, "fail": fail},
            ensure_ascii=False,
        ) + "\n").encode("utf-8")

    return StreamingResponse(stream(), media_type="application/x-ndjson")


@app.post("/api/generate_qa")
def generate_qa(req: QARequest):
    """对单个 PDF 生成碳纳米管合成相关问答对数据集（不跑三阶段流水线）。

    返回 qa_pairs 列表，可选保存到 output_dir。
    """
    pdf_path = req.pdf_path.strip().strip('"').strip("'")
    if not os.path.isfile(pdf_path):
        raise HTTPException(status_code=400, detail=f"PDF not found: {pdf_path}")
    provider = _select_provider(req.provider)
    try:
        modal = provider.get("modal", "text")
        if modal == "vision":
            images = render_page_images(pdf_path, max_pages=req.max_pages)
            paper_content = _build_paper_content(page_images=images)
        else:
            pages = extract_text(pdf_path, max_pages=req.max_pages)
            paper_content = _build_paper_content(pages_text=pages)
        qa_pairs, raw = generate_qa_dataset(provider, paper_content, num_pairs=req.num_pairs)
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
        with open(qa_file, "w", encoding="utf-8") as f:
            json.dump(qa_pairs, f, ensure_ascii=False, indent=2)
    return {"qa_pairs": qa_pairs, "qa_count": len(qa_pairs), "provider": provider["name"],
            "pdf_path": pdf_path, "qa_file": qa_file, "raw": raw}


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
    try:
        tmp.write(await file.read())
        tmp.close()
        modal = provider_cfg.get("modal", "text")
        if modal == "vision":
            images = render_page_images(tmp.name, max_pages=max_pages)
            paper_content = _build_paper_content(page_images=images)
        else:
            pages = extract_text(tmp.name, max_pages=max_pages)
            paper_content = _build_paper_content(pages_text=pages)
        qa_pairs, raw = generate_qa_dataset(provider_cfg, paper_content, num_pairs=num_pairs)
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
    providers = {p["name"]: p for p in CONFIG.get("llm_providers", [])}
    if not providers:
        raise HTTPException(status_code=500, detail="No llm_providers configured in config.yaml")
    key = name or CONFIG.get("default_provider")
    if key not in providers:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown provider: {key}. Available: {list(providers)}",
        )
    return providers[key]


def _stage_providers_map():
    """从 config.yaml 的 stage_providers 解析分层模型映射（性能优化，可回退）。"""
    mapping = {}
    sp = CONFIG.get("stage_providers") or {}
    plist = {p["name"]: p for p in CONFIG.get("llm_providers", [])}
    if isinstance(sp, dict):
        for stage, name in sp.items():
            if isinstance(name, str) and name and name in plist:
                mapping[stage] = plist[name]
    return mapping or None


def _module_workers():
    """模块并发数：config.yaml pipeline_module_workers（默认 1 = 串行，与旧行为一致）。"""
    try:
        return max(1, int(CONFIG.get("pipeline_module_workers", 1)))
    except Exception:
        return 1


def _pipeline_schedule():
    """调度模式：config.yaml pipeline_schedule（batch=三批并发 / module=模块并发）。"""
    s = CONFIG.get("pipeline_schedule", "batch")
    return s if s in ("batch", "module") else "batch"


def _ocr_config():
    """OCR 预处理配置：config.yaml 的 ocr 段（未启用返回 None）。"""
    cfg = CONFIG.get("ocr")
    return cfg if isinstance(cfg, dict) and cfg.get("enabled") else None


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8002)
