import 'package:flet/flet.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:provider/provider.dart';

void main() {
  testWidgets('notification app rows select on tap and scroll on drag', (
    tester,
  ) async {
    tester.view.devicePixelRatio = 1;
    tester.view.physicalSize = const Size(390, 740);
    addTearDown(tester.view.reset);
    final backend = FletBackend(
      pageUri: Uri(),
      assetsDir: '',
      multiView: false,
      extensions: [],
    );
    addTearDown(backend.dispose);
    final dialog = Control.fromMap(
      {
        '_c': 'AlertDialog',
        '_i': 2,
        'open': true,
        'modal': true,
        'scrollable': true,
        'title': 'Apps to monitor',
        'inset_padding': {'left': 16, 'right': 16, 'top': 24, 'bottom': 24},
        'actions': [
          {'_c': 'TextButton', '_i': 3, 'content': 'Done', 'on_click': true},
        ],
        'content': {
          '_c': 'Column',
          '_i': 4,
          'width': 420,
          'controls': [
            {'_c': 'TextField', '_i': 5, 'label': 'Search installed apps'},
            {
              '_c': 'Column',
              '_i': 6,
              'spacing': 0,
              'controls': [
                for (var index = 0; index < 20; index++)
                  {
                    '_c': 'MergeSemantics',
                    '_i': 10 + index * 3,
                    'content': {
                      '_c': 'ListTile',
                      '_i': 11 + index * 3,
                      'title': 'Bank $index',
                      'subtitle': 'example.bank.$index',
                      'toggle_inputs': true,
                      'leading': {
                        '_c': 'Checkbox',
                        '_i': 12 + index * 3,
                        'value': false,
                        'on_change': true,
                      },
                    },
                  },
              ],
            },
          ],
        },
      },
      backend,
      parent: backend.page,
    );
    await tester.pumpWidget(
      ChangeNotifierProvider.value(
        value: backend,
        child: MaterialApp(
          theme: ThemeData(platform: TargetPlatform.android),
          home: Scaffold(body: ControlWidget(control: dialog)),
        ),
      ),
    );
    await tester.pumpAndSettle();

    final tile = find.widgetWithText(ListTile, 'Bank 0');
    final checkbox = find.descendant(of: tile, matching: find.byType(Checkbox));
    final ink = find.descendant(of: tile, matching: find.byType(InkWell));
    expect(tester.widget<InkWell>(ink).onTap, isNotNull);
    await tester.tap(find.text('Bank 0'));
    await tester.pumpAndSettle();
    expect(tester.widget<Checkbox>(checkbox).value, isTrue);

    final scroll = tester.state<ScrollableState>(find.byType(Scrollable).first);
    await tester.drag(find.text('Bank 0'), const Offset(0, -160));
    await tester.pumpAndSettle();
    expect(scroll.position.pixels, greaterThan(0));
    expect(tester.widget<Checkbox>(checkbox).value, isTrue);

    tester.view.physicalSize = const Size(844, 390);
    tester.view.viewInsets = const FakeViewPadding(bottom: 180);
    await tester.pumpAndSettle();
    expect(find.text('Done').hitTestable(), findsOneWidget);
    expect(tester.takeException(), isNull);

    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    expect(dialog.getBool('open'), isFalse);
  });
}
