import 'dart:async';
import 'dart:typed_data';

import 'package:flutter/widgets.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../core/constants.dart';
import '../models/telemetry_data.dart';
import 'audio_recorder_service.dart';
import 'backend_interface.dart';
import 'backend_service.dart';
import 'mock_backend_service.dart';

/// 全域應用狀態控制器
/// 負責管理：
/// 1. 「離線 Mock 模擬引擎」與「真實 FastAPI 區域網連線」無縫熱切換
/// 2. 16kHz 單聲道 WAV 錄音進度、5~10 秒防呆與自動上傳註冊
/// 3. 監聽手機 `AppLifecycleState.resumed` 前景自動重連 WebSocket
class AppController extends ChangeNotifier {
  AppController({
    AudioRecorderService? recorderService,
  }) : _recorderService = recorderService ?? AudioRecorderService() {
    _recProgressSub = _recorderService.progressStream.listen((progress) {
      _recordingProgress = progress;
      notifyListeners();
    });

    _recAutoStopSub =
        _recorderService.onMaxDurationComplete.listen((autoResult) {
      _handleRecordingCompleted(autoResult);
    });
  }

  final AudioRecorderService _recorderService;
  late final MockBackendService _mockBackend = MockBackendService();
  FastApiBackendService? _realBackend;
  TseBackendClient? _activeClient;

  StreamSubscription<TelemetryFrame>? _telemetrySub;
  StreamSubscription<ConnectionStateStatus>? _connSub;
  StreamSubscription<RecordingProgress>? _recProgressSub;
  StreamSubscription<VoiceprintRecordingResult>? _recAutoStopSub;

  // 設定狀態
  String _serverHost = AppConstants.defaultServerHost;
  bool _useMockMode = true; // 預設開啟離線模擬，未架設後端即可完整操作體驗
  bool _useTls = false;

  // 即時運行狀態
  ConnectionStateStatus _connectionStatus = ConnectionStateStatus.disconnected;
  TelemetryFrame _latestTelemetry = TelemetryFrame.initial();
  TseMode _selectedMode = TseMode.bypass;
  bool _isEnrolled = false;
  EnrollmentResult? _lastEnrollment;

  // 錄音與提示訊息狀態
  RecordingProgress _recordingProgress = const RecordingProgress.idle();
  bool _isUploading = false;
  bool _permanentlyDeniedMic = false;
  String _bannerMessage = '目前為「離線模擬模式」，可直接錄製 5～10 秒聲紋體驗 AI 降噪效果！';
  bool _isBannerError = false;

  // Getters
  String get serverHost => _serverHost;
  bool get useMockMode => _useMockMode;
  bool get useTls => _useTls;
  ConnectionStateStatus get connectionStatus => _connectionStatus;
  TelemetryFrame get latestTelemetry => _latestTelemetry;
  TseMode get selectedMode => _selectedMode;
  bool get isEnrolled => _isEnrolled;
  EnrollmentResult? get lastEnrollment => _lastEnrollment;
  RecordingProgress get recordingProgress => _recordingProgress;
  bool get isRecording => _recorderService.isRecording;
  bool get isUploading => _isUploading;
  bool get permanentlyDeniedMic => _permanentlyDeniedMic;
  String get bannerMessage => _bannerMessage;
  bool get isBannerError => _isBannerError;

  /// 初始化偏好設定並啟動連線
  Future<void> initialize() async {
    final prefs = await SharedPreferences.getInstance();
    final storedHost =
        prefs.getString(AppConstants.prefKeyServerHost) ?? _serverHost;
    _serverHost = FastApiBackendService.normalizeServerHost(storedHost);
    _useMockMode = prefs.getBool(AppConstants.prefKeyMockMode) ?? true;
    _useTls = prefs.getBool(AppConstants.prefKeyUseTls) ?? false;

    await _activateCurrentBackend();
  }

  Future<void> _activateCurrentBackend() async {
    await _telemetrySub?.cancel();
    await _connSub?.cancel();
    await _activeClient?.disconnect();

    if (_useMockMode) {
      _activeClient = _mockBackend;
      _setBanner(
        '已啟用離線模擬引擎（12.5 Hz 即時推送）。完成聲紋註冊後即可切換 AI 降噪！',
        isError: false,
      );
    } else {
      _realBackend ??= FastApiBackendService(
        serverHost: _serverHost,
        useTls: _useTls,
      );
      await _realBackend!.updateEndpoint(_serverHost, useTls: _useTls);
      _activeClient = _realBackend;
      _setBanner(
        '正在連線至區域網 FastAPI 伺服器 ($_serverHost)...',
        isError: false,
      );
    }

    _connSub = _activeClient!.connectionStream.listen((status) {
      _connectionStatus = status;
      notifyListeners();
    });

    _telemetrySub = _activeClient!.telemetryStream.listen((frame) {
      _latestTelemetry = frame;
      _selectedMode = frame.mode;
      _isEnrolled = frame.enrolled;
      notifyListeners();
    });

    await _activeClient!.connect();
    await _activeClient!.setMode(_selectedMode);
  }

  /// 切換「離線 Mock 模擬模式」與「真實 FastAPI 區域網連線」
  Future<void> setMockMode(bool enableMock) async {
    if (_useMockMode == enableMock) return;
    _useMockMode = enableMock;
    _selectedMode = TseMode.bypass;
    _latestTelemetry = TelemetryFrame.initial();
    _isEnrolled = false;

    final prefs = await SharedPreferences.getInstance();
    await prefs.setBool(AppConstants.prefKeyMockMode, enableMock);

    await _activateCurrentBackend();
    notifyListeners();
  }

  /// 更新區域網伺服器 IP:Port 與加密選項
  Future<void> saveServerEndpoint(String newHost, {required bool useTls}) async {
    final cleaned = FastApiBackendService.normalizeServerHost(newHost);
    _serverHost = cleaned;
    _useTls = useTls;

    final prefs = await SharedPreferences.getInstance();
    await prefs.setString(AppConstants.prefKeyServerHost, _serverHost);
    await prefs.setBool(AppConstants.prefKeyUseTls, _useTls);

    if (!_useMockMode) {
      await _activateCurrentBackend();
    } else {
      _setBanner(
        '已儲存伺服器位址 $_serverHost（關閉上方 Mock 開關即可連線真實後端）',
        isError: false,
      );
    }
    notifyListeners();
  }

  /// 手動觸發重新連線
  Future<void> reconnectNow() async {
    await _activeClient?.disconnect();
    await _activeClient?.connect();
  }

  /// 處理手機前景／背景狀態切換 (`AppLifecycleState`)
  Future<void> handleAppLifecycleState(AppLifecycleState state) async {
    if (state == AppLifecycleState.resumed) {
      await _activeClient?.onAppResumed();
    }
  }

  /// 切換 `bypass` / `ai_denoise` 模式
  Future<bool> switchMode(TseMode targetMode) async {
    if (targetMode == TseMode.aiDenoise && !_isEnrolled) {
      _setBanner(
        '尚未註冊目標聲紋！請先錄製 5～10 秒個人語音（或點擊測試聲紋）完成註冊。',
        isError: true,
      );
      return false;
    }

    _selectedMode = targetMode;
    await _activeClient?.setMode(targetMode);
    _setBanner(
      targetMode == TseMode.aiDenoise
          ? '已切換至「AI 聲紋降噪」模式：僅保留目標說話者語音並抑制環境干擾'
          : '已切換至「原音直通 (Bypass)」模式：雙向原始音訊低延遲直通',
      isError: false,
    );
    notifyListeners();
    return true;
  }

  /// 啟動 16kHz 單聲道聲紋錄音
  Future<void> startVoiceprintRecording() async {
    if (_isUploading || isRecording) return;
    _permanentlyDeniedMic = false;

    final perm = await _recorderService.startEnrollmentRecording();
    if (!perm.granted) {
      _permanentlyDeniedMic = perm.permanentlyDenied;
      _setBanner(perm.message ?? '無法取得麥克風權限', isError: true);
      notifyListeners();
      return;
    }

    _setBanner(
      '正在錄製 16kHz 單聲道聲紋... 請自然朗讀畫面提示句（滿 5 秒可停止，10 秒自動完成）',
      isError: false,
    );
    notifyListeners();
  }

  /// 停止錄音並自動驗證與上傳 WAV
  Future<void> stopVoiceprintRecording() async {
    if (!isRecording) return;
    final recResult = await _recorderService.stopEnrollmentRecording();
    await _handleRecordingCompleted(recResult);
  }

  Future<void> _handleRecordingCompleted(
    VoiceprintRecordingResult recResult,
  ) async {
    if (!recResult.success || recResult.wavBytes == null) {
      _setBanner(recResult.message, isError: true);
      notifyListeners();
      return;
    }

    await _uploadWavBytes(recResult.wavBytes!);
  }

  /// 使用內建 6 秒合成合規語音測試上傳註冊（方便無麥克風電腦或非 HTTPS 網頁預覽快速驗證）
  Future<void> enrollWithSyntheticSample() async {
    if (_isUploading || isRecording) return;
    final sampleWav =
        AudioRecorderService.generateSyntheticVoiceprintWav(seconds: 6.0);
    await _uploadWavBytes(sampleWav, filename: 'synthetic_6s_16k_mono.wav');
  }

  Future<void> _uploadWavBytes(
    Uint8List wavBytes, {
    String filename = 'voiceprint_16k_mono.wav',
  }) async {
    final client = _activeClient;
    if (client == null) return;

    _isUploading = true;
    _setBanner(
      '正在上傳 ${(wavBytes.length / 1024).toStringAsFixed(1)} KB WAV 聲紋並抽取特徵向量...',
      isError: false,
    );
    notifyListeners();

    final result =
        await client.uploadVoiceprintWav(wavBytes, filename: filename);
    _isUploading = false;
    _lastEnrollment = result;

    if (result.success) {
      _isEnrolled = true;
      _setBanner(result.message, isError: false);
    } else {
      _setBanner(result.message, isError: true);
    }
    notifyListeners();
  }

  /// 清除快取之目標聲紋向量並切回原音直通模式
  Future<void> clearVoiceprint() async {
    if (_isUploading || isRecording) return;
    final ok = await (_activeClient?.clearVoiceprint() ?? Future.value(false));
    if (ok) {
      _isEnrolled = false;
      _selectedMode = TseMode.bypass;
      _lastEnrollment = null;
      _setBanner('已清除快取聲紋向量並切回原音直通 (Bypass) 模式', isError: false);
    } else {
      _setBanner('清除聲紋失敗，請檢查與後端伺服器的連線狀態', isError: true);
    }
    notifyListeners();
  }

  /// 開啟手機系統權限設定頁
  Future<void> openMicSettings() async {
    await _recorderService.openSystemPermissionSettings();
  }

  void _setBanner(String msg, {required bool isError}) {
    _bannerMessage = msg;
    _isBannerError = isError;
  }

  @override
  void dispose() {
    _telemetrySub?.cancel();
    _connSub?.cancel();
    _recProgressSub?.cancel();
    _recAutoStopSub?.cancel();
    _recorderService.dispose();
    _mockBackend.dispose();
    _realBackend?.dispose();
    super.dispose();
  }
}
