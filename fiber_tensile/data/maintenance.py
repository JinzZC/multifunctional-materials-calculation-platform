"""数据库备份与维护；只使用 SQLite 在线备份，不直接复制活动数据库。"""

from __future__ import annotations

import os
import sqlite3
from datetime import date, datetime
from pathlib import Path


def backup_database(conn: sqlite3.Connection, target) -> Path:
    """把当前一致性快照原子写入 target，并在替换前执行完整性检查。"""
    destination = Path(target)
    db_row = conn.execute("PRAGMA database_list").fetchone()
    source_path = Path(db_row[2]) if db_row and db_row[2] else None
    if source_path is not None and destination.resolve() == source_path.resolve():
        raise ValueError("备份目标不能与当前正在使用的数据库文件相同")
    destination.parent.mkdir(parents=True, exist_ok=True)
    import tempfile
    fd, name = tempfile.mkstemp(dir=destination.parent, prefix=".backup-", suffix=".tmp")
    os.close(fd)
    temporary = Path(name)
    try:
        backup_conn = sqlite3.connect(temporary)
        try:
            conn.backup(backup_conn)
            result = backup_conn.execute("PRAGMA integrity_check").fetchone()
            if not result or result[0] != "ok":
                raise sqlite3.DatabaseError(f"备份完整性检查失败：{result!r}")
        finally:
            backup_conn.close()
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    return destination


def create_daily_backup(conn: sqlite3.Connection, db_path, *,
                        day: date | None = None, retention: int = 14) -> Path | None:
    """每天首次启动创建一个备份，返回新文件；当天已有备份时返回 None。"""
    source = Path(db_path)
    if str(db_path) == ":memory:" or not source.name:
        return None
    current_day = day or date.today()
    folder = source.parent / "backups"
    target = folder / f"{source.stem}-自动-{current_day:%Y%m%d}.db"
    if target.exists():
        return None
    backup_database(conn, target)
    keep = max(1, int(retention))
    old = sorted(folder.glob(f"{source.stem}-自动-*.db"), reverse=True)
    for path in old[keep:]:
        path.unlink()
    return target


def verify_backup(path):
    """在独立内存数据库试恢复，源文件只读，不运行迁移。"""
    from contextlib import closing
    from .db import MIGRATIONS, get_schema_version

    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as source, closing(sqlite3.connect(":memory:")) as copy:
        source.backup(copy)
        copy.row_factory = sqlite3.Row
        copy.execute("PRAGMA trusted_schema=OFF")
        if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("备份完整性检查失败")
        version = get_schema_version(copy)
        if version > max(v for v, _ in MIGRATIONS):
            raise ValueError("备份来自更高版本，请使用相应版本核验")
        applied = {r[0] for r in copy.execute("SELECT version FROM schema_migrations")}
        if applied != {v for v, _ in MIGRATIONS if v <= version}:
            raise ValueError("备份的迁移记录不完整")
        if copy.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("备份中的关联记录不完整")
        tables = {1: ("batches", "samples"), 2: ("se_measurements", "se_liquid_points", "se_liquids"),
                  3: ("fiber_curves", "cm_calcs"), 4: ("mechanical_curves",)}
        counts = {t: copy.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                  for v, names in tables.items() if v <= version for t in names}
        if not counts:
            raise ValueError("未识别的数据库版本")
        return version, counts


def suggested_backup_name(db_path) -> str:
    source = Path(db_path)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"{source.stem or '多功能计算平台'}-手动备份-{stamp}.db"
