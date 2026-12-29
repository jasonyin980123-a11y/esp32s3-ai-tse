import 'dart:convert';
import 'dart:typed_data';

import 'constants.dart';

/// WAV 檔頭解析資訊
class WavHeaderInfo {
  const WavHeaderInfo({
    required this.isValid,
    required this.audioFormat,
    required this.numChannels,
    required this.sampleRate,
    required this.bitsPerSample,
    required this.dataBytes,
    this.errorReason,
  });

  final bool isValid;
  final int audioFormat;
  final int numChannels;
  final int sampleRate;
  final int bitsPerSample;
  final int dataBytes;
  final String? errorReason;

  double get durationSeconds {
    final byteRate = sampleRate * numChannels * (bitsPerSample ~/ 8);
    if (byteRate <= 0) return 0.0;
    return dataBytes / byteRate;
  }

  bool get matchesTseContract =>
      isValid &&
      audioFormat == 1 &&
      numChannels == AppConstants.numChannels &&
      sampleRate == AppConstants.sampleRate &&
      bitsPerSample == AppConstants.bitsPerSample;
}

/// 純 Dart 標準 RIFF/WAVE (16kHz / 16-bit Signed PCM / Mono) 封裝與檢驗工具
/// 確保在 Android 原生、Chrome 與 iPhone 17 PWA 皆能產出 100% 合規之 WAV 檔案
class WavUtils {
  WavUtils._();

  /// 將 Little-Endian 16-bit Signed PCM 原始位元組加上 44-byte 標準 RIFF WAV 檔頭
  static Uint8List encodePcm16ToWav(
    Uint8List pcmBytes, {
    int sampleRate = AppConstants.sampleRate,
    int numChannels = AppConstants.numChannels,
  }) {
    const bitsPerSample = AppConstants.bitsPerSample;
    final byteRate = sampleRate * numChannels * (bitsPerSample ~/ 8);
    final blockAlign = numChannels * (bitsPerSample ~/ 8);
    final dataLength = pcmBytes.length;
    final totalFileSizeMinus8 = 36 + dataLength;

    final buffer = Uint8List(44 + dataLength);
    final view = ByteData.sublistView(buffer);

    // "RIFF"
    buffer.setRange(0, 4, ascii.encode('RIFF'));
    view.setUint32(4, totalFileSizeMinus8, Endian.little);
    // "WAVE"
    buffer.setRange(8, 12, ascii.encode('WAVE'));
    // "fmt " subchunk
    buffer.setRange(12, 16, ascii.encode('fmt '));
    view.setUint32(16, 16, Endian.little); // PCM fmt chunk length = 16
    view.setUint16(20, 1, Endian.little); // AudioFormat = 1 (Linear PCM)
    view.setUint16(22, numChannels, Endian.little);
    view.setUint32(24, sampleRate, Endian.little);
    view.setUint32(28, byteRate, Endian.little);
    view.setUint16(32, blockAlign, Endian.little);
    view.setUint16(34, bitsPerSample, Endian.little);
    // "data" subchunk
    buffer.setRange(36, 40, ascii.encode('data'));
    view.setUint32(40, dataLength, Endian.little);

    buffer.setRange(44, 44 + dataLength, pcmBytes);
    return buffer;
  }

  /// 解析並驗證任意 WAV 二進位內容（支援跳過 JUNK / LIST 等附加標頭區塊）
  static WavHeaderInfo inspectWavHeader(Uint8List bytes) {
    if (bytes.length < 44) {
      return const WavHeaderInfo(
        isValid: false,
        audioFormat: 0,
        numChannels: 0,
        sampleRate: 0,
        bitsPerSample: 0,
        dataBytes: 0,
        errorReason: '檔案長度小於 44 Bytes，非有效 WAV 檔',
      );
    }

    final riff = ascii.decode(bytes.sublist(0, 4), allowInvalid: true);
    final wave = ascii.decode(bytes.sublist(8, 12), allowInvalid: true);
    if (riff != 'RIFF' || wave != 'WAVE') {
      return const WavHeaderInfo(
        isValid: false,
        audioFormat: 0,
        numChannels: 0,
        sampleRate: 0,
        bitsPerSample: 0,
        dataBytes: 0,
        errorReason: '缺少 RIFF/WAVE 標頭簽章',
      );
    }

    final view = ByteData.sublistView(bytes);
    int offset = 12;
    int? audioFormat;
    int? numChannels;
    int? sampleRate;
    int? bitsPerSample;
    int? dataBytes;

    while (offset + 8 <= bytes.length) {
      final chunkId =
          ascii.decode(bytes.sublist(offset, offset + 4), allowInvalid: true);
      final chunkSize = view.getUint32(offset + 4, Endian.little);
      final chunkDataStart = offset + 8;

      if (chunkId == 'fmt ' && chunkDataStart + 16 <= bytes.length) {
        audioFormat = view.getUint16(chunkDataStart, Endian.little);
        numChannels = view.getUint16(chunkDataStart + 2, Endian.little);
        sampleRate = view.getUint32(chunkDataStart + 4, Endian.little);
        bitsPerSample = view.getUint16(chunkDataStart + 14, Endian.little);
      } else if (chunkId == 'data') {
        final remaining = bytes.length - chunkDataStart;
        dataBytes = chunkSize <= remaining ? chunkSize : remaining;
        break;
      }

      // RIFF 規範：奇數長度區塊會補 1 byte 對齊偶數位址
      final paddedSize = chunkSize.isOdd ? chunkSize + 1 : chunkSize;
      offset = chunkDataStart + paddedSize;
    }

    if (audioFormat == null ||
        numChannels == null ||
        sampleRate == null ||
        bitsPerSample == null ||
        dataBytes == null) {
      return const WavHeaderInfo(
        isValid: false,
        audioFormat: 0,
        numChannels: 0,
        sampleRate: 0,
        bitsPerSample: 0,
        dataBytes: 0,
        errorReason: 'WAV 結構不完整（缺少 fmt 或 data 區塊）',
      );
    }

    return WavHeaderInfo(
      isValid: true,
      audioFormat: audioFormat,
      numChannels: numChannels,
      sampleRate: sampleRate,
      bitsPerSample: bitsPerSample,
      dataBytes: dataBytes,
    );
  }
}
