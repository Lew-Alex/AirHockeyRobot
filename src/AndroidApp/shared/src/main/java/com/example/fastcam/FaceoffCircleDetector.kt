package com.example.fastcam

import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt
import kotlin.math.sin
import kotlin.math.sqrt

/**
 * Finds the four face-off circles in an upright RGBA image (top row first, x right, y down).
 *
 * The circles are dark rings printed on the light table. Pixels darker than their
 * neighbourhood are grouped into connected blobs, and a blob counts as a ring only if
 * its pixels lie on a thin ellipse all the way round. Colour only rules out non-red rings.
 * The robot end is assumed to be at the bottom of the image (camera behind the robot).
 */
object FaceoffCircleDetector {
    /** Ellipse fitted to one ring, in image pixels; [spread] is the ring's relative thickness. */
    data class Ring(val x: Double, val y: Double, val semiMajor: Double, val semiMinor: Double,
                    val pixels: Int, val spread: Double)

    sealed class Result {
        /** [circles] are in TableGeometry.REFERENCE_POINTS order; [rings] are all ring candidates. */
        data class Ok(val circles: List<Ring>, val rings: List<Ring>) : Result()
        data class Failed(val reason: String, val rings: List<Ring>) : Result()
    }

    private const val DARK_PERCENT = 78         // darker than 78% of the local mean brightness
    private const val MIN_CONTRAST = 14         // and at least this many grey levels darker
    private const val MAX_SPREAD = 0.13         // ring thickness / radius, as a standard deviation
    private const val ANGLE_BINS = 24
    private const val MIN_COVERED_BINS = 21     // tolerates small gaps in the printed ring
    private const val MIN_REDNESS = 6.0         // mean red - max(green, blue) over the ring
    private const val MIN_AXIS_RATIO = 0.3      // flattest ellipse accepted (very oblique view)

    fun detect(rgba: ByteArray, width: Int, height: Int, rowStride: Int = width * 4): Result {
        require(width > 0 && height > 0 && rowStride >= width * 4) { "Bad image size" }
        require(rgba.size >= rowStride * (height - 1) + width * 4) { "Image buffer too small" }
        require(width.toLong() * height <= 8_000_000L) { "Image too large" }
        val n = width * height
        val luma = IntArray(n)
        val redness = IntArray(n)
        for (y in 0 until height) {
            var i = y * rowStride
            for (x in 0 until width) {
                val r = rgba[i].toInt() and 255
                val g = rgba[i + 1].toInt() and 255
                val b = rgba[i + 2].toInt() and 255
                luma[y * width + x] = (77 * r + 150 * g + 29 * b) shr 8
                redness[y * width + x] = r - max(g, b)
                i += 4
            }
        }
        // Integral image so each pixel's local mean costs four lookups.
        val stride = width + 1
        val integral = IntArray(stride * (height + 1))
        for (y in 0 until height) {
            var row = 0
            for (x in 0 until width) {
                row += luma[y * width + x]
                integral[(y + 1) * stride + x + 1] = integral[y * stride + x + 1] + row
            }
        }
        val radius = max(6, (max(width, height) * 0.02).roundToInt())
        val dark = BooleanArray(n)
        for (y in 0 until height) {
            val y0 = max(0, y - radius); val y1 = min(height, y + radius + 1)
            for (x in 0 until width) {
                val x0 = max(0, x - radius); val x1 = min(width, x + radius + 1)
                val sum = integral[y1 * stride + x1] - integral[y0 * stride + x1] -
                    integral[y1 * stride + x0] + integral[y0 * stride + x0]
                val mean = sum / ((y1 - y0) * (x1 - x0))
                val l = luma[y * width + x]
                dark[y * width + x] = l * 100 < mean * DARK_PERCENT && mean - l >= MIN_CONTRAST
            }
        }

        val shortSide = min(width, height)
        val minSemiAxis = max(5.0, max(width, height) * 0.008)
        val maxSemiAxis = shortSide * 0.3
        val maxPixels = (2 * PI * maxSemiAxis * maxSemiAxis * 0.5).toInt()
        val visited = BooleanArray(n)
        val members = IntArray(n)
        val rings = mutableListOf<Ring>()
        for (start in 0 until n) {
            if (!dark[start] || visited[start]) continue
            // 8-connected flood fill; members doubles as the stack.
            var count = 0; var head = 0
            members[count++] = start; visited[start] = true
            var minX = width; var maxX = -1; var minY = height; var maxY = -1
            while (head < count) {
                val p = members[head++]
                val px = p % width; val py = p / width
                if (px < minX) minX = px; if (px > maxX) maxX = px
                if (py < minY) minY = py; if (py > maxY) maxY = py
                for (dy in -1..1) {
                    val qy = py + dy
                    if (qy < 0 || qy >= height) continue
                    for (dx in -1..1) {
                        val qx = px + dx
                        if (qx < 0 || qx >= width) continue
                        val q = qy * width + qx
                        if (dark[q] && !visited[q]) { visited[q] = true; members[count++] = q }
                    }
                }
            }
            if (count < 40 || count > maxPixels) continue
            if (maxX - minX < 2 * minSemiAxis || maxY - minY < 2 * minSemiAxis * MIN_AXIS_RATIO) continue
            if (maxX - minX > 2.6 * maxSemiAxis || maxY - minY > 2.6 * maxSemiAxis) continue
            ringOf(members, count, width, redness, minSemiAxis, maxSemiAxis)?.let { rings.add(it) }
        }
        val merged = mergeConcentric(rings)
        return choose(merged)
    }

    /** Fits an ellipse from second moments; for a thin ring of semi-axes a, b the variances are a²/2 and b²/2. */
    private fun ringOf(members: IntArray, count: Int, width: Int, redness: IntArray,
                       minSemiAxis: Double, maxSemiAxis: Double): Ring? {
        var sx = 0.0; var sy = 0.0; var red = 0.0
        for (k in 0 until count) {
            val p = members[k]
            sx += p % width; sy += p / width; red += redness[p]
        }
        if (red / count < MIN_REDNESS) return null
        val cx = sx / count; val cy = sy / count
        var sxx = 0.0; var syy = 0.0; var sxy = 0.0
        for (k in 0 until count) {
            val dx = members[k] % width - cx; val dy = members[k] / width - cy
            sxx += dx * dx; syy += dy * dy; sxy += dx * dy
        }
        sxx /= count; syy /= count; sxy /= count
        val half = (sxx + syy) / 2
        val disc = sqrt(max(0.0, (sxx - syy) * (sxx - syy) / 4 + sxy * sxy))
        val a = sqrt(2 * (half + disc)); val b = sqrt(2 * max(0.0, half - disc))
        if (b < minSemiAxis * MIN_AXIS_RATIO || a < minSemiAxis || a > maxSemiAxis || b / a < MIN_AXIS_RATIO) return null
        val theta = 0.5 * atan2(2 * sxy, sxx - syy)
        val c = cos(theta); val s = sin(theta)
        var sum = 0.0; var sumSq = 0.0; var inner = 0
        var bins = 0
        for (k in 0 until count) {
            val dx = members[k] % width - cx; val dy = members[k] / width - cy
            val u = (dx * c + dy * s) / a; val v = (-dx * s + dy * c) / b
            val rho = sqrt(u * u + v * v)
            sum += rho; sumSq += rho * rho
            if (rho < 0.6) inner++
            val bin = ((atan2(v, u) + PI) / (2 * PI) * ANGLE_BINS).toInt().coerceIn(0, ANGLE_BINS - 1)
            bins = bins or (1 shl bin)
        }
        val mean = sum / count
        val spread = sqrt(max(0.0, sumSq / count - mean * mean)) / mean
        if (spread > MAX_SPREAD || Integer.bitCount(bins) < MIN_COVERED_BINS || inner > count / 50) return null
        return Ring(cx, cy, a, b, count, spread)
    }

    /** The printed circle is two concentric rings; merge any rings sharing a centre. */
    private fun mergeConcentric(rings: List<Ring>): List<Ring> {
        val out = mutableListOf<Ring>()
        for (ring in rings.sortedByDescending { it.pixels }) {
            val i = out.indexOfFirst {
                val dx = it.x - ring.x; val dy = it.y - ring.y
                dx * dx + dy * dy < (0.25 * it.semiMajor) * (0.25 * it.semiMajor)
            }
            if (i < 0) { out.add(ring); continue }
            val o = out[i]
            val total = o.pixels + ring.pixels
            out[i] = Ring((o.x * o.pixels + ring.x * ring.pixels) / total,
                (o.y * o.pixels + ring.y * ring.pixels) / total,
                max(o.semiMajor, ring.semiMajor), max(o.semiMinor, ring.semiMinor),
                total, min(o.spread, ring.spread))
        }
        return out
    }

    /** Picks the four rings that best form two similar pairs, robot pair at the bottom. */
    private fun choose(rings: List<Ring>): Result {
        if (rings.size < 4) return Result.Failed(
            "Found ${rings.size} of 4 face-off circles. Keep all four in view and clear of pucks, mallets and hands.", rings)
        val pool = rings.sortedByDescending { it.pixels }.take(10)
        var best: List<Ring>? = null
        var bestScore = Double.MAX_VALUE
        for (i in pool.indices) for (j in i + 1 until pool.size)
            for (k in j + 1 until pool.size) for (l in k + 1 until pool.size) {
                val byY = listOf(pool[i], pool[j], pool[k], pool[l]).sortedBy { it.y }
                val (humanLeft, humanRight) = byY.take(2).sortedBy { it.x }
                val (robotLeft, robotRight) = byY.drop(2).sortedBy { it.x }
                val ordered = listOf(robotLeft, robotRight, humanRight, humanLeft)
                val score = score(ordered) ?: continue
                if (score < bestScore) { bestScore = score; best = ordered }
            }
        return best?.let { Result.Ok(it, rings) } ?: Result.Failed(
            "Found ${rings.size} circle-like rings, but no four form the face-off pattern. " +
                "Stand behind the robot with the whole table in view.", rings)
    }

    private fun score(q: List<Ring>): Double? {
        val (rl, rr, hr, hl) = q
        val size = q.maxOf { it.semiMajor }
        if (min(rl.y, rr.y) - max(hl.y, hr.y) < size) return null      // two distinct rows
        if (rr.x - rl.x < 2 * size || hr.x - hl.x < 2 * size) return null // two distinct columns
        var sign = 0.0
        for (i in 0..3) {
            val a = q[i]; val b = q[(i + 1) % 4]; val c = q[(i + 2) % 4]
            val cross = (b.x - a.x) * (c.y - b.y) - (b.y - a.y) * (c.x - b.x)
            if (sign == 0.0) sign = cross else if (cross * sign <= 0) return null
        }
        val robotSize = (rl.semiMajor + rr.semiMajor) / 2
        val humanSize = (hl.semiMajor + hr.semiMajor) / 2
        val robotMatch = min(rl.semiMajor, rr.semiMajor) / max(rl.semiMajor, rr.semiMajor)
        val humanMatch = min(hl.semiMajor, hr.semiMajor) / max(hl.semiMajor, hr.semiMajor)
        if (robotMatch < 0.7 || humanMatch < 0.7) return null
        if (humanSize > 1.25 * robotSize) return null // the far pair cannot look much larger
        return (1 - robotMatch) + (1 - humanMatch) + q.sumOf { it.spread } / 4 +
            abs(1 - (rr.x - rl.x) / (hr.x - hl.x) * humanSize / robotSize) * 0.5
    }
}
