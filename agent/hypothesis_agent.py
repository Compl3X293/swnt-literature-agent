"""实验假设 Agent（Hypothesis Agent）。

与前序 Agent 协同工作：消费三阶段流水线产出的结构化抽取结果
（<title>_extract.json）与 QA 数据集（<title>_qa.json），执行
"提出假设 → 筛选假设 → 迭代优化" 三步闭环：

    1. propose : 每轮提出 5 个可实验验证的科学假设
    2. select  : 从 5 个假设中筛选出最优的 2 个（多维度评分）
    3. refine  : 对选出的 2 个假设进行进一步优化迭代（批评-改进循环）

输出落盘结构（<output_dir>/hypothesis_agent/）：

    hypotheses_proposed.json / .raw.txt        # 5 个初始假设
    hypotheses_selected.json / .raw.txt        # 筛选出的 2 个 + 评分依据
    hypotheses_refined_round{N}.json / .raw.txt  # 每轮迭代优化结果
    hypotheses_final.json                      # 最终优化后的 2 个假设

run_hypothesis_agent 是生成器，逐阶段 yield 事件字典（与 pipeline.run_pipeline
风格一致），供上层流式推送进度。
"""
import glob
import json
import os

from io_utils import write_text_atomic
from llm_client import _chat, parse_json, parse_json_array, set_perf_meta
from rag_retriever import build_rag_context, format_rag_results

# 默认参数：每轮 5 个假设，筛选 2 个，迭代优化 2 轮
DEFAULT_NUM_HYPOTHESES = 5
DEFAULT_TOP_K = 2
DEFAULT_REFINE_ROUNDS = 2

# 文献上下文默认字符预算（≈ tokens × 4），避免论文库增大后提示词超窗
DEFAULT_CONTEXT_CHAR_BUDGET = 120_000


def _write(path, text):
    write_text_atomic(path, text)


# ===================== 文献上下文构建 =====================

def load_literature_files(extract_files, qa_files):
    """加载已生成的结构化抽取结果与 QA 数据集文件。

    extract_files / qa_files 为路径列表；返回
    extracts: [{"source": 文件名, "data": {...}}, ...]
    qa_sets:   [{"source": 文件名, "pairs": [...]}, ...]
    单个文件加载失败时跳过（不中断整体流程）。
    """
    extracts = []
    for p in extract_files or []:
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and data:
                extracts.append({"source": os.path.basename(p), "data": data})
        except Exception:
            continue

    qa_sets = []
    for p in qa_files or []:
        try:
            with open(p, "r", encoding="utf-8") as f:
                pairs = json.load(f)
            if isinstance(pairs, list) and pairs:
                qa_sets.append({"source": os.path.basename(p), "pairs": pairs})
        except Exception:
            continue

    return extracts, qa_sets


def collect_literature(literature_dir, recursive=False):
    """扫描目录，收集所有 *_extract.json 与 *_qa.json 文献数据。

    返回 (extract_files, qa_files) 两个路径列表（已排序）。
    """
    if not os.path.isdir(literature_dir):
        raise FileNotFoundError(f"Not a folder: {literature_dir}")
    pat_ext = "**/*_extract.json" if recursive else "*_extract.json"
    pat_qa = "**/*_qa.json" if recursive else "*_qa.json"
    extract_files = sorted(glob.glob(os.path.join(literature_dir, pat_ext), recursive=recursive))
    qa_files = sorted(glob.glob(os.path.join(literature_dir, pat_qa), recursive=recursive))
    return extract_files, qa_files


def build_literature_context(extracts, qa_sets, max_papers=20,
                             max_chars=DEFAULT_CONTEXT_CHAR_BUDGET):
    """把结构化抽取结果与 QA 问答对拼装为供假设生成的文献上下文 content 列表。

    max_papers 限制纳入的结构化抽取结果数量；max_chars 为总字符预算
    （≈ tokens × 4），超出后停止纳入后续论文并注明省略数量，避免提示词超窗。
    """
    content = []
    content.append({
        "type": "text",
        "text": (
            "--- LITERATURE KNOWLEDGE BASE (from prior extraction agents) ---\n"
            "Below are (A) structured extraction results and (B) QA-pair summaries "
            "from SWNT synthesis papers. Use them as the EVIDENCE BASE for hypothesis "
            "generation. Every hypothesis must be grounded in this evidence.\n"
        ),
    })

    used_chars = 0
    included = 0
    omitted = 0

    # (A) 结构化抽取结果
    for i, item in enumerate(extracts[:max_papers], 1):
        data_str = json.dumps(item["data"], ensure_ascii=False, indent=2)
        block = f"[Paper {i}] {item['source']} — structured extraction:\n{data_str}\n"
        if max_chars and used_chars + len(block) > max_chars and included > 0:
            omitted += max(0, min(len(extracts), max_papers) - i + 1)
            break
        used_chars += len(block)
        included += 1
        content.append({"type": "text", "text": block})

    # (B) QA 问答对（方法→结果因果叙事）
    if qa_sets:
        qa_lines = []
        for j, item in enumerate(qa_sets[:max_papers], 1):
            block_lines = [f"[Paper {j}] {item['source']} — QA pairs:"]
            for qa in item["pairs"]:
                if not isinstance(qa, dict):
                    continue
                q = str(qa.get("question", "")).strip()
                a = str(qa.get("answer", "")).strip()
                if q or a:
                    block_lines.append(f"  Q: {q}\n  A: {a}")
            block_lines.append("")
            block = "\n".join(block_lines)
            if max_chars and used_chars + len(block) > max_chars and qa_lines:
                omitted += 1
                break
            used_chars += len(block)
            qa_lines.append(block)
        if qa_lines:
            content.append({
                "type": "text",
                "text": "--- QA-PAIR SUMMARIES (cause-effect narratives) ---\n" + "\n".join(qa_lines),
            })

    if omitted:
        content.append({
            "type": "text",
            "text": (f"({omitted} more papers omitted to fit the context budget; "
                     "rely on the included evidence and note any inference.)"),
        })

    if not extracts and not qa_sets:
        content.append({
            "type": "text",
            "text": "(No literature data provided. Hypotheses must be flagged as speculative.)",
        })
    return content


# ===================== RAG 检索增强（可选） =====================

# propose 阶段默认检索主题（未指定 focus_query 时使用）
DEFAULT_RAG_FOCUS_QUERY = (
    "SWNT synthesis catalyst design chirality selectivity "
    "growth mechanism temperature carbon source morphology density"
)


def _rag_block_for_hypotheses(rag_index, hypotheses, top_k_each, header):
    """按每条假设的内容分别检索相关证据，合并为单个 content 块文本。"""
    sections = []
    for h in hypotheses:
        if not isinstance(h, dict):
            continue
        query = " ".join(filter(None, [
            str(h.get("title", "")),
            str(h.get("hypothesis", "")),
            " ".join(str(x) for x in (h.get("predicted_indicators") or [])),
        ]))
        results = rag_index.search(query, top_k=top_k_each)
        if results:
            sections.append(f"== Evidence relevant to {h.get('id', 'hypothesis')} ==\n"
                            f"{format_rag_results(results)}")
    if not sections:
        return []
    return [{"type": "text", "text": header + "\n" + "\n\n".join(sections)}]


# ===================== 阶段1：提出实验假设 =====================

PROPOSE_SYSTEM = (
    "You are a creative yet rigorous researcher in single-walled carbon nanotube "
    "(SWNT) synthesis and catalysis. Based on the LITERATURE KNOWLEDGE BASE provided "
    "(structured extraction results + QA-pair summaries from prior agents), propose "
    "EXPERIMENTAL HYPOTHESES that advance the field.\n"
    "\nEach hypothesis MUST:\n"
    "  1. Be a testable, falsifiable statement connecting synthesis variables "
    "(catalyst design, temperature, carbon source, gas composition, support, etc.) "
    "to SWNT outcomes (chirality selectivity, morphology, density, metallicity...).\n"
    "  2. Be grounded in the evidence base — cite which papers/findings motivate it.\n"
    "  3. Fill a GAP: go beyond what the existing papers already demonstrated "
    "(e.g., novel catalyst combination, unexplored condition window, mechanism test).\n"
    "  4. Include a concrete experiment design (methods, variables, controls, "
    "characterization techniques) and a predicted outcome with measurable indicators.\n"
    "\nReturn ONLY a JSON array. Each element MUST have keys: "
    '"id" (sequential like "hyp_01"), "title" (short name), "hypothesis" (the testable '
    'statement), "motivation" (why, grounded in the literature), "experiment_design" '
    '(object with keys: method, catalyst, carbon_source, key_variables, characterization), '
    '"expected_outcome", "predicted_indicators" (array of measurable quantities), '
    '"supporting_evidence" (array of findings from the knowledge base), "risks". '
    "Do not include any text outside the JSON array."
)


def propose_hypotheses(provider, literature_context, num_hypotheses=DEFAULT_NUM_HYPOTHESES,
                       rag_index=None, rag_top_k=8, focus_query=None):
    """阶段1：提出 num_hypotheses 个实验假设，返回 (hyp_list, raw)。

    rag_index 提供时启用 RAG 增强：先按 focus_query（或默认主题）检索
    最相关的文献证据，拼入提示词后再生成假设。默认 None 时行为不变。
    """
    set_perf_meta(stage="hyp_propose")
    context = list(literature_context)
    if rag_index is not None:
        query = (focus_query or DEFAULT_RAG_FOCUS_QUERY)
        results = rag_index.search(query, top_k=rag_top_k)
        context += build_rag_context(
            results, header="--- RAG retrieved evidence (for hypothesis proposal) ---"
        )
    user = context + [{
        "type": "text",
        "text": (
            f"Propose exactly {num_hypotheses} DISTINCT experimental hypotheses "
            "(covering different angles: catalyst design, growth mechanism, condition "
            "optimization, chirality control, scalability...). Return only the JSON array."
        ),
    }]
    parsed, raw = _chat(provider, PROPOSE_SYSTEM, user, parse_fn=parse_json_array,
                        json_mode=True)
    if parsed is None:
        raise ValueError(f"Hypothesis proposal produced invalid JSON.\n--- RAW ---\n{raw}")
    if not isinstance(parsed, list):
        raise ValueError(f"Hypothesis proposal expected a JSON array, got {type(parsed).__name__}")
    return [_normalize_hypothesis(h, i) for i, h in enumerate(parsed, 1)], raw


def _normalize_hypothesis(item, idx):
    """规范化单条假设记录，补齐缺失字段。"""
    if not isinstance(item, dict):
        item = {"hypothesis": str(item)}
    design = item.get("experiment_design")
    if not isinstance(design, dict):
        design = {"method": str(design) if design else ""}
    return {
        "id": item.get("id") or f"hyp_{idx:02d}",
        "title": item.get("title") or "",
        "hypothesis": item.get("hypothesis") or "",
        "motivation": item.get("motivation") or "",
        "experiment_design": design,
        "expected_outcome": item.get("expected_outcome") or "",
        "predicted_indicators": item.get("predicted_indicators") or [],
        "supporting_evidence": item.get("supporting_evidence") or [],
        "risks": item.get("risks") or "",
    }


# ===================== 阶段2：筛选最优假设 =====================

SELECT_SYSTEM = (
    "You are a critical scientific review panel for SWNT synthesis research. "
    "Given a set of proposed experimental hypotheses and the literature evidence base, "
    "evaluate EACH hypothesis on four dimensions (score 0-10 each):\n"
    "  - scientific_novelty: does it go beyond existing published results?\n"
    "  - feasibility: can it be tested with realistic CVD/catalysis experiments?\n"
    "  - impact: if confirmed, how much does it advance chirality/morphology control?\n"
    "  - evidence_support: how well is it grounded in the provided literature?\n"
    "\nThen select the TOP hypotheses with the highest total scores.\n"
    "\nReturn ONLY a JSON object: {\"evaluations\": [{\"id\", \"scores\": "
    "{scientific_novelty, feasibility, impact, evidence_support}, \"total_score\", "
    "\"comment\"}, ...], \"selected\": [{\"id\", \"rank\", \"total_score\", "
    "\"selection_rationale\"}, ...], \"evaluation_summary\": \"...\"}. "
    "List ALL hypotheses in evaluations; list ONLY the selected top ones in selected, "
    "ranked best-first. Do not include any text outside the JSON object."
)


def select_top_hypotheses(provider, hypotheses, literature_context, top_k=DEFAULT_TOP_K,
                          rag_index=None, rag_top_k=8):
    """阶段2：对假设多维度评分并筛选出最优 top_k 个。

    返回 (result_dict, raw)。result_dict 含 evaluations / selected /
    evaluation_summary；selected 中每项额外携带完整假设内容（hypothesis 字段）。

    rag_index 提供时启用 RAG 增强：按每条假设的内容分别检索文献证据，
    供评分（尤其是 evidence_support 维度）参考。默认 None 时行为不变。
    """
    set_perf_meta(stage="hyp_select")
    hyp_str = json.dumps(hypotheses, ensure_ascii=False, indent=2)
    user = [
        {"type": "text", "text": f"Proposed hypotheses (JSON):\n{hyp_str}"},
    ] + list(literature_context)
    if rag_index is not None:
        user += _rag_block_for_hypotheses(
            rag_index, hypotheses, top_k_each=max(2, rag_top_k // 2),
            header="--- RAG retrieved evidence per hypothesis (for scoring) ---",
        )
    user.append({
        "type": "text",
        "text": f"Evaluate all hypotheses and select the TOP {top_k}. Return only the JSON object.",
    })
    parsed, raw = _chat(provider, SELECT_SYSTEM, user, parse_fn=parse_json, json_mode=True)
    if parsed is None:
        raise ValueError(f"Hypothesis selection produced invalid JSON.\n--- RAW ---\n{raw}")
    if not isinstance(parsed, dict):
        raise ValueError(f"Hypothesis selection expected a JSON object, got {type(parsed).__name__}")

    # 规范化：selected 项回填完整假设内容
    hyp_map = {h["id"]: h for h in hypotheses}
    selected = []
    for item in (parsed.get("selected") or [])[:top_k]:
        if not isinstance(item, dict):
            continue
        hid = item.get("id")
        full = hyp_map.get(hid)
        entry = {
            "id": hid,
            "rank": item.get("rank"),
            "total_score": item.get("total_score"),
            "selection_rationale": item.get("selection_rationale") or "",
        }
        if full:
            entry["hypothesis"] = full
        selected.append(entry)

    result = {
        "evaluations": parsed.get("evaluations") or [],
        "selected": selected,
        "evaluation_summary": parsed.get("evaluation_summary") or "",
    }
    if not selected:
        # 兜底：LLM 未给出有效选择时，按假设顺序取前 top_k 个
        for h in hypotheses[:top_k]:
            result["selected"].append({"id": h["id"], "rank": None,
                                       "total_score": None,
                                       "selection_rationale": "fallback (LLM selection unavailable)",
                                       "hypothesis": h})
    return result, raw


# ===================== 阶段3：迭代优化 =====================

REFINE_SYSTEM = (
    "You are a senior experimentalist optimizing SWNT synthesis hypotheses before "
    "they are sent to the lab. For EACH hypothesis given (already selected as most "
    "promising), perform a CRITIQUE-AND-REFINE cycle:\n"
    "\nStep 1 — CRITIQUE: identify weaknesses: ambiguous predictions, confounding "
    "variables, missing controls, unrealistic conditions, weak grounding in the "
    "literature evidence base.\n"
    "Step 2 — REFINE: produce an improved version that sharpens the hypothesis into "
    "a quantitative, falsifiable statement; make the experiment design concrete "
    "(exact catalyst system, temperature window, gas composition, characterization "
    "plan with expected signals); add falsification criteria (what result would "
    "disprove it) and, when useful, an alternative design.\n"
    "\nReturn ONLY a JSON array, one element per input hypothesis. Each element MUST "
    'have keys: "id" (same as input), "title", "hypothesis" (refined testable '
    'statement), "critique" (weaknesses found), "improvements" (what was changed and '
    'why), "experiment_design" (object: method, catalyst, carbon_source, '
    'key_variables, characterization), "expected_outcome", "predicted_indicators" '
    '(array), "falsification_criteria", "alternative_design", "supporting_evidence". '
    "Do not include any text outside the JSON array."
)


def refine_hypotheses(provider, hypotheses, literature_context, round_idx=1,
                      previous_critique=None, rag_index=None, rag_top_k=8):
    """阶段3：对筛选出的假设执行一轮批评-改进迭代，返回 (refined_list, raw)。

    previous_critique 为上一轮的优化结果（JSON 字符串），供本轮继续深化。
    rag_index 提供时启用 RAG 增强：按每条假设检索文献证据，
    用于批评与改进的实证依据。默认 None 时行为不变。
    """
    set_perf_meta(stage="hyp_refine", round=round_idx)
    hyp_str = json.dumps(hypotheses, ensure_ascii=False, indent=2)
    user = [
        {"type": "text", "text": f"Hypotheses to refine (JSON):\n{hyp_str}"},
    ]
    if previous_critique:
        user.append({
            "type": "text",
            "text": (
                f"Previous refinement round {round_idx - 1} result (build on it, do not "
                f"regress):\n{previous_critique}",
            ),
        })
    user.extend(list(literature_context))
    if rag_index is not None:
        user += _rag_block_for_hypotheses(
            rag_index, hypotheses, top_k_each=max(2, rag_top_k // 2),
            header="--- RAG retrieved evidence per hypothesis (for critique and refinement) ---",
        )
    user.append({
        "type": "text",
        "text": (
            f"This is refinement round {round_idx}. Critique and refine each hypothesis. "
            "Return only the JSON array."
        ),
    })
    parsed, raw = _chat(provider, REFINE_SYSTEM, user, parse_fn=parse_json_array,
                        json_mode=True)
    if parsed is None:
        raise ValueError(f"Hypothesis refinement (round {round_idx}) produced invalid JSON.\n--- RAW ---\n{raw}")
    if not isinstance(parsed, list):
        raise ValueError(f"Hypothesis refinement (round {round_idx}) expected a JSON array, "
                         f"got {type(parsed).__name__}")
    refined = [_normalize_refined(h, i) for i, h in enumerate(parsed, 1)]
    return refined, raw


def _normalize_refined(item, idx):
    """规范化迭代优化后的假设记录。"""
    if not isinstance(item, dict):
        item = {}
    base = _normalize_hypothesis(item, idx)
    base["critique"] = item.get("critique") or ""
    base["improvements"] = item.get("improvements") or ""
    base["falsification_criteria"] = item.get("falsification_criteria") or ""
    base["alternative_design"] = item.get("alternative_design") or ""
    return base


# ===================== 编排器 =====================

def run_hypothesis_agent(provider, literature_context, out_dir,
                         num_hypotheses=DEFAULT_NUM_HYPOTHESES,
                         top_k=DEFAULT_TOP_K,
                         refine_rounds=DEFAULT_REFINE_ROUNDS,
                         rag_index=None, rag_top_k=8, focus_query=None):
    """实验假设 Agent 主流程：生成器，逐阶段 yield 事件字典。

    流程：propose（N 个假设）→ select（Top-K）→ refine（迭代优化 R 轮）。
    最终事件 {"event": "done", "folder", "final_file", "proposed", "selected", "refined"}。

    rag_index 提供时启用 RAG 检索增强（各阶段自动检索相关文献证据，
    并把检索日志落盘为 rag_retrieval_log.json）；默认 None 时行为不变。
    """
    folder = os.path.join(out_dir, "hypothesis_agent")
    os.makedirs(folder, exist_ok=True)

    use_rag = rag_index is not None
    rag_log = {"enabled": use_rag, "focus_query": focus_query, "queries": []}

    yield {"event": "start", "folder": folder,
           "num_hypotheses": num_hypotheses, "top_k": top_k,
           "refine_rounds": refine_rounds, "rag": use_rag}

    # ---- 阶段1：提出假设 ----
    yield {"event": "stage", "stage": "propose", "round": 1}
    if use_rag:
        rag_log["queries"].append({
            "stage": "propose", "query": focus_query or DEFAULT_RAG_FOCUS_QUERY,
            "results": [
                {"rank": r["rank"], "score": r["score"], "source": r["source"],
                 "type": r["type"], "module": r.get("module")}
                for r in rag_index.search(focus_query or DEFAULT_RAG_FOCUS_QUERY,
                                          top_k=rag_top_k)
            ],
        })
    proposed, praw = propose_hypotheses(provider, literature_context,
                                        num_hypotheses=num_hypotheses,
                                        rag_index=rag_index, rag_top_k=rag_top_k,
                                        focus_query=focus_query)
    _write(os.path.join(folder, "hypotheses_proposed.json"),
           json.dumps(proposed, ensure_ascii=False, indent=2))
    _write(os.path.join(folder, "hypotheses_proposed.raw.txt"), praw)

    # ---- 阶段2：筛选最优假设 ----
    yield {"event": "stage", "stage": "select"}
    if use_rag:
        rag_log["queries"].append({
            "stage": "select", "per_hypothesis": [
                {"id": h.get("id"), "results": [
                    {"rank": r["rank"], "score": r["score"], "source": r["source"]}
                    for r in rag_index.search(
                        f'{h.get("title", "")} {h.get("hypothesis", "")}',
                        top_k=max(2, rag_top_k // 2))
                ]} for h in proposed
            ],
        })
    selection, sraw = select_top_hypotheses(provider, proposed, literature_context,
                                            top_k=top_k,
                                            rag_index=rag_index, rag_top_k=rag_top_k)
    _write(os.path.join(folder, "hypotheses_selected.json"),
           json.dumps(selection, ensure_ascii=False, indent=2))
    _write(os.path.join(folder, "hypotheses_selected.raw.txt"), sraw)

    # 当前待优化的假设（携带完整内容）
    current = [s.get("hypothesis") for s in selection["selected"] if s.get("hypothesis")]
    current = current or proposed[:top_k]

    # ---- 阶段3：迭代优化（refine_rounds<=0 时跳过，仅 propose+select 快速模式）----
    refined = current
    prev_str = None
    _rounds = (range(1, int(refine_rounds) + 1)
               if (refine_rounds and int(refine_rounds) > 0) else range(0))
    for r in _rounds:
        yield {"event": "stage", "stage": "refine", "round": r}
        if use_rag:
            rag_log["queries"].append({
                "stage": "refine", "round": r, "per_hypothesis": [
                    {"id": h.get("id"), "results": [
                        {"rank": rk["rank"], "score": rk["score"], "source": rk["source"]}
                        for rk in rag_index.search(
                            f'{h.get("title", "")} {h.get("hypothesis", "")}',
                            top_k=max(2, rag_top_k // 2))
                    ]} for h in current
                ],
            })
        refined, rraw = refine_hypotheses(provider, current, literature_context,
                                          round_idx=r, previous_critique=prev_str,
                                          rag_index=rag_index, rag_top_k=rag_top_k)
        _write(os.path.join(folder, f"hypotheses_refined_round{r}.json"),
               json.dumps(refined, ensure_ascii=False, indent=2))
        _write(os.path.join(folder, f"hypotheses_refined_round{r}.raw.txt"), rraw)
        prev_str = json.dumps(refined, ensure_ascii=False, indent=2)
        current = refined  # 上一轮优化结果作为下一轮输入，形成迭代闭环

    final_file = os.path.join(folder, "hypotheses_final.json")
    _write(final_file, json.dumps({
        "selected": selection["selected"],
        "evaluation_summary": selection["evaluation_summary"],
        "final_refined_hypotheses": refined,
    }, ensure_ascii=False, indent=2))

    # RAG 检索日志落盘（未启用 RAG 时不生成）
    if use_rag:
        _write(os.path.join(folder, "rag_retrieval_log.json"),
               json.dumps(rag_log, ensure_ascii=False, indent=2))

    yield {"event": "done", "folder": folder, "final_file": final_file,
           "proposed": proposed, "selected": selection, "refined": refined,
           "rag": use_rag}
