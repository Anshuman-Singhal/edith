package edith.selftest

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.ImageFormat
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CaptureRequest
import android.media.Image
import android.media.ImageReader
import android.os.Handler
import android.os.HandlerThread
import android.os.SystemClock
import android.util.Range
import android.util.Size
import java.util.concurrent.CopyOnWriteArrayList

/**
 * Minimal Camera2 YUV capture for T10, T14 (camera load), T15 and T18. Frames go to [onFrame]
 * on the camera thread with the arrival time (`elapsedRealtimeNanos`); the image is closed after
 * the callback. Every failure lands in [errors] (session errors are what T10 counts).
 */
class CameraRig(
    private val ctx: Context,
    private val want: Size,
    private val targetFps: Int? = null,
    private val onFrame: (Image, Long) -> Unit = { _, _ -> },
) {
    val errors = CopyOnWriteArrayList<String>()
    @Volatile var frames = 0L; private set
    @Volatile var cameraId: String? = null; private set
    @Volatile var size: Size? = null; private set
    @Volatile var fpsRange: String? = null; private set
    /** CameraCharacteristics.SENSOR_INFO_TIMESTAMP_SOURCE: "realtime" (comparable with elapsedRealtimeNanos) or "unknown". */
    @Volatile var timestampSource: String? = null; private set
    @Volatile var openedAtMs: Long? = null; private set
    private var thread: HandlerThread? = null
    private var device: CameraDevice? = null
    private var session: CameraCaptureSession? = null
    private var reader: ImageReader? = null
    @Volatile private var stopped = false

    @SuppressLint("MissingPermission")
    fun start() {
        val cm = ctx.getSystemService(Context.CAMERA_SERVICE) as CameraManager
        val id = cm.cameraIdList.firstOrNull { cm.getCameraCharacteristics(it).get(CameraCharacteristics.LENS_FACING) == CameraCharacteristics.LENS_FACING_BACK }
            ?: cm.cameraIdList.firstOrNull() ?: run { errors += "no camera"; return }
        cameraId = id
        val ch = cm.getCameraCharacteristics(id)
        timestampSource = if (ch.get(CameraCharacteristics.SENSOR_INFO_TIMESTAMP_SOURCE) == CameraCharacteristics.SENSOR_INFO_TIMESTAMP_SOURCE_REALTIME) "realtime" else "unknown"
        val sizes = ch.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP)?.getOutputSizes(ImageFormat.YUV_420_888) ?: emptyArray()
        val s = sizes.firstOrNull { it == want } ?: sizes.minByOrNull { kotlin.math.abs(it.width * it.height - want.width * want.height) } ?: want
        size = s
        val range = targetFps?.let { f ->
            ch.get(CameraCharacteristics.CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES)?.minByOrNull { kotlin.math.abs(it.upper - f) * 100 + (it.upper - it.lower) }
        }
        fpsRange = range?.toString()
        val t = HandlerThread("camera-${s.width}x${s.height}").also { it.start() }
        thread = t
        val h = Handler(t.looper)
        val r = ImageReader.newInstance(s.width, s.height, ImageFormat.YUV_420_888, 3)
        reader = r
        r.setOnImageAvailableListener({ rd ->
            val img = try { rd.acquireLatestImage() } catch (e: Throwable) { errors += "acquire: ${e.message}"; null } ?: return@setOnImageAvailableListener
            val arrive = SystemClock.elapsedRealtimeNanos()
            try { frames++; onFrame(img, arrive) } catch (e: Throwable) { errors += "onFrame: ${e.javaClass.simpleName}: ${e.message}" } finally { img.close() }
        }, h)
        try {
            cm.openCamera(id, object : CameraDevice.StateCallback() {
                override fun onOpened(d: CameraDevice) {
                    if (stopped) { d.close(); return }
                    device = d; openedAtMs = SystemClock.uptimeMillis()
                    @Suppress("DEPRECATION")
                    d.createCaptureSession(listOf(r.surface), object : CameraCaptureSession.StateCallback() {
                        override fun onConfigured(cs: CameraCaptureSession) {
                            if (stopped) { cs.close(); return }
                            session = cs
                            try {
                                val req = d.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW).apply {
                                    addTarget(r.surface)
                                    range?.let { set(CaptureRequest.CONTROL_AE_TARGET_FPS_RANGE, Range(it.lower, it.upper)) }
                                }
                                cs.setRepeatingRequest(req.build(), object : CameraCaptureSession.CaptureCallback() {
                                    override fun onCaptureFailed(session: CameraCaptureSession, request: CaptureRequest, failure: android.hardware.camera2.CaptureFailure) {
                                        if (errors.size < 50) errors += "capture failed reason=${failure.reason}"
                                    }
                                }, h)
                            } catch (e: Throwable) { errors += "repeating: ${e.javaClass.simpleName}: ${e.message}" }
                        }
                        override fun onConfigureFailed(cs: CameraCaptureSession) { errors += "session configure failed" }
                    }, h)
                }
                override fun onDisconnected(d: CameraDevice) { if (!stopped) errors += "camera disconnected"; d.close() }
                override fun onError(d: CameraDevice, error: Int) { errors += "camera error $error"; d.close() }
            }, h)
        } catch (e: Throwable) { errors += "openCamera: ${e.javaClass.simpleName}: ${e.message}" }
    }

    fun stop() {
        stopped = true
        runCatching { session?.close() }; runCatching { device?.close() }; runCatching { reader?.close() }
        thread?.quitSafely()
        session = null; device = null; reader = null; thread = null
    }

    fun info(): Map<String, Any?> = mapOf("camera_id" to cameraId, "size" to size?.let { "${it.width}x${it.height}" },
        "fps_range" to fpsRange, "timestamp_source" to timestampSource, "frames" to frames, "errors" to errors.toList())

    companion object {
        /** Everything T10 enumerates per camera (beyond platform.camera.enumerate()). */
        fun describe(ctx: Context): List<Map<String, Any?>> {
            val cm = ctx.getSystemService(Context.CAMERA_SERVICE) as CameraManager
            return cm.cameraIdList.map { id ->
                val c = cm.getCameraCharacteristics(id)
                val map = c.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP)
                val yuv = map?.getOutputSizes(ImageFormat.YUV_420_888) ?: emptyArray()
                mapOf("id" to id, "facing" to c.get(CameraCharacteristics.LENS_FACING),
                    "hw_level" to c.get(CameraCharacteristics.INFO_SUPPORTED_HARDWARE_LEVEL),
                    "fps_ranges" to c.get(CameraCharacteristics.CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES)?.map { it.toString() },
                    "timestamp_source" to c.get(CameraCharacteristics.SENSOR_INFO_TIMESTAMP_SOURCE),
                    "yuv_sizes" to yuv.map { "${it.width}x${it.height}" },
                    "yuv_min_frame_ms" to yuv.associate { "${it.width}x${it.height}" to (map!!.getOutputMinFrameDuration(ImageFormat.YUV_420_888, it) / 1e6) })
            }
        }
    }
}
