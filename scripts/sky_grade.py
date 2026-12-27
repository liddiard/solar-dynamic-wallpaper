"""Blender-backed hybrid grading shared by delivery and review previews."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import bpy
import numpy as np

from color import P3_LUMA_WEIGHTS, decode_srgb, encode_srgb, restore_exr_chroma
from png_checks import PNG_BIT_DEPTH, PNG_COLOR_TYPE_RGB, require_png
from png_io import CODE_16BIT_MAX, read_rgb16, write_rgb16

AGX_DISPLAY = {
    "device": "Display P3",
    "view_transform": "AgX",
    "look": "None",
    "gamma": 1.0,
}


def grade_frame(
    scene: bpy.types.Scene,
    source: Path,
    reference: Path,
    destination: Path,
    exposure: float,
    strength: float,
    size: tuple[int, int],
) -> dict[str, Any]:
    """Write one hybrid PNG and report its linear Display P3 statistics."""
    # The renderer also uses this scene for EXRs, so set the output on every call.
    scene.display_settings.display_device = AGX_DISPLAY["device"]
    scene.view_settings.view_transform = AGX_DISPLAY["view_transform"]
    scene.view_settings.look = AGX_DISPLAY["look"]
    scene.view_settings.gamma = AGX_DISPLAY["gamma"]
    scene.view_settings.exposure = exposure
    settings = scene.render.image_settings
    settings.file_format = "PNG"
    settings.color_mode = "RGB"
    settings.color_depth = str(PNG_BIT_DEPTH)
    settings.compression = 15

    image = bpy.data.images.load(str(source), check_existing=False)
    try:
        colorspace = image.colorspace_settings.name
        if colorspace != "Linear Rec.709":
            raise RuntimeError(f"{source}: expected Linear Rec.709, got {colorspace}")
        width, height = image.size
        if (width, height) != size:
            raise RuntimeError(
                f"{source}: expected dimensions {size}, got {width}x{height}"
            )
        buffer = np.empty(width * height * image.channels, dtype=np.float32)
        image.pixels.foreach_get(buffer)
        # Blender's pixels start at the bottom row; PNG raw reads start at the top.
        source_rgb = buffer.reshape(height, width, image.channels)[::-1, :, :3]
        if not np.isfinite(source_rgb).all():
            raise RuntimeError(f"{source}: contains non-finite RGB values")
        image.save_render(str(reference), scene=scene)
    finally:
        bpy.data.images.remove(image)

    reference_rgb = decode_srgb(
        read_rgb16(reference, width, height).astype(np.float32) / CODE_16BIT_MAX
    )
    hybrid, compressed_fraction = restore_exr_chroma(
        source_rgb, reference_rgb, strength
    )
    codes = np.rint(encode_srgb(hybrid) * CODE_16BIT_MAX).astype(np.uint16)
    write_rgb16(destination, codes)
    header = require_png(
        destination,
        width=width,
        height=height,
        bit_depth=PNG_BIT_DEPTH,
        color_type=PNG_COLOR_TYPE_RGB,
        require_iccp=True,
    )
    pixels = decode_srgb(codes.astype(np.float32) / CODE_16BIT_MAX)
    luminance = pixels @ P3_LUMA_WEIGHTS
    return {
        **header,
        "colorspace": AGX_DISPLAY["device"],
        "mean": float(luminance.mean()),
        "max": float(luminance.max()),
        "white_clip_fraction": float((pixels >= 0.999).mean()),
        "black_clip_fraction": float((pixels <= 0.001).mean()),
        "gamut_compressed_fraction": compressed_fraction,
    }
