package com.vocare.mobile

import android.Manifest
import android.os.Bundle
import android.os.Build
import android.content.pm.PackageManager
import androidx.core.content.ContextCompat
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import com.vocare.mobile.telemetry.*
import com.vocare.mobile.ui.theme.VoCareMobileTheme
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter

class MainActivity : ComponentActivity() {
    private lateinit var viewModel: TelemetryViewModel
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        enableEdgeToEdge()
        val sensors = AndroidSensors(applicationContext)
        val api = try { HttpTelemetryApi(BuildConfig.API_BASE_URL, BuildConfig.DEBUG) }
        catch (_: SafeFailure) {
            object : TelemetryApi {
                override suspend fun login(email: String, password: String): String = throw SafeFailure(Failure.CONFIG)
                override suspend fun seniorId(token: String): Long = throw SafeFailure(Failure.CONFIG)
                override suspend fun send(token: String, seniorId: Long, route: String, payload: String): Unit = throw SafeFailure(Failure.CONFIG)
            }
        }
        viewModel = ViewModelProvider(this, object : ViewModelProvider.Factory {
            override fun <T : ViewModel> create(modelClass: Class<T>): T {
                @Suppress("UNCHECKED_CAST")
                return TelemetryViewModel(TelemetryRepository(api, sensors)) as T
            }
        })[TelemetryViewModel::class.java]
        setContent {
            VoCareMobileTheme {
                val state by viewModel.state.collectAsState()
                var email by remember { mutableStateOf("") }
                var password by remember { mutableStateOf("") }
                fun lanAllowed() = !BuildConfig.DEBUG || Build.VERSION.SDK_INT < 37 ||
                    ContextCompat.checkSelfPermission(this, "android.permission.ACCESS_LOCAL_NETWORK") == PackageManager.PERMISSION_GRANTED
                var lanPermission by remember { mutableStateOf(lanAllowed()) }
                val lanLauncher = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { lanPermission = it }
                var permission by remember { mutableStateOf(sensors.hasLocationPermission()) }
                val launcher = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { permission = sensors.hasLocationPermission() }
                DisposableEffect(lifecycle) {
                    val observer = LifecycleEventObserver { _, event ->
                        if (event == Lifecycle.Event.ON_RESUME) { permission = sensors.hasLocationPermission(); lanPermission = lanAllowed() }
                        if (event == Lifecycle.Event.ON_PAUSE) password = ""
                    }
                    lifecycle.addObserver(observer)
                    onDispose { lifecycle.removeObserver(observer); password = "" }
                }
                Scaffold(modifier = Modifier.fillMaxSize()) { inset ->
                    Column(Modifier.padding(inset).imePadding().verticalScroll(rememberScrollState()).padding(20.dp), verticalArrangement = Arrangement.spacedBy(16.dp)) {
                        Text("VoCare 手機回報", style = MaterialTheme.typography.headlineMedium, modifier = Modifier.semantics { heading() })
                        Text("只在此畫面開啟時回報。離開畫面會停止，返回後需再次按下開始。", style = MaterialTheme.typography.bodyLarge)
                        if (!lanPermission) {
                            Text("本機測試需要連接同一網路的 VoCare 電腦；請先允許本機網路連線。")
                            Button(onClick = { lanLauncher.launch("android.permission.ACCESS_LOCAL_NETWORK") }, modifier = Modifier.fillMaxWidth().heightIn(min = 56.dp)) { Text("允許本機網路") }
                        }
                        if (!state.signedIn) {
                            Text("長者登入", style = MaterialTheme.typography.titleLarge, modifier = Modifier.semantics { heading() })
                            OutlinedTextField(email, { email = it }, label = { Text("電子郵件") }, singleLine = true, keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Email), enabled = !state.busy, modifier = Modifier.fillMaxWidth())
                            OutlinedTextField(password, { password = it }, label = { Text("密碼") }, singleLine = true, visualTransformation = PasswordVisualTransformation(), keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password), enabled = !state.busy, modifier = Modifier.fillMaxWidth())
                            Button(onClick = { viewModel.login(email.trim(), password); password = "" }, enabled = lanPermission && !state.busy && email.isNotBlank() && password.isNotBlank(), modifier = Modifier.fillMaxWidth().heightIn(min = 56.dp)) { Text(if (state.busy) "正在登入…" else "登入") }
                        } else {
                            Text("已使用長者身分登入", style = MaterialTheme.typography.titleLarge)
                            Text(if (permission) "位置權限：已允許（包含概略位置）" else "位置權限：尚未允許")
                            Text("位置用來提供家屬查看你授權分享的位置。拒絕位置權限仍可回報手機電量及網路狀態。")
                            if (!permission) Button(onClick = { launcher.launch(arrayOf(Manifest.permission.ACCESS_COARSE_LOCATION, Manifest.permission.ACCESS_FINE_LOCATION)) }, modifier = Modifier.fillMaxWidth().heightIn(min = 56.dp)) { Text("允許使用位置") }
                            Button(onClick = viewModel::reportOnce, enabled = !state.busy && !state.periodic, modifier = Modifier.fillMaxWidth().heightIn(min = 56.dp)) { Text(if (state.report.pending) "重試尚未成功的回報" else "上報一次") }
                            Button(onClick = viewModel::start, enabled = !state.busy && !state.periodic && !state.report.pending, modifier = Modifier.fillMaxWidth().heightIn(min = 56.dp)) { Text("開始定期上報（每 60 秒）") }
                            Button(onClick = viewModel::stop, enabled = state.periodic || state.busy, modifier = Modifier.fillMaxWidth().heightIn(min = 56.dp)) { Text("停止上報") }
                            Text(if (state.busy) "正在取得資料或上報…" else if (state.periodic) "定期上報中" else "定期上報已停止", modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                            Text("位置：${state.report.location}")
                            Text("位置最近成功：${displayTime(state.report.locationSuccess)}")
                            Text("手機狀態：${state.report.device}")
                            Text("手機最近成功：${displayTime(state.report.deviceSuccess)}")
                            Button(onClick = { email = ""; password = ""; viewModel.logout() }, modifier = Modifier.fillMaxWidth().heightIn(min = 56.dp)) { Text("登出") }
                        }
                        if (state.message.isNotEmpty()) Text(state.message, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                    }
                }
            }
        }
    }
    override fun onResume() { super.onResume(); if (::viewModel.isInitialized) viewModel.foreground(true) }
    override fun onPause() { if (::viewModel.isInitialized) viewModel.foreground(false); super.onPause() }
}
private fun displayTime(value: Instant?): String = value?.atZone(ZoneId.systemDefault())?.format(DateTimeFormatter.ofPattern("MM/dd HH:mm:ss")) ?: "尚無成功回報"
