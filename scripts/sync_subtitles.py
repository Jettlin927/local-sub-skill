from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import median
import unicodedata

from local_translation import Cue, _format_srt_ms, _parse_srt_ms, parse_subtitles, strip_vtt_tags, write_srt


def timestamp(value: str) -> int:
    ms = _parse_srt_ms(value)
    if int(value.split(":")[1]) >= 60 or int(value.split(":")[2][:2]) >= 60:
        raise ValueError(f"Invalid timestamp: {value}")
    return ms


def interval(cue: Cue) -> tuple[int, int, str]:
    fields = cue.timing.split(maxsplit=3)
    start, end = timestamp(fields[0]), timestamp(fields[2])
    if end <= start:
        raise ValueError(f"Nonpositive duration at cue {cue.index}")
    return start, end, " " + fields[3] if len(fields) == 4 else ""


def unique_lines(cues: list[Cue]) -> dict[str, int]:
    starts: dict[str, int] = {}
    repeated: set[str] = set()
    for cue in cues:
        start, _, _ = interval(cue)
        for line in strip_vtt_tags(cue.text).splitlines():
            text = unicodedata.normalize("NFKC", line).casefold()
            key = "".join(char for char in text if char.isalnum())
            if len(key) < 4:
                continue
            if key in starts:
                repeated.add(key)
            starts[key] = start
    return {key: value for key, value in starts.items() if key not in repeated}


def match_starts(source: list[Cue], reference: list[Cue]) -> list[tuple[int, int]]:
    left, right = unique_lines(source), unique_lines(reference)
    pairs = {(left[key], right[key]) for key in left.keys() & right.keys()}
    return sorted(pairs)


def fit(pairs: list[tuple[int, int]]) -> tuple[float, float, list[tuple[int, int]]]:
    if len(pairs) < 3:
        raise ValueError("Need at least three unique matching dialogue lines")
    # Bound the quadratic slope sample while scoring every matched cue.
    sample = pairs if len(pairs) <= 101 else [pairs[i * (len(pairs) - 1) // 100] for i in range(101)]
    slopes = [(v - y) / (u - x) for i, (x, y) in enumerate(sample) for u, v in sample[i + 1:] if u > x]
    if not slopes:
        raise ValueError("Matching lines have no time span")
    rate = median(slopes)
    offset = median(y - rate * x for x, y in pairs)
    inliers = [(x, y) for x, y in pairs if abs(rate * x + offset - y) <= 250]
    if len({x for x, _ in inliers}) < 3 or len(inliers) * 3 < len(pairs) * 2:
        raise ValueError("No consistent timing match within 250 ms for two thirds of the lines")
    x_mean = sum(x for x, _ in inliers) / len(inliers)
    y_mean = sum(y for _, y in inliers) / len(inliers)
    covariance = sum((x - x_mean) * (y - y_mean) for x, y in inliers)
    rate = covariance / sum((x - x_mean) ** 2 for x, _ in inliers)
    return rate, y_mean - rate * x_mean, inliers


def synchronize(cues: list[Cue], rate: float, offset: float) -> list[Cue]:
    if rate <= 0:
        raise ValueError("Subtitle and reference times must increase together")
    result = []
    for cue in cues:
        start, end, settings = interval(cue)
        first = max(0, round(rate * start + offset))
        last = max(first + 1, round(rate * end + offset))
        timing = f"{_format_srt_ms(first)} --> {_format_srt_ms(last)}{settings}"
        result.append(Cue(cue.index, timing, cue.text))
    return result


def anchor_pair(value: str) -> tuple[int, int]:
    source, sep, target = value.partition("=")
    if not sep:
        raise ValueError("Expected --anchor HH:MM:SS.mmm=HH:MM:SS.mmm")
    return timestamp(source.strip()), timestamp(target.strip())


def main() -> None:
    parser = argparse.ArgumentParser(description="Correct subtitle offset and clock drift offline.")
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--reference", type=Path, help="Timed subtitles sharing dialogue with the input")
    mode.add_argument("--anchor", action="append", metavar="FROM=TO",
                      help="One timestamp pair for offset, two for drift. Use HH:MM:SS.mmm=HH:MM:SS.mmm")
    args = parser.parse_args()
    try:
        if args.output.suffix.lower() != ".srt":
            raise ValueError("Output must be an .srt file")
        inputs = [args.source, args.reference] if args.reference else [args.source]
        if any(args.output.resolve() == path.resolve() for path in inputs):
            raise ValueError("Output must be different from both inputs")
        source = parse_subtitles(args.source)
        if args.reference:
            pairs = match_starts(source, parse_subtitles(args.reference))
            rate, offset, inliers = fit(pairs)
        else:
            if len(args.anchor) > 2:
                raise ValueError("Use one or two --anchor pairs")
            pairs = inliers = sorted(anchor_pair(pair) for pair in args.anchor)
            x, y = pairs[0]
            rate = 1.0
            if len(pairs) == 2:
                u, v = pairs[1]
                if u == x:
                    raise ValueError("Source anchors must have different timestamps")
                rate = (v - y) / (u - x)
            offset = y - rate * x
        aligned = synchronize(source, rate, offset)
        errors = [abs(max(0, round(rate * x + offset)) - y) for x, y in inliers]
        write_srt(args.output, aligned)
        print(json.dumps({
            "cues": len(aligned), "matched": len(pairs), "inliers": len(inliers),
            "rate": round(rate, 9), "offset_ms": round(offset),
            "median_error_ms": median(errors), "max_error_ms": max(errors),
        }))
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
