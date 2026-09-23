package com.vocare.mobile.telemetry

import java.io.IOException
import java.net.SocketTimeoutException
import java.util.concurrent.TimeUnit
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException
import kotlinx.coroutines.suspendCancellableCoroutine
import okhttp3.Call
import okhttp3.Callback
import okhttp3.CookieJar
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import org.json.JSONObject

interface TelemetryApi {
    suspend fun login(email: String, password: String): String
    suspend fun seniorId(token: String): Long
    suspend fun send(token: String, seniorId: Long, route: String, payload: String)
}
fun transportFailure(error: IOException) =
    if (error is SocketTimeoutException || error is java.io.InterruptedIOException) Failure.TIMEOUT else Failure.OFFLINE

class HttpTelemetryApi(base: String, debug: Boolean) : TelemetryApi {
    private val origin = validateBaseUrl(base, debug)
    private val client = OkHttpClient.Builder().cookieJar(CookieJar.NO_COOKIES)
        .followRedirects(false).followSslRedirects(false).retryOnConnectionFailure(false)
        .connectTimeout(10, TimeUnit.SECONDS).readTimeout(15, TimeUnit.SECONDS)
        .callTimeout(20, TimeUnit.SECONDS).build()

    private suspend fun request(path: String, token: String? = null, body: String? = null): JSONObject =
        suspendCancellableCoroutine { continuation ->
            val builder = Request.Builder().url("$origin/api/v1$path").header("X-VoCare-CSRF", "1")
            if (token != null) builder.header("Authorization", "Bearer $token")
            if (body != null) builder.post(body.toRequestBody("application/json".toMediaType()))
            val call = client.newCall(builder.build())
            continuation.invokeOnCancellation { call.cancel() }
            call.enqueue(object : Callback {
                override fun onFailure(call: Call, e: IOException) {
                    if (continuation.isActive) continuation.resumeWithException(
                        SafeFailure(transportFailure(e)))
                }
                override fun onResponse(call: Call, response: Response) {
                    var result: JSONObject? = null
                    var failure = Failure.FORMAT
                    try {
                        response.use {
                            if (it.code !in setOf(200, 201)) failure = statusFailure(it.code)
                            else {
                                val source = it.body?.source() ?: throw SafeFailure(Failure.FORMAT)
                                source.request(1_048_577)
                                if (source.buffer.size > 1_048_576) throw SafeFailure(Failure.FORMAT)
                                result = JSONObject(source.readUtf8())
                            }
                        }
                    } catch (_: Exception) { /* Never retain a response or chained exception. */ }
                    if (continuation.isActive) {
                        if (result != null) continuation.resume(result!!)
                        else continuation.resumeWithException(SafeFailure(failure))
                    }
                }
            })
        }

    override suspend fun login(email: String, password: String): String {
        val json = request("/auth/login", body = JSONObject().put("email", email).put("password", password).toString())
        val token = json.opt("access_token")
        if (token !is String || token.isBlank() || token.any { it.code < 33 || it.code > 126 }) throw SafeFailure(Failure.FORMAT)
        return token
    }
    override suspend fun seniorId(token: String): Long {
        val json = request("/auth/me", token)
        if (json.opt("role") != "senior" || json.opt("is_active") != true) throw SafeFailure(Failure.ROLE)
        return positiveId(json.opt("profile_id"))
    }
    override suspend fun send(token: String, seniorId: Long, route: String, payload: String) {
        if (route !in setOf("locations", "device-status") || seniorId <= 0) throw SafeFailure(Failure.FORMAT)
        positiveId(request("/seniors/$seniorId/$route", token, payload).opt("id"))
    }
}
