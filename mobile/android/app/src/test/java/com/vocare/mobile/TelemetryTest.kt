package com.vocare.mobile

import com.vocare.mobile.telemetry.*
import java.time.Instant
import java.util.UUID
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.async
import kotlinx.coroutines.test.*
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class TelemetryTest {
    private val instant = Instant.parse("2026-01-01T00:00:00Z")
    // Synthetic values generated only in test memory; never real location fixtures.
    private fun location() = LocationSample(kotlin.random.Random(1).nextDouble(), kotlin.random.Random(2).nextDouble(), 12.0, "unknown", instant)
    private fun device() = DeviceSample(50, false, "wifi", "1.0-test", instant)
    private class Source(val location: () -> LocationSample?, val device: () -> DeviceSample) : SensorSource {
        override suspend fun location() = location.invoke()
        override fun device() = device.invoke()
    }
    private class Api : TelemetryApi {
        val token = UUID.randomUUID().toString()
        var failRoute: String? = null
        var failure = Failure.SERVER
        val sent = mutableListOf<Pair<String, String>>()
        var loginGate: CompletableDeferred<Unit>? = null
        override suspend fun login(email: String, password: String): String { loginGate?.await(); return token }
        override suspend fun seniorId(token: String): Long { check(token == this.token); return 42 }
        override suspend fun send(token: String, seniorId: Long, route: String, payload: String) {
            check(token == this.token && seniorId == 42L)
            sent.add(route to payload)
            if (route == failRoute) throw SafeFailure(failure)
        }
    }
    private fun repo(api: Api) = TelemetryRepository(api, Source({ location() }, { device() }), { instant })
    private suspend fun signIn(repo: TelemetryRepository) = repo.login("synthetic@example.invalid", UUID.randomUUID().toString())

    @Test fun payloadContractHasOnlyApprovedFieldsAndTypes() {
        val id = UUID.randomUUID()
        val loc = location().event(id)
        assertEquals(setOf("latitude", "longitude", "accuracy_m", "source", "captured_at", "client_event_id"), loc.keys().asSequence().toSet())
        assertTrue(loc.get("latitude") is Double)
        assertTrue(loc.get("longitude") is Double)
        assertTrue(loc.get("accuracy_m") is Double)
        assertEquals(instant, Instant.parse(loc.getString("captured_at")))
        assertEquals(id, UUID.fromString(loc.getString("client_event_id")))
        val dev = device().event(UUID.randomUUID())
        assertEquals(setOf("battery_percent", "is_charging", "network_type", "app_version", "captured_at", "client_event_id"), dev.keys().asSequence().toSet())
        assertTrue(dev.get("battery_percent") is Int)
        assertTrue(dev.get("is_charging") is Boolean)
        assertEquals(instant, Instant.parse(dev.getString("captured_at")))
    }
    @Test fun batteryAndNetworkMappings() {
        assertEquals(50, batteryPercent(1, 2)); assertEquals(100, batteryPercent(100, 100))
        assertThrows(SafeFailure::class.java) { batteryPercent(-1, 0) }
        assertTrue(chargingState(2)); assertTrue(chargingState(5)); assertFalse(chargingState(3))
        assertEquals("offline", networkType(false, false, false))
        assertEquals("wifi", networkType(true, true, false))
        assertEquals("cellular", networkType(true, false, true))
        assertEquals("unknown", networkType(true, false, false))
        assertEquals("unknown", locationSource("fused")); assertEquals("gps", locationSource("gps"))
        assertEquals("network", locationSource("network"))
    }
    @Test fun retryPreservesPayloadAndDoesNotRepeatSuccessfulLocation() = runTest {
        val api = Api(); val repo = repo(api); signIn(repo)
        api.failRoute = "device-status"
        assertTrue(repo.report().pending)
        api.failRoute = null
        assertFalse(repo.report().pending)
        assertEquals(listOf("locations", "device-status", "device-status"), api.sent.map { it.first })
        assertEquals(api.sent[1].second, api.sent[2].second)
        repo.report()
        assertNotEquals(JSONObject(api.sent[0].second).getString("client_event_id"), JSONObject(api.sent[3].second).getString("client_event_id"))
        assertNotEquals(JSONObject(api.sent[1].second).getString("client_event_id"), JSONObject(api.sent[4].second).getString("client_event_id"))
    }
    @Test fun successfulDeviceIsNotResentWhenLocationFails() = runTest {
        val api = Api(); val repo = repo(api); signIn(repo); api.failRoute = "locations"
        repo.report(); api.failRoute = null; repo.report()
        assertEquals(listOf("locations", "device-status", "locations"), api.sent.map { it.first })
        assertEquals(api.sent[0].second, api.sent[2].second)
    }
    @Test fun permissionDeniedStillSendsDevice() = runTest {
        val api = Api(); val repo = TelemetryRepository(api, Source({ null }, { device() }))
        signIn(repo); repo.report()
        assertEquals(listOf("device-status"), api.sent.map { it.first })
    }
    @Test fun logoutClearsSessionStatusAndPending() = runTest {
        val api = Api(); val repo = repo(api); signIn(repo); api.failRoute = "device-status"; repo.report()
        repo.clear(); assertFalse(repo.signedIn); assertFalse(repo.hasPending); assertEquals(ReportStatus(), repo.status)
        try { repo.report(); fail() } catch (e: SafeFailure) { assertEquals(Failure.SESSION, e.kind) }
    }
    @Test fun unauthorizedClearsBothEventsAndSession() = runTest {
        val api = Api(); val repo = repo(api); signIn(repo)
        api.failRoute = "locations"; api.failure = Failure.SESSION
        try { repo.report(); fail() } catch (e: SafeFailure) { assertEquals(Failure.SESSION, e.kind) }
        assertFalse(repo.signedIn); assertFalse(repo.hasPending); assertEquals(1, api.sent.size)
    }
    @Test fun lateLoginCannotRestoreLoggedOutIdentity() = runTest {
        val api = Api(); api.loginGate = CompletableDeferred(); val repo = repo(api)
        val job = async { signIn(repo) }; runCurrent(); repo.clear(); api.loginGate!!.complete(Unit); job.await()
        assertFalse(repo.signedIn)
    }
    @Test fun urlsRejectCredentialsPathsQueriesAndReleaseHttp() {
        assertEquals("http://10.0.2.2:8000", validateBaseUrl("http://10.0.2.2:8000/", true))
        assertEquals("https://api.example.invalid", validateBaseUrl("https://api.example.invalid", false))
        for (url in listOf("http://api.example.invalid", "https://user:pass@example.invalid", "https://example.invalid/path", "https://example.invalid?key=example", "https://example.invalid#x", "file:///tmp/x", "https://example.invalid:0", "http://10.999.0.1:8000")) {
            assertThrows(SafeFailure::class.java) { validateBaseUrl(url, true) }
        }
        assertThrows(SafeFailure::class.java) { validateBaseUrl("http://10.0.2.2:8000", false) }
    }
    @Test fun httpLoginThenMeUsesBearerIdentityNotLoginBody() = runTest {
        MockWebServer().use { server ->
            val token = UUID.randomUUID().toString()
            server.enqueue(MockResponse().setBody(JSONObject().put("access_token", token).put("profile_id", 999).toString()).addHeader("Set-Cookie", "fixture=ignored"))
            server.enqueue(MockResponse().setBody("{\"profile_id\":42,\"role\":\"senior\",\"is_active\":true}"))
            server.enqueue(MockResponse().setResponseCode(201).setBody("{\"id\":1}"))
            val api = HttpTelemetryApi(server.url("/").toString(), true)
            val actual = api.login("synthetic@example.invalid", UUID.randomUUID().toString())
            val id = api.seniorId(actual); assertEquals(42L, id)
            api.send(actual, id, "device-status", device().event(UUID.randomUUID()).toString())
            val login = server.takeRequest(); assertEquals("/api/v1/auth/login", login.path)
            assertEquals(setOf("email", "password"), JSONObject(login.body.readUtf8()).keys().asSequence().toSet())
            val me = server.takeRequest(); assertEquals("/api/v1/auth/me", me.path)
            assertTrue(me.getHeader("Authorization") == "Bearer $token"); assertNull(me.getHeader("Cookie"))
            assertEquals("1", login.getHeader("X-VoCare-CSRF"))
            assertEquals("/api/v1/seniors/42/device-status", server.takeRequest().path)
        }
    }
    @Test fun allApiRequestsHaveExactlyOneVersionPrefix() = runTest {
        // Both permitted origin forms must produce the same actual HTTP paths.
        for (trailingSlash in listOf(false, true)) {
            MockWebServer().use { server ->
                val token = UUID.randomUUID().toString()
                server.enqueue(MockResponse().setBody(JSONObject().put("access_token", token).toString()))
                server.enqueue(MockResponse().setBody("{\"profile_id\":42,\"role\":\"senior\",\"is_active\":true}"))
                repeat(2) { server.enqueue(MockResponse().setResponseCode(201).setBody("{\"id\":1}")) }
                val origin = server.url("/").toString().trimEnd('/') + if (trailingSlash) "/" else ""
                val api = HttpTelemetryApi(origin, true)
                val actualToken = api.login("synthetic@example.invalid", UUID.randomUUID().toString())
                val id = api.seniorId(actualToken)
                api.send(actualToken, id, "locations", location().event(UUID.randomUUID()).toString())
                api.send(actualToken, id, "device-status", device().event(UUID.randomUUID()).toString())
                val expected = listOf(
                    "POST" to "/api/v1/auth/login", "GET" to "/api/v1/auth/me",
                    "POST" to "/api/v1/seniors/42/locations", "POST" to "/api/v1/seniors/42/device-status")
                for ((method, path) in expected) {
                    val request = server.takeRequest()
                    assertEquals(method, request.method)
                    assertEquals(path, request.path)
                    assertEquals(1, Regex("/api/v1").findAll(request.path!!).count())
                }
                assertEquals(4, server.requestCount)
            }
        }
    }
    @Test fun apiOriginCannotContainVersionPrefix() {
        for (debug in listOf(false, true)) {
            for (suffix in listOf("/api/v1", "/api/v1/", "/api/v1/api/v1", "?path=/api/v1", "#/api/v1")) {
                assertThrows(SafeFailure::class.java) { HttpTelemetryApi("https://example.invalid$suffix", debug) }
            }
        }
    }
    @Test fun familyOrMalformedIdentityRejected() = runTest {
        for (body in listOf("{\"profile_id\":42,\"role\":\"family\",\"is_active\":true}", "{\"profile_id\":\"42\",\"role\":\"senior\",\"is_active\":true}")) {
            MockWebServer().use { server ->
                server.enqueue(MockResponse().setBody(body))
                try { HttpTelemetryApi(server.url("/").toString(), true).seniorId(UUID.randomUUID().toString()); fail() }
                catch (e: SafeFailure) { assertTrue(e.kind in setOf(Failure.ROLE, Failure.FORMAT)) }
            }
        }
    }
    @Test fun httpErrorsAreFixedMessagesAndDoNotReadBodies() = runTest {
        for (code in listOf(401, 403, 409, 422, 429, 500, 503, 302)) {
            MockWebServer().use { server ->
                val private = UUID.randomUUID().toString()
                server.enqueue(MockResponse().setResponseCode(code).setBody(private).addHeader("Location", "https://example.invalid"))
                try { HttpTelemetryApi(server.url("/").toString(), true).login("synthetic@example.invalid", private); fail() }
                catch (e: SafeFailure) {
                    assertEquals(statusFailure(code), e.kind); assertFalse(e.toString().contains(private)); assertNull(e.cause)
                }
                assertEquals(1, server.requestCount)
            }
        }
    }
    @Test fun invalidJsonHasNoRawResponseInError() = runTest {
        MockWebServer().use { server ->
            val private = UUID.randomUUID().toString(); server.enqueue(MockResponse().setBody(private))
            try { HttpTelemetryApi(server.url("/").toString(), true).login("synthetic@example.invalid", private); fail() }
            catch (e: SafeFailure) { assertEquals(Failure.FORMAT, e.kind); assertFalse(e.toString().contains(private)); assertNull(e.cause) }
        }
    }
    @Test fun foregroundTimerStopsOnPauseAndDoesNotResumeAutomatically() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        try {
            val api = Api(); val vm = TelemetryViewModel(repo(api)); vm.foreground(true)
            vm.login("synthetic@example.invalid", UUID.randomUUID().toString()); runCurrent()
            vm.start(); runCurrent(); assertEquals(2, api.sent.size)
            advanceTimeBy(60_000); runCurrent(); assertEquals(4, api.sent.size)
            vm.foreground(false); advanceTimeBy(120_000); runCurrent(); assertEquals(4, api.sent.size)
            vm.foreground(true); advanceTimeBy(60_000); runCurrent(); assertEquals(4, api.sent.size)
            vm.logout(); assertFalse(vm.state.value.signedIn)
        } finally { Dispatchers.resetMain() }
    }
    @Test fun failedPeriodicRoundStopsWithoutUnboundedRetry() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        try {
            val api = Api(); api.failRoute = "device-status"; val vm = TelemetryViewModel(repo(api))
            vm.foreground(true); vm.login("synthetic@example.invalid", UUID.randomUUID().toString()); runCurrent()
            vm.start(); runCurrent(); advanceTimeBy(600_000); runCurrent()
            assertEquals(2, api.sent.size); assertFalse(vm.state.value.periodic)
            vm.logout()
        } finally { Dispatchers.resetMain() }
    }

    @Test fun transportMessagesNeverIncludeExceptionDetails() {
        val private = UUID.randomUUID().toString()
        for (error in listOf(java.net.SocketTimeoutException(private), java.io.IOException(private))) {
            val safe = SafeFailure(transportFailure(error))
            assertFalse(safe.toString().contains(private)); assertNull(safe.cause)
        }
        assertEquals(Failure.TIMEOUT, transportFailure(java.net.SocketTimeoutException()))
        assertEquals(Failure.OFFLINE, transportFailure(java.io.IOException()))
    }
    @Test fun viewModelClearRemovesSessionAndPending() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        try {
            val api = Api(); val repo = repo(api); val vm = TelemetryViewModel(repo)
            val store = androidx.lifecycle.ViewModelStore(); store.put("test", vm)
            vm.foreground(true); vm.login("synthetic@example.invalid", UUID.randomUUID().toString()); runCurrent()
            api.failRoute = "device-status"; vm.reportOnce(); runCurrent(); assertTrue(repo.hasPending)
            store.clear(); assertFalse(repo.signedIn); assertFalse(repo.hasPending)
        } finally { Dispatchers.resetMain() }
    }
    @Test fun stopCancelsPendingLoginAndPreventsLateSession() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        try {
            val api = Api(); api.loginGate = CompletableDeferred(); val repo = repo(api); val vm = TelemetryViewModel(repo)
            vm.foreground(true); vm.login("synthetic@example.invalid", UUID.randomUUID().toString()); runCurrent()
            vm.foreground(false); api.loginGate!!.complete(Unit); runCurrent()
            assertFalse(repo.signedIn); assertFalse(vm.state.value.signedIn)
        } finally { Dispatchers.resetMain() }
    }
    @Test fun revokedLocationPermissionDropsOnlyPendingLocation() = runTest {
        val api = Api(); var allowed = true
        val sensors = object : SensorSource {
            override fun locationAllowed() = allowed
            override suspend fun location() = this@TelemetryTest.location()
            override fun device() = this@TelemetryTest.device()
        }
        val repo = TelemetryRepository(api, sensors); signIn(repo); api.failRoute = "locations"; repo.report()
        allowed = false; api.failRoute = null; repo.report()
        assertEquals(2, api.sent.size); assertFalse(repo.hasPending)
    }
    @Test fun manifestsKeepReleaseCleartextDisabled() {
        val main = java.io.File("src/main/AndroidManifest.xml").readText()
        val debug = java.io.File("src/debug/AndroidManifest.xml").readText()
        assertTrue(main.contains("android:usesCleartextTraffic=\"false\""))
        assertTrue(debug.contains("android:usesCleartextTraffic=\"true\""))
        assertFalse(main.contains("ACCESS_BACKGROUND_LOCATION"))
        assertFalse(main.contains("<service"))
        assertTrue(debug.contains("android.permission.ACCESS_LOCAL_NETWORK"))
        assertFalse(main.contains("android.permission.ACCESS_LOCAL_NETWORK"))
    }
}
