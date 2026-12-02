"""Resolve a real cover, normalize it once, and write native audio-container tags."""
from dataclasses import dataclass
from io import BytesIO
import os
import re
import struct
from time import monotonic

from mutagen import MutagenError
from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3, TALB, TDRC, TIT2, TPE1
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4Cover
from mutagen.wave import WAVE
from PIL import Image, ImageOps
from yt_dlp.networking import Request
from yt_dlp.networking.exceptions import HTTPError, RequestError

_RENDER_EDGE = 4096
_MAX_DOWNLOAD = 32 << 20
# The compressed byte limit alone doesn't bound the bitmap allocated by Pillow.
_MAX_DECODE_PIXELS = 32 << 20
_FETCH_BUDGET = 12
# A FLAC PICTURE block (including its header fields) has a 24-bit length.
_MAX_JPEG = (1 << 24) - 1024


@dataclass(frozen=True, slots=True)
class Cover:
    edge: int
    jpeg: bytes


def _embedded(path):
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext in ('.mp4', '.m4a', '.m4v', '.mov'):
            return _best_images(MP4(path).get('covr', ()))
        if ext in ('.wav', '.wave'):
            tags = WAVE(path).tags
            pictures = tags.getall('APIC') if tags else ()
        elif ext == '.mp3':
            pictures = ID3(path).getall('APIC')
        elif ext == '.flac':
            pictures = FLAC(path).pictures
        else:
            return None
        for kind in (3, 0):  # Front cover before unspecified artwork; never relabel a back cover.
            cover = _best_images(p.data for p in pictures if p.type == kind)
            if cover:
                return cover
    except (OSError, MutagenError):
        pass  # Some sources have no readable tags; try the extractor's artwork.
    return None


def _square_box(img):
    w, h = img.size
    # Preserve deliberately square compositions, including dark album borders.
    if w == h:
        return 0, 0, w, h
    scale = min(1., 160 / max(w, h))
    gw, gh = max(1, round(w * scale)), max(1, round(h * scale))
    px = img.resize((gw, gh), Image.Resampling.BILINEAR).convert('L').tobytes()

    def bounds(length, pixels, threshold):
        lo, hi = 0, length
        while lo < hi and sum(pixels(lo)) < threshold:
            lo += 1
        while hi > lo and sum(pixels(hi - 1)) < threshold:
            hi -= 1
        if hi - lo < length * .4:
            return 0, length
        return (lo if lo > length * .03 else 0), (hi if length - hi > length * .03 else length)

    left, right = bounds(gw, lambda x: px[x::gw], 16 * gh)
    top, bottom = bounds(gh, lambda y: px[y * gw:(y + 1) * gw], 16 * gw)
    left, right = left * w // gw, right * w // gw
    top, bottom = top * h // gh, bottom * h // gh
    side = min(right - left, bottom - top)
    x, y = (left + right - side) // 2, (top + bottom - side) // 2
    return x, y, x + side, y + side


def _prepared(raw, better_than):
    if not raw or len(raw) > _MAX_DOWNLOAD:
        return None
    try:
        with Image.open(BytesIO(raw)) as original:
            w, h = original.size
            if min(w, h) <= better_than:
                return None
            if (original.format == 'JPEG' and original.mode == 'RGB' and w == h
                    and not original.info.get('progression') and len(raw) <= _MAX_JPEG
                    and original.getexif().get(274, 1) == 1):
                # Validate even passthrough images, without allocating the full bitmap.
                original.draft('RGB', (128, 128))
                original.load()
                return Cover(w, raw)
            if min(w, h, _RENDER_EDGE) <= better_than or w * h > _MAX_DECODE_PIXELS:
                return None
            oriented = original.getexif().get(274, 1) != 1
            original.load()
            img = ImageOps.exif_transpose(original) if oriented else original
            box = _square_box(img)
            edge = min(box[2] - box[0], _RENDER_EDGE)
            if edge <= better_than:
                return None
            if img.mode != 'RGB':
                img = img.convert('RGB')
            if img.size != (edge, edge):
                img = img.resize((edge, edge), Image.Resampling.LANCZOS, box=box)
            dst = BytesIO()
            img.save(dst, 'JPEG', quality=95, subsampling=0)
            while dst.tell() > _MAX_JPEG:
                # High-entropy artwork can exceed the FLAC block size even at 4K.
                edge = int(edge * (_MAX_JPEG / dst.tell()) ** .5 * .97)
                if edge <= better_than:
                    return None
                img = img.resize((edge, edge), Image.Resampling.LANCZOS)
                dst.seek(0)
                dst.truncate()
                img.save(dst, 'JPEG', quality=95, subsampling=0)
            return Cover(edge, dst.getvalue())
    except (OSError, ValueError, SyntaxError, EOFError, IndexError, TypeError,
            struct.error, Image.DecompressionBombError):
        return None


def _best_images(images):
    best = None
    for raw in images:
        candidate = _prepared(raw, best.edge if best else 0)
        if candidate:
            best = candidate
    return best


def _edge(t):
    w, h = t.get('width'), t.get('height')
    return min(w, h) if isinstance(w, int) and isinstance(h, int) and w > 0 and h > 0 else 0


def select_cover(info, client, cancel, *, original_path=None):
    """Compare the usable square pixels, not the resolution claimed by a CDN."""
    best = _embedded(original_path) if original_path else None
    # yt-dlp lists equal-resolution candidates in increasing preference order.
    candidates = list(reversed(info.get('thumbnails') or ()))
    supplied = {t.get('url') for t in candidates}
    primary = info.get('thumbnail')
    if primary and primary not in supplied:
        candidates.append({'url': primary})
    vid = info.get('id') or ''
    if (info.get('extractor_key') or '').lower() == 'youtube' and re.fullmatch(r'[A-Za-z0-9_-]{11}', vid):
        url = f'https://i.ytimg.com/vi/{vid}/maxresdefault.jpg'
        if url != primary and url not in supplied:
            candidates.append({'url': url, 'width': 1280, 'height': 720})
    # Let the shared cookie jar scope credentials. Referer and UA can also
    # be set on the entry rather than on the individual thumbnail.
    headers = {k: v for k, v in (info.get('http_headers') or {}).items()
               if k.lower() in ('referer', 'origin', 'user-agent', 'accept-language')}
    seen = set()
    candidates.sort(key=_edge, reverse=True)
    deadline = monotonic() + _FETCH_BUDGET
    for t in candidates:
        if cancel.is_set():
            break
        url = t.get('url')
        if not url or url in seen or (best and 0 < _edge(t) <= best.edge):
            continue
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        seen.add(url)
        try:
            # We have no cached body to use if a conditional GET returns 304.
            thumbnail_headers = {k: v for k, v in (t.get('http_headers') or {}).items()
                                 if k.lower() not in ('if-none-match', 'if-modified-since')}
            req = Request(url, headers={**headers, **thumbnail_headers},
                          extensions={'timeout': min(4, remaining)})
            with client.urlopen(req) as response:
                raw = response.read(_MAX_DOWNLOAD + 1)
        except HTTPError as exc:
            exc.close()
            continue
        except (RequestError, OSError):
            continue
        candidate = _prepared(raw, best.edge if best else 0)
        if candidate:
            best = candidate
    return best


def set_mp4_cover(audio, cover):
    # MP4 lists the primary cover first and has no APIC-style picture roles.
    secondary = (p for p in audio.get('covr', ())[1:] if p != cover.jpeg)
    audio['covr'] = [MP4Cover(cover.jpeg, imageformat=MP4Cover.FORMAT_JPEG), *secondary]


def write_audio_tags(path, info, cover):
    """Raise on write errors: a successful audio conversion does not prove art was saved."""
    title = info.get('track') or info.get('title')
    artist = info.get('artist') or info.get('creator') or info.get('uploader') or info.get('channel')
    album = info.get('album') or info.get('playlist_title') or info.get('playlist')
    date = str(info.get('upload_date') or '')
    date = f'{date[:4]}-{date[4:6]}-{date[6:]}' if len(date) == 8 and date.isdigit() else None
    ext = os.path.splitext(path)[1].lower()
    if ext == '.mp3':
        audio = MP3(path)
        if audio.tags is None:
            audio.add_tags()
        tags = audio.tags
        for frame, value in ((TIT2, title), (TPE1, artist), (TALB, album), (TDRC, date)):
            if value:
                tags.add(frame(encoding=1, text=[str(value)]))
        if cover:
            for picture in tags.getall('APIC'):
                if picture.type == 3:
                    del tags[picture.HashKey]
            # ID3 keys APIC frames by description, not by picture type.
            desc = ''
            if 'APIC:' in tags:
                desc = 'Front cover'
                while 'APIC:' + desc in tags:
                    desc += ' '
            tags.add(APIC(encoding=0, mime='image/jpeg', type=3, desc=desc, data=cover.jpeg))
        tags.update_to_v23()
        tags.save(path, v2_version=3)
        return
    if ext == '.m4a':
        audio = MP4(path)
        album_artist = info.get('album_artist') or (artist if 'aART' not in audio else None)
        fields = (('©nam', title), ('©ART', artist), ('aART', album_artist), ('©alb', album), ('©day', date))
        if cover:
            set_mp4_cover(audio, cover)
    elif ext == '.flac':
        audio = FLAC(path)
        fields = (('title', title), ('artist', artist), ('album', album), ('date', date))
        if cover:
            pic = Picture()
            pic.type, pic.mime = 3, 'image/jpeg'
            pic.width = pic.height = cover.edge
            pic.depth, pic.data = 24, cover.jpeg
            secondary = [p for p in audio.pictures if p.type != 3]
            audio.clear_pictures()
            audio.add_picture(pic)
            for p in secondary:
                audio.add_picture(p)
    else:
        raise ValueError(f'Unsupported audio container: {ext}')
    for key, value in fields:
        if value:
            audio[key] = [str(value)]
    audio.save()
