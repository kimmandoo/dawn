import os
import sys


def _selftest(url: str, dpi_bypass: bool = False) -> int:
    """Headless download verification for CI / packaged builds."""
    from pathlib import Path
    import subprocess
    import tempfile
    import threading

    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.reconfigure(encoding="utf-8", line_buffering=True)

    from dawn.downloader import DownloadJob, _FFMPEG_EXE, _js_runtimes, run_job

    if getattr(sys, "frozen", False):
        # A CI runner's PATH must not mask a missing runtime in the standalone app.
        bundle = Path(sys._MEIPASS).resolve()
        if sys.platform == "darwin":
            bundle = bundle.parent  # Contents/{Frameworks,Resources} are cross-linked.
        deno = _js_runtimes()["deno"].get("path")
        for name, path in (("Deno", deno), ("FFmpeg", _FFMPEG_EXE)):
            if not path or not Path(path).is_file() or not Path(path).resolve().is_relative_to(bundle):
                print(f"[selftest] {name} is missing from the bundle", file=sys.stderr)
                return 1
        subprocess.run([deno, "--version"], check=True, capture_output=True, timeout=15)

    outdir = tempfile.mkdtemp(prefix="dawn-selftest-")
    job = DownloadJob(url=url, mode="audio", quality="192", outdir=outdir, dpi_bypass=dpi_bypass)
    last = {}

    def cb(d):
        last.update(d)
        if d.get("event") != "progress":
            print("[selftest]", {key: value for key, value in d.items() if key != "thumb_data"})

    run_job(job, cb, threading.Event())
    ok = last.get("event") == "done"
    files = os.listdir(outdir)
    mp3s = [f for f in files if f.endswith(".mp3")]
    print("[selftest] result:", "OK" if ok else "FAIL", "| mp3:", mp3s)
    return 0 if ok and mp3s else 1


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--selftest":
        raise SystemExit(_selftest(sys.argv[2], dpi_bypass="--dpi-bypass" in sys.argv[3:]))

    from dawn.app import main

    sys.exit(main())
