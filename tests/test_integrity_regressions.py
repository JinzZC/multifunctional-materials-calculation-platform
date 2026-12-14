"""跨入口数据一致性，全部用模拟文件与临时数据库。"""
from contextlib import closing
import csv
import sqlite3
import zipfile

import openpyxl
import pytest

from fiber_tensile.batch_center.core import (
    BatchOptions, BatchResult, export_results_csv, export_results_excel, process_files,
)
from fiber_tensile.core.models import Batch, Sample
from fiber_tensile.core.weibull import fit_weibull
from fiber_tensile.curve_analysis.importer import parse_curve_file
from fiber_tensile.data.db import open_database
from fiber_tensile.data.maintenance import backup_database, verify_backup
from fiber_tensile.data.repository import add_samples, create_batch, get_strengths
from fiber_tensile.excel_merger import core as merger
from fiber_tensile.fileio.diagnostics import create_diagnostic_zip
from fiber_tensile.fileio.importer import parse_file
from fiber_tensile.mechanical.importer import read_curve
from fiber_tensile.surface_energy.core import LiquidPoint, compute_owrk, compute_wu, compute_zisman


@pytest.fixture
def conn(tmp_path):
    with closing(open_database(str(tmp_path / "cases.db"))) as db:
        yield db


def test_force_header_and_row_agree(conn, tmp_path):
    path = tmp_path / "test.csv"
    path.write_text("直径,断裂强力(N),强力单位\n7,0.1,\n7,0.1,N", encoding="utf8")
    result, = process_files(conn, [path], BatchOptions("fiber"))
    assert get_strengths(conn, result.record_id) == pytest.approx([2598.44805] * 2)
    with pytest.raises(ValueError, match="不一致"):
        parse_file(path, default_force_unit="cN")
    path.write_text("直径,断裂强力(N),强力单位\n7,0.1,\n7,0.1,mN", encoding="utf8")
    result, = process_files(conn, [path], BatchOptions("fiber"))
    assert result.status == "失败" and "第 3 行" in result.error and "冲突" in result.error
    assert conn.execute("SELECT count(*) FROM batches").fetchone()[0] == 1


def test_decimal_separator(tmp_path):
    path = tmp_path / "text.tsv"
    path.write_text("直径\t断裂强力\n7\t0,125\n7\t1,234", encoding="utf8")
    assert [s.breaking_force for s in parse_file(path).samples] == [.125, 1234]
    assert [s.breaking_force for s in parse_file(path, decimal_separator=",").samples] == [.125, 1.234]


def test_curve_unit_mismatch(tmp_path):
    path = tmp_path / "curve.csv"
    path.write_text("位移(μm),力(cN)\n" + "1,2\n" * 6, encoding="utf8")
    with pytest.raises(ValueError, match="不一致"):
        parse_curve_file(path, disp_unit="mm", force_unit="cN")
    assert len(parse_curve_file(path, disp_unit="um", force_unit="cN")[0]) == 6
    path.write_text("位移(mm),力(lbf)\n" + "1,2\n" * 6, encoding="utf8")
    with pytest.raises(ValueError, match="单位"):
        read_curve(path, x_unit="mm", source="extension", force_unit="N")


@pytest.mark.parametrize("kind,data,error", [
    ("fiber", "批次,直径,断裂强力\nX,7,10\nY,7,12", "多个批次"),
    ("fiber", "密度,线密度,断裂强力\n1.14,2,10\n1.38,2,12", "多种密度"),
    ("fiber", "直径,断裂强力\n7,10\n7,bad", "第 3 行"),
    ("surface", "样品名称,液体名称,γ_L(mN/m),γ^d(mN/m),γ^p(mN/m),接触角(°)\n"
                "A,水,72.8,21.8,51,80\nB,二碘甲烷,50.8,50.8,0,45", "多个样品"),
])
def test_inconsistent_file_does_not_write(kind, data, error, tmp_path, conn):
    path = tmp_path / "mixed.csv"
    path.write_text(data, encoding="utf8")
    result, = process_files(conn, [path], BatchOptions(kind))
    assert result.status == "失败" and error in result.error
    for table in ("batches", "samples", "se_measurements"):
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_density_conflict_rejected_before_append(conn):
    batch = create_batch(conn, Batch("T", "textile", density=1.14))
    with pytest.raises(ValueError, match="密度"):
        add_samples(conn, batch, [Sample(10, linear_density_dtex=2, density_gcm3=1.38)])
    assert not get_strengths(conn, batch)


@pytest.mark.parametrize("compute", [compute_owrk, compute_wu, compute_zisman])
def test_indistinguishable_liquids(compute):
    with pytest.raises(ValueError):
        compute([LiquidPoint(n, 50, 60, gamma_d=30, gamma_p=20) for n in ("A", "B")])


def test_3p_requires_independent_strengths():
    with pytest.raises(ValueError, match="3 个不同"):
        fit_weibull([1000, 1000, 2000], "mle3p")
    assert "极大似然" in fit_weibull([1000, 2000], "mle").fit_label


def test_sheet_failure_discards_rows_and_headers(tmp_path, monkeypatch):
    source = tmp_path / "original.xlsx"
    book = openpyxl.Workbook()
    for ws, header in [(book.active, "错误列"), (book.create_sheet("OK"), "正确列")]:
        ws.append([header])
        ws.append([123])
    book.save(source)
    original = source.read_bytes()
    extract = merger._extract_sheet

    def fail_after_read(path, ws, *args):
        extract(path, ws, *args)
        if ws.title != "OK":
            raise ValueError("模拟延迟读取失败")

    monkeypatch.setattr(merger, "_extract_sheet", fail_after_read)
    result = merger.merge_workbooks([source], merger.MergeOptions(column_mode="intersection"))
    assert result.failed_sheets == result.successful_sheets == len(result.rows) == 1
    assert "正确列" in result.headers and "错误列" not in result.headers
    with pytest.raises(ValueError, match="覆盖"):
        merger.export_merged_workbook(source, result)
    assert source.read_bytes() == original


def test_audit_preserves_sources_and_text(tmp_path):
    source = tmp_path / "data.csv"
    source.write_bytes(b"original")
    row = BatchResult(str(source), "fiber", "失败", "=1+1")
    for export in (export_results_excel, export_results_csv):
        with pytest.raises(ValueError, match="覆盖"):
            export(source, [row])
    assert source.read_bytes() == b"original"
    output = tmp_path / "audit.csv"
    export_results_csv(output, [row])
    with output.open(encoding="utf-8-sig") as f:
        assert list(csv.reader(f))[1][3] == "'=1+1"


def test_backup_restore_check_and_newer_schema(conn, tmp_path):
    batch = create_batch(conn, Batch("A", "filament"))
    add_samples(conn, batch, [Sample(10, diameter_um=7)])
    path = backup_database(conn, tmp_path / "副本.db")
    raw = path.read_bytes()
    version, counts = verify_backup(path)
    assert version >= 4 and counts["samples"] == counts["batches"] == 1
    assert raw == path.read_bytes()
    with closing(sqlite3.connect(path)) as db:
        db.execute("INSERT INTO schema_migrations(version) VALUES (999)")
        db.commit()
    with pytest.raises(ValueError, match="更高版本"):
        verify_backup(path)


def test_diagnostics_no_log_content(tmp_path, conn):
    log = tmp_path / "app.log"
    log.write_text("2026-01-01 12:00:00,123 [INFO] app: PRIVATE_SAMPLE\n", encoding="utf8")
    for include in (False, True):
        output = create_diagnostic_zip(tmp_path / "demo.zip", conn, log if include else None)
        with zipfile.ZipFile(output) as archive:
            assert ("app.log" in archive.namelist()) == include
            assert all(b"PRIVATE_SAMPLE" not in archive.read(name) for name in archive.namelist())
            if include:
                assert b"INFO 1" in archive.read("app.log")


def test_partial_requires_opt_in_and_audit(conn, tmp_path):
    path = tmp_path / "partial.csv"
    path.write_text("直径,断裂强力(N)\n7,0.1\n7,0.12\nbad,bad", encoding="utf8")
    row, = process_files(conn, [path], BatchOptions("fiber", allow_partial_fiber=True))
    assert row.status == "部分成功" and row.valid_rows == 2
    assert "拒收 1 行" in row.summary and "第 4 行" in row.warnings[-1]
    assert len(get_strengths(conn, row.record_id)) == 2


def test_export_cancel_before_replace(tmp_path):
    result = merger.MergeResult(headers=["列"], rows=[[1]])
    target = tmp_path / "out.xlsx"
    target.write_bytes(b"original")
    cancelled = False

    def progress(done, total, message):
        nonlocal cancelled
        cancelled = done == total

    with pytest.raises(merger.MergeCancelled):
        merger.export_merged_workbook(target, result, is_cancelled=lambda: cancelled,
                                      progress_callback=progress)
    assert target.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [target]


def test_constant_observations_have_no_r_squared():
    points = [LiquidPoint("A", 50, 60, gamma_d=50, gamma_p=0),
              LiquidPoint("B", 50, 60, gamma_d=0, gamma_p=50)]
    assert compute_owrk(points).r2 is None


def test_zero_density_missing_and_recalculation(conn):
    from fiber_tensile.data.repository import get_batch, update_batch
    bid = create_batch(conn, Batch("density", "textile", density=1.14))
    add_samples(conn, bid, [Sample(10, linear_density_dtex=2)])
    update_batch(conn, bid, density=1.38)
    assert get_batch(conn, bid).samples[0].strength_mpa == pytest.approx(690)
    update_batch(conn, bid, density=None)
    assert get_batch(conn, bid).samples[0].strength_mpa is None


def test_blank_rows_keep_source_numbers(tmp_path):
    path = tmp_path / "source.csv"
    path.write_text("直径,断裂强力[N]\n7,0.1\n\n7,bad", encoding="utf8")
    preview = parse_file(path)
    assert preview.samples[0].force_unit == "N"
    assert preview.errors[0].row_number == 4


def test_3p_exact_recovery_across_units():
    import numpy as np
    from fiber_tensile.core.weibull import plotting_positions, weibull_in_gpa, weibull_line_data
    f = np.array(plotting_positions(30))
    values = 500 + 3000 * (-np.log1p(-f)) ** .2
    fit = weibull_in_gpa(fit_weibull(values, "mle3p"))
    assert not fit.fallback_reason
    assert (fit.m, fit.gamma, fit.sigma0) == pytest.approx((5, .5, 3))
    x, y = weibull_line_data(fit)
    assert len(x) == 100 and np.polyfit(x, y, 1)[0] == pytest.approx(5)


def test_csv_interrupted_write_keeps_existing_file(tmp_path, monkeypatch):
    from fiber_tensile.batch_center import core
    target = tmp_path / "audit.csv"
    target.write_bytes(b"old")

    def interrupted(path, rows):
        with open(path, "wb") as stream:
            stream.write(b"new")
        raise OSError("write failed")

    monkeypatch.setattr(core, "_write_csv", interrupted)
    with pytest.raises(OSError):
        export_results_csv(target, [])
    assert target.read_bytes() == b"old"


def test_decimal_comma_curve_and_surface(conn, tmp_path):
    from fiber_tensile.surface_energy.importer import parse_measurement_file
    path = tmp_path / "points.tsv"
    path.write_text("力\t位移\n" + "1,234\t0,001\n" * 6, encoding="utf8")
    assert parse_curve_file(path, decimal_separator=",")[1][0] == 1.234
    path.write_text("液体名称\t表面张力\t接触角\n水\t72,800\t60,125\n", encoding="utf8")
    preview = parse_measurement_file(path, decimal_separator=",")
    assert preview.points[0].angle_deg == pytest.approx(60.125)


def test_corrupt_backup_rejected(tmp_path):
    path = tmp_path / "broken.db"
    path.write_bytes(b"broken!")
    with pytest.raises(sqlite3.DatabaseError):
        verify_backup(path)
    assert path.read_bytes() == b"broken!"


def test_custom_mapping_rejects_wrong_diameter_unit(tmp_path):
    source = tmp_path / "diam.csv"
    source.write_text("断裂强力(N),Size(mm)\n0.1,0.007", encoding="utf8")
    with pytest.raises(ValueError, match="单位"):
        parse_file(source, column_mapping={"diameter_um": "Size(mm)"})


def test_backup_does_not_touch_existing_sibling_tmp(conn, tmp_path):
    sibling = tmp_path / "snapshot.db.tmp"
    sibling.write_bytes(b"unrelated")
    backup_database(conn, tmp_path / "snapshot.db")
    assert sibling.read_bytes() == b"unrelated"


def test_ill_conditioned_weibull_rejected():
    import math
    with pytest.raises(ValueError, match="离散程度过小"):
        fit_weibull([1000, math.nextafter(1000, 2000)])


def test_large_workbook_streams_with_protected_text_and_filters(tmp_path, monkeypatch):
    monkeypatch.setattr(merger, "STREAM_CELL_THRESHOLD", 1)
    result = merger.MergeResult(headers=["=X", "数值"], rows=[["=2+2", 2], ["A", -1], ["B", 3]])
    target = tmp_path / "stream.xlsx"
    merger.export_merged_workbook(target, result, max_rows_per_sheet=3)
    wb = openpyxl.load_workbook(target)
    assert wb.sheetnames == ["合并数据", "合并数据_2", "合并日志"]
    assert wb.active.freeze_panes == "A2" and wb.active.auto_filter.ref == "A1:B3"
    assert wb.active["A1"].data_type == wb.active["A2"].data_type == "s"
    assert wb.active["B3"].value == -1 and wb["合并数据_2"]["B2"].value == 3
    assert wb["合并日志"]["A2"].value == "信息"
    wb.close()
    original = target.read_bytes()
    with pytest.raises(merger.MergeCancelled):
        merger.export_merged_workbook(target, result, is_cancelled=lambda: True)
    assert target.read_bytes() == original
