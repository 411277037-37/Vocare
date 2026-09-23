package com.vocare.mobile.telemetry

import java.time.Instant
import java.util.UUID
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive

interface SensorSource {
    fun locationAllowed(): Boolean = true
    suspend fun location(): LocationSample?
    fun device(): DeviceSample
}

data class ReportStatus(
    val location: String = "尚未上報", val device: String = "尚未上報",
    val locationSuccess: Instant? = null, val deviceSuccess: Instant? = null,
    val pending: Boolean = false
)
// All calls are confined to the ViewModel's main dispatcher. Never expose payloads in UI state.
class TelemetryRepository(private val api: TelemetryApi, private val sensors: SensorSource,
                          private val now: () -> Instant = { Instant.now() },
                          private val uuid: () -> UUID = { UUID.randomUUID() }) {
    private class Session(val token: String, val senior: Long)
    private class Batch(var location: String?, var device: String?)
    private var session: Session? = null
    private var batch: Batch? = null
    private var generation = 0L
    var status = ReportStatus(); private set
    val signedIn get() = session != null
    val hasPending get() = batch != null

    fun clear() {
        generation++
        session = null
        batch = null
        status = ReportStatus()
    }
    suspend fun login(email: String, password: String) {
        clear()
        val version = generation
        try {
            val token = api.login(email, password)
            currentCoroutineContext().ensureActive()
            if (generation != version) return
            val id = api.seniorId(token)
            currentCoroutineContext().ensureActive()
            if (generation == version) session = Session(token, id)
        } catch (e: CancellationException) { throw e }
        catch (e: SafeFailure) { if (generation == version) clear(); throw e }
    }
    suspend fun report(): ReportStatus {
        val auth = session ?: throw SafeFailure(Failure.SESSION)
        val version = generation
        fun stillCurrent() = generation == version && session === auth
        if (batch == null) {
            var location: String? = null
            var device: String? = null
            try {
                location = sensors.location()?.event(uuid())?.toString()
                if (stillCurrent()) status = status.copy(location = if (location == null) "未取得位置；仍可上報手機狀態" else "等待上報")
            } catch (e: CancellationException) { throw e }
            catch (_: Exception) { if (stillCurrent()) status = status.copy(location = "暫時無法取得位置；仍可上報手機狀態") }
            currentCoroutineContext().ensureActive()
            if (!stillCurrent()) return status
            try { device = sensors.device().event(uuid()).toString(); status = status.copy(device = "等待上報") }
            catch (_: Exception) { status = status.copy(device = Failure.SENSOR.messageText) }
            if (location == null && device == null) return status
            batch = Batch(location, device)
        }
        val pending = batch ?: return status
        if (!sensors.locationAllowed()) {
            pending.location = null
            status = status.copy(location = "位置權限已關閉；未送出位置")
        }
        for (route in listOf("locations", "device-status")) {
            currentCoroutineContext().ensureActive()
            if (!stillCurrent()) return status
            val payload = if (route == "locations") pending.location else pending.device
            if (payload == null) continue
            try {
                api.send(auth.token, auth.senior, route, payload)
                currentCoroutineContext().ensureActive()
                if (!stillCurrent()) return status
                if (route == "locations") {
                    pending.location = null
                    status = status.copy(location = "位置上報成功", locationSuccess = now())
                } else {
                    pending.device = null
                    status = status.copy(device = "手機狀態上報成功", deviceSuccess = now())
                }
            } catch (e: CancellationException) { throw e }
            catch (e: SafeFailure) {
                if (!stillCurrent()) return status
                if (e.kind == Failure.SESSION) { clear(); throw e }
                status = if (route == "locations") status.copy(location = e.kind.messageText)
                    else status.copy(device = e.kind.messageText)
            }
        }
        if (pending.location == null && pending.device == null) batch = null
        status = status.copy(pending = hasPending)
        return status
    }
}
