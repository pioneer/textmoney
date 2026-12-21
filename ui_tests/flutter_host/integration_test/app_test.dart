import 'package:flet_integration_test/flet_integration_test.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:textmoney_ui_host/main.dart' as app;

void main() => runFletHostTest(
      appMain: app.main,
      assignTester: (t) {
        app.tester = t;
        // The integration test binding leaves text input to the real platform, and
        // typing then only works through a shortcut that debug builds alone have.
        // The host is a profile build (a debug build asserts on a layout the shipped
        // release client accepts), so it simulates the keyboard like a widget test.
        TestWidgetsFlutterBinding.instance.testTextInput.register();
      },
    );
