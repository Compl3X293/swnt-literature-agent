"""RAG 检索模块（RAG Retriever Agent）。

把前序 Agent 产出的结构化抽取结果（<title>_extract.json）与 QA 数据集
（<title>_qa.json）构建为可检索的知识库，支持 BM25 关键词检索，
并为实验假设 Agent（hypothesis_agent.py）提供证据检索增强（RAG）。

知识单元粒度：
  - 结构化抽取结果：每个顶层模块（catalyst_property / synthesis_process /
    swnt_property / ...）一个检索单元
  - QA 数据集：每条问答对一个检索单元（含 category 与 evidence 原文）

检索算法：BM25（k1=1.5, b=0.75），纯 Python 实现，无额外依赖。

主要入口：
  - build_rag_index(extracts, qa_sets)          从已加载的文献数据构建索引
  - build_rag_index_from_dir(dir, recursive)     扫描目录构建索引
  - RagIndex.search(query, top_k)                BM25 检索
  - RagIndex.save(path) / RagIndex.load(path)    索引持久化/加载
  - build_rag_context(results, header)           检索结果 → LLM content 块
"""
import glob
import json
import math
import os
import re
from collections import Counter


def _tokenize(text):
    """简易分词：小写化后提取字母数字串（覆盖英文术语、化学式、数字）。"""
    return re.findall(r"[a-z0-9]+", str(text).lower())


def _units_from_extracts(extracts):
    """把结构化抽取结果按顶层模块拆分为检索单元。"""
    units = []
    for item in extracts or []:
        if not isinstance(item, dict):
            continue
        source = item.get("source", "unknown")
        data = item.get("data") or {}
        if not isinstance(data, dict):
            continue
        for module, value in data.items():
            text = f"[{source}] module={module}\n" + json.dumps(value, ensure_ascii=False)
            units.append({"source": source, "type": "structured",
                          "module": str(module), "text": text})
    return units


def _units_from_qa_sets(qa_sets):
    """把 QA 问答对拆分为检索单元（每条一个）。"""
    units = []
    for item in qa_sets or []:
        if not isinstance(item, dict):
            continue
        source = item.get("source", "unknown")
        for qa in item.get("pairs") or []:
            if not isinstance(qa, dict):
                continue
            q = str(qa.get("question", "")).strip()
            a = str(qa.get("answer", "")).strip()
            ev = str(qa.get("evidence", "")).strip()
            cat = str(qa.get("category", "")).strip()
            text = f"[{source}] category={cat}\nQ: {q}\nA: {a}"
            if ev:
                text += f"\nEvidence: {ev}"
            units.append({"source": source, "type": "qa", "module": cat, "text": text})
    return units


class RagIndex:
    """BM25 检索索引。

    units: [{"source", "type", "module", "text"}, ...]
    """

    K1 = 1.5
    B = 0.75

    def __init__(self, units):
        self.units = [u for u in (units or [])
                      if isinstance(u, dict) and str(u.get("text", "")).strip()]
        self._build()

    def _build(self):
        """构建词频表与逆文档频率（IDF）。"""
        self._doc_tf = []
        self._doc_len = []
        df = Counter()
        for u in self.units:
            tokens = _tokenize(u["text"])
            tf = Counter(tokens)
            self._doc_tf.append(tf)
            self._doc_len.append(len(tokens))
            df.update(tf.keys())
        self._N = len(self.units)
        self._avg_len = (sum(self._doc_len) / self._N) if self._N else 1.0
        self._idf = {
            t: math.log((self._N - d + 0.5) / (d + 0.5) + 1.0)
            for t, d in df.items()
        }

    @property
    def size(self):
        """索引中的检索单元总数。"""
        return self._N

    def search(self, query, top_k=8):
        """BM25 检索，返回按相关度降序的单元列表（附加 rank/score 字段）。"""
        if not self._N or not str(query).strip():
            return []
        qtokens = set(_tokenize(query))
        scores = []
        for i, tf in enumerate(self._doc_tf):
            s = 0.0
            for qt in qtokens:
                f = tf.get(qt)
                if not f:
                    continue
                idf = self._idf.get(qt, 0.0)
                denom = f + self.K1 * (1 - self.B + self.B * self._doc_len[i] / self._avg_len)
                s += idf * f * (self.K1 + 1) / denom
            if s > 0:
                scores.append((s, i))
        scores.sort(key=lambda x: (-x[0], x[1]))
        results = []
        for s, i in scores[:max(1, top_k)]:
            u = dict(self.units[i])
            u["score"] = round(s, 4)
            u["rank"] = len(results) + 1
            results.append(u)
        return results

    def save(self, path):
        """把索引单元持久化为 JSON 文件（统计量加载时重建）。"""
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "units": self.units}, f, ensure_ascii=False, indent=2)

    @classmethod
    def load(cls, path):
        """从 JSON 文件加载索引（文件不存在/格式错误时抛异常）。"""
        if not os.path.isfile(path):
            raise FileNotFoundError(f"RAG index file not found: {path}")
        with open(path, "r", encoding="utf-8") as f:
            payload = json.load(f)
        units = payload.get("units") if isinstance(payload, dict) else payload
        return cls(units or [])


def build_rag_index(extracts=None, qa_sets=None):
    """从已加载的文献数据（结构化抽取 + QA 数据集）构建 RAG 索引。

    extracts: [{"source", "data"}, ...]（load_literature_files 的返回格式）
    qa_sets:   [{"source", "pairs"}, ...]
    """
    units = _units_from_extracts(extracts) + _units_from_qa_sets(qa_sets)
    return RagIndex(units)


def build_rag_index_from_dir(literature_dir, recursive=False):
    """扫描目录收集 *_extract.json 与 *_qa.json 并构建 RAG 索引。

    与 hypothesis_agent.collect_literature 的扫描规则一致；
    单个文件加载失败自动跳过。
    """
    if not os.path.isdir(literature_dir):
        raise FileNotFoundError(f"Not a folder: {literature_dir}")
    pat_ext = "**/*_extract.json" if recursive else "*_extract.json"
    pat_qa = "**/*_qa.json" if recursive else "*_qa.json"

    extracts = []
    for p in sorted(glob.glob(os.path.join(literature_dir, pat_ext), recursive=recursive)):
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and data:
                extracts.append({"source": os.path.basename(p), "data": data})
        except Exception:
            continue

    qa_sets = []
    for p in sorted(glob.glob(os.path.join(literature_dir, pat_qa), recursive=recursive)):
        try:
            with open(p, "r", encoding="utf-8") as f:
                pairs = json.load(f)
            if isinstance(pairs, list) and pairs:
                qa_sets.append({"source": os.path.basename(p), "pairs": pairs})
        except Exception:
            continue

    return build_rag_index(extracts, qa_sets)


def format_rag_results(results):
    """把检索结果格式化为可拼入提示词的文本。"""
    lines = []
    for r in results:
        lines.append(
            f"[rank {r.get('rank')}] score={r.get('score')} "
            f"source={r.get('source')} type={r.get('type')}\n{r.get('text', '')}"
        )
    return "\n\n".join(lines)


def build_rag_context(results, header=None):
    """把检索结果转为 OpenAI 多模态 content 块列表（供 LLM 提示词拼接）。"""
    if not results:
        return []
    head = header or "--- RAG RETRIEVED EVIDENCE ---"
    return [{"type": "text", "text": head + "\n" + format_rag_results(results)}]
