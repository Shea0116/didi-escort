import Foundation
import ImageIO
import Vision

// Exit 2 for an unsupported image and 1 for an unavailable recognition engine.
func recognizeMedicineLabel() throws -> [String]? {
    let bytes = FileHandle.standardInput.readDataToEndOfFile()
    let options = [kCGImageSourceShouldCache: false] as CFDictionary
    let formats = ["public.jpeg", "public.png", "public.heic", "public.heif"]
    guard let source = CGImageSourceCreateWithData(bytes as CFData, options),
          let format = CGImageSourceGetType(source),
          formats.contains(format as String),
          CGImageSourceGetCount(source) == 1,
          let properties = CGImageSourceCopyPropertiesAtIndex(source, 0, options) as? [CFString: Any],
          let width = properties[kCGImagePropertyPixelWidth] as? Int,
          let height = properties[kCGImagePropertyPixelHeight] as? Int,
          width > 0, height > 0, width <= 16_384, height <= 16_384,
          width * height <= 60_000_000 else { return nil }

    let thumbnailOptions = [
        kCGImageSourceCreateThumbnailFromImageAlways: true,
        kCGImageSourceCreateThumbnailWithTransform: true,
        kCGImageSourceThumbnailMaxPixelSize: 2600,
    ] as CFDictionary
    guard let image = CGImageSourceCreateThumbnailAtIndex(source, 0, thumbnailOptions) else {
        return nil
    }

    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["zh-Hans", "en-US"]
    request.usesLanguageCorrection = false
    try VNImageRequestHandler(cgImage: image).perform([request])
    return (request.results ?? []).prefix(60).compactMap {
        $0.topCandidates(1).first.map { String($0.string.prefix(200)) }
    }
}

do {
    guard let lines = try recognizeMedicineLabel() else { exit(2) }
    FileHandle.standardOutput.write(try JSONEncoder().encode(lines))
} catch {
    exit(1)
}
