import copy
import json
from pathlib import Path
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFileDialog, QMessageBox
from core.analysis_worker import AnalysisWorker
from core.video_reader import VideoReader
from gui.video_queue import VideoQueue
from models.video_job import VideoJob
from models.preset import Preset
from services.configuration import data_dir
from services.i18n import tr
from services.output_writer import timestamp
from services import preset_service


class BatchAnalysis:
    def init_queue(self, layout):
        self.jobs = []
        self.active = None
        self.batch = None
        self.skipped = set()
        self.intent = None
        self.closing = False
        self.queue = VideoQueue()
        layout.addWidget(self.queue)
        self.queue.selected.connect(self.preview_job)
        self.queue.command.connect(self.job_command)
        self.queue.tree.moved.connect(self.move_job)
        self.info.setContextMenuPolicy(Qt.CustomContextMenu)
        self.info.customContextMenuRequested.connect(self.single_job_menu)

    def single_job_menu(self, point):
        if len(self.jobs) == 1:
            self.queue.show_menu(self.jobs[0], self.info.mapToGlobal(point))

    def refresh_queue(self):
        self.queue.render(self.jobs, self.video)
        if len(self.jobs) == 1 and self.jobs[0].missing:
            self.info.setText('❗ ' + self.jobs[0].path)
        fmt = '%p%'
        if self.active in self.jobs and len(self.jobs) > 1:
            fmt += f' ({self.jobs.index(self.active)+1}/{len(self.jobs)})'
        self.progress.setFormat(fmt)

    def probe(self, path):
        with VideoReader(path) as reader:
            return VideoJob(str(Path(path).resolve()), reader.width, reader.height, reader.duration)

    def register_videos(self, paths):
        dimensions = {(j.width, j.height) for j in self.jobs}
        added = []
        for path in paths:
            if Path(path).suffix.lower() not in ('.mp4', '.mkv'):
                continue
            if any(Path(j.path) == Path(path).resolve() for j in self.jobs):
                continue
            try:
                job = self.probe(path)
            except Exception as exc:
                self.error(str(exc))
                continue
            self.jobs.append(job)
            added.append(job)
        if added:
            if len(dimensions | {(j.width, j.height) for j in added}) > 1:
                QMessageBox.warning(self, tr('영상 목록'), tr('해상도가 달라 프리셋 좌표가 맞지 않을 수 있습니다.'))
            self.preview_job(added[0])
        self.refresh_queue()

    def preview_job(self, job):
        if not Path(job.path).is_file():
            job.missing = True
            self.refresh_queue()
            return
        self.load_video(job.path, job.position)
        self.refresh_queue()

    def move_job(self, source, dest):
        if source.state == dest.state == 'waiting':
            slots = [i for i,j in enumerate(self.jobs) if j.state == 'waiting']
            waiting = [self.jobs[i] for i in slots]
            target = waiting.index(dest)
            waiting.remove(source)
            waiting.insert(target, source)
            for i,j in zip(slots, waiting):
                self.jobs[i] = j
            self.refresh_queue()

    def ask_overwrite(self, output):
        return not output.exists() or QMessageBox.question(self, tr('덮어쓰기 확인'),
            tr('{0}\n기존 결과를 덮어쓸까요?').format(output)) == QMessageBox.Yes

    def start_analysis(self):
        def start():
            if self.batch is not None:
                return
            if not self.jobs:
                raise ValueError(tr('먼저 영상을 선택하세요.'))
            preset = copy.deepcopy(self.sync())
            if not any(i.enabled for i in preset.items):
                raise ValueError(tr('활성화된 추출 항목이 없습니다.'))
            if len(self.jobs) == 1 and self.jobs[0].state == 'done':
                job = self.jobs[0]
                output = job.output(preset)
                if not self.ask_overwrite(output):
                    return
                job.approved_output = str(output) if output.exists() else ''
                job.reset()
            self.batch = preset
            self.batch_preset_path = self.preset_path
            self.skipped.clear()
            self.set_running(True)
            self.next_job()
        self.guarded(start)

    def next_job(self):
        if self.batch is None or self.closing:
            return
        for j in list(self.jobs):
            if j.state != 'waiting' or j in self.skipped:
                continue
            j.missing = not Path(j.path).is_file()
            if j.missing:
                self.jobs.remove(j)
                self.jobs.append(j)
                self.skipped.add(j)
                self.log(tr('파일 없음') + ' ' + j.path)
                continue
            output = j.output(self.batch)
            try:
                if any(other is not j and other.output(self.batch) == output for other in self.jobs):
                    raise ValueError(tr('결과 파일 경로 중복') + ' ' + str(output))
                for obj in [self.batch, *(i for i in self.batch.items if i.enabled)]:
                    obj.region.validate(j.width, j.height)
            except ValueError as exc:
                self.skipped.add(j)
                self.error(f'{j.path}\n{exc}')
                continue
            overwrite = output.exists()
            if overwrite and j.approved_output != str(output) and not self.ask_overwrite(output):
                self.skipped.add(j)
                continue
            self.active, self.intent = j, None
            j.state, j.percent, j.approved_output = 'running', 0, ''
            self.worker = AnalysisWorker(j.path, self.batch, output, overwrite)
            self.worker.message.connect(self.log)
            self.worker.failed.connect(self.job_failed)
            self.worker.progress.connect(self.on_progress)
            self.worker.finished.connect(self.job_finished)
            self.on_progress(0, 0, 0, 0)
            self.worker.start()
            return
        self.batch = None
        self.set_running(False)
        self.refresh_queue()
        if self.jobs and all(j.state == 'done' for j in self.jobs):
            self.clear_session()

    def job_failed(self, message):
        if self.intent is None:
            self.intent = 'failed'
        self.log(message)
        if len(self.jobs) == 1 and not self.closing:
            self.error(message)

    def job_finished(self):
        job = self.active
        self.active = None
        if self.intent == 'remove':
            self.remove_job(job)
        elif self.intent == 'stop_item':
            # A later menu action may already have returned this job to waiting.
            job.percent = 0
        elif self.intent:
            job.reset()
            self.skipped.add(job)
        else:
            job.state, job.percent = 'done', 100
            self.progress.setValue(100)
        self.refresh_queue()
        if self.batch is None or self.closing:
            self.batch = None
            self.set_running(False)
        else:
            QTimer.singleShot(0, self.next_job)

    def on_progress(self, time, detected, completed, pending):
        self._last_progress = time, detected, completed, pending
        if self.active is None or self.intent == 'stop_item':
            return
        duration = self.active.duration
        self.active.percent = min(100, int(time/duration*100)) if duration > 0 else 0
        self.progress.setValue(self.active.percent)
        self.status.setText(tr('{0} / {1} | 감지 {2} | 기록 {3} | 대기 {4}').format(timestamp(time), timestamp(duration), detected, completed, pending))
        self.refresh_queue()

    def set_pause(self, paused):
        if self.active and not self.intent:
            self.worker.pause(paused)
            self.active.state = 'paused' if paused else 'running'
            self.log(tr('일시정지 요청') if paused else tr('분석 재개'))
            self.refresh_queue()

    def stop_analysis(self):
        self.batch = None
        if self.active:
            if self.intent not in ('stop_item', 'remove'):
                self.intent = 'stop'
            self.worker.stop()
        else:
            self.set_running(False)

    def remove_job(self, job):
        self.jobs.remove(job)
        if self.video == job.path:
            self.reader.close()
            self.reader, self.video = None, ''
            self.preview.frame = None
            self.preview.pixmap.setPixmap(type(self.preview.pixmap.pixmap())())
            self.info.setText(tr('MP4 / MKV 영상을 선택하세요'))
            self.timeline.setRange(0, 0)
            other = next((j for j in self.jobs if Path(j.path).is_file()), None)
            if other:
                self.preview_job(other)
        self.refresh_queue()

    def job_command(self, command, job):
        if command in ('일시정지', '재개'):
            self.set_pause(command == '일시정지')
        elif command == '대기로 전환' and job.state == 'stopped':
            job.reset()
        elif command == '분석 중단' and job is self.active and job.state in ('running', 'paused'):
            job.state, job.percent = 'stopped', 0
            self.jobs.remove(job)
            self.jobs.append(job)
            self.intent = 'stop_item'
            self.worker.stop()
        elif command == '제거' and job is self.active:
            self.intent = 'remove'
            self.worker.stop()
        elif command == '제거':
            self.remove_job(job)
        elif command == '재분석':
            preset = self.batch or self.guarded(self.sync)
            if preset is None:
                return
            output = job.output(preset)
            if self.ask_overwrite(output):
                job.approved_output = str(output) if output.exists() else ''
                job.reset()
                self.jobs.remove(job)
                pos = next((i for i,j in enumerate(self.jobs) if j.state == 'waiting'), len(self.jobs))
                self.jobs.insert(pos, job)
                self.skipped.discard(job)
        elif command in ('경로 재지정', '새로고침'):
            path = job.path
            if command == '경로 재지정':
                path, _ = QFileDialog.getOpenFileName(self, tr(command), '', tr('영상 (*.mkv *.mp4)'))
            if path and Path(path).is_file():
                fresh = self.guarded(lambda: self.probe(path))
                if not fresh or any(j is not job and Path(j.path) == Path(fresh.path) for j in self.jobs):
                    return
                def identity(j):
                    return Path(j.path).name, j.width, j.height, j.duration
                if identity(fresh) != identity(job) and QMessageBox.question(self, tr(command), tr('영상 정보가 다릅니다. 변경할까요?')) != QMessageBox.Yes:
                    return
                was_preview = self.video == job.path
                job.path, job.width, job.height, job.duration = fresh.path, fresh.width, fresh.height, fresh.duration
                job.missing = False
                self.skipped.discard(job)
                if was_preview or not self.video:
                    self.preview_job(job)
        self.refresh_queue()

    def clear_session(self):
        (data_dir() / 'session.json').unlink(missing_ok=True)

    def save_session(self):
        preset = self.batch or self.sync()
        data = dict(jobs=[j.record() for j in self.jobs], preset=preset.to_dict(),
                    preset_path=self.batch_preset_path if self.batch else self.preset_path, preview=self.video)
        path = data_dir() / 'session.json'
        tmp = path.with_suffix('.tmp')
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        tmp.replace(path)

    def restore_session(self):
        path = data_dir() / 'session.json'
        if not path.exists():
            return
        if QMessageBox.question(self, tr('영상 목록'), tr('이전 작업을 복원할까요?')) != QMessageBox.Yes:
            self.clear_session()
            return
        def restore():
            data = json.loads(path.read_text(encoding='utf-8'))
            self.jobs = [VideoJob.restore(record) for record in data['jobs']]
            try:
                if data.get('preset_path'):
                    preset_service.load(data['preset_path'])
                self.populate(Preset.from_dict(data['preset']))
                self.preset_path = data.get('preset_path')
            except Exception as exc:
                self.error(str(exc))
            available = [j for j in self.jobs if not j.missing]
            selected = next((j for j in available if j.path == data['preview']), None)
            if available:
                self.preview_job(selected or available[0])
            self.refresh_queue()
        self.guarded(restore)
