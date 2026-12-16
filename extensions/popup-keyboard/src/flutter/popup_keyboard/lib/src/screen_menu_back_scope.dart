import 'dart:async';

import 'package:flet/flet.dart' show Control;
import 'package:flutter/services.dart';
import 'package:flutter/widgets.dart';

import 'popup_menu_back_scope.dart';

class ScreenMenuBackScope extends StatefulWidget {
  const ScreenMenuBackScope({
    super.key,
    required this.control,
    required this.enabled,
    required this.child,
  });

  final Control control;
  final bool enabled;
  final Widget child;

  @override
  State<ScreenMenuBackScope> createState() => _ScreenMenuBackScopeState();
}

class _ScreenMenuBackScopeState extends State<ScreenMenuBackScope> {
  ModalRoute<dynamic>? _route;
  LocalHistoryEntry? _entry;
  Completer<bool>? _backCompleter;
  bool _dispatching = false;

  @override
  void initState() {
    super.initState();
    widget.control.addInvokeMethodListener(_invokeMethod);
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    final route = ModalRoute.of(context);
    if (route != _route) {
      _removeEntry();
      _route = route;
      _ensureEntry();
    }
  }

  @override
  void didUpdateWidget(ScreenMenuBackScope oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (widget.enabled != oldWidget.enabled) {
      if (widget.enabled) {
        _ensureEntry();
      } else {
        _removeEntry();
      }
    }
  }

  @override
  void dispose() {
    widget.control.removeInvokeMethodListener(_invokeMethod);
    final pending = _backCompleter;
    _backCompleter = null;
    if (pending != null && !pending.isCompleted) pending.complete(false);
    _removeEntry();
    super.dispose();
  }

  Future<dynamic> _invokeMethod(String name, dynamic args) async {
    if (name == 'confirm_pop') {
      final completer = _backCompleter;
      if (completer != null && !completer.isCompleted) {
        completer.complete(args['should_pop'] == true);
      }
    }
    return null;
  }

  void _ensureEntry() {
    if (!widget.enabled || _entry != null || _dispatching) return;
    final route = _route;
    if (route == null || !route.isActive) return;
    late final LocalHistoryEntry entry;
    entry = LocalHistoryEntry(
      onRemove: () {
        if (_entry != entry) return;
        _entry = null;
        _handleBack();
      },
    );
    _entry = entry;
    route.addLocalHistoryEntry(entry);
  }

  void _removeEntry() {
    final entry = _entry;
    if (entry == null) return;
    _entry = null;
    entry.remove();
  }

  Future<void> _handleBack() async {
    final menu = openDropdownMenu(context);
    if (menu != null) {
      menu.close();
    } else if (widget.control.hasEventHandler('back')) {
      _dispatching = true;
      final completer = Completer<bool>();
      _backCompleter = completer;
      widget.control.triggerEvent('back');
      final shouldPop = await completer.future.timeout(
        const Duration(minutes: 5),
        onTimeout: () => false,
      );
      if (_backCompleter == completer) _backCompleter = null;
      _dispatching = false;
      if (mounted && shouldPop) {
        SystemNavigator.pop();
      }
    }
    if (!mounted) return;
    unawaited(
      Future<void>.microtask(() {
        if (mounted) _ensureEntry();
      }),
    );
  }

  @override
  Widget build(BuildContext context) => widget.child;
}
