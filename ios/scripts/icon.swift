import AppKit
import CoreText
let size = 1024
let color = CGColor(red: 0.12, green: 0.39, blue: 0.32, alpha: 1)
let context = CGContext(data: nil, width: size, height: size, bitsPerComponent: 8, bytesPerRow: 0,
    space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
context.setFillColor(color); context.fill(CGRect(x: 0, y: 0, width: size, height: size))
let font = CTFontCreateWithName("PingFangTC-Semibold" as CFString, 570, nil)
let text = NSAttributedString(string: "聲", attributes: [.font: font, .foregroundColor: NSColor.white])
let line = CTLineCreateWithAttributedString(text)
let rect = CTLineGetBoundsWithOptions(line, .useGlyphPathBounds)
context.textPosition = CGPoint(x: (1024-rect.width)/2-rect.origin.x, y: (1024-rect.height)/2-rect.origin.y+20)
CTLineDraw(line, context)
let image = context.makeImage()!
let bitmap = NSBitmapImageRep(cgImage: image)
try bitmap.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
