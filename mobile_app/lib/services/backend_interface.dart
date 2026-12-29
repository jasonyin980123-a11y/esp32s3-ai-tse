import 'dart:typed_data';

import '../models/telemetry_data.dart';

/// 後端服務統一抽象介面（可無縫切換「真實 FastAPI 區域網連線」與「離線 Mock 模擬引擎」）
abstract class TseBackendClient {
  /// 10~15 Hz 波形能量與 ΔSNR 即時串流
  Stream<TelemetryFrame> get telemetryStream;

  /// 連線狀態變更串流
  Stream<ConnectionStateStatus> get connectionStream;

  /// 目前連線狀態
  ConnectionStateStatus get currentStatus;

  /// 啟動連線（或啟動模擬器）
  Future<void> connect();

  /// 中斷連線
  Future<void> disconnect();

  /// 當手機 App 從背景切回前景 (`AppLifecycleState.resumed`) 時觸發自動檢查與重連
  Future<void> onAppResumed();

  /// 切換運作模式 (`bypass` / `ai_denoise`)
  Future<void> setMode(TseMode mode);

  /// HTTP POST 上傳 5~10 秒 16kHz 單聲道 WAV 聲紋檔進行註冊
  Future<EnrollmentResult> uploadVoiceprintWav(
    Uint8List wavBytes, {
    String filename = 'voiceprint.wav',
  });

  /// 清除後端快取之目標聲紋向量並切回原音直通模式
  Future<bool> clearVoiceprint();

  /// 釋放計時器與連線資源
  void dispose();
}
