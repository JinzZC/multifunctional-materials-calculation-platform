"""UI behavior on synthetic data only; no real QSettings or database."""

import os
from threading import Event

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from fiber_tensile.data.db import open_database
from fiber_tensile.mechanical.core import Spec, analyze
from fiber_tensile.mechanical import ui


@pytest.fixture(scope="module")
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    instance = QApplication.instance() or QApplication([])
    yield instance


@pytest.fixture
def tab(app, tmp_path, monkeypatch):
    conn = open_database(str(tmp_path / "ui.db"))
    widget = ui.MechanicalTab(conn)
    errors = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: errors.append(args[-1]))
    widget._test_errors = errors
    yield widget
    widget.shutdown()
    widget.close()
    widget.deleteLater()
    app.processEvents()
    conn.close()


def add(tab, name="合成试样"):
    x = np.linspace(0, .02, 101).tolist()
    f = [v * 60000 for v in x]
    entry = {"name": name, "spec": Spec(), "x": x, "force": f, "result": analyze(x, f, Spec())}
    tab._add_entry(entry)
    return entry


def test_parameter_changes_block_stale_save_and_failed_fit_keeps_snapshot(tab):
    entry = add(tab)
    tab._table.selectRow(0)
    tab._lo.setValue(50)
    assert tab._dirty and not tab._save_button.isEnabled()
    tab._save()
    assert not tab._history_rows
    tab._recalculate()
    assert tab._test_errors
    assert tab._entries[0]["spec"] == entry["spec"]
    assert tab._dirty
    tab._lo.setValue(.1)
    tab._recalculate()
    assert not tab._dirty
    assert tab._entries[0]["spec"].fit_lo == .1
    tab._save()
    assert len(tab._history_rows) == 1


def test_tensile_only_controls(tab):
    assert {tab._source.itemData(i) for i in range(tab._source.count())} == {"strain", "extension", "crosshead"}
    assert set(tab._dims) == {"width_mm", "thickness_mm", "diameter_mm", "area_mm2", "gauge_mm"}
    assert tab._spec().mode == "tensile"


def test_saved_snapshot_not_overwritten_by_refitting(tab):
    add(tab)
    tab._table.selectRow(0)
    tab._save()
    original = tab._entries[0]["saved_id"]
    tab._target.setValue(.5)
    tab._recalculate()
    assert tab.has_unsaved()
    tab._save()
    assert len(tab._history_rows) == 2
    assert tab._entries[0]["saved_id"] != original


def test_unit_source_cannot_reinterpret_existing_curve(tab):
    add(tab)
    tab._table.selectRow(0)
    tab._source.setCurrentIndex(tab._source.findData("extension"))
    tab._recalculate()
    assert "变形来源" in tab._test_errors[-1]
    assert tab._entries[0]["spec"].source == "strain"


def test_manual_fracture_requires_per_sample_confirmation(tab):
    add(tab, "a")
    add(tab, "b")
    tab._table.selectAll()
    tab._fracture.setValue(101)
    tab._recalculate()
    assert "逐条" in tab._test_errors[-1]
    tab._table.clearSelection()
    tab._table.selectRow(0)
    tab._fracture.setValue(101)
    tab._recalculate()
    assert tab._entries[0]["result"].fracture_strain_pct == pytest.approx(2)


def test_cancel_finishes_current_file_and_skips_remaining(app, monkeypatch):
    entered, release = Event(), Event()
    calls, entries = [], []
    def read(path, **kwargs):
        calls.append(path)
        entered.set()
        assert release.wait(3)
        x = np.linspace(0, .01, 101)
        return x.tolist(), (x * 60000).tolist(), {}
    monkeypatch.setattr(ui, "read_curve", read)
    worker = ui.ImportWorker(["a", "b"], Spec(), {}, {"remark": "", "test_date": ""})
    worker.item.connect(entries.append)
    worker.start()
    try:
        assert entered.wait(3)
        worker.requestInterruption()
    finally:
        release.set()
        assert worker.wait(3000)
    app.processEvents()
    assert calls == ["a"]
    assert len(entries) == 1


def test_multi_edit_keeps_individual_geometry_fracture_and_notes(tab):
    add(tab, "A")
    second = add(tab, "B")
    spec = Spec(width_mm=5, fracture_point=101)
    second.update(spec=spec, result=analyze(second["x"], second["force"], spec),
                  remark="独立备注", test_date="2026-01-01")
    tab._table.selectRow(0)
    tab._table.selectAll()
    tab._lo.setValue(.1)
    tab._recalculate()
    assert [e["result"].strength_mpa for e in tab._entries] == pytest.approx([60, 120])
    assert all(e["spec"].fit_lo == .1 for e in tab._entries)
    updated = tab._entries[1]
    assert updated["spec"].fracture_point == 101
    assert updated["remark"] == "独立备注" and updated["test_date"] == "2026-01-01"
    tab._lo.setValue(90)
    tab._recalculate()
    assert tab._test_errors and tab._entries[1] is updated
    assert tab._entries[0]["spec"].fit_lo == .1


def test_density_draft_export_and_recovery(app, tmp_path, monkeypatch):
    from openpyxl import load_workbook
    from fiber_tensile.ui import prefs, analysis_tab
    from fiber_tensile.ui.entry_tab import EntryTab
    from fiber_tensile.core.models import Batch
    prefs.clear_entry_draft()
    conn = open_database(str(tmp_path / "density.db"))
    widget = EntryTab(conn)
    widget._radio_modes["textile"].setChecked(True)
    widget._spin_density.setValue(1.14)
    widget._spin_dim.setValue(2)
    widget._combo_unit.setCurrentText("cN")
    for force in [10, 12]:
        widget._spin_force.setValue(force)
        widget._add_sample()
    assert widget._pending[0].strength_mpa == pytest.approx(570)
    widget._spin_density.setValue(1.38)
    assert widget._pending[0].strength_mpa == pytest.approx(690)
    assert widget._table.item(0, 3).text() == "1.38"
    draft = prefs.entry_draft()
    draft["samples"][0]["strength_mpa"] = 570
    prefs.set_entry_draft(draft)
    restored = EntryTab(conn)
    mode, density, samples = restored.current_unsaved()
    assert samples[0].strength_mpa == pytest.approx(690)
    output = tmp_path / "report.xlsx"
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: pytest.fail(args[-1]))
    monkeypatch.setattr(analysis_tab.QFileDialog, "getSaveFileName", lambda *a: (str(output), ""))
    samples[0].strength_mpa = 570
    analysis_tab.export_batch_report(widget, Batch("T", mode, density=density, samples=samples),
                                     "xlsx")
    wb = load_workbook(output)
    assert wb["数据明细"]["G2"].value == pytest.approx(690)
    assert wb["Weibull 分析数据"]["B2"].value == pytest.approx(.69)
    wb.close()
    prefs.clear_entry_draft()
    restored.close()
    widget.close()
    conn.close()


def test_filament_interval_recovery(app, tmp_path):
    from fiber_tensile.curve_analysis.ui import CurveAnalysisTab
    conn = open_database(str(tmp_path / "interval.db"))
    tab = CurveAnalysisTab(conn)
    tab._spin_fit_lo.setValue(.2)
    tab._spin_fit_hi.setValue(.7)
    tab._combo_force_unit.setCurrentText("N")
    tab._analyze_raw([0, .1, .2, .3, .4, .5], [0, .02, .04, .06, .08, .10])
    initial = tab._last[1].e_gpa
    tab._spin_fit_lo.setValue(.45)
    assert tab._last is None and not tab._btn_save.isEnabled()
    assert not tab._canvas.fig.axes and not tab._txt_process.toPlainText()
    tab._spin_fit_lo.setValue(.2)
    assert tab._last[1].e_gpa == initial and tab._btn_save.isEnabled()
    tab.close()
    conn.close()


def test_search_selects_exact_batch_without_changing_entry(app, tmp_path):
    from fiber_tensile.data.search import search_all
    from fiber_tensile.data.repository import create_batch
    from fiber_tensile.core.models import Batch
    from fiber_tensile.ui.main_window import MainWindow
    conn = open_database(str(tmp_path / "search.db"))
    for _ in range(2):
        create_batch(conn, Batch("重复名", "filament"))
    window = MainWindow(conn)
    window.history_tab._edit_keyword.setText("不存在")
    for hit in search_all(conn, "重复名"):
        window._locate_record(hit)
        assert window._fiber_tabs.currentWidget() is window.history_tab
        assert [b.id for b in window.history_tab._selected_batches()] == [hit.record_id]
    window.close()


def test_preview_stale_after_rule_change(app):
    from fiber_tensile.excel_merger.ui import ExcelMergerTab
    from fiber_tensile.excel_merger.core import MergeResult
    tab = ExcelMergerTab()
    tab._preview_revision = tab._revision
    result = MergeResult(headers=["X"], rows=[[1]])
    tab._preview_ready(result)
    assert tab._btn_export.isEnabled()
    tab._edit_column_mappings.setText("X=Y")
    tab._preview_ready(result)
    assert tab._result is None and not tab._btn_export.isEnabled()
    tab.close()


def test_surface_import_multiple_names_preserves_existing_form(app, tmp_path, monkeypatch):
    from fiber_tensile.surface_energy import ui as surface
    path = tmp_path / "mixed.csv"
    path.write_text("样品,液体,表面张力,接触角\nA,水,72.8,80\nB,二碘甲烷,50.8,45", encoding="utf8")
    conn = open_database(str(tmp_path / "surface.db"))
    widget = surface.SurfaceEnergyTab(conn)
    widget._edit_sample_name.setText("原样品")
    before = widget._table.rowCount()
    warnings = []
    monkeypatch.setattr(surface.QFileDialog, "getOpenFileName", lambda *a: (str(path), ""))
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: warnings.append(a[-1]))
    widget._import_file()
    assert "多个样品" in warnings[0]
    assert widget._edit_sample_name.text() == "原样品" and widget._table.rowCount() == before
    widget.close()
    conn.close()


def test_reopen_existing_mechanical_history_selects_correct_entry(tab):
    add(tab, "one")
    add(tab, "two")
    tab._table.selectAll()
    tab._save()
    first_id = tab._entries[0]["saved_id"]
    tab._history.selectRow(next(i for i, row in enumerate(tab._history_rows) if row["id"] == first_id))
    tab._load_history()
    assert len(tab._entries) == 2 and tab._selected() == [0]
