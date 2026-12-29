import 'package:material_ui/material_ui.dart';

import '../../core/constants.dart';
import '../../services/audio_recorder_service.dart';

/// 5~10 秒 16kHz 單聲道 WAV 聲紋錄製與上傳卡片
class EnrollmentCard extends StatelessWidget {
  const EnrollmentCard({
    super.key,
    required this.isEnrolled,
    required this.isRecording,
    required this.isUploading,
    required this.permanentlyDeniedMic,
    required this.progress,
    required this.onStartRecord,
    required this.onStopRecord,
    required this.onUseSyntheticSample,
    required this.onOpenSettings,
    this.onClearVoiceprint,
  });

  final bool isEnrolled;
  final bool isRecording;
  final bool isUploading;
  final bool permanentlyDeniedMic;
  final RecordingProgress progress;
  final VoidCallback onStartRecord;
  final VoidCallback onStopRecord;
  final VoidCallback onUseSyntheticSample;
  final VoidCallback onOpenSettings;
  final VoidCallback? onClearVoiceprint;

  @override
  Widget build(BuildContext context) {
    final sec = progress.elapsedSeconds;
    final ratio = (sec / AppConstants.maxEnrollSeconds).clamp(0.0, 1.0);
    final reachedMin = progress.reachedMinimum;

    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: const Color(0xFF131B2E),
        borderRadius: BorderRadius.circular(18),
        border: Border.all(
          color: isEnrolled
              ? const Color(0xFF10B981).withValues(alpha: 0.4)
              : const Color(0xFF26334D),
        ),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: <Widget>[
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: <Widget>[
              const Row(
                children: <Widget>[
                  Icon(
                    Icons.record_voice_over_rounded,
                    color: Color(0xFF38BDF8),
                    size: 20,
                  ),
                  SizedBox(width: 8),
                  Text(
                    '步驟 1：註冊個人目標聲紋',
                    style: TextStyle(
                      color: Colors.white,
                      fontSize: 15,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                ],
              ),
              Container(
                padding:
                    const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                decoration: BoxDecoration(
                  color: isEnrolled
                      ? const Color(0xFF10B981).withValues(alpha: 0.16)
                      : const Color(0xFFF59E0B).withValues(alpha: 0.15),
                  borderRadius: BorderRadius.circular(20),
                ),
                child: Text(
                  isEnrolled ? '✓ 已快取 192 維聲紋' : '尚未註冊',
                  style: TextStyle(
                    color: isEnrolled
                        ? const Color(0xFF10B981)
                        : const Color(0xFFFBBF24),
                    fontSize: 12,
                    fontWeight: FontWeight.w700,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 12),

          // 朗讀提示詞框
          Container(
            padding: const EdgeInsets.all(12),
            decoration: BoxDecoration(
              color: const Color(0xFF0B101E),
              borderRadius: BorderRadius.circular(12),
              border: Border.all(color: const Color(0xFF1E293B)),
            ),
            child: const Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                Text(
                  '建議朗讀提示句（16kHz / 16-bit / 單聲道 WAV）：',
                  style: TextStyle(color: Color(0xFF94A3B8), fontSize: 11),
                ),
                SizedBox(height: 4),
                Text(
                  '「你好，我是目標說話者，現在正在錄製個人聲紋特徵，請幫我過濾周圍的背景噪音與旁人對話。」',
                  style: TextStyle(
                    color: Color(0xFFE2E8F0),
                    fontSize: 13.5,
                    height: 1.45,
                  ),
                ),
              ],
            ),
          ),

          if (isRecording) ...<Widget>[
            const SizedBox(height: 14),
            Row(
              mainAxisAlignment: MainAxisAlignment.spaceBetween,
              children: <Widget>[
                Text(
                  reachedMin
                      ? '已達最低 5 秒門檻，可隨時點擊完成！'
                      : '請持續朗讀至少 5 秒...',
                  style: TextStyle(
                    color: reachedMin
                        ? const Color(0xFF10B981)
                        : const Color(0xFFFBBF24),
                    fontSize: 12,
                    fontWeight: FontWeight.w600,
                  ),
                ),
                Text(
                  '${sec.toStringAsFixed(1)} / ${AppConstants.maxEnrollSeconds}.0 秒',
                  style: const TextStyle(
                    color: Colors.white,
                    fontSize: 13,
                    fontWeight: FontWeight.w700,
                    fontFeatures: <FontFeature>[FontFeature.tabularFigures()],
                  ),
                ),
              ],
            ),
            const SizedBox(height: 6),
            ClipRRect(
              borderRadius: BorderRadius.circular(6),
              child: LinearProgressIndicator(
                value: ratio,
                minHeight: 8,
                backgroundColor: const Color(0xFF1E293B),
                valueColor: AlwaysStoppedAnimation<Color>(
                  reachedMin
                      ? const Color(0xFF10B981)
                      : const Color(0xFFF59E0B),
                ),
              ),
            ),
            const SizedBox(height: 8),
            Row(
              children: <Widget>[
                const Icon(
                  Icons.mic_rounded,
                  color: Color(0xFFEF4444),
                  size: 16,
                ),
                const SizedBox(width: 6),
                const Text(
                  '收音音量',
                  style: TextStyle(color: Color(0xFF94A3B8), fontSize: 11),
                ),
                const SizedBox(width: 8),
                Expanded(
                  child: ClipRRect(
                    borderRadius: BorderRadius.circular(4),
                    child: LinearProgressIndicator(
                      value: progress.normalizedLevel,
                      minHeight: 5,
                      backgroundColor: const Color(0xFF1E293B),
                      valueColor: const AlwaysStoppedAnimation<Color>(
                        Color(0xFF38BDF8),
                      ),
                    ),
                  ),
                ),
              ],
            ),
          ],

          const SizedBox(height: 14),

          // 主錄音按鈕
          SizedBox(
            height: 46,
            child: FilledButton.icon(
              style: FilledButton.styleFrom(
                backgroundColor: isRecording
                    ? (reachedMin
                        ? const Color(0xFF10B981)
                        : const Color(0xFFEF4444))
                    : const Color(0xFF0284C7),
                foregroundColor: Colors.white,
                shape: RoundedRectangleBorder(
                  borderRadius: BorderRadius.circular(12),
                ),
              ),
              onPressed: isUploading
                  ? null
                  : (isRecording ? onStopRecord : onStartRecord),
              icon: isUploading
                  ? const SizedBox(
                      width: 18,
                      height: 18,
                      child: CircularProgressIndicator(
                        strokeWidth: 2.2,
                        color: Colors.white,
                      ),
                    )
                  : Icon(
                      isRecording
                          ? Icons.stop_circle_rounded
                          : Icons.mic_none_rounded,
                    ),
              label: Text(
                isUploading
                    ? '正在上傳 WAV 並抽取 ECAPA-TDNN 向量...'
                    : (isRecording
                        ? (reachedMin
                            ? '完成錄音並上傳註冊 (${sec.toStringAsFixed(1)}s)'
                            : '停止錄音 (未滿 5 秒將重錄)')
                        : (isEnrolled
                            ? '重新錄製個人聲紋 (5～10 秒)'
                            : '開始錄製個人聲紋 (5～10 秒)')),
                style: const TextStyle(
                  fontSize: 14,
                  fontWeight: FontWeight.w700,
                ),
              ),
            ),
          ),

          const SizedBox(height: 6),
          Wrap(
            alignment: WrapAlignment.spaceBetween,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: <Widget>[
              TextButton.icon(
                onPressed: (isRecording || isUploading)
                    ? null
                    : onUseSyntheticSample,
                icon: const Icon(Icons.science_outlined, size: 16),
                label: const Text(
                  '免麥克風：載入 6 秒測試聲紋體驗註冊',
                  style: TextStyle(fontSize: 12),
                ),
              ),
              if (isEnrolled &&
                  !isRecording &&
                  !isUploading &&
                  onClearVoiceprint != null)
                TextButton.icon(
                  onPressed: onClearVoiceprint,
                  icon: const Icon(
                    Icons.delete_outline_rounded,
                    size: 16,
                    color: Color(0xFFFCA5A5),
                  ),
                  label: const Text(
                    '清除聲紋',
                    style: TextStyle(color: Color(0xFFFCA5A5), fontSize: 12),
                  ),
                ),
              if (permanentlyDeniedMic)
                TextButton.icon(
                  onPressed: onOpenSettings,
                  icon: const Icon(Icons.settings_rounded, size: 16),
                  label: const Text(
                    '開啟系統權限設定',
                    style: TextStyle(color: Color(0xFFFBBF24), fontSize: 12),
                  ),
                ),
            ],
          ),
        ],
      ),
    );
  }
}
