package com.esp32s3.aitse.esp32s3_ai_tse_app

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioDeviceInfo
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioTrack
import android.os.Build
import io.flutter.plugin.common.BinaryMessenger
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Android 原生低延遲 16kHz / 16-bit Signed PCM / Mono 播放器（MethodChannel）。
 * 專供「手機通話模式（方案 A）」使用，零新增第三方 pubspec 依賴。
 */
class AndroidPcmPlayerChannel(
    private val context: Context,
    messenger: BinaryMessenger,
) : MethodChannel.MethodCallHandler {

    companion object {
        const val CHANNEL_NAME = "com.esp32s3.aitse/pcm_player"
        private const val CHUNK_BYTES = 640 // 20ms @ 16kHz 16-bit mono
        private const val JITTER_QUEUE_CAPACITY = 8 // 最多緩衝 160ms，防網路抖動無限累積延遲
        private const val PREFILL_PACKETS = 2 // 40ms Jitter Buffer 啟動門檻
    }

    private val channel = MethodChannel(messenger, CHANNEL_NAME)
    private val audioManager = context.getSystemService(Context.AUDIO_SERVICE) as AudioManager

    private val queue = ArrayBlockingQueue<ByteArray>(JITTER_QUEUE_CAPACITY)
    private val running = AtomicBoolean(false)
    private val stateLock = Any()

    private var audioTrack: AudioTrack? = null
    private var workerThread: Thread? = null
    private var previousAudioMode: Int? = null
    private var previousSpeakerphoneOn: Boolean? = null
    private var currentSpeakerphone: Boolean = true

    init {
        channel.setMethodCallHandler(this)
    }

    override fun onMethodCall(call: MethodCall, result: MethodChannel.Result) {
        when (call.method) {
            "start" -> {
                val sampleRate = call.argument<Int>("sampleRate") ?: 16000
                val speakerphone = call.argument<Boolean>("speakerphone") ?: true
                try {
                    start(sampleRate, speakerphone)
                    result.success(true)
                } catch (e: Exception) {
                    result.error("PCM_START_ERROR", e.message, null)
                }
            }

            "feed" -> {
                val bytes = call.argument<ByteArray>("bytes")
                if (bytes != null && bytes.isNotEmpty()) {
                    feed(bytes)
                }
                result.success(true)
            }

            "setSpeakerphone" -> {
                val enabled = call.argument<Boolean>("enabled") ?: true
                try {
                    setSpeakerphone(enabled)
                    result.success(true)
                } catch (e: Exception) {
                    result.error("PCM_ROUTE_ERROR", e.message, null)
                }
            }

            "stop" -> {
                stop()
                result.success(true)
            }

            else -> result.notImplemented()
        }
    }

    private fun start(sampleRate: Int, speakerphone: Boolean) {
        synchronized(stateLock) {
            stopLocked()

            previousAudioMode = audioManager.mode
            previousSpeakerphoneOn = readLegacySpeakerphoneState()
            currentSpeakerphone = speakerphone

            audioManager.mode = AudioManager.MODE_IN_COMMUNICATION
            applyAudioRoute(speakerphone)

            val minBuf = AudioTrack.getMinBufferSize(
                sampleRate,
                AudioFormat.CHANNEL_OUT_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
            )
            val bufferSize = maxOf(minBuf, CHUNK_BYTES * 4)

            val attrs = AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION)
                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                .build()

            val format = AudioFormat.Builder()
                .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                .setSampleRate(sampleRate)
                .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                .build()

            val track = AudioTrack.Builder()
                .setAudioAttributes(attrs)
                .setAudioFormat(format)
                .setBufferSizeInBytes(bufferSize)
                .setTransferMode(AudioTrack.MODE_STREAM)
                .build()

            queue.clear()
            audioTrack = track
            running.set(true)

            val thread = Thread({
                var startedPlayback = false
                try {
                    while (running.get()) {
                        val packet = queue.poll(50, TimeUnit.MILLISECONDS) ?: continue
                        if (!startedPlayback) {
                            if (queue.size + 1 < PREFILL_PACKETS) {
                                // 等待累積 2 個封包 (40ms) 後啟動播放以吸收抖動
                                val nextPacket = queue.poll(40, TimeUnit.MILLISECONDS)
                                track.play()
                                startedPlayback = true
                                track.write(packet, 0, packet.size)
                                if (nextPacket != null) {
                                    track.write(nextPacket, 0, nextPacket.size)
                                }
                                continue
                            } else {
                                track.play()
                                startedPlayback = true
                            }
                        }
                        track.write(packet, 0, packet.size)
                    }
                } catch (_: InterruptedException) {
                    // 正常停止
                } catch (_: Throwable) {
                    // 防止播放執行緒例外導致 App 崩潰
                }
            }, "pcm-player-thread")
            thread.isDaemon = true
            workerThread = thread
            thread.start()
        }
    }

    private fun feed(bytes: ByteArray) {
        if (!running.get()) return
        // 若佇列已滿，丟棄最舊一幀再寫入最新音訊，確保延遲維持低檔
        while (!queue.offer(bytes)) {
            queue.poll()
            if (!running.get()) return
        }
    }

    private fun setSpeakerphone(enabled: Boolean) {
        synchronized(stateLock) {
            currentSpeakerphone = enabled
            if (running.get()) {
                applyAudioRoute(enabled)
            }
        }
    }

    private fun applyAudioRoute(speakerphone: Boolean) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            val devices = audioManager.availableCommunicationDevices
            // 若已連接有線 / USB / 藍牙耳機，優先交給外接裝置避免強搶造成爆音或嘯叫
            val externalDevice = devices.firstOrNull { dev ->
                dev.type == AudioDeviceInfo.TYPE_WIRED_HEADSET ||
                    dev.type == AudioDeviceInfo.TYPE_WIRED_HEADPHONES ||
                    dev.type == AudioDeviceInfo.TYPE_USB_HEADSET ||
                    dev.type == AudioDeviceInfo.TYPE_USB_DEVICE ||
                    dev.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO ||
                    dev.type == AudioDeviceInfo.TYPE_BLE_HEADSET
            }
            if (externalDevice != null) {
                audioManager.setCommunicationDevice(externalDevice)
                return
            }

            val desiredType = if (speakerphone) {
                AudioDeviceInfo.TYPE_BUILTIN_SPEAKER
            } else {
                AudioDeviceInfo.TYPE_BUILTIN_EARPIECE
            }
            val target = devices.firstOrNull { it.type == desiredType }
            if (target != null) {
                audioManager.setCommunicationDevice(target)
            }
        } else {
            setLegacySpeakerphoneState(speakerphone)
        }
    }

    @Suppress("DEPRECATION")
    private fun readLegacySpeakerphoneState(): Boolean {
        return audioManager.isSpeakerphoneOn
    }

    @Suppress("DEPRECATION")
    private fun setLegacySpeakerphoneState(enabled: Boolean) {
        audioManager.isSpeakerphoneOn = enabled
    }

    private fun stop() {
        synchronized(stateLock) {
            stopLocked()
        }
    }

    private fun stopLocked() {
        running.set(false)
        workerThread?.interrupt()
        try {
            workerThread?.join(300)
        } catch (_: InterruptedException) {
            // 忽略
        }
        workerThread = null
        queue.clear()

        audioTrack?.let { track ->
            try {
                track.pause()
                track.flush()
                track.stop()
            } catch (_: Throwable) {
                // 忽略重複停止狀態例外
            } finally {
                track.release()
            }
        }
        audioTrack = null

        previousAudioMode?.let { mode ->
            try {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                    audioManager.clearCommunicationDevice()
                } else {
                    previousSpeakerphoneOn?.let { prevSpk ->
                        setLegacySpeakerphoneState(prevSpk)
                    }
                }
                audioManager.mode = mode
            } catch (_: Throwable) {
                // 忽略還原時例外
            }
        }
        previousAudioMode = null
        previousSpeakerphoneOn = null
    }

    fun dispose() {
        channel.setMethodCallHandler(null)
        stop()
    }
}
