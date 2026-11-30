import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import time
from pathlib import Path
import cv2
import numpy as np
import pytest
from PySide6.QtWidgets import QApplication, QMessageBox
from PySide6.QtWidgets import QFileDialog, QMenu
from PySide6.QtCore import QPoint
from gui.main_window import MainWindow
from models.preset import Preset, ExtractionItem, Region
from test_video_gui import make_video


@pytest.fixture
def window(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr('gui.batch_analysis.data_dir', lambda: tmp_path)
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.Yes)
    w = MainWindow()
    yield w
    w.jobs.clear()
    w.close()
    app.processEvents()


def videos(w, folder):
    files = [folder/'first.mp4', folder/'second.mkv']
    for f in files:
        make_video(f, [0, 40, 100])
    w.register_videos([*files, files[0]])
    return files


def configure(w, folder):
    img = folder/'black.png'
    cv2.imencode('.png', np.zeros((4,4,3), np.uint8))[1].tofile(img)
    region = Region(0, 0, 16, 16)
    w.populate(Preset(image=str(img), region=region, items=[
        ExtractionItem(kind='image', image=str(img), region=region)]))


def drain(w):
    deadline = time.monotonic() + 10
    while w.batch is not None and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(.005)
    assert w.batch is None


def test_real_sequential_batch_and_preview(window, tmp_path):
    w = window
    files = videos(w, tmp_path)
    assert len(w.jobs) == 2 and not w.queue.isHidden()
    w.queue.header.click()
    assert w.queue.tree.isHidden()
    w.queue.header.click()
    w.seek(.04)
    w.preview_job(w.jobs[1])
    w.preview_job(w.jobs[0])
    assert w.current_time == pytest.approx(.04)
    configure(w, tmp_path)
    w.start_analysis()
    assert w.active is w.jobs[0]
    w.preview_job(w.jobs[1])
    w.preset.items[0].present_text = 'changed'
    assert w.active is w.jobs[0] and w.video == str(files[1])
    drain(w)
    assert [j.state for j in w.jobs] == ['done', 'done']
    for f in files:
        assert f.with_suffix('.txt').read_text(encoding='utf-8-sig').strip() == 'True, 00:00:00.000'


def test_restore_and_missing_queue(window, tmp_path, monkeypatch):
    w = window
    files = videos(w, tmp_path)
    configure(w, tmp_path)
    w.jobs[0].position = .04
    w.jobs[0].state = 'paused'
    w.jobs[1].state = 'done'
    w.save_session()
    files[1].unlink()
    w.jobs.clear()
    w.restore_session()
    assert [j.state for j in w.jobs] == ['waiting', 'done']
    assert w.active is None and w.current_time == pytest.approx(.04)
    assert w.jobs[1].missing
    w.jobs[1].reset()
    w.move_job(w.jobs[1], w.jobs[0])
    w.start_analysis()
    drain(w)
    assert [j.state for j in w.jobs] == ['done', 'waiting']
    assert w.jobs[-1].missing
    make_video(files[1], [0, 40, 100])
    w.job_command('새로고침', w.jobs[-1])
    assert not w.jobs[-1].missing
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.No)
    w.restore_session()
    assert not (tmp_path/'session.json').exists()


def test_reanalysis_permission_and_remove(window, tmp_path, monkeypatch):
    w = window
    files = videos(w, tmp_path)
    job = w.jobs[1]
    job.state = 'done'
    output = files[1].with_suffix('.txt')
    output.write_text('old')
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.No)
    w.job_command('재분석', job)
    assert job.state == 'done'
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.Yes)
    w.job_command('재분석', job)
    assert w.jobs[0] is job and job.state == 'waiting'
    w.job_command('제거', job)
    assert w.queue.isHidden() and files[1].exists() and output.read_text() == 'old'


def test_queue_commands(window, tmp_path, monkeypatch):
    w = window
    videos(w, tmp_path)
    configure(w, tmp_path)
    monkeypatch.setattr('core.analysis_worker.AnalysisWorker.start', lambda self: None)
    first, second = w.jobs
    w.start_analysis()
    w.set_pause(True)
    assert first.state == 'paused' and w.worker.paused
    w.set_pause(False)
    w.job_command('분석 중단', first)
    w.job_finished()
    QApplication.processEvents()
    assert w.active is second and w.jobs[-1] is first and first.percent == 0
    assert '(1/2)' in w.progress.format()
    w.job_command('제거', second)
    w.job_finished()
    QApplication.processEvents()
    assert w.active is None and second not in w.jobs and first.state == 'stopped'
    w.start_analysis()
    assert w.active is None
    w.job_command('대기로 전환', first)
    assert first.state == 'waiting'
    w.start_analysis()
    assert w.active is first
    w.stop_analysis()
    w.job_finished()
    assert not w.batch and first.state == 'waiting'


def test_paused_item_stop_survives_immediate_save(window, tmp_path, monkeypatch):
    w = window
    files = videos(w, tmp_path)
    configure(w, tmp_path)
    monkeypatch.setattr('core.analysis_worker.AnalysisWorker.start', lambda self: None)
    w.start_analysis()
    first, second = w.jobs
    w.set_pause(True)
    w.job_command('분석 중단', first)
    w.save_session()
    w.stop_analysis()
    w.job_finished()
    w.restore_session()
    assert [(j.path, j.state) for j in w.jobs] == [(second.path, 'waiting'), (first.path, 'stopped')]
    output = files[0].with_suffix('.txt')
    output.write_text('partial')
    w.job_command('제거', w.jobs[-1])
    assert files[0].exists() and output.read_text() == 'partial'


def test_stopped_menu_returns_to_waiting_in_place(window, tmp_path, monkeypatch):
    from services.i18n import tr
    w = window
    videos(w, tmp_path)
    first, stopped = w.jobs
    stopped.state = 'stopped'
    w.refresh_queue()
    assert w.queue.tree.topLevelItem(1).text(2) == tr('분석 중단')
    class WaitingMenu(QMenu):
        def exec(self, point):
            actions = self.actions()
            assert [a.text() for a in actions] == [tr('대기로 전환'), tr('제거')]
            return actions[0]

    monkeypatch.setattr('gui.video_queue.QMenu', WaitingMenu)
    w.queue.show_menu(stopped, QPoint())
    assert stopped.state == 'waiting' and w.jobs == [first, stopped]


def test_picker_mixed_sizes_and_bounds(window, tmp_path, monkeypatch):
    w = window
    first, second = videos(w, tmp_path)
    w.jobs.clear()
    original = w.probe
    def probe(path):
        j = original(path)
        if Path(path) == first:
            j.width = 8
        return j
    monkeypatch.setattr(w, 'probe', probe)
    warnings = []
    monkeypatch.setattr(QMessageBox, 'warning', lambda *a: warnings.append(a[-1]))
    monkeypatch.setattr(QFileDialog, 'getOpenFileNames', lambda *a: ([str(first), str(second)], ''))
    w.open_video()
    assert len(warnings) == 1
    configure(w, tmp_path)
    w.start_analysis()
    drain(w)
    assert len(warnings) == 2
    assert [j.state for j in w.jobs] == ['waiting', 'done']
    assert not first.with_suffix('.txt').exists()


def test_relink_missing_preserves_order(window, tmp_path, monkeypatch):
    w = window
    first, second = videos(w, tmp_path)
    w.preview_job(w.jobs[1])
    new = first.rename(tmp_path/'replacement.mp4')
    job = w.jobs[0]
    job.missing = True
    monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *a: (str(new), ''))
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.No)
    w.job_command('경로 재지정', job)
    assert job.path == str(first) and job.missing
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.Yes)
    w.job_command('경로 재지정', job)
    assert w.jobs[0] is job and job.path == str(new) and not job.missing


def test_decode_error_then_missing_only(window, tmp_path):
    w = window
    first, second = videos(w, tmp_path)
    w.preview_job(w.jobs[1])
    first.write_bytes(b'invalid video')
    configure(w, tmp_path)
    w.start_analysis()
    drain(w)
    assert [j.state for j in w.jobs] == ['waiting', 'done']
    first.unlink()
    w.start_analysis()
    assert not w.batch and w.jobs[-1].missing
