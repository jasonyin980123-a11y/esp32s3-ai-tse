package com.esp32s3.aitse.esp32s3_ai_tse_app

import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine

class MainActivity : FlutterActivity() {
    private var pcmPlayerChannel: AndroidPcmPlayerChannel? = null

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        pcmPlayerChannel = AndroidPcmPlayerChannel(
            context = applicationContext,
            messenger = flutterEngine.dartExecutor.binaryMessenger,
        )
    }

    override fun onDestroy() {
        pcmPlayerChannel?.dispose()
        pcmPlayerChannel = null
        super.onDestroy()
    }
}
