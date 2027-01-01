# Podcast Chapter & Clip Planner

Turn a podcast or interview transcript into **YouTube chapters** and a ranked **vertical short-form clip cutlist**. Built for podcast studios, video editors, and content agencies that need a repeatable first pass before reviewing an episode.

The tool runs offline and uses only the Python standard library. FFmpeg is required only to render the generated video clips.

## Features

- Reads SubRip (.srt), WebVTT (.vtt), timestamped text transcripts (.txt), and JSON (.json).
- Detects questions, hook phrases, specific figures, pauses, and topic transitions.
- Creates YouTube chapter timestamps starting at 00:00, with keyword-based titles.
- Selects non-overlapping clips at transcript boundaries and explains why each clip was selected.
- Exports JSON, CSV, a Bash script with 1080×1920 FFmpeg commands, and clip-relative SRT subtitles.
- Supports centre-crop and blurred-background framing.

Scoring is a transparent, English-oriented heuristic. It helps editors prioritise candidates; it does **not** measure or predict actual audience retention. Review chapter titles and clip boundaries before publishing.

## Quick start

Requires Python 3.10 or newer. No installation is needed to run the CLI.

```bash
python planner.py samples/episode.srt --media episode.mp4 -o output
```

Example chapters, also available in [examples/chapters.txt](examples/chapters.txt):

```text
00:00 Introduction
01:00 Pricing, freelancer and client
02:00 Podcast, marketing and episode
03:00 Employee, hiring and look
04:00 Closing thoughts
```

### More options

```bash
python planner.py samples/episode.vtt \
  --media "/videos/client episode.mp4" \
  --min-clip 15 --max-clip 45 --max-clips 8 \
  --min-chapter 30 --max-chapter 120 \
  --framing blur \
  -o output-blur
```

Inspect the generated output/render_clips.sh, then render when ready:

```bash
bash output/render_clips.sh
```

The tool itself never executes FFmpeg. Generated commands use FFmpeg's -n option to prevent overwriting existing rendered videos.

| Option | Default | Description |
| --- | --- | --- |
| -o, --output | output | Directory for generated files |
| --media | episode.mp4 | Source video path inserted into FFmpeg commands |
| --format | File extension | Override format: srt, vtt, txt, json |
| --min-clip, --max-clip | 20, 60 | Clip duration range in seconds |
| --max-clips | 5 | Maximum number of ranked clips |
| --min-chapter | 45 | Minimum chapter length; must be at least 10 seconds |
| --max-chapter | 180 | Preferred maximum chapter length; splitting depends on available transcript boundaries |
| --framing | crop | crop for a centre crop, or blur to preserve the full frame over a blurred background |
| --allow-untimed | Off | Estimate timestamps for untimed text at 150 words per minute |
| --force | Off | Replace previously generated files and remove stale generated clip subtitles |

## Supported input formats

The [samples](samples/) directory contains the same synthetic episode in all four formats.

**SRT** uses standard numbered cues and comma-separated milliseconds.

**WebVTT** supports cue identifiers, cue settings, notes, styling blocks, and voice tags:

```webvtt
WEBVTT

00:01.000 --> 00:05.000 align:start
<v Host>What is the biggest mistake new creators make?</v>
```

**Text transcripts** accept a start time or an explicit range:

```text
[00:00] Host: Welcome to the show.
[00:12 - 00:25] Guest: The secret is to start with a clear question.
```

If an end time is omitted, the next segment's start time is used. The final segment's duration is estimated from its word count, and a warning is printed.

**JSON** accepts either a list or an object containing segments, as produced by many transcription tools:

```json
{
  "segments": [
    {"start": 0.0, "end": 5.0, "speaker": "Host", "text": "Why should we repurpose this episode?"}
  ]
}
```

All input files must be UTF-8. A UTF-8 BOM is accepted.

## Output files

| File | Contents |
| --- | --- |
| chapters.txt | YouTube description-ready chapter list |
| plan.json | Chapters, ranked clips, explanations, detected signals, warnings, and FFmpeg argument arrays |
| cutlist.csv | Spreadsheet-friendly cutlist with timestamps, scores, transcript text, and commands |
| render_clips.sh | Bash script for rendering 9:16 videos; audio is optional |
| subtitles/clip-01.srt | Subtitles shifted to start at the beginning of each clip |

YouTube requires at least three chapters, with the first at 00:00 and each lasting at least 10 seconds. If the input is too short or has too few usable boundaries, the tool writes a warning and sets youtube_chapters_ready to false.

Clips are built from consecutive whole segments. A single segment longer than --max-clip cannot fit into a clip; split long segments into smaller cues for better results. The generated shell script is intended for Linux, macOS, and WSL. On Windows, use each clip's ffmpeg_args array from plan.json. CSV text that could be interpreted as a spreadsheet formula is prefixed with an apostrophe.

## Tests

```bash
python -m unittest discover -s tests -v
```

Or, with pytest installed:

```bash
python -m pytest -q
```

The optional rendering integration test runs when both ffmpeg and ffprobe are available.

## Work with me

Created by **Alfin Nafiis Nasrullah**. I offer short-form video editing, podcast clip preparation, subtitle workflows, and automation for media teams. Available for one-off editing projects and ongoing collaboration with studios and agencies.

- Portfolio: [katalog-digital.apps.grok.bot](https://katalog-digital.apps.grok.bot)
- GitHub: [@seventeen2007](https://github.com/seventeen2007)

## License

[MIT](LICENSE)
