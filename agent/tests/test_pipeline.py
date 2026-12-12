"""三阶段流水线端到端回归（mock LLM，不访问网络）。

运行（在 agent/ 目录下）：python -m unittest discover -s tests -v
"""
import json
import os
import tempfile
import unittest

import pipeline


SCHEMA = {
    "swnt_property": {
        "type": "object",
        "properties": {
            "swnt_morphology": {"type": "string"},
            "swnt_chirality": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "chirality_label": {"type": "string"},
                        "nanotube_type": {"type": "string"},
                        "percentage": {"type": "number"},
                    },
                },
            },
        },
    }
}

PROVIDER = {"name": "mock", "base_url": "http://localhost", "model": "mock",
            "modal": "text", "temperature": 0.0, "max_tokens": 1000}


class TestPipelineMocked(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="swnt_test_")
        self.pdf = os.path.join(self.tmp, "paper.pdf")
        with open(self.pdf, "wb") as f:
            f.write(b"%PDF-1.4 fake")

        self._orig = {
            "ocr_is_enabled": pipeline.ocr_is_enabled,
            "extract_text": pipeline.extract_text,
            "_build_paper_content": pipeline._build_paper_content,
            "extract_candidate": pipeline.extract_candidate,
            "resolve_module": pipeline.resolve_module,
            "review_module": pipeline.review_module,
            "generate_qa_dataset": pipeline.generate_qa_dataset,
        }
        pipeline.ocr_is_enabled = lambda cfg: False
        pipeline.extract_text = lambda path, max_pages=None: [
            {"page": 1, "text": "Co catalyst at 800 C yields (6,5) SWNT powder."}
        ]
        pipeline._build_paper_content = lambda pages_text=None, page_images=None: [
            {"type": "text", "text": "paper content"}
        ]
        pipeline.extract_candidate = lambda provider, name, schema_text, content: (
            {"swnt_morphology": ["SWNT powder"]}, "candidate-raw")
        pipeline.resolve_module = lambda provider, name, node, candidate, content: (
            {
                "swnt_morphology": "SWNT powder",
                "swnt_chirality": [
                    {"chirality_label": "(6,5)", "chirality_index_n": 6,
                     "chirality_index_m": 5, "nanotube_type": "metallic",
                     "percentage": 60}
                ],
            },
            "resolve-raw")
        pipeline.review_module = lambda provider, name, node, resolved, candidate=None, warnings=None: (
            {"verdict": "PASS"}, "review-raw")
        pipeline.generate_qa_dataset = lambda provider, content, extracted_data=None, paper_text=None: (
            [{"id": "qa_01", "category": "overall_summary",
              "question": "q", "answer": "a", "evidence": "Co catalyst at 800 C"}],
            "qa-raw")

    def tearDown(self):
        for key, value in self._orig.items():
            setattr(pipeline, key, value)
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, gen_qa=True):
        events = list(pipeline.run_pipeline(
            PROVIDER, self.pdf, SCHEMA, self.tmp,
            generate_qa=gen_qa, max_module_workers=1, schedule="module"))
        done = [e for e in events if e.get("event") == "done"]
        self.assertEqual(len(done), 1)
        return events, done[0]

    def test_end_to_end_outputs_and_manifest(self):
        events, done = self._run(gen_qa=True)
        folder = done["folder"]
        title = done["title"]
        self.assertTrue(os.path.isfile(os.path.join(folder, f"{title}_extract.json")))
        self.assertTrue(os.path.isfile(os.path.join(folder, f"{title}_qa.json")))
        self.assertTrue(os.path.isfile(os.path.join(folder, "_manifest.json")))
        # 领域校验：resolve 中的 metallic 手性被修正 + validate 事件上报
        with open(os.path.join(folder, f"{title}_extract.json"), encoding="utf-8") as f:
            finals = json.load(f)
        self.assertEqual(
            finals["swnt_property"]["swnt_chirality"][0]["nanotube_type"],
            "semiconducting")
        self.assertTrue(any(e.get("event") == "validate" for e in events))
        self.assertEqual(done["morphology_category"], "SWNT powder")

        # 断点续传：指纹一致 -> done；模型变化 -> stale
        fingerprint = pipeline.build_fingerprint(SCHEMA, PROVIDER, None, True)
        status, reason = pipeline.paper_status(self.tmp, title, fingerprint, require_qa=True)
        self.assertEqual((status, reason), (True, "ok"))
        other = dict(PROVIDER, name="other-model")
        fingerprint2 = pipeline.build_fingerprint(SCHEMA, other, None, True)
        status, reason = pipeline.paper_status(self.tmp, title, fingerprint2, require_qa=True)
        self.assertEqual((status, reason), (False, "stale"))

    def test_review_fixed_json_rejected_when_invalid(self):
        # review 返回坏结构（字符串），apply_review 应保留 resolve 结果
        from llm_client import apply_review
        resolved = {"swnt_morphology": "SWNT powder"}
        review = {"verdict": "FAIL", "fixed_json": "not-an-object"}
        node = SCHEMA["swnt_property"]
        self.assertEqual(apply_review(resolved, review, node), resolved)
        review_ok = {"verdict": "FAIL", "fixed_json": {"swnt_morphology": "random network"}}
        self.assertEqual(apply_review(resolved, review_ok, node)["swnt_morphology"],
                         "random network")

    def test_unique_title_collision(self):
        # 同名 PDF 不同目录 -> 输出文件夹不互相覆盖
        sub1 = os.path.join(self.tmp, "a")
        sub2 = os.path.join(self.tmp, "b")
        os.makedirs(sub1)
        os.makedirs(sub2)
        p1 = os.path.join(sub1, "paper.pdf")
        p2 = os.path.join(sub2, "paper.pdf")
        for p in (p1, p2):
            with open(p, "wb") as f:
                f.write(b"%PDF-1.4 fake")
        titles = pipeline.assign_unique_titles([p1, p2])
        self.assertNotEqual(titles[p1], titles[p2])


if __name__ == "__main__":
    unittest.main()
