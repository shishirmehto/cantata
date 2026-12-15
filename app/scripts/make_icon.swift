#!/usr/bin/env swift
// Generate Cantata's macOS AppIcon.icns from the brand Cue geometry (see brand/README.md).
// Usage: swift app/scripts/make_icon.swift [output.icns]
import AppKit
import CoreGraphics
import Foundation

let outPath = CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : "app/Resources/AppIcon.icns"

func color(_ hex: UInt32, alpha: CGFloat = 1.0) -> CGColor {
    CGColor(
        colorSpace: CGColorSpace(name: CGColorSpace.sRGB)!,
        components: [
            CGFloat((hex >> 16) & 0xFF) / 255.0,
            CGFloat((hex >> 8) & 0xFF) / 255.0,
            CGFloat(hex & 0xFF) / 255.0,
            alpha,
        ]
    )!
}

func drawIcon(size px: Int) -> NSBitmapImageRep {
    let s = CGFloat(px)
    let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil,
        pixelsWide: px,
        pixelsHigh: px,
        bitsPerSample: 8,
        samplesPerPixel: 4,
        hasAlpha: true,
        isPlanar: false,
        colorSpaceName: .deviceRGB,
        bytesPerRow: 0,
        bitsPerPixel: 0
    )!
    rep.size = NSSize(width: s, height: s)

    NSGraphicsContext.saveGraphicsState()
    let ctx = NSGraphicsContext(bitmapImageRep: rep)!.cgContext
    let cs = CGColorSpace(name: CGColorSpace.sRGB)!

    // Flip to top-left origin so CueShape coordinates match SwiftUI directly.
    ctx.translateBy(x: 0, y: s)
    ctx.scaleBy(x: 1, y: -1)

    // Standard macOS Big Sur+ icon inset (~9.7% margin, continuous-feel rounded rect).
    let inset = s * (100.0 / 1024.0)
    let box = CGRect(x: inset, y: inset, width: s - 2 * inset, height: s - 2 * inset)
    let radius = box.width * 0.225
    let squircle = CGPath(roundedRect: box, cornerWidth: radius, cornerHeight: radius, transform: nil)

    // Subtle outer elevation shadow.
    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -s * 0.018), blur: s * 0.032, color: color(0x000000, alpha: 0.32))
    ctx.addPath(squircle)
    ctx.setFillColor(color(0x140F2B))
    ctx.fillPath()
    ctx.restoreGState()

    // Clip to squircle for background + glow + rim.
    ctx.saveGState()
    ctx.addPath(squircle)
    ctx.clip()

    // Nocturne night-plum gradient background.
    let bgGrad = CGGradient(
        colorsSpace: cs,
        colors: [color(0x241B48), color(0x140F2B), color(0x0B0918)] as CFArray,
        locations: [0.0, 0.55, 1.0]
    )!
    ctx.drawLinearGradient(
        bgGrad,
        start: CGPoint(x: box.minX, y: box.minY),
        end: CGPoint(x: box.maxX, y: box.maxY),
        options: []
    )

    // Soft violet ambient glow behind the Cue.
    let glowGrad = CGGradient(
        colorsSpace: cs,
        colors: [color(0x6A4CF5, alpha: 0.42), color(0x6A4CF5, alpha: 0.12), color(0x6A4CF5, alpha: 0.0)] as CFArray,
        locations: [0.0, 0.45, 1.0]
    )!
    let glowCenter = CGPoint(x: box.midX + box.width * 0.04, y: box.midY + box.height * 0.06)
    ctx.drawRadialGradient(
        glowGrad,
        startCenter: glowCenter,
        startRadius: 0,
        endCenter: glowCenter,
        endRadius: box.width * 0.58,
        options: []
    )

    // Subtle crisp glass inner rim.
    ctx.addPath(squircle)
    ctx.setStrokeColor(color(0xFFFFFF, alpha: 0.14))
    ctx.setLineWidth(max(1.0, s * 0.008))
    ctx.strokePath()

    // The Cue (CueShape in BuddyViews.swift): 28x28 box, tail tip (3,3), bubble 6.5...25.5, radius 7.
    let markBox = box.width * 0.74
    let markOrigin = CGPoint(x: box.midX - markBox * 0.54, y: box.midY - markBox * 0.54)
    let k = markBox / 28.0
    func pt(_ x: CGFloat, _ y: CGFloat) -> CGPoint {
        CGPoint(x: markOrigin.x + x * k, y: markOrigin.y + y * k)
    }

    let cue = CGMutablePath()
    cue.move(to: pt(3, 3))
    cue.addLine(to: pt(13, 6.5))
    cue.addLine(to: pt(18.5, 6.5))
    cue.addArc(center: pt(18.5, 13.5), radius: 7 * k, startAngle: -.pi / 2, endAngle: 0, clockwise: false)
    cue.addLine(to: pt(25.5, 18.5))
    cue.addArc(center: pt(18.5, 18.5), radius: 7 * k, startAngle: 0, endAngle: .pi / 2, clockwise: false)
    cue.addLine(to: pt(13.5, 25.5))
    cue.addArc(center: pt(13.5, 18.5), radius: 7 * k, startAngle: .pi / 2, endAngle: .pi, clockwise: false)
    cue.addLine(to: pt(6.5, 13))
    cue.closeSubpath()

    // Glow under the Cue.
    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -s * 0.02), blur: s * 0.05, color: color(0x5236E0, alpha: 0.55))
    ctx.addPath(cue)
    ctx.setFillColor(color(0x6A4CF5))
    ctx.fillPath()
    ctx.restoreGState()

    // Violet gradient fill.
    ctx.saveGState()
    ctx.addPath(cue)
    ctx.clip()
    let cueGrad = CGGradient(
        colorsSpace: cs,
        colors: [color(0xA08BFF), color(0x6A4CF5), color(0x4F33D6)] as CFArray,
        locations: [0.0, 0.52, 1.0]
    )!
    ctx.drawLinearGradient(cueGrad, start: pt(3, 3), end: pt(25, 25), options: [])
    ctx.restoreGState()

    // Three voice bars.
    ctx.setFillColor(color(0xFFFFFF, alpha: 0.94))
    for (x, y, h) in [(11.4, 13.2, 6.0), (14.9, 10.6, 11.2), (18.4, 12.4, 7.6)] as [(CGFloat, CGFloat, CGFloat)] {
        let r = CGRect(x: pt(x, y).x, y: pt(x, y).y, width: 2.2 * k, height: h * k)
        ctx.addPath(CGPath(roundedRect: r, cornerWidth: 1.1 * k, cornerHeight: 1.1 * k, transform: nil))
        ctx.fillPath()
    }

    // Crisp edge for legibility at 16px/32px.
    ctx.addPath(cue)
    ctx.setStrokeColor(color(0xFFFFFF, alpha: 0.22))
    ctx.setLineWidth(max(0.75, s * 0.005))
    ctx.strokePath()

    ctx.restoreGState()  // unclip squircle
    NSGraphicsContext.restoreGraphicsState()
    return rep
}

let fm = FileManager.default
let tmpDir = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent("Cantata-\(ProcessInfo.processInfo.processIdentifier).iconset")
try? fm.removeItem(at: tmpDir)
try fm.createDirectory(at: tmpDir, withIntermediateDirectories: true)

// iconset names: icon_<pt>x<pt>.png and the 2x variant with an "@2x" suffix.
let specs: [(String, Int)] = [16, 32, 128, 256, 512].flatMap { pt in
    [1, 2].map { scale in ("icon_\(pt)x\(pt)\(scale == 2 ? "@" + "2x" : "").png", pt * scale) }
}

for (name, px) in specs {
    let rep = drawIcon(size: px)
    let data = rep.representation(using: .png, properties: [:])!
    try data.write(to: tmpDir.appendingPathComponent(name))
}

let outURL = URL(fileURLWithPath: outPath)
try fm.createDirectory(at: outURL.deletingLastPathComponent(), withIntermediateDirectories: true)

let proc = Process()
proc.executableURL = URL(fileURLWithPath: "/usr/bin/iconutil")
proc.arguments = ["-c", "icns", tmpDir.path, "-o", outURL.path]
try proc.run()
proc.waitUntilExit()
guard proc.terminationStatus == 0 else {
    fputs("iconutil failed with status \(proc.terminationStatus)\n", stderr)
    exit(1)
}

// Keep a 512px preview copy only if CANTATA_ICON_PREVIEW is set.
if let preview = ProcessInfo.processInfo.environment["CANTATA_ICON_PREVIEW"], !preview.isEmpty {
    try? fm.removeItem(atPath: preview)
    try fm.copyItem(at: tmpDir.appendingPathComponent("icon_512x512.png"), to: URL(fileURLWithPath: preview))
}

try? fm.removeItem(at: tmpDir)
print("wrote \(outURL.path)")
