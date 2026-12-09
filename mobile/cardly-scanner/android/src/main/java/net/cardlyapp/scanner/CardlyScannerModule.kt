package net.cardlyapp.scanner

import android.content.ContentResolver
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.ColorSpace
import android.graphics.ImageDecoder
import android.graphics.Matrix
import android.media.ExifInterface
import android.net.Uri
import android.os.Build
import expo.modules.kotlin.modules.Module
import expo.modules.kotlin.modules.ModuleDefinition
import java.io.File
import java.io.InputStream
import java.security.MessageDigest
import kotlin.math.roundToInt

class CardlyScannerModule : Module() {
  private val lock = Any()
  private var index = 0L

  override fun definition() = ModuleDefinition {
    Name("CardlyScanner")

    AsyncFunction("open") { path: String ->
      synchronized(lock) {
        val file = localFile(path)
        val replacement = CardlyScannerNative.openIndex(file.path.toByteArray(Charsets.UTF_8))
        closeIndex()
        index = replacement
      }
    }

    AsyncFunction("scan") { uri: String, guide: Map<String, Double>? ->
      synchronized(lock) {
        check(index != 0L) { "Open a Cardly scanner pack before scanning." }
        val bitmap = decodeImage(uri, appContext.reactContext?.contentResolver)
        try {
          val quad = guide?.let { guideQuad(it, bitmap.width, bitmap.height) }
          val ids = arrayOfNulls<ByteArray>(resultLimit)
          val scores = FloatArray(resultLimit)
          val accepted = BooleanArray(resultLimit)
          val count = CardlyScannerNative.scanBitmap(index, bitmap, quad, ids, scores, accepted)
          List(count) { i ->
            mapOf(
              "id" to checkNotNull(ids[i]).toString(Charsets.UTF_8),
              "score" to scores[i].toDouble(),
              "accepted" to accepted[i]
            )
          }
        } finally {
          bitmap.recycle()
        }
      }
    }

    AsyncFunction("sha256") { path: String ->
      val digest = MessageDigest.getInstance("SHA-256")
      val buffer = ByteArray(64 * 1024)
      localFile(path).inputStream().use { stream ->
        while (true) {
          val bytesRead = stream.read(buffer)
          if (bytesRead < 0) break
          digest.update(buffer, 0, bytesRead)
        }
      }
      digest.digest().joinToString("") { byte -> "%02x".format(byte.toInt() and 0xff) }
    }

    AsyncFunction("close") {
      synchronized(lock) { closeIndex() }
    }

    OnDestroy {
      synchronized(lock) { closeIndex() }
    }
  }

  private fun closeIndex() {
    if (index != 0L) {
      CardlyScannerNative.closeIndex(index)
      index = 0L
    }
  }
}

private const val resultLimit = 5
private const val maxImageSide = 1280

private object CardlyScannerNative {
  init {
    System.loadLibrary("cardly_scanner")
  }

  external fun openIndex(path: ByteArray): Long
  external fun closeIndex(index: Long)
  external fun scanBitmap(
    index: Long,
    bitmap: Bitmap,
    quad: FloatArray?,
    ids: Array<ByteArray?>,
    scores: FloatArray,
    accepted: BooleanArray
  ): Int
}

private fun localFile(value: String): File {
  val uri = Uri.parse(value)
  val file = when (uri.scheme) {
    null -> File(value)
    "file" -> {
      require(uri.authority.isNullOrEmpty() || uri.authority == "localhost") {
        "Use a local file path or file URI."
      }
      File(requireNotNull(uri.path) { "The file URI has no path." })
    }
    else -> throw IllegalArgumentException("Use a local file path or file URI.")
  }
  require(file.isAbsolute && !file.path.contains('\u0000')) { "Use a valid absolute file path." }
  return file
}

private fun decodeImage(value: String, resolver: ContentResolver?): Bitmap {
  val uri = Uri.parse(value)
  val file = if (uri.scheme == ContentResolver.SCHEME_CONTENT) null else localFile(value)
  val bitmap = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
    val source = if (file == null) {
      ImageDecoder.createSource(checkNotNull(resolver) { "Cardly cannot access this photo URI." }, uri)
    } else {
      ImageDecoder.createSource(file)
    }
    ImageDecoder.decodeBitmap(source) { decoder, info, _ ->
      decoder.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
      decoder.setTargetColorSpace(ColorSpace.get(ColorSpace.Named.SRGB))
      val (width, height) = boundedSize(info.size.width, info.size.height)
      if (width != info.size.width || height != info.size.height) decoder.setTargetSize(width, height)
    }
  } else {
    decodeOlderAndroid {
      if (file != null) file.inputStream()
      else checkNotNull(resolver?.openInputStream(uri)) { "Cardly cannot open this photo URI." }
    }
  }
  if (bitmap.config == Bitmap.Config.ARGB_8888) return bitmap
  return try {
    checkNotNull(bitmap.copy(Bitmap.Config.ARGB_8888, false)) { "Cardly could not read the image pixels." }
  } finally {
    bitmap.recycle()
  }
}

private fun decodeOlderAndroid(openStream: () -> InputStream): Bitmap {
  val options = BitmapFactory.Options().apply { inJustDecodeBounds = true }
  openStream().use { BitmapFactory.decodeStream(it, null, options) }
  require(options.outWidth > 0 && options.outHeight > 0) { "Cardly could not decode the photo." }
  val longest = maxOf(options.outWidth, options.outHeight)
  options.inSampleSize = 1
  while (longest / options.inSampleSize >= 2 * maxImageSide) options.inSampleSize *= 2
  options.inJustDecodeBounds = false
  options.inPreferredConfig = Bitmap.Config.ARGB_8888
  val orientation = openStream().use { stream ->
    try {
      ExifInterface(stream).getAttributeInt(ExifInterface.TAG_ORIENTATION, ExifInterface.ORIENTATION_NORMAL)
    } catch (_: java.io.IOException) {
      ExifInterface.ORIENTATION_NORMAL
    }
  }
  val decoded = requireNotNull(openStream().use { BitmapFactory.decodeStream(it, null, options) }) {
    "Cardly could not decode the photo."
  }
  val (width, height) = boundedSize(decoded.width, decoded.height)
  val transform = Matrix().apply {
    when (orientation) {
      ExifInterface.ORIENTATION_FLIP_HORIZONTAL -> setScale(-1f, 1f)
      ExifInterface.ORIENTATION_ROTATE_180 -> setRotate(180f)
      ExifInterface.ORIENTATION_FLIP_VERTICAL -> setScale(1f, -1f)
      ExifInterface.ORIENTATION_TRANSPOSE -> {
        setRotate(90f)
        postScale(-1f, 1f)
      }
      ExifInterface.ORIENTATION_ROTATE_90 -> setRotate(90f)
      ExifInterface.ORIENTATION_TRANSVERSE -> {
        setRotate(-90f)
        postScale(-1f, 1f)
      }
      ExifInterface.ORIENTATION_ROTATE_270 -> setRotate(-90f)
    }
    postScale(width.toFloat() / decoded.width, height.toFloat() / decoded.height)
  }
  var result: Bitmap? = null
  try {
    result = Bitmap.createBitmap(decoded, 0, 0, decoded.width, decoded.height, transform, true)
    return result
  } finally {
    if (result != decoded) decoded.recycle()
  }
}

private fun boundedSize(width: Int, height: Int): Pair<Int, Int> {
  val longest = maxOf(width, height)
  if (longest <= maxImageSide) return width to height
  val scale = maxImageSide.toDouble() / longest
  return maxOf(1, (width * scale).roundToInt()) to maxOf(1, (height * scale).roundToInt())
}

private fun guideQuad(guide: Map<String, Double>, width: Int, height: Int): FloatArray {
  val left = guide["x"] ?: Double.NaN
  val top = guide["y"] ?: Double.NaN
  val guideWidth = guide["width"] ?: Double.NaN
  val guideHeight = guide["height"] ?: Double.NaN
  val right = left + guideWidth
  val bottom = top + guideHeight
  require(left >= 0 && top >= 0 && guideWidth > 0 && guideHeight > 0 && right <= 1 && bottom <= 1) {
    "The guide must have positive dimensions and fit inside the normalized image."
  }
  val x0 = (left * (width - 1)).toFloat()
  val y0 = (top * (height - 1)).toFloat()
  val x1 = (right * (width - 1)).toFloat()
  val y1 = (bottom * (height - 1)).toFloat()
  return floatArrayOf(x0, y0, x1, y0, x1, y1, x0, y1)
}
