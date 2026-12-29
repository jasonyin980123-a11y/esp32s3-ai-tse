import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

import 'web_pcm_player_stub.dart'
    if (dart.library.js_interop) 'web_pcm_player_web.dart';

/// 跨平台低延遲 16kHz / 16-bit Signed PCM / Mono 播放服務
/// - Android 實機：透過原生 `MethodChannel('com.esp32s3.aitse/pcm_player')` 驅動 `AudioTrack`。
/// - Web（Chrome / iPhone Safari）：透過條件匯入的 `WebPcmPlayer`（Web Audio API）排程播放。
/// - 其他環境或單元測試：安全降級為 no-op，避免拋出未捕捉例外。
class PcmPlayerService {
  PcmPlayerService({
    MethodChannel? channel,
    this._forceSupportedForTest,
  }) : _channel = channel ?? const MethodChannel(channelName);

  static const String channelName = 'com.esp32s3.aitse/pcm_player';

  final MethodChannel _channel;
  final bool? _forceSupportedForTest;
  final WebPcmPlayer _webPlayer = WebPcmPlayer();
  bool _isStarted = false;

  bool get isSupported =>
      _forceSupportedForTest ??
      (kIsWeb
          ? _webPlayer.isSupported
          : defaultTargetPlatform == TargetPlatform.android);

  bool get isStarted => _isStarted;

  /// 必須在點擊事件手勢內同步呼叫，以便在 iOS Safari 解鎖 `AudioContext` 播音權限。
  void unlockForUserGesture({int sampleRate = 16000}) {
    if (!kIsWeb || !_webPlayer.isSupported) return;
    final ok = _webPlayer.start(sampleRate: sampleRate);
    if (ok) {
      _isStarted = true;
    }
  }

  Future<bool> start({
    int sampleRate = 16000,
    bool speakerphone = true,
  }) async {
    if (!isSupported) return false;
    if (kIsWeb) {
      final ok = _webPlayer.start(sampleRate: sampleRate);
      _isStarted = ok;
      return ok;
    }
    try {
      await _channel.invokeMethod<bool>('start', <String, Object>{
        'sampleRate': sampleRate,
        'speakerphone': speakerphone,
      });
      _isStarted = true;
      return true;
    } on MissingPluginException {
      _isStarted = false;
      return false;
    } on PlatformException {
      _isStarted = false;
      return false;
    }
  }

  Future<void> feed(Uint8List pcmBytes) async {
    if (!isSupported || !_isStarted || pcmBytes.isEmpty) return;
    if (kIsWeb) {
      _webPlayer.feed(pcmBytes);
      return;
    }
    try {
      await _channel.invokeMethod<bool>('feed', <String, Object>{
        'bytes': pcmBytes,
      });
    } on MissingPluginException {
      _isStarted = false;
    } on PlatformException {
      // 忽略單幀播放異常以免中斷通話串流
    }
  }

  Future<void> setSpeakerphone(bool enabled) async {
    if (!isSupported || kIsWeb) return;
    try {
      await _channel.invokeMethod<bool>('setSpeakerphone', <String, Object>{
        'enabled': enabled,
      });
    } on MissingPluginException {
      // 非 Android 或測試環境忽略
    } on PlatformException {
      // 忽略裝置音訊路由切換例外
    }
  }

  Future<void> stop() async {
    if (!isSupported || !_isStarted) {
      _isStarted = false;
      return;
    }
    _isStarted = false;
    if (kIsWeb) {
      _webPlayer.stop();
      return;
    }
    try {
      await _channel.invokeMethod<bool>('stop');
    } on MissingPluginException {
      // 忽略
    } on PlatformException {
      // 忽略
    }
  }
}
