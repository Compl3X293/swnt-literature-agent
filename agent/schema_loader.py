"""加载 SWNT_schema.json 并把结构扁平化为可拼入 LLM 提示词的字段说明文本。"""
import json
from pathlib import Path


def load_schema(schema_path):
    path = Path(schema_path)
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def describe_schema(node, indent=0, is_root=False):
    """递归把 schema 节点转成带缩进的字段说明文本。"""
    lines = []
    pad = "  " * indent
    if not isinstance(node, dict):
        return ""

    if "properties" in node and isinstance(node["properties"], dict):
        entries = node["properties"]
    elif is_root:
        entries = node
    else:
        return ""

    for key, val in entries.items():
        if not isinstance(val, dict):
            continue
        t = val.get("type", "")
        desc = val.get("description", "")
        req = val.get("required", False)
        tag = " [required]" if req else ""
        head = f"{pad}- {key} ({t}){tag}"
        if desc:
            head = f"{head}: {desc}"
        lines.append(head)

        if t == "object":
            lines.append(describe_schema(val, indent + 1))
        elif t == "array":
            items = val.get("items", {})
            itype = items.get("type", "") if isinstance(items, dict) else ""
            if itype == "object":
                lines.append(f"{pad}  items (object):")
                lines.append(describe_schema(items, indent + 2))
            else:
                lines.append(f"{pad}  items ({itype})")

    return "\n".join(l for l in lines if l)


def top_level_modules(schema):
    """返回 {module_name: module_schema_node}，即 schema 的顶层对象模块。"""
    modules = {}
    if not isinstance(schema, dict):
        return modules
    for name, node in schema.items():
        if isinstance(node, dict) and node.get("type") == "object" and "properties" in node:
            modules[name] = node
        elif isinstance(node, dict) and "properties" not in node and "type" not in node:
            # 顶层模块可能没有显式 type/properties 包装，直接是含字段的容器
            modules[name] = {"type": "object", "properties": node}
    return modules
