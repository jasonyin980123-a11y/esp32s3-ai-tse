import 'dart:js_interop';
import 'dart:js_interop_unsafe';
import 'dart:typed_data';

/// Web 端（Chrome / iPhone Safari）即時 16kHz / 16-bit Signed PCM / Mono 播放器。
/// 透過原生 Web Audio API (`AudioContext`) 以 50ms 抖動緩衝排程播放，零新增第三方套件。
class WebPcmPlayer {
  JSObject? _ctx;
  bool _started = false;
  int _sampleRate = 16000;
  double _nextPlayTime = 0.0;

  static const double _targetLeadSec = 0.05; // 50ms 預緩衝吸收網路抖動
  static const double _maxDriftSec = 0.25; // 超過 250ms 自動重對齊避免延遲累積

  JSFunction? _resolveAudioContextCtor() {
    final std = globalContext['AudioContext'];
    if (std != null && !std.isUndefinedOrNull) {
      return std as JSFunction;
    }
    final webkit = globalContext['webkitAudioContext'];
    if (webkit != null && !webkit.isUndefinedOrNull) {
      return webkit as JSFunction;
    }
    return null;
  }

  bool get isSupported => _resolveAudioContextCtor() != null;

  /// 必須支援在瀏覽器點擊手勢內「同步呼叫」，以解鎖 iOS Safari 的 AudioContext。
  bool start({int sampleRate = 16000}) {
    final ctor = _resolveAudioContextCtor();
    if (ctor == null) return false;

    try {
      // 若已在點擊手勢內建立並解鎖相同取樣率的 AudioContext，直接維持避免重新建立導致再次被 Safari 鎖定
      if (_started && _ctx != null && _sampleRate == sampleRate) {
        _resumeIfSuspended(_ctx!);
        return true;
      }

      stop();

      // 使用裝置預設硬體取樣率建立 AudioContext，避免部分 iOS Safari 強制 16kHz 失敗
      final ctx = ctor.callAsConstructor<JSObject>();
      _ctx = ctx;
      _sampleRate = sampleRate;
      _nextPlayTime = 0.0;
      _started = true;

      _resumeIfSuspended(ctx);

      // 播放 1 個靜音樣本立即解鎖 iPhone Safari 硬體音訊輸出管線
      final silentBuf = ctx.callMethod<JSObject>(
        'createBuffer'.toJS,
        1.toJS,
        1.toJS,
        sampleRate.toJS,
      );
      final unlockSrc = ctx.callMethod<JSObject>('createBufferSource'.toJS);
      unlockSrc['buffer'] = silentBuf;
      final dest = ctx['destination']! as JSObject;
      unlockSrc.callMethod<JSAny?>('connect'.toJS, dest);
      unlockSrc.callMethod<JSAny?>('start'.toJS, 0.toJS);

      return true;
    } catch (_) {
      stop();
      return false;
    }
  }

  void feed(Uint8List pcmBytes) {
    final ctx = _ctx;
    if (!_started || ctx == null || pcmBytes.length < 2) return;

    try {
      _resumeIfSuspended(ctx);

      final sampleCount = pcmBytes.length ~/ 2;
      final view = ByteData.sublistView(pcmBytes);
      final samples = Float32List(sampleCount);
      for (int i = 0; i < sampleCount; i++) {
        samples[i] = view.getInt16(i * 2, Endian.little) / 32768.0;
      }

      final audioBuffer = ctx.callMethod<JSObject>(
        'createBuffer'.toJS,
        1.toJS,
        sampleCount.toJS,
        _sampleRate.toJS,
      );
      final channelData = audioBuffer.callMethod<JSObject>(
        'getChannelData'.toJS,
        0.toJS,
      );
      channelData.callMethod<JSAny?>('set'.toJS, samples.toJS);

      final source = ctx.callMethod<JSObject>('createBufferSource'.toJS);
      source['buffer'] = audioBuffer;
      final dest = ctx['destination']! as JSObject;
      source.callMethod<JSAny?>('connect'.toJS, dest);

      final nowJs = ctx['currentTime'];
      final now = nowJs.isA<JSNumber>() ? (nowJs as JSNumber).toDartDouble : 0.0;
      if (_nextPlayTime < now + 0.005 || _nextPlayTime > now + _maxDriftSec) {
        _nextPlayTime = now + _targetLeadSec;
      }

      source.callMethod<JSAny?>('start'.toJS, _nextPlayTime.toJS);
      _nextPlayTime += sampleCount / _sampleRate;
    } catch (_) {
      // 忽略單幀播放異常以免中斷通話串流
    }
  }

  void _resumeIfSuspended(JSObject ctx) {
    try {
      final stateJs = ctx['state'];
      final state = stateJs.isA<JSString>() ? (stateJs as JSString).toDart : '';
      if (state == 'suspended') {
        ctx.callMethod<JSAny?>('resume'.toJS);
      }
    } catch (_) {
      // 忽略
    }
  }

  void stop() {
    final ctx = _ctx;
    _ctx = null;
    _started = false;
    _nextPlayTime = 0.0;
    if (ctx != null) {
      try {
        ctx.callMethod<JSAny?>('close'.toJS);
      } catch (_) {
        // 忽略
      }
    }
  }
}
