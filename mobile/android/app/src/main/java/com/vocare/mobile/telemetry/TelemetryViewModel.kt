package com.vocare.mobile.telemetry

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

data class ScreenState(val signedIn: Boolean = false, val busy: Boolean = false,
                       val periodic: Boolean = false, val message: String = "",
                       val report: ReportStatus = ReportStatus())
class TelemetryViewModel(private val repository: TelemetryRepository) : ViewModel() {
    private val mutable = MutableStateFlow(ScreenState())
    val state = mutable.asStateFlow()
    private var foreground = false
    private var work: Job? = null
    private var periodic: Job? = null
    fun foreground(value: Boolean) {
        foreground = value
        if (!value) stop()
    }
    fun login(email: String, password: String) {
        if (!foreground || mutable.value.busy) return
        mutable.value = ScreenState(busy = true)
        work = viewModelScope.launch {
            try {
                repository.login(email, password)
                mutable.value = ScreenState(signedIn = repository.signedIn)
            } catch (e: CancellationException) { throw e }
            catch (e: SafeFailure) { mutable.value = ScreenState(message = e.kind.messageText) }
            catch (_: Exception) { repository.clear(); mutable.value = ScreenState(message = Failure.SERVER.messageText) }
        }
    }
    fun reportOnce() {
        if (!foreground || !repository.signedIn || mutable.value.busy) return
        mutable.value = mutable.value.copy(busy = true)
        work = viewModelScope.launch {
            try {
                val report = repository.report()
                mutable.value = mutable.value.copy(report = report, busy = false)
                // A failed event needs an explicit manual retry; never retry forever on a timer.
                if (report.pending) { periodic?.cancel(); periodic = null; mutable.value = mutable.value.copy(periodic = false) }
            } catch (e: CancellationException) { throw e }
            catch (e: SafeFailure) {
                stop()
                mutable.value = ScreenState(signedIn = repository.signedIn, report = repository.status, message = e.kind.messageText)
            } catch (_: Exception) {
                stop()
                mutable.value = mutable.value.copy(message = Failure.SERVER.messageText)
            }
        }
    }
    fun start() {
        if (!foreground || !repository.signedIn || mutable.value.busy || periodic != null || repository.hasPending) return
        mutable.value = mutable.value.copy(periodic = true)
        periodic = viewModelScope.launch {
            while (foreground && repository.signedIn) {
                reportOnce()
                work?.join()
                delay(60_000)
            }
        }
    }
    fun stop() {
        periodic?.cancel(); periodic = null
        work?.cancel(); work = null
        mutable.value = mutable.value.copy(busy = false, periodic = false, report = repository.status.copy(pending = repository.hasPending))
    }
    fun logout() { stop(); repository.clear(); mutable.value = ScreenState() }
    override fun onCleared() { logout(); super.onCleared() }
}
