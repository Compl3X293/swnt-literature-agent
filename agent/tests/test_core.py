"""回归测试：运行方式（在 agent/ 目录下）：

    python -m unittest discover -s tests -v

覆盖：JSON 解析/截断修复、重试分类、领域校验、schema 轻量校验、
标题唯一化、上下文预算、manifest 断点续传判定。
"""
import unittest


class TestJsonParsing(unittest.TestCase):
    def test_parse_json_fenced(self):
        from llm_client import parse_json
        raw = '```json\n{"a": 1, "b": [1, 2]}\n```'
        self.assertEqual(parse_json(raw), {"a": 1, "b": [1, 2]})

    def test_parse_json_trailing_text_and_comma(self):
        from llm_client import parse_json
        raw = 'Here you go: {"a": 1, "b": 2,} hope it helps'
        self.assertEqual(parse_json(raw), {"a": 1, "b": 2})

    def test_parse_json_single_object_array(self):
        from llm_client import parse_json
        raw = '[{"a": 1}]'
        self.assertEqual(parse_json(raw), {"a": 1})

    def test_parse_json_array_wrapped_object(self):
        from llm_client import parse_json_array
        raw = '{"items": [{"q": "x"}]}'
        self.assertEqual(parse_json_array(raw), [{"q": "x"}])

    def test_repair_truncated_json(self):
        from llm_client import _repair_truncated_json
        raw = '{"a": 1, "b": [1, 2, "c'
        repaired = _repair_truncated_json(raw)
        self.assertIsNotNone(repaired)
        import json
        data = json.loads(repaired)
        self.assertEqual(data["a"], 1)
        self.assertEqual(data["b"], [1, 2])

    def test_repair_returns_none_for_garbage(self):
        from llm_client import _repair_truncated_json
        self.assertIsNone(_repair_truncated_json("......"))


class TestRetryClassification(unittest.TestCase):
    def test_retryable(self):
        from llm_client import _is_retryable_error

        class FakeTimeout(Exception):
            pass

        class FakeRateLimit(Exception):
            pass

        class FakeAuth(Exception):
            pass

        class FakeServer(Exception):
            status_code = 503

        class FakeBadRequest(Exception):
            status_code = 400

        self.assertTrue(_is_retryable_error(FakeTimeout()))
        self.assertTrue(_is_retryable_error(FakeRateLimit()))
        self.assertTrue(_is_retryable_error(FakeServer()))
        self.assertFalse(_is_retryable_error(FakeAuth()))
        self.assertFalse(_is_retryable_error(FakeBadRequest()))


class TestValidators(unittest.TestCase):
    def test_chirality_type_fixed(self):
        from validators import validate_module
        data = {
            "swnt_chirality": [
                {"chirality_label": "(6,5)", "chirality_index_n": 6,
                 "chirality_index_m": 5, "nanotube_type": "metallic",
                 "percentage": 60},
                {"chirality_label": "(9,8)", "chirality_index_n": 9,
                 "chirality_index_m": 8},
            ]
        }
        warnings = validate_module("swnt_property", data)
        # (6-5)%3 != 0 -> semiconducting；(9-8)%3 != 0 -> semiconducting
        self.assertEqual(data["swnt_chirality"][0]["nanotube_type"], "semiconducting")
        self.assertEqual(data["swnt_chirality"][1]["nanotube_type"], "semiconducting")
        self.assertTrue(any("(6,5)" in w for w in warnings))

    def test_metallic_rule(self):
        from validators import validate_module
        data = {"swnt_chirality": [
            {"chirality_label": "(7,4)", "chirality_index_n": 7,
             "chirality_index_m": 4, "nanotube_type": "metallic"}
        ]}
        validate_module("swnt_property", data)
        self.assertEqual(data["swnt_chirality"][0]["nanotube_type"], "metallic")

    def test_percentage_warning_and_range_sort(self):
        from validators import validate_module
        data = {
            "swnt_chirality": [{"chirality_label": "x", "percentage": 120}],
            "swnt_diameter_range_nm": [1.5, 0.9],
        }
        warnings = validate_module("swnt_property", data)
        self.assertEqual(data["swnt_diameter_range_nm"], [0.9, 1.5])
        self.assertTrue(any("percentage" in w for w in warnings))
        self.assertTrue(any("diameter_range" in w for w in warnings))


class TestSchemaConforms(unittest.TestCase):
    def test_conforms(self):
        from schema_loader import conforms
        node = {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "count": {"type": "number"},
                "items": {"type": "array", "items": {"type": "string"}},
            },
        }
        self.assertTrue(conforms({"name": "a", "count": 1, "items": ["x"]}, node))
        self.assertTrue(conforms({"name": None}, node))
        self.assertFalse(conforms({"name": 1}, node))
        self.assertFalse(conforms({"items": [1]}, node))
        self.assertFalse(conforms("not-an-object", node))


class TestTitlesAndContext(unittest.TestCase):
    def test_safe_title_illegal_chars(self):
        from pipeline import _safe_title
        self.assertEqual(_safe_title("a<b>c:d.pdf"), "a_b_c_d")

    def test_unique_titles_for_same_basename(self):
        from pipeline import assign_unique_titles
        pdfs = ["/x/dir1/paper.pdf", "/x/dir2/paper.pdf", "/x/dir3/other.pdf"]
        titles = assign_unique_titles(pdfs)
        self.assertEqual(len(set(titles.values())), 3)
        self.assertEqual(titles["/x/dir3/other.pdf"], "other")

    def test_context_budget(self):
        from hypothesis_agent import build_literature_context
        extracts = [{"source": f"p{i}.json", "data": {"blob": "x" * 500}}
                    for i in range(10)]
        content = build_literature_context(extracts, [], max_papers=10, max_chars=1200)
        text = "\n".join(block["text"] for block in content)
        self.assertIn("omitted", text)

    def test_morphology_powder_negative_context(self):
        from pipeline import _morphology_category
        self.assertEqual(_morphology_category(
            {"swnt_property": {"swnt_morphology": "catalyst powder"}}), "unknown")
        self.assertEqual(_morphology_category(
            {"swnt_property": {"swnt_morphology": "SWNT powder"}}), "SWNT powder")

    def test_ground_qa_items(self):
        from llm_client import _ground_qa_items
        items = [
            {"evidence": "Co catalyst at 800 °C"},
            {"evidence": "a sentence that is absent"},
            {"evidence": ""},
        ]
        _ground_qa_items(items, "The Co catalyst at 800 °C produced SWNTs.")
        self.assertTrue(items[0]["grounded"])
        self.assertFalse(items[1]["grounded"])
        self.assertIsNone(items[2]["grounded"])


class TestRuntimeConfig(unittest.TestCase):
    def test_defaults(self):
        from runtime_config import (
            batch_paper_workers, module_workers, pipeline_schedule, stage_providers_map,
        )
        cfg = {"llm_providers": [{"name": "a"}], "default_provider": "a"}
        self.assertEqual(module_workers(cfg), 1)
        self.assertEqual(batch_paper_workers(cfg), 1)
        self.assertEqual(pipeline_schedule(cfg), "batch")
        self.assertIsNone(stage_providers_map(cfg))

    def test_stage_mapping(self):
        from runtime_config import stage_providers_map
        cfg = {"llm_providers": [{"name": "fast"}, {"name": "slow"}],
               "stage_providers": {"candidate": "fast", "resolve": "missing"}}
        mapping = stage_providers_map(cfg)
        self.assertIn("candidate", mapping)
        self.assertNotIn("resolve", mapping)


if __name__ == "__main__":
    unittest.main()
