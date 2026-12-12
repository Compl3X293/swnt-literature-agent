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


def conforms(data, node):
    """轻量结构校验：检查 data 是否符合 schema 节点的类型/形状。

    宽容策略（用于审核 fixed_json 的准入校验）：
      - None 一律放行（字段缺省/null 是合法的）；
      - 只校验已知属性的类型，额外字段不报错；
      - 无 type 的节点不做约束。
    """
    if node is None or not isinstance(node, dict) or data is None:
        return True
    t = node.get("type")
    if t == "object":
        if not isinstance(data, dict):
            return False
        props = node.get("properties")
        if not isinstance(props, dict):
            return True
        return all(
            key not in data or conforms(data[key], sub)
            for key, sub in props.items()
            if isinstance(sub, dict)
        )
    if t == "array":
        if not isinstance(data, list):
            return False
        items = node.get("items")
        if not isinstance(items, dict):
            return True
        return all(conforms(x, items) for x in data)
    if t == "string":
        return isinstance(data, str)
    if t == "number":
        return isinstance(data, (int, float)) and not isinstance(data, bool)
    if t == "integer":
        return isinstance(data, int) and not isinstance(data, bool)
    if t == "boolean":
        return isinstance(data, bool)
    return True
