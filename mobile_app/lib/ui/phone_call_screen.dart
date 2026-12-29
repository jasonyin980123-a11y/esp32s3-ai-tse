import 'package:flutter/foundation.dart';
import 'package:material_ui/material_ui.dart';

import '../models/telemetry_data.dart';
import '../services/phone_call_service.dart';

/// 方案 A：手機雙機即時通話模式畫面（獨立新增功能，不影響既有主控台與 ESP32-S3）
class PhoneCallScreen extends StatefulWidget {
  const PhoneCallScreen({
    super.key,
    required this.initialServerHost,
    this.initialUseTls = false,
    this.isDashboardMockMode = false,
    this.isDashboardEnrolled = false,
  });

  final String initialServerHost;
  final bool initialUseTls;
  final bool isDashboardMockMode;
  final bool isDashboardEnrolled;

  @override
  State<PhoneCallScreen> createState() => _PhoneCallScreenState();
}

class _PhoneCallScreenState extends State<PhoneCallScreen> {
  late final PhoneCallController _controller;
  late final TextEditingController _hostCtrl;
  late final TextEditingController _roomCtrl;
  late final TextEditingController _nameCtrl;
  bool _useTls = false;

  @override
  void initState() {
    super.initState();
    _useTls = widget.initialUseTls;
    _controller = PhoneCallController(
      initialServerHost: widget.initialServerHost,
      initialUseTls: widget.initialUseTls,
      isDashboardEnrolled: widget.isDashboardEnrolled,
    );
    _hostCtrl = TextEditingController(text: _controller.serverHost);
    _roomCtrl = TextEditingController(text: _controller.roomId);
    _nameCtrl = TextEditingController(text: _controller.displayName);
  }

  @override
  void dispose() {
    _hostCtrl.dispose();
    _roomCtrl.dispose();
    _nameCtrl.dispose();
    _controller.dispose();
    super.dispose();
  }

  void _syncFormToController() {
    _controller.updateConnectionConfig(
      serverHost: _hostCtrl.text,
      useTls: _useTls,
      roomId: _roomCtrl.text,
      displayName: _nameCtrl.text,
    );
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: const Color(0xFF0B101E),
      appBar: AppBar(
        backgroundColor: const Color(0xFF0F172A),
        foregroundColor: Colors.white,
        elevation: 0,
        title: const Text(
          '手機通話模式（方案 A）',
          style: TextStyle(fontSize: 17, fontWeight: FontWeight.w700),
        ),
        actions: <Widget>[
          ListenableBuilder(
            listenable: _controller,
            builder: (context, _) {
              final badge = _statusBadge(_controller.status);
              return Padding(
                padding: const EdgeInsets.only(right: 12),
                child: Center(
                  child: Container(
                    padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                    decoration: BoxDecoration(
                      color: badge.color.withValues(alpha: 0.18),
                      borderRadius: BorderRadius.circular(999),
                      border: Border.all(color: badge.color.withValues(alpha: 0.55)),
                    ),
                    child: Text(
                      badge.label,
                      style: TextStyle(
                        color: badge.color,
                        fontSize: 11.5,
                        fontWeight: FontWeight.w700,
                      ),
                    ),
                  ),
                ),
              );
            },
          ),
        ],
      ),
      body: SafeArea(
        child: ListenableBuilder(
          listenable: _controller,
          builder: (context, _) {
            final ctrl = _controller;
            final editable = !ctrl.isInCall && !ctrl.isConnecting;

            return Center(
              child: ConstrainedBox(
                constraints: const BoxConstraints(maxWidth: 640),
                child: SingleChildScrollView(
                  padding: const EdgeInsets.fromLTRB(16, 14, 16, 28),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: <Widget>[
                      // 平台與 Mock 模式提示
                      if (!ctrl.isPlayerSupported)
                        _buildAlertCard(
                          icon: Icons.info_outline_rounded,
                          color: const Color(0xFFF59E0B),
                          text: '此裝置不支援即時 PCM 播放，請使用 Android 手機或 Chrome / Safari 網頁測試通話。',
                        ),
                      if (!ctrl.isPlayerSupported) const SizedBox(height: 10),
                      if (kIsWeb && ctrl.isPlayerSupported)
                        _buildAlertCard(
                          icon: Icons.headphones_rounded,
                          color: const Color(0xFF22C55E),
                          text: '網頁端已啟用 Web Audio 播音，建議配戴耳機以避免回音或嘯叫。',
                        ),
                      if (kIsWeb && ctrl.isPlayerSupported)
                        const SizedBox(height: 10),
                      if (widget.isDashboardMockMode)
                        _buildAlertCard(
                          icon: Icons.wifi_tethering_rounded,
                          color: const Color(0xFF38BDF8),
                          text: '手機通話模式不會走離線 Mock，會直接連線至下方填寫的筆電 FastAPI 位址。',
                        ),
                      if (widget.isDashboardMockMode) const SizedBox(height: 10),

                      // 狀態提示橫幅
                      _buildAlertCard(
                        icon: ctrl.isStatusError
                            ? Icons.warning_amber_rounded
                            : Icons.podcasts_rounded,
                        color: ctrl.isStatusError
                            ? const Color(0xFFEF4444)
                            : const Color(0xFF38BDF8),
                        text: ctrl.statusMessage,
                      ),
                      const SizedBox(height: 14),

                      // 連線與房間設定卡片
                      _buildCard(
                        title: '通話房間設定',
                        icon: Icons.meeting_room_rounded,
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.stretch,
                          children: <Widget>[
                            _buildTextField(
                              controller: _hostCtrl,
                              label: '筆電 FastAPI 位址 (IP:Port)',
                              hint: '例如 192.168.1.100:8000',
                              enabled: editable,
                              icon: Icons.dns_rounded,
                            ),
                            const SizedBox(height: 10),
                            Row(
                              children: <Widget>[
                                Expanded(
                                  child: _buildTextField(
                                    controller: _roomCtrl,
                                    label: '房間代碼',
                                    hint: 'room1',
                                    enabled: editable,
                                    icon: Icons.tag_rounded,
                                  ),
                                ),
                                const SizedBox(width: 10),
                                Expanded(
                                  child: _buildTextField(
                                    controller: _nameCtrl,
                                    label: '裝置名稱',
                                    hint: '手機A',
                                    enabled: editable,
                                    icon: Icons.phone_android_rounded,
                                  ),
                                ),
                              ],
                            ),
                            const SizedBox(height: 8),
                            SwitchListTile(
                              contentPadding: EdgeInsets.zero,
                              value: _useTls,
                              onChanged: editable
                                  ? (val) {
                                      setState(() => _useTls = val);
                                    }
                                  : null,
                              title: const Text(
                                '使用 TLS 加密連線 (wss / https)',
                                style: TextStyle(color: Colors.white, fontSize: 13.5),
                              ),
                              activeThumbColor: const Color(0xFF38BDF8),
                            ),
                            SwitchListTile(
                              contentPadding: EdgeInsets.zero,
                              value: ctrl.isListenOnly,
                              onChanged: editable ? ctrl.setListenOnly : null,
                              title: const Text(
                                '純收聽模式（免開麥克風）',
                                style: TextStyle(color: Colors.white, fontSize: 13.5),
                              ),
                              subtitle: const Text(
                                '適合 iPhone Safari 區域網 HTTP 連線時當收聽端，直接用耳機聽對方降噪語音',
                                style: TextStyle(color: Color(0xFF94A3B8), fontSize: 11.5),
                              ),
                              activeThumbColor: const Color(0xFFA78BFA),
                            ),
                            SwitchListTile(
                              contentPadding: EdgeInsets.zero,
                              value: ctrl.echoCancelEnabled,
                              onChanged: (editable && !ctrl.isListenOnly)
                                  ? ctrl.setEchoCancel
                                  : null,
                              title: const Text(
                                '硬體回音消除 (AEC)',
                                style: TextStyle(color: Colors.white, fontSize: 13.5),
                              ),
                              subtitle: const Text(
                                '擴音雙向通話建議開啟，避免產生回音',
                                style: TextStyle(color: Color(0xFF94A3B8), fontSize: 11.5),
                              ),
                              activeThumbColor: const Color(0xFF38BDF8),
                            ),
                            SwitchListTile(
                              contentPadding: EdgeInsets.zero,
                              value: ctrl.isLoopback,
                              onChanged: ctrl.isListenOnly ? null : ctrl.setLoopback,
                              title: const Text(
                                '單機耳機自測 (Loopback)',
                                style: TextStyle(color: Colors.white, fontSize: 13.5),
                              ),
                              subtitle: Text(
                                ctrl.isLoopback
                                    ? '已開啟：請務必配戴有線/藍牙耳機以防嘯叫'
                                    : '將處理後的語音回送給自己聽效果',
                                style: TextStyle(
                                  color: ctrl.isLoopback
                                      ? const Color(0xFFFBBF24)
                                      : const Color(0xFF94A3B8),
                                  fontSize: 11.5,
                                ),
                              ),
                              activeThumbColor: const Color(0xFFF59E0B),
                            ),
                          ],
                        ),
                      ),
                      const SizedBox(height: 14),

                      // 聲紋設定卡片
                      _buildCard(
                        title: '聲紋來源設定',
                        icon: Icons.fingerprint_rounded,
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.stretch,
                          children: <Widget>[
                            SwitchListTile(
                              contentPadding: EdgeInsets.zero,
                              value: ctrl.useGlobalVoiceprint,
                              onChanged: ctrl.setUseGlobalVoiceprint,
                              title: const Text(
                                '沿用主控台已註冊聲紋',
                                style: TextStyle(color: Colors.white, fontSize: 13.5),
                              ),
                              subtitle: Text(
                                ctrl.hasPeerVoiceprint
                                    ? '已設定此手機專屬聲紋（優先套用）'
                                    : (ctrl.hasEffectiveVoiceprint
                                        ? '目前可使用聲紋執行 AI 降噪'
                                        : '尚未有可用聲紋，通話將維持原音直通'),
                                style: const TextStyle(
                                  color: Color(0xFF94A3B8),
                                  fontSize: 11.5,
                                ),
                              ),
                              activeThumbColor: const Color(0xFF22C55E),
                            ),
                            const SizedBox(height: 8),
                            Row(
                              children: <Widget>[
                                Expanded(
                                  child: OutlinedButton.icon(
                                    onPressed: (ctrl.isInCall ||
                                            ctrl.isConnecting ||
                                            ctrl.isEnrollingUpload)
                                        ? null
                                        : () {
                                            _syncFormToController();
                                            if (ctrl.isEnrollingRecord) {
                                              ctrl.stopAndUploadPeerVoiceprint();
                                            } else {
                                              ctrl.startPeerVoiceprintRecording();
                                            }
                                          },
                                    style: OutlinedButton.styleFrom(
                                      foregroundColor: ctrl.isEnrollingRecord
                                          ? const Color(0xFFF87171)
                                          : const Color(0xFF7DD3FC),
                                      side: BorderSide(
                                        color: ctrl.isEnrollingRecord
                                            ? const Color(0xFFEF4444)
                                            : const Color(0xFF38BDF8)
                                                .withValues(alpha: 0.6),
                                      ),
                                      padding: const EdgeInsets.symmetric(vertical: 11),
                                    ),
                                    icon: Icon(
                                      ctrl.isEnrollingRecord
                                          ? Icons.stop_circle_rounded
                                          : Icons.mic_rounded,
                                      size: 18,
                                    ),
                                    label: Text(
                                      ctrl.isEnrollingUpload
                                          ? '上傳中...'
                                          : (ctrl.isEnrollingRecord
                                              ? '停止錄製 (${ctrl.enrollSeconds.toStringAsFixed(1)}s)'
                                              : '錄製此手機專屬聲紋 (5~10s)'),
                                      style: const TextStyle(fontSize: 12.5),
                                    ),
                                  ),
                                ),
                                if (ctrl.hasPeerVoiceprint) ...<Widget>[
                                  const SizedBox(width: 8),
                                  IconButton(
                                    tooltip: '清除專屬聲紋',
                                    onPressed: ctrl.clearPeerVoiceprint,
                                    icon: const Icon(
                                      Icons.delete_outline_rounded,
                                      color: Color(0xFFF87171),
                                    ),
                                  ),
                                ],
                              ],
                            ),
                          ],
                        ),
                      ),
                      const SizedBox(height: 16),

                      // 大型通話按鈕
                      SizedBox(
                        height: 52,
                        child: ElevatedButton.icon(
                          onPressed: ctrl.isConnecting
                              ? null
                              : () {
                                  if (ctrl.isInCall) {
                                    ctrl.leaveCall();
                                  } else {
                                    _syncFormToController();
                                    ctrl.joinCall();
                                  }
                                },
                          style: ElevatedButton.styleFrom(
                            backgroundColor: ctrl.isInCall
                                ? const Color(0xFFDC2626)
                                : const Color(0xFF0284C7),
                            foregroundColor: Colors.white,
                            shape: RoundedRectangleBorder(
                              borderRadius: BorderRadius.circular(14),
                            ),
                          ),
                          icon: Icon(
                            ctrl.isInCall
                                ? Icons.call_end_rounded
                                : Icons.call_rounded,
                            size: 22,
                          ),
                          label: Text(
                            ctrl.isConnecting
                                ? '連線中...'
                                : (ctrl.isInCall ? '掛斷通話' : '加入通話房間'),
                            style: const TextStyle(
                              fontSize: 16,
                              fontWeight: FontWeight.w700,
                            ),
                          ),
                        ),
                      ),

                      // 通話中即時控制與監控面板
                      if (ctrl.isInCall) ...<Widget>[
                        const SizedBox(height: 16),
                        _buildActiveCallPanel(ctrl),
                      ],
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

  Widget _buildActiveCallPanel(PhoneCallController ctrl) {
    final remotes = ctrl.remotePeers;
    final tel = ctrl.telemetry;

    return _buildCard(
      title: '即時通話控制與監控',
      icon: Icons.graphic_eq_rounded,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: <Widget>[
          // 成員狀態
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
            decoration: BoxDecoration(
              color: const Color(0xFF0F172A),
              borderRadius: BorderRadius.circular(10),
              border: Border.all(color: const Color(0xFF334155)),
            ),
            child: Row(
              children: <Widget>[
                Icon(
                  remotes.isNotEmpty || ctrl.isLoopback
                      ? Icons.people_alt_rounded
                      : Icons.hourglass_top_rounded,
                  size: 18,
                  color: remotes.isNotEmpty || ctrl.isLoopback
                      ? const Color(0xFF22C55E)
                      : const Color(0xFFFBBF24),
                ),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    ctrl.isLoopback
                        ? '單機自測中（房間 ${ctrl.roomId}）'
                        : (remotes.isNotEmpty
                            ? '對方已加入：${remotes.map((p) => p.name).join('、')}'
                            : '等待另一支手機加入房間「${ctrl.roomId}」...'),
                    style: const TextStyle(color: Colors.white, fontSize: 13),
                  ),
                ),
              ],
            ),
          ),
          const SizedBox(height: 12),

          // 一鍵模式切換：Bypass / AI 聲紋降噪
          Row(
            children: <Widget>[
              Expanded(
                child: _buildModeChip(
                  label: '原音直通 (Bypass)',
                  selected: ctrl.mode == TseMode.bypass,
                  activeColor: const Color(0xFF38BDF8),
                  onTap: () => ctrl.setMode(TseMode.bypass),
                ),
              ),
              const SizedBox(width: 8),
              Expanded(
                child: _buildModeChip(
                  label: 'AI 聲紋降噪',
                  selected: ctrl.mode == TseMode.aiDenoise,
                  activeColor: const Color(0xFF22C55E),
                  onTap: () => ctrl.setMode(TseMode.aiDenoise),
                ),
              ),
            ],
          ),
          const SizedBox(height: 10),

          // 快捷控制：靜音與擴音/聽筒
          Row(
            children: <Widget>[
              Expanded(
                child: OutlinedButton.icon(
                  onPressed: ctrl.isListenOnly
                      ? null
                      : () => ctrl.setMuted(!ctrl.isMuted),
                  style: OutlinedButton.styleFrom(
                    foregroundColor: ctrl.isMuted
                        ? const Color(0xFFF87171)
                        : Colors.white,
                    side: BorderSide(
                      color: ctrl.isMuted
                          ? const Color(0xFFEF4444)
                          : const Color(0xFF475569),
                    ),
                  ),
                  icon: Icon(
                    (ctrl.isListenOnly || ctrl.isMuted)
                        ? Icons.mic_off_rounded
                        : Icons.mic_rounded,
                    size: 18,
                  ),
                  label: Text(
                    ctrl.isListenOnly
                        ? '純收聽模式（未開麥克風）'
                        : (ctrl.isMuted ? '已靜音' : '麥克風開啟'),
                    style: const TextStyle(fontSize: 12),
                  ),
                ),
              ),
              const SizedBox(width: 8),
              Expanded(
                child: OutlinedButton.icon(
                  onPressed: kIsWeb
                      ? null
                      : () => ctrl.setSpeakerphone(!ctrl.isSpeakerphone),
                  style: OutlinedButton.styleFrom(
                    foregroundColor: ctrl.isSpeakerphone
                        ? const Color(0xFF38BDF8)
                        : Colors.white,
                    side: BorderSide(
                      color: ctrl.isSpeakerphone
                          ? const Color(0xFF38BDF8)
                          : const Color(0xFF475569),
                    ),
                  ),
                  icon: Icon(
                    kIsWeb
                        ? Icons.headphones_rounded
                        : (ctrl.isSpeakerphone
                            ? Icons.volume_up_rounded
                            : Icons.hearing_rounded),
                    size: 18,
                  ),
                  label: Text(
                    kIsWeb
                        ? '系統音訊輸出'
                        : (ctrl.isSpeakerphone ? '擴音模式' : '聽筒模式'),
                    style: const TextStyle(fontSize: 12),
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 14),

          // 即時雙向能量條
          _buildLevelBar('我方收音原音', ctrl.localMicLevel, const Color(0xFF38BDF8)),
          const SizedBox(height: 8),
          _buildLevelBar('我方降噪輸出', tel.cleanRms, const Color(0xFF22C55E)),
          const SizedBox(height: 8),
          _buildLevelBar('對方傳入音量', ctrl.remoteAudioLevel, const Color(0xFFA78BFA)),
          const SizedBox(height: 14),

          // 數值指標
          Wrap(
            spacing: 8,
            runSpacing: 8,
            children: <Widget>[
              _buildMetricPill('ΔSNR', '${tel.deltaSnrDb.toStringAsFixed(1)} dB'),
              _buildMetricPill('推論延遲', '${tel.inferenceMs.toStringAsFixed(1)} ms'),
              _buildMetricPill(
                '語者相似度',
                '${(tel.speakerSimilarity * 100).toStringAsFixed(0)}%',
              ),
              _buildMetricPill(
                '封包 收/發',
                '${ctrl.receivedPackets} / ${ctrl.sentPackets}',
              ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _buildModeChip({
    required String label,
    required bool selected,
    required Color activeColor,
    required VoidCallback onTap,
  }) {
    return InkWell(
      borderRadius: BorderRadius.circular(10),
      onTap: onTap,
      child: Container(
        padding: const EdgeInsets.symmetric(vertical: 11, horizontal: 8),
        decoration: BoxDecoration(
          color: selected
              ? activeColor.withValues(alpha: 0.2)
              : const Color(0xFF0F172A),
          borderRadius: BorderRadius.circular(10),
          border: Border.all(
            color: selected ? activeColor : const Color(0xFF334155),
            width: selected ? 1.5 : 1.0,
          ),
        ),
        alignment: Alignment.center,
        child: Text(
          label,
          style: TextStyle(
            color: selected ? activeColor : const Color(0xFFCBD5E1),
            fontSize: 12.5,
            fontWeight: FontWeight.w700,
          ),
        ),
      ),
    );
  }

  Widget _buildLevelBar(String label, double value, Color color) {
    final clamped = value.clamp(0.0, 1.0);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: <Widget>[
        Row(
          mainAxisAlignment: MainAxisAlignment.spaceBetween,
          children: <Widget>[
            Text(
              label,
              style: const TextStyle(color: Color(0xFFCBD5E1), fontSize: 12),
            ),
            Text(
              '${(clamped * 100).toStringAsFixed(0)}%',
              style: TextStyle(
                color: color,
                fontSize: 11.5,
                fontWeight: FontWeight.w700,
              ),
            ),
          ],
        ),
        const SizedBox(height: 4),
        ClipRRect(
          borderRadius: BorderRadius.circular(6),
          child: LinearProgressIndicator(
            value: clamped,
            minHeight: 8,
            backgroundColor: const Color(0xFF0F172A),
            valueColor: AlwaysStoppedAnimation<Color>(color),
          ),
        ),
      ],
    );
  }

  Widget _buildMetricPill(String label, String value) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
      decoration: BoxDecoration(
        color: const Color(0xFF0F172A),
        borderRadius: BorderRadius.circular(8),
        border: Border.all(color: const Color(0xFF334155)),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: <Widget>[
          Text(
            '$label ',
            style: const TextStyle(color: Color(0xFF94A3B8), fontSize: 11.5),
          ),
          Text(
            value,
            style: const TextStyle(
              color: Colors.white,
              fontSize: 12,
              fontWeight: FontWeight.w700,
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildCard({
    required String title,
    required IconData icon,
    required Widget child,
  }) {
    return Container(
      decoration: BoxDecoration(
        color: const Color(0xFF111827),
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: const Color(0xFF1E293B)),
      ),
      child: Material(
        type: MaterialType.transparency,
        borderRadius: BorderRadius.circular(16),
        clipBehavior: Clip.antiAlias,
        child: Padding(
          padding: const EdgeInsets.all(14),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: <Widget>[
              Row(
                children: <Widget>[
                  Icon(icon, color: const Color(0xFF38BDF8), size: 18),
                  const SizedBox(width: 8),
                  Text(
                    title,
                    style: const TextStyle(
                      color: Colors.white,
                      fontSize: 14.5,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 12),
              child,
            ],
          ),
        ),
      ),
    );
  }

  Widget _buildAlertCard({
    required IconData icon,
    required Color color,
    required String text,
  }) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
      decoration: BoxDecoration(
        color: color.withValues(alpha: 0.14),
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: color.withValues(alpha: 0.45)),
      ),
      child: Row(
        children: <Widget>[
          Icon(icon, color: color, size: 18),
          const SizedBox(width: 8),
          Expanded(
            child: Text(
              text,
              style: const TextStyle(
                color: Color(0xFFE2E8F0),
                fontSize: 12.5,
                height: 1.35,
              ),
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildTextField({
    required TextEditingController controller,
    required String label,
    required String hint,
    required bool enabled,
    required IconData icon,
  }) {
    return TextField(
      controller: controller,
      enabled: enabled,
      style: const TextStyle(color: Colors.white, fontSize: 13.5),
      decoration: InputDecoration(
        labelText: label,
        hintText: hint,
        prefixIcon: Icon(icon, size: 18, color: const Color(0xFF94A3B8)),
        labelStyle: const TextStyle(color: Color(0xFF94A3B8), fontSize: 12.5),
        hintStyle: const TextStyle(color: Color(0xFF64748B), fontSize: 12.5),
        filled: true,
        fillColor: const Color(0xFF0F172A),
        isDense: true,
        border: OutlineInputBorder(
          borderRadius: BorderRadius.circular(10),
          borderSide: const BorderSide(color: Color(0xFF334155)),
        ),
        enabledBorder: OutlineInputBorder(
          borderRadius: BorderRadius.circular(10),
          borderSide: const BorderSide(color: Color(0xFF334155)),
        ),
        focusedBorder: OutlineInputBorder(
          borderRadius: BorderRadius.circular(10),
          borderSide: const BorderSide(color: Color(0xFF38BDF8)),
        ),
      ),
    );
  }

  ({String label, Color color}) _statusBadge(PhoneCallStatus status) {
    switch (status) {
      case PhoneCallStatus.idle:
        return (label: '待命中', color: const Color(0xFF94A3B8));
      case PhoneCallStatus.connecting:
        return (label: '連線中', color: const Color(0xFFFBBF24));
      case PhoneCallStatus.inCall:
        return (label: '通話中', color: const Color(0xFF22C55E));
      case PhoneCallStatus.error:
        return (label: '異常', color: const Color(0xFFEF4444));
    }
  }
}
