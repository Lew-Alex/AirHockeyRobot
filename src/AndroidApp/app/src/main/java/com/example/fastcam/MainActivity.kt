package com.example.fastcam

import android.Manifest
import android.annotation.SuppressLint
import android.content.pm.PackageManager
import android.graphics.Matrix
import android.graphics.SurfaceTexture
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraConstrainedHighSpeedCaptureSession
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CaptureRequest
import android.hardware.camera2.CaptureResult
import android.hardware.camera2.TotalCaptureResult
import android.hardware.camera2.params.OutputConfiguration
import android.hardware.camera2.params.SessionConfiguration
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.HandlerThread
import android.util.Log
import android.util.Range
import android.util.Size
import android.view.Gravity
import android.view.Surface
import android.view.TextureView
import android.view.View
import android.widget.FrameLayout
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import androidx.coordinatorlayout.widget.CoordinatorLayout
import com.google.android.material.button.MaterialButton
import com.google.android.material.button.MaterialButtonToggleGroup
import com.google.android.material.progressindicator.LinearProgressIndicator
import com.google.android.material.snackbar.Snackbar
import com.google.android.material.textfield.MaterialAutoCompleteTextView
import java.util.Locale
import java.util.concurrent.Executor
import kotlin.math.roundToInt
import org.json.JSONArray
import org.json.JSONObject

// Field diagnostics for preview sizing: adb logcat -s PreviewDiag
private const val DIAG_TAG = "PreviewDiag"

/** Native camera preview and USB puck-coordinate stream; one camera output. */
class MainActivity : AppCompatActivity() {
    data class Mode(val size: Size, val fps: Int, val fpsRange: Range<Int>, val highSpeed: Boolean) {
        val label: String get() = "${size.width} × ${size.height} · $fps fps" + if (highSpeed) " (high-speed)" else ""
    }

    private lateinit var root: CoordinatorLayout
    private lateinit var preview: TextureView
    private lateinit var ring: PuckOverlayView
    private lateinit var tableOverlay: TableOverlayView
    private lateinit var controlsPanel: View
    private lateinit var mainControls: View
    private lateinit var trackingToggles: MaterialButtonToggleGroup
    private lateinit var usbButton: MaterialButton
    private lateinit var previewButton: MaterialButton
    private lateinit var calibrateButton: MaterialButton
    private lateinit var modeDropdown: MaterialAutoCompleteTextView
    private lateinit var calibrationPanel: View
    private lateinit var calibrationTitle: TextView
    private lateinit var calibrationProgress: LinearProgressIndicator
    private lateinit var calibrationText: TextView
    private lateinit var calibrationError: TextView
    private lateinit var calibrationBack: MaterialButton
    private lateinit var calibrationCapture: MaterialButton
    private lateinit var calibrationStatus: TextView
    private lateinit var tableReadout: TextView
    private lateinit var manager: CameraManager
    private lateinit var characteristics: CameraCharacteristics
    private var cameraId = ""
    private var modes: List<Mode> = emptyList()
    @Volatile private var currentMode: Mode? = null
    @Volatile private var usbEnabled = false
    @Volatile private var previewEnabled = true
    @Volatile private var resumed = false
    @Volatile private var outputAvailable = false
    @Volatile private var pipeline: FastPuckPipeline? = null
    @Volatile private var sessionGeneration = 0
    @Volatile private var metadataFps = 0.0
    @Volatile private var calibrating = false
    @Volatile private var activeCalibration: TableCalibration? = null
    @Volatile private var lockedFocus: Float? = null
    @Volatile private var latestFocus: Float? = null
    private var calibrationStep = 0
    private val capturedPoints = mutableListOf<Pair<Double,Double>>()
    private var captureToken = 0
    private var previousCalibration: TableCalibration? = null
    private var previousFocus: Float? = null
    private var thread: HandlerThread? = null
    private var cameraHandler: Handler? = null
    private var camera: CameraDevice? = null
    private var session: CameraCaptureSession? = null
    private var sessionSurface: Surface? = null
    private var sessionMode: Mode? = null
    private var opening = false
    private var deviceGeneration = 0
    private var previousSensorTimestamp = 0L

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        Log.d(DIAG_TAG,"onCreate")
        setContentView(R.layout.activity_main)
        root = findViewById(R.id.root)
        preview = findViewById(R.id.preview)
        ring = findViewById(R.id.puckOverlay)
        tableOverlay = findViewById(R.id.tableOverlay)
        controlsPanel = findViewById(R.id.controlsPanel)
        mainControls = findViewById(R.id.mainControls)
        trackingToggles = findViewById(R.id.trackingToggles)
        usbButton = findViewById(R.id.fastTrackingSwitch)
        previewButton = findViewById(R.id.fastPreviewSwitch)
        calibrateButton = findViewById(R.id.calibrateButton)
        modeDropdown = findViewById(R.id.modeDropdown)
        calibrationPanel = findViewById(R.id.calibrationPanel)
        calibrationTitle = findViewById(R.id.calibrationTitle)
        calibrationProgress = findViewById(R.id.calibrationProgress)
        calibrationText = findViewById(R.id.calibrationText)
        calibrationError = findViewById(R.id.calibrationError)
        calibrationBack = findViewById(R.id.calibrationBack)
        calibrationCapture = findViewById(R.id.calibrationCapture)
        calibrationStatus = findViewById(R.id.calibrationStatus)
        tableReadout = findViewById(R.id.tableReadout)
        manager = getSystemService(CameraManager::class.java)
        try {
            if (!pickCamera()) throw IllegalStateException("No back camera found")
            modes = buildModes()
            if (modes.isEmpty()) throw IllegalStateException("No supported camera modes found")
        } catch (error: Exception) {
            usbButton.isEnabled = false
            previewButton.isEnabled = false
            calibrateButton.isEnabled = false
            showMessage(error.message ?: "Camera unavailable")
            return
        }
        val default = modes.indexOfFirst { it.highSpeed && it.fps == 120 && it.size == Size(1280,720) }
            .takeIf { it >= 0 } ?: modes.indexOfFirst { it.highSpeed && it.size == Size(1280,720) }
            .takeIf { it >= 0 } ?: modes.indexOfFirst { it.fps == 60 && it.size == Size(1280,720) }
            .takeIf { it >= 0 } ?: 0
        currentMode = modes[default]
        modeDropdown.setSimpleItems(modes.map { it.label }.toTypedArray())
        modeDropdown.setText(modes[default].label,false)
        modeDropdown.setOnItemClickListener { _,_,position,_ ->
            if (currentMode == modes[position]) return@setOnItemClickListener
            currentMode = modes[position]
            cancelCalibration(rebuild = false)
            clearRing()
            tableOverlay.clear()
            fitPreview()
            cameraHandler?.post { restartCamera() }
        }
        trackingToggles.addOnButtonCheckedListener { _,id,checked ->
            when (id) {
                R.id.fastTrackingSwitch -> {
                    if (checked == usbEnabled) return@addOnButtonCheckedListener
                    usbEnabled = checked
                    pipeline?.setTrackingEnabled(usbEnabled)
                    if (!usbEnabled) clearRing()
                    updateButtons()
                    if (usbEnabled && checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED)
                        requestPermissions(arrayOf(Manifest.permission.CAMERA),1)
                    applyCameraState()
                }
                R.id.fastPreviewSwitch -> {
                    if (checked == previewEnabled) return@addOnButtonCheckedListener
                    previewEnabled = checked
                    pipeline?.setPreviewEnabled(previewEnabled)
                    if (!previewEnabled) clearRing()
                    updateButtons()
                    if (previewEnabled && checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED)
                        requestPermissions(arrayOf(Manifest.permission.CAMERA),1)
                    applyCameraState()
                }
            }
        }
        calibrateButton.setOnClickListener { startCalibration() }
        calibrateButton.setOnLongClickListener {
            if (calibrating) return@setOnLongClickListener true
            currentMode?.let { calibrationPrefs().edit().remove(calibrationKey(it)).apply() }
            activeCalibration = null
            pipeline?.calibration = null
            lockedFocus = null
            rebuildRequests()
            tableOverlay.clear()
            showMessage("Calibration cleared")
            updateCalibrateButton()
            true
        }
        findViewById<MaterialButton>(R.id.calibrationCancel).setOnClickListener { cancelCalibration() }
        calibrationBack.setOnClickListener {
            captureToken++
            if (capturedPoints.isNotEmpty()) capturedPoints.removeAt(capturedPoints.size-1)
            if (calibrationStep > 0) calibrationStep--
            refreshDots()
            updateCalibrationText()
            setCaptureBusy(false)
        }
        calibrationCapture.setOnClickListener {
            val active = pipeline
            if (active == null || !active.isRunning) {
                updateCalibrationText("Camera is starting; try again")
            } else {
                setCaptureBusy(true)
                val token = ++captureToken
                val generation = sessionGeneration
                active.capturePoint { result -> runOnUiThread {
                    if (!calibrating || token != captureToken || generation != sessionGeneration) return@runOnUiThread
                    when (result) {
                        is PointAverager.Result.Ok -> {
                            capturedPoints.add(result.x to result.y)
                            refreshDots()
                            calibrationStep++
                            if (calibrationStep >= TableGeometry.REFERENCE_POINTS.size) finishCalibration()
                            else updateCalibrationText()
                        }
                        is PointAverager.Result.Failed -> updateCalibrationText(result.reason)
                    }
                    setCaptureBusy(false)
                } }
            }
        }
        updateButtons()
        preview.surfaceTextureListener = object : TextureView.SurfaceTextureListener {
            override fun onSurfaceTextureAvailable(surface: SurfaceTexture,width: Int,height: Int) {
                Log.d(DIAG_TAG,"onSurfaceTextureAvailable ${width}x$height")
                outputAvailable = true; fitPreview(); tryOpenCamera()
            }
            override fun onSurfaceTextureSizeChanged(surface: SurfaceTexture,width: Int,height: Int) {
                Log.d(DIAG_TAG,"onSurfaceTextureSizeChanged ${width}x$height")
                fitPreview()
            }
            override fun onSurfaceTextureDestroyed(surface: SurfaceTexture): Boolean {
                Log.d(DIAG_TAG,"onSurfaceTextureDestroyed outputAvailable=$outputAvailable")
                outputAvailable = false
                pipeline?.stopStreaming()
                val handler = cameraHandler
                if (handler != null) handler.post {
                    val previous = pipeline
                    closeCamera()
                    releaseOutput(surface,previous)
                } else releaseOutput(surface,pipeline)
                return false // EGL must disconnect before releasing this TextureView buffer queue.
            }
            override fun onSurfaceTextureUpdated(surface: SurfaceTexture) {}
        }
        findViewById<View>(R.id.previewContainer).addOnLayoutChangeListener { _,l,t,r,b,ol,ot,or,ob ->
            if (r-l != or-ol || b-t != ob-ot) fitPreview()
        }
        preview.post { fitPreview() }
        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED)
            requestPermissions(arrayOf(Manifest.permission.CAMERA),1)
    }

    override fun onResume() {
        super.onResume()
        Log.d(DIAG_TAG,"onResume")
        resumed = true
        if (modes.isEmpty()) return
        thread = HandlerThread("camera").also { it.start() }
        cameraHandler = Handler(thread!!.looper)
        tryOpenCamera()
    }

    override fun onPause() {
        Log.d(DIAG_TAG,"onPause")
        resumed = false
        cancelCalibration(rebuild = false)
        pipeline?.stopStreaming()
        clearRing()
        val worker = thread
        cameraHandler?.post { closeCamera() }
        worker?.quitSafely()
        try { worker?.join(3000) } catch (_: InterruptedException) { Thread.currentThread().interrupt() }
        thread = null
        cameraHandler = null
        super.onPause()
    }

    override fun onStop() { Log.d(DIAG_TAG,"onStop"); super.onStop() }

    override fun onDestroy() { Log.d(DIAG_TAG,"onDestroy"); pipeline?.close(); super.onDestroy() }

    override fun onRequestPermissionsResult(code: Int, permissions: Array<out String>, results: IntArray) {
        super.onRequestPermissionsResult(code,permissions,results)
        if (code == 1) {
            if (results.firstOrNull() == PackageManager.PERMISSION_GRANTED) tryOpenCamera()
            else {
                usbEnabled = false; previewEnabled = false; updateButtons()
                showMessage("Camera permission is needed for preview and tracking")
            }
        }
    }

    private fun updateButtons() {
        usbButton.isChecked = usbEnabled
        usbButton.setIconResource(if (usbEnabled) R.drawable.ic_usb else R.drawable.ic_usb_off)
        usbButton.stateDescription = if (usbEnabled) "On" else "Off"
        previewButton.isChecked = previewEnabled
        previewButton.setIconResource(if (previewEnabled) R.drawable.ic_visibility else R.drawable.ic_visibility_off)
        previewButton.stateDescription = if (previewEnabled) "On" else "Off"
        updateCalibrateButton()
    }

    private fun updateCalibrateButton() {
        calibrateButton.text = if (activeCalibration != null) "Recalibrate" else "Calibrate"
        calibrationStatus.text = if (activeCalibration != null)
            "Table calibrated · long-press to clear" else "Table not calibrated"
    }

    private fun clearRing() {
        ring.clear()
        tableReadout.visibility = View.GONE
    }

    private fun applyCameraState() {
        if (!usbEnabled && !previewEnabled) cameraHandler?.post { closeCamera() }
        else tryOpenCamera()
    }

    private fun pickCamera(): Boolean {
        val back = manager.cameraIdList.filter {
            manager.getCameraCharacteristics(it).get(CameraCharacteristics.LENS_FACING) == CameraCharacteristics.LENS_FACING_BACK
        }
        cameraId = back.firstOrNull {
            manager.getCameraCharacteristics(it).get(CameraCharacteristics.REQUEST_AVAILABLE_CAPABILITIES)
                ?.contains(CameraCharacteristics.REQUEST_AVAILABLE_CAPABILITIES_CONSTRAINED_HIGH_SPEED_VIDEO) == true
        } ?: back.firstOrNull() ?: return false
        characteristics = manager.getCameraCharacteristics(cameraId)
        return true
    }

    private fun buildModes(): List<Mode> {
        val map = characteristics.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP) ?: return emptyList()
        val output = mutableListOf<Mode>()
        val caps = characteristics.get(CameraCharacteristics.REQUEST_AVAILABLE_CAPABILITIES) ?: IntArray(0)
        if (caps.contains(CameraCharacteristics.REQUEST_AVAILABLE_CAPABILITIES_CONSTRAINED_HIGH_SPEED_VIDEO)) {
            for (size in map.highSpeedVideoSizes) for (range in map.getHighSpeedVideoFpsRangesFor(size)) {
                if (range.lower == range.upper && range.upper >= 120) output.add(Mode(size,range.upper,range,true))
            }
        }
        val sizes = map.getOutputSizes(SurfaceTexture::class.java)?.toSet() ?: emptySet()
        val ranges = characteristics.get(CameraCharacteristics.CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES) ?: emptyArray()
        val preferredSizes = listOf(Size(3840,2160),Size(1920,1080),Size(1280,720),Size(640,480)).filter { it in sizes }
            .ifEmpty { sizes.sortedBy { it.width.toLong()*it.height }.take(1) }
        for (fps in ranges.map { it.upper }.distinct().filter { it >= 30 }.sortedDescending()) {
            val range = ranges.firstOrNull { it.lower == fps && it.upper == fps }
                ?: ranges.filter { it.upper == fps }.maxByOrNull { it.lower } ?: continue
            for (size in preferredSizes) {
                val minDuration = map.getOutputMinFrameDuration(SurfaceTexture::class.java,size)
                if (minDuration == 0L || minDuration <= 1_000_000_000L/fps+100_000L)
                    output.add(Mode(size,fps,range,false))
            }
        }
        return output.distinct().sortedWith(compareByDescending<Mode> { it.fps }.thenByDescending { it.highSpeed }.thenByDescending { it.size.width })
    }

    @SuppressLint("MissingPermission")
    private fun tryOpenCamera() {
        if (!resumed || !outputAvailable || currentMode == null || !preview.isAvailable || (!usbEnabled && !previewEnabled)) return
        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) return
        val handler = cameraHandler ?: return
        handler.post {
            if (!resumed || !outputAvailable || (!usbEnabled && !previewEnabled) || camera != null || opening) return@post
            opening = true
            val generation = deviceGeneration
            try {
                manager.openCamera(cameraId,object : CameraDevice.StateCallback() {
                    override fun onOpened(device: CameraDevice) {
                        if (generation != deviceGeneration || !resumed || !outputAvailable) { device.close(); return }
                        opening = false
                        camera = device
                        startSession(device)
                    }
                    override fun onDisconnected(device: CameraDevice) {
                        device.close()
                        if (generation == deviceGeneration) cameraFailed("Camera disconnected")
                    }
                    override fun onError(device: CameraDevice,error: Int) {
                        device.close()
                        if (generation == deviceGeneration) cameraFailed("Camera error $error. Try another mode.")
                    }
                },handler)
            } catch (error: Exception) { opening = false; cameraFailed(error.message ?: "Could not open camera") }
        }
    }

    private fun startSession(device: CameraDevice) {
        if (!outputAvailable) return
        val mode = currentMode ?: return
        val texture = preview.surfaceTexture ?: return
        val handler = cameraHandler ?: return
        val generation = ++sessionGeneration
        Log.d(DIAG_TAG,"startSession thread=${Thread.currentThread().name} preview=${preview.width}x${preview.height} mode=${mode.label} gen=$generation")
        val previous = pipeline
        if (previous != null && !previous.awaitReleased()) { cameraFailed("Camera is still stopping. Try again."); return }
        val realtime = characteristics.get(CameraCharacteristics.SENSOR_INFO_TIMESTAMP_SOURCE) == CameraCharacteristics.SENSOR_INFO_TIMESTAMP_SOURCE_REALTIME
        val next = FastPuckPipeline(mode.size.width,mode.size.height,previewRotation(),displayRotation(),realtime,
            mode.fps,texture,{ metadataFps },
            onReady = { surface -> handler.post {
                if (generation == sessionGeneration && resumed && camera === device && pipeline?.isRunning == true) {
                    val configuration = OutputConfiguration(surface).apply {
                        if (Build.VERSION.SDK_INT >= 33) setTimestampBase(OutputConfiguration.TIMESTAMP_BASE_SENSOR)
                    }
                    try {
                        device.createCaptureSession(SessionConfiguration(
                            if (mode.highSpeed) SessionConfiguration.SESSION_HIGH_SPEED else SessionConfiguration.SESSION_REGULAR,
                            listOf(configuration),Executor { handler.post(it) },object : CameraCaptureSession.StateCallback() {
                                override fun onConfigured(configured: CameraCaptureSession) {
                                    if (generation != sessionGeneration || !resumed || !outputAvailable ||
                                        camera !== device || pipeline?.isRunning != true) { configured.close(); return }
                                    session = configured
                                    previousSensorTimestamp = 0L
                                    metadataFps = 0.0
                                    latestFocus = null
                                    startRequests(device,configured,surface,mode,lockedFocus)
                                }
                                override fun onConfigureFailed(failed: CameraCaptureSession) {
                                    failed.close()
                                    if (generation == sessionGeneration) cameraFailed("Camera refused ${mode.label}. Choose another mode.")
                                }
                            }))
                    } catch (error: Exception) { if (generation == sessionGeneration) cameraFailed(error.message ?: "Session failed") }
                }
            } },
            onSample = { sample -> runOnUiThread {
                if (generation == sessionGeneration && resumed && previewEnabled && usbEnabled && sample.previewRendered) {
                    if (sample.previewX != null && sample.previewY != null)
                        ring.show(sample.previewX,sample.previewY,sample.radiusX,sample.radiusY)
                    else clearRing()
                    if (sample.tableX != null && sample.tableY != null) {
                        tableReadout.text = String.format(Locale.US,"table %.2f, %.2f",sample.tableX,sample.tableY)
                        if (tableReadout.visibility != View.VISIBLE) tableReadout.visibility = View.VISIBLE
                    } else if (tableReadout.visibility != View.GONE) tableReadout.visibility = View.GONE
                }
            } },
            onError = { message -> handler.post { if (generation == sessionGeneration) cameraFailed(message) } })
        pipeline = next
        val loaded = if (calibrating) null else loadCalibration(mode)
        next.calibration = loaded?.first
        activeCalibration = loaded?.first
        if (!calibrating) lockedFocus = loaded?.second
        next.setTrackingEnabled(usbEnabled)
        next.setPreviewEnabled(previewEnabled)
        runOnUiThread {
            if (calibrating) setCaptureBusy(false)
            else if (loaded != null) showGrid(loaded.first) else tableOverlay.clear()
            updateCalibrateButton()
        }
        next.start()
    }

    private fun rebuildRequests() {
        cameraHandler?.post {
            val device = camera
            val configured = session
            val surface = sessionSurface
            val mode = sessionMode
            if (device != null && configured != null && surface != null && mode != null)
                startRequests(device,configured,surface,mode,lockedFocus)
        }
    }

    private fun startRequests(device: CameraDevice,configured: CameraCaptureSession,surface: Surface,mode: Mode,focus: Float?) {
        sessionSurface = surface
        sessionMode = mode
        try {
            val ois = characteristics.get(CameraCharacteristics.LENS_INFO_AVAILABLE_OPTICAL_STABILIZATION)
            fun buildRequest(videoStabilization: Boolean) = device.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW).apply {
                addTarget(surface)
                set(CaptureRequest.CONTROL_AE_TARGET_FPS_RANGE,mode.fpsRange)
                if (focus != null && focusLockable()) {
                    set(CaptureRequest.CONTROL_AF_MODE,CaptureRequest.CONTROL_AF_MODE_OFF)
                    set(CaptureRequest.LENS_FOCUS_DISTANCE,focus)
                } else set(CaptureRequest.CONTROL_AF_MODE,CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_VIDEO)
                if (ois != null && ois.contains(CaptureRequest.LENS_OPTICAL_STABILIZATION_MODE_OFF))
                    set(CaptureRequest.LENS_OPTICAL_STABILIZATION_MODE,CaptureRequest.LENS_OPTICAL_STABILIZATION_MODE_OFF)
                if (videoStabilization)
                    set(CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE,CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE_OFF)
            }.build()
            if (configured is CameraConstrainedHighSpeedCaptureSession) {
                var request = buildRequest(true)
                val burst = try { configured.createHighSpeedRequestList(request) }
                    catch (rejected: IllegalArgumentException) {
                        // Some devices refuse video-stabilisation metadata inside a high-speed request list.
                        request = buildRequest(false)
                        configured.createHighSpeedRequestList(request)
                    }
                configured.setRepeatingBurst(burst,captureCallback,cameraHandler)
            } else configured.setRepeatingRequest(buildRequest(true),captureCallback,cameraHandler)
        } catch (error: Exception) { cameraFailed(error.message ?: "Camera request failed") }
    }

    private val captureCallback = object : CameraCaptureSession.CaptureCallback() {
        override fun onCaptureCompleted(active: CameraCaptureSession,request: CaptureRequest,result: TotalCaptureResult) {
            if (active !== session) return
            result.get(CaptureResult.LENS_FOCUS_DISTANCE)?.let { latestFocus = it }
            val timestamp = result.get(CaptureResult.SENSOR_TIMESTAMP) ?: return
            if (previousSensorTimestamp > 0 && timestamp > previousSensorTimestamp) {
                val fps = 1e9/(timestamp-previousSensorTimestamp)
                metadataFps = if (metadataFps == 0.0) fps else metadataFps*0.95+fps*0.05
            }
            previousSensorTimestamp = timestamp
        }
    }

    /** Camera thread; disconnect Camera2 before releasing/reconnecting the EGL producer. */
    private fun closeCamera(): Boolean {
        sessionGeneration++
        deviceGeneration++
        try { session?.close() } catch (_: Exception) {}
        session = null
        sessionSurface = null
        sessionMode = null
        camera?.close()
        camera = null
        opening = false
        val previous = pipeline
        previous?.close()
        val released = previous?.awaitReleased() ?: true
        if (released) pipeline = null
        return released
    }

    private fun restartCamera() {
        if (closeCamera()) runOnUiThread { tryOpenCamera() }
        else showMessage("Camera is still stopping. Try again.")
    }

    private fun releaseOutput(surface: SurfaceTexture,previous: FastPuckPipeline?) {
        Thread({
            if (previous == null || previous.awaitReleased(Long.MAX_VALUE)) surface.release()
        },"preview-release").apply { isDaemon = true; start() }
    }

    private fun cameraFailed(message: String) {
        Log.d(DIAG_TAG,"cameraFailed: $message")
        closeCamera()
        runOnUiThread { usbEnabled = false; previewEnabled = false; cancelCalibration(rebuild = false); clearRing(); updateButtons(); showMessage(message) }
    }

    private fun displayRotation(): Int = when (display?.rotation) {
        Surface.ROTATION_90 -> 90
        Surface.ROTATION_180 -> 180
        Surface.ROTATION_270 -> 270
        else -> 0
    }
    private fun previewRotation() = ((characteristics.get(CameraCharacteristics.SENSOR_ORIENTATION) ?: 90)-displayRotation()+360)%360

    private fun fitPreview() {
        val mode = currentMode
        if (mode == null) { Log.d(DIAG_TAG,"fitPreview early: no mode"); return }
        val parent = preview.parent as View
        if (parent.width == 0 || parent.height == 0) {
            Log.d(DIAG_TAG,"fitPreview early: parent ${parent.width}x${parent.height}")
            return
        }
        val (w,h) = PreviewCoordinates.displaySize(mode.size.width,mode.size.height,previewRotation())
        val scale = minOf(parent.width.toDouble()/w,parent.height.toDouble()/h)
        val width = (w*scale).roundToInt().coerceAtLeast(1)
        val height = (h*scale).roundToInt().coerceAtLeast(1)
        Log.d(DIAG_TAG,"fitPreview parent ${parent.width}x${parent.height} mode=${mode.label} previewRotation=${previewRotation()} displayRotation=${displayRotation()} -> ${width}x$height")
        preview.layoutParams = FrameLayout.LayoutParams(width,height,Gravity.CENTER)
        ring.layoutParams = FrameLayout.LayoutParams(width,height,Gravity.CENTER)
        tableOverlay.layoutParams = FrameLayout.LayoutParams(width,height,Gravity.CENTER)
        preview.setTransform(Matrix())
    }

    private fun focusLockable() =
        (characteristics.get(CameraCharacteristics.LENS_INFO_MINIMUM_FOCUS_DISTANCE) ?: 0f) > 0f &&
        (characteristics.get(CameraCharacteristics.CONTROL_AF_AVAILABLE_MODES) ?: IntArray(0))
            .contains(CaptureRequest.CONTROL_AF_MODE_OFF)

    private fun startCalibration() {
        if (calibrating) return
        calibrating = true
        calibrationStep = 0
        capturedPoints.clear()
        captureToken++
        previousCalibration = activeCalibration
        previousFocus = lockedFocus
        activeCalibration = null
        pipeline?.calibration = null
        tableOverlay.clear()
        if (!usbEnabled) usbButton.isChecked = true
        if (!previewEnabled) previewButton.isChecked = true
        mainControls.visibility = View.GONE
        calibrationPanel.visibility = View.VISIBLE
        setCaptureBusy(false)
        updateCalibrationText()
        val focus = latestFocus
        if (focusLockable() && focus != null) {
            lockedFocus = focus
            rebuildRequests()
        } else showMessage("Focus could not be locked")
    }

    private fun setCaptureBusy(busy: Boolean) {
        calibrationCapture.isEnabled = !busy
        calibrationCapture.text = if (busy) "Capturing…" else "Capture"
    }

    private fun updateCalibrationText(extra: String? = null) {
        calibrationTitle.text = "Step ${calibrationStep+1} of ${TableGeometry.LABELS.size}"
        calibrationProgress.progress = calibrationStep
        calibrationText.text = "Place the puck on the ${TableGeometry.LABELS[calibrationStep]}. " +
            "Keep hands out of view, then press Capture."
        calibrationError.text = extra ?: ""
        calibrationError.visibility = if (extra == null) View.GONE else View.VISIBLE
    }

    private fun finishCalibration() {
        try {
            val calibration = TableCalibration.solve(capturedPoints.toList(),
                TableGeometry.REFERENCE_POINTS,System.currentTimeMillis())
            currentMode?.let { saveCalibration(it,calibration,capturedPoints,lockedFocus) }
            calibrating = false
            activeCalibration = calibration
            pipeline?.calibration = calibration
            calibrationPanel.visibility = View.GONE
            mainControls.visibility = View.VISIBLE
            tableOverlay.clear()
            showGrid(calibration)
            updateCalibrateButton()
        } catch (error: IllegalArgumentException) {
            capturedPoints.clear()
            refreshDots()
            calibrationStep = 0
            updateCalibrationText("${error.message} Start again at step 1.")
        }
    }

    private fun cancelCalibration(rebuild: Boolean = true) {
        if (!calibrating) return
        captureToken++
        calibrating = false
        activeCalibration = previousCalibration
        pipeline?.calibration = previousCalibration
        lockedFocus = previousFocus
        if (rebuild) rebuildRequests()
        calibrationPanel.visibility = View.GONE
        mainControls.visibility = View.VISIBLE
        tableOverlay.clear()
        previousCalibration?.let { showGrid(it) }
        updateCalibrateButton()
    }

    private fun sensorToPreview(x: Double,y: Double): Pair<Double,Double>? {
        val mode = currentMode ?: return null
        return PreviewCoordinates.toPreview((x+0.5)/mode.size.width,(y+0.5)/mode.size.height,previewRotation())
    }

    private fun tableToPreview(calibration: TableCalibration,tx: Double,ty: Double): Pair<Double,Double>? =
        calibration.toSensor(tx,ty)?.let { sensorToPreview(it.first,it.second) }

    private fun refreshDots() {
        tableOverlay.setCapturedPoints(capturedPoints.mapNotNull { sensorToPreview(it.first,it.second) })
    }

    private fun showGrid(calibration: TableCalibration) {
        val segments = listOf(
            doubleArrayOf(0.0,-0.25,0.0,1.25), doubleArrayOf(1.0,-0.25,1.0,1.25),
            doubleArrayOf(-0.25,0.0,1.25,0.0), doubleArrayOf(-0.25,1.0,1.25,1.0),
            doubleArrayOf(0.5,0.0,0.5,1.0), doubleArrayOf(0.0,0.5,1.0,0.5))
        val lines = mutableListOf<DoubleArray>()
        for (s in segments) {
            val a = tableToPreview(calibration,s[0],s[1])
            val b = tableToPreview(calibration,s[2],s[3])
            if (a != null && b != null) lines.add(doubleArrayOf(a.first,a.second,b.first,b.second))
        }
        val labels = listOf("ROBOT" to (0.5 to -0.15),"HUMAN" to (0.5 to 1.15))
            .mapNotNull { (text,point) -> tableToPreview(calibration,point.first,point.second)?.let { text to it } }
        tableOverlay.setGrid(lines,labels)
    }

    private fun calibrationPrefs() = getSharedPreferences("table_calibration",MODE_PRIVATE)

    private fun calibrationKey(mode: Mode) =
        "$cameraId|${mode.size.width}x${mode.size.height}|${mode.fps}|${mode.highSpeed}|${previewRotation()}"

    private fun loadCalibration(mode: Mode): Pair<TableCalibration,Float?>? {
        val stored = calibrationPrefs().getString(calibrationKey(mode),null) ?: return null
        return try {
            val json = JSONObject(stored)
            val array = json.getJSONArray("points")
            val points = (0 until array.length()).map {
                array.getJSONArray(it).getDouble(0) to array.getJSONArray(it).getDouble(1)
            }
            val focus = if (json.isNull("focus")) null else json.getDouble("focus").toFloat()
            TableCalibration.solve(points,TableGeometry.REFERENCE_POINTS.take(points.size),
                json.getLong("id")) to focus
        } catch (error: Exception) { null }
    }

    private fun saveCalibration(mode: Mode,calibration: TableCalibration,
                                points: List<Pair<Double,Double>>,focus: Float?) {
        val array = JSONArray()
        for (p in points) array.put(JSONArray().put(p.first).put(p.second))
        val json = JSONObject().put("points",array).put("id",calibration.id)
            .put("focus",focus?.toDouble() ?: JSONObject.NULL)
        calibrationPrefs().edit().putString(calibrationKey(mode),json.toString()).apply()
    }

    private fun showMessage(message: String) = runOnUiThread {
        Snackbar.make(root,message,Snackbar.LENGTH_LONG).setAnchorView(controlsPanel).show()
    }
}
