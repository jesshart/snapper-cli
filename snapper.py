#!/usr/bin/env python3
# /// script
# requires-python = ">=3.9"
# dependencies = ["typer>=0.12"]
# ///
"""snapper — pull still frames and short clips out of video files with ffmpeg.

Core idea: timestamp -> seek into video -> extract frame (or clip).

The source can be a local file OR a remote http(s) URL (e.g. a presigned S3
link). For remote sources ffmpeg seeks with HTTP range requests instead of
downloading the whole file.

Examples:
    snapper frame input.mp4 00:01:23.500
    snapper frame input.mp4 83.5 -o snapshot.jpg --scale 1280
    snapper frame "https://bucket.s3.amazonaws.com/clip.mp4?X-Amz-..." 00:04:35
    snapper clip input.mkv 00:01:20 --duration 6
    snapper batch input.mov 00:00:05 0:30 90 2:15.250 --out-dir stills/
    snapper info input.webm
"""
from __future__ import annotations

import os
import shutil
import subprocess
from enum import Enum
from pathlib import Path
from typing import List, Optional
from urllib.parse import unquote, urlparse

import typer

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Pull still frames and short clips out of video files with ffmpeg.",
)

# ffmpeg reads far more than this, but these are the containers we recognize by
# name for a friendly up-front check. Anything else still works with --force.
KNOWN_VIDEO_EXTS = {
    ".mp4", ".m4v", ".mov", ".mkv", ".avi", ".webm", ".flv", ".wmv",
    ".mpg", ".mpeg", ".m2ts", ".mts", ".ts", ".3gp", ".3g2", ".ogv",
    ".vob", ".mxf", ".divx", ".asf", ".rm", ".rmvb", ".f4v", ".m2v",
}

# Remote schemes ffmpeg can range-seek. s3://, gs://, etc. need a presigned
# http(s) URL instead (most builds can't read them natively).
REMOTE_SCHEMES = {"http", "https"}


class ImageFormat(str, Enum):
    jpg = "jpg"
    jpeg = "jpeg"
    png = "png"
    webp = "webp"


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _err(msg: str) -> typer.Exit:
    """Print a red error to stderr and return an Exit to raise."""
    typer.secho(f"error: {msg}", fg=typer.colors.RED, err=True)
    return typer.Exit(code=1)


def ensure_tool(name: str) -> str:
    """Confirm an external binary is on PATH, or bail with guidance."""
    path = shutil.which(name)
    if path is None:
        raise _err(
            f"{name!r} not found on PATH. Install FFmpeg first "
            f"(macOS: `brew install ffmpeg`)."
        )
    return path


def scheme_of(source: str) -> str:
    """URL scheme (lowercased) if the source looks like a URL, else ''."""
    if "://" not in source:
        return ""
    return source.split("://", 1)[0].lower()


def is_url(source: str) -> bool:
    """True for an http(s) source ffmpeg can seek remotely."""
    return scheme_of(source) in REMOTE_SCHEMES


def source_stem(source: str) -> str:
    """Base name (no extension) for default output filenames."""
    if is_url(source):
        name = os.path.basename(urlparse(source).path)
        return os.path.splitext(unquote(name))[0] or "frame"
    return Path(source).stem


def source_dir(source: str) -> Path:
    """Where default outputs land: next to a local file, else cwd for URLs."""
    return Path.cwd() if is_url(source) else Path(source).parent


def source_ext(source: str) -> str:
    """Lowercased extension of the source (from the URL path for URLs)."""
    path = urlparse(source).path if is_url(source) else source
    return os.path.splitext(path)[1].lower()


def remote_pre(source: str) -> List[str]:
    """ffmpeg input options that make http(s) reads resilient (empty local)."""
    if not is_url(source):
        return []
    return ["-reconnect", "1", "-reconnect_streamed", "1",
            "-reconnect_delay_max", "5"]


def ffmpeg_input(source: str, seconds: float, accurate: bool) -> List[str]:
    """Build the input+seek portion of an ffmpeg command.

    Fast (default): -ss before -i  → input seeking (range requests when remote).
    --accurate:     -ss after -i   → decode + discard; slow, esp. over a URL.
    """
    pre = remote_pre(source)
    if accurate:
        return [*pre, "-i", source, "-ss", f"{seconds:.3f}"]
    return [*pre, "-ss", f"{seconds:.3f}", "-i", source]


def check_source(source: str, force: bool) -> None:
    """Validate the input before handing it to ffmpeg (local file or URL)."""
    if "://" in source and not is_url(source):
        raise _err(
            f"unsupported remote scheme {scheme_of(source)!r}: pass a presigned "
            f"http(s) URL (e.g. `aws s3 presign …` for an S3 object)."
        )
    if is_url(source):
        ext = source_ext(source)
        if not force and ext and ext not in KNOWN_VIDEO_EXTS:
            typer.secho(
                f"warning: URL path ends in {ext!r}, not a recognized video "
                f"extension; trying anyway (use --force to silence).",
                fg=typer.colors.YELLOW, err=True,
            )
        return

    video = Path(source)
    if not video.exists():
        raise _err(f"input not found: {video}")
    if not video.is_file():
        raise _err(f"input is not a file: {video}")
    if not force and video.suffix.lower() not in KNOWN_VIDEO_EXTS:
        typer.secho(
            f"warning: {video.suffix!r} is not a recognized video extension; "
            f"trying anyway (use --force to silence).",
            fg=typer.colors.YELLOW, err=True,
        )


def parse_timestamp(value: str) -> float:
    """Parse a timestamp into seconds (float).

    Accepts:
        90 / 90.5           -> seconds
        90s / 1500ms / 40us -> suffixed units
        1:23 / 1:23.500     -> MM:SS(.ms)
        01:02:03.250        -> HH:MM:SS(.ms)
    """
    raw = value.strip()
    if not raw:
        raise ValueError("empty timestamp")

    lower = raw.lower()
    try:
        if ":" in lower:
            parts = lower.split(":")
            if len(parts) > 3:
                raise ValueError("too many ':' groups")
            seconds = 0.0
            for part in parts:
                seconds = seconds * 60 + float(part)
        elif lower.endswith("ms"):
            seconds = float(lower[:-2]) / 1_000.0
        elif lower.endswith("us"):
            seconds = float(lower[:-2]) / 1_000_000.0
        elif lower.endswith("s"):
            seconds = float(lower[:-1])
        else:
            seconds = float(lower)
    except ValueError as exc:
        raise ValueError(f"cannot parse timestamp {value!r} ({exc})") from exc

    if seconds < 0:
        raise ValueError(f"timestamp {value!r} is negative")
    return seconds


def seconds_to_hms(total: float) -> str:
    """Format seconds as HH:MM:SS.mmm."""
    ms_total = round(total * 1000)
    hours, ms_total = divmod(ms_total, 3_600_000)
    minutes, ms_total = divmod(ms_total, 60_000)
    secs, millis = divmod(ms_total, 1_000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


def safe_stamp(total: float) -> str:
    """Filesystem-safe timestamp for default filenames (00-01-23.500)."""
    return seconds_to_hms(total).replace(":", "-")


def build_scale_filter(scale: str) -> str:
    """Turn a --scale value into an ffmpeg scale filter.

        1280      -> scale=1280:-2   (keep aspect, even height)
        1280:720  -> scale=1280:720
        50%       -> scale=iw*0.5:ih*0.5
    """
    scale = scale.strip()
    if scale.endswith("%"):
        factor = float(scale[:-1]) / 100.0
        return f"scale=trunc(iw*{factor}/2)*2:trunc(ih*{factor}/2)*2"
    if ":" in scale:
        return f"scale={scale}"
    return f"scale={int(scale)}:-2"


def default_output(source: str, seconds: float, ext: str) -> Path:
    """<stem>_<timestamp>.<ext> next to a local file, or in cwd for a URL."""
    return source_dir(source) / f"{source_stem(source)}_{safe_stamp(seconds)}.{ext}"


def resolve_output(output: Path, overwrite: bool) -> Path:
    """Refuse to clobber an existing file unless --overwrite; make parents."""
    if output.exists() and not overwrite:
        raise _err(f"output exists (use --overwrite): {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    return output


def run_ffmpeg(args: List[str], overwrite: bool) -> None:
    """Run ffmpeg quietly; surface stderr on failure."""
    ffmpeg = ensure_tool("ffmpeg")
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error",
           "-y" if overwrite else "-n", *args]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or "unknown error"
        raise _err(f"ffmpeg failed:\n{detail}")


def frame_args(source: str, seconds: float, out: Path, fmt: ImageFormat,
               quality: int, scale: Optional[str], accurate: bool) -> List[str]:
    """Assemble the full ffmpeg arg list for a single still frame."""
    args = ffmpeg_input(source, seconds, accurate)
    if scale:
        args += ["-vf", build_scale_filter(scale)]
    args += ["-frames:v", "1"]
    if fmt in (ImageFormat.jpg, ImageFormat.jpeg, ImageFormat.webp):
        args += ["-q:v", str(quality)]
    args.append(str(out))
    return args


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #
@app.command()
def frame(
    video: str = typer.Argument(..., help="Source video: local file or http(s) URL."),
    timestamp: str = typer.Argument(
        ..., help="Where to grab the frame: 00:01:23.500, 1:23, 83.5, 90s..."
    ),
    output: Optional[Path] = typer.Option(
        None, "--output", "-o",
        help="Output image path. Default: <source>_<timestamp>.<format>",
    ),
    fmt: ImageFormat = typer.Option(
        ImageFormat.jpg, "--format", "-f", help="Image format.",
    ),
    quality: int = typer.Option(
        2, "--quality", "-q", min=1, max=31,
        help="JPEG/WebP quality (1=best, 31=worst; ignored for PNG).",
    ),
    scale: Optional[str] = typer.Option(
        None, "--scale", help="Resize: width (1280), WxH (1280:720), or 50%.",
    ),
    accurate: bool = typer.Option(
        False, "--accurate",
        help="Decode from the start for exact frame accuracy (slow over URLs).",
    ),
    overwrite: bool = typer.Option(
        False, "--overwrite", "-y", help="Overwrite an existing output file.",
    ),
    force: bool = typer.Option(
        False, "--force", help="Skip the video-extension sanity check.",
    ),
) -> None:
    """Extract a single still frame at TIMESTAMP."""
    check_source(video, force)
    seconds = _parse_or_exit(timestamp)

    ext = "jpg" if fmt is ImageFormat.jpeg else fmt.value
    out = output or default_output(video, seconds, ext)
    out = resolve_output(out, overwrite)

    args = frame_args(video, seconds, out, fmt, quality, scale, accurate)
    run_ffmpeg(args, overwrite)
    typer.secho(f"✓ frame @ {seconds_to_hms(seconds)} -> {out}",
                fg=typer.colors.GREEN)


@app.command()
def clip(
    video: str = typer.Argument(..., help="Source video: local file or http(s) URL."),
    start: str = typer.Argument(..., help="Clip start timestamp."),
    output: Optional[Path] = typer.Option(
        None, "--output", "-o",
        help="Output clip path. Default: <source>_<start>_clip.<ext>",
    ),
    duration: Optional[str] = typer.Option(
        "6", "--duration", "-d", help="Clip length (seconds or HH:MM:SS).",
    ),
    end: Optional[str] = typer.Option(
        None, "--end", "-e", help="Clip end timestamp (overrides --duration).",
    ),
    reencode: bool = typer.Option(
        False, "--reencode",
        help="Re-encode for frame-accurate cuts (default copies streams).",
    ),
    overwrite: bool = typer.Option(
        False, "--overwrite", "-y", help="Overwrite an existing output file.",
    ),
    force: bool = typer.Option(
        False, "--force", help="Skip the video-extension sanity check.",
    ),
) -> None:
    """Extract a short clip starting at START."""
    check_source(video, force)
    start_s = _parse_or_exit(start)

    if end is not None:
        end_s = _parse_or_exit(end)
        if end_s <= start_s:
            raise _err(f"--end ({end}) must be after start ({start})")
        length = end_s - start_s
    else:
        length = _parse_or_exit(duration) if duration else 6.0

    ext = source_ext(video) or ".mp4"
    out = output or source_dir(video) / f"{source_stem(video)}_{safe_stamp(start_s)}_clip{ext}"
    out = resolve_output(out, overwrite)

    # -c copy is fast but cuts on keyframes; --reencode gives exact bounds.
    args = [*remote_pre(video), "-ss", f"{start_s:.3f}", "-i", video,
            "-t", f"{length:.3f}"]
    args += ["-c", "copy"] if not reencode else []
    args.append(str(out))

    run_ffmpeg(args, overwrite)
    typer.secho(
        f"✓ clip {seconds_to_hms(start_s)} +{length:.3f}s -> {out}",
        fg=typer.colors.GREEN,
    )


@app.command()
def batch(
    video: str = typer.Argument(..., help="Source video: local file or http(s) URL."),
    timestamps: Optional[List[str]] = typer.Argument(
        None, help="One or more timestamps to grab.",
    ),
    from_file: Optional[Path] = typer.Option(
        None, "--from-file",
        help="Read timestamps from a file (one per line; '# ...' comments ok).",
    ),
    out_dir: Path = typer.Option(
        Path("."), "--out-dir", help="Directory for the extracted frames.",
    ),
    fmt: ImageFormat = typer.Option(
        ImageFormat.jpg, "--format", "-f", help="Image format.",
    ),
    quality: int = typer.Option(2, "--quality", "-q", min=1, max=31),
    scale: Optional[str] = typer.Option(None, "--scale"),
    accurate: bool = typer.Option(False, "--accurate"),
    overwrite: bool = typer.Option(False, "--overwrite", "-y"),
    force: bool = typer.Option(False, "--force"),
) -> None:
    """Extract many still frames from a list of timestamps."""
    check_source(video, force)

    stamps: List[str] = list(timestamps or [])
    if from_file is not None:
        if not from_file.exists():
            raise _err(f"--from-file not found: {from_file}")
        for line in from_file.read_text().splitlines():
            line = line.split("#", 1)[0].strip()
            if line:
                stamps.append(line)
    if not stamps:
        raise _err("no timestamps given (pass them as arguments or --from-file)")

    ext = "jpg" if fmt is ImageFormat.jpeg else fmt.value
    out_dir.mkdir(parents=True, exist_ok=True)

    failures = 0
    for stamp in stamps:
        try:
            seconds = parse_timestamp(stamp)
        except ValueError as exc:
            typer.secho(f"✗ {stamp}: {exc}", fg=typer.colors.RED, err=True)
            failures += 1
            continue

        out = out_dir / f"{source_stem(video)}_{safe_stamp(seconds)}.{ext}"
        if out.exists() and not overwrite:
            typer.secho(f"• skip (exists): {out}", fg=typer.colors.YELLOW)
            continue

        args = frame_args(video, seconds, out, fmt, quality, scale, accurate)
        try:
            run_ffmpeg(args, overwrite)
            typer.secho(f"✓ {seconds_to_hms(seconds)} -> {out.name}",
                        fg=typer.colors.GREEN)
        except typer.Exit:
            failures += 1

    total = len(stamps)
    typer.secho(
        f"\ndone: {total - failures}/{total} frames -> {out_dir}",
        fg=typer.colors.GREEN if failures == 0 else typer.colors.YELLOW,
    )
    if failures:
        raise typer.Exit(code=1)


@app.command()
def info(
    video: str = typer.Argument(..., help="Source video: local file or http(s) URL."),
    force: bool = typer.Option(False, "--force"),
) -> None:
    """Show duration, resolution and codec via ffprobe."""
    check_source(video, force)
    ffprobe = ensure_tool("ffprobe")
    cmd = [
        ffprobe, "-v", "error", "-select_streams", "v:0",
        "-show_entries",
        "format=duration,size,bit_rate:stream=codec_name,width,height,r_frame_rate",
        "-of", "default=noprint_wrappers=1", video,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise _err(f"ffprobe failed:\n{proc.stderr.strip()}")

    fields = dict(
        line.split("=", 1)
        for line in proc.stdout.strip().splitlines() if "=" in line
    )
    typer.secho(f"{video}", bold=True)
    if "duration" in fields:
        dur = float(fields["duration"])
        typer.echo(f"  duration : {seconds_to_hms(dur)}  ({dur:.3f}s)")
    if "width" in fields and "height" in fields:
        typer.echo(f"  size     : {fields['width']}x{fields['height']}")
    if "codec_name" in fields:
        typer.echo(f"  codec    : {fields['codec_name']}")
    if "r_frame_rate" in fields and fields["r_frame_rate"] not in ("0/0", ""):
        num, _, den = fields["r_frame_rate"].partition("/")
        try:
            fps = float(num) / float(den) if den else float(num)
            typer.echo(f"  fps      : {fps:.3f}")
        except (ValueError, ZeroDivisionError):
            pass
    if "bit_rate" in fields and fields["bit_rate"].isdigit():
        typer.echo(f"  bit_rate : {int(fields['bit_rate']) // 1000} kb/s")
    if "size" in fields and fields["size"].isdigit():
        typer.echo(f"  filesize : {int(fields['size']) / 1_048_576:.1f} MiB")


def _parse_or_exit(value: str) -> float:
    """parse_timestamp but converts ValueError into a clean CLI exit."""
    try:
        return parse_timestamp(value)
    except ValueError as exc:
        raise _err(str(exc))


if __name__ == "__main__":
    app()
