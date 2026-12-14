"""生成不包含用户原始数据的诊断压缩包。"""

from __future__ import annotations

import json
import platform
import re
import sqlite3
import sys
import zipfile
from datetime import datetime
from pathlib import Path

from ..config import APP_NAME, APP_VERSION
from .atomic import atomic_write
from ..data.db import get_schema_version


def log_summary(log_path) -> str:
    """仅汇总时间与级别，不复制自由文本、路径或堆栈。"""
    from collections import Counter
    path = Path(log_path)
    counts = Counter()
    if path.is_file():
        with path.open("rb") as stream:
            stream.seek(max(0, path.stat().st_size - 1_000_000))
            for line in stream:
                match = re.match(rb"^(\d{4}-\d\d-\d\d \d\d):\d\d:\d\d,\d+ \[(DEBUG|INFO|WARNING|ERROR|CRITICAL)\]", line)
                if match:
                    counts[match.groups()] += 1
    return "\n".join(f"{hour.decode()}:00 {level.decode()} {n}"
                     for (hour, level), n in sorted(counts.items()))


def create_diagnostic_zip(target, conn: sqlite3.Connection, log_path=None) -> Path:
    """写出环境、表计数和日志；不写数据库文件、记录内容或绝对数据库路径。"""
    output = Path(target)
    db = conn.execute("PRAGMA database_list").fetchone()[2]
    if any(output.resolve() == Path(p).resolve() for p in (db, log_path) if p):
        raise ValueError("诊断包不能覆盖数据库或日志")
    tables = {}
    for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        name = row[0]
        # 表名来自 sqlite_master，而非外部输入。
        safe_name = name.replace('"', '""')
        tables[name] = conn.execute(
            f'SELECT COUNT(*) FROM "{safe_name}"').fetchone()[0]
    info = {
        "application": APP_NAME,
        "version": APP_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "python": sys.version,
        "platform": platform.platform(),
        "schema_version": get_schema_version(conn),
        "table_row_counts": tables,
    }

    def write(temporary):
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("system-info.json", json.dumps(info, ensure_ascii=False, indent=2))
            if log_path:
                archive.writestr("app.log", log_summary(log_path))
            archive.writestr("说明.txt", "包含软件版本、运行环境和数据库表记录数量。"
                             + ("附带按小时和级别汇总的日志条数。" if log_path else "")
                             + "不包含原始日志、数据库文件或样品原始数据。")

    atomic_write(output, write)
    return output
