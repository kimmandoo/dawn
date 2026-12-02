"""yt-dlp download engine: jobs, progress callbacks, cookie support,
audio extraction with square album-art embedding."""
from __future__ import annotations

import os
import re
import threading
from tempfile import TemporaryDirectory
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from typing import Callable, Optional

import yt_dlp
from mutagen import MutagenError
from mutagen.mp4 import MP4, MP4Cover
from yt_dlp.postprocessor.common import PostProcessor
from yt_dlp.postprocessor.ffmpeg import FFmpegExtractAudioPP

from .artwork import select_cover, write_audio_tags
from .bypass import bypass_connection
from .results import result_location

def _find_ffmpeg() -> str:
    """Bundled imageio-ffmpeg binary; under PyInstaller it lands in
    sys._MEIPASS. Falls back to PATH."""
    import sys

    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if os.path.exists(exe):
            return exe
    except Exception:
        pass
    for base in (getattr(sys, "_MEIPASS", ""), os.path.dirname(sys.argv[0])):
        if not base:
            continue
        for root, _dirs, files in os.walk(base):
            for f in files:
                if f.startswith("ffmpeg"):
                    return os.path.join(root, f)
    return "ffmpeg"


_FFMPEG_EXE = _find_ffmpeg()



class Cancelled(Exception):
    pass


@dataclass
class CookieConfig:
    """성인 인증/로그인 필요 영상용 쿠키.

    browser: 'chrome'|'edge'|'firefox'|'safari'|'brave'|'opera'|'vivaldi'|'whale'
    cookie_file: cookies.txt (Netscape 형식) 경로. browser 우선.
    """

    browser: Optional[str] = None
    cookie_file: Optional[str] = None

    def ydl_opts(self) -> dict:
        if self.browser:
            return {"cookiesfrombrowser": (self.browser,)}
        if self.cookie_file:
            return {"cookiefile": self.cookie_file}
        return {}


@dataclass
class DownloadJob:
    url: str
    mode: str = "video"  # 'video' | 'audio'
    outdir: str = ""
    quality: str = "best"  # video: 'best'|'1080'|'720'|'480'; audio: '0'|'320'|'192'|'128'
    audio_codec: str = "mp3"  # 'mp3' | 'm4a' | 'flac'
    cookies: CookieConfig = field(default_factory=CookieConfig)
    playlist: bool = False
    proxy: Optional[str] = None       # http/socks5 프록시 — 지역·ISP 차단 우회
    geo_bypass: bool = False          # yt-dlp 지역제한 우회
    section: Optional[tuple] = None   # (start_s, end_s) seconds, None = whole
    subtitles: bool = False           # write ko/en subs beside file
    dedup: bool = True                # skip already-downloaded via archive
    dpi_bypass: bool = False          # managed platform-specific DPI engine
    auto_proxy: bool = False          # discover an existing HTTP proxy in worker

    @property
    def output_format(self) -> str:
        return self.audio_codec if self.mode == "audio" else "mp4"


def _format_selector(quality: str) -> str:
    if quality == "1080":
        return "bv*[height<=1080]+ba/b[height<=1080]/b"
    if quality == "720":
        return "bv*[height<=720]+ba/b[height<=720]/b"
    if quality == "480":
        return "bv*[height<=480]+ba/b[height<=480]/b"
    return "bv*+ba/b"


class _NullLogger:
    def debug(self, msg):
        pass

    def warning(self, msg):
        pass

    def error(self, msg):
        pass


class _DownloadYDL(yt_dlp.YoutubeDL):
    """Track archive skips without parsing logs; protect other output formats."""

    archive_skipped = False

    def in_download_archive(self, info_dict):
        recorded = super().in_download_archive(info_dict)
        if recorded:
            self.archive_skipped = True
        return recorded

    def existing_file(self, filepaths, *, default_overwrite=True):
        final_ext = self.params.get("final_ext")
        if not default_overwrite and final_ext in ("mp3", "m4a", "flac"):
            # A saved MP4 belongs to the video job, not this audio conversion.
            # Only reuse/overwrite the requested final audio format.
            filepaths = (path for path in filepaths if path.endswith(f".{final_ext}"))
        return super().existing_file(filepaths, default_overwrite=default_overwrite)


def _js_runtimes() -> dict:
    """Locate deno for yt-dlp's JS challenge solving (n-sig / bot checks).
    Bundled copy (PyInstaller) -> PATH -> common install dirs. When nothing
    is found, return {'deno': {}} so yt-dlp still tries its own discovery —
    {} would DISABLE the default runtime entirely."""
    import sys
    from shutil import which

    exe = "deno.exe" if sys.platform == "win32" else "deno"
    candidates = [
        os.path.join(getattr(sys, "_MEIPASS", "") or "", exe),
        os.path.join(os.path.dirname(sys.argv[0]), exe),
        which("deno") or "",
        os.path.expanduser("~/.deno/bin/deno"),
        "/opt/homebrew/bin/deno",
        "/usr/local/bin/deno",
        os.path.join(os.environ.get("USERPROFILE", ""), ".deno", "bin", "deno.exe"),
        os.path.join(
            os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Packages",
        ),  # winget layouts vary; covered below by glob
    ]
    for cand in candidates:
        if cand and os.path.isfile(cand):
            return {"deno": {"path": cand}}
    # winget Links dir
    links = os.path.join(
        os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Links", "deno.exe"
    )
    if os.path.isfile(links):
        return {"deno": {"path": links}}
    return {"deno": {}}


def detect_local_proxy(timeout: float = 0.4) -> Optional[str]:
    """Probe common local HTTP CONNECT proxy ports."""
    import socket
    from concurrent.futures import ThreadPoolExecutor

    candidates = [
        1080, 1081, 2080, 2081, 4780,       # SOCKS/HTTP circumvention tools
        7890, 7891, 7897,                   # Clash / Clash Verge
        8080, 8118, 8888, 8889, 8880,       # generic HTTP / Privoxy
    ]

    def probe(port: int) -> Optional[str]:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=timeout) as s:
                s.settimeout(2.0)
                s.sendall(b"CONNECT www.youtube.com:443 HTTP/1.1\r\n\r\n")
                resp = s.recv(128)
                if b"200" in resp.split(b"\r\n", 1)[0]:
                    return f"http://127.0.0.1:{port}"
        except OSError:
            pass
        return None

    with ThreadPoolExecutor(max_workers=len(candidates)) as ex:
        for res in ex.map(probe, candidates):
            if res:
                return res
    return None


def _ydl_opts(job: DownloadJob) -> dict:
    opts = {
        "outtmpl": os.path.join(
            "%(playlist_title|.)s",
            "%(playlist_index&{:>03} - |)s%(title).150B.%(ext)s",
        ),
        "paths": {"home": os.path.abspath(job.outdir)},
        "overwrites": not job.dedup,
        "ffmpeg_location": _FFMPEG_EXE,
        "noplaylist": not job.playlist,
        "ignoreerrors": job.playlist,  # dead/private entries shouldn't kill a playlist batch
        "quiet": True,
        "no_warnings": True,
        "windowsfilenames": True,
        "retries": 3,
        "concurrent_fragment_downloads": 8,
        "http_chunk_size": 10 * 1024 * 1024,
        "logger": _NullLogger(),
        "js_runtimes": _js_runtimes(),
        "remote_components": ["ejs:github"],
    }
    opts.update(job.cookies.ydl_opts())
    if job.mode == "audio":
        opts["format"] = "ba/b"
        opts["final_ext"] = job.audio_codec
    else:
        opts["format"] = _format_selector(job.quality)
        opts["merge_output_format"] = "mp4"
        opts["postprocessors"] = [{"key": "FFmpegMetadata"}]
    if job.proxy is not None:
        opts["proxy"] = job.proxy
    if job.geo_bypass:
        opts["geo_bypass"] = True
    if job.section:
        start, end = job.section
        opts["download_ranges"] = yt_dlp.utils.download_range_func(
            None, [(start, end)]
        )
    if job.subtitles:
        opts.update(
            writesubtitles=True,
            writeautomaticsub=True,
            subtitleslangs=["ko.*", "en.*", "all", "-live_chat"],
            postprocessors=(opts.get("postprocessors") or [])
            + [{"key": "FFmpegSubtitlesConvertor", "format": "srt"}],
        )
    if job.dedup:
        opts["download_archive"] = os.path.join(
            job.outdir, f".dawn-archive-{job.mode}-{job.output_format}.txt"
        )
    return opts


class _MediaCoverPP(PostProcessor):
    def __init__(self, ydl, job, progress, cancel):
        super().__init__()  # add_post_processor binds the downloader and its hooks once.
        self.progress = progress
        self.cancel = cancel
        self.issue_count = 0
        self.completion_note = ""
        self.extract_audio = FFmpegExtractAudioPP(
            ydl, preferredcodec=job.audio_codec,
            preferredquality=None if job.audio_codec == "flac" else job.quality,
        ) if job.mode == "audio" else None

    def _warn(self, message):
        self.issue_count += 1
        self.completion_note = message if self.issue_count == 1 else f"앨범아트를 저장하지 못한 항목이 {self.issue_count}개 있어요."
        self.progress({"event": "warn", "message": message})

    def run(self, info):
        if self.cancel.is_set():
            raise Cancelled()
        obsolete, info = self.extract_audio.run(info) if self.extract_audio else ([], info)
        path = info["filepath"]
        # FFmpeg strips attached pictures when extracting audio. Its original
        # input is still here until we return the deletion list to yt-dlp.
        cover = select_cover(info, self._downloader, self.cancel, original_path=obsolete[0] if obsolete else path)
        if self.cancel.is_set():
            raise Cancelled()
        self.progress({"event": "title", "title": info.get("title") or info.get("id") or "",
                       "thumb_data": cover.jpeg if cover else None})
        try:
            if self.extract_audio:
                write_audio_tags(path, info, cover)
                if cover:
                    self.progress({"event": "pp", "name": "tag+art"})
                else:
                    self._warn("사용할 수 있는 앨범아트가 없어 음원만 저장했어요.")
            elif cover and path.lower().endswith(".mp4"):
                video = MP4(path)
                video["covr"] = [MP4Cover(cover.jpeg, imageformat=MP4Cover.FORMAT_JPEG)]
                video.save()
                self.progress({"event": "pp", "name": "cover"})
        except (OSError, MutagenError) as exc:
            self._warn(f"미디어는 저장했지만 앨범아트·태그를 기록하지 못했어요: {exc}")
        return obsolete, info


_PLAYER_CLIENTS = [["default"], ["android"], ["ios"], ["tv"]]

_RETRYABLE = re.compile(
    r"needs to be reloaded|Video unavailable|Sign in to confirm|"
    r"HTTP Error 403|This video is not available",
    re.IGNORECASE,
)


def _try_download(
    job: DownloadJob,
    progress: ProgressCb,
    progress_hooks: list,
    pp_hooks: list,
    cancel: threading.Event,
    tempdir: str,
) -> tuple[Optional[dict], bool, str]:
    """Download, retrying with alternate YouTube player clients when the
    current IP is bot-gated on the default (web) client."""
    last_exc: Optional[Exception] = None
    for clients in _PLAYER_CLIENTS:
        if cancel.is_set():
            raise Cancelled()
        opts = _ydl_opts(job)
        opts["paths"]["temp"] = tempdir
        opts["progress_hooks"] = progress_hooks
        opts["postprocessor_hooks"] = pp_hooks
        if clients != ["default"]:
            opts["extractor_args"] = {"youtube": {"player_client": clients}}
        try:
            with _DownloadYDL(opts) as ydl:
                covers = _MediaCoverPP(ydl, job, progress, cancel)
                ydl.add_post_processor(covers)
                progress({"event": "info", "phase": "extract"})
                info = ydl.extract_info(job.url, download=True)
                return info, ydl.archive_skipped, covers.completion_note
        except Cancelled:
            raise
        except Exception as e:  # noqa: BLE001
            if cancel.is_set():
                raise Cancelled()
            msg = str(e)
            # 자막은 있으면 좋은 것 — 자막 다운로드 실패가 전체 작업을 죽이면 안 됨
            if job.subtitles and "subtitle" in msg.lower():
                job = _no_subs(job)
                continue
            last_exc = e
            if not _RETRYABLE.search(msg):
                raise
    assert last_exc is not None
    raise last_exc


def _no_subs(job: DownloadJob) -> DownloadJob:
    """Clone job with subtitles disabled (429/region-locked subs shouldn't
    kill the media download)."""
    return replace(job, subtitles=False)


def _final_files(info: dict):
    """Yield (info_dict, final_filepath) for every downloaded file,
    recursing into playlist entries."""
    if not isinstance(info, dict):
        return
    for rd in info.get("requested_downloads") or []:
        path = rd.get("filepath")
        if path:
            yield info, os.path.normpath(path)
    for entry in info.get("entries") or []:
        yield from _final_files(entry)


# ---------------------------------------------------------------------------
# Job runner
# ---------------------------------------------------------------------------

ProgressCb = Callable[[dict], None]


def run_job(
    job: DownloadJob,
    progress: ProgressCb,
    cancel: threading.Event,
) -> None:
    """Run one job to completion. Calls progress(dict) with keys:
    event: 'info'|'progress'|'pp'|'done'|'skipped'|'error'|'cancelled'
    """

    def progress_hook(d: dict) -> None:
        if cancel.is_set():
            raise Cancelled()
        status = d.get("status")
        if status == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            downloaded = d.get("downloaded_bytes") or 0
            progress(
                {
                    "event": "progress",
                    "fraction": (downloaded / total) if total else None,
                    "downloaded": downloaded,
                    "total": total,
                    "speed": d.get("speed"),
                    "eta": d.get("eta"),
                    "title": (d.get("info_dict") or {}).get("title") or "",
                }
            )
        elif status == "finished":
            progress({"event": "progress", "fraction": 1.0, "phase": "postprocess"})

    def pp_hook(d: dict) -> None:
        if cancel.is_set():
            raise Cancelled()
        if d.get("status") == "started":
            progress({"event": "pp", "name": d.get("postprocessor")})

    try:
        with ExitStack() as connections:
            if cancel.is_set():
                raise Cancelled()
            try:
                os.makedirs(job.outdir, exist_ok=True)
                tempdir = connections.enter_context(TemporaryDirectory(prefix=".dawn-", dir=os.path.abspath(job.outdir)))
            except OSError as exc:
                progress({"event": "error", "recovery": "folder", "message": str(exc)})
                return
            if job.dpi_bypass:
                progress({"event": "info", "message": "DPI 우회 연결 준비 중…"})
                proxy = connections.enter_context(bypass_connection(cancel))
                job = replace(job, proxy=proxy)
            elif job.auto_proxy and not job.proxy:
                progress({"event": "info", "message": "실행 중인 프록시 확인 중…"})
                job = replace(job, proxy=detect_local_proxy())
            if cancel.is_set():
                raise Cancelled()
            info, archive_skipped, artwork_note = _try_download(
                job, progress, [progress_hook], [pp_hook], cancel, tempdir
            )
            if archive_skipped and not any(_final_files(info)):
                if cancel.is_set():
                    raise Cancelled()
                progress({"event": "skipped", "message": f"이미 저장한 {job.output_format.upper()} 형식이에요. 필요하면 다시 받을 수 있어요."})
                return
            if not info:
                raise RuntimeError("다운로드할 항목을 가져오지 못했어요.")
            if info.get("entries") is not None and info.get("title"):
                progress({"event": "title", "title": info["title"]})
            if cancel.is_set():
                raise Cancelled()
        result = result_location(job.outdir, _final_files(info), job.playlist or info.get("entries") is not None)
        if artwork_note:
            result["message"] = artwork_note
        progress({"event": "done", **result})
    except Cancelled:
        progress({"event": "cancelled"})
    except Exception as e:  # noqa: BLE001 - surface message to UI
        if cancel.is_set():
            progress({"event": "cancelled"})
        else:
            progress({"event": "error", "message": str(e)})
