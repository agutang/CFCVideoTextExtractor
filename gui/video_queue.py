from pathlib import Path
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QPushButton, QTreeWidget,
                               QTreeWidgetItem, QMenu, QProgressBar, QToolButton)
from services.i18n import tr
from services.output_writer import timestamp


class QueueTree(QTreeWidget):
    moved = Signal(object, object)

    def dropEvent(self, event):
        src = self.currentItem()
        dest = self.itemAt(event.position().toPoint())
        if event.source() == self and src and dest:
            self.moved.emit(src.data(0, Qt.UserRole), dest.data(0, Qt.UserRole))
        event.ignore()


class VideoQueue(QWidget):
    selected = Signal(object)
    command = Signal(str, object)
    labels = {'waiting': '대기', 'running': '분석 중', 'paused': '일시정지', 'done': '완료', 'stopped': '분석 중단'}

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.header = QPushButton()
        self.header.setCheckable(True)
        self.header.setChecked(True)
        layout.addWidget(self.header)
        self.tree = QueueTree()
        self.tree.setMaximumHeight(145)
        self.tree.setHeaderHidden(True)
        self.tree.setRootIsDecorated(False)
        self.tree.setColumnCount(5)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, self.tree.header().ResizeMode.Stretch)
        self.tree.setColumnWidth(4, 32)
        self.tree.setAlternatingRowColors(True)
        self.tree.setColumnWidth(0, 320)
        self.tree.setDragDropMode(QTreeWidget.InternalMove)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.menu)
        self.tree.itemClicked.connect(lambda row, _: self.selected.emit(row.data(0, Qt.UserRole)))
        self.header.toggled.connect(self.tree.setVisible)
        layout.addWidget(self.tree)
        self.hide()

    def render(self, jobs, preview):
        self.setVisible(len(jobs) > 1)
        self.header.setText(f'{tr("영상 목록")}  ({len(jobs)})')
        if [self.tree.topLevelItem(i).data(0, Qt.UserRole) for i in range(self.tree.topLevelItemCount())] != jobs:
            self.tree.clear()
            for job in jobs:
                row = QTreeWidgetItem(self.tree)
                row.setData(0, Qt.UserRole, job)
                bar = QProgressBar()
                bar.setAlignment(Qt.AlignCenter)
                self.tree.setItemWidget(row, 3, bar)
                remove = QToolButton()
                remove.setText('×')
                remove.clicked.connect(lambda checked=False, j=job: self.command.emit('제거', j))
                self.tree.setItemWidget(row, 4, remove)
        for i, job in enumerate(jobs):
            row = self.tree.topLevelItem(i)
            name = Path(job.path).name
            row.setText(0, ('❗ ' if job.missing else '') + name)
            row.setForeground(0, QColor('red') if job.missing else self.palette().text())
            row.setToolTip(0, job.path)
            row.setText(1, timestamp(job.duration))
            row.setText(2, tr(self.labels[job.state]))
            self.tree.itemWidget(row, 3).setValue(job.percent)
            self.tree.itemWidget(row, 4).setToolTip(tr('제거'))
            row.setSelected(job.path == preview)

    def menu(self, point):
        row = self.tree.itemAt(point)
        if row:
            self.show_menu(row.data(0, Qt.UserRole), self.tree.viewport().mapToGlobal(point))

    def show_menu(self, job, point):
        actions = {'waiting': [], 'running': ['일시정지', '분석 중단'],
                   'paused': ['재개', '분석 중단'], 'done': ['재분석'], 'stopped': ['대기로 전환']}[job.state]
        if job.missing:
            actions = ['새로고침', '경로 재지정']
            if job.state == 'stopped':
                actions.append('대기로 전환')
        menu = QMenu(self)
        commands = {menu.addAction(tr(key)): key for key in [*actions, '제거']}
        chosen = menu.exec(point)
        if chosen:
            self.command.emit(commands[chosen], job)
