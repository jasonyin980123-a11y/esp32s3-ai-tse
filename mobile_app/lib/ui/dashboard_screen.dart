import 'package:material_ui/material_ui.dart';

import '../services/app_controller.dart';
import 'phone_call_screen.dart';
import 'widgets/connection_bar.dart';
import 'widgets/dual_waveform_card.dart';
import 'widgets/enrollment_card.dart';
import 'widgets/mode_toggle_card.dart';

/// 『聲』臨其『靜』—— 主控台畫面
/// 混入 `WidgetsBindingObserver` 監聽手機前景／背景切換 (`AppLifecycleState.resumed`) 自動重連 WebSocket
class DashboardScreen extends StatefulWidget {
  const DashboardScreen({
    super.key,
    required this.controller,
  });

  final AppController controller;

  @override
  State<DashboardScreen> createState() => _DashboardScreenState();
}

class _DashboardScreenState extends State<DashboardScreen>
    with WidgetsBindingObserver {
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    widget.controller.handleAppLifecycleState(state);
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: const Color(0xFF0B101E),
      body: SafeArea(
        child: ListenableBuilder(
          listenable: widget.controller,
          builder: (context, _) {
            final ctrl = widget.controller;

            return Center(
              child: ConstrainedBox(
                constraints: const BoxConstraints(maxWidth: 640),
                child: SingleChildScrollView(
                  padding: const EdgeInsets.fromLTRB(16, 14, 16, 28),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: <Widget>[
                      // 標題列
                      Row(
                        children: <Widget>[
                          const Icon(
                            Icons.spatial_audio_off_rounded,
                            color: Color(0xFF38BDF8),
                            size: 28,
                          ),
                          const SizedBox(width: 10),
                          const Expanded(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: <Widget>[
                                Text(
                                  '『聲』臨其『靜』',
                                  style: TextStyle(
                                    color: Colors.white,
                                    fontSize: 21,
                                    fontWeight: FontWeight.w800,
                                    letterSpacing: 0.5,
                                  ),
                                ),
                                Text(
                                  'ESP32-S3 × AI 目標說話者聲紋即時降噪系統',
                                  style: TextStyle(
                                    color: Color(0xFF94A3B8),
                                    fontSize: 12,
                                  ),
                                ),
                              ],
                            ),
                          ),
                          const SizedBox(width: 8),
                          OutlinedButton.icon(
                            onPressed: () {
                              Navigator.of(context).push(
                                MaterialPageRoute<void>(
                                  builder: (_) => PhoneCallScreen(
                                    initialServerHost: ctrl.serverHost,
                                    initialUseTls: ctrl.useTls,
                                    isDashboardMockMode: ctrl.useMockMode,
                                    isDashboardEnrolled: ctrl.isEnrolled,
                                  ),
                                ),
                              );
                            },
                            style: OutlinedButton.styleFrom(
                              foregroundColor: const Color(0xFF7DD3FC),
                              side: BorderSide(
                                color: const Color(0xFF38BDF8)
                                    .withValues(alpha: 0.55),
                              ),
                              padding: const EdgeInsets.symmetric(
                                horizontal: 10,
                                vertical: 8,
                              ),
                              visualDensity: VisualDensity.compact,
                            ),
                            icon: const Icon(Icons.call_rounded, size: 16),
                            label: const Text(
                              '手機通話',
                              style: TextStyle(
                                fontSize: 12,
                                fontWeight: FontWeight.w700,
                              ),
                            ),
                          ),
                        ],
                      ),
                      const SizedBox(height: 14),

                      // 連線與 Mock 模擬切換列
                      ConnectionBar(
                        status: ctrl.connectionStatus,
                        useMockMode: ctrl.useMockMode,
                        esp32Connected: ctrl.latestTelemetry.esp32Connected,
                        serverHost: ctrl.serverHost,
                        useTls: ctrl.useTls,
                        onToggleMock: ctrl.setMockMode,
                        onSaveEndpoint: (host, tls) =>
                            ctrl.saveServerEndpoint(host, useTls: tls),
                        onReconnect: ctrl.reconnectNow,
                      ),
                      const SizedBox(height: 10),

                      // 狀態提示橫幅
                      AnimatedContainer(
                        duration: const Duration(milliseconds: 220),
                        padding: const EdgeInsets.symmetric(
                          horizontal: 12,
                          vertical: 10,
                        ),
                        decoration: BoxDecoration(
                          color: ctrl.isBannerError
                              ? const Color(0xFF7F1D1D).withValues(alpha: 0.45)
                              : const Color(0xFF0C4A6E).withValues(alpha: 0.35),
                          borderRadius: BorderRadius.circular(12),
                          border: Border.all(
                            color: ctrl.isBannerError
                                ? const Color(0xFFEF4444).withValues(alpha: 0.6)
                                : const Color(0xFF38BDF8)
                                    .withValues(alpha: 0.35),
                          ),
                        ),
                        child: Row(
                          children: <Widget>[
                            Icon(
                              ctrl.isBannerError
                                  ? Icons.warning_amber_rounded
                                  : Icons.info_outline_rounded,
                              size: 18,
                              color: ctrl.isBannerError
                                  ? const Color(0xFFFCA5A5)
                                  : const Color(0xFF7DD3FC),
                            ),
                            const SizedBox(width: 8),
                            Expanded(
                              child: Text(
                                ctrl.bannerMessage,
                                style: TextStyle(
                                  color: ctrl.isBannerError
                                      ? const Color(0xFFFECACA)
                                      : const Color(0xFFE0F2FE),
                                  fontSize: 12.5,
                                  height: 1.35,
                                ),
                              ),
                            ),
                          ],
                        ),
                      ),
                      const SizedBox(height: 14),

                      // 60fps 雙軌波形與 ΔSNR 儀表板
                      DualWaveformCard(
                        telemetry: ctrl.latestTelemetry,
                        isConnected: ctrl.connectionStatus.isActive,
                      ),
                      const SizedBox(height: 14),

                      // 步驟 1：5~10 秒聲紋錄製與上傳
                      EnrollmentCard(
                        isEnrolled: ctrl.isEnrolled,
                        isRecording: ctrl.isRecording,
                        isUploading: ctrl.isUploading,
                        permanentlyDeniedMic: ctrl.permanentlyDeniedMic,
                        progress: ctrl.recordingProgress,
                        onStartRecord: ctrl.startVoiceprintRecording,
                        onStopRecord: ctrl.stopVoiceprintRecording,
                        onUseSyntheticSample: ctrl.enrollWithSyntheticSample,
                        onOpenSettings: ctrl.openMicSettings,
                        onClearVoiceprint: ctrl.clearVoiceprint,
                      ),
                      const SizedBox(height: 14),

                      // 步驟 2：Bypass / AI 聲紋降噪 切換
                      ModeToggleCard(
                        currentMode: ctrl.selectedMode,
                        isEnrolled: ctrl.isEnrolled,
                        onSelectMode: ctrl.switchMode,
                      ),
                    ],
                  ),
                ),
              ),
            );
          },
        ),
      ),
    );
  }
}
