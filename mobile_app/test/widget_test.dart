import 'package:esp32s3_ai_tse_app/main.dart';
import 'package:esp32s3_ai_tse_app/services/app_controller.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  testWidgets('Step 6 — 主控台畫面渲染、測試聲紋註冊與 AI 降噪切換整合測試',
      (WidgetTester tester) async {
    SharedPreferences.setMockInitialValues(<String, Object>{});
    final controller = AppController();
    await controller.initialize();

    await tester.pumpWidget(Esp32AiTseApp(controller: controller));
    await tester.pump(const Duration(milliseconds: 100));

    // 驗證標題、雙軌波形卡與初始「尚未註冊」標籤正常顯示
    expect(find.text('『聲』臨其『靜』'), findsOneWidget);
    expect(find.text('即時雙軌聲學儀表板 (60fps)'), findsOneWidget);
    expect(find.text('尚未註冊'), findsOneWidget);

    // 點擊「免麥克風：載入 6 秒測試聲紋體驗註冊」按鈕
    final sampleBtn = find.text('免麥克風：載入 6 秒測試聲紋體驗註冊');
    await tester.ensureVisible(sampleBtn);
    await tester.tap(sampleBtn);
    await tester.pump(const Duration(milliseconds: 600));

    expect(find.text('✓ 已快取 192 維聲紋'), findsOneWidget);

    // 點擊「AI 聲紋降噪」卡片切換模式
    final aiBtn = find.text('AI 聲紋降噪');
    await tester.ensureVisible(aiBtn);
    await tester.tap(aiBtn);
    await tester.pump(const Duration(milliseconds: 150));

    expect(find.text('下軌：AI 目標聲紋抽離輸出'), findsOneWidget);
    expect(find.text('目標語者相似度'), findsOneWidget);

    // 註冊後應出現「清除聲紋」按鈕，點擊後回復「尚未註冊」與 Bypass
    final clearBtn = find.text('清除聲紋');
    expect(clearBtn, findsOneWidget);
    await tester.ensureVisible(clearBtn);
    await tester.tap(clearBtn);
    await tester.pump(const Duration(milliseconds: 150));

    expect(find.text('尚未註冊'), findsOneWidget);

    // 卸載畫面並釋放計時器
    await tester.pumpWidget(const SizedBox.shrink());
    controller.dispose();
  });
}
