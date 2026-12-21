// The Flutter side of the UI tests (`uv run inv test-ui`): a trimmed copy of the
// Flet 1.1.4 desktop client with this app's native extensions, and a `tester`
// hook the integration test fills before it runs. `lib/extensions.dart` is
// written by the task from the extensions the app was built with.
import 'dart:io';

import 'package:flet/flet.dart';
import 'package:flutter/widgets.dart';

import 'extensions.dart';

Tester? tester;

void main([List<String>? args]) async {
  // No native window handshake: nothing shows a window under xvfb.
  await setupDesktop(waitUntilReadyToShow: false);
  WidgetsFlutterBinding.ensureInitialized();

  final extensions = appExtensions();
  for (final extension in extensions) {
    extension.ensureInitialized();
  }

  if (args == null || args.isEmpty) {
    throw Exception('The Flet app URL must be the first argument.');
  }
  final pageUrl = args[0];
  if (args.length > 1) {
    await (await File(args[1]).create()).writeAsString('$pid');
  }
  final assetsDir = args.length > 2 ? args[2] : '';

  runApp(FletApp(
    title: 'TextMoney',
    pageUrl: pageUrl,
    assetsDir: assetsDir,
    errorsHandler: FletAppErrorsHandler(),
    extensions: extensions,
    tester: tester,
  ));
}
