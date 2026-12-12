"""运行时配置加载与派生解析（Web / 桌面 / 脚本共用）。

统一 config.yaml 的加载来源与派生配置解析，避免 app.py 与 desktop_app.py
各自维护一份实现导致行为漂移。

配置来源优先级：SWNT_CONFIG 环境变量（存在且可读时）> 显式路径 > agent/config.yaml。
"""
import os
from pathlib import Path

import yaml

AGENT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = AGENT_DIR / "config.yaml"


def config_path():
    """当前生效的 config.yaml 路径（支持 SWNT_CONFIG 环境变量覆盖）。"""
    env = os.environ.get("SWNT_CONFIG", "").strip().strip('"').strip("'")
    if env and Path(env).is_file():
        return Path(env)
    return DEFAULT_CONFIG_PATH


def load_app_config(path=None):
    """加载 config.yaml 并做最小结构校验，返回 (cfg, path)。

    - 顶层必须是映射；
    - llm_providers 必须是非空列表且每项含 name。
    校验失败抛 ValueError，错误信息直接面向使用者。
    """
    p = Path(path) if path else config_path()
    with open(p, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    if not isinstance(cfg, dict):
        raise ValueError(f"配置文件格式错误（顶层必须是映射）: {p}")
    providers = cfg.get("llm_providers")
    if not isinstance(providers, list) or not any(
            isinstance(x, dict) and x.get("name") for x in providers):
        raise ValueError(f"配置文件缺少有效的 llm_providers 列表: {p}")
    return cfg, p


def provider_map(cfg):
    """{name: provider_cfg}。"""
    return {
        p["name"]: p
        for p in (cfg.get("llm_providers") or [])
        if isinstance(p, dict) and p.get("name")
    }


def select_provider(cfg, name=None):
    """按名称（或 default_provider）取 provider 配置；不存在抛 KeyError。"""
    providers = provider_map(cfg)
    key = name or cfg.get("default_provider")
    if key not in providers:
        raise KeyError(f"Unknown provider: {key}. Available: {list(providers)}")
    return providers[key]


def schema_path(cfg, base_dir=None):
    """解析 schema_path（相对配置文件所在目录）。"""
    raw = cfg.get("schema_path") or "../SWNT_schema.json"
    base = Path(base_dir) if base_dir else AGENT_DIR
    return (base / raw).resolve()


def stage_providers_map(cfg, providers=None):
    """解析 stage_providers 分层模型映射；未配置返回 None。"""
    sp = cfg.get("stage_providers") or {}
    plist = providers if isinstance(providers, dict) else provider_map(cfg)
    mapping = {}
    if isinstance(sp, dict):
        for stage, name in sp.items():
            if isinstance(name, str) and name and name in plist:
                mapping[stage] = plist[name]
    return mapping or None


def _as_positive_int(value, default):
    try:
        return max(1, int(value))
    except (TypeError, ValueError):
        return default


def module_workers(cfg):
    """单篇内模块并发数（默认 1 = 串行）。"""
    return _as_positive_int(cfg.get("pipeline_module_workers", 1), 1)


def pipeline_schedule(cfg):
    """调度模式：batch（三批并发）或 module（模块整体并发）。"""
    s = cfg.get("pipeline_schedule", "batch")
    return s if s in ("batch", "module") else "batch"


def batch_paper_workers(cfg):
    """批量处理时的跨论文并发数（默认 1 = 逐篇串行）。"""
    return _as_positive_int(cfg.get("batch_paper_workers", 1), 1)


def ocr_config(cfg):
    """OCR 预处理配置；未启用返回 None。"""
    ocr = cfg.get("ocr")
    return ocr if isinstance(ocr, dict) and ocr.get("enabled") else None


def upload_max_mb(cfg, default=200):
    """上传文件大小上限（MB）。"""
    try:
        return max(1, int(cfg.get("upload_max_mb", default)))
    except (TypeError, ValueError):
        return default
