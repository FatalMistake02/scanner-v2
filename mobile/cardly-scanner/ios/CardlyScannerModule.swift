import CoreGraphics
import CryptoKit
import ExpoModulesCore
import Foundation
import ImageIO

public final class CardlyScannerModule: Module {
  private let lock = NSLock()
  private let scanQueue = DispatchQueue(label: "net.cardlyapp.scanner", qos: .userInitiated)
  private var index: OpaquePointer?

  public func definition() -> ModuleDefinition {
    Name("CardlyScanner")

    AsyncFunction("open") { (path: String) throws in
      let url = try localFileURL(path)
      self.lock.lock()
      defer { self.lock.unlock() }
      var message = [CChar](repeating: 0, count: 512)
      let replacement = url.withUnsafeFileSystemRepresentation { filename -> OpaquePointer? in
        guard let filename else { return nil }
        return message.withUnsafeMutableBufferPointer { buffer in
          cardly_index_open(filename, buffer.baseAddress, buffer.count)
        }
      }
      guard let replacement else {
        let details = String(decoding: message.prefix(while: { $0 != 0 }).map { UInt8(bitPattern: $0) }, as: UTF8.self)
        throw ScannerException(details.isEmpty ? "Cardly could not open the scanner pack." : details)
      }
      self.closeIndex()
      self.index = replacement
    }.runOnQueue(scanQueue)

    AsyncFunction("scan") { (uri: String, guide: [String: Double]?) throws -> [[String: Any]] in
      self.lock.lock()
      defer { self.lock.unlock() }
      guard let index = self.index else {
        throw ScannerException("Open a Cardly scanner pack before scanning.")
      }
      return try scanPhoto(index: index, url: localFileURL(uri), guide: guide)
    }.runOnQueue(scanQueue)

    AsyncFunction("sha256") { (path: String) throws -> String in
      let file = try FileHandle(forReadingFrom: localFileURL(path))
      defer { try? file.close() }
      var hasher = SHA256()
      while true {
        let readData = try autoreleasepool {
          guard let bytes = try file.read(upToCount: 64 * 1024), !bytes.isEmpty else { return false }
          hasher.update(data: bytes)
          return true
        }
        if !readData { break }
      }
      return hasher.finalize().map { String(format: "%02x", $0) }.joined()
    }.runOnQueue(scanQueue)

    AsyncFunction("close") {
      self.lock.lock()
      defer { self.lock.unlock() }
      self.closeIndex()
    }.runOnQueue(scanQueue)

    OnDestroy {
      self.lock.lock()
      defer { self.lock.unlock() }
      self.closeIndex()
    }
  }

  private func closeIndex() {
    if let index { cardly_index_close(index) }
    index = nil
  }
}

private let maxImageSide = 1280
private let resultLimit = 5

private func localFileURL(_ value: String) throws -> URL {
  guard !value.utf8.contains(0) else { throw ScannerException("Use a valid absolute file path.") }
  if value.hasPrefix("/") { return URL(fileURLWithPath: value) }
  guard let url = URL(string: value), url.isFileURL, url.path.hasPrefix("/"),
        !url.path.utf8.contains(0), url.host == nil || url.host == "" || url.host == "localhost" else {
    throw ScannerException("Use a local file path or file URI.")
  }
  return url
}

private func scanPhoto(index: OpaquePointer, url: URL, guide: [String: Double]?) throws -> [[String: Any]] {
  let sourceOptions = [kCGImageSourceShouldCache: false] as CFDictionary
  let options = [
    kCGImageSourceCreateThumbnailFromImageAlways: true,
    kCGImageSourceCreateThumbnailWithTransform: true,
    kCGImageSourceThumbnailMaxPixelSize: maxImageSide,
    kCGImageSourceShouldCacheImmediately: true
  ] as CFDictionary
  guard let source = CGImageSourceCreateWithURL(url as CFURL, sourceOptions),
        let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options),
        let sRGB = CGColorSpace(name: CGColorSpace.sRGB) else {
    throw ScannerException("Cardly could not decode the photo.")
  }
  let width = image.width
  let height = image.height
  let stride = width * 4
  let quad = try guide.map { try guideQuad($0, width: width, height: height) } ?? []
  let format = CGBitmapInfo.byteOrder32Big.rawValue | CGImageAlphaInfo.premultipliedLast.rawValue
  var pixels = [UInt8](repeating: 0, count: stride * height)
  var matches = [CardlyMatch](repeating: CardlyMatch(), count: resultLimit)
  let count: Int32 = try pixels.withUnsafeMutableBufferPointer { bytes in
    guard let imageContext = CGContext(data: bytes.baseAddress, width: width, height: height,
          bitsPerComponent: 8, bytesPerRow: stride, space: sRGB, bitmapInfo: format) else {
      throw ScannerException("Cardly could not read the image pixels.")
    }
    imageContext.draw(image, in: CGRect(x: 0, y: 0, width: CGFloat(width), height: CGFloat(height)))
    return quad.withUnsafeBufferPointer { points in
      matches.withUnsafeMutableBufferPointer { results in
        cardly_scan(index, bytes.baseAddress, Int32(width), Int32(height), Int32(stride), 4,
                    points.isEmpty ? nil : points.baseAddress, Int32(resultLimit), results.baseAddress)
      }
    }
  }
  guard count >= 0 && count <= Int32(resultLimit) else {
    throw ScannerException("Cardly could not scan this image.")
  }
  return try matches.prefix(Int(count)).map { match in
    guard let rawId = match.id, let id = String(validatingUTF8: rawId) else {
      throw ScannerException("The scanner pack has an invalid card ID.")
    }
    return ["id": id, "score": Double(match.score), "accepted": match.accepted != 0]
  }
}

private func guideQuad(_ guide: [String: Double], width: Int, height: Int) throws -> [Float] {
  guard let left = guide["x"], let top = guide["y"],
        let guideWidth = guide["width"], let guideHeight = guide["height"],
        left >= 0, top >= 0, guideWidth > 0, guideHeight > 0,
        left + guideWidth <= 1, top + guideHeight <= 1 else {
    throw ScannerException("The guide must have positive dimensions and fit inside the normalized image.")
  }
  let x0 = Float(left * Double(width - 1))
  let y0 = Float(top * Double(height - 1))
  let x1 = Float((left + guideWidth) * Double(width - 1))
  let y1 = Float((top + guideHeight) * Double(height - 1))
  return [x0, y0, x1, y0, x1, y1, x0, y1]
}

private final class ScannerException: GenericException<String> {
  override var reason: String { param }
}
