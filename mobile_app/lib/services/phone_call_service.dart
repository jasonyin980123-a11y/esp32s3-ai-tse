import 'dart:async';
import 'dart:convert';
import 'dart:math' as math;
import 'dart:typed_data';

import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import 'package:permission_handler/permission_handler.dart';
import 'package:record/record.dart';
import 'package:web_socket_channel/web_socket_channel.dart';

import '../core/constants.dart';
import '../core/wav_utils.dart';
import '../models/telemetry_data.dart';
import 'backend_service.dart';
import 'pcm_player_service.dart';

/// 嚴格將任意長度的 PCM 串流切片為固定 640 Bytes (20ms @ 16kHz 16-bit mono) 封包。
class PcmFramePacketizer {
  PcmFramePacketizer({this.frameBytes = defaultFrameBytes});

  static const int defaultFrameBytes = 640; // 320 samples * 2 bytes

  final int frameBytes;
  final BytesBuilder _pending = BytesBuilder(copy: false);

  int get bufferedBytes => _pending.length;

  /// 加入新收到的 PCM 位元組，回傳所有已湊滿 [frameBytes] 的獨立封包列表。
  List<Uint8List> push(Uint8List chunk) {
    if (chunk.isEmpty) return const <Uint8List>[];

    _pending.add(chunk);
    if (_pending.length < frameBytes) {
      return const <Uint8List>[];
    }

    final combined = _pending.takeBytes();
    final frames = <Uint8List>[];
    int offset = 0;

    while (combined.length - offset >= frameBytes) {
      frames.add(
        Uint8List.fromList(
          Uint8List.sublistView(combined, offset, offset + frameBytes),
        ),
      );
      offset += frameBytes;
    }

    if (offset < combined.length) {
      _pending.add(Uint8List.sublistView(combined, offset));
    }
    return frames;
  }

  /// 清空尚未湊滿一幀的殘留資料。
  void reset() {
    _pending.clear();
  }
}

/// 通話房間成員資訊
class CallPeerInfo {
  const CallPeerInfo({
    required this.peerId,
    required this.name,
    required this.mode,
  });

  final String peerId;
  final String name;
  final TseMode mode;

  factory CallPeerInfo.fromJson(Map<String, dynamic> json) {
    return CallPeerInfo(
      peerId: (json['peer_id'] as String?) ?? '',
      name: (json['name'] as String?) ?? '手機端',
      mode: json['mode'] == 'ai_denoise' ? TseMode.aiDenoise : TseMode.bypass,
    );
  }
}

/// 通話即時遙測指標
class CallTelemetry {
  const CallTelemetry({
    this.rawRms = 0.0,
    this.cleanRms = 0.0,
    this.deltaSnrDb = 0.0,
    this.inferenceMs = 0.0,
    this.latencyMs = 0.0,
    this.speakerSimilarity = 0.0,
    this.gateActive = false,
    this.rxPackets = 0,
    this.txPackets = 0,
  });

  final double rawRms;
  final double cleanRms;
  final double deltaSnrDb;
  final double inferenceMs;
  final double latencyMs;
  final double speakerSimilarity;
  final bool gateActive;
  final int rxPackets;
  final int txPackets;

  factory CallTelemetry.fromJson(Map<String, dynamic> json) {
    double toDouble(Object? v) => v is num ? v.toDouble() : 0.0;
    int toInt(Object? v) => v is num ? v.toInt() : 0;

    return CallTelemetry(
      rawRms: toDouble(json['raw_rms']).clamp(0.0, 1.0),
      cleanRms: toDouble(json['clean_rms']).clamp(0.0, 1.0),
      deltaSnrDb: toDouble(json['delta_snr_db']),
      inferenceMs: toDouble(json['inference_ms']),
      latencyMs: toDouble(json['latency_ms']),
      speakerSimilarity: toDouble(json['speaker_similarity']).clamp(0.0, 1.0),
      gateActive: json['gate_active'] == true,
      rxPackets: toInt(json['rx_packets']),
      txPackets: toInt(json['tx_packets']),
    );
  }
}

enum PhoneCallStatus {
  idle,
  connecting,
  inCall,
  error,
}

/// 方案 A「手機雙機即時通話」獨立控制器
/// 完全獨立於既有 `AppController` 與 ESP32-S3 狀態，絕不干擾主控台功能。
class PhoneCallController extends ChangeNotifier {
  PhoneCallController({
    required String initialServerHost,
    bool initialUseTls = false,
    this.isDashboardEnrolled = false,
    PcmPlayerService? pcmPlayer,
    this._recorder,
    http.Client? httpClient,
  })  : _serverHost = FastApiBackendService.normalizeServerHost(initialServerHost),
        _useTls = initialUseTls,
        _pcmPlayer = pcmPlayer ?? PcmPlayerService(),
        _httpClient = httpClient ?? http.Client(),
        _peerId = _generatePeerId();

  final PcmPlayerService _pcmPlayer;
  AudioRecorder? _recorder;
  AudioRecorder get _lazyRecorder => _recorder ??= AudioRecorder();
  final http.Client _httpClient;
  final PcmFramePacketizer _packetizer = PcmFramePacketizer();

  final bool isDashboardEnrolled;
  final String _peerId;

  String _serverHost;
  bool _useTls;
  String _roomId = 'room1';
  String _displayName = '手機A';
  TseMode _mode = TseMode.bypass;
  bool _muted = false;
  bool _speakerphone = true;
  bool _loopback = false;
  bool _listenOnly = false;
  bool _useGlobalVoiceprint = true;
  bool _echoCancelEnabled = true;

  PhoneCallStatus _status = PhoneCallStatus.idle;
  String _statusMessage = '輸入相同房號與筆電位址，即可進行手機即時通話降噪測試。';
  bool _isStatusError = false;

  // 房間與聲紋狀態
  List<CallPeerInfo> _peers = const <CallPeerInfo>[];
  bool _hasPeerVoiceprint = false;
  bool _hasEffectiveVoiceprint = false;
  bool _globalEnrolled = false;

  // 通話即時指標
  double _localMicLevel = 0.0;
  double _remoteAudioLevel = 0.0;
  int _sentPackets = 0;
  int _receivedPackets = 0;
  CallTelemetry _telemetry = const CallTelemetry();

  // 通話專屬聲紋錄製狀態（僅限非通話中）
  bool _isEnrollingRecord = false;
  bool _isEnrollingUpload = false;
  double _enrollSeconds = 0.0;
  BytesBuilder _enrollBuffer = BytesBuilder(copy: false);
  StreamSubscription<Uint8List>? _enrollSub;

  // 通話連線資源
  WebSocketChannel? _wsChannel;
  StreamSubscription<dynamic>? _wsSub;
  StreamSubscription<Uint8List>? _micSub;
  bool _disposed = false;

  // Getters
  String get peerId => _peerId;
  String get serverHost => _serverHost;
  bool get useTls => _useTls;
  String get roomId => _roomId;
  String get displayName => _displayName;
  TseMode get mode => _mode;
  bool get isMuted => _muted;
  bool get isSpeakerphone => _speakerphone;
  bool get isLoopback => _loopback;
  bool get isListenOnly => _listenOnly;
  bool get useGlobalVoiceprint => _useGlobalVoiceprint;
  bool get echoCancelEnabled => _echoCancelEnabled;
  PhoneCallStatus get status => _status;
  bool get isInCall => _status == PhoneCallStatus.inCall;
  bool get isConnecting => _status == PhoneCallStatus.connecting;
  bool get isPlayerSupported => _pcmPlayer.isSupported;
  String get statusMessage => _statusMessage;
  bool get isStatusError => _isStatusError;
  List<CallPeerInfo> get peers => _peers;
  List<CallPeerInfo> get remotePeers =>
      _peers.where((p) => p.peerId != _peerId).toList(growable: false);
  bool get hasPeerVoiceprint => _hasPeerVoiceprint;
  bool get hasEffectiveVoiceprint =>
      _hasEffectiveVoiceprint ||
      _hasPeerVoiceprint ||
      (_useGlobalVoiceprint && (_globalEnrolled || isDashboardEnrolled));
  double get localMicLevel => _localMicLevel;
  double get remoteAudioLevel => _remoteAudioLevel;
  int get sentPackets => _sentPackets;
  int get receivedPackets => _receivedPackets;
  CallTelemetry get telemetry => _telemetry;
  bool get isEnrollingRecord => _isEnrollingRecord;
  bool get isEnrollingUpload => _isEnrollingUpload;
  double get enrollSeconds => _enrollSeconds;

  static String _generatePeerId() {
    final rand = math.Random();
    final suffix = List<String>.generate(
      6,
      (_) => rand.nextInt(16).toRadixString(16),
    ).join();
    return 'phone-$suffix';
  }

  String _cleanRoomId(String raw) {
    final cleaned = raw.trim();
    return cleaned.isEmpty ? 'room1' : cleaned;
  }

  Uri _buildCallWsUri() {
    final normalized = FastApiBackendService.normalizeServerHost(_serverHost);
    final scheme = _useTls ? 'wss' : 'ws';
    final encodedRoom = Uri.encodeComponent(_cleanRoomId(_roomId));
    return Uri(
      scheme: scheme,
      host: _extractHost(normalized),
      port: _extractPort(normalized),
      path: '/ws/v1/call/$encodedRoom',
      queryParameters: <String, String>{
        'peer_id': _peerId,
        'name': _displayName.trim().isEmpty ? '手機端' : _displayName.trim(),
        'mode': _mode.wireValue,
        'loopback': _loopback.toString(),
        'use_global_voiceprint': _useGlobalVoiceprint.toString(),
      },
    );
  }

  Uri _buildPeerEnrollUri() {
    final normalized = FastApiBackendService.normalizeServerHost(_serverHost);
    final scheme = _useTls ? 'https' : 'http';
    final encodedRoom = Uri.encodeComponent(_cleanRoomId(_roomId));
    return Uri(
      scheme: scheme,
      host: _extractHost(normalized),
      port: _extractPort(normalized),
      path: '/api/v1/call/rooms/$encodedRoom/enroll',
      queryParameters: <String, String>{
        'peer_id': _peerId,
      },
    );
  }

  static String _extractHost(String normalizedHostPort) {
    final idx = normalizedHostPort.lastIndexOf(':');
    if (idx == -1) return normalizedHostPort;
    return normalizedHostPort.substring(0, idx);
  }

  static int _extractPort(String normalizedHostPort) {
    final idx = normalizedHostPort.lastIndexOf(':');
    if (idx == -1) return AppConstants.defaultServerPort;
    return int.tryParse(normalizedHostPort.substring(idx + 1)) ??
        AppConstants.defaultServerPort;
  }

  void updateConnectionConfig({
    required String serverHost,
    required bool useTls,
    required String roomId,
    required String displayName,
  }) {
    _serverHost = FastApiBackendService.normalizeServerHost(serverHost);
    _useTls = useTls;
    _roomId = _cleanRoomId(roomId);
    _displayName = displayName.trim().isEmpty ? '手機端' : displayName.trim();
    notifyListeners();
  }

  void setEchoCancel(bool enabled) {
    if (isInCall) return;
    _echoCancelEnabled = enabled;
    notifyListeners();
  }

  void setLoopback(bool enabled) {
    if (enabled && _listenOnly) return;
    _loopback = enabled;
    _sendJson(<String, dynamic>{
      'type': 'set_options',
      'loopback': enabled,
    });
    notifyListeners();
  }

  void setListenOnly(bool enabled) {
    if (isInCall || isConnecting) return;
    _listenOnly = enabled;
    if (enabled && _loopback) {
      _loopback = false;
    }
    notifyListeners();
  }

  void setUseGlobalVoiceprint(bool enabled) {
    _useGlobalVoiceprint = enabled;
    if (!enabled && !_hasPeerVoiceprint && _mode == TseMode.aiDenoise) {
      _mode = TseMode.bypass;
    }
    _sendJson(<String, dynamic>{
      'type': 'set_options',
      'use_global_voiceprint': enabled,
    });
    notifyListeners();
  }

  void setMuted(bool muted) {
    _muted = muted;
    if (muted) {
      _localMicLevel = 0.0;
    }
    notifyListeners();
  }

  Future<void> setSpeakerphone(bool enabled) async {
    _speakerphone = enabled;
    await _pcmPlayer.setSpeakerphone(enabled);
    notifyListeners();
  }

  void setMode(TseMode nextMode) {
    if (nextMode == TseMode.aiDenoise && !hasEffectiveVoiceprint) {
      _setStatusBanner(
        '尚未有可用聲紋！請先開啟「沿用主控台聲紋」或錄製此手機專屬聲紋。',
        isError: true,
      );
      notifyListeners();
      return;
    }
    _mode = nextMode;
    _sendJson(<String, dynamic>{
      'type': 'set_mode',
      'mode': nextMode.wireValue,
    });
    _setStatusBanner(
      nextMode == TseMode.aiDenoise
          ? '已切換為 AI 聲紋降噪通話'
          : '已切換為原音直通 (Bypass) 通話',
      isError: false,
    );
    notifyListeners();
  }

  Future<bool> _ensureMicPermission() async {
    if (!kIsWeb) {
      final res = await Permission.microphone.request();
      if (res.isGranted) return true;
      _setStatusBanner('需要麥克風權限才能使用手機通話模式。', isError: true);
      return false;
    }
    final hasPerm = await _lazyRecorder.hasPermission();
    if (!hasPerm) {
      _setStatusBanner(
        '瀏覽器未允許麥克風權限，請於網址列授權後重試。若使用 iPhone Safari (HTTP) 測試，請開啟「純收聽模式（免開麥克風）」即可收聽筆電端傳來的降噪語音。',
        isError: true,
      );
    }
    return hasPerm;
  }

  /// 加入通話房間並啟動 16kHz 雙向 640B PCM 串流
  Future<void> joinCall() async {
    if (isInCall || isConnecting) return;
    if (_isEnrollingRecord) {
      _setStatusBanner('請先完成或停止專屬聲紋錄製再加入通話。', isError: true);
      notifyListeners();
      return;
    }

    // 必須在任何 await 之前同步呼叫，以滿足 iOS Safari 點擊手勢內解鎖 AudioContext 的限制
    _pcmPlayer.unlockForUserGesture(sampleRate: AppConstants.sampleRate);

    _status = PhoneCallStatus.connecting;
    _setStatusBanner('正在連線至通話房間 $_roomId ($_serverHost)...', isError: false);
    notifyListeners();

    if (!_listenOnly) {
      final hasMic = await _ensureMicPermission();
      if (!hasMic) {
        await _pcmPlayer.stop();
        _status = PhoneCallStatus.error;
        notifyListeners();
        return;
      }
    }

    _packetizer.reset();
    _sentPackets = 0;
    _receivedPackets = 0;
    _localMicLevel = 0.0;
    _remoteAudioLevel = 0.0;
    _telemetry = const CallTelemetry();

    try {
      final wsUri = _buildCallWsUri();
      final channel = WebSocketChannel.connect(wsUri);
      await channel.ready.timeout(const Duration(seconds: 6));

      if (_disposed) {
        await channel.sink.close();
        return;
      }

      _wsChannel = channel;
      _wsSub = channel.stream.listen(
        _handleIncomingWsMessage,
        onError: (Object err) {
          _handleSocketDropped('通話連線中斷：$err');
        },
        onDone: () {
          if (isInCall || isConnecting) {
            _handleSocketDropped('已與伺服器通話房間斷開連線。');
          }
        },
        cancelOnError: true,
      );

      if (_pcmPlayer.isSupported) {
        await _pcmPlayer.start(
          sampleRate: AppConstants.sampleRate,
          speakerphone: _speakerphone,
        );
      }

      if (!_listenOnly) {
        final micConfig = RecordConfig(
          encoder: AudioEncoder.pcm16bits,
          sampleRate: AppConstants.sampleRate,
          numChannels: AppConstants.numChannels,
          autoGain: false,
          echoCancel: _echoCancelEnabled,
          noiseSuppress: false,
        );

        final micStream = await _lazyRecorder.startStream(micConfig);
        _micSub = micStream.listen(
          _onMicChunk,
          onError: (Object err) {
            _handleSocketDropped('麥克風串流中斷：$err');
          },
        );
      }

      _status = PhoneCallStatus.inCall;
      _setStatusBanner(
        _listenOnly
            ? '已以純收聽模式加入房間 $_roomId，正在接收對方語音'
            : (_loopback
                ? '已進入房間 $_roomId（單機耳機自測 Loopback 已開啟）'
                : '已加入房間 $_roomId，等待或開始與對方通話'),
        isError: false,
      );
      notifyListeners();
    } catch (e) {
      await _cleanupCallResources();
      _status = PhoneCallStatus.error;
      _setStatusBanner('無法加入通話房間（$_serverHost）：$e', isError: true);
      notifyListeners();
    }
  }

  void _onMicChunk(Uint8List chunk) {
    if (!isInCall || chunk.isEmpty) return;

    final frames = _packetizer.push(chunk);
    if (frames.isEmpty) return;

    if (_muted) {
      _localMicLevel = 0.0;
      return;
    }

    final channel = _wsChannel;
    if (channel == null) return;

    double lastLevel = _localMicLevel;
    for (final frame in frames) {
      lastLevel = _computeNormalizedRms(frame);
      try {
        channel.sink.add(frame);
        _sentPackets += 1;
      } catch (_) {
        _handleSocketDropped('傳送音訊封包失敗，已結束通話。');
        return;
      }
    }
    _localMicLevel = lastLevel;
    notifyListeners();
  }

  void _handleIncomingWsMessage(dynamic raw) {
    if (_disposed) return;

    if (raw is Uint8List) {
      _onIncomingAudioBytes(raw);
      return;
    }
    if (raw is List<int>) {
      _onIncomingAudioBytes(Uint8List.fromList(raw));
      return;
    }
    if (raw is String) {
      try {
        final decoded = jsonDecode(raw);
        if (decoded is! Map<String, dynamic>) return;
        final type = decoded['type'] as String?;
        if (type == 'room_state') {
          _applyRoomState(decoded);
        } else if (type == 'call_telemetry') {
          _telemetry = CallTelemetry.fromJson(decoded);
          notifyListeners();
        }
      } catch (_) {
        // 忽略無效 JSON 訊框
      }
    }
  }

  void _onIncomingAudioBytes(Uint8List bytes) {
    if (bytes.isEmpty) return;
    _pcmPlayer.feed(bytes);
    _remoteAudioLevel = _computeNormalizedRms(bytes);
    _receivedPackets += math.max(1, bytes.length ~/ PcmFramePacketizer.defaultFrameBytes);
    notifyListeners();
  }

  void _applyRoomState(Map<String, dynamic> json) {
    final rawPeers = json['peers'];
    if (rawPeers is List) {
      _peers = rawPeers
          .whereType<Map<String, dynamic>>()
          .map(CallPeerInfo.fromJson)
          .toList(growable: false);
    }
    _hasPeerVoiceprint = json['has_peer_voiceprint'] == true;
    _hasEffectiveVoiceprint = json['has_voiceprint'] == true;
    _globalEnrolled = json['global_enrolled'] == true;
    _loopback = json['loopback'] == true;
    _useGlobalVoiceprint = json['use_global_voiceprint'] != false;
    _mode = json['mode'] == 'ai_denoise' ? TseMode.aiDenoise : TseMode.bypass;
    notifyListeners();
  }

  void _handleSocketDropped(String message) {
    if (_disposed || _status == PhoneCallStatus.idle) return;
    unawaited(_cleanupCallResources());
    _status = PhoneCallStatus.error;
    _setStatusBanner(message, isError: true);
    notifyListeners();
  }

  Future<void> leaveCall() async {
    await _cleanupCallResources();
    _status = PhoneCallStatus.idle;
    _peers = const <CallPeerInfo>[];
    _localMicLevel = 0.0;
    _remoteAudioLevel = 0.0;
    _setStatusBanner('已掛斷通話。', isError: false);
    notifyListeners();
  }

  Future<void> _cleanupCallResources() async {
    await _micSub?.cancel();
    _micSub = null;
    try {
      await _recorder?.stop();
    } catch (_) {}
    _packetizer.reset();

    await _wsSub?.cancel();
    _wsSub = null;
    try {
      await _wsChannel?.sink.close();
    } catch (_) {}
    _wsChannel = null;

    await _pcmPlayer.stop();
  }

  void _sendJson(Map<String, dynamic> payload) {
    final channel = _wsChannel;
    if (channel == null || !isInCall) return;
    try {
      channel.sink.add(jsonEncode(payload));
    } catch (_) {}
  }

  // ==================== 選配：通話專屬聲紋錄製（非通話中） ====================

  Future<void> startPeerVoiceprintRecording() async {
    if (isInCall || isConnecting || _isEnrollingRecord || _isEnrollingUpload) {
      return;
    }
    final hasMic = await _ensureMicPermission();
    if (!hasMic) {
      notifyListeners();
      return;
    }

    _enrollBuffer = BytesBuilder(copy: false);
    _enrollSeconds = 0.0;
    try {
      const config = RecordConfig(
        encoder: AudioEncoder.pcm16bits,
        sampleRate: AppConstants.sampleRate,
        numChannels: AppConstants.numChannels,
        autoGain: false,
        echoCancel: false,
        noiseSuppress: false,
      );
      final stream = await _lazyRecorder.startStream(config);
      _isEnrollingRecord = true;
      _setStatusBanner('正在錄製此手機專屬聲紋（5～10 秒）...', isError: false);
      notifyListeners();

      _enrollSub = stream.listen(
        (chunk) {
          if (!_isEnrollingRecord || chunk.isEmpty) return;
          final maxBytes =
              AppConstants.bytesPerSecond * AppConstants.maxEnrollSeconds;
          final remain = maxBytes - _enrollBuffer.length;
          if (remain <= 0) {
            unawaited(stopAndUploadPeerVoiceprint());
            return;
          }
          int take = math.min(chunk.length, remain);
          if (take.isOdd) take -= 1;
          if (take > 0) {
            _enrollBuffer.add(
              take == chunk.length
                  ? chunk
                  : Uint8List.sublistView(chunk, 0, take),
            );
          }
          _enrollSeconds = _enrollBuffer.length / AppConstants.bytesPerSecond;
          notifyListeners();
          if (_enrollBuffer.length >= maxBytes) {
            unawaited(stopAndUploadPeerVoiceprint());
          }
        },
        onError: (Object err) {
          _isEnrollingRecord = false;
          _enrollSub?.cancel();
          _enrollSub = null;
          _setStatusBanner('專屬聲紋錄音失敗：$err', isError: true);
          notifyListeners();
        },
      );
    } catch (e) {
      _isEnrollingRecord = false;
      _setStatusBanner('無法啟動專屬聲紋錄音：$e', isError: true);
      notifyListeners();
    }
  }

  Future<void> stopAndUploadPeerVoiceprint() async {
    if (!_isEnrollingRecord) return;
    _isEnrollingRecord = false;

    await _enrollSub?.cancel();
    _enrollSub = null;
    try {
      await _recorder?.stop();
    } catch (_) {}

    final rawPcm = _enrollBuffer.takeBytes();
    final evenLen = rawPcm.length.isOdd ? rawPcm.length - 1 : rawPcm.length;
    final aligned = evenLen == rawPcm.length
        ? rawPcm
        : Uint8List.sublistView(rawPcm, 0, evenLen);
    final durSec = aligned.length / AppConstants.bytesPerSecond;
    _enrollSeconds = 0.0;

    if (durSec < AppConstants.minEnrollSeconds - 0.15) {
      _setStatusBanner(
        '錄音僅 ${durSec.toStringAsFixed(1)} 秒，未滿最低 ${AppConstants.minEnrollSeconds} 秒，請重錄。',
        isError: true,
      );
      notifyListeners();
      return;
    }

    final wavBytes = WavUtils.encodePcm16ToWav(aligned);
    await _uploadPeerWav(wavBytes);
  }

  Future<void> _uploadPeerWav(Uint8List wavBytes) async {
    _isEnrollingUpload = true;
    _setStatusBanner('正在上傳此手機專屬聲紋至房間 $_roomId...', isError: false);
    notifyListeners();

    try {
      final uri = _buildPeerEnrollUri();
      final req = http.MultipartRequest('POST', uri)
        ..files.add(
          http.MultipartFile.fromBytes(
            'file',
            wavBytes,
            filename: 'peer_voiceprint_16k_mono.wav',
          ),
        );
      final streamed =
          await _httpClient.send(req).timeout(const Duration(seconds: 12));
      final resp = await http.Response.fromStream(streamed);
      _isEnrollingUpload = false;

      if (resp.statusCode >= 200 && resp.statusCode < 300) {
        final decoded = jsonDecode(utf8.decode(resp.bodyBytes));
        _hasPeerVoiceprint = true;
        _hasEffectiveVoiceprint = true;
        final msg = (decoded is Map<String, dynamic> && decoded['message'] is String)
            ? decoded['message'] as String
            : '已成功註冊此手機專屬聲紋！';
        _setStatusBanner(msg, isError: false);
      } else {
        _setStatusBanner('專屬聲紋上傳失敗 (HTTP ${resp.statusCode})：${resp.body}', isError: true);
      }
    } catch (e) {
      _isEnrollingUpload = false;
      _setStatusBanner('無法連線至後端註冊專屬聲紋：$e', isError: true);
    }
    notifyListeners();
  }

  Future<void> clearPeerVoiceprint() async {
    if (_isEnrollingRecord || _isEnrollingUpload) return;
    try {
      final resp = await _httpClient
          .delete(_buildPeerEnrollUri())
          .timeout(const Duration(seconds: 8));
      if (resp.statusCode >= 200 && resp.statusCode < 300) {
        _hasPeerVoiceprint = false;
        if (!_useGlobalVoiceprint || (!_globalEnrolled && !isDashboardEnrolled)) {
          _hasEffectiveVoiceprint = false;
          _mode = TseMode.bypass;
        }
        _setStatusBanner('已清除此手機專屬聲紋。', isError: false);
      } else {
        _setStatusBanner('清除專屬聲紋失敗 (HTTP ${resp.statusCode})。', isError: true);
      }
    } catch (e) {
      _setStatusBanner('清除專屬聲紋失敗：$e', isError: true);
    }
    notifyListeners();
  }

  static double _computeNormalizedRms(Uint8List pcmBytes) {
    final samples = pcmBytes.length ~/ 2;
    if (samples == 0) return 0.0;
    final view = ByteData.sublistView(pcmBytes);
    double sumSq = 0.0;
    for (int i = 0; i < samples; i++) {
      final s = view.getInt16(i * 2, Endian.little) / 32768.0;
      sumSq += s * s;
    }
    final rms = math.sqrt(sumSq / samples);
    return (rms * 3.8).clamp(0.0, 1.0);
  }

  void _setStatusBanner(String msg, {required bool isError}) {
    _statusMessage = msg;
    _isStatusError = isError;
  }

  @override
  void dispose() {
    _disposed = true;
    _enrollSub?.cancel();
    _micSub?.cancel();
    _wsSub?.cancel();
    unawaited(_wsChannel?.sink.close());
    unawaited(_pcmPlayer.stop());
    _recorder?.dispose();
    _httpClient.close();
    super.dispose();
  }
}
