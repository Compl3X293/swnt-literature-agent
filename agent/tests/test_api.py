"""FastAPI 端点冒烟测试（TestClient，不访问外部 LLM）。

通过 SWNT_CONFIG 环境变量让 app 使用临时配置（指向仓库内真实 schema），
避免依赖本机 agent/config.yaml。运行（在 agent/ 目录下）：
    python -m unittest discover -s tests -v
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

AGENT_DIR = Path(__file__).resolve().parents[1]
REPO_SCHEMA = (AGENT_DIR.parent / "SWNT_schema.json").resolve()
_TMP_CFG_DIR = tempfile.mkdtemp(prefix="swnt_cfg_")
_CFG_PATH = Path(_TMP_CFG_DIR) / "config.yaml"
_CFG_PATH.write_text(
    "\n".join([
        f'schema_path: "{REPO_SCHEMA.as_posix()}"',
        "default_provider: mock",
        "upload_max_mb: 1",
        "llm_providers:",
        "  - name: mock",
        "    base_url: http://127.0.0.1:9/v1",
        "    api_key_env: SWNT_TEST_KEY",
        "    model: mock",
        "    modal: text",
        "    temperature: 0.0",
        "    max_tokens: 100",
        "    timeout: 5",
        "    max_retries: 1",
    ]),
    encoding="utf-8",
)
os.environ["SWNT_CONFIG"] = str(_CFG_PATH)

if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

import app as app_module  # noqa: E402  必须在设置 SWNT_CONFIG 之后导入
from fastapi.testclient import TestClient  # noqa: E402


class TestApiSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app_module.app)

    def test_index_page(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("text/html", resp.headers.get("content-type", ""))

    def test_configs(self):
        resp = self.client.get("/api/configs")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual([p["name"] for p in data["providers"]], ["mock"])
        self.assertEqual(data["default_provider"], "mock")

    def test_schema(self):
        resp = self.client.get("/api/schema")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("swnt_property", resp.json())

    def test_extract_missing_pdf(self):
        resp = self.client.post("/api/extract", json={"pdf_path": "/nonexistent/x.pdf"})
        self.assertEqual(resp.status_code, 400)

    def test_batch_missing_folder(self):
        resp = self.client.post("/api/extract_batch", json={"folder_path": "/nonexistent"})
        self.assertEqual(resp.status_code, 400)

    def test_upload_size_limit(self):
        # upload_max_mb=1 -> 2MB 上传应被拒绝（413），且不会触发 LLM 调用
        payload = b"0" * (2 * 1024 * 1024)
        resp = self.client.post(
            "/api/extract_upload",
            files={"file": ("big.pdf", payload, "application/pdf")},
        )
        self.assertEqual(resp.status_code, 413)


if __name__ == "__main__":
    unittest.main()
