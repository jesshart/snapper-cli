# snapper-cli (`snapper`)

A tiny [Typer](https://typer.tiangolo.com/) CLI that turns a **timestamp** into a
**still frame** or a **short clip** from any common video file, using FFmpeg.

Core idea: `timestamp → seek into video → extract frame`.

## Requirements

- [FFmpeg](https://ffmpeg.org/) on your `PATH` (`ffmpeg` + `ffprobe`)
  - macOS: `brew install ffmpeg`
- Python ≥ 3.9

## Run it

### Straight from GitHub (no checkout, no install)

With [uv](https://docs.astral.sh/uv/), run it right out of the repo — uv builds
it and runs the `snapper` command in one shot:

```bash
uvx --from git+https://github.com/jesshart/snapper-cli snapper frame input.mp4 00:01:23.500
uvx --from git+https://github.com/jesshart/snapper-cli snapper --help
```

- **zsh:** don't stuff that line into a shell variable and expand it unquoted —
  zsh won't word-split it and you'll get `no such file or directory: uvx …`.
  Write the full command out, or use `${=var}`.
- **Stale build?** uvx caches the built package by git ref. If a push isn't
  reflected, add `--refresh` before `--from`:
  `uvx --refresh --from git+https://github.com/jesshart/snapper-cli snapper …`.

### From a local checkout (PEP 723, no install)

The script declares its own dependencies, so uv runs it directly:

```bash
uv run snapper.py frame input.mp4 00:01:23.500
```

### Install it as a `snapper` command

```bash
uv tool install git+https://github.com/jesshart/snapper-cli   # from GitHub
uv tool install .                                             # from a checkout
# or: pipx install .  /  pip install -e .
snapper --help
```

## Commands

### `frame` — one still image

```bash
snapper frame input.mp4 00:01:23.500              # -> input_00-01-23.500.jpg
snapper frame input.mp4 83.5 -o snapshot.jpg      # seconds also work
snapper frame input.mkv 1:23 --format png --scale 1280
snapper frame input.mov 00:02:00 --accurate       # exact frame (slower)
```

### `clip` — a short clip around a timestamp

```bash
snapper clip input.mp4 00:01:20 --duration 6      # 6-second clip, stream copy
snapper clip input.mkv 1:20 --end 1:35            # explicit end
snapper clip input.mp4 90 --reencode              # frame-accurate cut bounds
```

### `batch` — many frames at once

```bash
snapper batch input.mov 00:00:05 0:30 90 2:15.250 --out-dir stills/
snapper batch input.mp4 --from-file timestamps.txt --out-dir stills/ --scale 720
```

`timestamps.txt` is one timestamp per line; `#` starts a comment.

### `info` — quick probe

```bash
snapper info input.webm
```

## Remote sources (S3 / URLs)

Any command's source can be an **http(s) URL** instead of a local path — snapper
hands it straight to ffmpeg, which seeks with HTTP range requests rather than
downloading the whole file:

```bash
snapper info  "https://bucket.s3.amazonaws.com/clip.mp4?X-Amz-Signature=..."
snapper frame "https://bucket.s3.amazonaws.com/clip.mp4?X-Amz-..." 00:04:35 -o shot.png
```

- Quote the URL — signed URLs contain `&`, `?` and `%` that the shell will
  otherwise mangle.
- `s3://` / `gs://` URIs aren't read natively — presign them first
  (`aws s3 presign s3://bucket/key.mp4`) and pass the resulting https URL.
- Default output for a URL lands in the current directory, named after the URL's
  filename. Use `-o` for something friendlier.

**When it's worth it:** remote seeking shines for *large* files on *bandwidth*-
constrained links where you only want a few frames. It is **latency**-bound, so
for a small file on a fast connection it can be slower than just downloading
once — in one test a 38 MB fragmented MP4 downloaded in ~2 s but a single remote
frame grab took ~13 s (many small range round-trips to S3). Rule of thumb: one or
two frames from a huge/remote file → seek in place; many frames from the same
modest file → download once, then run snapper locally.

## Timestamp formats

All of these are accepted anywhere a timestamp is expected:

| Input           | Meaning              |
|-----------------|----------------------|
| `90` / `90.5`   | seconds              |
| `90s`           | seconds              |
| `1500ms`        | milliseconds         |
| `1:23`          | `MM:SS`              |
| `1:23.500`      | `MM:SS.mmm`          |
| `01:02:03.250`  | `HH:MM:SS.mmm`       |

## Notes

- **Recognized containers:** mp4, m4v, mov, mkv, avi, webm, flv, wmv, mpg/mpeg,
  ts/m2ts/mts, 3gp, ogv, vob, mxf, and more. Unknown extensions still work — you
  just get a warning (silence it with `--force`).
- **Fast vs. accurate frames:** by default seeking is fast (`-ss` before `-i`),
  which is frame-accurate on modern FFmpeg. `--accurate` decodes from the start
  for a guaranteed exact frame at the cost of speed.
- **Clip cut points:** the default `-c copy` is instant but snaps to keyframes.
  Use `--reencode` when you need the clip to start/end on the exact frame.
- Existing outputs are never overwritten unless you pass `--overwrite` / `-y`.

## Image quality / graininess

If a still looks grainy, it's almost always the **source**, not snapper:

- The default JPEG quality is `-q:v 2`, which is ffmpeg's **best** mjpeg setting
  (the scale runs 1 = best … 31 = worst). So the JPEG step is not the bottleneck.
- Frames come out at the video's **native resolution** (no downscaling unless you
  pass `--scale`).
- A low source bitrate is the usual culprit. A screen recording at, say, 1280×720
  but only ~470 kb/s has compression artifacts baked into every frame — extracting
  it losslessly to PNG still shows the same softness, because the detail was never
  in the file.

Tips:

- For **screen shares / text**, prefer `--format png` — it's lossless, so it adds
  no JPEG artifacts on top of the already-compressed source (and compresses text
  well). Use `-q 2` (the default) if you want JPEG.
- You can't add detail that isn't in the source; downscaling (`--scale`) can make a
  grainy frame *look* cleaner by hiding artifacts.
