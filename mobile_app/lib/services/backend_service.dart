import 'dart:async';
import 'dart:convert';
import 'dart:math' as math;
import 'dart:typed_data';

import 'package:http/http.dart' as http;
import 'package:web_socket_channel/web_socket_channel.dart';

import '../core/constants.dart';
import '../models/telemetry_data.dart';
import 'backend_interface.dart';

/// 真實區域網 FastAPI 後端通訊服務
/// - HTTP POST `/api/v1/enroll`：上傳 5~10 秒 16kHz 單聲道 WAV 聲紋
/// - JSON WebSocket `/ws/v1/app`：雙向模式切換 (`bypass` / `ai_denoise`) 與接收 10~15 Hz 波形能量及 ΔSNR
/// - 內建斷線指數退避重試 (Exponential Backoff) 與 `AppLifecycleState.resumed` 前景自動重連
class FastApiBackendService implements TseBackendClient {
  FastApiBackendService({
    required String serverHost,
    this._useTls = false,
    http.Client? httpClient,
  })  : _serverHost = serverHost.trim(),
        _httpClient = httpClient ?? http.Client();

  String _serverHost;
  bool _useTls;
  final http.Client _httpClient;

  final StreamController<TelemetryFrame> _telemetryController =
      StreamController<TelemetryFrame>.broadcast();
  final StreamController<ConnectionStateStatus> _connectionController =
      StreamController<ConnectionStateStatus>.broadcast();

  WebSocketChannel? _wsChannel;
  StreamSubscription<dynamic>? _wsSub;
  Timer? _reconnectTimer;

  ConnectionStateStatus _status = ConnectionStateStatus.disconnected;
  TseMode _desiredMode = TseMode.bypass;
  bool _shouldStayConnected = false;
  bool _isConnecting = false;
  bool _disposed = false;
  int _retryAttempt = 0;

  @override
  Stream<TelemetryFrame> get telemetryStream => _telemetryController.stream;

  @override
  Stream<ConnectionStateStatus> get connectionStream =>
      _connectionController.stream;

  @override
  ConnectionStateStatus get currentStatus => _status;

  String get serverHost => _serverHost;
  bool get useTls => _useTls;

  /// 正規化使用者輸入的伺服器位址：
  /// 1. 自動將中文全形標點（`：`、`．`、`。`）轉為英文半形並去除多餘空白
  /// 2. 去除 `http://`、`https://`、`ws://`、`wss://` 前綴與尾部路徑
  /// 3. 若未填寫 Port，自動補上預設 `:8000`
  static String normalizeServerHost(String rawHost) {
    String cleaned = rawHost
        .trim()
        .replaceAll('\uFF1A', ':') // 全形冒號 ： -> :
        .replaceAll('\uFF0E', '.') // 全形句點 ． -> .
        .replaceAll('\u3002', '.') // 中文句號 。 -> .
        .replaceAll(RegExp(r'\s+'), '');

    cleaned = cleaned.replaceFirst(
      RegExp(r'^(https?|wss?)://', caseSensitive: false),
      '',
    );

    final slashIdx = cleaned.indexOf('/');
    if (slashIdx != -1) {
      cleaned = cleaned.substring(0, slashIdx);
    }
    if (cleaned.isEmpty) {
      return AppConstants.defaultServerHost;
    }

    if (!cleaned.contains(':')) {
      cleaned = '$cleaned:${AppConstants.defaultServerPort}';
    }
    return cleaned;
  }

  /// 解析使用者輸入之位址，自動組裝正確的 HTTP(S) 與 WS(S) URI
  static ({Uri enrollUri, Uri wsUri}) buildEndpoints(
    String rawHost, {
    bool useTls = false,
  }) {
    final trimmed = rawHost.trim().toLowerCase();
    bool tls = useTls;

    if (trimmed.startsWith('https://') || trimmed.startsWith('wss://')) {
      tls = true;
    } else if (trimmed.startsWith('http://') || trimmed.startsWith('ws://')) {
      tls = false;
    }

    final cleaned = normalizeServerHost(rawHost);
    final httpScheme = tls ? 'https' : 'http';
    final wsScheme = tls ? 'wss' : 'ws';

    return (
      enrollUri:
          Uri.parse('$httpScheme://$cleaned${AppConstants.enrollEndpointPath}'),
      wsUri: Uri.parse('$wsScheme://$cleaned${AppConstants.wsEndpointPath}'),
    );
  }

  /// 更新伺服器位址並重新連線
  Future<void> updateEndpoint(String newHost, {required bool useTls}) async {
    _serverHost = newHost.trim();
    _useTls = useTls;
    if (_shouldStayConnected) {
      await disconnect();
      await connect();
    }
  }

  void _setStatus(ConnectionStateStatus next) {
    if (_disposed) return;
    _status = next;
    if (!_connectionController.isClosed) {
      _connectionController.add(next);
    }
  }

  @override
  Future<void> connect() async {
    if (_disposed) return;
    _shouldStayConnected = true;
    _retryAttempt = 0;
    _reconnectTimer?.cancel();
    await _openWebSocket(isRetry: false);
  }

  Future<void> _openWebSocket({required bool isRetry}) async {
    if (_disposed || !_shouldStayConnected || _isConnecting) return;

    _isConnecting = true;
    _setStatus(
      isRetry
          ? ConnectionStateStatus.reconnecting
          : ConnectionStateStatus.connecting,
    );

    await _closeSocketOnly();

    try {
      final endpoints = buildEndpoints(_serverHost, useTls: _useTls);
      final channel = WebSocketChannel.connect(endpoints.wsUri);
      await channel.ready.timeout(const Duration(seconds: 5));

      if (_disposed || !_shouldStayConnected) {
        await channel.sink.close();
        _isConnecting = false;
        return;
      }

      _wsChannel = channel;
      _retryAttempt = 0;
      _isConnecting = false;
      _setStatus(ConnectionStateStatus.connected);

      // 連線建立後主動同步目前期望模式 (`bypass` / `ai_denoise`)
      _sendJson(<String, dynamic>{
        'type': 'set_mode',
        'mode': _desiredMode.wireValue,
      });

      _wsSub = channel.stream.listen(
        _handleIncomingMessage,
        onError: (_) => _scheduleReconnect(),
        onDone: _scheduleReconnect,
        cancelOnError: true,
      );
    } catch (_) {
      _isConnecting = false;
      _scheduleReconnect();
    }
  }

  void _handleIncomingMessage(dynamic rawMessage) {
    if (_disposed || _telemetryController.isClosed) return;

    try {
      final String text = rawMessage is String
          ? rawMessage
          : utf8.decode(rawMessage as List<int>);
      final dynamic decoded = jsonDecode(text);
      if (decoded is Map<String, dynamic>) {
        final frame = TelemetryFrame.fromJson(decoded);
        _desiredMode = frame.mode;
        _telemetryController.add(frame);
      }
    } catch (_) {
      // 忽略格式不符之非遙測雜訊封包
    }
  }

  void _scheduleReconnect() {
    if (_disposed || !_shouldStayConnected) {
      _setStatus(ConnectionStateStatus.disconnected);
      return;
    }

    _closeSocketOnly();
    _setStatus(ConnectionStateStatus.reconnecting);

    _reconnectTimer?.cancel();
    // 指數退避：1s -> 2s -> 4s -> 最高 8s，避免無效風暴耗電
    final delaySec = math.min(8, 1 << math.min(_retryAttempt, 3));
    _retryAttempt++;

    _reconnectTimer = Timer(Duration(seconds: delaySec), () {
      _openWebSocket(isRetry: true);
    });
  }

  Future<void> _closeSocketOnly() async {
    await _wsSub?.cancel();
    _wsSub = null;
    try {
      await _wsChannel?.sink.close();
    } catch (_) {}
    _wsChannel = null;
  }

  @override
  Future<void> disconnect() async {
    _shouldStayConnected = false;
    _isConnecting = false;
    _reconnectTimer?.cancel();
    _reconnectTimer = null;
    await _closeSocketOnly();
    _setStatus(ConnectionStateStatus.disconnected);
  }

  /// 手機鎖屏解鎖或從背景切回前景 (`AppLifecycleState.resumed`) 時立即檢查並秒速重連
  @override
  Future<void> onAppResumed() async {
    if (_disposed || !_shouldStayConnected) return;
    if (_status != ConnectionStateStatus.connected && !_isConnecting) {
      _retryAttempt = 0;
      _reconnectTimer?.cancel();
      await _openWebSocket(isRetry: true);
    } else if (_status == ConnectionStateStatus.connected) {
      // 主動發送一次狀態同步心跳，確認背景期間 Socket 未假死
      _sendJson(<String, dynamic>{
        'type': 'ping',
        'mode': _desiredMode.wireValue,
      });
    }
  }

  @override
  Future<void> setMode(TseMode mode) async {
    _desiredMode = mode;
    _sendJson(<String, dynamic>{
      'type': 'set_mode',
      'mode': mode.wireValue,
    });
  }

  void _sendJson(Map<String, dynamic> payload) {
    final channel = _wsChannel;
    if (channel == null || _status != ConnectionStateStatus.connected) return;
    try {
      channel.sink.add(jsonEncode(payload));
    } catch (_) {
      _scheduleReconnect();
    }
  }

  @override
  Future<EnrollmentResult> uploadVoiceprintWav(
    Uint8List wavBytes, {
    String filename = 'voiceprint.wav',
  }) async {
    try {
      final endpoints = buildEndpoints(_serverHost, useTls: _useTls);
      final request = http.MultipartRequest('POST', endpoints.enrollUri)
        ..files.add(
          http.MultipartFile.fromBytes(
            'file',
            wavBytes,
            filename: filename,
          ),
        );

      final streamedResp =
          await _httpClient.send(request).timeout(const Duration(seconds: 12));
      final resp = await http.Response.fromStream(streamedResp);

      if (resp.statusCode >= 200 && resp.statusCode < 300) {
        final dynamic body = jsonDecode(utf8.decode(resp.bodyBytes));
        if (body is Map<String, dynamic>) {
          return EnrollmentResult.fromJson(body);
        }
        return EnrollmentResult(
          success: true,
          durationSec: wavBytes.length / AppConstants.bytesPerSecond,
          embeddingDim: 192,
          message: '聲紋上傳成功，後端已完成 ECAPA-TDNN 向量快取！',
          timestamp: DateTime.now(),
        );
      }

      return EnrollmentResult(
        success: false,
        durationSec: 0.0,
        embeddingDim: 0,
        message: '伺服器回應錯誤 (HTTP ${resp.statusCode})：${resp.body}',
        timestamp: DateTime.now(),
      );
    } on TimeoutException {
      return EnrollmentResult(
        success: false,
        durationSec: 0.0,
        embeddingDim: 0,
        message: '上傳逾時：請確認筆電 FastAPI 已啟動，且手機與筆電連上同一個 Wi-Fi（$_serverHost）',
        timestamp: DateTime.now(),
      );
    } catch (e) {
      return EnrollmentResult(
        success: false,
        durationSec: 0.0,
        embeddingDim: 0,
        message: '無法連線至伺服器 ($_serverHost)：$e',
        timestamp: DateTime.now(),
      );
    }
  }

  @override
  Future<bool> clearVoiceprint() async {
    try {
      final endpoints = buildEndpoints(_serverHost, useTls: _useTls);
      final resp = await _httpClient
          .delete(endpoints.enrollUri)
          .timeout(const Duration(seconds: 8));
      if (resp.statusCode >= 200 && resp.statusCode < 300) {
        _desiredMode = TseMode.bypass;
        return true;
      }
      return false;
    } catch (_) {
      return false;
    }
  }

  @override
  void dispose() {
    _disposed = true;
    _shouldStayConnected = false;
    _reconnectTimer?.cancel();
    _closeSocketOnly();
    _httpClient.close();
    _telemetryController.close();
    _connectionController.close();
  }
}
