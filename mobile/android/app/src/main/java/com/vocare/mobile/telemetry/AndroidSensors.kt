package com.vocare.mobile.telemetry

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.BatteryManager
import androidx.core.content.ContextCompat
import com.google.android.gms.location.CurrentLocationRequest
import com.google.android.gms.location.LocationServices
import com.google.android.gms.location.Priority
import com.google.android.gms.tasks.CancellationTokenSource
import com.vocare.mobile.BuildConfig
import java.time.Instant
import kotlin.coroutines.resume
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withTimeoutOrNull

class AndroidSensors(private val context: Context) : SensorSource {
    fun hasLocationPermission() = ContextCompat.checkSelfPermission(context, Manifest.permission.ACCESS_COARSE_LOCATION) == PackageManager.PERMISSION_GRANTED ||
        ContextCompat.checkSelfPermission(context, Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED

    override fun locationAllowed() = hasLocationPermission()

    @SuppressLint("MissingPermission") // Runtime guard below, cancellation on Activity pause.
    override suspend fun location(): LocationSample? {
        if (!hasLocationPermission()) return null
        return withTimeoutOrNull(20_000) {
            suspendCancellableCoroutine { continuation ->
                val cancellation = CancellationTokenSource()
                continuation.invokeOnCancellation { cancellation.cancel() }
                val request = CurrentLocationRequest.Builder().setMaxUpdateAgeMillis(0)
                    .setDurationMillis(15_000).setPriority(Priority.PRIORITY_BALANCED_POWER_ACCURACY).build()
                try {
                    LocationServices.getFusedLocationProviderClient(context).getCurrentLocation(request, cancellation.token)
                        .addOnSuccessListener { location ->
                            if (continuation.isActive) continuation.resume(location?.takeIf { it.hasAccuracy() }?.let {
                                LocationSample(it.latitude, it.longitude, it.accuracy.toDouble(), locationSource(it.provider), Instant.ofEpochMilli(it.time))
                            })
                        }.addOnFailureListener { if (continuation.isActive) continuation.resume(null) }
                        .addOnCanceledListener { if (continuation.isActive) continuation.resume(null) }
                } catch (_: Exception) { if (continuation.isActive) continuation.resume(null) }
            }
        }
    }
    override fun device(): DeviceSample {
        val battery = context.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED)) ?: throw SafeFailure(Failure.SENSOR)
        val percent = batteryPercent(battery.getIntExtra(BatteryManager.EXTRA_LEVEL, -1), battery.getIntExtra(BatteryManager.EXTRA_SCALE, -1))
        val manager = context.getSystemService(ConnectivityManager::class.java)
        val network = manager.activeNetwork
        val capabilities = network?.let { manager.getNetworkCapabilities(it) }
        return DeviceSample(percent, chargingState(battery.getIntExtra(BatteryManager.EXTRA_STATUS, -1)),
            networkType(network != null, capabilities?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true,
                capabilities?.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) == true), BuildConfig.VERSION_NAME, Instant.now())
    }
}
