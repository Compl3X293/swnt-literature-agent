"""LLM 调用与结构化 JSON 解析。

提供两种抽取模式：
  - call_llm           ：单次整篇抽取（向后兼容）
  - extract_candidate / resolve_module / review_module ：三阶段流水线
"""
import json
import logging
import os
import re
import sys
import threading
import time
from openai import OpenAI

from schema_loader import conforms

logger = logging.getLogger(__name__)

# ---- 客户端缓存：按 (base_url, api_key) 复用 OpenAI 实例，避免重复 TCP/TLS 握手 ----
_CLIENT_CACHE = {}

# ---- provider 并发信号量（可选限流）：provider 配置 max_concurrency > 0 时生效 ----
_SEM_INIT_LOCK = threading.Lock()
_PROVIDER_SEMS = {}

# ---- 性能日志（监控）：记录每次 LLM 调用的耗时 / usage / 重试 / 结果 ----
_PERF_LOCK = threading.Lock()
_PERF_META_LOCAL = threading.local()   # 当前线程的调用点元数据（阶段/模块/PDF）
_PERF_MAX_BYTES = 20 * 1024 * 1024     # 性能日志单文件上限，超过后轮转为 .1


def user_data_dir():
    """运行时用户数据目录（settings / 性能日志等）。

    frozen（exe）模式下写入 %LOCALAPPDATA%\\SWNT-Agent（Windows），
    避免在 exe 所在目录散落文件（尤其 exe 放在只读目录或共享目录时）。
    非 Windows / 环境变量缺失时退回 ~/.swnt-agent；开发模式退回脚本目录。
    """
    if not getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(__file__))
    try:
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        d = os.path.join(base, "SWNT-Agent") if base \
            else os.path.join(os.path.expanduser("~"), ".swnt-agent")
        os.makedirs(d, exist_ok=True)
        return d
    except Exception:
        return os.path.dirname(os.path.abspath(sys.executable))


def _perf_log_dir():
    """性能日志目录：frozen 时为用户数据目录，开发模式为脚本目录。"""
    return user_data_dir()


def _resolve_api_key(provider):
    """解析 API Key：优先 api_key_env 指定的环境变量，其次 api_key 中的 ${VAR} 占位符。

    便于把密钥放在环境变量中而不写进 config.yaml，避免配置文件泄露密钥：
        llm_providers:
          - name: xxx
            api_key_env: SWNT_API_KEY      # 从环境变量读取
            # api_key: "${SWNT_API_KEY}"   # 等价写法
    """
    env_name = str(provider.get("api_key_env") or "").strip()
    if env_name:
        val = os.environ.get(env_name, "").strip()
        if val:
            return val
    raw = str(provider.get("api_key") or "").strip()
    if not raw:
        return ""
    if "${" in raw:
        raw = re.sub(r"\$\{([^}]+)\}", lambda m: os.environ.get(m.group(1).strip(), ""), raw).strip()
    return raw


def set_perf_meta(**kwargs):
    """为当前线程下一次 LLM 调用附加元数据（stage/module 等，纯监控用途）。"""
    try:
        _PERF_META_LOCAL.data = dict(kwargs)
    except Exception:
        pass


def _consume_perf_meta():
    """取走并清空当前线程的调用点元数据。"""
    try:
        meta = dict(getattr(_PERF_META_LOCAL, "data", None) or {})
        _PERF_META_LOCAL.data = None
        return meta
    except Exception:
        return {}


def _perf_write(record):
    """把一条调用记录追加写入 llm_perf.ndjson（失败静默，不影响主流程）。

    超过 _PERF_MAX_BYTES 时轮转为 llm_perf.ndjson.1（只保留一份历史），避免无限增长。
    """
    try:
        path = os.path.join(_perf_log_dir(), "llm_perf.ndjson")
        with _PERF_LOCK:
            try:
                if os.path.isfile(path) and os.path.getsize(path) > _PERF_MAX_BYTES:
                    os.replace(path, path + ".1")
            except OSError:
                pass
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _get_client(provider):
    """获取或创建缓存的 OpenAI 客户端实例（API Key 支持环境变量注入）。"""
    api_key = _resolve_api_key(provider)
    if not api_key:
        raise ValueError(
            f"未配置 API Key（provider={provider.get('name')}）：请在 config.yaml 填写 api_key，"
            "或设置 api_key_env 并提供对应环境变量。"
        )
    cache_key = (provider["base_url"], api_key)
    client = _CLIENT_CACHE.get(cache_key)
    if client is None:
        client = OpenAI(
            base_url=provider["base_url"],
            api_key=api_key,
            timeout=provider.get("timeout", 300),
        )
        _CLIENT_CACHE[cache_key] = client
    return client


def _provider_semaphore(provider):
    """provider 级并发信号量（config: max_concurrency，>0 时生效）；未配置返回 None。"""
    try:
        limit = int(provider.get("max_concurrency") or 0)
    except (TypeError, ValueError):
        limit = 0
    if limit <= 0:
        return None
    key = (provider.get("base_url"), provider.get("name"), limit)
    with _SEM_INIT_LOCK:
        sem = _PROVIDER_SEMS.get(key)
        if sem is None:
            sem = threading.BoundedSemaphore(limit)
            _PROVIDER_SEMS[key] = sem
    return sem


_RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}


def _is_retryable_error(exc):
    """判断异常是否值得重试：超时/连接/限流/服务端 5xx 重试，鉴权/参数错误不重试。"""
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status in _RETRYABLE_STATUS
    name = type(exc).__name__.lower()
    if any(k in name for k in ("timeout", "connection", "ratelimit", "internalserver")):
        return True
    if any(k in name for k in ("authentication", "permission", "badrequest", "notfound")):
        return False
    return "api" in name


SINGLE_SYSTEM_PROMPT = (
    "You are a meticulous research assistant that extracts structured data from "
    "scientific literature about single-walled carbon nanotube (SWNT) synthesis. "
    "Return ONLY a single valid JSON object that strictly follows the provided schema. "
    "Do not include any explanation, markdown fences, or text outside the JSON. "
    "Use null for fields whose information is not present in the paper. "
    "For array fields (e.g. swnt_chirality, active_species, inlet_gas_component), "
    "include one entry per distinct item reported in the paper; never collapse "
    "multiple items into a single representative entry."
)


def _user_prompt(schema_text):
    return (
        "Extract structured data from the paper content below according to this schema:\n\n"
        f"{schema_text}\n\n"
        "Return only the JSON object."
    )


def _build_paper_content(pages_text=None, page_images=None):
    """把 PDF 内容组装成 OpenAI 多模态 content 列表。"""
    content = []
    if pages_text:
        for p in pages_text:
            content.append({"type": "text", "text": f"\n--- Page {p['page']} ---\n{p['text']}"})
    if page_images:
        for img in page_images:
            content.append({"type": "text", "text": f"\n--- Page {img['page']} (image) ---"})
            content.append({
                "type": "image_url",
                "image_url": {"url": f"data:image/png;base64,{img['b64']}"},
            })
    return content


def _repair_truncated_json(raw):
    """尝试修复被 max_tokens 截断的 JSON 文本。

    策略：找到最后一个完整的键值对结束位置，截断后面的残余，
    然后补齐缺少的右括号/右方括号。
    """
    s = raw.strip()
    # 去掉 markdown 代码块标记
    m = re.search(r"```(?:json)?\s*(.*?)```", s, re.DOTALL)
    if m:
        s = m.group(1).strip()

    # 逐字符扫描，找到最后一个"安全截断点"——即值结束后的逗号或括号
    # 安全截断点意味着此位置之前的 JSON 结构是完整的
    depth_obj = 0  # {} 嵌套深度
    depth_arr = 0  # [] 嵌套深度
    in_string = False
    escape = False
    last_safe_pos = -1

    for i, ch in enumerate(s):
        if escape:
            escape = False
            continue
        if ch == '\\' and in_string:
            escape = True
            continue
        if ch == '"' and not escape:
            in_string = not in_string
            continue
        if in_string:
            continue
        # 不在字符串内
        if ch == '{':
            depth_obj += 1
        elif ch == '}':
            depth_obj -= 1
            if depth_obj >= 0:
                last_safe_pos = i
        elif ch == '[':
            depth_arr += 1
        elif ch == ']':
            depth_arr -= 1
            if depth_arr >= 0:
                last_safe_pos = i
        elif ch == ',':
            # 逗号是安全截断点（逗号后的内容可以丢弃）
            last_safe_pos = i

    if last_safe_pos < 0:
        return None

    # 截断到最后一个安全位置 + 1
    truncated = s[:last_safe_pos + 1]
    # 去掉末尾多余的逗号（JSON 不允许尾逗号）
    truncated = truncated.rstrip()
    if truncated.endswith(','):
        truncated = truncated[:-1]

    # 补齐缺少的右括号
    # 重新计算深度
    depth_obj = 0
    depth_arr = 0
    in_string = False
    escape = False
    for ch in truncated:
        if escape:
            escape = False
            continue
        if ch == '\\' and in_string:
            escape = True
            continue
        if ch == '"' and not escape:
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch == '{':
            depth_obj += 1
        elif ch == '}':
            depth_obj -= 1
        elif ch == '[':
            depth_arr += 1
        elif ch == ']':
            depth_arr -= 1

    # 补齐
    truncated += ']' * depth_arr + '}' * depth_obj
    return truncated


def _chat(provider, system, user_content, parse_fn=None, json_mode=False):
    """底层调用：返回 (parsed_or_None, raw_text)。

    parse_fn 用于从原始返回中提取结构化数据，默认 parse_json（解析 JSON 对象）。
    若解析失败则 parsed 为 None（调用方自行处理）。

    json_mode: 指定本次调用要求 JSON 输出。仅当 provider 配置了 `json_mode: true`
    时才会向网关传 response_format={"type": "json_object"}（网关不支持时保持默认关闭）。

    自动重试：
      - 超时/连接/限流(429)/服务端 5xx：按 max_retries 自动重试，间隔递增。
      - 输出截断（finish_reason=length）：先尝试修复 JSON；修复失败则追加
        "请精简输出"提示后重试，最多重试 max_retries 次。
    """
    if parse_fn is None:
        parse_fn = parse_json
    client = _get_client(provider)
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user_content}]

    max_retries = provider.get("max_retries", 3)
    last_exc = None
    _t0 = time.time()
    _meta = _consume_perf_meta()
    sem = _provider_semaphore(provider)

    def _perf(status, attempt=None, usage=None, finish=None, error=None, raw_len=0):
        """记录一次调用结果到性能日志（不影响调用语义）。"""
        try:
            rec = {
                "ts": round(time.time(), 3),
                "provider": provider.get("name"),
                "model": provider.get("model"),
                "stage": _meta.get("stage"),
                "module": _meta.get("module"),
                "round": _meta.get("round"),
                "status": status,          # ok / length_fixed / unparsed / length_retry / error
                "elapsed_s": round(time.time() - _t0, 3),
                "attempt": attempt,
                "retries": max(0, (attempt or 1) - 1),
                "finish_reason": finish,
                "error": error,
                "prompt_tokens": getattr(usage, "prompt_tokens", None),
                "completion_tokens": getattr(usage, "completion_tokens", None),
                "total_tokens": getattr(usage, "total_tokens", None),
                "raw_len": raw_len,
            }
            _perf_write(rec)
        except Exception:
            pass

    for attempt in range(1, max_retries + 1):
        try:
            create_kwargs = dict(
                model=provider["model"],
                messages=messages,
                temperature=provider.get("temperature", 0.0),
                max_tokens=provider.get("max_tokens", 8000),
            )
            if json_mode and provider.get("json_mode"):
                create_kwargs["response_format"] = {"type": "json_object"}
            if sem is None:
                resp = client.chat.completions.create(**create_kwargs)
            else:
                with sem:
                    resp = client.chat.completions.create(**create_kwargs)
            choice = resp.choices[0]
            raw = choice.message.content or ""
            finish_reason = getattr(choice, "finish_reason", None)
            usage = getattr(resp, "usage", None)

            # 先直接解析
            try:
                parsed = parse_fn(raw)
                _perf("ok", attempt, usage, finish_reason, raw_len=len(raw))
                return parsed, raw
            except Exception:
                pass

            # 解析失败：如果是因为截断，尝试修复 JSON
            if finish_reason == "length":
                logger.warning("LLM 输出被 max_tokens 截断（attempt %d/%d），尝试修复 JSON…",
                               attempt, max_retries)
                repaired = _repair_truncated_json(raw)
                if repaired:
                    try:
                        parsed = parse_fn(repaired)
                        logger.info("JSON 修复成功（截断修复）")
                        _perf("length_fixed", attempt, usage, finish_reason, raw_len=len(raw))
                        return parsed, raw  # 返回原始 raw 以便排查
                    except Exception:
                        logger.warning("JSON 修复失败，将重试并要求精简输出")

                # 修复失败：追加精简提示后重试
                if attempt < max_retries:
                    concise_hint = (
                        "\n\nIMPORTANT: Your previous response was truncated because it exceeded "
                        "the max token limit. Please be MORE CONCISE. For array fields, keep only "
                        "the most essential snippets (max 5 per field). Remove redundant entries. "
                        "Keep the response short enough to fit within the token limit."
                    )
                    messages = messages[:2] + messages[2:]  # 保留原始 messages
                    messages.append({"role": "assistant", "content": raw})
                    messages.append({"role": "user", "content": concise_hint})
                    wait = 2 ** (attempt - 1)
                    time.sleep(wait)
                    _perf("length_retry", attempt, usage, finish_reason, raw_len=len(raw))
                    continue

            # 其它解析失败（占位符/围栏异常/格式错误等）：追加纠错提示后重试（自愈）
            if attempt < max_retries:
                if "…" in raw or "..." in raw:
                    logger.warning("LLM 输出疑似占位符（省略号）而非真实 JSON（attempt %d/%d），"
                                   "追加纠错提示重试…", attempt, max_retries)
                else:
                    logger.warning("LLM 输出不是合法 JSON（attempt %d/%d），追加纠错提示重试…",
                                   attempt, max_retries)
                fix_hint = (
                    "\n\nYOUR PREVIOUS RESPONSE WAS NOT VALID JSON. "
                    "Return ONLY one valid JSON value exactly as the task requires. "
                    "Do NOT wrap it in markdown code fences. Do NOT output ellipsis or "
                    "placeholders such as \"……\" or \"...\". Do NOT omit or abbreviate content. "
                    "Escape quotes inside strings correctly and do not add trailing commas."
                )
                messages = messages[:2]
                messages.append({"role": "assistant", "content": raw})
                messages.append({"role": "user", "content": fix_hint})
                time.sleep(2 ** (attempt - 1))
                _perf("retry_unparsed", attempt, usage, finish_reason, raw_len=len(raw))
                continue

            # 非截断导致的解析失败，或重试已用尽
            _perf("unparsed", attempt, usage, finish_reason, raw_len=len(raw))
            return None, raw

        except Exception as e:
            last_exc = e
            err_name = type(e).__name__
            # 仅超时/连接/限流/服务端错误重试；鉴权失败、参数错误等直接抛出
            is_retryable = _is_retryable_error(e)
            if not is_retryable or attempt == max_retries:
                logger.warning("LLM 调用失败（第 %d/%d 次，%s），不再重试: %s",
                               attempt, max_retries, err_name, e)
                _perf("error", attempt, error=f"{err_name}: {e}")
                raise
            wait = 2 ** (attempt - 1)
            logger.warning("LLM 调用失败（第 %d/%d 次，%s），%ds 后重试: %s",
                           attempt, max_retries, err_name, wait, e)
            time.sleep(wait)
    # 理论上不会走到这里，但保险起见
    _perf("error", max_retries, error=f"{type(last_exc).__name__}: {last_exc}")
    raise last_exc


def call_llm(provider, schema_text, pages_text=None, page_images=None):
    """单次整篇抽取，返回 (parsed_dict, raw_text)；解析失败抛异常。"""
    set_perf_meta(stage="call_llm")
    content = [{"type": "text", "text": _user_prompt(schema_text)}] + _build_paper_content(pages_text, page_images)
    parsed, raw = _chat(provider, SINGLE_SYSTEM_PROMPT, content)
    if parsed is None:
        raise ValueError(f"LLM output is not valid JSON.\n--- RAW OUTPUT ---\n{raw}")
    return parsed, raw


# ===================== 三阶段流水线 =====================

CANDIDATE_SYSTEM = (
    "You extract CANDIDATE EVIDENCE from a scientific paper for ONE schema module. "
    "For each field listed in the module schema, collect the key verbatim text snippets "
    "from the paper that inform that field. Include up to 5 most informative snippets per field; "
    "remove near-duplicates. "
    "Return ONLY a JSON object mapping each field name to an array of verbatim strings. "
    "Use an empty array [] if the paper contains no evidence for a field. "
    "Keep snippets concise (trim surrounding context) to fit within the token limit. "
    "Do not interpret or structure the values yet; keep them as close to the original text as possible. "
    "Never output ellipsis or placeholders (e.g., \"……\"): return the complete valid JSON object."
)

RESOLVE_SYSTEM = (
    "You STRUCTURE candidate evidence into a clean JSON object for ONE schema module. "
    "Given the candidate snippets and the module schema, merge duplicates, resolve units, "
    "and produce a JSON object that follows the module's data shape (the same keys as the schema's "
    "leaf fields, with values of the correct type). Use null for fields with no usable evidence. "
    "For array fields, include one entry per distinct item. Return ONLY the JSON object. "
    "Never output ellipsis or placeholders; always return complete valid JSON."
)

REVIEW_SYSTEM = (
    "You are a strict reviewer checking a structured extraction for ONE schema module. "
    "You are given: the module schema, the extracted JSON, the verbatim candidate evidence "
    "quotes collected from the paper, and optional deterministic validator warnings. "
    "Verify that each extracted value is supported by the candidate evidence; do NOT invent "
    "values that the evidence does not support. "
    "Return ONLY a JSON object: {\"verdict\": \"PASS\"|\"FAIL\", \"issues\": [...], "
    "\"fixed_json\": <corrected object or null>, \"evaluation\": \"...\"}. "
    "Set verdict PASS if the extraction is accurate, evidence-supported and schema-conformant; "
    "otherwise FAIL and provide a corrected object in fixed_json (keep corrected values within "
    "the evidence). Keep evaluation concise. "
    "Never output ellipsis or placeholders; always return complete valid JSON."
)


def extract_candidate(provider, module_name, module_schema_text, paper_content):
    """阶段1：候选抽取，返回 ({field: [snippets]}, raw)。"""
    set_perf_meta(stage="candidate", module=module_name)
    user = [
        {"type": "text", "text": f'Module: "{module_name}"\nFields to collect evidence for:\n{module_schema_text}'},
        {"type": "text", "text": "Paper content:"},
    ] + paper_content + [
        {"type": "text", "text": "Return only the JSON object {field_name: [verbatim_snippet, ...]}."},
    ]
    parsed, raw = _chat(provider, CANDIDATE_SYSTEM, user, json_mode=True)
    if parsed is None:
        raise ValueError(f"Candidate stage produced invalid JSON.\n--- RAW ---\n{raw}")
    return parsed, raw


def resolve_module(provider, module_name, module_schema_node, candidate, paper_content):
    """阶段2：结构化解析，返回 (resolved_dict, raw)。"""
    set_perf_meta(stage="resolve", module=module_name)
    schema_str = json.dumps(module_schema_node, ensure_ascii=False, indent=2)
    cand_str = json.dumps(candidate, ensure_ascii=False, indent=2)
    user = [
        {"type": "text", "text": f'Module: "{module_name}"'},
        {"type": "text", "text": f"Module schema (JSON):\n{schema_str}"},
        {"type": "text", "text": f"Candidate evidence (JSON):\n{cand_str}"},
        {"type": "text", "text": "Source paper content (for verification):"},
    ] + paper_content + [
        {"type": "text", "text": "Return only the structured JSON object for this module."},
    ]
    parsed, raw = _chat(provider, RESOLVE_SYSTEM, user, json_mode=True)
    if parsed is None:
        raise ValueError(f"Resolve stage produced invalid JSON.\n--- RAW ---\n{raw}")
    return parsed, raw


def review_module(provider, module_name, module_schema_node, resolved,
                  candidate=None, warnings=None):
    """阶段3：审核，返回 (review_dict, raw)；review_dict 含 verdict/issues/fixed_json/evaluation。

    candidate 为该模块 candidate 阶段的逐字证据片段（JSON），warnings 为确定性校验器
    给出的疑点列表 —— 二者用于让审核基于证据核对事实，而不仅是检查格式。
    """
    set_perf_meta(stage="review", module=module_name)
    schema_str = json.dumps(module_schema_node, ensure_ascii=False, indent=2)
    resolved_str = json.dumps(resolved, ensure_ascii=False, indent=2)
    user = [
        {"type": "text", "text": f'Module: "{module_name}"'},
        {"type": "text", "text": f"Module schema (JSON):\n{schema_str}"},
        {"type": "text", "text": f"Extracted data to review (JSON):\n{resolved_str}"},
    ]
    if candidate:
        user.append({
            "type": "text",
            "text": "Candidate evidence quotes (verbatim from the paper):\n"
                    + json.dumps(candidate, ensure_ascii=False, indent=2),
        })
    if warnings:
        user.append({
            "type": "text",
            "text": "Deterministic validator warnings (consider them while reviewing):\n"
                    + "\n".join(f"- {w}" for w in warnings),
        })
    user.append({"type": "text", "text": "Return only the review JSON object."})
    parsed, raw = _chat(provider, REVIEW_SYSTEM, user, json_mode=True)
    if parsed is None:
        raise ValueError(f"Review stage produced invalid JSON.\n--- RAW ---\n{raw}")
    return parsed, raw


def apply_review(resolved, review, module_schema_node=None):
    """根据 review 结果决定最终数据：PASS 用 resolved，FAIL 且有 fixed_json 则用 fixed_json。

    提供 module_schema_node 时，fixed_json 必须先通过轻量结构校验，否则忽略修正
    （防止审核输出的坏结构覆盖已经合格的 resolve 结果）。
    """
    if not isinstance(review, dict):
        return resolved
    fixed = review.get("fixed_json")
    if review.get("verdict", "").upper() == "FAIL" and isinstance(fixed, (dict, list)):
        if module_schema_node is not None:
            try:
                valid = conforms(fixed, module_schema_node)
            except Exception:
                valid = False
            if not valid:
                logger.warning("review 的 fixed_json 不符合 schema，已忽略该修正（保留 resolve 结果）")
                return resolved
        return fixed
    return resolved


_FENCE_RE = re.compile(r"```[ \t]*(?:json|JSON)?[ \t]*\n?(.*?)(?:```|\Z)", re.DOTALL)
_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")


def _strip_markdown_fence(text):
    """去掉 markdown 代码围栏；兼容"只有开围栏、缺闭围栏"的截断输出。"""
    if "```" not in text:
        return text.strip()
    m = _FENCE_RE.search(text)
    if m:
        return m.group(1).strip()
    return text.replace("```", " ").strip()


def _extract_balanced(text, open_ch, close_ch):
    """提取第一个括号配对的完整 JSON 片段（正确跳过字符串内括号与转义）。

    相比 find("{")/rfind("}") 的朴素切分，能避免把字符串里的花括号、
    或前后多余 JSON 片段混入，从而避免"看似有 JSON 却解析失败"。
    """
    start = text.find(open_ch)
    while start != -1:
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(text)):
            ch = text[i]
            if esc:
                esc = False
                continue
            if ch == "\\" and in_str:
                esc = True
                continue
            if ch == '"':
                in_str = not in_str
                continue
            if in_str:
                continue
            if ch == open_ch:
                depth += 1
            elif ch == close_ch:
                depth -= 1
                if depth == 0:
                    return text[start:i + 1]
        start = text.find(open_ch, start + 1)
    return None


def _json_candidates(raw):
    """按"从严格到宽松"生成候选 JSON 文本：原文 → 去围栏 → 括号配对片段 → 去尾逗号。"""
    s = str(raw or "").strip()
    variants = [s, _strip_markdown_fence(s)]
    for v in list(variants):
        for frag in (_extract_balanced(v, "{", "}"), _extract_balanced(v, "[", "]")):
            if frag:
                variants.append(frag)
    out = []
    for v in variants:
        for cand in (v, _TRAILING_COMMA_RE.sub(r"\1", v)):
            if cand and cand not in out:
                out.append(cand)
    return out


def _loads_json(raw, want_type):
    """尽可能把模型输出解析为目标类型 JSON；含常见包装纠正；失败抛 ValueError。

    包装纠正：
      - 期望数组但得到 {"items": [...]} 之类的对象 → 取其中的数组
      - 期望对象但得到只含一个对象的数组 → 取该对象
    """
    last_err = None
    fallback = None
    for cand in _json_candidates(raw):
        try:
            data = json.loads(cand)
        except Exception as e:
            last_err = e
            continue
        if isinstance(data, want_type):
            return data
        if want_type is list and isinstance(data, dict):
            for v in data.values():
                if isinstance(v, list):
                    return v
        if want_type is dict and isinstance(data, list) and len(data) == 1 \
                and isinstance(data[0], dict):
            return data[0]
        if fallback is None:
            fallback = data
    if fallback is not None:
        return fallback
    snippet = str(raw or "")[:200].replace("\n", " ")
    raise ValueError(f"not valid JSON ({last_err}); raw head: {snippet!r}")


def parse_json(raw):
    """提取 JSON 对象：兼容代码围栏（含未闭合）、前后杂文本、尾逗号、包装纠正。"""
    return _loads_json(raw, dict)


def parse_json_array(raw):
    """提取 JSON 数组：同上，兼容围栏与杂文本。"""
    return _loads_json(raw, list)


# ===================== 问答对数据集生成 =====================

QA_SYSTEM_PROMPT = (
    "You are an expert in carbon nanotube (CNT/SWNT) synthesis and catalysis. "
    "Your task: based on the STRUCTURED EXTRACTION RESULTS of a single paper, "
    "generate summary QA pairs that capture the cause-effect narrative of the paper — "
    "connecting the synthesis METHOD to the resulting OUTCOME.\n"
    "\nCore principle: each QA pair should be a SUMMARY that links what the researchers DID "
    "(catalyst design, synthesis strategy, growth conditions) to what they ACHIEVED "
    "(SWNT morphology, chirality, selectivity, density, performance).\n"
    "\nGenerate QA pairs following these patterns (adapt to what the paper reports):\n"
    "  1. METHOD → RESULT: Use the detailed synthesis strategy as the QUESTION, "
    "and the final result/performance as the ANSWER. "
    "e.g., Q: 'What SWNTs were produced using CoMoCAT catalytic CVD with CO as carbon source at 750°C?' "
    "→ A: 'Predominantly (6,5) semiconducting SWNTs with ~90% abundance, forming a random network morphology.'\n"
    "  2. CATALYST → OUTCOME: Summarize how the catalyst design (identity, active species, metal state, support) "
    "determined the SWNT properties. "
    "e.g., Q: 'How did the bimetallic Co-Mo catalyst design influence the SWNT chirality distribution?'\n"
    "  3. CATALYST → PROPERTY MAPPING (REQUIRED): Ask explicitly WHICH catalyst (identity + active species + "
    "support) corresponds to WHICH SWNT property, i.e. 'what catalyst gives what chirality / diameter / density'. "
    "Write one dedicated QA pair for EACH property the paper reports:\n"
    "     3a. CATALYST → CHIRALITY: which catalyst/hand gives which (n,m) or (semi)conducting species and abundance. "
    "e.g., Q: 'Which catalyst selectively produces (6,5) semiconducting SWNTs, and at what abundance?' "
    "→ A: 'CoMoCAT (Co-Mo on SiO2) yields ~90% (6,5) semiconducting SWNTs.'\n"
    "     3b. CATALYST → DIAMETER: which catalyst/hand gives which SWNT diameter (mean value and range/distribution). "
    "e.g., Q: 'What SWNT diameter (mean and range) does the Fe/MgO catalyst produce?' "
    "→ A: 'Mean ~1.1 nm, range 0.8-1.4 nm.'\n"
    "     3c. CATALYST → DENSITY: which catalyst/hand gives which SWNT density (tubes/µm, areal density or coverage). "
    "e.g., Q: 'What SWNT density (tubes/µm) is obtained with the Co/Mo catalyst on quartz?' "
    "→ A: '~30 tubes/µm at 900°C.'\n"
    "     3d. COMPARISON: if several catalysts (or support/condition variants) are compared, add a QA that contrasts "
    "them side by side on chirality / diameter / density.\n"
    "  4. MECHANISM → UNDERSTANDING: Based on the reaction/growth mechanism discussed in the paper, "
    "formulate QA pairs that explain WHY certain conditions lead to certain results. "
    "e.g., Q: 'What is the growth mechanism by which Ru/SiO2 catalysts produce metallic SWNTs?'\n"
    "  5. CONDITIONS → EFFECT: Summarize how key growth parameters (temperature, gas composition, pressure) "
    "affected the synthesis outcome.\n"
    "  6. OVERALL SUMMARY: One or two QA pairs that summarize the entire paper's approach and main achievement.\n"
    "\nRules:\n"
    "  1. The structured extraction data is your PRIMARY source. Use the paper text only to fill gaps "
    "or provide mechanism details not captured in the structured data.\n"
    "  2. Questions should be self-contained and specific to this paper's approach.\n"
    "  3. Answers must cite quantitative values (temperature, chirality, abundance, diameter, density) when available.\n"
    "  4. Each answer should include a short 'evidence' quote from the paper; use empty string if none.\n"
    "  5. The catalyst→property mapping pairs of pattern 3 are MANDATORY whenever the paper reports the "
    "corresponding property (chirality / diameter / density) — do not omit them; skip a property only if the "
    "paper genuinely does not report it. Add the remaining patterns on top of these.\n"
    "  6. Typically 6-14 QA pairs in total (including the mandatory mapping pairs). Quality and insight over quantity.\n"
    "  7. Do NOT ask trivial single-value questions. Each QA should encapsulate a meaningful aspect "
    "of the paper's methodology and findings. The mapping questions of pattern 3 are the exception: "
    "they must stay concrete (name the catalyst and the property value).\n"
    "  8. Every QA pair MUST be grounded in the paper content. Do NOT hallucinate.\n"
    "  9. Never output ellipsis or placeholders (e.g., \"……\"); output the COMPLETE JSON array "
    "with every QA pair fully written out.\n"
    "\nReturn ONLY a JSON array. Each element MUST have keys: "
    '"id", "category", "question", "answer", "evidence". '
    "id is a sequential string like 'qa_01'. category is one of: "
    "method_to_result, catalyst_design, catalyst_to_chirality, catalyst_to_diameter, catalyst_to_density, "
    "growth_mechanism, conditions_effect, overall_summary "
    "(use catalyst_to_chirality / catalyst_to_diameter / catalyst_to_density for the pattern-3 mapping pairs). "
    "Do not include any text outside the JSON array."
)


# ---- 催化剂 → 性质（手性/直径/密度）映射 QA 的确定性兜底 ----
# LLM 偶有遗漏；当结构化抽取结果中确实存在对应字段时，直接由结构化数据生成
# “什么样的催化剂 → 什么样的手性 / 直径 / 密度”QA，保证覆盖必然存在且不虚构。
_PROPERTY_QA_SPECS = (
    {
        "category": "catalyst_to_chirality",
        "module": "swnt_property",
        "fields": ("swnt_chirality",),
        "keywords": ("chiral",),
        "label": "SWNT chirality (n,m) / metallicity",
        "question": (
            "Which catalyst system (identity, active species, support) and synthesis conditions "
            "produce the SWNT chirality reported in this paper, and what (n,m) species were obtained?"
        ),
    },
    {
        "category": "catalyst_to_diameter",
        "module": "swnt_property",
        "fields": ("swnt_diameter_nm", "swnt_diameter_range_nm"),
        "keywords": ("diameter",),
        "label": "SWNT diameter (mean / range)",
        "question": (
            "Which catalyst system (identity, active species, support) and synthesis conditions "
            "produce the reported SWNT diameter (mean value and range / distribution)?"
        ),
    },
    {
        "category": "catalyst_to_density",
        "module": "swnt_property",
        "fields": ("swnt_density_tubes_per_um",),
        "keywords": ("density", "tubes/"),
        "label": "SWNT density (tubes per µm)",
        "question": (
            "Which catalyst system (identity, active species, support) and synthesis conditions "
            "produce the reported SWNT density (tubes per µm)?"
        ),
    },
)


def _fmt_field_value(value):
    """把结构化字段值格式化为短文本（列表用逗号连接），空值返回空串。"""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return ", ".join(str(x).strip() for x in value if str(x).strip())
    text = str(value).strip()
    return "" if text in ("", "None", "null", "[]") else text


def _get_structured_field(extracted_data, module, field):
    """读取结构化字段：优先从模块内取，兜底从顶层取。"""
    mod = extracted_data.get(module)
    if isinstance(mod, dict):
        v = _fmt_field_value(mod.get(field))
        if v:
            return v
    return _fmt_field_value(extracted_data.get(field))


def _catalyst_descriptor(extracted_data):
    """由结构化数据拼出“催化剂 + 支撑体 + 关键条件”的描述文本。"""
    cat = extracted_data.get("catalyst_property") or {}
    sup = extracted_data.get("support_material") or {}
    syn = extracted_data.get("synthesis_process") or {}
    parts = []
    if not isinstance(cat, dict):
        cat = {}
    if not isinstance(sup, dict):
        sup = {}
    if not isinstance(syn, dict):
        syn = {}
    for label, value in (
        ("catalyst", _fmt_field_value(cat.get("catalyst_identification"))),
        ("active species", _fmt_field_value(cat.get("active_species"))),
        ("support", _fmt_field_value(sup.get("name")) or _fmt_field_value(sup.get("substrate_bulk_support"))),
        ("temperature (°C)", _fmt_field_value(syn.get("reaction_temperature_celsius"))),
        ("carbon source / gas", _fmt_field_value(syn.get("inlet_gas_component"))),
        ("synthesis strategy", _fmt_field_value(syn.get("synthesis_strategy"))),
    ):
        if value:
            parts.append(f"{label}: {value}")
    return "; ".join(parts)


def _has_property_qa(items, category, keywords):
    """判断已有 QA 是否覆盖了该性质映射（按 category 或“性质词 + catalyst”联合命中）。"""
    for it in items:
        if not isinstance(it, dict):
            continue
        if str(it.get("category", "")).strip().lower() == category:
            return True
        blob = f"{it.get('question', '')} {it.get('answer', '')}".lower()
        if "catalyst" in blob and any(k in blob for k in keywords):
            return True
    return False


def _mapping_qa_from_spec(spec, extracted_data, qa_id):
    """按 spec 由结构化数据构造一条“催化剂 → 性质”QA；缺字段时返回 None。"""
    pairs = []
    for field in spec["fields"]:
        value = _get_structured_field(extracted_data, spec["module"], field)
        if value:
            pairs.append(f"{field}={value}")
    if not pairs:
        return None
    descriptor = _catalyst_descriptor(extracted_data) or \
        "not specified in the structured extraction (see paper text)"
    return {
        "id": qa_id,
        "category": spec["category"],
        "question": spec["question"],
        "answer": (
            f"Catalyst / conditions — {descriptor}. "
            f"Reported {spec['label']}: {'; '.join(pairs)}."
        ),
        "evidence": f"structured extraction: {'; '.join(pairs)}",
    }


def _augment_property_mapping_qa(items, extracted_data, num_pairs=None):
    """补齐缺失的“催化剂 → 手性/直径/密度”映射 QA（仅在结构化数据含对应字段时）。"""
    if not extracted_data or not isinstance(extracted_data, dict):
        return items
    out = list(items)
    for spec in _PROPERTY_QA_SPECS:
        if num_pairs and len(out) >= num_pairs:
            break
        if _has_property_qa(out, spec["category"], spec["keywords"]):
            continue
        qa = _mapping_qa_from_spec(spec, extracted_data, f"qa_{len(out) + 1:02d}")
        if qa:
            out.append(qa)
    return out


_WS_RE = re.compile(r"\s+")
_QUOTE_CHARS_RE = re.compile(r"[\"'“”‘’]")


def _normalize_for_match(text):
    """归一化文本用于 grounding 比对：小写、去引号/省略号、压缩空白。"""
    t = str(text or "").lower()
    t = t.replace("…", "").replace("...", "")
    t = _QUOTE_CHARS_RE.sub(" ", t)
    return _WS_RE.sub(" ", t).strip()


def _ground_qa_items(items, paper_text):
    """用原文文本校验每条 QA 的 evidence 是否真实存在（grounding）。

    结果字段 grounded: True（证据可定位）/ False（证据未在原文找到）/ None（无证据或无原文）。
    仅做提示标记，不删除 QA，避免误伤（证据可能带省略或跨页拼接）。
    """
    norm = _normalize_for_match(paper_text)
    if not norm:
        return items
    for item in items:
        evidence = _normalize_for_match(item.get("evidence"))
        if not evidence:
            item["grounded"] = None
            continue
        item["grounded"] = (evidence in norm) or (evidence[:120] in norm)
    return items


def generate_qa_dataset(provider, paper_content, num_pairs=None, extracted_data=None,
                        paper_text=None):
    """对一篇文献生成碳纳米管合成相关的总结性问答对数据集。

    以三阶段流水线抽取的结构化数据为核心基础，生成方法→结果的因果总结 QA 对。
    复用 _chat 底层调用（与三阶段流水线使用同一套 config.yaml provider 配置）。

    催化剂 → 性质映射：提示词强制要求生成“什么样的催化剂对应什么样的手性 / 直径 / 密度”
    QA（category: catalyst_to_chirality / catalyst_to_diameter / catalyst_to_density）；
    若 LLM 遗漏而结构化数据中存在对应字段，则由 _augment_property_mapping_qa() 确定性补齐。

    extracted_data: 三阶段流水线已抽取的结构化数据（dict），作为生成 QA 的核心基础。
    paper_text: 论文纯文本（可选）。提供时对每条 QA 的 evidence 做 grounding 校验，
                结果写入 grounded 字段（True/False/None）。
    返回 (qa_list, raw_text)。qa_list 为字典列表，每项含
    id/category/question/answer/evidence/grounded。
    """
    set_perf_meta(stage="qa")
    user = []

    # 结构化抽取结果作为核心基础优先提供
    if extracted_data and isinstance(extracted_data, dict) and extracted_data:
        extracted_str = json.dumps(extracted_data, ensure_ascii=False, indent=2)
        user.append({
            "type": "text",
            "text": (
                "--- STRUCTURED EXTRACTION RESULTS (PRIMARY SOURCE for QA generation) ---\n"
                "These are the key findings extracted from the paper via the schema:\n"
                f"{extracted_str}\n\n"
                "Generate summary QA pairs BASED ON these structured results. "
                "Each QA should connect the synthesis method/catalyst/conditions to the SWNT outcomes.\n"
                "REQUIRED: include dedicated catalyst→property mapping QA pairs answering "
                "\"which catalyst gives which chirality / diameter / density\", grounded in the fields "
                "swnt_chirality, swnt_diameter_nm, swnt_diameter_range_nm and swnt_density_tubes_per_um "
                "(together with catalyst_property / support_material / synthesis_process), "
                "whenever the corresponding field is present above.\n"
                "Pair each 手性/直径/密度 value with its catalyst system explicitly: e.g. "
                "\"Q: Co-Mo catalyst → what chirality? A: (6,5) semiconducting, ~90% abundance\"."
            ),
        })

    # PDF 全文作为补充上下文（用于机理等结构化数据未覆盖的内容）
    user.append({"type": "text", "text": "--- Paper full text (supplementary context) ---"})
    user.extend(paper_content)

    suffix = "Return only the JSON array of summary QA pairs."
    if num_pairs:
        suffix = f"Generate up to {num_pairs} summary QA pairs. Return only the JSON array."
    user.append({"type": "text", "text": suffix})

    parsed, raw = _chat(provider, QA_SYSTEM_PROMPT, user, parse_fn=parse_json_array,
                        json_mode=True)
    if parsed is None:
        raise ValueError(f"QA generation produced invalid JSON.\n--- RAW ---\n{raw}")
    if not isinstance(parsed, list):
        raise ValueError(f"QA generation expected a JSON array, got {type(parsed).__name__}")
    # 规范化：确保每条记录含必需字段
    norm = []
    for i, item in enumerate(parsed, 1):
        if not isinstance(item, dict):
            continue
        norm.append({
            "id": item.get("id") or f"qa_{i:02d}",
            "category": item.get("category") or "overall_summary",
            "question": item.get("question") or "",
            "answer": item.get("answer") or "",
            "evidence": item.get("evidence") or "",
        })
    # 兜底：补齐 LLM 可能遗漏的“催化剂 → 手性/直径/密度”映射 QA（纯结构化数据派生）
    norm = _augment_property_mapping_qa(norm, extracted_data, num_pairs)
    # grounding 校验：证据是否能在原文中定位（不删除，仅标记）
    if paper_text:
        norm = _ground_qa_items(norm, paper_text)
    return norm, raw
