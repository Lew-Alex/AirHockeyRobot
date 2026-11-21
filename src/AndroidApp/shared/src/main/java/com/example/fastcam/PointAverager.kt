package com.example.fastcam

import kotlin.math.sqrt

/** Averages detections over a settle window; the window extends until enough samples arrive. */
class PointAverager(private val windowNs: Long = 500_000_000L, private val minSamples: Int = 30,
                    private val maxSpreadPx: Double = 3.0, private val timeoutNs: Long = 3_000_000_000L) {
    sealed class Result {
        data class Ok(val x: Double, val y: Double, val samples: Int, val spreadPx: Double) : Result()
        data class Failed(val reason: String) : Result()
    }

    private var start = -1L
    private var firstDetected = -1L
    private val xs = ArrayList<Double>()
    private val ys = ArrayList<Double>()
    private var result: Result? = null

    /** Feed every analysed frame; x/y null when not detected. Returns non-null once finished. */
    fun add(timestampNs: Long, x: Double?, y: Double?): Result? {
        result?.let { return it }
        if (start < 0) start = timestampNs
        if (x != null && y != null) {
            if (firstDetected < 0) firstDetected = timestampNs
            xs.add(x); ys.add(y)
        }
        val count = xs.size
        if (count >= minSamples && timestampNs - firstDetected >= windowNs) {
            var meanX = 0.0; var meanY = 0.0
            for (i in 0 until count) { meanX += xs[i]; meanY += ys[i] }
            meanX /= count; meanY /= count
            var spread = 0.0
            for (i in 0 until count) {
                val dx = xs[i] - meanX; val dy = ys[i] - meanY
                spread = maxOf(spread, sqrt(dx * dx + dy * dy))
            }
            result = if (spread > maxSpreadPx) Result.Failed("Puck moved; keep hands clear")
                     else Result.Ok(meanX, meanY, count, spread)
        } else if (timestampNs - start >= timeoutNs) {
            result = if (count == 0) Result.Failed("Puck not detected") else Result.Failed("Too few detections")
        }
        return result
    }
}
