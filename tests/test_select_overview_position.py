"""Overview bookmarks are private presentation state, never a selection."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from tools.select_overview import create_overview
from tools.select_review import ReviewSession


class PositionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def session(self, count=60):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        rows = [dict(source=f"chart_{i:04d}", status="review", proposal_key=None,
                     slot="nov", levels=[5, 8, 14, 17], reasons=[]) for i in range(count)]
        inputs = SimpleNamespace(rows=rows, identity={}, charts={}, addon=None, protected_paths=(),
                                 problem="", changed=False, check_memory=Mock())
        return ReviewSession(inputs, Path(folder.name) / "work")

    def widgets(self, session):
        from PySide6.QtWidgets import QWidget, QTableView, QComboBox, QLineEdit, QPushButton, QDialog
        parent = QWidget()
        self.addCleanup(parent.deleteLater)
        parent.save = lambda: session.save() or True
        parent.priority = parent.filter = parent.search = parent.group_list = Mock()
        parent.refresh = lambda: setattr(parent, "group_ids", list(session.groups()))
        images = []

        def pixmap(row, _name):
            images.append(row["source"])
            raise ValueError("no image")

        errors = []
        show = create_overview(parent, session, pixmap, Mock(return_value=False),
                               lambda _, exc: errors.append(exc))
        return SimpleNamespace(show=show, parent=parent, errors=errors, images=images,
                               dialog=parent.findChild(QDialog), kind=parent.findChild(QComboBox),
                               query=parent.findChild(QLineEdit), table=parent.findChild(QTableView),
                               buttons={b.text(): b for b in parent.findChildren(QPushButton)})

    def visit(self, ui, inspect):
        from PySide6.QtCore import QTimer

        def check():
            try:
                inspect(ui)
            except Exception as exc:
                ui.errors.append(exc)
            finally:
                if ui.dialog.isVisible():
                    ui.dialog.reject()

        QTimer.singleShot(20, check)
        ui.show()
        if ui.errors:
            raise ui.errors[0]

    def test_resume_unresolved_after_reorder_and_back_from_detail(self):
        s = self.session()

        def save(ui):
            ui.kind.setCurrentText("全枠未解決")
            ui.query.setText("chart_00")
            ui.buttons["全選択"].click()
            self.assertEqual(ui.table.model().index(0, 0).data(), "1/1")
            ui.query.setText("chart_002")
            ui.query.setText("chart_00")
            self.assertEqual(ui.table.model().index(0, 0).data(), "0/1")
            ui.table.doItemsLayout()
            ui.table.verticalScrollBar().setValue(20 * 104 + 13)
            ui.buttons["全選択"].click()
            ui.buttons["途中保存"].click()

        self.visit(self.widgets(s), save)
        resumed = ReviewSession(s.inputs, s.work, resume=True)
        self.assertFalse(resumed.decisions)
        groups = resumed.groups()
        resumed.groups = lambda: dict(reversed(groups.items()))
        ui = self.widgets(resumed)

        def check(ui):
            self.assertEqual(ui.kind.currentText(), "全枠未解決")
            self.assertEqual(ui.query.text(), "chart_00")
            top = ui.table.rowAt(0)
            self.assertIn("chart_0020", ui.table.model().index(top, 1).data())
            self.assertEqual(ui.table.rowViewportPosition(top), -13)
            self.assertEqual(ui.table.model().index(top, 0).data(), "0/1")
            ui.table.doubleClicked.emit(ui.table.model().index(top, 1))

        self.visit(ui, check)
        ui.parent.group_list.setCurrentRow.assert_called_once_with(39)
        resumed.groups = lambda: groups
        self.visit(ui, check)
        self.assertFalse(resumed.decisions)

    def test_legacy_pixels_and_missing_anchor_clamp(self):
        s = self.session()
        s.state["position"] = 2500
        s.save()
        reopened = ReviewSession(s.inputs, s.work, resume=True)
        ui = self.widgets(reopened)

        def check(ui):
            self.assertEqual(ui.table.verticalScrollBar().value(), 2500)
            ui.buttons["途中保存"].click()

        self.visit(ui, check)
        short = ReviewSession(s.inputs, s.work, resume=True)
        remaining = list(short.groups().items())[:15]
        short.groups = lambda: dict(remaining)

        def check_end(ui):
            scroll = ui.table.verticalScrollBar()
            self.assertGreater(scroll.maximum(), 0)
            self.assertEqual(scroll.value(), scroll.maximum())

        self.visit(self.widgets(short), check_end)

    def test_bookmark_cannot_include_a_selection_or_invalid_offset(self):
        s = self.session()
        view = dict(filter="すべて", query="", source=None, offset=0)
        for extra in (dict(checked=["chart_0001"]), dict(offset=-1), dict(offset=True)):
            s.state["overview"] = dict(view, **extra)
            with self.assertRaisesRegex(ValueError, "invalid overview bookmark"):
                s.save()
        self.assertNotIn("overview", ReviewSession(s.inputs, s.work, resume=True).state)

    def test_restore_does_not_load_every_thumbnail(self):
        s = self.session(7017)
        s.state["position"] = 5000 * 104
        ui = self.widgets(s)
        from PySide6.QtCore import Qt

        def check(w):
            self.assertEqual(w.table.rowAt(0), 5000)
            w.table.model().index(5000, 2).data(Qt.ItemDataRole.DecorationRole)

        self.visit(ui, check)
        self.assertIn("chart_5000", ui.images)
        self.assertLess(len(ui.images), 100)
