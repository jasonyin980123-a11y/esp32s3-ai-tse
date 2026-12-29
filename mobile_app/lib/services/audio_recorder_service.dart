import 'dart:async';
import 'dart:math' as math;
import 'dart:typed_data';

import 'package:flutter/foundation.dart';
import 'package:permission_handler/permission_handler.dart';
import 'package:record/record.dart';

import '../core/constants.dart';
import '../core/wav_utils.dart';

/// 麥克風權限檢查結果
class MicPermissionCheck {
  const MicPermissionCheck({
    required this.granted,
    this.permanentlyDenied = false,
    this.message,
  });

  final bool granted;
  final bool permanentlyDenied;
  final String? message;
}

/// 錄音進度即時快照（供 UI 更新倒數環與即時收音音量條）
class RecordingProgress {
  const RecordingProgress({
    required this.isRecording,
    required this.elapsedSeconds,
    required this.normalizedLevel,
  });

  const RecordingProgress.idle()
      : isRecording = false,
        elapsedSeconds = 0.0,
        normalizedLevel = 0.0;

  final bool isRecording;
  final double elapsedSeconds;

  /// 即時語音能量 (0.0 ~ 1.0)
  final double normalizedLevel;

  bool get reachedMinimum => elapsedSeconds >= AppConstants.minEnrollSeconds;
}

/// 單次聲紋錄製完成結果
class VoiceprintRecordingResult {
  const VoiceprintRecordingResult({
    required this.success,
    required this.durationSeconds,
    this.wavBytes,
    this.autoStoppedAtMax = false,
    required this.message,
  });

  final bool success;
  final double durationSeconds;
  final Uint8List? wavBytes;
  final bool autoStoppedAtMax;
  final String message;
}

/// 跨平台 16kHz / 16-bit Signed PCM / Mono WAV 聲紋錄製服務
/// 同時支援：Android 原生 APK、Windows Chrome 與 iPhone 17 (HTTPS PWA)
class AudioRecorderService {
  AudioRecorderService({this._recorder});

  AudioRecorder? _recorder;
  AudioRecorder get _lazyRecorder => _recorder ??= AudioRecorder();
  final StreamController<RecordingProgress> _progressController =
      StreamController<RecordingProgress>.broadcast();
  final StreamController<VoiceprintRecordingResult> _autoCompleteController =
      StreamController<VoiceprintRecordingResult>.broadcast();

  StreamSubscription<Uint8List>? _pcmSub;
  BytesBuilder _pcmBuffer = BytesBuilder(copy: false);
  bool _isRecording = false;
  bool _stopping = false;
  double _latestLevel = 0.0;

  /// 即時錄音秒數與音量串流
  Stream<RecordingProgress> get progressStream => _progressController.stream;

  /// 當錄滿 10 秒自動截停時，主動推送封裝完成的 WAV 結果
  Stream<VoiceprintRecordingResult> get onMaxDurationComplete =>
      _autoCompleteController.stream;

  bool get isRecording => _isRecording;

  /// 檢查並請求麥克風權限
  Future<MicPermissionCheck> ensureMicrophonePermission() async {
    try {
      if (!kIsWeb) {
        final status = await Permission.microphone.request();
        if (status.isGranted) {
          return const MicPermissionCheck(granted: true);
        }
        if (status.isPermanentlyDenied) {
          return const MicPermissionCheck(
            granted: false,
            permanentlyDenied: true,
            message: '麥克風權限已被系統永久關閉，請點擊「開啟系統設定」手動授權。',
          );
        }
        return const MicPermissionCheck(
          granted: false,
          message: '需要允許麥克風權限才能錄製 5～10 秒個人聲紋。',
        );
      }

      // Web / iPhone 17 Safari PWA 透過瀏覽器 MediaDevices 請求授權
      final hasPerm = await _lazyRecorder.hasPermission();
      if (hasPerm) {
        return const MicPermissionCheck(granted: true);
      }
      return const MicPermissionCheck(
        granted: false,
        message:
            '瀏覽器無法取得麥克風權限。請確認網址列已允許麥克風（若使用 iPhone Safari 連線區域網，需使用 HTTPS 安全連線或本機預覽）。',
      );
    } catch (e) {
      return MicPermissionCheck(
        granted: false,
        message: '麥克風初始化失敗（$e）。若使用 iPhone 區域網網頁，請確認已啟用 HTTPS 或先使用模擬聲紋測試。',
      );
    }
  }

  /// 跳轉至系統應用程式權限設定頁（供 Android / iOS 權限永久拒絕時使用）
  Future<bool> openSystemPermissionSettings() async {
    if (kIsWeb) return false;
    return openAppSettings();
  }

  /// 開始錄製 16000 Hz / Mono / 16-bit Signed PCM 串流
  Future<MicPermissionCheck> startEnrollmentRecording() async {
    if (_isRecording) {
      return const MicPermissionCheck(granted: true);
    }

    final perm = await ensureMicrophonePermission();
    if (!perm.granted) {
      return perm;
    }

    try {
      _pcmBuffer = BytesBuilder(copy: false);
      _latestLevel = 0.0;
      _stopping = false;

      // 關閉瀏覽器/OS 內建降噪與回音消除，保留完整原始聲學共振峰供後端 ECAPA-TDNN 抽取聲紋
      const config = RecordConfig(
        encoder: AudioEncoder.pcm16bits,
        sampleRate: AppConstants.sampleRate,
        numChannels: AppConstants.numChannels,
        autoGain: false,
        echoCancel: false,
        noiseSuppress: false,
      );

      final stream = await _lazyRecorder.startStream(config);
      _isRecording = true;
      _emitProgress(0.0, 0.0);

      _pcmSub = stream.listen(
        _onPcmChunk,
        onError: (Object err) {
          _abortRecordingOnError('錄音串流中斷：$err');
        },
      );

      return const MicPermissionCheck(granted: true);
    } catch (e) {
      _isRecording = false;
      return MicPermissionCheck(
        granted: false,
        message: '無法啟動 16kHz 麥克風收音：$e',
      );
    }
  }

  void _onPcmChunk(Uint8List chunk) {
    if (!_isRecording || _stopping || chunk.isEmpty) return;

    final maxBytes = AppConstants.bytesPerSecond * AppConstants.maxEnrollSeconds;
    final remaining = maxBytes - _pcmBuffer.length;

    if (remaining <= 0) {
      _triggerAutoStop();
      return;
    }

    // 確保 16-bit (2 Bytes) 對齊寫入
    int bytesToTake = math.min(chunk.length, remaining);
    if (bytesToTake.isOdd) {
      bytesToTake -= 1;
    }

    if (bytesToTake > 0) {
      final slice = bytesToTake == chunk.length
          ? chunk
          : Uint8List.sublistView(chunk, 0, bytesToTake);
      _pcmBuffer.add(slice);
      _latestLevel = computeNormalizedRms(slice);
    }

    final elapsed = _pcmBuffer.length / AppConstants.bytesPerSecond;
    _emitProgress(elapsed, _latestLevel);

    // 錄滿 10.0 秒自動停止並封裝 WAV
    if (_pcmBuffer.length >= maxBytes) {
      _triggerAutoStop();
    }
  }

  Future<void> _triggerAutoStop() async {
    if (_stopping) return;
    final result = await stopEnrollmentRecording(autoStopped: true);
    if (!_autoCompleteController.isClosed) {
      _autoCompleteController.add(result);
    }
  }

  void _abortRecordingOnError(String errorMsg) {
    _isRecording = false;
    _stopping = false;
    _pcmSub?.cancel();
    _pcmSub = null;
    _emitProgress(0.0, 0.0);
    if (!_autoCompleteController.isClosed) {
      _autoCompleteController.add(
        VoiceprintRecordingResult(
          success: false,
          durationSeconds: 0.0,
          message: errorMsg,
        ),
      );
    }
  }

  /// 手動或自動停止錄音，驗證 5~10 秒門檻並封裝為標準 44-byte RIFF WAV
  Future<VoiceprintRecordingResult> stopEnrollmentRecording({
    bool autoStopped = false,
  }) async {
    if (!_isRecording || _stopping) {
      return const VoiceprintRecordingResult(
        success: false,
        durationSeconds: 0.0,
        message: '目前未在錄音狀態',
      );
    }

    _stopping = true;
    _isRecording = false;

    await _pcmSub?.cancel();
    _pcmSub = null;

    try {
      await _recorder?.stop();
    } catch (_) {
      // 忽略底層重複關閉例外
    }

    final rawPcm = _pcmBuffer.takeBytes();
    final evenLength = rawPcm.length.isOdd ? rawPcm.length - 1 : rawPcm.length;
    final alignedPcm = evenLength == rawPcm.length
        ? rawPcm
        : Uint8List.sublistView(rawPcm, 0, evenLength);

    final durationSec = alignedPcm.length / AppConstants.bytesPerSecond;
    _emitProgress(0.0, 0.0);
    _stopping = false;

    if (durationSec < AppConstants.minEnrollSeconds - 0.15) {
      return VoiceprintRecordingResult(
        success: false,
        durationSeconds: durationSec,
        message:
            '錄音時間僅 ${durationSec.toStringAsFixed(1)} 秒，未滿最低 ${AppConstants.minEnrollSeconds} 秒門檻，請重新錄製！',
      );
    }

    final wavBytes = WavUtils.encodePcm16ToWav(alignedPcm);
    return VoiceprintRecordingResult(
      success: true,
      durationSeconds: durationSec,
      wavBytes: wavBytes,
      autoStoppedAtMax: autoStopped,
      message: autoStopped
          ? '已錄滿 ${AppConstants.maxEnrollSeconds} 秒自動完成！產生 ${(wavBytes.length / 1024).toStringAsFixed(1)} KB 合規 WAV'
          : '錄音完成（${durationSec.toStringAsFixed(1)} 秒，${(wavBytes.length / 1024).toStringAsFixed(1)} KB 16kHz Mono WAV）',
    );
  }

  /// 產生一段 6 秒合成測試語音 WAV（供無實體麥克風或 iPhone 非 HTTPS 區域網環境快速驗證上傳流程）
  static Uint8List generateSyntheticVoiceprintWav({double seconds = 6.0}) {
    final totalSamples = (AppConstants.sampleRate * seconds).round();
    final pcm = Uint8List(totalSamples * 2);
    final view = ByteData.sublistView(pcm);

    for (int i = 0; i < totalSamples; i++) {
      final t = i / AppConstants.sampleRate;
      // 合成近似人聲基頻 (145Hz + 諧波) 與語句包絡線
      final envelope = (math.sin(t * 2.2) > -0.2) ? 0.45 : 0.02;
      final sampleFloat = envelope *
          (0.6 * math.sin(2 * math.pi * 145 * t) +
              0.3 * math.sin(2 * math.pi * 290 * t) +
              0.1 * math.sin(2 * math.pi * 435 * t));
      final int16Sample = (sampleFloat * 32767.0).round().clamp(-32768, 32767);
      view.setInt16(i * 2, int16Sample, Endian.little);
    }

    return WavUtils.encodePcm16ToWav(pcm);
  }

  /// 由 Little-Endian 16-bit Signed PCM 計算視覺化音量 (0.0 ~ 1.0)
  static double computeNormalizedRms(Uint8List pcmBytes) {
    final sampleCount = pcmBytes.length ~/ 2;
    if (sampleCount == 0) return 0.0;

    final view = ByteData.sublistView(pcmBytes);
    double sumSquares = 0.0;
    for (int i = 0; i < sampleCount; i++) {
      final sample = view.getInt16(i * 2, Endian.little) / 32768.0;
      sumSquares += sample * sample;
    }
    final rms = math.sqrt(sumSquares / sampleCount);
    // 放大一般說話能量以便視覺化清楚呈現，並夾限於 0.0 ~ 1.0
    return (rms * 3.8).clamp(0.0, 1.0);
  }

  void _emitProgress(double seconds, double level) {
    if (!_progressController.isClosed) {
      _progressController.add(
        RecordingProgress(
          isRecording: _isRecording,
          elapsedSeconds: seconds,
          normalizedLevel: level,
        ),
      );
    }
  }

  void dispose() {
    _pcmSub?.cancel();
    _recorder?.dispose();
    _progressController.close();
    _autoCompleteController.close();
  }
}
