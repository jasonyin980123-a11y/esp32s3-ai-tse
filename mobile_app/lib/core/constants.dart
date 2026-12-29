/// 『聲』臨其『靜』—— 統一音訊與通訊規格常數
/// 嚴格對齊 GEMINI.md 規範：16000 Hz / 16-bit Signed PCM / Mono
class AppConstants {
  AppConstants._();

  // ==================== 音訊錄製規格 ====================
  static const int sampleRate = 16000;
  static const int numChannels = 1;
  static const int bitsPerSample = 16;
  static const int bytesPerSample = bitsPerSample ~/ 8;
  static const int bytesPerSecond = sampleRate * numChannels * bytesPerSample; // 32000 Bytes/s

  // 聲紋註冊時長限制（5 ~ 10 秒）
  static const int minEnrollSeconds = 5;
  static const int maxEnrollSeconds = 10;

  // ==================== 後端通訊契約 ====================
  static const int defaultServerPort = 8000;
  static const String defaultServerHost = '192.168.1.100:8000';
  static const String enrollEndpointPath = '/api/v1/enroll';
  static const String wsEndpointPath = '/ws/v1/app';

  // ==================== 60fps 視覺化參數 ====================
  /// 雙軌波形歷史點數（約 3 秒視覺長度 @ 60fps 插值更新）
  static const int waveformHistoryLength = 180;

  // ==================== 本地偏好設定鍵值 ====================
  static const String prefKeyServerHost = 'tse_server_host';
  static const String prefKeyMockMode = 'tse_mock_mode';
  static const String prefKeyUseTls = 'tse_use_tls';
}
