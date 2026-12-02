"""Publish completed files from a private, same-volume staging directory."""
import hashlib
from itertools import count
import os
from pathlib import Path

from yt_dlp.postprocessor.common import PostProcessor
from yt_dlp.utils import PostProcessingError

from .results import inside_folder
from .sections import clip_srt


def _install_new(source, dest):
    # O_EXCL also works on FAT/exFAT and shared Windows folders without hard links.
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    os.close(fd)
    try:
        os.replace(source, dest)
    except OSError:
        dest.unlink()
        raise


def _destinations(dest, identity):
    yield dest
    digest = hashlib.sha256(identity.encode()).hexdigest()[:12]
    variant = dest.with_stem(f'{dest.stem} [{digest}]')
    yield variant
    for n in count(2):
        yield variant.with_stem(f'{variant.stem} ({n})')


def _binding(identity, relative, stat):
    # Detect replaced or edited files without re-reading multi-GB video. A
    # filesystem identity change conservatively creates a separate copy.
    stamp = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    return 'dawn-file ' + hashlib.sha256(f'{identity}\0{os.path.normcase(relative)}\0{stamp}'.encode()).hexdigest()


class PublishPP(PostProcessor):
    """Run after yt-dlp's final move within staging, before it records archive success."""
    def __init__(self, stage, job):
        super().__init__()
        self.stage, self.root = Path(stage), Path(job.outdir).absolute()
        self.job = job
        self.paths = []
        self.note = ''

    def run(self, info):
        source = Path(info['filepath'])
        if source.suffix.lower() != '.' + self.job.output_format or not inside_folder(source, self.stage):
            raise PostProcessingError('요청한 형식의 파일을 만들지 못했어요.')
        dest = self.root / source.relative_to(self.stage)
        if not inside_folder(dest.parent, self.root):
            raise PostProcessingError('선택한 저장 폴더 바깥에는 파일을 쓸 수 없어요.')
        try:
            if not source.stat().st_size:
                raise PostProcessingError('다운로드한 파일이 비어 있어 저장하지 않았어요.')
            dest.parent.mkdir(parents=True, exist_ok=True)
            identity = self._downloader._make_archive_id(info)
            for target in _destinations(dest, identity):
                relative = target.relative_to(self.root)
                if (not self.job.dedup and target.is_file() and not target.is_symlink()
                        and _binding(identity, relative, target.stat()) in self._downloader.archive):
                    os.replace(source, target)
                else:
                    try:
                        _install_new(source, target)
                    except FileExistsError:
                        continue
                dest = target
                self._downloader.file_binding = _binding(identity, relative, dest.stat())
                break
        except OSError as exc:
            raise PostProcessingError(f'파일을 저장하지 못했어요: {exc}') from exc
        info['filepath'] = str(dest)
        self.paths.append(str(dest))
        for sub in (info.get('requested_subtitles') or {}).values():
            if not sub.get('filepath'):
                continue
            src = Path(sub['filepath'])
            if src.parent != source.parent or not src.name.startswith(source.stem + '.') or not src.is_file():
                continue
            target = dest.with_name(dest.stem + src.name[len(source.stem):])
            try:
                if self.job.section:
                    clipped = src.with_suffix('.clipped.srt')
                    if not clip_srt(src, clipped, self.job.section):
                        self.note = '선택한 구간에는 자막이 없어요.'
                        continue
                    src = clipped
                _install_new(src, target)
            except FileExistsError:
                pass  # An existing subtitle may be a user's edited transcript.
            except (OSError, ValueError) as exc:
                self.note = f'미디어는 저장했지만 자막 파일을 저장하지 못했어요: {exc}'
                continue
            sub['filepath'] = str(target)
        return [], info
