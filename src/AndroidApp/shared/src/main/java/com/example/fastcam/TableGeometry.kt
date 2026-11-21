package com.example.fastcam

/** Table coordinate convention and the ordered face-off circle calibration targets. */
object TableGeometry {
    const val UNITS = "circle_units"            // becomes "mm" once measured
    val REFERENCE_POINTS = listOf(0.0 to 0.0, 1.0 to 0.0, 1.0 to 1.0, 0.0 to 1.0)
    val LABELS = listOf("ROBOT end, LEFT circle", "ROBOT end, RIGHT circle",
                        "HUMAN end, RIGHT circle", "HUMAN end, LEFT circle")
}
