"""Real local downloads: output formats must coexist and keep separate history."""
import collections
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import functools
import hashlib
import http.server
import os
from io import BytesIO
from pathlib import Path
import subprocess
import shutil
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from mutagen.flac import FLAC
from mutagen.id3 import APIC, ID3
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4Cover
from PIL import Image
from yt_dlp import YoutubeDL

from dawn.artwork import select_cover
from dawn.downloader import DownloadJob, _FFMPEG_EXE, run_job


class DownloadFormatsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source_tmp = tempfile.TemporaryDirectory(prefix="dawn-format-source-")
        source = Path(cls.source_tmp.name)
        subprocess.run([
            _FFMPEG_EXE, "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=12",
            "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1",
            "-c:v", "libx264", "-c:a", "aac", "-movflags", "+faststart",
            str(source / "sample.mp4"),
        ], check=True)
        Image.new("RGB", (320, 180), "#EAC674").save(source / "cover.jpg")
        # A real, tagged audio source: its front cover is better than the page's poster.
        subprocess.run([
            _FFMPEG_EXE, "-hide_banner", "-loglevel", "error", "-i", str(source / "sample.mp4"),
            "-vn", "-c:a", "libmp3lame", str(source / "record.mp3"),
        ], check=True)
        front = BytesIO()
        Image.new("RGB", (1600, 1600), "#638AAE").save(front, "JPEG", quality=96)
        cls.front = front.getvalue()
        tags = ID3(source / "record.mp3")
        tags.add(APIC(mime="image/jpeg", type=4, desc="Back", data=(source / "cover.jpg").read_bytes()))
        tags.add(APIC(mime="image/jpeg", type=3, desc="Front", data=cls.front))
        tags.save(source / "record.mp3")
        (source / "record.html").write_text(
            '<html><head><title>Record</title></head><body>'
            '<video src="record.mp3" poster="cover.jpg"></video></body></html>', encoding="utf-8",
        )
        (source / "mixed.html").write_text(
            '<html><head><title>Mixed album</title></head><body>'
            '<video src="record.mp3"></video><video src="sample.mp4" poster="cover.jpg"></video>'
            '</body></html>', encoding="utf-8",
        )
        (source / "truncated.jpg").write_bytes(cls.front[:1024])
        Image.new("RGB", (16, 12), "#808080").save(source / "placeholder.jpg")
        Image.new("RGB", (256, 256), "#5B986F").save(source / "protected.jpg")
        cls.protected = (source / "protected.jpg").read_bytes()
        Image.new("RGB", (1850, 1700), "#88B07B").save(source / "large.jpg", progressive=True)
        (source / "watch.html").write_text(
            '<html><head><title>Sample</title></head><body>'
            '<video src="sample.mp4" poster="cover.jpg"></video></body></html>',
            encoding="utf-8",
        )
        (source / "lessons.html").write_text(
            '<html><head><title>Lesson collection</title></head><body>'
            '<video src="sample.mp4?part=1"></video><video src="sample.mp4?part=2"></video></body></html>',
            encoding="utf-8",
        )
        cls.requests = collections.Counter()
        class Handler(http.server.SimpleHTTPRequestHandler):
            def do_GET(self):
                cls.requests[self.path] += 1
                if self.path == "/protected.jpg" and self.headers.get("X-Art-Token") != "album":
                    self.send_error(403)
                    return
                super().do_GET()
            def log_message(self, *args):
                pass
        cls.server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), functools.partial(Handler, directory=str(source))
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        cls.source_tmp.cleanup()

    def setUp(self):
        self.output_tmp = tempfile.TemporaryDirectory(prefix="dawn-format-output-")
        self.addCleanup(self.output_tmp.cleanup)
        self.output = Path(self.output_tmp.name)
        self.job = DownloadJob(
            url=self.base_url + "/sample.mp4", outdir=str(self.output), proxy=""
        )
        self.requests.clear()

    def download(self, job, terminal="done"):
        events = []
        run_job(job, events.append, threading.Event())
        self.assertEqual(events[-1]["event"], terminal, events[-1])
        return events

    def assert_video(self, path):
        subprocess.run([
            _FFMPEG_EXE, "-v", "error", "-i", str(path), "-map", "0:v:0",
            "-frames:v", "1", "-f", "null", "-",
        ], check=True, capture_output=True)

    def test_audio_then_video_ignores_ambiguous_legacy_history(self):
        (self.output / ".dawn-archive.txt").write_text("generic sample\n")
        self.download(replace(self.job, mode="audio", quality="0"))
        audio = self.output / "sample.mp3"
        before = hashlib.sha256(audio.read_bytes()).digest()
        self.download(self.job)
        self.assert_video(self.output / "sample.mp4")
        self.assertEqual(hashlib.sha256(audio.read_bytes()).digest(), before)

    def test_audio_conversion_preserves_previously_saved_video(self):
        video_result = self.download(self.job)[-1]
        video = self.output / "sample.mp4"
        self.assertEqual((video_result["result_kind"], video_result["result_path"]), ("file", str(video)))
        before = hashlib.sha256(video.read_bytes()).digest()
        for codec in ("mp3", "m4a", "flac"):
            with self.subTest(codec=codec):
                result = self.download(replace(self.job, mode="audio", audio_codec=codec, quality="0"))[-1]
                actual = self.output / f"sample.{codec}"
                self.assertTrue(actual.is_file())
                self.assertEqual((result["result_kind"], result["result_path"]), ("file", str(actual)))
                self.assertEqual(hashlib.sha256(video.read_bytes()).digest(), before)

    def test_audio_and_video_can_download_concurrently(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.download, job) for job in (
                self.job, replace(self.job, mode="audio", quality="0"),
            )]
            for future in futures:
                future.result()
        self.assert_video(self.output / "sample.mp4")
        self.assertGreater(MP3(self.output / "sample.mp3").info.length, 0.5)
        self.assertFalse(any(path.is_dir() for path in self.output.iterdir()))

    def test_same_format_reports_skip_and_explicit_redownload_fetches_media(self):
        audio = replace(self.job, mode="audio", quality="0")
        self.download(audio)
        skipped = self.download(audio, terminal="skipped")[-1]
        self.assertNotIn("result_path", skipped)
        before = self.requests["/sample.mp4"]
        self.download(replace(audio, dedup=False))
        self.assertGreater(self.requests["/sample.mp4"], before)
        self.assertGreater(MP3(self.output / "sample.mp3").info.length, 0.5)

    def test_failed_and_cancelled_replacement_preserve_the_last_good_file(self):
        source = Path(self.source_tmp.name)
        with tempfile.TemporaryDirectory(dir=source) as folder:
            media = Path(folder) / "song.mp4"
            shutil.copyfile(source / "sample.mp4", media)
            job = replace(self.job, mode="audio", quality="0", url=f"{self.base_url}/{media.parent.name}/song.mp4")
            target = Path(self.download(job)[-1]["result_path"])
            original = target.read_bytes()
            redo = replace(job, dedup=False)
            cancel, events = threading.Event(), []

            def interrupt(event):
                events.append(event)
                if event.get("phase") == "postprocess":
                    cancel.set()

            run_job(redo, interrupt, cancel)
            self.assertEqual(events[-1]["event"], "cancelled")
            self.assertEqual(target.read_bytes(), original)
            media.write_bytes(b"not a playable recording")
            self.download(redo, terminal="error")
            self.assertEqual(target.read_bytes(), original)
            shutil.copyfile(source / "sample.mp4", media)
            self.assertEqual(self.download(redo)[-1]["result_path"], str(target))
            self.assertEqual(list(self.output.glob("*.mp3")), [target])

    def test_replacing_a_download_with_my_own_file_revokes_overwrite_permission(self):
        saved = Path(self.download(self.job)[-1]["result_path"])
        edited = b"user version with new tags"
        saved.write_bytes(edited)
        job = replace(self.job, dedup=False)
        replacement = Path(self.download(job)[-1]["result_path"])
        self.assertNotEqual(saved, replacement)
        self.assertEqual(saved.read_bytes(), edited)
        self.assert_video(replacement)
        self.assertEqual(self.download(job)[-1]["result_path"], str(replacement))
        self.assertEqual(saved.read_bytes(), edited)

    def test_different_sources_with_the_same_name_keep_their_own_output(self):
        source = Path(self.source_tmp.name)
        occupant = self.output / "same.mp3"
        occupant.write_bytes(b"my unrelated original")
        with tempfile.TemporaryDirectory(dir=source) as folder:
            root = Path(folder)
            (root / "one").mkdir()
            (root / "two").mkdir()
            shutil.copyfile(source / "record.mp3", root / "one/same.mp3")
            subprocess.run([_FFMPEG_EXE, "-v", "error", "-i", str(source / "record.mp3"), "-t", "0.3",
                            "-vn", "-c:a", "libmp3lame", str(root / "two/same.mp3")], check=True)
            jobs = [replace(self.job, mode="audio", quality="0", url=f"{self.base_url}/{root.name}/{sub}/same.mp3")
                    for sub in ("one", "two")]
            with ThreadPoolExecutor(max_workers=2) as pool:
                paths = [Path(events[-1]["result_path"]) for events in pool.map(self.download, jobs)]
            self.assertNotEqual(paths[0], paths[1])
            self.assertGreater(MP3(paths[0]).info.length, .9)
            self.assertLess(MP3(paths[1]).info.length, .45)
            before = paths[0].read_bytes()
            for job in jobs:
                self.download(job, terminal="skipped")
            self.assertEqual(self.download(replace(jobs[1], dedup=False))[-1]["result_path"], str(paths[1]))
            self.assertEqual(paths[0].read_bytes(), before)
            self.assertEqual(occupant.read_bytes(), b"my unrelated original")

    def test_whole_track_and_each_clip_have_independent_files_and_history(self):
        job = replace(self.job, mode="audio", quality="0")
        full = Path(self.download(job)[-1]["result_path"])
        original = full.read_bytes()
        paths = {full}
        for section, duration in (((.15, .50), .35), ((.25, None), .75)):
            clipped = replace(job, section=section)
            path = Path(self.download(clipped)[-1]["result_path"])
            self.assertNotIn(path, paths)
            self.assertAlmostEqual(MP3(path).info.length, duration, delta=.10)
            self.download(clipped, terminal="skipped")
            paths.add(path)
        self.download(job, terminal="skipped")
        self.assertEqual(full.read_bytes(), original)

    def test_clip_captions_are_trimmed_and_timed_from_the_saved_start(self):
        with tempfile.TemporaryDirectory(dir=self.source_tmp.name) as folder:
            root = Path(folder)
            (root / "sub.vtt").write_text("WEBVTT\n\n00:00:00.000 --> 00:00:00.100\nBefore\n\n"
                                         "00:00:00.150 --> 00:00:00.400\nLeft\n\n"
                                         "00:00:00.500 --> 00:00:00.950\nRight\n", encoding="utf-8")
            (root / "clip.html").write_text('<html><video src="/sample.mp4">'
                                           '<track srclang="en" src="sub.vtt"></video></html>')
            job = replace(self.job, url=f"{self.base_url}/{root.name}/clip.html", subtitles=True)
            for section, end in (((.25, .75), "00,500"), ((.25, None), "00,700")):
                with self.subTest(section=section):
                    media = Path(self.download(replace(job, section=section))[-1]["result_path"])
                    srt = media.with_suffix(".en.srt").read_text(encoding="utf-8")
                    self.assertNotIn("Before", srt)
                    self.assertIn("00:00:00,000 --> 00:00:00,150\nLeft", srt)
                    self.assertIn(f"00:00:00,250 --> 00:00:{end}\nRight", srt)

    def test_cli_clip_needs_no_system_ffmpeg(self):
        with tempfile.TemporaryDirectory() as empty_path:
            cli = subprocess.run(
                [sys.executable, str(Path(__file__).resolve().parents[1] / "main.py"), "--selftest",
                 self.job.url, "--outdir", str(self.output), "--start", "0.25", "--end", "0.75"],
                env={**os.environ, "PATH": empty_path}, capture_output=True, encoding="utf-8", timeout=30,
            )
        self.assertEqual(cli.returncode, 0, cli.stdout + cli.stderr)
        clip, = self.output.glob("*.mp3")
        self.assertAlmostEqual(MP3(clip).info.length, .5, delta=.1)

    def test_empty_clip_fails_without_archiving_or_replacing_media(self):
        job = replace(self.job, mode="audio", section=(5, None))
        for _ in range(2):
            self.download(job, terminal="error")
        self.assertFalse(list(self.output.glob("*.mp3")))
        self.assertFalse(list(self.output.glob(".dawn-archive-*")))

    def test_unavailable_and_partial_playlists_remain_retryable(self):
        source = Path(self.source_tmp.name)
        with tempfile.TemporaryDirectory(dir=source) as folder:
            root = Path(folder)
            (root / "index.html").write_text('<html><title>Clips</title><video src="one.mp4"></video>'
                                           '<video src="two.mp4"></video></html>', encoding="utf-8")
            job = replace(self.job, url=f"{self.base_url}/{root.name}/index.html", playlist=True)
            empty = self.download(job, terminal="error")[-1]
            self.assertNotIn("result_path", empty)
            shutil.copyfile(source / "sample.mp4", root / "one.mp4")
            partial = self.download(job, terminal="error")[-1]
            self.assertEqual(partial["result_kind"], "directory")
            saved = Path(partial["result_path"])
            one, = saved.glob("*.mp4")
            self.assert_video(one)
            before = self.requests[f"/{root.name}/one.mp4"]
            self.download(job, terminal="error")  # One archived, one still missing: not a skip.
            shutil.copyfile(source / "sample.mp4", root / "two.mp4")
            self.assertEqual(self.download(job)[-1]["result_path"], str(saved))
            self.assertEqual(self.requests[f"/{root.name}/one.mp4"], before)
            self.assertEqual(len(list(saved.glob("*.mp4"))), 2)
            self.download(job, terminal="skipped")

    def test_single_stream_downloads_really_produce_mp4(self):
        source = Path(self.source_tmp.name)
        with tempfile.TemporaryDirectory(dir=source) as folder:
            root = Path(folder)
            for name, codecs in (("lossless.mkv", ["-c", "copy"]),
                                 ("legacy.webm", ["-an", "-c:v", "libvpx", "-deadline", "realtime"])):
                with self.subTest(name=name):
                    subprocess.run([_FFMPEG_EXE, "-v", "error", "-i", str(source / "sample.mp4"),
                                    "-t", "0.5", *codecs, str(root / name)], check=True)
                    path = Path(self.download(replace(self.job, url=f"{self.base_url}/{root.name}/{name}"))[-1]["result_path"])
                    self.assertEqual(path.suffix, ".mp4")
                    self.assertEqual(path.read_bytes()[4:8], b"ftyp")
                    self.assert_video(path)

    def test_resolution_limit_does_not_fall_back_to_a_known_larger_stream(self):
        with tempfile.TemporaryDirectory(dir=self.source_tmp.name) as folder:
            root = Path(folder)
            (root / "res.html").write_text('<html><video><source src="/sample.mp4?high" label="1080p">'
                                           '<source src="/sample.mp4?low" label="720p"></video></html>')
            job = replace(self.job, url=f"{self.base_url}/{root.name}/res.html", quality="480")
            self.download(job, terminal="error")
            self.assertEqual(self.requests["/sample.mp4?high"], 0)
            result = self.download(replace(job, quality="720"))[-1]
            self.assert_video(result["result_path"])
            self.assertGreater(self.requests["/sample.mp4?low"], 0)
            self.assertEqual(self.requests["/sample.mp4?high"], 0)

    def test_requested_caption_languages_and_missing_caption_fallback(self):
        source = Path(self.source_tmp.name)
        with tempfile.TemporaryDirectory(dir=source) as folder:
            root = Path(folder)
            for lang in ("ko", "en-US", "ja"):
                (root / f"{lang}.vtt").write_text(f"WEBVTT\n\n00:00:00.000 --> 00:00:00.600\n{lang}\n", encoding="utf-8")
            tracks = "".join(f'<track kind="subtitles" srclang="{lang}" src="{lang}.vtt">' for lang in ("ko", "en-US", "ja"))
            (root / "sub.html").write_text(f'<html><video src="/sample.mp4">{tracks}</video></html>')
            job = replace(self.job, url=f"{self.base_url}/{root.name}/sub.html", subtitles=True)
            media = Path(self.download(job)[-1]["result_path"])
            for lang in ("ko", "en-US"):
                self.assertIn(lang, media.with_suffix(f".{lang}.srt").read_text(encoding="utf-8"))
            self.assertEqual(self.requests[f"/{root.name}/ja.vtt"], 0)
            (root / "ko.vtt").unlink()
            edited = media.with_suffix(".en-US.srt")
            edited.write_text("my corrections", encoding="utf-8")
            result = self.download(replace(job, dedup=False))[-1]
            self.assertIn("자막", result["message"])
            self.assertEqual(result["result_path"], str(media))
            self.assertEqual(edited.read_text(encoding="utf-8"), "my corrections")

    def test_downloaded_cover_is_reused_for_preview_and_audio_tags(self):
        self.download(replace(self.job, url=self.base_url + "/watch.html", mode="audio", quality="0"))
        self.assertEqual(self.requests["/cover.jpg"], 1)
        audio = MP3(next(self.output.glob("*.mp3")))
        self.assertEqual(audio.tags.getall("APIC")[0].mime, "image/jpeg")
        with Image.open(BytesIO(audio.tags.getall("APIC")[0].data)) as image:
            self.assertEqual(image.size, (180, 180))  # Cropped, not upscaled.

    def test_converted_audio_keeps_the_original_front_cover(self):
        for codec in ("mp3", "m4a", "flac"):
            with self.subTest(codec=codec):
                result = self.download(replace(self.job, url=self.base_url + "/record.html",
                                               mode="audio", audio_codec=codec, quality="0"))[-1]
                path = Path(result["result_path"])
                self.assertEqual(path.suffix, "." + codec)
                if codec == "mp3":
                    audio = MP3(path)
                    self.assertEqual(audio.tags.version[:2], (2, 3))
                    front, = (pic for pic in audio.tags.getall("APIC") if pic.type == 3)
                    self.assertEqual((front.type, front.mime), (3, "image/jpeg"))
                    data = front.data
                elif codec == "m4a":
                    audio = MP4(path)
                    front, = audio["covr"]
                    self.assertEqual(front.imageformat, MP4Cover.FORMAT_JPEG)
                    data = front
                else:
                    audio = FLAC(path)
                    front, = audio.pictures
                    self.assertEqual((front.type, front.mime, front.depth), (3, "image/jpeg", 24))
                    self.assertEqual((front.width, front.height), (1600, 1600))
                    data = front.data
                self.assertGreater(audio.info.length, 0.5)
                self.assertEqual(hashlib.sha256(data).digest(), hashlib.sha256(self.front).digest())
                self.assertNotIn("앨범아트", result.get("message", ""))

    def test_missing_cover_warns_without_using_or_deleting_sibling_image(self):
        sibling = self.output / "sample.jpg"
        sibling.write_bytes(self.front)
        events = self.download(replace(self.job, mode="audio", quality="0"))
        audio = MP3(events[-1]["result_path"])
        self.assertGreater(audio.info.length, 0.5)
        self.assertFalse(audio.tags.getall("APIC"))
        self.assertIn("앨범아트", events[-1]["message"])
        self.assertTrue(any(e["event"] == "warn" and e.get("message") for e in events))
        self.assertNotIn("tag+art", [e.get("name") for e in events if e["event"] == "pp"])
        self.assertEqual(hashlib.sha256(sibling.read_bytes()).digest(), hashlib.sha256(self.front).digest())

    def test_tag_write_error_warns_without_losing_audio_or_claiming_success(self):
        # File permissions do not deterministically deny a write on every platform.
        with patch.object(ID3, "save", side_effect=OSError("art write denied")):
            events = self.download(replace(self.job, url=self.base_url + "/watch.html",
                                           mode="audio", quality="0"))
        audio = MP3(events[-1]["result_path"])
        self.assertGreater(audio.info.length, 0.5)
        self.assertFalse(audio.tags and audio.tags.getall("APIC"))
        self.assertIn("앨범아트", events[-1]["message"])
        self.assertTrue(any(e["event"] == "warn" and "art write denied" in e["message"] for e in events))
        self.assertNotIn("tag+art", [e.get("name") for e in events if e["event"] == "pp"])

    def test_preferred_thumbnail_falls_back_on_actual_response_and_dimensions(self):
        with YoutubeDL({"quiet": True, "proxy": ""}) as client:
            for path in ("missing.jpg", "truncated.jpg", "placeholder.jpg"):
                with self.subTest(preferred=path):
                    info = {"thumbnails": [
                        {"url": self.base_url + "/protected.jpg", "width": 256, "height": 256,
                         "http_headers": {"X-Art-Token": "album"}},
                        {"url": self.base_url + "/" + path, "width": 1920, "height": 1080},
                    ]}
                    cover = select_cover(info, client, threading.Event())
                    self.assertIsNotNone(cover)
                    self.assertEqual(cover.edge, 256)
                    self.assertEqual(cover.jpeg, self.protected)

    def test_better_online_cover_replaces_embedded_and_becomes_baseline_jpeg(self):
        info = {"thumbnail": self.base_url + "/large.jpg"}
        with YoutubeDL({"quiet": True, "proxy": ""}) as client:
            cover = select_cover(info, client, threading.Event(),
                                 original_path=Path(self.source_tmp.name) / "record.mp3")
        self.assertIsNotNone(cover)
        with Image.open(BytesIO(cover.jpeg)) as image:
            self.assertEqual((image.format, image.mode, image.size), ("JPEG", "RGB", (1700, 1700)))
            self.assertFalse(image.info.get("progression"))

    def test_large_master_is_not_resized_until_conversion_is_needed(self):
        source = Path(self.source_tmp.name)
        with tempfile.TemporaryDirectory(dir=source) as tmp, Image.new("RGB", (4200, 4200), "#597194") as master:
            folder = Path(tmp)
            master.save(folder / "master.jpg", quality=96)
            master.save(folder / "web.png")
            for name, edge in (("master.jpg", 4200), ("web.png", 4096)):
                with self.subTest(name=name):
                    (folder / "track.html").write_text(
                        f'<html><body><video src="../sample.mp4" poster="{name}"></video></body></html>',
                        encoding="utf-8")
                    events = self.download(replace(self.job, mode="audio", quality="0", dedup=False,
                                                   url=f"{self.base_url}/{folder.name}/track.html"))
                    pic, = MP3(events[-1]["result_path"]).tags.getall("APIC")
                    with Image.open(BytesIO(pic.data)) as saved:
                        self.assertEqual((saved.format, saved.size), ("JPEG", (edge, edge)))
                    if name == "master.jpg":
                        self.assertEqual(pic.data, (folder / name).read_bytes())

    def test_video_cover_remains_a_playable_attached_picture(self):
        events = self.download(replace(self.job, url=self.base_url + "/watch.html"))
        path = events[-1]["result_path"]
        self.assert_video(path)
        picture = subprocess.run([
            _FFMPEG_EXE, "-v", "error", "-i", path, "-map", "0:v:1", "-c", "copy",
            "-frames:v", "1", "-f", "image2pipe", "-",
        ], check=True, capture_output=True).stdout
        self.assertEqual(picture, MP4(path)["covr"][0])
        with Image.open(BytesIO(picture)) as cover:
            self.assertEqual(cover.size, (180, 180))

    def test_playlist_audio_uses_each_entries_own_cover(self):
        result = self.download(replace(self.job, url=self.base_url + "/mixed.html",
                                       playlist=True, mode="audio", quality="0"))[-1]
        first, second = sorted(Path(result["result_path"]).glob("*.mp3"))
        first_pic, = (pic for pic in MP3(first).tags.getall("APIC") if pic.type == 3)
        self.assertEqual(hashlib.sha256(first_pic.data).digest(), hashlib.sha256(self.front).digest())
        second_pic, = MP3(second).tags.getall("APIC")
        with Image.open(BytesIO(second_pic.data)) as image:
            self.assertEqual(image.size, (180, 180))

    def test_playlist_reveals_actual_directory_instead_of_first_video(self):
        result = self.download(replace(self.job, url=self.base_url + "/lessons.html", playlist=True, dedup=False))[-1]
        files = list(self.output.rglob("*.mp4"))
        self.assertEqual(len(files), 2)
        self.assertNotEqual(files[0].parent, self.output)
        self.assertEqual({str(path.parent) for path in files}, {result["result_path"]})
        self.assertEqual(result["result_kind"], "directory")

    def test_cli_download_succeeds_with_legacy_console_encoding(self):
        result = subprocess.run(
            [sys.executable, str(Path(__file__).resolve().parents[1] / "main.py"),
             "--selftest", self.job.url],
            env={**os.environ, "PYTHONIOENCODING": "cp1252"},
            capture_output=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
