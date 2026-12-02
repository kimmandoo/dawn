"""Canonical time ranges shared by the queue, filenames and download archive."""
import math
from itertools import groupby
import re


def parse_section(start, end):
    def seconds(text):
        text = text.strip()
        if not text:
            return None
        if not re.fullmatch(r'(?:[0-9]+:){0,2}[0-9]+(?:\.[0-9]+)?', text):
            raise ValueError('시간은 초, 분:초 또는 시:분:초로 입력하세요.')
        parts = [float(field) for field in text.split(':')]
        if any(field >= 60 for field in parts[1:]):
            raise ValueError('콜론 뒤의 분과 초는 60보다 작아야 해요.')
        value = 0.
        for field in parts:
            value = value * 60 + field
        return value

    return normalized_section((seconds(start) or 0, seconds(end)))


def normalized_section(section):
    if section is None:
        return None
    start, end = section
    if not math.isfinite(start) or start < 0 or (end is not None and (not math.isfinite(end) or end <= start)):
        raise ValueError('시작은 0초 이상, 끝은 시작보다 뒤여야 해요.')
    return (start, end) if start or end is not None else None


def range_key(section):
    if not section:
        return ''
    start, end = section
    return f'{str(start).removesuffix(".0")}-{str(end).removesuffix(".0") if end is not None else "end"}'


_CLOCK = r'(\d{2,}):(\d{2}):(\d{2})[,.](\d{3})'
_CUE = re.compile(rf'{_CLOCK}\s*-->\s*{_CLOCK}(.*)')


def clip_srt(source, output, section):
    """Clamp complete cues and rebase their millisecond timestamps to the clip."""
    def milliseconds(fields):
        h, m, s, ms = map(int, fields)
        return ((h * 60 + m) * 60 + s) * 1000 + ms

    def clock(value):
        s, ms = divmod(value, 1000)
        m, s = divmod(s, 60)
        h, m = divmod(m, 60)
        return f'{h:02}:{m:02}:{s:02},{ms:03}'

    start = round(section[0] * 1000)
    end = round(section[1] * 1000) if section[1] is not None else None
    count = 0
    with source.open(encoding='utf-8-sig') as src, output.open('w', encoding='utf-8') as dst:
        for content, lines in groupby(src, lambda line: bool(line.strip())):
            if not content:
                continue
            line = next(lines).strip()
            timing = next(lines, '').strip() if line.isdecimal() else line
            match = _CUE.fullmatch(timing)
            if not match:
                raise ValueError('자막 시간 형식을 읽을 수 없어요.')
            fields = match.groups()
            first = max(start, milliseconds(fields[:4]))
            last = milliseconds(fields[4:8])
            if end is not None:
                last = min(last, end)
            if first < last:
                count += 1
                dst.write(f'{count}\n{clock(first - start)} --> {clock(last - start)}{fields[8]}\n')
                for text in lines:
                    dst.write(text.rstrip('\n') + '\n')
                dst.write('\n')
    return count
