import 'dart:math' as math;
import 'dart:typed_data';

import 'package:flutter/scheduler.dart';
import 'package:material_ui/material_ui.dart';

import '../../core/constants.dart';
import '../../models/telemetry_data.dart';

/// 60fps 雙軌即時波形與 ΔSNR 視覺化儀表板卡片
/// 採用 `SingleTickerProviderStateMixin` + `CustomPaint(repaint: ValueNotifier)`，
/// 將後端 10~15 Hz 能量流透過時間差平滑插值，在 GPU 畫布上以 60/120fps 零 Widget 重建流暢捲動。
class DualWaveformCard extends StatefulWidget {
  const DualWaveformCard({
    super.key,
    required this.telemetry,
    required this.isConnected,
  });

  final TelemetryFrame telemetry;
  final bool isConnected;

  @override
  State<DualWaveformCard> createState() => _DualWaveformCardState();
}

class _DualWaveformCardState extends State<DualWaveformCard>
    with SingleTickerProviderStateMixin {
  static const int _capacity = AppConstants.waveformHistoryLength;

  final Float32List _rawHistory = Float32List(_capacity);
  final Float32List _cleanHistory = Float32List(_capacity);
  final ValueNotifier<int> _repaintTick = ValueNotifier<int>(0);

  late final Ticker _ticker;
  Duration _lastElapsed = Duration.zero;
  double _stepAccumulatorMs = 0.0;

  double _smoothedRaw = 0.0;
  double _smoothedClean = 0.0;
  int _writeIndex = 0;
  int _frameCounter = 0;

  @override
  void initState() {
    super.initState();
    _ticker = createTicker(_onTick)..start();
  }

  void _onTick(Duration elapsed) {
    final dtMs = _lastElapsed == Duration.zero
        ? 16.67
        : (elapsed - _lastElapsed).inMicroseconds / 1000.0;
    _lastElapsed = elapsed;

    final targetRaw = widget.isConnected ? widget.telemetry.rawRms : 0.0;
    final targetClean = widget.isConnected ? widget.telemetry.cleanRms : 0.0;

    // 依真實幀時間平滑插值，適配 60Hz 與 iPhone 17 120Hz ProMotion 螢幕
    final alpha = (1.0 - math.exp(-dtMs / 42.0)).clamp(0.05, 0.65);
    _smoothedRaw += (targetRaw - _smoothedRaw) * alpha;
    _smoothedClean += (targetClean - _smoothedClean) * alpha;

    // 固定每 ~16.67ms (60Hz 基準步進) 推入一筆歷史軌跡，確保不同更新率螢幕捲動速度一致
    _stepAccumulatorMs += dtMs.clamp(0.0, 100.0);
    bool updated = false;
    while (_stepAccumulatorMs >= 16.67) {
      _stepAccumulatorMs -= 16.67;
      // 加入極細微高頻紋理使語音包絡線視覺更自然
      final microWave = 0.88 + 0.12 * math.sin(_writeIndex * 0.65).abs();
      _rawHistory[_writeIndex] = (_smoothedRaw * microWave).clamp(0.0, 1.0);
      _cleanHistory[_writeIndex] = (_smoothedClean * microWave).clamp(0.0, 1.0);
      _writeIndex = (_writeIndex + 1) % _capacity;
      updated = true;
    }

    if (updated) {
      _frameCounter++;
      _repaintTick.value = _frameCounter;
    }
  }

  @override
  void dispose() {
    _ticker.dispose();
    _repaintTick.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final isDenoise =
        widget.telemetry.mode == TseMode.aiDenoise && widget.telemetry.enrolled;
    final snr = widget.telemetry.deltaSnrDb;
    final snrText =
        '${snr >= 0 ? '+' : ''}${snr.toStringAsFixed(1)} dB';
    final latencyText = '${widget.telemetry.latencyMs.toStringAsFixed(0)} ms';
    final infText = '${widget.telemetry.inferenceMs.toStringAsFixed(1)} ms';
    final sim = widget.telemetry.speakerSimilarity.clamp(0.0, 1.0);
    final gateActive = widget.telemetry.gateActive;

    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: const Color(0xFF131B2E),
        borderRadius: BorderRadius.circular(18),
        border: Border.all(
          color: isDenoise
              ? const Color(0xFF10B981).withValues(alpha: 0.45)
              : const Color(0xFF334155),
          width: 1.2,
        ),
        boxShadow: <BoxShadow>[
          if (isDenoise)
            BoxShadow(
              color: const Color(0xFF10B981).withValues(alpha: 0.10),
              blurRadius: 20,
              spreadRadius: 1,
            ),
        ],
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: <Widget>[
          // 頂部指標列：ΔSNR 與端到端延遲
          Wrap(
            alignment: WrapAlignment.spaceBetween,
            crossAxisAlignment: WrapCrossAlignment.center,
            runSpacing: 8,
            children: <Widget>[
              const Row(
                mainAxisSize: MainAxisSize.min,
                children: <Widget>[
                  Icon(
                    Icons.graphic_eq_rounded,
                    color: Color(0xFF38BDF8),
                    size: 20,
                  ),
                  SizedBox(width: 8),
                  Text(
                    '即時雙軌聲學儀表板 (60fps)',
                    style: TextStyle(
                      color: Colors.white,
                      fontSize: 15,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                ],
              ),
              Wrap(
                spacing: 8,
                runSpacing: 6,
                children: <Widget>[
                  _MetricPill(
                    label: 'ΔSNR 增益',
                    value: snrText,
                    accentColor: isDenoise
                        ? const Color(0xFF10B981)
                        : const Color(0xFF94A3B8),
                  ),
                  _MetricPill(
                    label: 'GPU 推論',
                    value: infText,
                    accentColor: widget.telemetry.inferenceMs < 10.0
                        ? const Color(0xFF2DD4BF)
                        : const Color(0xFFF59E0B),
                  ),
                  _MetricPill(
                    label: '延遲',
                    value: latencyText,
                    accentColor: widget.telemetry.latencyMs < 100
                        ? const Color(0xFF38BDF8)
                        : const Color(0xFFF59E0B),
                  ),
                ],
              ),
            ],
          ),
          const SizedBox(height: 14),

          // 雙軌示波器畫布
          ClipRRect(
            borderRadius: BorderRadius.circular(12),
            child: Container(
              height: 210,
              color: const Color(0xFF090E1A),
              child: Stack(
                children: <Widget>[
                  Positioned.fill(
                    child: RepaintBoundary(
                      child: CustomPaint(
                        painter: _DualWaveformPainter(
                          rawHistory: _rawHistory,
                          cleanHistory: _cleanHistory,
                          getHeadIndex: () => _writeIndex,
                          isAiDenoise: isDenoise,
                          repaint: _repaintTick,
                        ),
                      ),
                    ),
                  ),
                  // 上軌標籤
                  Positioned(
                    top: 8,
                    left: 10,
                    child: _TrackTag(
                      color: const Color(0xFFF59E0B),
                      text: '上軌：原始收音 (含背景噪音)',
                    ),
                  ),
                  // 下軌標籤
                  Positioned(
                    top: 112,
                    left: 10,
                    child: _TrackTag(
                      color: isDenoise
                          ? const Color(0xFF10B981)
                          : const Color(0xFF60A5FA),
                      text: isDenoise
                          ? '下軌：AI 目標聲紋抽離輸出'
                          : '下軌：原音直通輸出 (Bypass)',
                    ),
                  ),
                ],
              ),
            ),
          ),
          const SizedBox(height: 10),

          // 底部診斷列：目標語者相似度鎖定條 與 RMS 靜音閘門狀態
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
            decoration: BoxDecoration(
              color: const Color(0xFF0B101E),
              borderRadius: BorderRadius.circular(10),
              border: Border.all(color: const Color(0xFF1E293B)),
            ),
            child: Row(
              children: <Widget>[
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: <Widget>[
                      Row(
                        mainAxisAlignment: MainAxisAlignment.spaceBetween,
                        children: <Widget>[
                          const Text(
                            '目標語者相似度',
                            style: TextStyle(
                              color: Color(0xFF94A3B8),
                              fontSize: 11,
                              fontWeight: FontWeight.w600,
                            ),
                          ),
                          Text(
                            '${(sim * 100).toStringAsFixed(0)}%',
                            style: TextStyle(
                              color: sim >= 0.42
                                  ? const Color(0xFF10B981)
                                  : const Color(0xFFCBD5E1),
                              fontSize: 11.5,
                              fontWeight: FontWeight.w800,
                              fontFeatures: const <FontFeature>[
                                FontFeature.tabularFigures(),
                              ],
                            ),
                          ),
                        ],
                      ),
                      const SizedBox(height: 5),
                      ClipRRect(
                        borderRadius: BorderRadius.circular(4),
                        child: LinearProgressIndicator(
                          value: sim,
                          minHeight: 5,
                          backgroundColor: const Color(0xFF1E293B),
                          valueColor: AlwaysStoppedAnimation<Color>(
                            sim >= 0.42
                                ? const Color(0xFF10B981)
                                : const Color(0xFF38BDF8),
                          ),
                        ),
                      ),
                    ],
                  ),
                ),
                const SizedBox(width: 12),
                Container(
                  padding:
                      const EdgeInsets.symmetric(horizontal: 8, vertical: 5),
                  decoration: BoxDecoration(
                    color: (gateActive
                            ? const Color(0xFF38BDF8)
                            : const Color(0xFF10B981))
                        .withValues(alpha: 0.14),
                    borderRadius: BorderRadius.circular(8),
                    border: Border.all(
                      color: (gateActive
                              ? const Color(0xFF38BDF8)
                              : const Color(0xFF10B981))
                          .withValues(alpha: 0.45),
                    ),
                  ),
                  child: Row(
                    mainAxisSize: MainAxisSize.min,
                    children: <Widget>[
                      Icon(
                        gateActive
                            ? Icons.nights_stay_rounded
                            : Icons.mic_rounded,
                        size: 13,
                        color: gateActive
                            ? const Color(0xFF7DD3FC)
                            : const Color(0xFF34D399),
                      ),
                      const SizedBox(width: 4),
                      Text(
                        gateActive ? '靜音省電中' : '語音處理中',
                        style: TextStyle(
                          color: gateActive
                              ? const Color(0xFF7DD3FC)
                              : const Color(0xFF34D399),
                          fontSize: 11,
                          fontWeight: FontWeight.w700,
                        ),
                      ),
                    ],
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

class _MetricPill extends StatelessWidget {
  const _MetricPill({
    required this.label,
    required this.value,
    required this.accentColor,
  });

  final String label;
  final String value;
  final Color accentColor;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
      decoration: BoxDecoration(
        color: accentColor.withValues(alpha: 0.14),
        borderRadius: BorderRadius.circular(20),
        border: Border.all(color: accentColor.withValues(alpha: 0.45)),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: <Widget>[
          Text(
            '$label ',
            style: const TextStyle(
              color: Color(0xFFCBD5E1),
              fontSize: 11,
            ),
          ),
          Text(
            value,
            style: TextStyle(
              color: accentColor,
              fontSize: 13,
              fontWeight: FontWeight.w800,
              fontFeatures: const <FontFeature>[FontFeature.tabularFigures()],
            ),
          ),
        ],
      ),
    );
  }
}

class _TrackTag extends StatelessWidget {
  const _TrackTag({required this.color, required this.text});

  final Color color;
  final String text;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
      decoration: BoxDecoration(
        color: const Color(0xFF0F172A).withValues(alpha: 0.82),
        borderRadius: BorderRadius.circular(6),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: <Widget>[
          Container(
            width: 8,
            height: 8,
            decoration: BoxDecoration(color: color, shape: BoxShape.circle),
          ),
          const SizedBox(width: 6),
          Text(
            text,
            style: const TextStyle(
              color: Color(0xFFE2E8F0),
              fontSize: 11,
              fontWeight: FontWeight.w600,
            ),
          ),
        ],
      ),
    );
  }
}

class _DualWaveformPainter extends CustomPainter {
  _DualWaveformPainter({
    required this.rawHistory,
    required this.cleanHistory,
    required this.getHeadIndex,
    required this.isAiDenoise,
    required super.repaint,
  });

  final Float32List rawHistory;
  final Float32List cleanHistory;
  final int Function() getHeadIndex;
  final bool isAiDenoise;

  @override
  void paint(Canvas canvas, Size size) {
    final width = size.width;
    final height = size.height;
    final midDividerY = height * 0.5;
    final topCenterY = height * 0.26;
    final bottomCenterY = height * 0.76;
    final maxHalfAmp = height * 0.20;

    // 繪製背景格線與分隔線
    final gridPaint = Paint()
      ..color = const Color(0xFF1E293B)
      ..strokeWidth = 1.0;

    for (int i = 1; i < 6; i++) {
      final x = width * (i / 6.0);
      canvas.drawLine(Offset(x, 0), Offset(x, height), gridPaint);
    }

    final centerAxisPaint = Paint()
      ..color = const Color(0xFF334155).withValues(alpha: 0.6)
      ..strokeWidth = 1.0;
    canvas.drawLine(
      Offset(0, topCenterY),
      Offset(width, topCenterY),
      centerAxisPaint,
    );
    canvas.drawLine(
      Offset(0, bottomCenterY),
      Offset(width, bottomCenterY),
      centerAxisPaint,
    );

    final dividerPaint = Paint()
      ..color = const Color(0xFF334155)
      ..strokeWidth = 1.2;
    canvas.drawLine(
      Offset(0, midDividerY),
      Offset(width, midDividerY),
      dividerPaint,
    );

    final head = getHeadIndex();
    final len = rawHistory.length;

    // 繪製上軌：原始含噪能量對稱包絡波形
    _drawSymmetricEnvelope(
      canvas: canvas,
      width: width,
      centerY: topCenterY,
      maxHalfAmp: maxHalfAmp,
      buffer: rawHistory,
      head: head,
      length: len,
      strokeColor: const Color(0xFFF59E0B),
      fillColor: const Color(0xFFF59E0B).withValues(alpha: 0.22),
    );

    // 繪製下軌：降噪後（或直通）能量對稱包絡波形
    final bottomColor =
        isAiDenoise ? const Color(0xFF10B981) : const Color(0xFF60A5FA);
    _drawSymmetricEnvelope(
      canvas: canvas,
      width: width,
      centerY: bottomCenterY,
      maxHalfAmp: maxHalfAmp,
      buffer: cleanHistory,
      head: head,
      length: len,
      strokeColor: bottomColor,
      fillColor: bottomColor.withValues(alpha: 0.26),
    );
  }

  void _drawSymmetricEnvelope({
    required Canvas canvas,
    required double width,
    required double centerY,
    required double maxHalfAmp,
    required Float32List buffer,
    required int head,
    required int length,
    required Color strokeColor,
    required Color fillColor,
  }) {
    if (length < 2) return;

    final fillPath = Path();
    final topStrokePath = Path();
    final bottomStrokePath = Path();

    final dx = width / (length - 1);

    for (int i = 0; i < length; i++) {
      final idx = (head + i) % length;
      final amp = math.max(0.015, buffer[idx]) * maxHalfAmp;
      final x = i * dx;
      final yTop = centerY - amp;

      if (i == 0) {
        fillPath.moveTo(x, yTop);
        topStrokePath.moveTo(x, yTop);
      } else {
        fillPath.lineTo(x, yTop);
        topStrokePath.lineTo(x, yTop);
      }
    }

    for (int i = length - 1; i >= 0; i--) {
      final idx = (head + i) % length;
      final amp = math.max(0.015, buffer[idx]) * maxHalfAmp;
      final x = i * dx;
      final yBottom = centerY + amp;

      fillPath.lineTo(x, yBottom);
      if (i == length - 1) {
        bottomStrokePath.moveTo(x, yBottom);
      } else {
        bottomStrokePath.lineTo(x, yBottom);
      }
    }
    fillPath.close();

    final areaPaint = Paint()
      ..color = fillColor
      ..style = PaintingStyle.fill;
    canvas.drawPath(fillPath, areaPaint);

    final linePaint = Paint()
      ..color = strokeColor
      ..style = PaintingStyle.stroke
      ..strokeWidth = 1.8
      ..strokeJoin = StrokeJoin.round;
    canvas.drawPath(topStrokePath, linePaint);
    canvas.drawPath(bottomStrokePath, linePaint);
  }

  @override
  bool shouldRepaint(covariant _DualWaveformPainter oldDelegate) {
    return oldDelegate.isAiDenoise != isAiDenoise;
  }
}
