import 'package:material_ui/material_ui.dart';

import '../../models/telemetry_data.dart';

/// 頂部連線狀態列：支援一鍵切換「離線 Mock 模擬模式」與編輯 FastAPI 伺服器 IP:Port
class ConnectionBar extends StatelessWidget {
  const ConnectionBar({
    super.key,
    required this.status,
    required this.useMockMode,
    required this.esp32Connected,
    required this.serverHost,
    required this.useTls,
    required this.onToggleMock,
    required this.onSaveEndpoint,
    required this.onReconnect,
  });

  final ConnectionStateStatus status;
  final bool useMockMode;
  final bool esp32Connected;
  final String serverHost;
  final bool useTls;
  final ValueChanged<bool> onToggleMock;
  final void Function(String host, bool useTls) onSaveEndpoint;
  final VoidCallback onReconnect;

  Color _dotColor() {
    return switch (status) {
      ConnectionStateStatus.connected => const Color(0xFF10B981),
      ConnectionStateStatus.mockActive => const Color(0xFF38BDF8),
      ConnectionStateStatus.connecting ||
      ConnectionStateStatus.reconnecting =>
        const Color(0xFFF59E0B),
      ConnectionStateStatus.disconnected => const Color(0xFFEF4444),
    };
  }

  Future<void> _showServerConfigDialog(BuildContext context) async {
    final hostCtrl = TextEditingController(text: serverHost);
    bool tlsValue = useTls;

    await showDialog<void>(
      context: context,
      builder: (ctx) {
        return StatefulBuilder(
          builder: (ctx, setModalState) {
            return AlertDialog(
              backgroundColor: const Color(0xFF162036),
              title: const Text(
                'FastAPI 後端連線設定',
                style: TextStyle(color: Colors.white, fontSize: 18),
              ),
              content: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.start,
                children: <Widget>[
                  const Text(
                    '請輸入筆電區域網 IP 與 Port（例如 192.168.1.100:8000）：',
                    style: TextStyle(color: Color(0xFFCBD5E1), fontSize: 13),
                  ),
                  const SizedBox(height: 10),
                  TextField(
                    controller: hostCtrl,
                    style: const TextStyle(color: Colors.white),
                    decoration: InputDecoration(
                      hintText: '192.168.1.100:8000',
                      hintStyle: const TextStyle(color: Color(0xFF64748B)),
                      filled: true,
                      fillColor: const Color(0xFF0B101E),
                      border: OutlineInputBorder(
                        borderRadius: BorderRadius.circular(10),
                      ),
                    ),
                  ),
                  const SizedBox(height: 12),
                  SwitchListTile(
                    contentPadding: EdgeInsets.zero,
                    title: const Text(
                      '使用 HTTPS / WSS 加密連線',
                      style: TextStyle(color: Colors.white, fontSize: 14),
                    ),
                    subtitle: const Text(
                      'iPhone Safari 區域網開啟麥克風時建議啟用',
                      style: TextStyle(color: Color(0xFF94A3B8), fontSize: 12),
                    ),
                    value: tlsValue,
                    activeThumbColor: const Color(0xFF38BDF8),
                    onChanged: (val) => setModalState(() => tlsValue = val),
                  ),
                ],
              ),
              actions: <Widget>[
                TextButton(
                  onPressed: () => Navigator.of(ctx).pop(),
                  child: const Text('取消'),
                ),
                FilledButton(
                  onPressed: () {
                    onSaveEndpoint(hostCtrl.text, tlsValue);
                    Navigator.of(ctx).pop();
                  },
                  child: const Text('儲存設定'),
                ),
              ],
            );
          },
        );
      },
    );
  }

  @override
  Widget build(BuildContext context) {
    final color = _dotColor();

    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
      decoration: BoxDecoration(
        color: const Color(0xFF131B2E),
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: const Color(0xFF26334D)),
      ),
      child: Row(
        children: <Widget>[
          Container(
            width: 10,
            height: 10,
            decoration: BoxDecoration(
              color: color,
              shape: BoxShape.circle,
              boxShadow: <BoxShadow>[
                BoxShadow(
                  color: color.withValues(alpha: 0.6),
                  blurRadius: 6,
                ),
              ],
            ),
          ),
          const SizedBox(width: 10),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                Wrap(
                  spacing: 6,
                  runSpacing: 4,
                  crossAxisAlignment: WrapCrossAlignment.center,
                  children: <Widget>[
                    Text(
                      status.label,
                      style: const TextStyle(
                        color: Colors.white,
                        fontSize: 13,
                        fontWeight: FontWeight.w700,
                      ),
                    ),
                    _Esp32NodeBadge(
                      useMockMode: useMockMode,
                      esp32Connected: esp32Connected,
                    ),
                  ],
                ),
                const SizedBox(height: 2),
                Text(
                  useMockMode
                      ? '內建 12.5Hz 聲學模擬器運作中'
                      : '${useTls ? "https" : "http"}://$serverHost',
                  style: const TextStyle(
                    color: Color(0xFF94A3B8),
                    fontSize: 11,
                  ),
                  overflow: TextOverflow.ellipsis,
                ),
              ],
            ),
          ),
          // Mock 模擬切換開關
          Row(
            mainAxisSize: MainAxisSize.min,
            children: <Widget>[
              const Text(
                '模擬',
                style: TextStyle(color: Color(0xFFCBD5E1), fontSize: 12),
              ),
              Switch(
                value: useMockMode,
                activeThumbColor: const Color(0xFF38BDF8),
                onChanged: onToggleMock,
              ),
            ],
          ),
          if (!useMockMode)
            IconButton(
              tooltip: '立即重新連線',
              icon: const Icon(
                Icons.refresh_rounded,
                color: Color(0xFFCBD5E1),
                size: 20,
              ),
              onPressed: onReconnect,
            ),
          IconButton(
            tooltip: '設定伺服器 IP',
            icon: const Icon(
              Icons.settings_ethernet_rounded,
              color: Color(0xFF38BDF8),
              size: 20,
            ),
            onPressed: () => _showServerConfigDialog(context),
          ),
        ],
      ),
    );
  }
}

class _Esp32NodeBadge extends StatelessWidget {
  const _Esp32NodeBadge({
    required this.useMockMode,
    required this.esp32Connected,
  });

  final bool useMockMode;
  final bool esp32Connected;

  @override
  Widget build(BuildContext context) {
    final Color color;
    final String text;
    if (useMockMode) {
      color = const Color(0xFF38BDF8);
      text = '模擬音訊節點';
    } else if (esp32Connected) {
      color = const Color(0xFF10B981);
      text = 'ESP32 已連線';
    } else {
      color = const Color(0xFFF59E0B);
      text = '等待 ESP32';
    }

    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
      decoration: BoxDecoration(
        color: color.withValues(alpha: 0.14),
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: color.withValues(alpha: 0.45)),
      ),
      child: Text(
        text,
        style: TextStyle(
          color: color,
          fontSize: 10,
          fontWeight: FontWeight.w700,
        ),
      ),
    );
  }
}
