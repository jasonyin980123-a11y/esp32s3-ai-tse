import 'dart:typed_data';

/// 非 Web 平台之 Web Audio PCM 播放器佔位實作。
class WebPcmPlayer {
  bool get isSupported => false;

  bool start({int sampleRate = 16000}) => false;

  void feed(Uint8List pcmBytes) {}

  void stop() {}
}
