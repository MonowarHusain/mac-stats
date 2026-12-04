#!/usr/bin/env python3
"""Programmatically generate MacStats.icns and adaptive menu bar template icons."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Callable

from AppKit import (  # type: ignore
    NSBezierPath,
    NSBitmapImageRep,
    NSCalibratedRGBColorSpace,
    NSColor,
    NSGradient,
    NSGraphicsContext,
    NSLineCapStyleRound,
    NSLineJoinStyleMiter,
    NSLineJoinStyleRound,
    NSPNGFileType,
)
from Foundation import NSMakePoint, NSMakeRect  # type: ignore

ROOT_DIR = Path(__file__).resolve().parent.parent
ASSETS_DIR = ROOT_DIR / "assets"
ICONSET_DIR = ASSETS_DIR / "MacStats.iconset"
ICNS_PATH = ASSETS_DIR / "MacStats.icns"

ICONSET_SPECS = [
    ("icon_16x16.png", 16),
    ("icon_16x16@2x.png", 32),
    ("icon_32x32.png", 32),
    ("icon_32x32@2x.png", 64),
    ("icon_128x128.png", 128),
    ("icon_128x128@2x.png", 256),
    ("icon_256x256.png", 256),
    ("icon_256x256@2x.png", 512),
    ("icon_512x512.png", 512),
    ("icon_512x512@2x.png", 1024),
]


def _rgba(hex_color: str, alpha: float = 1.0) -> NSColor:
    """Convert #RRGGBB hex string into calibrated NSColor."""
    clean = hex_color.lstrip("#")
    r = int(clean[0:2], 16) / 255.0
    g = int(clean[2:4], 16) / 255.0
    b = int(clean[4:6], 16) / 255.0
    return NSColor.colorWithCalibratedRed_green_blue_alpha_(r, g, b, alpha)


def render_png(size: int, draw_fn: Callable[[float], None], out_path: Path) -> None:
    """Render square RGBA bitmap of exact pixel dimension size x size into PNG."""
    rep = (
        NSBitmapImageRep.alloc()
        .initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
            None, size, size, 8, 4, True, False, NSCalibratedRGBColorSpace, 0, 0
        )
    )
    rep.setSize_((size, size))
    ctx = NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(ctx)
    ctx.setShouldAntialias_(True)
    NSColor.clearColor().set()
    NSBezierPath.fillRect_(NSMakeRect(0, 0, size, size))

    draw_fn(float(size))

    ctx.flushGraphics()
    NSGraphicsContext.restoreGraphicsState()
    png_data = rep.representationUsingType_properties_(NSPNGFileType, {})
    out_path.parent.mkdir(parents=True, exist_ok=True)
    png_data.writeToFile_atomically_(str(out_path), True)


def draw_app_icon(size: float) -> None:
    """Draw utilitarian dark slate squircle with precision diamond telemetry pulse."""
    pad = size * 0.0976
    box = size - (2.0 * pad)
    radius = box * 0.2237
    rect = NSMakeRect(pad, pad, box, box)

    squircle = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(rect, radius, radius)
    gradient = NSGradient.alloc().initWithStartingColor_endingColor_(
        _rgba("#0b0f14"),
        _rgba("#141b24"),
    )
    gradient.drawInBezierPath_angle_(squircle, 115.0)

    border_w = max(1.0, size * 0.014)
    inset_rect = NSMakeRect(
        pad + border_w * 0.5,
        pad + border_w * 0.5,
        box - border_w,
        box - border_w,
    )
    border_r = max(1.0, radius - border_w * 0.5)
    border_path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(inset_rect, border_r, border_r)
    border_path.setLineWidth_(border_w)
    _rgba("#2b384c").setStroke()
    border_path.stroke()

    cx = size * 0.5
    cy = size * 0.5
    d = box * 0.29

    diamond = NSBezierPath.bezierPath()
    diamond.moveToPoint_(NSMakePoint(cx, cy + d))
    diamond.lineToPoint_(NSMakePoint(cx + d, cy))
    diamond.lineToPoint_(NSMakePoint(cx, cy - d))
    diamond.lineToPoint_(NSMakePoint(cx - d, cy))
    diamond.closePath()
    diamond.setLineWidth_(max(1.3, box * 0.044))
    diamond.setLineJoinStyle_(NSLineJoinStyleMiter)
    _rgba("#e2e8f0").setStroke()
    diamond.stroke()

    pulse = NSBezierPath.bezierPath()
    pulse.moveToPoint_(NSMakePoint(cx - d * 0.54, cy))
    pulse.lineToPoint_(NSMakePoint(cx - d * 0.24, cy))
    pulse.lineToPoint_(NSMakePoint(cx - d * 0.09, cy + d * 0.34))
    pulse.lineToPoint_(NSMakePoint(cx + d * 0.11, cy - d * 0.30))
    pulse.lineToPoint_(NSMakePoint(cx + d * 0.26, cy))
    pulse.lineToPoint_(NSMakePoint(cx + d * 0.54, cy))
    pulse.setLineWidth_(max(1.2, box * 0.038))
    pulse.setLineCapStyle_(NSLineCapStyleRound)
    pulse.setLineJoinStyle_(NSLineJoinStyleRound)
    _rgba("#f8fafc").setStroke()
    pulse.stroke()

    dot_r = max(1.3, box * 0.052)
    dot_x = pad + box * 0.785
    dot_y = pad + box * 0.785
    dot = NSBezierPath.bezierPathWithOvalInRect_(
        NSMakeRect(dot_x - dot_r, dot_y - dot_r, dot_r * 2.0, dot_r * 2.0)
    )
    _rgba("#22c55e").setFill()
    dot.fill()


def draw_menubar_template(size: float) -> None:
    """Draw monochrome black vector-sharp diamond + 3-segment pulse for template=True."""
    cx = size * 0.5
    cy = size * 0.5
    d = size * 0.38

    NSColor.blackColor().setStroke()

    diamond = NSBezierPath.bezierPath()
    diamond.moveToPoint_(NSMakePoint(cx, cy + d))
    diamond.lineToPoint_(NSMakePoint(cx + d, cy))
    diamond.lineToPoint_(NSMakePoint(cx, cy - d))
    diamond.lineToPoint_(NSMakePoint(cx - d, cy))
    diamond.closePath()
    diamond.setLineWidth_(max(1.3, size / 12.0))
    diamond.setLineJoinStyle_(NSLineJoinStyleMiter)
    diamond.stroke()

    pulse = NSBezierPath.bezierPath()
    pulse.moveToPoint_(NSMakePoint(cx - d * 0.54, cy))
    pulse.lineToPoint_(NSMakePoint(cx - d * 0.22, cy))
    pulse.lineToPoint_(NSMakePoint(cx - d * 0.07, cy + d * 0.34))
    pulse.lineToPoint_(NSMakePoint(cx + d * 0.11, cy - d * 0.30))
    pulse.lineToPoint_(NSMakePoint(cx + d * 0.24, cy))
    pulse.lineToPoint_(NSMakePoint(cx + d * 0.54, cy))
    pulse.setLineWidth_(max(1.15, size / 13.0))
    pulse.setLineCapStyle_(NSLineCapStyleRound)
    pulse.setLineJoinStyle_(NSLineJoinStyleRound)
    pulse.stroke()


def main() -> int:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    if ICONSET_DIR.exists():
        shutil.rmtree(ICONSET_DIR)
    ICONSET_DIR.mkdir(parents=True, exist_ok=True)

    for filename, px in ICONSET_SPECS:
        render_png(px, draw_app_icon, ICONSET_DIR / filename)

    subprocess.run(
        ["iconutil", "-c", "icns", str(ICONSET_DIR), "-o", str(ICNS_PATH)],
        check=True,
    )
    shutil.rmtree(ICONSET_DIR)

    render_png(18, draw_menubar_template, ASSETS_DIR / "menubarTemplate.png")
    render_png(36, draw_menubar_template, ASSETS_DIR / "menubarTemplate@2x.png")
    print(f"Generated: {ICNS_PATH}, menubarTemplate.png, menubarTemplate@2x.png")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
