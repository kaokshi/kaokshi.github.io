"""Local crop hints for an offline seven-shot storyboard.

Call fingerprint() on the *already decoded* frame inside the image check.
Keep only these small thumbnails. A hit calls for inspection, not rejection,
a paid replacement or a change to the regular pHash and embedding gates.
"""
from dataclasses import dataclass

import numpy as np
from PIL import Image


W, H = 96, 64
SCALE = 3


@dataclass(frozen=True, eq=False)
class _Frame:
    aspect: float
    rgb: Image.Image
    gray: Image.Image
    spectrum: np.ndarray
    integral: np.ndarray
    squares: np.ndarray


def fingerprint(image):
    """Copy bounded RGB and luminance data, never a reference to the full original."""
    if (not isinstance(image, Image.Image) or image.mode != "RGB"
            or image.width < W * SCALE or image.height < H * SCALE):
        raise ValueError("legends_crop_input_invalid")

    def sums(values):
        return np.pad(values.cumsum(axis=0).cumsum(axis=1), ((1, 0), (1, 0)))

    rgb = image.resize((W * SCALE, H * SCALE), Image.Resampling.LANCZOS, reducing_gap=3.)
    gray = rgb.convert("L").resize((W, H), Image.Resampling.LANCZOS)
    values = np.asarray(gray, dtype=np.float64)
    return _Frame(image.width / image.height, rgb, gray, np.fft.rfft2(values),
                  sums(values), sums(values ** 2))


def _locate(source, query):
    """Normalized cross-correlation at ten scales, without a tensor of possible windows."""
    ratio = query.aspect / source.aspect
    best, region = .80, None  # search shortlist only, never the final decision
    for percent in range(100, 54, -5):
        w = round(W * min(1., ratio) * percent / 100)
        h = round(H * min(1., 1 / ratio) * percent / 100)
        if w < W // 2 or h < H // 2:
            break

        def area(table):
            return table[h:, w:] - table[h:, :-w] - table[:-h, w:] + table[:-h, :-w]

        patch = np.asarray(query.gray.resize((w, h), Image.Resampling.LANCZOS), dtype=np.float64)
        patch -= patch.mean()
        if patch.std() < 12:  # A flat background is not reliable evidence.
            continue
        norm = np.sqrt(np.maximum(1., area(source.squares) - area(source.integral) ** 2 / patch.size))
        kernel = np.fft.rfft2(patch, s=(H, W), axes=(-2, -1))
        cross = np.fft.irfft2(source.spectrum * kernel.conj())[:H-h+1, :W-w+1]
        scores = cross / (norm * np.sqrt((patch ** 2).sum()))
        top, left = map(int, np.unravel_index(scores.argmax(), scores.shape))
        if scores[top, left] > best:
            best = scores[top, left]
            region = left, top, w, h
    return region


def _matches(source, query):
    box = _locate(source, query)
    if box is None:
        return False
    left, top, width, height = box
    aspect = H / W * source.aspect / query.aspect
    target = np.asarray(query.rgb.resize((W, H), Image.Resampling.LANCZOS), dtype=np.float32)

    def error(x, y, w):
        w = min(w, W, H / aspect)
        h = w * aspect
        x, y = max(0, min(W - w, x)), max(0, min(H - h, y))
        bounds = tuple(v * SCALE for v in (x, y, x + w, y + h))
        patch = source.rgb.resize((W, H), Image.Resampling.LANCZOS, box=bounds)
        residual = np.abs(np.asarray(patch, dtype=np.float32) - target).mean(axis=2)
        return residual.mean(), (x, y, w), residual

    # Refine location and scale to sub-pixel precision on the small colour copy.
    best = error(left, top, (width + height / aspect) / 2)
    for step in (1., .5, .25, .125, .125, .0625):
        for dx, dy, dw in ((-.5, -.5 * aspect, 1), (1, 0, 0), (0, 1, 0)):
            x, y, w = best[1]
            for delta in (-step, step):
                candidate = error(x + dx * delta, y + dy * delta, w + dw * delta)
                if candidate[0] < best[0]:
                    best = candidate
    # A changed hand or object can disappear in an excellent global match.
    # Require both low average error and agreement within every 4x4 tile.
    mean, _, residual = best
    tiles = residual.reshape(H // 4, 4, W // 4, 4).mean(axis=(1, 3))
    return bool(mean < 2.5 and tiles.max() < 12.)


def crop_pairs(frames):
    """Return (earlier slot, later slot) hints regardless of which was cropped."""
    if len(frames) != 7 or not all(type(f) is _Frame for f in frames):
        raise ValueError("legends_crop_set_invalid")
    return tuple((i, j) for j, frame in enumerate(frames) for i, other in enumerate(frames[:j])
                 if _matches(frame, other) or _matches(other, frame))
