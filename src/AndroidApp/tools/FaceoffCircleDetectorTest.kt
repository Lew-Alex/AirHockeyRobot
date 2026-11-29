package com.example.fastcam

import java.awt.BasicStroke
import java.awt.Color
import java.awt.RenderingHints
import java.awt.geom.Ellipse2D
import java.awt.image.BufferedImage
import java.io.File
import javax.imageio.ImageIO
import kotlin.math.abs
import kotlin.math.hypot

/**
 * Executable checks for FaceoffCircleDetector: a synthetic table, then any real frames given
 * as arguments (PNG/JPEG, upright, robot end at the bottom). `--debug DIR` writes overlays.
 */
object FaceoffCircleDetectorTest {
    /** Circle centres of the frames in tools/testdata, checked by eye on overlays. */
    private val FIXTURE_CENTRES = mapOf(
        "table_frame_1.jpg" to listOf(267.4 to 688.5, 494.5 to 692.7, 477.7 to 342.9, 291.2 to 338.1),
        "table_frame_2.jpg" to listOf(262.4 to 689.5, 490.0 to 696.0, 476.9 to 344.6, 291.1 to 339.3))

    @JvmStatic
    fun main(args: Array<String>) {
        val debugIndex = args.indexOf("--debug")
        val debugDir = if (debugIndex >= 0) File(args[debugIndex + 1]).apply { mkdirs() } else null
        val frames = args.filterIndexed { i, _ -> i != debugIndex && i != debugIndex + 1 }

        synthetic(debugDir)
        val failures = frames.mapNotNull { path ->
            try { real(File(path), debugDir); null } catch (e: IllegalStateException) { e.message }
        }
        check(failures.isEmpty()) { "Failed frames:\n" + failures.joinToString("\n") }
        println("FaceoffCircleDetectorTest passed (${frames.size} real frame(s)).")
    }

    private fun synthetic(debugDir: File?) {
        val image = BufferedImage(720, 1280, BufferedImage.TYPE_INT_RGB)
        val g = image.createGraphics()
        g.setRenderingHint(RenderingHints.KEY_ANTIALIASING, RenderingHints.VALUE_ANTIALIAS_ON)
        g.color = Color(40, 34, 28); g.fillRect(0, 0, 720, 1280)          // carpet
        g.color = Color(192, 185, 178); g.fillRect(140, 220, 440, 820)    // table
        // Expected centres in REFERENCE_POINTS order: robot pair low and larger.
        val expected = listOf(266.0 to 860.0, 476.0 to 862.0, 460.0 to 400.0, 290.0 to 398.0)
        val sizes = listOf(52.0 to 40.0, 52.0 to 40.0, 44.0 to 31.0, 44.0 to 31.0)
        for ((c, s) in expected.zip(sizes)) {
            g.color = Color(60, 40, 38); g.stroke = BasicStroke(2f)
            g.draw(Ellipse2D.Double(c.first - s.first, c.second - s.second, 2 * s.first, 2 * s.second))
            g.color = Color(110, 40, 36); g.stroke = BasicStroke(4f)
            g.draw(Ellipse2D.Double(c.first - s.first * 0.86, c.second - s.second * 0.86,
                1.72 * s.first, 1.72 * s.second))
            g.color = Color(90, 90, 88); g.stroke = BasicStroke(3f)
            g.drawLine((c.first - 20).toInt(), (c.second - 12).toInt(), (c.first - 8).toInt(), (c.second - 4).toInt())
            g.drawLine((c.first + 20).toInt(), (c.second + 12).toInt(), (c.first + 8).toInt(), (c.second + 4).toInt())
        }
        // Distractors: filled red goal, red rail, an open arc and a small grey puck shadow.
        g.color = Color(143, 55, 48); g.fillArc(290, 990, 140, 100, 0, 180)
        g.fillRect(140, 220, 10, 820)
        g.color = Color(100, 40, 36); g.stroke = BasicStroke(4f); g.drawArc(320, 560, 90, 70, 30, 200)
        g.color = Color(110, 108, 104); g.stroke = BasicStroke(4f); g.drawOval(200, 600, 36, 30)
        g.dispose()

        val result = FaceoffCircleDetector.detect(rgbaOf(image), image.width, image.height)
        debugDir?.let { overlay(image, result, File(it, "synthetic.png")) }
        check(result is FaceoffCircleDetector.Result.Ok) { "synthetic: $result" }
        for ((ring, e) in result.circles.zip(expected))
            check(hypot(ring.x - e.first, ring.y - e.second) < 1.0) { "synthetic centre $e: $ring" }

        // Hiding one circle must fail with a readable count, not pick a distractor.
        val g2 = image.createGraphics()
        g2.color = Color(192, 185, 178); g2.fillRect(400, 340, 130, 120); g2.dispose()
        val hidden = FaceoffCircleDetector.detect(rgbaOf(image), image.width, image.height)
        check(hidden is FaceoffCircleDetector.Result.Failed && hidden.reason.contains("3 of 4")) {
            "one hidden circle: $hidden"
        }
    }

    private fun real(file: File, debugDir: File?) {
        val image = ImageIO.read(file) ?: error("Cannot read $file")
        val started = System.nanoTime()
        val result = FaceoffCircleDetector.detect(rgbaOf(image), image.width, image.height)
        val ms = (System.nanoTime() - started) / 1e6
        debugDir?.let { overlay(image, result, File(it, file.nameWithoutExtension + "-circles.png")) }
        val rings = when (result) {
            is FaceoffCircleDetector.Result.Ok -> result.rings
            is FaceoffCircleDetector.Result.Failed -> result.rings
        }
        println("${file.name}: ${"%.0f".format(ms)} ms, ${rings.size} ring candidate(s)")
        for (r in rings) println("  ring (%.1f, %.1f) axes %.1f x %.1f px=%d spread=%.3f"
            .format(r.x, r.y, r.semiMajor, r.semiMinor, r.pixels, r.spread))
        check(result is FaceoffCircleDetector.Result.Ok) { "${file.name}: ${(result as FaceoffCircleDetector.Result.Failed).reason}" }
        for ((label, r) in TableGeometry.LABELS.zip(result.circles))
            println("  %-24s (%.1f, %.1f)".format(label, r.x, r.y))
        FIXTURE_CENTRES[file.name]?.zip(result.circles)?.forEach { (e, r) ->
            check(hypot(r.x - e.first, r.y - e.second) < 2.0) { "${file.name}: expected $e, got $r" }
        }
        // A real camera above the table must give a calibration that is not mirrored.
        val points = result.circles.map { it.x to it.y }
        val calibration = TableCalibration.solve(points, TableGeometry.REFERENCE_POINTS, 1L)
        val robot = result.circles[0]; val human = result.circles[3]
        check(robot.semiMajor >= human.semiMajor * 0.95) { "robot pair should look nearer: $robot $human" }
        check(calibration.toTable(points[0].first, points[0].second)!!.let { abs(it.first) < 1e-6 })
    }

    private fun rgbaOf(image: BufferedImage): ByteArray {
        val out = ByteArray(image.width * image.height * 4)
        var i = 0
        for (y in 0 until image.height) for (x in 0 until image.width) {
            val p = image.getRGB(x, y)
            out[i] = (p shr 16).toByte(); out[i + 1] = (p shr 8).toByte(); out[i + 2] = p.toByte(); out[i + 3] = -1
            i += 4
        }
        return out
    }

    private fun overlay(image: BufferedImage, result: FaceoffCircleDetector.Result, file: File) {
        val copy = BufferedImage(image.width, image.height, BufferedImage.TYPE_INT_RGB)
        val g = copy.createGraphics()
        g.drawImage(image, 0, 0, null)
        g.setRenderingHint(RenderingHints.KEY_ANTIALIASING, RenderingHints.VALUE_ANTIALIAS_ON)
        val rings = if (result is FaceoffCircleDetector.Result.Ok) result.rings else (result as FaceoffCircleDetector.Result.Failed).rings
        g.stroke = BasicStroke(1.5f); g.color = Color.ORANGE
        for (r in rings) g.draw(Ellipse2D.Double(r.x - r.semiMajor, r.y - r.semiMinor, 2 * r.semiMajor, 2 * r.semiMinor))
        if (result is FaceoffCircleDetector.Result.Ok) {
            g.color = Color.CYAN; g.stroke = BasicStroke(2f)
            for ((i, r) in result.circles.withIndex()) {
                g.fillOval((r.x - 3).toInt(), (r.y - 3).toInt(), 7, 7)
                g.drawString("${i + 1}", (r.x + 6).toFloat(), (r.y - 6).toFloat())
            }
        }
        g.dispose()
        ImageIO.write(copy, "png", file)
    }
}
