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
    NSFont,
    NSFontAttributeName,
    NSForegroundColorAttributeName,
    NSGradient,
    NSGraphicsContext,
    NSLineCapStyleRound,
    NSLineJoinStyleMiter,
    NSLineJoinStyleRound,
    NSPNGFileType,
    NSShadow,
)
from Foundation import NSAttributedString, NSMakePoint, NSMakeRect, NSMakeSize  # type: ignore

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


def render_png(
    size: int,
    draw_fn: Callable[[float, float], None],
    out_path: Path,
    height: int | None = None,
    scale: int = 1,
) -> None:
    """Render RGBA bitmap of exact pixel dimension (size*scale) x (height*scale) into PNG."""
    h = height if height is not None else size
    px_w = size * scale
    px_h = h * scale
    rep = (
        NSBitmapImageRep.alloc()
        .initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
            None, px_w, px_h, 8, 4, True, False, NSCalibratedRGBColorSpace, 0, 0
        )
    )
    rep.setSize_((size, h))
    ctx = NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(ctx)
    ctx.setShouldAntialias_(True)
    NSColor.clearColor().set()
    NSBezierPath.fillRect_(NSMakeRect(0, 0, size, h))

    draw_fn(float(size), float(h))

    ctx.flushGraphics()
    NSGraphicsContext.restoreGraphicsState()
    png_data = rep.representationUsingType_properties_(NSPNGFileType, {})
    out_path.parent.mkdir(parents=True, exist_ok=True)
    png_data.writeToFile_atomically_(str(out_path), True)


def draw_app_icon(size: float, _height: float = 0.0) -> None:
    """Draw Apple HIG 82.4% squircle with subtle drop shadow and precision diamond pulse."""
    margin = size * 0.088
    box = size - (2.0 * margin)
    radius = box * 0.225
    rect = NSMakeRect(margin, margin, box, box)

    squircle = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(rect, radius, radius)

    if size >= 32.0:
        NSGraphicsContext.saveGraphicsState()
        shadow = NSShadow.alloc().init()
        shadow.setShadowOffset_(NSMakeSize(0.0, -size * 0.018))
        shadow.setShadowBlurRadius_(size * 0.032)
        shadow.setShadowColor_(NSColor.blackColor().colorWithAlphaComponent_(0.38))
        shadow.set()
        _rgba("#0B0B0D").setFill()
        squircle.fill()
        NSGraphicsContext.restoreGraphicsState()

    gradient = NSGradient.alloc().initWithStartingColor_endingColor_(
        _rgba("#0B0B0D"),
        _rgba("#181A20"),
    )
    gradient.drawInBezierPath_angle_(squircle, 115.0)

    border_w = max(1.0, size * 0.012)
    inset_rect = NSMakeRect(
        margin + border_w * 0.5,
        margin + border_w * 0.5,
        box - border_w,
        box - border_w,
    )
    border_r = max(1.0, radius - border_w * 0.5)
    border_path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(inset_rect, border_r, border_r)
    border_path.setLineWidth_(border_w)
    _rgba("#2C3240").setStroke()
    border_path.stroke()

    cx = size * 0.5
    cy = size * 0.5
    d = box * 0.30

    diamond = NSBezierPath.bezierPath()
    diamond.moveToPoint_(NSMakePoint(cx, cy + d))
    diamond.lineToPoint_(NSMakePoint(cx + d, cy))
    diamond.lineToPoint_(NSMakePoint(cx, cy - d))
    diamond.lineToPoint_(NSMakePoint(cx - d, cy))
    diamond.closePath()
    diamond.setLineWidth_(max(1.3, box * 0.044))
    diamond.setLineJoinStyle_(NSLineJoinStyleMiter)
    _rgba("#F5F5F7").setStroke()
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
    _rgba("#FFFFFF").setStroke()
    pulse.stroke()

    dot_r = max(1.3, box * 0.052)
    dot_x = margin + box * 0.785
    dot_y = margin + box * 0.785
    dot = NSBezierPath.bezierPathWithOvalInRect_(
        NSMakeRect(dot_x - dot_r, dot_y - dot_r, dot_r * 2.0, dot_r * 2.0)
    )
    _rgba("#34C759").setFill()
    dot.fill()


def draw_menubar_template(size: float, _height: float = 0.0) -> None:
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


def draw_dmg_background(width: float, height: float) -> None:
    """Draw 600x360 dark #0B0B0D DMG background aligned to Finder 165/435 x 185 icons."""
    _rgba("#0B0B0D").setFill()
    NSBezierPath.fillRect_(NSMakeRect(0, 0, width, height))

    # Centered subtle top header label.
    try:
        mono_font = NSFont.monospacedSystemFontOfSize_weight_(12.0, 0.2)
    except Exception:
        mono_font = NSFont.systemFontOfSize_(12.0)
    top_label = NSAttributedString.alloc().initWithString_attributes_(
        "mac-stats · by iMono",
        {NSFontAttributeName: mono_font, NSForegroundColorAttributeName: _rgba("#7C7C82")},
    )
    tsize = top_label.size()
    top_label.drawAtPoint_(NSMakePoint((width - tsize.width) * 0.5, height - 42.0))

    # Subtle 1px divider below top strip.
    _rgba("#1E1E24").setStroke()
    rule = NSBezierPath.bezierPath()
    rule.moveToPoint_(NSMakePoint(56.0, height - 58.0))
    rule.lineToPoint_(NSMakePoint(width - 56.0, height - 58.0))
    rule.setLineWidth_(1.0)
    rule.stroke()

    # Centered left-to-right chevron arrow aligned with Finder y=185 (Cocoa y=360-185=175).
    cx = width * 0.5
    cy = height - 185.0
    _rgba("#007AFF").setStroke()
    shaft = NSBezierPath.bezierPath()
    shaft.moveToPoint_(NSMakePoint(cx - 26.0, cy))
    shaft.lineToPoint_(NSMakePoint(cx + 22.0, cy))
    shaft.setLineWidth_(2.2)
    shaft.setLineCapStyle_(NSLineCapStyleRound)
    shaft.stroke()

    chevron = NSBezierPath.bezierPath()
    chevron.moveToPoint_(NSMakePoint(cx + 12.0, cy + 9.0))
    chevron.lineToPoint_(NSMakePoint(cx + 24.0, cy))
    chevron.lineToPoint_(NSMakePoint(cx + 12.0, cy - 9.0))
    chevron.setLineWidth_(2.2)
    chevron.setLineCapStyle_(NSLineCapStyleRound)
    chevron.setLineJoinStyle_(NSLineJoinStyleRound)
    chevron.stroke()

    # Subtle bottom instruction caption.
    cap_font = NSFont.systemFontOfSize_(13.0)
    cap_label = NSAttributedString.alloc().initWithString_attributes_(
        "Drag MacStats to Applications",
        {NSFontAttributeName: cap_font, NSForegroundColorAttributeName: _rgba("#A1A1A6")},
    )
    csize = cap_label.size()
    cap_label.drawAtPoint_(NSMakePoint((width - csize.width) * 0.5, 42.0))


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
    render_png(600, draw_dmg_background, ASSETS_DIR / "dmg-background.png", height=360, scale=2)
    print(f"Generated: {ICNS_PATH}, menubarTemplate.png, menubarTemplate@2x.png, dmg-background.png")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
