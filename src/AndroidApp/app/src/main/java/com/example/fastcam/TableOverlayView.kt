package com.example.fastcam

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.util.AttributeSet
import android.view.View

/** Calibration dots and the table grid, in normalized preview coordinates like the ring. */
class TableOverlayView(context: Context, attrs: AttributeSet? = null) : View(context, attrs) {
    private val density = resources.displayMetrics.density
    private val linePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.CYAN
        style = Paint.Style.STROKE
        strokeWidth = 2f * density
    }
    private val dotPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.YELLOW
        style = Paint.Style.FILL
    }
    private val textPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.YELLOW
        textSize = 14f * density
        textAlign = Paint.Align.CENTER
        setShadowLayer(3f * density, 0f, 0f, Color.BLACK)
    }
    private var points = emptyList<Pair<Double, Double>>()
    private var lines = emptyList<DoubleArray>()
    private var labels = emptyList<Pair<String, Pair<Double, Double>>>()

    fun setCapturedPoints(points: List<Pair<Double, Double>>) {
        this.points = points
        invalidate()
    }

    fun setGrid(lines: List<DoubleArray>, labels: List<Pair<String, Pair<Double, Double>>>) {
        this.lines = lines
        this.labels = labels
        invalidate()
    }

    fun clear() {
        points = emptyList()
        lines = emptyList()
        labels = emptyList()
        invalidate()
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        for (line in lines)
            canvas.drawLine((line[0] * width).toFloat(), (line[1] * height).toFloat(),
                (line[2] * width).toFloat(), (line[3] * height).toFloat(), linePaint)
        for ((index, point) in points.withIndex()) {
            val x = (point.first * width).toFloat()
            val y = (point.second * height).toFloat()
            canvas.drawCircle(x, y, 5f * density, dotPaint)
            canvas.drawText("${index + 1}", x, y - 8f * density, textPaint)
        }
        for ((text, point) in labels)
            canvas.drawText(text, (point.first * width).toFloat(), (point.second * height).toFloat(), textPaint)
    }
}
