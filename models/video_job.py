from dataclasses import dataclass
from pathlib import Path


@dataclass(eq=False)
class VideoJob:
    path: str
    width: int
    height: int
    duration: float
    position: float = 0.
    state: str = 'waiting'
    percent: int = 0
    missing: bool = False
    approved_output: str = ''

    def output(self, preset):
        source = Path(self.path)
        folder = Path(preset.output_directory) if preset.output_directory else source.parent
        return folder / (source.stem + '.txt')

    def reset(self):
        self.state = 'waiting'
        self.percent = 0

    def record(self):
        return {key: getattr(self, key) for key in
                ('path', 'width', 'height', 'duration', 'position', 'state')}

    @classmethod
    def restore(cls, record):
        job = cls(**record)
        job.missing = not Path(job.path).is_file()
        if job.state == 'done':
            job.percent = 100
        elif job.state != 'stopped':
            job.reset()
        return job
