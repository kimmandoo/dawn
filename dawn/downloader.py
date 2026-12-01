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
from yt_dlp.networking import Request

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
        opts["writethumbnail"] = True  # yt-dlp fetches w/ its cookies+proxy → more reliable than raw urllib
        pp = {"key": "FFmpegExtractAudio", "preferredcodec": job.audio_codec}
        if job.audio_codec != "flac":  # lossless: bitrate flag is meaningless
            pp["preferredquality"] = job.quality
        opts["postprocessors"] = [pp]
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


def _best_thumbnail_url(info: dict, client: yt_dlp.YoutubeDL) -> Optional[str]:
    """Pick the highest-resolution thumbnail. On YouTube the declared list
    often omits maxresdefault.jpg, so probe it first."""
    vid = info.get("id")
    extractor = (info.get("extractor_key") or "").lower()
    if vid and "youtube" in extractor:
        yield_url = f"https://i.ytimg.com/vi/{vid}/maxresdefault.jpg"
        try:
            req = Request(yield_url, method="HEAD", headers={"User-Agent": "Mozilla/5.0"})
            with client.urlopen(req) as r:
                if r.status == 200:
                    return yield_url
        except Exception:
            pass
    thumbs = info.get("thumbnails") or []
    if not thumbs:
        return info.get("thumbnail")
    best = max(thumbs, key=lambda t: (t.get("width") or 0) * (t.get("height") or 0))
    if (best.get("width") or 0) < 1:  # resolution unknown -> trust order: last is best
        best = thumbs[-1]
    return best.get("url") or info.get("thumbnail")


def _fetch_thumbnail(info: dict, client: yt_dlp.YoutubeDL) -> Optional[bytes]:
    if "__dawn_thumbnail" in info:
        return info["__dawn_thumbnail"]
    raw = next((data for _, path in _final_files(info)
                if (data := _sidecar_thumbnail(path))), None)
    if raw is None:
        url = _best_thumbnail_url(info, client)
        if url:
            try:
                req = Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with client.urlopen(req) as response:
                    raw = response.read()
            except Exception:
                pass
    info["__dawn_thumbnail"] = raw
    return raw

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
) -> tuple[Optional[dict], bool]:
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
                progress({"event": "info", "phase": "extract"})
                info = ydl.extract_info(job.url, download=True)
                return info, ydl.archive_skipped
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


def _tag_audio_files(info: dict, progress: ProgressCb, cancel: threading.Event, client: yt_dlp.YoutubeDL) -> None:
    for ent, path in _final_files(info):
        if cancel.is_set():
            raise Cancelled()
        ext = os.path.splitext(path)[1].lower()
        if ext not in (".mp3", ".m4a", ".flac") or not os.path.exists(path):
            continue
        try:
            raw = _fetch_thumbnail(ent, client) or _sidecar_thumbnail(path)
            jpeg = _square_jpeg(raw) if raw else None
            if ext == ".mp3":
                embed_audio_metadata(path, ent, jpeg)
            elif ext == ".m4a":
                embed_m4a_metadata(path, ent, jpeg)
            else:
                embed_flac_metadata(path, ent, jpeg)
            _remove_sidecar_thumbs(path)
            progress({"event": "pp", "name": "tag+art", "path": path})
            if jpeg is None:
                progress({"event": "warn", "message": "앨범아트를 가져오지 못했습니다"})
        except Cancelled:
            raise
        except Exception:
            pass  # tagging must never fail the download


def _sidecar_thumbnail(media_path: str) -> Optional[bytes]:
    """Read the thumbnail yt-dlp's writethumbnail saved beside the file
    (same basename, image ext). Returns bytes or None."""
    stem = os.path.splitext(media_path)[0]
    for ext in (".webp", ".jpg", ".jpeg", ".png"):
        p = stem + ext
        try:
            if os.path.exists(p):
                with open(p, "rb") as f:
                    return f.read()
        except OSError:
            pass
    return None


def _remove_sidecar_thumbs(media_path: str) -> None:
    stem = os.path.splitext(media_path)[0]
    for ext in (".webp", ".jpg", ".jpeg", ".png"):
        try:
            os.remove(stem + ext)
        except OSError:
            pass


def _embed_video_covers(info: dict, progress: ProgressCb, cancel: threading.Event, client: yt_dlp.YoutubeDL) -> None:
    """Attach square-cropped thumbnail as MP4 cover art (attached_pic) so
    players show it as the poster during playback too."""
    import subprocess
    import tempfile

    for ent, path in _final_files(info):
        if cancel.is_set():
            raise Cancelled()
        if not path.lower().endswith(".mp4") or not os.path.exists(path):
            continue
        try:
            raw = _fetch_thumbnail(ent, client) or _sidecar_thumbnail(path)
            jpeg = _square_jpeg(raw) if raw else None
            _remove_sidecar_thumbs(path)
            if not jpeg:
                continue
            fd, jpg = tempfile.mkstemp(suffix=".jpg")
            with os.fdopen(fd, "wb") as f:
                f.write(jpeg)
            tmp = path + ".cov.mp4"
            rc = subprocess.run(
                [_FFMPEG_EXE, "-y", "-i", path, "-i", jpg,
                 "-map", "0", "-map", "1", "-c", "copy",
                 "-disposition:v:1", "attached_pic", tmp],
                capture_output=True,
            ).returncode
            os.unlink(jpg)
            if rc == 0 and os.path.exists(tmp):
                os.replace(tmp, path)
                progress({"event": "pp", "name": "cover", "path": path})
            else:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        except Cancelled:
            raise
        except Exception:
            pass  # cover must never fail the download

# ---------------------------------------------------------------------------
# Album art: fetch thumbnail -> center-crop to square -> embed via mutagen.
# ---------------------------------------------------------------------------


def _square_jpeg(img_bytes: bytes, size: int = 1280) -> Optional[bytes]:
    """Letterbox-strip → center-crop to a square → JPEG.
    YouTube hq/sddefault thumbnails bake black bars into the image; a naive
    square crop keeps them, so scan for near-black top/bottom rows first."""
    import io

    from PIL import Image

    try:
        img = Image.open(io.BytesIO(img_bytes))
        img.load()
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        elif img.mode == "L":
            img = img.convert("RGB")

        # ---- letterbox / pillarbox detection ----
        W, H = img.size
        gw = 160
        gh = max(1, int(H * gw / W))
        gray = img.convert("L").resize((gw, gh), Image.BILINEAR)
        px = list(gray.getdata())
        row_mean = [sum(px[r * gw : (r + 1) * gw]) / gw for r in range(gh)]
        col_mean = [sum(px[c::gw]) / gh for c in range(gw)] if gh else []
        THRESH = 16  # near-black

        top = 0
        while top < gh and row_mean[top] < THRESH:
            top += 1
        bot = gh
        while bot > top and row_mean[bot - 1] < THRESH:
            bot -= 1
        left = 0
        while left < gw and col_mean[left] < THRESH:
            left += 1
        right = gw
        while right > left and col_mean[right - 1] < THRESH:
            right -= 1

        # only crop bars >3% of that dimension — avoids eating legit dark content
        y0 = int(top / gh * H) if top > gh * 0.03 else 0
        y1 = int(bot / gh * H) if (gh - bot) > gh * 0.03 else H
        x0 = int(left / gw * W) if left > gw * 0.03 else 0
        x1 = int(right / gw * W) if (gw - right) > gw * 0.03 else W
        if y1 - y0 < H * 0.4:  # never crop below 40% height — pathological
            y0, y1 = 0, H
        if x1 - x0 < W * 0.4:
            x0, x1 = 0, W
        if (x0, y0, x1, y1) != (0, 0, W, H):
            img = img.crop((x0, y0, x1, y1))

        # ---- center square crop ----
        w, h = img.size
        side = min(w, h)
        left, top = (w - side) // 2, (h - side) // 2
        img = img.crop((left, top, left + side, top + side))
        if side > size:
            img = img.resize((size, size), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=92)
        return buf.getvalue()
    except Exception:
        return None


def embed_audio_metadata(mp3_path: str, info: dict, cover_jpeg: Optional[bytes]) -> None:
    """Write ID3 title/artist/album + square cover art into an mp3."""
    from mutagen.id3 import APIC, ID3, ID3NoHeaderError, TALB, TDRC, TIT2, TPE1
    from mutagen.id3 import ID3TimeStamp
    from mutagen.mp3 import MP3

    try:
        audio = MP3(mp3_path)
    except Exception:
        return
    try:
        tags = audio.tags
        if tags is None:
            raise ID3NoHeaderError()
    except ID3NoHeaderError:
        audio.add_tags()
        tags = audio.tags
    title = info.get("track") or info.get("title")
    artist = (
        info.get("artist")
        or info.get("creator")
        or info.get("uploader")
        or info.get("channel")
    )
    album = info.get("album") or info.get("playlist") or info.get("playlist_title")
    if title:
        tags.delall("TIT2")
        tags.add(TIT2(encoding=3, text=[str(title)]))
    if artist:
        tags.delall("TPE1")
        tags.add(TPE1(encoding=3, text=[str(artist)]))
    if album:
        tags.delall("TALB")
        tags.add(TALB(encoding=3, text=[str(album)]))
    upload_date = str(info.get("upload_date") or "")  # 'YYYYMMDD'
    if len(upload_date) == 8:
        tags.delall("TDRC")
        tags.add(
            TDRC(
                encoding=3,
                text=[ID3TimeStamp(f"{upload_date[:4]}-{upload_date[4:6]}-{upload_date[6:]}")],
            )
        )
    if cover_jpeg:
        tags.delall("APIC")
        tags.add(
            APIC(
                encoding=3,
                mime="image/jpeg",
                type=3,  # cover (front)
                desc="Cover",
                data=cover_jpeg,
            )
        )
    try:
        tags.save(mp3_path, v2_version=3)
    except Exception:
        pass


def _meta(info: dict):
    """Shared title/artist/album/date extraction."""
    title = info.get("track") or info.get("title")
    artist = (
        info.get("artist")
        or info.get("creator")
        or info.get("uploader")
        or info.get("channel")
    )
    album = info.get("album") or info.get("playlist") or info.get("playlist_title")
    date = str(info.get("upload_date") or "")  # 'YYYYMMDD'
    date = f"{date[:4]}-{date[4:6]}-{date[6:]}" if len(date) == 8 else None
    return title, artist, album, date


def embed_m4a_metadata(path: str, info: dict, cover_jpeg: Optional[bytes]) -> None:
    """MP4 atoms: ©nam/©ART/©alb/©day + covr artwork."""
    from mutagen.mp4 import MP4, MP4Cover

    audio = MP4(path)
    title, artist, album, date = _meta(info)
    if title:
        audio["©nam"] = [title]
    if artist:
        audio["©ART"] = [artist]
        audio["aART"] = [artist]
    if album:
        audio["©alb"] = [album]
    if date:
        audio["©day"] = [date]
    if cover_jpeg:
        audio["covr"] = [MP4Cover(cover_jpeg, imageformat=MP4Cover.FORMAT_JPEG)]
    audio.save()


def embed_flac_metadata(path: str, info: dict, cover_jpeg: Optional[bytes]) -> None:
    """Vorbis comments + Picture block."""
    from mutagen.flac import FLAC, Picture

    audio = FLAC(path)
    title, artist, album, date = _meta(info)
    if title:
        audio["title"] = title
    if artist:
        audio["artist"] = artist
    if album:
        audio["album"] = album
    if date:
        audio["date"] = date
    if cover_jpeg:
        from io import BytesIO

        from PIL import Image

        pic = Picture()
        pic.type = 3
        pic.mime = "image/jpeg"
        pic.desc = "Cover"
        pic.data = cover_jpeg
        try:
            with Image.open(BytesIO(cover_jpeg)) as im:
                pic.width, pic.height = im.size
        except Exception:
            pass
        audio.clear_pictures()
        audio.add_picture(pic)
    audio.save()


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
            info, archive_skipped = _try_download(
                job, progress, [progress_hook], [pp_hook], cancel, tempdir
            )
            if archive_skipped and not any(_final_files(info)):
                if cancel.is_set():
                    raise Cancelled()
                progress({"event": "skipped", "message": f"이미 저장한 {job.output_format.upper()} 형식이에요. 필요하면 다시 받을 수 있어요."})
                return
            if not info:
                raise RuntimeError("다운로드할 항목을 가져오지 못했어요.")
            if info:
                # Artwork requests must use the same route as the media download.
                options = _ydl_opts(job)
                options["socket_timeout"] = 20
                with yt_dlp.YoutubeDL(options) as client:
                    title = info.get("title") or info.get("id") or ""
                    if title:
                        progress({
                            "event": "title",
                            "title": title,
                            "thumb_data": _fetch_thumbnail(info, client),
                        })
                    if job.mode == "audio":
                        _tag_audio_files(info, progress, cancel, client)
                    else:
                        _embed_video_covers(info, progress, cancel, client)
            if cancel.is_set():
                raise Cancelled()
        result = result_location(job.outdir, _final_files(info), job.playlist or info.get("entries") is not None)
        progress({"event": "done", **result})
    except Cancelled:
        progress({"event": "cancelled"})
    except Exception as e:  # noqa: BLE001 - surface message to UI
        if cancel.is_set():
            progress({"event": "cancelled"})
        else:
            progress({"event": "error", "message": str(e)})
