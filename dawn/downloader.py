"""yt-dlp download engine: jobs, progress callbacks, cookie support,
audio extraction with square album-art embedding."""
from __future__ import annotations

import hashlib
import os
import re
import threading
from tempfile import TemporaryDirectory
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from typing import Callable, Optional
from urllib.parse import urldefrag, urlsplit

import yt_dlp
from mutagen import MutagenError
from mutagen.mp4 import MP4
from yt_dlp.postprocessor.common import PostProcessor
from yt_dlp.postprocessor.ffmpeg import (
    FFmpegExtractAudioPP, FFmpegPostProcessor, FFmpegPostProcessorError, FFmpegVideoConvertorPP, FFmpegVideoRemuxerPP,
)
from yt_dlp.utils import DownloadError, locked_file

from .artwork import select_cover, set_mp4_cover, write_audio_tags
from .bypass import bypass_connection
from .publish import PublishPP
from .results import result_location
from .sections import normalized_section, range_key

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
    if quality in ("1080", "720", "480"):
        return f"bv*[height<={quality}]+ba/b[height<={quality}]/b[height<=?{quality}]/bv[height<=?{quality}]"
    return "bv*+ba/b/bv"


class _NullLogger:
    def debug(self, msg):
        pass

    def warning(self, msg):
        pass

    def error(self, msg):
        pass


class _DownloadYDL(yt_dlp.YoutubeDL):
    def __init__(self, opts, job, cancel):
        self.cancel = cancel
        self.skip_saved = job.dedup
        self.clip = range_key(job.section)
        self.archive_skipped = False
        self.last_error = self.file_binding = ""
        super().__init__(opts)

    def dl(self, name, info, subtitle=False, test=False):
        start = info.get("section_start")
        if not start or not self.clip or subtitle or test:
            return super().dl(name, info, subtitle, test)
        previous_error = self.last_error
        try:
            result = super().dl(name, info)
            if result[0] or "ffmpeg exited with code" not in self.last_error:
                return result
        except DownloadError as exc:
            if "ffmpeg exited with code" not in str(exc):
                raise
        if self.cancel.is_set():
            raise Cancelled()
        # A server can ignore Range and let an input seek produce zero packets.
        # For a bounded clip, read up to its end and seek on the output instead.
        self.last_error = previous_error
        end = info.get("section_end")
        if end is not None:
            args = self.params["external_downloader_args"]
            self.params["external_downloader_args"] = {"ffmpeg_o": [*args["ffmpeg_o"], "-ss", str(start)]}
            try:
                return super().dl(name, {**info, "section_start": 0})
            finally:
                self.params["external_downloader_args"] = args
        if info.get("is_live"):
            raise DownloadError("실시간 방송은 끝 시간을 지정해서 구간을 저장하세요.")
        # Open-ended VOD with unknown duration: make a seekable local input.
        # Never resume from the header-only .part left by the failed seek.
        with TemporaryDirectory(dir=os.path.dirname(name)) as tmp:
            source = os.path.join(tmp, os.path.basename(name))
            if info.get("requested_formats"):
                self.params["external_downloader"] = "ffmpeg"  # Fetch and merge the selected streams.
            try:
                success, _ = super().dl(source, {**info, "section_start": None, "section_end": None})
            finally:
                self.params.pop("external_downloader", None)
            if not success:
                return False, True
            if self.cancel.is_set():
                raise Cancelled()
            try:
                FFmpegPostProcessor(self).real_run_ffmpeg(
                    [(source, ["-ss", str(start)])], [(name, ["-abort_on", "empty_output_stream"])])
            except FFmpegPostProcessorError as exc:
                self.report_error(f"저장할 구간을 추출하지 못했어요: {exc}")
                return False, True
            return True, True

    def trouble(self, message=None, tb=None, is_error=True):
        if is_error and message:
            self.last_error = str(message)
        return super().trouble(message, tb, is_error)

    def _make_archive_id(self, info_dict):
        key = super()._make_archive_id(info_dict)
        if not key:
            return None
        if key.startswith("generic "):
            # GenericIE IDs are often just the basename, shared by unrelated URLs.
            page = info_dict.get("webpage_url") or info_dict.get("url")
            if not page:
                return None
            key = "generic " + hashlib.sha256(f"{key}\0{urldefrag(page).url}".encode()).hexdigest()
        return f"{key} #clip:{self.clip}" if self.clip else key

    def in_download_archive(self, info_dict):
        if not self.skip_saved or not self.archive:
            return False
        if self.clip:  # Old full-length aliases are never a match for a clip.
            recorded = self._make_archive_id(info_dict) in self.archive
        else:
            recorded = super().in_download_archive(info_dict)
        self.archive_skipped |= recorded
        return recorded

    def record_download_archive(self, info_dict):
        filename = self.params.get("download_archive")
        binding, self.file_binding = self.file_binding, ""
        if not filename or not binding:
            return
        key = self._make_archive_id(info_dict)
        if not self.skip_saved and key not in self.archive:
            return  # Disabling dedup must not start a new viewing history.
        records = [v for v in (key, binding) if v not in self.archive]
        if records:
            with locked_file(filename, "a", encoding="utf-8") as stream:
                stream.write("".join(v + "\n" for v in records))
            self.archive.update(records)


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


def _ydl_opts(job: DownloadJob, stage: str) -> dict:
    suffix = f" [{range_key(job.section)}]" if job.section else ""
    opts = {
        "outtmpl": os.path.join(
            "%(playlist_title|.)s",
            "%(playlist_index&{:>03} - |)s%(title).150B" + suffix + ".%(ext)s",
        ),
        "paths": {"home": stage, "temp": stage},
        "overwrites": True,  # Everything yt-dlp can overwrite belongs to this attempt.
        "ffmpeg_location": _FFMPEG_EXE,
        "noplaylist": not job.playlist,
        "ignoreerrors": "only_download" if job.playlist else False,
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
        opts["merge_output_format"] = "mp4/mkv"
        opts["postprocessors"] = [{"key": "FFmpegMetadata"}]
    if job.proxy is not None:
        opts["proxy"] = job.proxy
    if job.geo_bypass:
        opts["geo_bypass"] = True
    if job.section:
        start, end = job.section
        opts["download_ranges"] = yt_dlp.utils.download_range_func(
            None, [(start, float("inf") if end is None else end)]
        )
        opts["external_downloader_args"] = {"ffmpeg_o": ["-abort_on", "empty_output_stream"]}
        opts["force_keyframes_at_cuts"] = True
    if job.subtitles:
        opts.update(
            writesubtitles=True,
            writeautomaticsub=True,
            subtitleslangs=["ko(?:[-_].*)?", "en(?:[-_].*)?"],
            postprocessors=(opts.get("postprocessors") or [])
            + [{"key": "FFmpegSubtitlesConvertor", "format": "srt"}],
        )
    archive = os.path.join(job.outdir, f".dawn-archive-{job.mode}-{job.output_format}.txt")
    if job.dedup or os.path.isfile(archive):
        opts["download_archive"] = archive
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
        if not self.extract_audio and info["ext"] != "mp4":
            try:
                obsolete, info = FFmpegVideoRemuxerPP(self._downloader, preferedformat="mp4").run(info)
            except FFmpegPostProcessorError:
                if self.cancel.is_set():
                    raise Cancelled()
                # Some source codecs (e.g. VP8) cannot be copied into MP4.
                obsolete, info = FFmpegVideoConvertorPP(self._downloader, preferedformat="mp4").run(info)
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
                set_mp4_cover(video, cover)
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
) -> dict:
    host = (urlsplit(job.url).hostname or "").lower()
    youtube = host in ("youtu.be", "youtube.com") or host.endswith(".youtube.com")
    clients_iter = iter(_PLAYER_CLIENTS if youtube else _PLAYER_CLIENTS[:1])
    clients = next(clients_iter)
    subtitle_note = ""
    while True:
        if cancel.is_set():
            raise Cancelled()
        opts = _ydl_opts(job, tempdir)
        opts["progress_hooks"] = progress_hooks
        opts["postprocessor_hooks"] = pp_hooks
        if clients != ["default"]:
            opts["extractor_args"] = {"youtube": {"player_client": clients}}
        publish = PublishPP(tempdir, job)
        try:
            with _DownloadYDL(opts, job, cancel) as ydl:
                covers = _MediaCoverPP(ydl, job, progress, cancel)
                ydl.add_post_processor(covers)
                ydl.add_post_processor(publish, when="after_move")
                progress({"event": "info", "phase": "extract"})
                info = ydl.extract_info(job.url, download=True)
                playlist = bool(info and info.get("entries") is not None)
                if playlist and info and info.get("title"):
                    progress({"event": "title", "title": info["title"]})
                if ydl.last_error:
                    raise DownloadError(ydl.last_error)
                result = result_location(job.outdir, publish.paths, playlist)
                if not result:
                    if ydl.archive_skipped:
                        return {"event": "skipped", "message": f"이미 저장한 {job.output_format.upper()} 형식이에요. 필요하면 다시 받을 수 있어요."}
                    raise DownloadError("저장한 파일이 없어요. 원본이나 재생목록의 이용 가능 여부를 확인하세요.")
                message = " ".join(filter(None, (subtitle_note, publish.note, covers.completion_note)))
                if message:
                    result["message"] = message
                return {"event": "done", **result}
        except Cancelled:
            if publish.paths:
                return {"event": "cancelled", "message": f"이미 저장한 파일 {len(publish.paths)}개는 유지했어요.",
                        **result_location(job.outdir, publish.paths, True)}
            raise
        except (DownloadError, OSError) as exc:
            if publish.paths:
                return {"event": "error", "message": f"파일 {len(publish.paths)}개는 저장했지만 작업을 끝내지 못했어요. {exc}",
                        **result_location(job.outdir, publish.paths, job.playlist or len(publish.paths) > 1)}
            if cancel.is_set():
                raise Cancelled() from exc
            if job.subtitles and "subtitle" in str(exc).lower():
                job = replace(job, subtitles=False)
                subtitle_note = "자막을 받지 못해 미디어만 저장했어요."
                continue
            clients = next(clients_iter, None) if _RETRYABLE.search(str(exc)) else None
            if clients is None:
                raise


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
        if d.get("status") == "started":
            if cancel.is_set():
                raise Cancelled()
            progress({"event": "pp", "name": d.get("postprocessor")})

    result = None
    try:
        with ExitStack() as connections:
            if cancel.is_set():
                raise Cancelled()
            if job.section is not None:
                job = replace(job, section=normalized_section(job.section))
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
            # yt-dlp chooses a range/merge downloader before it has a YoutubeDL
            # instance. Its CLI sets this same context-local discovery path.
            location = FFmpegPostProcessor._ffmpeg_location
            connections.callback(location.reset, location.set(_FFMPEG_EXE))
            result = _try_download(job, progress, [progress_hook], [pp_hook], cancel, tempdir)
        progress(result)
    except Cancelled:
        progress(result or {"event": "cancelled"})
    except Exception as e:  # noqa: BLE001 - surface message to UI
        if result and result.get("result_path"):
            progress({**result, "event": "error", "message": f"파일은 저장했지만 마무리하지 못했어요: {e}"})
        elif cancel.is_set():
            progress({"event": "cancelled"})
        else:
            progress({"event": "error", "message": str(e)})
