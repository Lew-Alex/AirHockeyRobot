package com.example.fastcam

import kotlin.math.abs

/** Dependency-free executable checks for TableCalibration and PointAverager. */
object TableCalibrationTest {
    @JvmStatic
    fun main(args: Array<String>) {
        // A plausible table->sensor homography with non-trivial perspective terms. Like a real
        // camera looking down, it flips winding: image y points down, table y points away.
        val m = doubleArrayOf(400.0, 50.0, 320.0,
                              30.0, -380.0, 600.0,
                              0.02, -0.01, 1.0)
        fun forward(x: Double, y: Double): Pair<Double, Double> {
            val w = m[6] * x + m[7] * y + m[8]
            return ((m[0] * x + m[1] * y + m[2]) / w) to ((m[3] * x + m[4] * y + m[5]) / w)
        }
        val quad = TableGeometry.REFERENCE_POINTS.map { forward(it.first, it.second) }

        // Top-down view of the unit square: only the y axis flips.
        val flipped = TableGeometry.REFERENCE_POINTS.map { it.first to 1.0 - it.second }
        val identity = TableCalibration.solve(flipped, TableGeometry.REFERENCE_POINTS, 1L)
        check(identity.rmsError == null) { "4-point solve must not report an rms error" }
        for (p in TableGeometry.REFERENCE_POINTS + listOf(0.5 to 0.5, 0.25 to 0.75))
            checkClose(p, identity.toTable(p.first, 1.0 - p.second), "flipped $p")

        // A perspective-mapped quad is recovered exactly, including non-fit points.
        val calibration = TableCalibration.solve(quad, TableGeometry.REFERENCE_POINTS, 2L)
        check(calibration.rmsError == null)
        for (p in TableGeometry.REFERENCE_POINTS + listOf(0.5 to 0.5, 0.2 to 0.8, 0.9 to 0.1)) {
            val sensor = forward(p.first, p.second)
            val mapped = calibration.toTable(sensor.first, sensor.second)
            checkClose(p, mapped, "toTable $p")
            checkClose(sensor, calibration.toSensor(mapped!!.first, mapped.second), "toSensor(toTable) $p")
        }

        // Six points with small deterministic noise: non-null, small rms error.
        val tables6 = TableGeometry.REFERENCE_POINTS + listOf(0.5 to 0.5, 0.25 to 0.75)
        val noise = listOf(0.4 to -0.3, -0.2 to 0.5, 0.3 to 0.1, -0.4 to -0.2, 0.1 to 0.3, -0.3 to 0.4)
        val sensors6 = tables6.mapIndexed { i, p ->
            val s = forward(p.first, p.second)
            (s.first + noise[i].first) to (s.second + noise[i].second)
        }
        val noisy = TableCalibration.solve(sensors6, tables6, 3L)
        check(noisy.rmsError != null && noisy.rmsError!! > 0.0 && noisy.rmsError!! < 0.01) {
            "unexpected rms error: ${noisy.rmsError}"
        }

        // Rejection messages.
        checkFails("at least 4") {
            TableCalibration.solve(quad.take(3), TableGeometry.REFERENCE_POINTS.take(3), 4L)
        }
        checkFails("same spot") {
            TableCalibration.solve(listOf(quad[0], quad[0], quad[2], quad[3]),
                TableGeometry.REFERENCE_POINTS, 5L)
        }
        checkFails("almost in a line") {
            val line = listOf(100.0 to 200.0, 300.0 to 200.0, 500.0 to 200.0, 700.0 to 200.0)
            TableCalibration.solve(line, TableGeometry.REFERENCE_POINTS, 6L)
        }
        checkFails("crossed order") {
            TableCalibration.solve(listOf(quad[0], quad[2], quad[1], quad[3]),
                TableGeometry.REFERENCE_POINTS, 7L)
        }
        checkFails("mirrored") {
            TableCalibration.solve(listOf(quad[0], quad[3], quad[2], quad[1]),
                TableGeometry.REFERENCE_POINTS, 8L)
        }

        // Output units: circle units until the spacing is measured, then mm.
        check(TableGeometry.toOutput(0.5, 0.25, null) == (0.5 to 0.25))
        check(TableGeometry.units(null) == "circle_units")
        val spacing = TableGeometry.Spacing(400.0, 800.0)
        check(TableGeometry.toOutput(0.5, 0.25, spacing) == (200.0 to 200.0))
        check(TableGeometry.units(spacing) == "mm")
        checkFails("positive") { TableGeometry.Spacing(0.0, 800.0) }

        // PointAverager: steady puck returns the mean once window and samples are met.
        val steady = PointAverager()
        var result: PointAverager.Result? = null
        var t = 0L
        while (result == null && t < 3_000_000_000L) {
            result = steady.add(t, 100.0 + (t % 3) * 0.5, 200.0)
            t += 5_000_000L
        }
        check(result is PointAverager.Result.Ok) { "steady puck: $result" }
        result as PointAverager.Result.Ok
        check(abs(result.x - 100.5) < 0.01 && abs(result.y - 200.0) < 0.01) { "steady mean: $result" }
        check(result.samples >= 30 && result.spreadPx <= 3.0)

        // A 30 fps feed still collects enough samples; the window just runs longer.
        val slow = PointAverager()
        var r2: PointAverager.Result? = null
        var t2 = 0L
        while (r2 == null && t2 < 3_000_000_000L) {
            r2 = slow.add(t2, 50.0, 60.0)
            t2 += 33_333_333L
        }
        check(r2 is PointAverager.Result.Ok) { "30 fps feed: $r2" }

        // Moving puck is rejected with its own message.
        val moving = PointAverager()
        var r3: PointAverager.Result? = null
        var t3 = 0L
        var i = 0
        while (r3 == null && t3 < 3_000_000_000L) {
            r3 = moving.add(t3, 100.0 + if (i % 2 == 0) 5.0 else -5.0, 200.0)
            t3 += 10_000_000L; i++
        }
        checkFailsResult("Puck moved", r3)

        // Intermittent detections until timeout.
        val sparse = PointAverager()
        var r4: PointAverager.Result? = null
        var t4 = 0L
        while (r4 == null && t4 < 4_000_000_000L) {
            r4 = sparse.add(t4, if (t4 % 200_000_000L == 0L) 100.0 else null, 200.0)
            t4 += 10_000_000L
        }
        checkFailsResult("Too few detections", r4)

        // No detections at all.
        val blind = PointAverager()
        var r5: PointAverager.Result? = null
        var t5 = 0L
        while (r5 == null && t5 < 4_000_000_000L) {
            r5 = blind.add(t5, null, null)
            t5 += 10_000_000L
        }
        checkFailsResult("Puck not detected", r5)

        println("TableCalibrationTest passed.")
    }

    private fun checkClose(expected: Pair<Double, Double>?, actual: Pair<Double, Double>?, context: String) {
        check(expected != null && actual != null &&
            abs(expected.first - actual.first) < 1e-9 &&
            abs(expected.second - actual.second) < 1e-9) {
            "$context: expected=$expected actual=$actual"
        }
    }

    private fun checkFailsResult(messagePart: String, result: PointAverager.Result?) {
        check(result is PointAverager.Result.Failed && result.reason.contains(messagePart)) {
            "expected failure containing '$messagePart', got $result"
        }
    }

    private inline fun checkFails(messagePart: String, action: () -> Unit) {
        try {
            action()
            error("Expected IllegalArgumentException containing '$messagePart'")
        } catch (e: IllegalArgumentException) {
            check(e.message.orEmpty().contains(messagePart)) { "Unexpected error: ${e.message}" }
        }
    }
}
