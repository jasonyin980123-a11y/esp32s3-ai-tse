import 'package:material_ui/material_ui.dart';

import '../../models/telemetry_data.dart';

/// Bypass 原音直通 / AI 聲紋降噪 雙模式切換卡片
class ModeToggleCard extends StatelessWidget {
  const ModeToggleCard({
    super.key,
    required this.currentMode,
    required this.isEnrolled,
    required this.onSelectMode,
  });

  final TseMode currentMode;
  final bool isEnrolled;
  final ValueChanged<TseMode> onSelectMode;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: const Color(0xFF131B2E),
        borderRadius: BorderRadius.circular(18),
        border: Border.all(color: const Color(0xFF26334D)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: <Widget>[
          const Row(
            children: <Widget>[
              Icon(Icons.tune_rounded, color: Color(0xFF38BDF8), size: 20),
              SizedBox(width: 8),
              Text(
                '步驟 2：即時串流模式控制',
                style: TextStyle(
                  color: Colors.white,
                  fontSize: 15,
                  fontWeight: FontWeight.w700,
                ),
              ),
            ],
          ),
          const SizedBox(height: 12),
          Row(
            children: <Widget>[
              Expanded(
                child: _ModeOptionButton(
                  title: '原音直通',
                  subtitle: 'Bypass (< 50ms)',
                  icon: Icons.hearing_rounded,
                  selected: currentMode == TseMode.bypass,
                  accentColor: const Color(0xFF60A5FA),
                  onTap: () => onSelectMode(TseMode.bypass),
                ),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: _ModeOptionButton(
                  title: 'AI 聲紋降噪',
                  subtitle: isEnrolled ? '鎖定目標說話者' : '需先完成步驟 1 註冊',
                  icon: Icons.auto_awesome_rounded,
                  selected: currentMode == TseMode.aiDenoise,
                  accentColor: const Color(0xFF10B981),
                  onTap: () => onSelectMode(TseMode.aiDenoise),
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }
}

class _ModeOptionButton extends StatelessWidget {
  const _ModeOptionButton({
    required this.title,
    required this.subtitle,
    required this.icon,
    required this.selected,
    required this.accentColor,
    required this.onTap,
  });

  final String title;
  final String subtitle;
  final IconData icon;
  final bool selected;
  final Color accentColor;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    return Material(
      color: selected
          ? accentColor.withValues(alpha: 0.16)
          : const Color(0xFF0B101E),
      borderRadius: BorderRadius.circular(14),
      child: InkWell(
        borderRadius: BorderRadius.circular(14),
        onTap: onTap,
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 14),
          decoration: BoxDecoration(
            borderRadius: BorderRadius.circular(14),
            border: Border.all(
              color: selected ? accentColor : const Color(0xFF1E293B),
              width: selected ? 1.8 : 1.0,
            ),
          ),
          child: Column(
            children: <Widget>[
              Icon(
                icon,
                color: selected ? accentColor : const Color(0xFF64748B),
                size: 26,
              ),
              const SizedBox(height: 8),
              Text(
                title,
                style: TextStyle(
                  color: selected ? Colors.white : const Color(0xFFCBD5E1),
                  fontSize: 14,
                  fontWeight: FontWeight.w700,
                ),
              ),
              const SizedBox(height: 3),
              Text(
                subtitle,
                textAlign: TextAlign.center,
                style: TextStyle(
                  color: selected ? accentColor : const Color(0xFF64748B),
                  fontSize: 11,
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
