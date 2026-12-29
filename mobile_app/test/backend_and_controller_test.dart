import 'package:esp32s3_ai_tse_app/models/telemetry_data.dart';
import 'package:esp32s3_ai_tse_app/services/app_controller.dart';
import 'package:esp32s3_ai_tse_app/services/backend_service.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('Step 5 — FastAPI 端點組裝與 AppController 狀態同步測試', () {
    test('buildEndpoints 正確產生區域網明文 HTTP/WS 與 iPhone 加密 HTTPS/WSS 網址', () {
      final plain = FastApiBackendService.buildEndpoints('192.168.0.88:8000');
      expect(
        plain.enrollUri.toString(),
        equals('http://192.168.0.88:8000/api/v1/enroll'),
      );
      expect(
        plain.wsUri.toString(),
        equals('ws://192.168.0.88:8000/ws/v1/app'),
      );

      final secure = FastApiBackendService.buildEndpoints(
        'https://192.168.0.88:8443/',
      );
      expect(
        secure.enrollUri.toString(),
        equals('https://192.168.0.88:8443/api/v1/enroll'),
      );
      expect(
        secure.wsUri.toString(),
        equals('wss://192.168.0.88:8443/ws/v1/app'),
      );
    });

    test('normalizeServerHost 自動補上 :8000、轉全形冒號並移除多餘空白', () {
      expect(
        FastApiBackendService.normalizeServerHost('172.20.10.10'),
        equals('172.20.10.10:8000'),
      );
      expect(
        FastApiBackendService.normalizeServerHost('172.18.29.195\uFF1A8000'),
        equals('172.18.29.195:8000'),
      );
      expect(
        FastApiBackendService.normalizeServerHost(' 172.18.29.195 : 8000 '),
        equals('172.18.29.195:8000'),
      );

      final autoPort = FastApiBackendService.buildEndpoints('172.20.10.10');
      expect(
        autoPort.enrollUri.toString(),
        equals('http://172.20.10.10:8000/api/v1/enroll'),
      );
      expect(
        autoPort.wsUri.toString(),
        equals('ws://172.20.10.10:8000/ws/v1/app'),
      );
    });

    test('關閉 Mock 模擬模式時立即清除殘留的 ESP32 已連線徽章狀態', () async {
      SharedPreferences.setMockInitialValues(<String, Object>{});
      final controller = AppController();
      await controller.initialize();

      expect(controller.useMockMode, isTrue);
      expect(controller.latestTelemetry.esp32Connected, isTrue);

      await controller.setMockMode(false);
      expect(controller.useMockMode, isFalse);
      expect(controller.latestTelemetry.esp32Connected, isFalse);
      expect(controller.isEnrolled, isFalse);

      controller.dispose();
    });

    test('AppController 攔截未註冊切換，註冊後可開啟 AI 降噪並支援前景恢復重連', () async {
      SharedPreferences.setMockInitialValues(<String, Object>{});
      final controller = AppController();
      await controller.initialize();

      expect(controller.useMockMode, isTrue);
      expect(
        controller.connectionStatus,
        equals(ConnectionStateStatus.mockActive),
      );
      expect(controller.isEnrolled, isFalse);

      // 未註冊聲紋前，嘗試切換 AI 降噪應被防呆攔截
      final blocked = await controller.switchMode(TseMode.aiDenoise);
      expect(blocked, isFalse);
      expect(controller.selectedMode, equals(TseMode.bypass));

      // 完成 6 秒測試聲紋上傳後，即可成功切換 AI 降噪
      await controller.enrollWithSyntheticSample();
      expect(controller.isEnrolled, isTrue);

      final switched = await controller.switchMode(TseMode.aiDenoise);
      expect(switched, isTrue);
      expect(controller.selectedMode, equals(TseMode.aiDenoise));

      // 模擬手機從背景切回前景 (`AppLifecycleState.resumed`)
      await controller.handleAppLifecycleState(AppLifecycleState.resumed);
      expect(
        controller.connectionStatus,
        equals(ConnectionStateStatus.mockActive),
      );

      // 清除聲紋後應同步將 isEnrolled 還原為 false 且切回 bypass
      await controller.clearVoiceprint();
      expect(controller.isEnrolled, isFalse);
      expect(controller.selectedMode, equals(TseMode.bypass));

      controller.dispose();
    });

    test('TelemetryFrame.fromJson 完整解析新增的診斷與 ESP32 連線欄位', () {
      final frame = TelemetryFrame.fromJson(<String, dynamic>{
        'type': 'telemetry',
        'mode': 'ai_denoise',
        'enrolled': true,
        'raw_rms': 0.42,
        'clean_rms': 0.18,
        'delta_snr_db': 11.4,
        'latency_ms': 34.5,
        'inference_ms': 4.8,
        'speaker_similarity': 0.86,
        'gate_active': true,
        'esp32_connected': true,
      });

      expect(frame.mode, equals(TseMode.aiDenoise));
      expect(frame.enrolled, isTrue);
      expect(frame.inferenceMs, closeTo(4.8, 1e-6));
      expect(frame.speakerSimilarity, closeTo(0.86, 1e-6));
      expect(frame.gateActive, isTrue);
      expect(frame.esp32Connected, isTrue);
    });
  });
}
