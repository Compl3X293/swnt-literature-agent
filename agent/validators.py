"""领域规则校验（确定性、零依赖）。

在三阶段流水线的 resolve 与 review 之间执行：
  - 可确定判断的错误直接修正（手性金属性、直径区间顺序）；
  - 无法确定的疑点作为 warnings 交给 review 阶段参考，并随事件上报。

规则依据 SWNT_schema.json 中的字段描述：
  - (n - m) % 3 == 0 -> metallic，否则 semiconducting；
  - percentage 为 0-100；
  - swnt_diameter_range_nm 为 [min, max] 升序。
"""


def _to_int(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _validate_chirality(items, warnings):
    if not isinstance(items, list):
        return
    total = 0.0
    for idx, item in enumerate(items, 1):
        if not isinstance(item, dict):
            continue
        label = item.get("chirality_label") or f"chirality #{idx}"
        n = _to_int(item.get("chirality_index_n"))
        m = _to_int(item.get("chirality_index_m"))
        if n is not None and m is not None:
            expected = "metallic" if (n - m) % 3 == 0 else "semiconducting"
            current = str(item.get("nanotube_type") or "").strip().lower()
            matches = (
                (expected == "metallic" and "metal" in current)
                or (expected == "semiconducting" and "semi" in current)
            )
            if current and not matches:
                warnings.append(
                    f"{label}: nanotube_type={item.get('nanotube_type')!r} 与 (n-m)%3 规则不符，已修正为 {expected}"
                )
            if not matches:
                item["nanotube_type"] = expected
        pct = item.get("percentage")
        if isinstance(pct, (int, float)) and not isinstance(pct, bool):
            total += float(pct)
            if pct < 0 or pct > 100:
                warnings.append(f"{label}: percentage={pct} 超出 0-100 范围")
    if total > 100.5:
        warnings.append(f"手性百分比合计 {total:.1f}% 超过 100%")


def _validate_diameter_range(value, warnings):
    if not isinstance(value, list) or len(value) < 2:
        return
    nums = [v for v in value if isinstance(v, (int, float)) and not isinstance(v, bool)]
    if len(nums) >= 2 and nums[0] > nums[-1]:
        value.sort(key=lambda v: v if isinstance(v, (int, float)) else float("inf"))
        warnings.append(f"swnt_diameter_range_nm 原顺序非升序（{nums}），已重排")


def _validate_diameter(value, warnings):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value <= 0:
        warnings.append(f"swnt_diameter_nm={value} 不是正数，建议核对原文")


def validate_module(module_name, data):
    """校验并就地修正单个模块的抽取结果，返回 warnings 列表。"""
    warnings = []
    if not isinstance(data, dict):
        return warnings
    if module_name == "swnt_property" or "swnt_chirality" in data:
        _validate_chirality(data.get("swnt_chirality"), warnings)
        _validate_diameter_range(data.get("swnt_diameter_range_nm"), warnings)
        _validate_diameter(data.get("swnt_diameter_nm"), warnings)
    return warnings
