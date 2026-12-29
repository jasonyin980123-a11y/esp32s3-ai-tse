import 'dart:typed_data';

import 'package:esp32s3_ai_tse_app/core/constants.dart';
import 'package:esp32s3_ai_tse_app/core/wav_utils.dart';
import 'package:esp32s3_ai_tse_app/models/telemetry_data.dart';
import 'package:esp32s3_ai_tse_app/services/mock_backend_service.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  group('Step 3 — WAV 規格檢驗與 Mock 模擬引擎測試', () {
    test('WavUtils 正確封裝與解析 16kHz / 16-bit / Mono WAV (6 秒)', () {
      final sixSecPcm = Uint8List(AppConstants.bytesPerSecond * 6);
      final wav = WavUtils.encodePcm16ToWav(sixSecPcm);

      expect(wav.length, equals(44 + sixSecPcm.length));
      final info = WavUtils.inspectWavHeader(wav);
      expect(info.matchesTseContract, isTrue);
      expect(info.sampleRate, equals(16000));
      expect(info.numChannels, equals(1));
      expect(info.bitsPerSample, equals(16));
      expect(info.durationSeconds, closeTo(6.0, 0.01));
    });

    test('MockBackendService 拒絕未滿 5 秒錄音，接受 6 秒合規聲紋並提升 AI 降噪 ΔSNR', () async {
      final mock = MockBackendService();
      await mock.connect();

      // 1. 測試 3 秒過短音訊應被防呆攔截
      final shortWav =
          WavUtils.encodePcm16ToWav(Uint8List(AppConstants.bytesPerSecond * 3));
      final shortRes = await mock.uploadVoiceprintWav(shortWav);
      expect(shortRes.success, isFalse);
      expect(mock.isEnrolled, isFalse);

      // 2. 測試 6 秒合規音訊應成功註冊 192 維向量
      final validWav =
          WavUtils.encodePcm16ToWav(Uint8List(AppConstants.bytesPerSecond * 6));
      final okRes = await mock.uploadVoiceprintWav(validWav);
      expect(okRes.success, isTrue);
      expect(okRes.embeddingDim, equals(192));
      expect(mock.isEnrolled, isTrue);

      // 3. 驗證切換 ai_denoise 後產生高 ΔSNR 與完整診斷欄位遙測幀
      final nextFrameFuture = mock.telemetryStream.first;
      await mock.setMode(TseMode.aiDenoise);
      final frame = await nextFrameFuture;
      expect(frame.mode, equals(TseMode.aiDenoise));
      expect(frame.enrolled, isTrue);
      expect(frame.deltaSnrDb, greaterThan(8.0));
      expect(frame.esp32Connected, isTrue);
      expect(frame.speakerSimilarity, greaterThan(0.5));
      expect(frame.inferenceMs, greaterThanOrEqualTo(0.0));

      // 4. 驗證清除聲紋後回復 bypass 與未註冊狀態
      final cleared = await mock.clearVoiceprint();
      expect(cleared, isTrue);
      expect(mock.isEnrolled, isFalse);
      expect(mock.currentMode, equals(TseMode.bypass));

      mock.dispose();
    });
  });
}
