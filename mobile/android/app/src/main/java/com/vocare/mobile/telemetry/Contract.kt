package com.vocare.mobile.telemetry

import java.net.URI
import java.time.Instant
import java.util.UUID
import org.json.JSONObject

enum class Failure(val messageText: String) {
    SESSION("登入已失效或無權限，請重新登入。"), ROLE("請使用長者帳號登入。"),
    OFFLINE("目前無法連線，請確認網路後手動重試。"), TIMEOUT("連線等候太久，請稍後手動重試。"),
    CONFLICT("這筆回報有衝突，請停止並重新登入後再試。"),
    INVALID("回報資料不符合要求，請確認手機時間與設定。"),
    SERVER("服務暫時無法使用，請稍後手動重試。"),
    FORMAT("服務回應不完整，請稍後手動重試。"),
    CONFIG("API 位址不正確；正式版本必須使用 HTTPS。"),
    SENSOR("暫時無法取得手機資料，請稍後再試。")
}
class SafeFailure(val kind: Failure) : Exception(kind.messageText)

fun statusFailure(status: Int) = when (status) {
    401, 403 -> Failure.SESSION
    409 -> Failure.CONFLICT
    422 -> Failure.INVALID
    else -> Failure.SERVER
}

fun validateBaseUrl(value: String, debug: Boolean): String {
    try {
        val uri = URI(value)
        val host = uri.host ?: throw SafeFailure(Failure.CONFIG)
        if (host.matches(Regex("[0-9.]+")) && (host.split('.').size != 4 || host.split('.').any { it.toIntOrNull() !in 0..255 })) throw SafeFailure(Failure.CONFIG)
        val local = host == "localhost" || host == "[::1]" || host == "::1" ||
            host.matches(Regex("127\\.\\d{1,3}\\.\\d{1,3}\\.\\d{1,3}")) ||
            host.matches(Regex("10\\.\\d{1,3}\\.\\d{1,3}\\.\\d{1,3}")) ||
            host.matches(Regex("192\\.168\\.\\d{1,3}\\.\\d{1,3}")) ||
            host.matches(Regex("172\\.(1[6-9]|2\\d|3[01])\\.\\d{1,3}\\.\\d{1,3}"))
        if (uri.scheme != "https" && !(debug && uri.scheme == "http" && local)) throw SafeFailure(Failure.CONFIG)
        if (uri.rawUserInfo != null || uri.rawQuery != null || uri.rawFragment != null ||
            uri.rawPath !in listOf("", "/") || uri.port == 0 || uri.port > 65535 ||
            value.any { it.isWhitespace() || it.code < 32 }) throw SafeFailure(Failure.CONFIG)
        return value.trimEnd('/')
    } catch (_: Exception) { throw SafeFailure(Failure.CONFIG) }
}

// No data-class toString: these values must never enter diagnostic output.
class LocationSample(val latitude: Double, val longitude: Double, val accuracy: Double,
                     val source: String, val captured: Instant) {
    fun event(id: UUID): JSONObject {
        if (!latitude.isFinite() || latitude !in -90.0..90.0 || !longitude.isFinite() ||
            longitude !in -180.0..180.0 || !accuracy.isFinite() || accuracy <= 0 || accuracy > 10000 ||
            source !in setOf("gps", "network", "manual", "unknown")) throw SafeFailure(Failure.SENSOR)
        return JSONObject().put("latitude", latitude).put("longitude", longitude).put("accuracy_m", accuracy)
            .put("source", source).put("captured_at", captured.toString()).put("client_event_id", id.toString())
    }
}
class DeviceSample(val battery: Int, val charging: Boolean, val network: String,
                   val version: String, val captured: Instant) {
    fun event(id: UUID): JSONObject {
        if (battery !in 0..100 || network !in setOf("wifi", "cellular", "offline", "unknown") ||
            !version.matches(Regex("[A-Za-z0-9][A-Za-z0-9.+_-]{0,63}"))) throw SafeFailure(Failure.SENSOR)
        return JSONObject().put("battery_percent", battery).put("is_charging", charging)
            .put("network_type", network).put("app_version", version)
            .put("captured_at", captured.toString()).put("client_event_id", id.toString())
    }
}
fun batteryPercent(level: Int, scale: Int): Int {
    if (scale <= 0 || level < 0 || level > scale) throw SafeFailure(Failure.SENSOR)
    return (level.toLong() * 100 / scale).toInt()
}
fun chargingState(status: Int) = status == 2 || status == 5 // Android CHARGING / FULL
fun networkType(connected: Boolean, wifi: Boolean, cellular: Boolean) = when {
    !connected -> "offline"
    wifi -> "wifi"
    cellular -> "cellular"
    else -> "unknown"
}
fun locationSource(provider: String?) = when (provider) { "gps" -> "gps"; "network" -> "network"; else -> "unknown" }

fun positiveId(value: Any?): Long = when (value) {
    is Int -> value.toLong()
    is Long -> value
    else -> 0L
}.takeIf { it > 0 } ?: throw SafeFailure(Failure.FORMAT)
