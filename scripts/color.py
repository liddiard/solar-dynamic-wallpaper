"""Colourimetry and display-space grading for the sky pipeline."""

from __future__ import annotations

import numpy as np

# Rec.709 luma weights; the masters are scene-linear so this is a plain
# luminance measure rather than a perceptual one.
LUMA_WEIGHTS = np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)

# Both spaces use D65, so the change of primaries needs no white adaptation.
REC709_TO_P3 = np.array(
    [
        [0.822461969, 0.177538031, 0.0],
        [0.033194199, 0.966805801, 0.0],
        [0.017082631, 0.072397441, 0.910519929],
    ],
    dtype=np.float32,
)
P3_LUMA_WEIGHTS = np.array([0.228974564, 0.691738522, 0.079286914], dtype=np.float32)
GAMUT_KNEE = 0.90
MIN_SOURCE_LUMINANCE = 1e-8


def encode_srgb(linear: np.ndarray) -> np.ndarray:
    """Encode linear RGB with the sRGB transfer function used by Display P3."""
    clipped = np.clip(linear, 0.0, 1.0)
    return np.where(
        clipped <= 0.0031308,
        12.92 * clipped,
        1.055 * np.power(clipped, 1.0 / 2.4) - 0.055,
    )


def decode_srgb(encoded: np.ndarray) -> np.ndarray:
    """Decode normalized sRGB or Display P3 code values to linear light."""
    return np.where(
        encoded <= 0.04045,
        encoded / 12.92,
        np.power((encoded + 0.055) / 1.055, 2.4),
    )


def restore_exr_chroma(
    source_rec709: np.ndarray, agx_p3: np.ndarray, strength: float
) -> tuple[np.ndarray, float]:
    """Return linear P3 with AgX luminance and the fraction of EXR colors compressed."""
    source_p3 = source_rec709 @ REC709_TO_P3.T
    source_y = source_p3 @ P3_LUMA_WEIGHTS
    agx_y = agx_p3 @ P3_LUMA_WEIGHTS
    neutral = agx_y[..., None]
    usable = (source_y > MIN_SOURCE_LUMINANCE) & (agx_y > 0) & (agx_y < 1)

    # Scaling to the reference luminance preserves RGB ratios. The exposure
    # multiplier cancels in the ratio, so it is only needed in the AgX export.
    gain = np.divide(agx_y, source_y, out=np.zeros_like(agx_y), where=usable)
    chroma = source_p3 * gain[..., None] - neutral

    # Measure the excursion from neutral as a fraction of the room available
    # in each direction. A value of 1 means a channel is at black or white.
    excursion = np.maximum(
        np.divide(
            chroma.max(axis=-1), 1 - agx_y, out=np.zeros_like(agx_y), where=usable
        ),
        np.divide(-chroma.min(axis=-1), agx_y, out=np.zeros_like(agx_y), where=usable),
    )
    excess = np.maximum(excursion - GAMUT_KNEE, 0)
    room = 1 - GAMUT_KNEE
    # The shoulder joins with slope 1 at the knee and approaches 1 smoothly.
    compressed = GAMUT_KNEE + room * excess / (room + excess)
    scale = compressed / np.maximum(excursion, GAMUT_KNEE)
    restored = np.where(usable[..., None], neutral + chroma * scale[..., None], agx_p3)
    return agx_p3 + strength * (restored - agx_p3), float((excess > 0).mean())
