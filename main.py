import sys


def _selftest(argv: list[str]) -> int:
    """Headless download verification for CI / packaged builds."""
    import argparse
    from contextlib import nullcontext
    from pathlib import Path
    import subprocess
    import tempfile
    import threading

    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.reconfigure(encoding="utf-8", line_buffering=True)

    parser = argparse.ArgumentParser(prog="Dawn --selftest", description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--dpi-bypass", action="store_true")
    parser.add_argument("--outdir")
    parser.add_argument("--start", default="")
    parser.add_argument("--end", default="")
    parser.add_argument("--formats", nargs="+", choices=("mp3", "m4a", "flac"), default=["mp3"])
    args = parser.parse_args(argv)

    from dawn.downloader import DownloadJob, _FFMPEG_EXE, _js_runtimes, run_job
    from dawn.sections import parse_section

    try:
        section = parse_section(args.start, args.end)
    except ValueError as exc:
        parser.error(str(exc))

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

    destination = nullcontext(args.outdir) if args.outdir else tempfile.TemporaryDirectory(prefix="dawn-selftest-")
    with destination as outdir:
        for codec in args.formats:
            job = DownloadJob(url=args.url, mode="audio", audio_codec=codec, quality="192",
                              outdir=outdir, section=section, dpi_bypass=args.dpi_bypass)
            result = {}

            def cb(d):
                nonlocal result
                result = d
                if d.get("event") != "progress":
                    print("[selftest]", {key: value for key, value in d.items() if key != "thumb_data"})

            run_job(job, cb, threading.Event())
            path = Path(result.get("result_path", ""))
            ok = (result.get("event") == "done" and result.get("result_kind") == "file"
                  and path.suffix == f".{codec}" and path.resolve().is_relative_to(Path(outdir).resolve())
                  and path.is_file() and path.stat().st_size > 0)
            print(f"[selftest] {codec}: {'OK' if ok else 'FAIL'} | {path}")
            if not ok:
                return 1
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--selftest"]:
        raise SystemExit(_selftest(sys.argv[2:]))

    from dawn.app import main

    sys.exit(main())
