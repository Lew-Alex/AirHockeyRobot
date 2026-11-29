package com.example.fastcam

import kotlin.math.abs
import kotlin.math.sqrt

/** Homography between native sensor pixels and table coordinates, plus its inverse. */
class TableCalibration private constructor(private val h: DoubleArray, private val inverse: DoubleArray,
                                           val rmsError: Double?, val id: Long) {
    /** Sensor pixel -> table coordinates; null when the point is on the horizon line. */
    fun toTable(x: Double, y: Double): Pair<Double, Double>? = project(h, x, y)

    /** Table coordinates -> sensor pixel; null when the point is on the horizon line. */
    fun toSensor(tx: Double, ty: Double): Pair<Double, Double>? = project(inverse, tx, ty)

    companion object {
        private fun project(m: DoubleArray, x: Double, y: Double): Pair<Double, Double>? {
            val w = m[6] * x + m[7] * y + m[8]
            if (abs(w) < 1e-12 * (abs(m[6] * x) + abs(m[7] * y) + abs(m[8]))) return null
            return ((m[0] * x + m[1] * y + m[2]) / w) to ((m[3] * x + m[4] * y + m[5]) / w)
        }

        /** Throws IllegalArgumentException with a user-readable message when the points are unusable. */
        fun solve(sensorPoints: List<Pair<Double, Double>>, tablePoints: List<Pair<Double, Double>>,
                  id: Long): TableCalibration {
            require(sensorPoints.size == tablePoints.size && sensorPoints.size >= 4) {
                "Need the same number of pixel and table points, at least 4"
            }
            var minX = Double.MAX_VALUE; var maxX = -Double.MAX_VALUE
            var minY = Double.MAX_VALUE; var maxY = -Double.MAX_VALUE
            for (p in sensorPoints) {
                minX = minOf(minX, p.first); maxX = maxOf(maxX, p.first)
                minY = minOf(minY, p.second); maxY = maxOf(maxY, p.second)
            }
            val diagonal = sqrt((maxX - minX) * (maxX - minX) + (maxY - minY) * (maxY - minY))
            for (i in sensorPoints.indices) for (j in i + 1 until sensorPoints.size) {
                val dx = sensorPoints[i].first - sensorPoints[j].first
                val dy = sensorPoints[i].second - sensorPoints[j].second
                require(dx * dx + dy * dy >= 0.0025 * diagonal * diagonal) {
                    "Two points are almost the same spot"
                }
            }
            val quad = sensorPoints.take(4)
            val crosses = DoubleArray(4)
            for (i in 0..3) {
                val a = quad[i]; val b = quad[(i + 1) % 4]; val c = quad[(i + 2) % 4]
                crosses[i] = (b.first - a.first) * (c.second - b.second) -
                    (b.second - a.second) * (c.first - b.first)
            }
            require(crosses.none { abs(it) < 1e-3 * diagonal * diagonal }) {
                "Points are almost in a line"
            }
            require(crosses.all { it > 0 } || crosses.all { it < 0 }) {
                "Points do not form a convex shape; the circles were visited in a crossed order"
            }
            // shortcut: a 180-degree mix-up (robot/human ends swapped) keeps the winding sign; the overlay labels reveal it
            // Image y points down while table y points away from the robot, so a camera looking
            // down at the table always reverses the winding between the two point lists.
            require(signedArea(quad) * signedArea(tablePoints.take(4)) < 0) {
                "Points are mirrored; the circles were visited in the wrong order"
            }
            val (ts, sensors) = normalize(sensorPoints)
            val (tt, tables) = normalize(tablePoints)
            val ata = DoubleArray(64)
            val atb = DoubleArray(8)
            for (i in sensors.indices) {
                val x = sensors[i].first; val y = sensors[i].second
                val u = tables[i].first; val v = tables[i].second
                val rows = arrayOf(
                    doubleArrayOf(x, y, 1.0, 0.0, 0.0, 0.0, -u * x, -u * y),
                    doubleArrayOf(0.0, 0.0, 0.0, x, y, 1.0, -v * x, -v * y))
                val rhs = doubleArrayOf(u, v)
                for (r in 0..1) for (a in 0..7) {
                    atb[a] += rows[r][a] * rhs[r]
                    for (b in a..7) ata[a * 8 + b] += rows[r][a] * rows[r][b]
                }
            }
            for (a in 0..7) for (b in 0 until a) ata[a * 8 + b] = ata[b * 8 + a]
            val solved = gaussian(ata, atb)
            val fit = doubleArrayOf(solved[0], solved[1], solved[2],
                                    solved[3], solved[4], solved[5],
                                    solved[6], solved[7], 1.0)
            val h = multiply(invert3(tt), multiply(fit, ts))
            if (abs(h[8]) > 1e-12) for (i in 0..8) h[i] /= h[8]
            val rms = if (sensorPoints.size == 4) null else {
                var sum = 0.0
                for (i in sensorPoints.indices) {
                    val mapped = project(h, sensorPoints[i].first, sensorPoints[i].second)
                    if (mapped != null) {
                        val dx = mapped.first - tablePoints[i].first
                        val dy = mapped.second - tablePoints[i].second
                        sum += dx * dx + dy * dy
                    }
                }
                sqrt(sum / sensorPoints.size)
            }
            return TableCalibration(h, invert3(h), rms, id)
        }

        /** Hartley normalisation: centroid to origin, mean distance from it sqrt(2). */
        private fun normalize(points: List<Pair<Double, Double>>): Pair<DoubleArray, List<Pair<Double, Double>>> {
            var cx = 0.0; var cy = 0.0
            for (p in points) { cx += p.first; cy += p.second }
            cx /= points.size; cy /= points.size
            var distance = 0.0
            for (p in points)
                distance += sqrt((p.first - cx) * (p.first - cx) + (p.second - cy) * (p.second - cy))
            val s = if (distance > 1e-12) sqrt(2.0) * points.size / distance else 1.0
            val t = doubleArrayOf(s, 0.0, -s * cx, 0.0, s, -s * cy, 0.0, 0.0, 1.0)
            return t to points.map { ((it.first - cx) * s) to ((it.second - cy) * s) }
        }

        private fun signedArea(quad: List<Pair<Double, Double>>): Double {
            var sum = 0.0
            for (i in quad.indices) {
                val a = quad[i]; val b = quad[(i + 1) % quad.size]
                sum += a.first * b.second - b.first * a.second
            }
            return sum / 2
        }

        /** Gaussian elimination with partial pivoting on the normal equations A^T A h = A^T b. */
        private fun gaussian(a: DoubleArray, b: DoubleArray): DoubleArray {
            val n = b.size
            for (col in 0 until n) {
                var pivot = col
                for (row in col + 1 until n)
                    if (abs(a[row * n + col]) > abs(a[pivot * n + col])) pivot = row
                val p = a[pivot * n + col]
                require(abs(p) >= 1e-10) { "Points are almost in a line" }
                if (pivot != col) {
                    for (k in col until n) {
                        val swap = a[col * n + k]; a[col * n + k] = a[pivot * n + k]; a[pivot * n + k] = swap
                    }
                    val swap = b[col]; b[col] = b[pivot]; b[pivot] = swap
                }
                for (row in col + 1 until n) {
                    val factor = a[row * n + col] / p
                    for (k in col until n) a[row * n + k] -= factor * a[col * n + k]
                    b[row] -= factor * b[col]
                }
            }
            val x = DoubleArray(n)
            for (row in n - 1 downTo 0) {
                var sum = b[row]
                for (k in row + 1 until n) sum -= a[row * n + k] * x[k]
                x[row] = sum / a[row * n + row]
            }
            return x
        }

        private fun multiply(a: DoubleArray, b: DoubleArray): DoubleArray {
            val out = DoubleArray(9)
            for (r in 0..2) for (c in 0..2)
                out[r * 3 + c] = a[r * 3] * b[c] + a[r * 3 + 1] * b[3 + c] + a[r * 3 + 2] * b[6 + c]
            return out
        }

        /** Adjugate over determinant. */
        private fun invert3(m: DoubleArray): DoubleArray {
            val c00 = m[4] * m[8] - m[5] * m[7]
            val c01 = m[5] * m[6] - m[3] * m[8]
            val c02 = m[3] * m[7] - m[4] * m[6]
            val c10 = m[2] * m[7] - m[1] * m[8]
            val c11 = m[0] * m[8] - m[2] * m[6]
            val c12 = m[1] * m[6] - m[0] * m[7]
            val c20 = m[1] * m[5] - m[2] * m[4]
            val c21 = m[2] * m[3] - m[0] * m[5]
            val c22 = m[0] * m[4] - m[1] * m[3]
            val det = m[0] * c00 + m[1] * c01 + m[2] * c02
            return doubleArrayOf(c00 / det, c10 / det, c20 / det,
                                 c01 / det, c11 / det, c21 / det,
                                 c02 / det, c12 / det, c22 / det)
        }
    }
}
