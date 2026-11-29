package com.example.fastcam

/** Table coordinate convention and the ordered face-off circle calibration targets. */
object TableGeometry {
    const val UNITS = "circle_units"
    val REFERENCE_POINTS = listOf(0.0 to 0.0, 1.0 to 0.0, 1.0 to 1.0, 0.0 to 1.0)
    val LABELS = listOf("ROBOT end, LEFT circle", "ROBOT end, RIGHT circle",
                        "HUMAN end, RIGHT circle", "HUMAN end, LEFT circle")

    /**
     * Measured centre-to-centre distances between face-off circles: [acrossMm] between the two
     * circles at one end, [alongMm] from a robot-end circle to the human-end circle on its side.
     */
    data class Spacing(val acrossMm: Double, val alongMm: Double) {
        init { require(acrossMm > 0 && alongMm > 0) { "Distances must be positive" } }
    }

    /** Circle units -> output units: mm from the robot-left circle once [spacing] is known. */
    fun toOutput(x: Double, y: Double, spacing: Spacing?): Pair<Double, Double> =
        if (spacing == null) x to y else x * spacing.acrossMm to y * spacing.alongMm

    fun units(spacing: Spacing?): String = if (spacing == null) UNITS else "mm"
}
