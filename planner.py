#!/usr/bin/env python3
"""Plan YouTube chapters and vertical short-form clips from podcast transcripts.

Standard library only. Scores are transparent editorial heuristics, not measured
audience retention.
"""
from __future__ import annotations

import argparse
import io
import csv
import html
import json
import math
import re
import shlex
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

__version__ = "1.0.0"

TS = r"(?:\d{1,3}:)?\d{1,2}:\d{2}(?:[.,]\d{1,3})?"
STOPWORDS = set("""
a about above after again against all also am an and any are as at be because been
before being below between both but by can could did do does doing down during each
few for from further had has have having he her here hers him his how i if in into is
it its just let let's lets me more most my no nor not now of off on once only or other
our ours out over own really same she should so some such than that the their theirs
them then there these they this those through to too under until up very was we were
what when where which while who whom why will with would you your yours i'm it's
that's we're you're don't doesn't isn't can't won't i've we've I'll you're actually
welcome everyone today thanks thank okay ok yeah um uh think know like go going get
got make one two want talk talking next move moving topic first second finally
""".split())

TRANSITIONS = (
    "let's move on", "let us move", "moving on", "move on to", "next topic",
    "next question", "let's talk about", "now let's", "turning to", "another topic",
    "on a different", "switching gears", "to wrap up", "in conclusion",
    "before we finish", "let's get started", "the next thing", "finally,",
    "let's discuss", "coming back to",
)
HOOKS = (
    "secret", "mistake", "mistakes", "never", "truth", "here's why", "here is why",
    "imagine", "surprising", "surprised", "nobody", "most people", "stop",
    "biggest", "learned", "lesson", "how to", "the problem", "changed everything",
    "what if", "don't", "avoid", "discover", "actually works", "the reason",
    "you should", "key", "best way", "worst",
)
QUESTION_START = re.compile(
    r"^(what|why|how|when|where|who|which|did|do|does|can|could|would|is|are|have|should)\b",
    re.I,
)


class PlannerError(ValueError):
    """Invalid input or configuration."""


@dataclass
class Segment:
    start: float
    end: float
    text: str
    speaker: str = ""

    @property
    def duration(self) -> float:
        return self.end - self.start


def parse_time(value: object) -> float:
    if isinstance(value, bool):
        raise PlannerError(f"Invalid timestamp: {value!r}")
    if isinstance(value, (int, float)):
        result = float(value)
    elif isinstance(value, str):
        value = value.strip()
        if re.fullmatch(r"\d+(?:\.\d+)?", value):
            result = float(value)
        elif re.fullmatch(r"\d+(?::\d{1,2}){1,2}(?:[.,]\d{1,3})?", value):
            parts = value.replace(",", ".").split(":")
            numbers = [float(p) for p in parts]
            if any(n >= 60 for n in numbers[1:]):
                raise PlannerError(f"Invalid timestamp: {value!r}")
            result = 0.0
            for n in numbers:
                result = result * 60 + n
        else:
            raise PlannerError(f"Invalid timestamp: {value!r}")
    else:
        raise PlannerError(f"Invalid timestamp: {value!r}")
    if not math.isfinite(result) or result < 0:
        raise PlannerError(f"Invalid timestamp: {value!r}")
    return result


def clean_text(text: str) -> tuple[str, str]:
    voice = re.search(r"<v(?:\.[^\s>]+)?\s+([^>]+)>", text)
    speaker = html.unescape(voice.group(1)).strip() if voice else ""
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"\{\\[^}]*\}", "", text)
    text = " ".join(html.unescape(text).split())
    if not speaker:
        match = re.match(r"^([A-Z][\w .'-]{0,30}):\s+(.+)$", text)
        if match:
            speaker, text = match.group(1).strip(), match.group(2)
    return text, speaker


def estimated_duration(text: str) -> float:
    return max(2.0, len(text.split()) / 2.5)


def parse_subtitles(content: str, webvtt: bool = False) -> list[Segment]:
    blocks = re.split(r"\n\s*\n", content.strip()) if content.strip() else []
    segments: list[Segment] = []
    for number, block in enumerate(blocks, 1):
        lines = block.splitlines()
        if webvtt and (
            (number == 1 and (lines[0] == "WEBVTT" or lines[0].startswith(("WEBVTT ", "WEBVTT\t"))))
            or re.match(r"^(NOTE|STYLE|REGION)(?:\s|$)", lines[0])
        ):
            if not (number == 1 and lines[0].startswith("WEBVTT") and any("-->" in l for l in lines)):
                continue
        timing = next((i for i, line in enumerate(lines) if "-->" in line), None)
        if timing is None:
            raise PlannerError(f"Subtitle block {number} has no timestamp: {lines[0][:80]}")
        match = re.fullmatch(rf"\s*({TS})\s*-->\s*({TS})(?:\s+.*)?", lines[timing])
        if not match:
            raise PlannerError(f"Invalid subtitle timing in block {number}: {lines[timing]}")
        text, speaker = clean_text("\n".join(lines[timing + 1:]))
        start, end = parse_time(match.group(1)), parse_time(match.group(2))
        if end <= start:
            raise PlannerError(f"Subtitle block {number} must end after it starts")
        if text:
            segments.append(Segment(start, end, text, speaker))
    return segments


def parse_json(content: str) -> list[Segment]:
    try:
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        raise PlannerError(f"Invalid JSON: {exc}") from exc
    if isinstance(data, dict):
        data = data.get("segments")
    if not isinstance(data, list):
        raise PlannerError("JSON must be a list of segments or an object with a 'segments' list")
    segments = []
    for i, item in enumerate(data, 1):
        if not isinstance(item, dict) or not all(k in item for k in ("start", "end", "text")):
            raise PlannerError(f"JSON segment {i} needs start, end and text")
        if not isinstance(item["text"], str):
            raise PlannerError(f"JSON segment {i}: text must be a string")
        text, speaker = clean_text(item["text"])
        supplied = item.get("speaker", speaker)
        if supplied is not None and not isinstance(supplied, str):
            raise PlannerError(f"JSON segment {i}: speaker must be a string")
        seg = Segment(parse_time(item["start"]), parse_time(item["end"]), text, supplied or "")
        if seg.end <= seg.start:
            raise PlannerError(f"JSON segment {i} must end after it starts")
        if text:
            segments.append(seg)
    return segments


LINE_RE = re.compile(
    rf"^\s*(?:\[({TS})(?:\s*(?:-->|–|-)\s*({TS}))?\]"
    rf"|({TS})(?:\s*(?:-->|–|-)\s*({TS}))?\s*[-:]?)\s*(.*)$"
)


def parse_transcript(content: str, allow_untimed: bool = False) -> tuple[list[Segment], list[str]]:
    raw: list[list] = []
    timed = False
    for line in content.splitlines():
        if not line.strip():
            continue
        match = LINE_RE.match(line)
        if match:
            timed = True
            start = parse_time(match.group(1) or match.group(3))
            end_raw = match.group(2) or match.group(4)
            raw.append([start, parse_time(end_raw) if end_raw else None, match.group(5)])
        elif timed:
            raw[-1][2] += " " + line.strip()
        else:
            raw.append([None, None, line.strip()])

    warnings: list[str] = []
    if not timed:
        if not allow_untimed:
            raise PlannerError(
                "Transcript has no timestamps. Add timestamps such as [00:01:20], "
                "or use --allow-untimed to estimate timing at 150 words per minute."
            )
        clock = 0.0
        for row in raw:
            row[0] = clock
            clock += estimated_duration(row[2])
            row[1] = clock
        warnings.append("Untimed transcript: timestamps are estimated at 150 words per minute.")
    elif any(row[0] is None for row in raw):
        raise PlannerError("Text before the first transcript timestamp; remove the preamble or add a timestamp")

    raw = [row for row in raw if row[2].strip()]
    segments = []
    for i, (start, end, original) in enumerate(raw):
        text, speaker = clean_text(original)
        if end is None:
            if i + 1 < len(raw):
                end = raw[i + 1][0]
            else:
                end = start + estimated_duration(text)
                warnings.append("Final transcript segment has no end time; its duration is estimated.")
        if end <= start:
            raise PlannerError(f"Transcript segment {i + 1} must end after it starts")
        if text:
            segments.append(Segment(start, end, text, speaker))
    return segments, warnings


def parse_content(content: str, fmt: str, allow_untimed: bool = False) -> tuple[list[Segment], list[str]]:
    content = content.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    warnings: list[str] = []
    if fmt in ("srt", "vtt"):
        if fmt == "vtt" and not re.match(r"^WEBVTT(?:[\s]|$)", content):
            raise PlannerError("WebVTT file must begin with WEBVTT")
        segments = parse_subtitles(content, webvtt=fmt == "vtt")
    elif fmt == "json":
        segments = parse_json(content)
    elif fmt == "txt":
        segments, warnings = parse_transcript(content, allow_untimed)
    else:
        raise PlannerError(f"Unsupported format: {fmt}")
    if not segments:
        raise PlannerError("No transcript segments found")
    for i in range(1, len(segments)):
        if segments[i].start < segments[i - 1].start:
            raise PlannerError(f"Segment {i + 1} starts before the previous segment")
    return segments, warnings


def load_transcript(path: Path, fmt: str | None = None, allow_untimed: bool = False):
    fmt = fmt or path.suffix.lower().lstrip(".")
    try:
        content = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise PlannerError(f"Cannot read {path}: {exc}") from exc
    return parse_content(content, fmt, allow_untimed)


def keywords(text: str) -> list[str]:
    words = re.findall(r"[a-z][a-z'-]*", text.lower())
    result = []
    for word in words:
        word = word.strip("'-")
        if len(word) > 2 and word not in STOPWORDS:
            if len(word) > 4 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
                word = word[:-1]
            if word not in STOPWORDS:
                result.append(word)
    return result


def similarity(a: Counter, b: Counter) -> float:
    if not a or not b:
        return 0.0
    dot = sum(v * b.get(k, 0) for k, v in a.items())
    norm = math.sqrt(sum(v * v for v in a.values()) * sum(v * v for v in b.values()))
    return dot / norm if norm else 0.0


def contains(text: str, phrase: str) -> bool:
    return re.search(r"(?<!\w)" + re.escape(phrase) + (r"(?!\w)" if phrase[-1].isalnum() else ""), text) is not None


def detect_signals(segments: list[Segment], window: int = 3) -> list[dict]:
    bags = [Counter(keywords(s.text)) for s in segments]
    signals = []
    for i, seg in enumerate(segments):
        text = seg.text.lower().replace("’", "'")
        reasons: list[str] = []
        score = 0.0
        hits = [p for p in HOOKS if contains(text, p)]
        if hits:
            score += min(3.0, 1.6 + 0.7 * (len(hits) - 1))
            reasons.append("hook: " + ", ".join(hits[:3]))
        question = "?" in seg.text or bool(QUESTION_START.match(seg.text))
        if question:
            score += 2.0 if "?" in seg.text else 0.8
            reasons.append("question")
        if re.search(r"\b\d+(?:[.,]\d+)?%|\b(?:percent|per cent)\b|[$£€]\d+", text):
            score += 1.0
            reasons.append("specific figure")

        shift = 0.0
        transition = any(contains(text, p) for p in TRANSITIONS)
        if i > 0:
            before: Counter = Counter()
            after: Counter = Counter()
            for bag in bags[max(0, i - window):i]:
                before.update(bag)
            for bag in bags[i:i + window]:
                after.update(bag)
            if before and after:
                shift = 1.0 - similarity(before, after)
            if transition:
                score += 1.2
                reasons.append("explicit topic transition")
            gap = max(0.0, seg.start - max(s.end for s in segments[max(0, i - 3):i]))
            if gap >= 2.0:
                score += 0.4
            else:
                gap = 0.0
            boundary = shift * 2.0 + (3.0 if transition else 0.0)
            boundary += 1.0 if question else 0.0
            boundary += 0.8 if gap else 0.0
            if shift >= 0.85 and len(before) >= 3 and len(after) >= 3 and not transition:
                reasons.append("vocabulary shift")
        else:
            boundary = 0.0
        words = len(seg.text.split())
        if words < 4:
            score -= 1.0
        if re.match(r"^(um|uh|and|but|so yeah)\b", text):
            score -= 0.5
        signals.append({
            "index": i,
            "start": round(seg.start, 3),
            "score": round(score, 3),
            "boundary_score": round(boundary, 3),
            "novelty": round(shift, 3),
            "question": question,
            "topic_shift": bool(i > 0 and (transition or boundary >= 2.7)),
            "reasons": reasons,
        })
    return signals


def shorten(text: str, limit: int = 72) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[:limit - 1].rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:-") + "…"


def chapter_title(segments: list[Segment], number: int) -> str:
    first = segments[0].text.lower()
    if number == 1 and re.search(r"\b(welcome|hello everyone|today we)\b", first):
        return "Introduction"
    if re.match(r"^(to wrap up|in conclusion|before we finish)", first):
        return "Closing thoughts"
    counts = Counter(keywords(" ".join(s.text for s in segments)))
    # Give the opening sentence extra weight because it often introduces the topic.
    for word in set(keywords(segments[0].text)):
        counts[word] += 2
    top = [word for word, _ in counts.most_common(3)]
    if not top:
        return f"Part {number}"
    if len(top) == 1:
        return top[0].capitalize()
    title = ", ".join(top[:-1]) + " and " + top[-1]
    return title[0].upper() + title[1:]


def validate_options(min_clip: float, max_clip: float, max_clips: int,
                     min_chapter: float, max_chapter: float) -> None:
    values = (min_clip, max_clip, min_chapter, max_chapter)
    if any(not math.isfinite(v) or v <= 0 for v in values):
        raise PlannerError("Duration settings must be positive finite numbers")
    if min_clip > max_clip:
        raise PlannerError("--min-clip cannot exceed --max-clip")
    if min_chapter < 10:
        raise PlannerError("--min-chapter must be at least 10 seconds for YouTube")
    if max_chapter < min_chapter:
        raise PlannerError("--max-chapter cannot be smaller than --min-chapter")
    if max_clips < 1:
        raise PlannerError("--max-clips must be at least 1")


def make_chapters(segments: list[Segment], signals: list[dict], duration: float,
                  min_length: float = 45, max_length: float = 180) -> list[dict]:
    # YouTube descriptions use whole seconds; deduplicate boundaries after flooring.
    candidates: dict[int, int] = {}
    for i in range(1, len(segments)):
        t = math.floor(segments[i].start)
        if 0 < t < duration:
            candidates.setdefault(t, i)
    times = sorted(candidates)
    chosen = [0]
    for pos, t in enumerate(times):
        elapsed = t - chosen[-1]
        if elapsed < min_length or duration - t < min_length:
            continue
        signal = signals[candidates[t]]
        if signal["boundary_score"] >= 2.7 and (
            signal["topic_shift"] or elapsed >= min_length * 1.5
        ):
            chosen.append(t)
            continue
        if elapsed >= max_length:
            chosen.append(t)
            continue
        # If the next possible boundary exceeds the maximum, split here if needed.
        later = [n for n in times[pos + 1:] if duration - n >= min_length]
        if duration - chosen[-1] > max_length:
            if later and later[0] - chosen[-1] > max_length:
                chosen.append(t)

    # Add the strongest remaining boundaries when fewer than three chapters exist.
    while len(chosen) < 3:
        valid = [
            t for t in times
            if t not in chosen and duration - t >= min_length
            and all(abs(t - c) >= min_length for c in chosen)
        ]
        if not valid:
            break
        best = max(valid, key=lambda t: (signals[candidates[t]]["boundary_score"], -t))
        chosen = sorted(chosen + [best])

    chapters = []
    for n, start in enumerate(chosen):
        end = chosen[n + 1] if n + 1 < len(chosen) else duration
        first = 0 if n == 0 else candidates[start]
        last = candidates[chosen[n + 1]] if n + 1 < len(chosen) else len(segments)
        part = segments[first:last] or [segments[min(first, len(segments) - 1)]]
        chapters.append({
            "number": n + 1,
            "start": start,
            "end": round(end, 3),
            "timestamp": youtube_time(start),
            "title": chapter_title(part, n + 1),
        })
    return chapters


def youtube_time(seconds: float) -> str:
    total = math.floor(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def srt_time(seconds: float) -> str:
    ms = max(0, round(seconds * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def ffmpeg_args(clip_id: str, start: float, end: float, media: str,
                output_dir: Path, framing: str) -> list[str]:
    if framing == "blur":
        filters = [
            "-filter_complex",
            "[0:v]split=2[bg][fg];"
            "[bg]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=20:5[bgb];"
            "[fg]scale=1080:1920:force_original_aspect_ratio=decrease[fgs];"
            "[bgb][fgs]overlay=(W-w)/2:(H-h)/2,setsar=1[v]",
            "-map", "[v]",
        ]
    else:
        filters = [
            "-vf",
            "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1",
            "-map", "0:v:0",
        ]
    dest = str(output_dir / f"{clip_id}.mp4")
    source = "./" + media if media.startswith("-") else media
    return [
        "ffmpeg", "-hide_banner", "-n",
        "-ss", f"{start:.3f}", "-i", source, "-t", f"{end - start:.3f}",
        *filters, "-map", "0:a:0?",
        "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", dest,
    ]


def make_clips(segments: list[Segment], signals: list[dict], min_clip: float = 20,
               max_clip: float = 60, max_clips: int = 5) -> list[dict]:
    candidates = []
    target = min_clip + (max_clip - min_clip) * 0.4
    for i, first in enumerate(segments):
        end = first.start
        best = None
        best_score = -math.inf
        context = 0.0
        count = 0
        for j in range(i, len(segments)):
            seg = segments[j]
            end = max(end, seg.end)
            length = end - first.start
            if length > max_clip + 1e-9:
                break
            if j > i:
                context += max(0.0, signals[j]["score"])
                count += 1
            if length + 1e-9 < min_clip:
                continue
            complete = bool(re.search(r"[.!?…][\"')\]]?$", seg.text))
            score = signals[i]["score"] + (0.25 * context / count if count else 0)
            score += 0.6 if complete else 0.0
            score -= 0.6 * abs(length - target) / max(max_clip, 1)
            if score > best_score:
                best_score = score
                best = {
                    "start": round(first.start, 3),
                    "end": round(end, 3),
                    "duration": round(end - first.start, 3),
                    "score": round(min(100.0, max(0.0, score / 8.0 * 100)), 1),
                    "title": shorten(first.text),
                    "hook": first.text,
                    "reasons": signals[i]["reasons"] or ["complete narrative window"],
                    "text": " ".join(s.text for s in segments[i:j + 1]),
                    "_raw": score,
                    "_i": i,
                    "_j": j,
                }
        if best:
            candidates.append(best)

    candidates.sort(key=lambda c: (-c["_raw"], c["start"]))
    selected: list[dict] = []
    for candidate in candidates:
        if any(candidate["start"] < c["end"] and c["start"] < candidate["end"] for c in selected):
            continue
        selected.append(candidate)
        if len(selected) >= max_clips:
            break
    for rank, clip in enumerate(selected, 1):
        clip["id"] = f"clip-{rank:02d}"
        clip["rank"] = rank
        for key in ("_raw", "_i", "_j"):
            del clip[key]
    return selected


def clip_subtitles(segments: list[Segment], start: float, end: float) -> str:
    blocks = []
    for seg in segments:
        a, b = max(start, seg.start), min(end, seg.end)
        if b > a:
            blocks.append(f"{len(blocks) + 1}\n{srt_time(a - start)} --> {srt_time(b - start)}\n{seg.text}\n")
    return "\n".join(blocks)


def safe_csv(value: object) -> object:
    if isinstance(value, str) and (
        value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n"))
    ):
        return "'" + value
    return value


def build_plan(segments: list[Segment], output_dir: Path, media: str = "episode.mp4",
               min_clip: float = 20, max_clip: float = 60, max_clips: int = 5,
               min_chapter: float = 45, max_chapter: float = 180,
               framing: str = "crop", warnings: list[str] | None = None) -> dict:
    validate_options(min_clip, max_clip, max_clips, min_chapter, max_chapter)
    if not segments:
        raise PlannerError("No transcript segments found")
    warnings = list(warnings or [])
    duration = max(s.end for s in segments)
    signals = detect_signals(segments)
    chapters = make_chapters(segments, signals, duration, min_chapter, max_chapter)
    ready = (
        len(chapters) >= 3 and chapters[0]["start"] == 0
        and all(c["end"] - c["start"] >= 10 for c in chapters)
    )
    if not ready:
        warnings.append(
            "YouTube needs at least three chapters, starting at 00:00, each at least 10 seconds long. "
            "The generated chapters do not meet these requirements; try a shorter --min-chapter."
        )
    clips = make_clips(segments, signals, min_clip, max_clip, max_clips)
    if not clips:
        warnings.append("No clips fit the requested duration range. Try changing --min-clip or --max-clip.")
    for clip in clips:
        chapter = next(c for c in reversed(chapters) if c["start"] <= clip["start"])
        clip["chapter"] = chapter["number"]
        args = ffmpeg_args(clip["id"], clip["start"], clip["end"], media, output_dir, framing)
        clip["ffmpeg_args"] = args
        clip["ffmpeg_command"] = shlex.join(args)
    return {
        "version": __version__,
        "duration": round(duration, 3),
        "segment_count": len(segments),
        "youtube_chapters_ready": ready,
        "score_note": "Heuristic editorial score (0-100); not a prediction or measurement of audience retention.",
        "chapters": chapters,
        "clips": clips,
        "signals": [s for s in signals if s["score"] > 0 or s["topic_shift"]],
        "warnings": warnings,
    }


def write_plan(plan: dict, segments: list[Segment], output_dir: Path,
               protected: list[Path], force: bool = False) -> list[Path]:
    files: dict[Path, str] = {}
    files[output_dir / "plan.json"] = json.dumps(plan, indent=2, ensure_ascii=False) + "\n"
    files[output_dir / "chapters.txt"] = "".join(
        f"{c['timestamp']} {c['title']}\n" for c in plan["chapters"]
    )
    buffer = io.StringIO(newline="")
    fields = ["id", "rank", "start", "end", "duration", "score", "chapter", "title", "reasons", "text", "ffmpeg_command"]
    writer = csv.DictWriter(buffer, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    for clip in plan["clips"]:
        row = {k: clip[k] for k in fields}
        row["reasons"] = "; ".join(clip["reasons"])
        writer.writerow({k: safe_csv(v) for k, v in row.items()})
    files[output_dir / "cutlist.csv"] = buffer.getvalue()
    script = [
        "#!/usr/bin/env bash",
        "# Generated by podcast-chapter-clip-planner. Review before rendering.",
        "set -euo pipefail",
        "mkdir -p -- " + shlex.quote(str(output_dir)),
    ]
    script.extend(c["ffmpeg_command"] for c in plan["clips"])
    files[output_dir / "render_clips.sh"] = "\n".join(script) + "\n"
    for clip in plan["clips"]:
        files[output_dir / "subtitles" / f"{clip['id']}.srt"] = clip_subtitles(
            segments, clip["start"], clip["end"]
        )

    stale = []
    subtitle_dir = output_dir / "subtitles"
    if subtitle_dir.is_dir():
        stale = [
            p for p in subtitle_dir.glob("clip-*.srt")
            if re.fullmatch(r"clip-\d+\.srt", p.name) and p not in files
        ]
    protected_resolved = {p.resolve() for p in protected}
    for path in [*files, *stale]:
        if path.resolve() in protected_resolved:
            raise PlannerError(f"Refusing to overwrite input or media file: {path}")
        if path.is_symlink():
            raise PlannerError(f"Refusing to write through a symbolic link: {path}")
        if path.exists() and not force:
            raise PlannerError(f"Output already exists: {path}. Use --force to replace generated files.")
        if path.exists() and not path.is_file():
            raise PlannerError(f"Output path is not a file: {path}")
    for path, content in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="")
    for path in stale:
        path.unlink()
    return list(files)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate YouTube chapters and vertical clip cutlists from a podcast transcript."
    )
    parser.add_argument("input", type=Path, help="Input .srt, .vtt, .txt or .json transcript")
    parser.add_argument("-o", "--output", type=Path, default=Path("output"), help="Output directory (default: output)")
    parser.add_argument("--media", default="episode.mp4", help="Source video path used in FFmpeg commands")
    parser.add_argument("--format", choices=["srt", "vtt", "txt", "json"], help="Override input format")
    parser.add_argument("--min-clip", type=float, default=20, help="Minimum clip length in seconds (default: 20)")
    parser.add_argument("--max-clip", type=float, default=60, help="Maximum clip length in seconds (default: 60)")
    parser.add_argument("--max-clips", type=int, default=5, help="Maximum number of clips (default: 5)")
    parser.add_argument("--min-chapter", type=float, default=45, help="Minimum chapter length in seconds (default: 45)")
    parser.add_argument("--max-chapter", type=float, default=180, help="Target maximum chapter length (default: 180)")
    parser.add_argument("--framing", choices=["crop", "blur"], default="crop", help="Vertical framing mode")
    parser.add_argument("--allow-untimed", action="store_true", help="Estimate timestamps for untimed .txt transcripts")
    parser.add_argument("--force", action="store_true", help="Replace existing generated output files")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)
    try:
        segments, warnings = load_transcript(args.input, args.format, args.allow_untimed)
        plan = build_plan(
            segments, args.output, args.media, args.min_clip, args.max_clip, args.max_clips,
            args.min_chapter, args.max_chapter, args.framing, warnings,
        )
        write_plan(plan, segments, args.output, [args.input, Path(args.media)], args.force)
    except (PlannerError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(f"Created {len(plan['chapters'])} chapters and {len(plan['clips'])} clips in {args.output}")
    for warning in plan["warnings"]:
        print(f"Warning: {warning}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
