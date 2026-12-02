"""Edge cases for optional artwork and retained container metadata."""
import http.server
from io import BytesIO
from pathlib import Path
import struct
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
import zlib

from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3
from mutagen.mp4 import MP4, MP4Cover
from PIL import Image
from yt_dlp import YoutubeDL

from dawn.artwork import Cover, select_cover, write_audio_tags
from dawn.downloader import _FFMPEG_EXE


def image_bytes(edge, color, fmt="JPEG"):
    out = BytesIO()
    with Image.new("RGB", (edge, edge), color) as image:
        image.save(out, fmt)
    return out.getvalue()


class ArtworkEdgesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def embedded(self, images):
        # Reading APIC frames does not require opening or synthesizing MPEG audio.
        tags = ID3()
        for desc, kind, data in images:
            mime = "image/jpeg" if data.startswith(b"\xff\xd8") else "image/png"
            tags.add(APIC(desc=desc, type=kind, mime=mime, data=data))
        path = self.folder / "source.mp3"
        tags.save(path)
        return select_cover({}, None, threading.Event(), original_path=path)

    def test_malformed_trailing_png_metadata_falls_back_to_next_picture(self):
        png = image_bytes(80, "red", "PNG")
        # A truncated ICC profile chunk *after* IDAT: the image opens but fails
        # when Pillow finishes decoding and reads the missing compression method.
        chunk = struct.pack(">I4sI", 0, b"iCCP", zlib.crc32(b"iCCP"))
        broken = png[:-12] + chunk + png[-12:]
        good = image_bytes(20, "blue")
        cover = self.embedded([("Front", 3, broken), ("Album", 0, good)])
        self.assertEqual(cover, Cover(20, good))

    def test_bitmap_budget_skips_oversized_png_but_keeps_native_jpeg(self):
        png = image_bytes(64, "white", "PNG")
        native = image_bytes(40, "red")
        with patch("dawn.artwork._MAX_DECODE_PIXELS", 32 * 32):
            cover = self.embedded([("Front", 3, png), ("Album", 0, native)])
        self.assertEqual(cover, Cover(40, native))

    def test_oriented_cover_is_tagged_upright(self):
        out = BytesIO()
        with Image.new("RGB", (40, 40), "blue") as img:
            img.paste("red", (0, 0, 20, 40))
            exif = Image.Exif()
            exif[274] = 6  # Display by rotating clockwise: left red becomes top red.
            img.save(out, "JPEG", exif=exif)
        cover = self.embedded([("Front", 3, out.getvalue())])
        with Image.open(BytesIO(cover.jpeg)) as saved:
            self.assertEqual(saved.size, (40, 40))
            self.assertEqual(saved.getexif().get(274, 1), 1)
            r, _, b = saved.getpixel((20, 5))
            self.assertGreater(r, b)
            r, _, b = saved.getpixel((20, 35))
            self.assertGreater(b, r)

    def serve(self, files):
        paths = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                paths.append(self.path)
                data = files.get(self.path)
                if data is None:
                    self.send_error(404)
                    return
                if self.headers.get("If-None-Match") == '"cover"':
                    self.send_response(304)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}", paths

    def test_unusable_dimension_hint_does_not_hide_real_cover(self):
        good = image_bytes(48, "blue")
        base, _ = self.serve({"/front": good, "/small": image_bytes(16, "red")})
        info = {"thumbnails": [
            {"url": base + "/front", "width": "unknown", "height": 48},
            {"url": base + "/small", "width": 16, "height": 16},
        ]}
        with YoutubeDL({"quiet": True, "proxy": ""}) as client:
            cover = select_cover(info, client, threading.Event())
        self.assertEqual(cover, Cover(48, good))

    def test_thumbnail_with_cache_validator_still_obtains_image_body(self):
        good = image_bytes(32, "red")
        base, _ = self.serve({"/front": good})
        info = {"thumbnails": [{"url": base + "/front", "http_headers": {"If-None-Match": '"cover"'}}]}
        with YoutubeDL({"quiet": True, "proxy": ""}) as client:
            self.assertEqual(select_cover(info, client, threading.Event()), Cover(32, good))

    def test_expired_fetch_budget_keeps_best_thumbnail(self):
        small = image_bytes(24, "red")
        base, paths = self.serve({"/small": small, "/late": image_bytes(48, "blue")})
        # Equal (unknown) sizes are tried in reverse extractor order. Advance a
        # local clock after the first response instead of sleeping in this test.
        info = {"thumbnails": [{"url": base + "/late"}, {"url": base + "/small"}]}
        with YoutubeDL({"quiet": True, "proxy": ""}) as client, patch(
                "dawn.artwork.monotonic", side_effect=lambda: 1000 * len(paths)):
            cover = select_cover(info, client, threading.Event())
        self.assertEqual(cover, Cover(24, small))
        self.assertEqual(paths, ["/small"])

    def audio_file(self, ext):
        path = self.folder / ("record." + ext)
        subprocess.run([_FFMPEG_EXE, "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                        "sine=frequency=220:duration=0.12", str(path)], check=True)
        return path

    def test_explicit_nonfront_art_survives_front_replacement(self):
        back = image_bytes(18, "green")
        old_front = image_bytes(20, "blue")
        front = Cover(24, image_bytes(24, "red"))
        for ext in ("mp3", "flac"):
            with self.subTest(ext=ext):
                path = self.audio_file(ext)
                if ext == "mp3":
                    tags = ID3(path)
                    # An undescribed back conflicts with the default front APIC key.
                    tags.add(APIC(desc="", type=4, mime="image/jpeg", data=back))
                    tags.add(APIC(desc="Original", type=3, mime="image/jpeg", data=old_front))
                    tags.save(path)
                else:
                    audio = FLAC(path)
                    for kind, data in ((4, back), (3, old_front)):
                        pic = Picture()
                        pic.type, pic.data, pic.mime = kind, data, "image/jpeg"
                        audio.add_picture(pic)
                    audio.save()
                write_audio_tags(path, {}, front)
                pictures = ID3(path).getall("APIC") if ext == "mp3" else FLAC(path).pictures
                self.assertCountEqual([(p.type, p.data) for p in pictures], [(4, back), (3, front.jpeg)])

    def test_m4a_retains_album_credit_and_secondary_image(self):
        path = self.audio_file("m4a")
        audio = MP4(path)
        audio["aART"] = ["Various Artists"]
        artwork = [image_bytes(20, "red"), image_bytes(12, "blue", "PNG")]
        audio["covr"] = [MP4Cover(artwork[0]), MP4Cover(artwork[1], imageformat=MP4Cover.FORMAT_PNG)]
        audio.save()
        front = Cover(24, image_bytes(24, "green"))
        write_audio_tags(path, {"artist": "Soloist"}, front)
        audio = MP4(path)
        self.assertEqual(audio["©ART"], ["Soloist"])
        self.assertEqual(audio["aART"], ["Various Artists"])
        self.assertEqual(audio["covr"], [front.jpeg, artwork[1]])
        self.assertEqual(audio["covr"][1].imageformat, MP4Cover.FORMAT_PNG)
