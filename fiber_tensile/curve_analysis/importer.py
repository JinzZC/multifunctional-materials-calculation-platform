"""单丝拉伸曲线的 CSV/Excel 导入：位移列 + 力列。

列名匹配灵活（位移/伸长/extension、力/载荷/force 等）；单位转换由界面处理
（力统一转 N、位移统一转 mm 后再分析）。
"""

import math
import unicodedata
from pathlib import Path

from ..fileio.importer import ImportFileError, header_unit, parse_decimal_text, read_table

_HEADER_ALIASES = {
    "disp": {"位移", "位移(mm)", "位移(mm)", "伸长", "伸长量", "伸长(mm)",
             "extension", "displacement", "x", "横坐标"},
    "force": {"力", "力(n)", "载荷", "载荷(n)", "force", "load", "f", "y", "纵坐标"},
}


def _norm(text: str) -> str:
    return unicodedata.normalize("NFKC", text).strip().lower() \
        .replace(" ", "").replace("_", "").replace("[", "(").replace("]", ")")


_ALIAS_MAP = {_norm(a): key for key, aliases in _HEADER_ALIASES.items()
              for a in aliases}
for _field, _units in (("disp", ("mm", "μm", "um")), ("force", ("N", "cN", "mN"))):
    for _alias in _HEADER_ALIASES[_field]:
        if "(" not in _alias:
            for _unit in _units:
                _ALIAS_MAP[_norm(f"{_alias}({_unit})")] = _field
CURVE_IMPORT_FIELDS = (("disp", "位移/伸长 *"), ("force", "力/载荷 *"))
CURVE_HEADER_ALIASES = tuple(_ALIAS_MAP)


def _is_blank(v) -> bool:
    if v is None:
        return True
    if isinstance(v, float) and math.isnan(v):
        return True
    return isinstance(v, str) and not v.strip()


def parse_curve_file(path, *, sheet_name=0,
                     header_row: int | str | None = "auto",
                     column_mapping: dict[str, str] | None = None,
                     disp_unit=None, force_unit=None, decimal_separator="auto") -> tuple:
    """解析曲线文件，返回 (位移列表, 力列表)；文件级错误抛 ImportFileError。"""
    df = read_table(Path(path), sheet_name=sheet_name, header_row=header_row,
                    header_aliases=_ALIAS_MAP)
    if df.shape[0] == 0:
        raise ImportFileError("文件没有数据行")
    mapping: dict = {}
    for col in df.columns:
        key = _ALIAS_MAP.get(_norm(str(col)))
        if key and key not in mapping:
            mapping[key] = col
    if column_mapping:
        unknown = set(column_mapping) - set(_HEADER_ALIASES)
        if unknown:
            raise ImportFileError(f"列映射包含未知字段：{sorted(unknown)}")
        for key, source in column_mapping.items():
            if source and source not in df.columns:
                raise ImportFileError(f"列映射字段不存在：{source!r}")
            if source:
                mapping[key] = source
    for required in ("disp", "force"):
        if required not in mapping:
            raise ImportFileError(f"缺少必填列「{required}」（位移/伸长列与力/载荷列）")

    if mapping["disp"] == mapping["force"]:
        raise ImportFileError("位移与力不能映射到同一列")
    header_unit(mapping["disp"], ("mm", "μm"), disp_unit)
    header_unit(mapping["force"], ("N", "cN", "mN"), force_unit)
    disp: list = []
    force: list = []
    errors: list = []
    source_header_row = int(df.attrs.get("header_row", 1))
    for idx, row in df.iterrows():
        if all(_is_blank(v) for v in row.values):
            continue
        row_number = source_header_row + idx + 1

        def parse(v, label):
            if _is_blank(v):
                return None
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return float(v)
            try:
                return float(parse_decimal_text(str(v), decimal_separator))
            except ValueError:
                raise ValueError(f"第 {row_number} 行 {label} 不是有效数字：{v!r}")

        try:
            d = parse(row[mapping["disp"]], "位移")
            f = parse(row[mapping["force"]], "力")
        except ValueError as e:
            errors.append(str(e))
            continue
        if d is None or f is None:
            errors.append(f"第 {row_number} 行存在空值")
            continue
        if f < 0:
            errors.append(f"第 {row_number} 行力为负值")
            continue
        disp.append(d)
        force.append(f)
    if errors:
        raise ValueError("曲线数据有误：\n" + "\n".join(errors))
    if len(disp) < 5:
        raise ValueError("有效数据点不足（至少 5 个）")
    return disp, force
