import 'dart:typed_data';

import 'package:esp32s3_ai_tse_app/core/wav_utils.dart';
import 'package:esp32s3_ai_tse_app/services/audio_recorder_service.dart';
import 'package:esp32s3_ai_tse_app/services/mock_backend_service.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  group('Step 4 — 16kHz 聲紋錄製工具與音量計算測試', () {
    test('靜音與人聲振幅之 RMS 正規化計算正確', () {
      final silence = Uint8List(640); // 20ms @ 16kHz 靜音
      expect(AudioRecorderService.computeNormalizedRms(silence), equals(0.0));

      final loudPcm = Uint8List(640);
      final view = ByteData.sublistView(loudPcm);
      for (int i = 0; i < 320; i++) {
        view.setInt16(i * 2, 12000, Endian.little);
      }
      final level = AudioRecorderService.computeNormalizedRms(loudPcm);
      expect(level, greaterThan(0.5));
      expect(level, lessThanOrEqualTo(1.0));
    });

    test('合成 6 秒測試聲紋 WAV 符合 16kHz/16-bit/Mono 契約並可通過上傳註冊', () async {
      final wav =
          AudioRecorderService.generateSyntheticVoiceprintWav(seconds: 6.0);
      final header = WavUtils.inspectWavHeader(wav);
      expect(header.matchesTseContract, isTrue);
      expect(header.durationSeconds, closeTo(6.0, 0.01));

      final mock = MockBackendService();
      final res = await mock.uploadVoiceprintWav(wav);
      expect(res.success, isTrue);
      expect(res.embeddingDim, equals(192));
      mock.dispose();
    });
  });
}
