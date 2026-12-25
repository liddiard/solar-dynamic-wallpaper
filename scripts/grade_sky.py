"""Grade sky masters to Display P3 using AgX luminance and EXR color.

    blender -b --factory-startup --python-exit-code 1 -P scripts/grade_sky.py -- \
        --run out/main [--output-run out/hybrid-review] [--elevations=-2,6,24]

Each frame uses its recorded exposure and the run's EXR color blend.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import bpy

# Blender runs `-P` files without adding their directory to sys.path, so the
# sibling modules below are not importable until it is.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from color import GAMUT_KNEE
from manifests import GradeFrame, GradeManifest
from pipeline import (
    load_json,
    repo_path,
    script_argv,
    select_frames,
    write_json_atomic,
)
from png_checks import PNG_BIT_DEPTH
from sky_grade import AGX_DISPLAY, grade_frame
from sky_plan import exr_chroma, wallpaper_size

SCHEMA_VERSION = 2


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    """Parse grading flags."""
    parser = argparse.ArgumentParser(
        prog="grade_sky.py",
        description="Grade sky masters to 16-bit Display P3 with AgX luminance.",
    )
    parser.add_argument("--run", required=True, help="run directory with manifest.json")
    parser.add_argument(
        "--output-run", help="new run directory that reuses the masters"
    )
    parser.add_argument(
        "--elevations",
        help="comma-separated subset to grade, e.g. '+20,0,-18'",
    )
    parser.add_argument(
        "--exr-chroma",
        type=float,
        help="override the run's color blend: 0 (AgX) to 1 (full restoration)",
    )
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    if args.exr_chroma is not None and not 0 <= args.exr_chroma <= 1:
        parser.error("--exr-chroma must be between 0 and 1")
    return args


def grade_run(
    run_dir: Path,
    staging: Path,
    manifest: Mapping[str, Any],
    frames: Sequence[Mapping[str, Any]],
    strength: float,
) -> GradeManifest:
    """Grade the selected masters into staging before publishing the run."""
    scene = bpy.context.scene
    size = wallpaper_size(manifest["config"])
    png_dir = staging / "png"
    png_dir.mkdir()
    reference = staging / "agx-reference.png"

    graded: list[GradeFrame] = []
    print(f"{'elev':>7} {'ev':>7} {'size':>12} {'mean':>7} {'max':>7} {'gamut':>8}")
    for frame in frames:
        source = run_dir / frame["master"]
        destination = png_dir / f"{Path(frame['master']).stem}.png"
        # Schema 2 runs stored the same value as `preview_ev_anchors`.
        exposure = float(
            frame["exposure_ev"]
            if "exposure_ev" in frame
            else frame["preview_ev_anchors"]
        )
        stats = grade_frame(
            scene, source, reference, destination, exposure, strength, size
        )

        graded.append(
            {
                "elevation_deg": frame["elevation_deg"],
                "sun_azimuth_deg": frame["sun_azimuth_deg"],
                "ev": exposure,
                "file": str(destination.relative_to(staging)),
                "bytes": destination.stat().st_size,
                **stats,
            }
        )
        print(
            f"{frame['elevation_deg']:>+7.1f} {exposure:>+7.2f} "
            f"{stats['width']}x{stats['height']:<6} {stats['mean']:>7.4f} "
            f"{stats['max']:>7.4f} {stats['gamut_compressed_fraction']:>8.2%}"
        )

    return {
        "schema": SCHEMA_VERSION,
        "run": manifest["run"],
        "camera": manifest["camera"],
        "display": {
            **AGX_DISPLAY,
            "chroma_source": "Linear Rec.709 EXR",
            "exr_chroma": strength,
            "gamut_knee": GAMUT_KNEE,
        },
        "output": {
            "format": "PNG",
            "bit_depth": PNG_BIT_DEPTH,
            "color_mode": "RGB",
            "width": size[0],
            "height": size[1],
        },
        "frames": graded,
    }


def reference_run_manifest(
    run_dir: Path, manifest: Mapping[str, Any]
) -> dict[str, Any]:
    """Copy the source manifest with paths that work from a separate output run."""
    frames = []
    for frame in manifest["frames"]:
        paths = {
            key: str(run_dir / frame[key])
            for key in ("master", "anchor_preview", "fixed_preview")
            if frame.get(key)
        }
        frames.append({**frame, **paths})
    sheets = {
        name: str(run_dir / path) for name, path in manifest.get("sheets", {}).items()
    }
    return {**manifest, "frames": frames, "sheets": sheets}


def main() -> int:
    """Grade a run, then publish its frames and manifest."""
    args = parse_args(script_argv())
    run_dir = repo_path(args.run).resolve()
    output_run = repo_path(args.output_run) if args.output_run else run_dir
    manifest = load_json(run_dir / "manifest.json")
    strength = (
        exr_chroma(manifest["config"]) if args.exr_chroma is None else args.exr_chroma
    )
    try:
        frames = select_frames(manifest["frames"], args.elevations)
    except ValueError as error:
        raise RuntimeError(str(error)) from error

    png_dir = output_run / "png"
    if args.output_run and output_run.exists():
        raise RuntimeError(f"--output-run must be a new directory: {output_run}")
    if any(png_dir.glob("*.png")) and not args.force:
        raise RuntimeError(
            f"{png_dir} already holds graded PNGs; pass --force to replace them"
        )

    output_run.parent.mkdir(parents=True, exist_ok=True)
    print(f"grading {len(frames)} frames -> {png_dir} (EXR chroma {strength:g})")
    with tempfile.TemporaryDirectory(
        prefix=".grade-", dir=output_run.parent
    ) as scratch:
        staging = Path(scratch)
        payload = grade_run(run_dir, staging, manifest, frames, strength)
        write_json_atomic(staging / "grade.json", payload)
        if args.output_run:
            write_json_atomic(
                staging / "manifest.json", reference_run_manifest(run_dir, manifest)
            )
            output_run.mkdir()
            (staging / "manifest.json").replace(output_run / "manifest.json")
        png_dir.mkdir(exist_ok=True)
        for frame in payload["frames"]:
            path = frame["file"]
            (staging / path).replace(output_run / path)
        (staging / "grade.json").replace(output_run / "grade.json")

    total_mb = sum(entry["bytes"] for entry in payload["frames"]) / 1e6
    print(f"\nwrote {len(frames)} PNGs, {total_mb:.1f} MB")
    print(f"grade manifest: {output_run / 'grade.json'}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        # Blender only surfaces the exit code, so print the reason first.
        print(f"grade_sky.py failed: {error}", file=sys.stderr)
        raise
