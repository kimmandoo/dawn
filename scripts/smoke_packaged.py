#!/usr/bin/env python3
"""Verify local audio conversion and embedded artwork in the standalone app."""
import argparse
import functools
import http.server
from io import BytesIO
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
from urllib.parse import urlsplit
import wave

from imageio_ffmpeg import get_ffmpeg_exe
from mutagen.flac import FLAC
from mutagen.id3 import PictureType
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4Cover
from PIL import Image


COVER_SIZE = (1600, 1600)
COVER_COLOR = (22, 191, 146)
AUDIO_FORMATS = ("mp3", "m4a", "flac")


def _verify_audio(path: Path) -> None:
    if path.suffix == ".m4a":
        audio = MP4(path)
        # covr has no picture type: its first image is the displayed cover.
        covers = audio.tags.get("covr", []) if audio.tags else []
        if not covers or covers[0].imageformat != MP4Cover.FORMAT_JPEG:
            raise ValueError(f"{path}: expected JPEG in first covr atom")
        data = covers[0]
    else:
        if path.suffix == ".mp3":
            audio = MP3(path)
            pictures = audio.tags.getall("APIC") if audio.tags else []
        else:
            audio = FLAC(path)
            pictures = audio.pictures
        front = [p for p in pictures if p.type == PictureType.COVER_FRONT]
        if len(front) != 1 or front[0].mime != "image/jpeg":
            raise ValueError(f"{path}: expected one JPEG front cover")
        data = front[0].data

    if audio.info.length < 1:
        raise ValueError(f"{path}: expected at least one second of audio")
    # Independent demuxer: a JPEG-looking tag alone doesn't prove a player can see it.
    stream = subprocess.run([
        get_ffmpeg_exe(), "-v", "error", "-i", str(path), "-map", "0:v:0", "-c", "copy",
        "-frames:v", "1", "-f", "image2pipe", "-",
    ], check=True, capture_output=True, timeout=10).stdout
    if stream != data:
        raise ValueError(f"{path}: FFmpeg and the container tag disagree on the attached picture")
    with Image.open(BytesIO(data)) as cover:
        if (cover.format, cover.mode, cover.size) != ("JPEG", "RGB", COVER_SIZE):
            raise ValueError(f"{path}: unexpected cover {cover.format} {cover.mode} {cover.size}")
        if cover.info.get("progressive"):
            raise ValueError(f"{path}: expected a baseline JPEG")
        pixel = cover.getpixel((COVER_SIZE[0] // 2, COVER_SIZE[1] // 2))
        if max(abs(a - b) for a, b in zip(pixel, COVER_COLOR)) > 5:
            raise ValueError(f"{path}: cover pixel {pixel} does not match the WebP poster")


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.reconfigure(encoding="utf-8", line_buffering=True)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dpi-bypass", action="store_true")
    parser.add_argument("--source", action="store_true", help="Run main.py instead of a built executable")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    if sys.platform == "win32":
        executable = root / "dist" / "Dawn.exe"
    elif sys.platform == "darwin":
        executable = root / "dist" / "Dawn.app" / "Contents" / "MacOS" / "Dawn"
    else:
        executable = root / "dist" / "Dawn"

    class MediaHandler(http.server.SimpleHTTPRequestHandler):
        def translate_path(self, path):
            # Proxied HTTP may use absolute-form request targets (RFC 9112).
            return super().translate_path(urlsplit(path).path)

        def log_message(self, *args):
            pass

    with tempfile.TemporaryDirectory(prefix="dawn-package-smoke-") as directory:
        # Run the release executable with no adjacent files or checkout as cwd.
        workdir = Path(directory) / "standalone"
        workdir.mkdir()
        if not args.source and sys.platform == "win32":
            executable = Path(shutil.copy2(executable, workdir))
        fixture = Path(directory) / "fixture"
        fixture.mkdir()
        outdir = Path(directory) / "음악 다운로드"
        with Image.new("RGB", COVER_SIZE, COVER_COLOR) as poster:
            poster.save(fixture / "poster.webp", lossless=True)
        (fixture / "watch.html").write_text(
            '<html><head><title>Cover smoke</title></head><body>'
            '<video src="sample.wav" poster="poster.webp"></video></body></html>',
            encoding="utf-8",
        )
        with wave.open(str(fixture / "sample.wav"), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(44100)
            audio.writeframes(b"\0\0" * 88200)
        server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), functools.partial(MediaHandler, directory=str(fixture))
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            command = [sys.executable, str(root / "main.py")] if args.source else [str(executable)]
            command += ["--selftest", f"http://127.0.0.1:{server.server_port}/watch.html", "--outdir", str(outdir)]
            if args.dpi_bypass:
                command.append("--dpi-bypass")
            result = subprocess.run([*command, "--formats", *AUDIO_FORMATS], cwd=workdir, timeout=120, stdout=sys.stdout, stderr=sys.stderr)
            if result.returncode:
                print(f"Download failed with exit code {result.returncode}", file=sys.stderr)
                return 1
            for codec in AUDIO_FORMATS:
                paths = list(outdir.glob(f"*.{codec}"))
                if len(paths) != 1:
                    raise ValueError(f"Expected one .{codec} in {outdir}, found {paths}")
                _verify_audio(paths[0])
            whole, = outdir.glob("*.mp3")
            original = whole.read_bytes()
            for section, expected in ((["--start", "1.25"], .75), (["--start", "1.25", "--end", "1.75"], .5)):
                existing = set(outdir.glob("*.mp3"))
                subprocess.run([*command, *section], cwd=workdir, timeout=90, check=True)
                clip, = set(outdir.glob("*.mp3")) - existing
                duration = MP3(clip).info.length
                if abs(duration - expected) > .1 or whole.read_bytes() != original:
                    raise ValueError(f"Clip duration is {duration:.3f}s (expected ~{expected}s), or the original changed")
            print("Verified bounded/open-ended clip durations and original file preservation")
            print(("Source" if args.source else "Packaged") + " MP3/M4A/FLAC audio and cover verification passed"
                  + (" with DPI bypass" if args.dpi_bypass else ""))
            return 0
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    raise SystemExit(main())
