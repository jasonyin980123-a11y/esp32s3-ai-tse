import 'dart:async';
import 'dart:math' as math;
import 'dart:typed_data';

import '../core/constants.dart';
import '../core/wav_utils.dart';
import '../models/telemetry_data.dart';
import 'backend_interface.dart';

/// 離線模擬引擎（Mock Backend Service）
/// 在尚未啟動筆電 FastAPI 與 ESP32-S3 硬體時，以 ~12 Hz (對齊 10~15 Hz 規範)
/// 動態模擬目標語音包絡線、背景環境噪音、RMS 靜音門檻與 ΔSNR 變化，並真實檢驗上傳之 WAV 檔頭規格。
class MockBackendService implements TseBackendClient {
  MockBackendService({bool initiallyEnrolled = false})
      : _enrolled = initiallyEnrolled;

  final StreamController<TelemetryFrame> _telemetryController =
      StreamController<TelemetryFrame>.broadcast();
  final StreamController<ConnectionStateStatus> _connectionController =
      StreamController<ConnectionStateStatus>.broadcast();

  final math.Random _rng = math.Random();
  Timer? _tickTimer;
  ConnectionStateStatus _status = ConnectionStateStatus.disconnected;
  TseMode _mode = TseMode.bypass;
  bool _enrolled;
  int _tickCount = 0;

  @override
  Stream<TelemetryFrame> get telemetryStream => _telemetryController.stream;

  @override
  Stream<ConnectionStateStatus> get connectionStream =>
      _connectionController.stream;

  @override
  ConnectionStateStatus get currentStatus => _status;

  bool get isEnrolled => _enrolled;
  TseMode get currentMode => _mode;

  void _updateStatus(ConnectionStateStatus next) {
    _status = next;
    if (!_connectionController.isClosed) {
      _connectionController.add(next);
    }
  }

  @override
  Future<void> connect() async {
    _tickTimer?.cancel();
    _updateStatus(ConnectionStateStatus.mockActive);

    // 以 80ms 週期 (12.5 Hz，符合後端 10~15 Hz 推送契約) 產生擬真遙測幀
    _tickTimer = Timer.periodic(const Duration(milliseconds: 80), (_) {
      _emitSimulatedFrame();
    });
    _emitSimulatedFrame();
  }

  @override
  Future<void> disconnect() async {
    _tickTimer?.cancel();
    _tickTimer = null;
    _updateStatus(ConnectionStateStatus.disconnected);
  }

  @override
  Future<void> onAppResumed() async {
    if (_status != ConnectionStateStatus.mockActive) {
      await connect();
    }
  }

  @override
  Future<void> setMode(TseMode mode) async {
    _mode = mode;
    if (_status == ConnectionStateStatus.mockActive) {
      _emitSimulatedFrame();
    }
  }

  @override
  Future<EnrollmentResult> uploadVoiceprintWav(
    Uint8List wavBytes, {
    String filename = 'voiceprint.wav',
  }) async {
    // 模擬區域網上傳 + VAD 裁切 + ECAPA-TDNN 192 維聲紋向量抽取耗時
    await Future<void>.delayed(const Duration(milliseconds: 450));

    final info = WavUtils.inspectWavHeader(wavBytes);
    if (!info.matchesTseContract) {
      return EnrollmentResult(
        success: false,
        durationSec: info.durationSeconds,
        embeddingDim: 0,
        message: info.errorReason ??
            '音訊規格不符（收到 ${info.sampleRate}Hz / ${info.numChannels}ch / ${info.bitsPerSample}bit，需為 16000Hz / Mono / 16-bit WAV）',
        timestamp: DateTime.now(),
      );
    }

    final sec = info.durationSeconds;
    if (sec < AppConstants.minEnrollSeconds - 0.2) {
      return EnrollmentResult(
        success: false,
        durationSec: sec,
        embeddingDim: 0,
        message:
            '錄音長度僅 ${sec.toStringAsFixed(1)} 秒，請至少錄滿 ${AppConstants.minEnrollSeconds} 秒以確保聲紋品質',
        timestamp: DateTime.now(),
      );
    }

    _enrolled = true;
    return EnrollmentResult(
      success: true,
      durationSec: sec,
      embeddingDim: 192,
      message:
          '模擬註冊成功！已驗證 16kHz Mono WAV（${sec.toStringAsFixed(1)} 秒），快取 192 維 ECAPA-TDNN 聲紋向量',
      timestamp: DateTime.now(),
    );
  }

  @override
  Future<bool> clearVoiceprint() async {
    _enrolled = false;
    _mode = TseMode.bypass;
    if (_status == ConnectionStateStatus.mockActive) {
      _emitSimulatedFrame();
    }
    return true;
  }

  void _emitSimulatedFrame() {
    if (_telemetryController.isClosed) return;
    _tickCount++;

    final t = _tickCount * 0.08; // 秒

    // 模擬背景環境噪音與旁人干擾語音 (0.14 ~ 0.30)
    final ambientNoise = 0.16 +
        0.05 * math.sin(t * 2.3).abs() +
        0.06 * _rng.nextDouble();

    // 模擬目標說話者自然斷句（約每 3.2 秒一個語句群，夾帶音節起伏與停頓）
    final phraseGate = math.sin(t * 1.95);
    final isTargetSpeaking = phraseGate > -0.15;
    final syllableEnvelope = isTargetSpeaking
        ? (0.28 +
                0.32 * math.sin(t * 9.5).abs() +
                0.10 * _rng.nextDouble()) *
            ((phraseGate + 0.15) / 1.15).clamp(0.25, 1.0)
        : 0.0;

    // 麥克風收到的混合含噪能量 (Raw RMS)
    final rawRms = math
        .sqrt(syllableEnvelope * syllableEnvelope + ambientNoise * ambientNoise)
        .clamp(0.02, 0.96);

    double cleanRms;
    double deltaSnrDb;
    double latencyMs;
    double inferenceMs;
    double speakerSimilarity;
    bool gateActive;

    if (_mode == TseMode.aiDenoise && _enrolled) {
      // AI 聲紋降噪模式：抑制環境與旁人噪音，停頓低於門檻時輸出趨近靜音
      if (isTargetSpeaking) {
        final residualNoise = ambientNoise * 0.16;
        cleanRms = (syllableEnvelope * 0.94 + residualNoise).clamp(0.03, 0.92);
        deltaSnrDb = 11.2 + 2.4 * math.sin(t * 3.1) + (_rng.nextDouble() - 0.5);
        inferenceMs = 3.2 + _rng.nextDouble() * 2.6;
        speakerSimilarity = 0.78 + _rng.nextDouble() * 0.14;
        gateActive = false;
      } else {
        // 模擬 GEMINI.md 規範之 RMS 靜音門檻防呆：非目標說話時段壓低至靜音底噪
        cleanRms = (0.012 + 0.015 * _rng.nextDouble()).clamp(0.0, 0.05);
        deltaSnrDb = 13.5 + (_rng.nextDouble() - 0.5) * 1.2;
        inferenceMs = 0.0;
        speakerSimilarity = 0.65 + _rng.nextDouble() * 0.10;
        gateActive = true;
      }
      // Phase 3 端到端延遲預算 < 100ms（模擬 LAN + <10ms FP16 推論 + Jitter Buffer ≈ 34ms）
      latencyMs = 32.0 + _rng.nextDouble() * 4.5;
    } else {
      // Bypass 原音直通模式（或尚未完成聲紋註冊時降級直通）
      cleanRms = (rawRms * (0.98 + 0.03 * _rng.nextDouble())).clamp(0.02, 0.96);
      deltaSnrDb = (_rng.nextDouble() - 0.5) * 0.3;
      // Phase 1 LAN Bypass 延遲 < 50ms（模擬 ≈ 21ms）
      latencyMs = 19.5 + _rng.nextDouble() * 3.5;
      inferenceMs = 0.0;
      speakerSimilarity =
          _enrolled ? (0.72 + _rng.nextDouble() * 0.10) : 0.0;
      gateActive = false;
    }

    _telemetryController.add(
      TelemetryFrame(
        mode: _mode,
        enrolled: _enrolled,
        rawRms: rawRms,
        cleanRms: cleanRms,
        deltaSnrDb: deltaSnrDb,
        latencyMs: latencyMs,
        inferenceMs: inferenceMs,
        speakerSimilarity: speakerSimilarity,
        gateActive: gateActive,
        esp32Connected: true,
        timestamp: DateTime.now(),
      ),
    );
  }

  @override
  void dispose() {
    _tickTimer?.cancel();
    _telemetryController.close();
    _connectionController.close();
  }
}
