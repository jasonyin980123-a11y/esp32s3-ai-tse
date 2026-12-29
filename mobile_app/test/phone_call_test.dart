import 'dart:typed_data';

import 'package:esp32s3_ai_tse_app/main.dart';
import 'package:esp32s3_ai_tse_app/services/app_controller.dart';
import 'package:esp32s3_ai_tse_app/services/phone_call_service.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  test('PcmFramePacketizer 正確切片非對齊資料為固定 640 Bytes 封包並支援 reset', () {
    final packetizer = PcmFramePacketizer();

    final first = Uint8List.fromList(
      List<int>.generate(500, (i) => i & 0xFF),
    );
    final second = Uint8List.fromList(
      List<int>.generate(780, (i) => (500 + i) & 0xFF),
    );

    final out1 = packetizer.push(first);
    expect(out1, isEmpty);
    expect(packetizer.bufferedBytes, 500);

    final out2 = packetizer.push(second);
    expect(out2.length, 2);
    expect(out2[0].length, 640);
    expect(out2[1].length, 640);
    expect(packetizer.bufferedBytes, 0);

    // 逐位元組驗證內容連續無遺漏或錯位
    for (int i = 0; i < 640; i++) {
      expect(out2[0][i], i & 0xFF);
      expect(out2[1][i], (640 + i) & 0xFF);
    }

    // 驗證殘餘緩衝與 reset()
    final partial = packetizer.push(Uint8List(300));
    expect(partial, isEmpty);
    expect(packetizer.bufferedBytes, 300);

    packetizer.reset();
    expect(packetizer.bufferedBytes, 0);
  });

  testWidgets('主控台點擊「手機通話」可開啟 PhoneCallScreen 並正確返回',
      (WidgetTester tester) async {
    SharedPreferences.setMockInitialValues(<String, Object>{});
    final controller = AppController();
    await controller.initialize();

    await tester.pumpWidget(Esp32AiTseApp(controller: controller));
    await tester.pump(const Duration(milliseconds: 100));

    final callEntryBtn = find.text('手機通話');
    expect(callEntryBtn, findsOneWidget);

    await tester.tap(callEntryBtn);
    await tester.pumpAndSettle();

    expect(find.text('手機通話模式（方案 A）'), findsOneWidget);
    expect(find.text('房間代碼'), findsOneWidget);
    final roomField = tester.widget<TextField>(
      find.widgetWithText(TextField, '房間代碼'),
    );
    expect(roomField.controller?.text, 'room1');
    expect(find.text('純收聽模式（免開麥克風）'), findsOneWidget);
    final listenOnlySwitch = find.widgetWithText(
      SwitchListTile,
      '純收聽模式（免開麥克風）',
    );
    await tester.ensureVisible(listenOnlySwitch);
    expect(tester.widget<SwitchListTile>(listenOnlySwitch).value, isFalse);
    await tester.tap(listenOnlySwitch);
    await tester.pump();
    expect(tester.widget<SwitchListTile>(listenOnlySwitch).value, isTrue);
    expect(find.text('加入通話房間'), findsOneWidget);

    // 返回主控台（主控台含持續 60fps 波形動畫，改用固定時間 pump）
    await tester.pageBack();
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 500));
    expect(find.text('『聲』臨其『靜』'), findsOneWidget);

    await tester.pumpWidget(const SizedBox.shrink());
    controller.dispose();
  });
}
