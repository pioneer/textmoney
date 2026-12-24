import 'dart:async';
import 'dart:convert';
import 'package:flet/flet.dart';
import 'package:flutter/services.dart';
import 'package:flutter_timezone/flutter_timezone.dart';
import 'package:saf_stream/saf_stream.dart';
import 'package:saf_util/saf_util.dart';
import 'package:saf_util/saf_util_platform_interface.dart';

class Extension extends FletExtension {
  @override
  FletService? createService(Control control) =>
      control.type == 'FinanceSaf' ? FinanceSafService(control: control) : null;
}

class FinanceSafService extends FletService {
  FinanceSafService({required super.control});
  final _util = SafUtil();
  final _stream = SafStream();
  static Future<void> _tail = Future<void>.value();

  // The journal name rules of app/domain/journals.py and app/domain/backups.py. The bridge
  // checks names itself rather than trusting what Python sends.
  static const _extensions = ['.beancount', '.bean'];
  static const _maxPrefixBytes = 170;
  static const _defaultJournal = 'textmoney.beancount';
  static const _storageTest = 'storage-test.beancount';
  static const _maxFilesAtOnce = 20;
  static final _unprintable = RegExp(r'[\p{Cc}\p{Cs}\p{Zl}\p{Zp}]', unicode: true);
  static final _backupName = RegExp(
    r'^.+-[0-9]{8}T[0-9]{12}Z-[a-f0-9]{32}-(pending|committed)\.beancount$',
  );

  static bool _hasJournalExtension(String name) {
    final lowered = name.toLowerCase();
    return _extensions.any(lowered.endsWith);
  }

  // A file an include names may have any extension or none; without a journal one the
  // prefix gets it, so that `2026` and `2026.beancount` keep their backups apart.
  static String _backupPrefix(String name) {
    if (!_hasJournalExtension(name)) return '$name.beancount';
    final stem = name.endsWith('.beancount')
        ? name.substring(0, name.length - '.beancount'.length)
        : name;
    return _hasJournalExtension(stem) ? name : stem;
  }

  /// A name of one file: no folders in it and no control characters.
  static bool _plainName(String name) =>
      !(name.contains('/') || name.contains('\\') || _unprintable.hasMatch(name));

  /// Whether a file an include names can be written.
  static bool _validIncludedName(String name) {
    if (name.isEmpty || name == '.' || name == '..' || !_plainName(name)) {
      return false;
    }
    return utf8.encode(_backupPrefix(name)).length <= _maxPrefixBytes;
  }

  static bool _validJournalName(String name) {
    if (!_plainName(name)) return false;
    final lowered = name.toLowerCase();
    if (!_extensions.any((end) => lowered.endsWith(end) && name.length > end.length)) {
      return false;
    }
    return utf8.encode(_backupPrefix(name)).length <= _maxPrefixBytes;
  }

  static String _journalName(dynamic args) {
    final name = (args['filename'] as String?) ?? _storageTest;
    final valid = args['included'] == true
        ? _validIncludedName(name)
        : name == _storageTest || _validJournalName(name);
    if (_backupName.hasMatch(name) || !valid) {
      throw StateError('Unsupported journal filename.');
    }
    return name;
  }

  /// The folders below the granted one that lead to a file; empty for the granted one.
  static List<String> _folders(dynamic args) {
    final raw = args['directory'];
    if (raw == null) return const [];
    final folders = List<String>.from(raw as List);
    if (folders.any(
      (part) => part.isEmpty || part == '.' || part == '..' || !_plainName(part),
    )) {
      throw StateError('Unsupported journal folder.');
    }
    return folders;
  }

  /// The folder of those names below the granted one, or null if there is none.
  Future<String?> _folder(String uri, List<String> folders) async {
    if (folders.isEmpty) return uri;
    final child = await _util.child(uri, folders);
    return child != null && child.isDir ? child.uri : null;
  }

  static RegExp _pendingName(String prefix) => RegExp(
    '^${RegExp.escape(prefix)}-[0-9]{8}T[0-9]{12}Z-[a-f0-9]{32}-pending\\.beancount\$',
  );

  /// Several included files at once. Each folder is listed only once.
  Future<List<Map<String, dynamic>>> _readFiles(String uri, List<dynamic> files) async {
    if (files.length > _maxFilesAtOnce) {
      throw StateError('Too many journal files at once.');
    }
    final listings = <String, List<SafDocumentFile>?>{};
    Future<List<SafDocumentFile>?> listing(List<String> folders) async {
      final key = folders.join('/');
      if (!listings.containsKey(key)) {
        final folder = await _folder(uri, folders);
        listings[key] = folder == null ? null : await _util.list(folder);
      }
      return listings[key];
    }

    final answers = <Map<String, dynamic>>[];
    for (final file in files) {
      final folders = _folders(file);
      final name = file['name'] as String;
      if (_backupName.hasMatch(name) || !_validIncludedName(name)) {
        throw StateError('Unsupported journal filename.');
      }
      try {
        final found = await listing(folders);
        final matches = found?.where((item) => item.name == name).toList() ?? [];
        if (matches.isEmpty) {
          answers.add({'state': 'missing'});
          continue;
        }
        if (matches.length != 1 || matches.single.isDir) {
          answers.add({'state': matches.length == 1 ? 'directory' : 'failed'});
          continue;
        }
        String? marker;
        final record = found!.where((item) => item.name == '.$name.recovery.json').toList();
        if (record.length > 1 || (record.length == 1 && record.single.isDir)) {
          answers.add({'state': 'failed'});
          continue;
        }
        if (record.length == 1) {
          marker = base64Encode(await _stream.readFileBytes(record.single.uri));
        }
        final pending = <String>[];
        if (found.any((item) => item.name == 'backups' && item.isDir)) {
          final pendingName = _pendingName(_backupPrefix(name));
          pending.addAll(
            (await listing([...folders, 'backups']) ?? [])
                .where((item) => !item.isDir && pendingName.hasMatch(item.name))
                .map((item) => item.name),
          );
          pending.sort();
        }
        answers.add({
          'state': 'ok',
          'data': base64Encode(await _stream.readFileBytes(matches.single.uri)),
          'marker': marker,
          'pending': pending,
        });
      } on PlatformException {
        // The caller names the file; provider messages can contain document URIs.
        answers.add({'state': 'failed'});
      }
    }
    return answers;
  }

  @override
  void init() {
    super.init();
    control.addInvokeMethodListener(_invoke);
  }

  @override
  void dispose() {
    control.removeInvokeMethodListener(_invoke);
    super.dispose();
  }

  Future<dynamic> _invoke(String method, dynamic args) async {
    // A Python timeout/cancellation must not let recovery race still-running I/O.
    final previous = _tail;
    final done = Completer<void>();
    _tail = done.future;
    await previous;
    try {
      return await _dispatch(method, args);
    } finally {
      done.complete();
    }
  }

  Future<dynamic> _dispatch(String method, dynamic args) async {
    try {
      return {'ok': true, 'value': await _execute(method, args)};
    } on PlatformException catch (error) {
      // Provider messages can contain document URIs. Return only a stable code.
      return {
        'ok': false,
        'error':
            'Android provider error (${error.code}). '
            'Check folder access, free space, and reselect the folder.',
      };
    } on FormatException {
      return {'ok': false, 'error': 'Invalid data received by SAF bridge.'};
    } on StateError catch (error) {
      return {'ok': false, 'error': error.message};
    }
  }

  Future<String?> _readDocument(String directory, String name) async {
    final matches = (await _util.list(
      directory,
    )).where((file) => file.name == name).toList();
    if (matches.isEmpty) return null;
    if (matches.length != 1 || matches.single.isDir) {
      throw StateError('Ambiguous storage document. Saving is blocked.');
    }
    return base64Encode(await _stream.readFileBytes(matches.single.uri));
  }

  Future<void> _record(String uri, String name, String encoded) async {
    final bytes = base64Decode(encoded);
    final existing = await _util.child(uri, [name]);
    if (existing == null) {
      final saved = await _stream.writeFileBytes(
        uri,
        name,
        'application/json',
        bytes,
        overwrite: false,
        append: false,
      );
      if (saved.fileName != name) {
        throw StateError(
          'Provider changed the recovery filename. Saving is blocked.',
        );
      }
    } else {
      if (existing.isDir) throw StateError('Recovery record is a directory.');
      await _stream.writeFileUriBytes(existing.uri, bytes, append: false);
    }
    if (await _readDocument(uri, name) != encoded) {
      throw StateError(
        'Recovery record verification failed. Saving is blocked.',
      );
    }
  }

  Future<Map<String, dynamic>> _snapshot(
    String uri,
    String target,
    String prefix,
    RegExp pendingName,
  ) async {
    final marker = await _readDocument(uri, '.$target.recovery.json');
    final directory = await _util.child(uri, ['backups']);
    final pending = <String>[];
    String? backup;
    if (directory != null) {
      if (!directory.isDir) throw StateError('Backups is not a directory.');
      pending.addAll(
        (await _util.list(directory.uri))
            .where((file) => !file.isDir && pendingName.hasMatch(file.name))
            .map((file) => file.name),
      );
      pending.sort();
      if (marker != null) {
        dynamic record;
        try {
          record = jsonDecode(utf8.decode(base64Decode(marker)));
        } on FormatException {
          // Return the damaged bytes for conservative Python recovery handling.
          record = null;
        }
        final path = record is Map ? record['backup'] : null;
        final valid = RegExp(
          '^backups/${RegExp.escape(prefix)}-[0-9]{8}T[0-9]{12}Z-[a-f0-9]{32}-(pending|committed)\\.beancount\$',
        );
        if (path is String && valid.hasMatch(path)) {
          final name = path.substring('backups/'.length);
          backup = await _readDocument(directory.uri, name);
          if (backup == null && name.contains('-pending.')) {
            backup = await _readDocument(
              directory.uri,
              name.replaceFirst('-pending.', '-committed.'),
            );
          }
        }
      }
    }
    return {
      'current': await _readDocument(uri, target),
      'marker': marker,
      'pending': pending,
      'backup': backup,
    };
  }

  /// Shared notification state: immutable files in one directory, each written
  /// by a single install, which also removes the ones it has superseded. The
  /// name starts with the phone, whose installs are the only ones to read it.
  Future<dynamic> _notifications(
    String uri,
    String target,
    String method,
    dynamic args,
  ) async {
    // Two journals of one folder keep what they share apart; the usual one stays where it was.
    final directoryName = target == _defaultJournal || target == _storageTest
        ? 'textmoney-phone-notifications'
        : 'textmoney-phone-notifications-${_backupPrefix(target)}';
    const maxFile = 8388608;
    const maxFiles = 256;
    final validName = RegExp(r'^[a-f0-9]{16}-[a-f0-9]{16}-[0-9]{8}\.json$');
    var directory = await _util.child(uri, [directoryName]);
    if (directory != null && !directory.isDir) {
      throw StateError('Shared notification storage is not a directory.');
    }
    if (method == 'notifications_list') {
      if (directory == null) return <String>[];
      final names = (await _util.list(directory.uri))
          .map((file) => file.name)
          .where((name) => !name.startsWith('.') && !name.endsWith('.tmp'))
          .toList();
      if (names.length > maxFiles) {
        throw StateError('Too many shared notification files.');
      }
      return names;
    }
    final name = args['name'] as String;
    if (!validName.hasMatch(name)) {
      throw StateError('Invalid shared notification filename.');
    }
    if (method == 'notifications_create') {
      final encoded = args['data'] as String;
      if (encoded.length > (maxFile + 2) ~/ 3 * 4) {
        throw StateError('Shared notification file is too large.');
      }
      final bytes = base64Decode(encoded);
      if (bytes.length > maxFile) {
        throw StateError('Shared notification file is too large.');
      }
      directory ??= await _util.mkdirp(uri, [directoryName]);
      final existing = await _readDocument(directory.uri, name);
      if (existing != null && existing != encoded) {
        throw StateError('A shared notification file already differs.');
      }
      if (existing == null) {
        final saved = await _stream.writeFileBytes(
          directory.uri,
          name,
          'application/json',
          bytes,
          overwrite: false,
          append: false,
        );
        if (saved.fileName != name) {
          throw StateError('Provider changed the shared notification filename.');
        }
      }
      if (await _readDocument(directory.uri, name) != encoded) {
        throw StateError('Shared notification write verification failed.');
      }
      return true;
    }
    final matches = directory == null
        ? []
        : (await _util.list(
            directory.uri,
          )).where((file) => file.name == name).toList();
    if (method == 'notifications_read') {
      if (matches.length != 1 || matches.single.isDir) {
        throw StateError('Shared notification file is missing or ambiguous.');
      }
      final file = matches.single;
      if (file.length < 0 || file.length > maxFile) {
        throw StateError('Shared notification file is too large.');
      }
      return base64Encode(await _stream.readFileBytes(file.uri));
    }
    if (method == 'notifications_delete') {
      for (final file in matches) {
        if (file.isDir) {
          throw StateError('Shared notification file is a directory.');
        }
        await _util.delete(file.uri, false);
      }
      return true;
    }
    throw StateError('Unsupported SAF operation.');
  }

  Future<dynamic> _execute(String method, dynamic args) async {
    if (method == 'timezone') {
      return (await FlutterTimezone.getLocalTimezone()).identifier;
    }
    if (method == 'select') {
      final folder = await _util.pickDirectory(
        writePermission: true,
        persistablePermission: true,
      );
      return folder?.uri;
    }
    final uri = args['uri'] as String;
    final permitted = await _util.hasPersistedPermission(
      uri,
      checkRead: true,
      checkWrite: true,
    );
    if (method == 'status') return permitted;
    if (method == 'locate') {
      // Answered before the grant check: a moved folder loses its grant.
      if (!permitted || await _util.stat(uri, true) == null) return 'no_folder';
      final file = await _util.child(uri, [_journalName(args)]);
      return file == null ? 'no_file' : 'found';
    }
    if (!permitted) {
      throw StateError(
        'Persistent read/write grant missing. Select Folder again.',
      );
    }
    if (method == 'name') {
      return (await _util.stat(uri, true))?.name;
    }
    if (method == 'list_journals') {
      return (await _util.list(uri))
          .where((file) => !file.isDir && _hasJournalExtension(file.name))
          .map((file) => file.name)
          .toList()
        ..sort();
    }
    final target = _journalName(args);
    final prefix = _backupPrefix(target);
    if (target != _storageTest) {
      if (await _util.child(uri, ['.textmoney-migration-incomplete']) != null) {
        throw StateError('Incomplete migration. Review the migration output before opening.');
      }
    }
    if (method == 'icons_read' || method == 'icons_create' ||
        method == 'settings_read' || method == 'settings_create' ||
        method == 'budget_order_read' || method == 'budget_order_create') {
      final budgetOrder = method.startsWith('budget_order_');
      final settings = method.startsWith('settings_') || budgetOrder;
      final create = method.endsWith('_create');
      final directoryName = budgetOrder ? 'textmoney-budget-order'
          : settings ? 'textmoney-settings' : 'textmoney-icons';
      final maxRecord = settings ? 65536 : 393216;
      final maxTotal = settings ? 4194304 : 16777216;
      var directory = await _util.child(uri, [directoryName]);
      if (directory != null && !directory.isDir) {
        throw StateError('Icon storage is not a directory.');
      }
      if (create && directory == null) {
        directory = await _util.mkdirp(uri, [directoryName]);
      }
      if (directory == null) return <String, String>{};
      final validName = RegExp(r'^[a-f0-9]{64}\.json$');
      if (create) {
        final name = args['name'] as String;
        final encoded = args['data'] as String;
        if (!validName.hasMatch(name) || encoded.length > (maxRecord + 2) ~/ 3 * 4) {
          throw StateError('Invalid icon record.');
        }
        final bytes = base64Decode(encoded);
        if (bytes.length > maxRecord) throw StateError('Sidecar record is too large.');
        final existing = await _readDocument(directory.uri, name);
        if (existing != null && existing != encoded) {
          throw StateError('Icon record differs. Reload before retrying.');
        }
        if (existing == null) {
          final saved = await _stream.writeFileBytes(
            directory.uri, name, 'application/json', bytes,
            overwrite: false, append: false,
          );
          if (saved.fileName != name) {
            throw StateError('Provider changed the icon filename.');
          }
        }
        if (await _readDocument(directory.uri, name) != encoded) {
          throw StateError('Icon write verification failed. Reload before retrying.');
        }
        return true;
      }
      final files = await _util.list(directory.uri);
      if (files.length > 4096) throw StateError('Too many icon records.');
      final records = <String, String>{};
      var total = 0;
      for (final file in files) {
        if (file.name.endsWith('.tmp')) continue;
        if (file.isDir || !validName.hasMatch(file.name) || records.containsKey(file.name)) {
          throw StateError('Invalid or duplicate icon record. Check synced copies.');
        }
        if (file.length < 0 || file.length > maxRecord) {
          throw StateError('Icon record is too large or has unknown size.');
        }
        final bytes = await _stream.readFileBytes(file.uri);
        total += bytes.length;
        if (bytes.length > maxRecord || total > maxTotal) {
          throw StateError('Icon storage exceeds its size limit.');
        }
        records[file.name] = base64Encode(bytes);
      }
      return records;
    }
    if (method.startsWith('notifications_')) {
      return _notifications(uri, target, method, args);
    }
    if (method == 'read_files') {
      return _readFiles(uri, args['files'] as List);
    }
    final folder = await _folder(uri, _folders(args));
    if (method == 'list_directory') {
      if (folder == null) return null;
      return (await _util.list(folder))
          .map(
            (file) => {
              'name': file.name,
              'isDir': file.isDir,
              'length': file.length,
              'lastModified': file.lastModified,
            },
          )
          .toList();
    }
    if (folder == null) {
      throw StateError('A folder of the journal is missing. Reload and review.');
    }
    final pendingName = _pendingName(prefix);
    final committedName = RegExp(
      '^${RegExp.escape(prefix)}-[0-9]{8}T[0-9]{12}Z-[a-f0-9]{32}-committed\\.beancount\$',
    );
    if (method == 'list_siblings') {
      final names =
          (await _util.list(folder))
              .where(
                (file) =>
                    !file.isDir &&
                    file.name != target &&
                    _hasJournalExtension(file.name),
              )
              .map((file) => file.name)
              .toList()
            ..sort();
      return names;
    }
    if (method == 'recovery') {
      return _snapshot(folder, target, prefix, pendingName);
    }
    if (method == 'finish_write' || method == 'accept_recovery') {
      final snapshot = await _snapshot(folder, target, prefix, pendingName);
      final encoded = args['record'] as String;
      final record =
          jsonDecode(utf8.decode(base64Decode(encoded)))
              as Map<String, dynamic>;
      if (method == 'finish_write') {
        if (snapshot['marker'] != encoded ||
            snapshot['current'] != args['data']) {
          throw StateError(
            'Journal or recovery record changed. Save outcome is uncertain.',
          );
        }
        final completed =
            jsonDecode(utf8.decode(base64Decode(args['completed'] as String)))
                as Map<String, dynamic>;
        if (completed['phase'] != 'complete' ||
            jsonEncode(completed['pending']) !=
                jsonEncode(snapshot['pending'])) {
          throw StateError(
            'Pending recovery copies changed. Saving is blocked.',
          );
        }
      } else {
        if (snapshot['marker'] != args['marker'] ||
            snapshot['current'] != args['current']) {
          throw StateError(
            'Journal changed during recovery. Reload and review again.',
          );
        }
        final backup = record['backup'] as String;
        final name = backup.startsWith('backups/') ? backup.substring(8) : '';
        if (!pendingName.hasMatch(name) || record['phase'] != 'resolved') {
          throw StateError('Invalid recovery confirmation.');
        }
        final directory = await _util.child(folder, ['backups']);
        if (directory == null ||
            await _readDocument(directory.uri, name) != args['current']) {
          throw StateError('Recovery snapshot backup could not be verified.');
        }
        final pending = List<String>.from(snapshot['pending'] as List)
          ..remove(name);
        if (jsonEncode(pending) != jsonEncode(args['pending'])) {
          throw StateError(
            'Recovery backups changed. Reload and review again.',
          );
        }
        if (jsonEncode(record['pending']) != jsonEncode(snapshot['pending'])) {
          throw StateError(
            'Recovery acknowledgment does not match pending copies.',
          );
        }
        if (snapshot['marker'] != null) {
          final archive = args['archive'] as String;
          if (!RegExp(
                '^${RegExp.escape(prefix)}-[0-9]{8}T[0-9]{12}Z-[a-f0-9]{32}-pending-recovery\\.json\$',
              ).hasMatch(archive) ||
              await _util.child(directory.uri, [archive]) != null) {
            throw StateError('Invalid recovery archive name.');
          }
          await _record(directory.uri, archive, snapshot['marker'] as String);
        }
        if (await _readDocument(folder, target) != args['current'] ||
            await _readDocument(folder, '.$target.recovery.json') !=
                args['marker']) {
          throw StateError(
            'Journal changed during recovery. No journal was overwritten.',
          );
        }
      }
      await _record(
        folder,
        '.$target.recovery.json',
        method == 'finish_write' ? args['completed'] as String : encoded,
      );
      return null;
    }
    if (method == 'read') {
      final file = await _util.child(folder, [target]);
      if (file == null) return null;
      if (file.isDir) throw StateError('Selected journal is a directory.');
      return base64Encode(await _stream.readFileBytes(file.uri));
    }
    if (method == 'backup') {
      final name = args['name'] as String;
      if (!pendingName.hasMatch(name)) {
        throw StateError('Invalid backup name.');
      }
      final directory = await _util.mkdirp(folder, ['backups']);
      if (await _util.child(directory.uri, [name]) != null) {
        throw StateError('Backup name already exists; retry.');
      }
      final bytes = base64Decode(args['data'] as String);
      final saved = await _stream.writeFileBytes(
        directory.uri,
        name,
        'application/octet-stream',
        bytes,
        overwrite: false,
        append: false,
      );
      if (saved.fileName != name ||
          base64Encode(await _stream.readFileBytes(saved.uri.toString())) !=
              base64Encode(bytes)) {
        throw StateError(
          'Backup verification failed; original was not written.',
        );
      }
      return 'backups/$name';
    }
    if (method == 'commit_backup' ||
        method == 'list_backups' ||
        method == 'delete_backup') {
      final directory = await _util.child(folder, ['backups']);
      if (directory == null) {
        if (method == 'list_backups') return <Map<String, dynamic>>[];
        throw StateError('Backups folder disappeared. Review recovery copies.');
      }
      if (!directory.isDir) throw StateError('Backups is not a directory.');
      if (method == 'list_backups') {
        final files = await _util.list(directory.uri);
        return files
            .where((file) => !file.isDir && committedName.hasMatch(file.name))
            .map((file) => {'name': file.name, 'size': file.length})
            .toList();
      }
      final name = args['name'] as String;
      final valid = method == 'commit_backup'
          ? pendingName.hasMatch(name)
          : committedName.hasMatch(name);
      if (!valid) throw StateError('Unrecognized backup name.');
      final file = await _util.child(directory.uri, [name]);
      if (file == null || file.isDir) {
        throw StateError('Backup changed during cleanup. Review and retry.');
      }
      if (method == 'commit_backup') {
        final newName = name.replaceFirst('-pending.', '-committed.');
        if (await _util.child(directory.uri, [newName]) != null) {
          throw StateError(
            'Finalized backup already exists. Recovery copy retained.',
          );
        }
        final renamed = await _util.rename(file.uri, false, newName);
        if (renamed.name != newName) {
          throw StateError(
            'Provider changed the backup filename. Inspect recovery copies.',
          );
        }
        return 'backups/$newName';
      }
      if (file.length < 0 || file.length != args['size']) {
        throw StateError(
          'Backup size changed during cleanup. Review and retry.',
        );
      }
      await _util.delete(file.uri, false);
      if (await _util.child(directory.uri, [name]) != null) {
        throw StateError(
          'Provider did not remove the old backup. Review and retry.',
        );
      }
      return true;
    }
    if (method == 'write') {
      final snapshot = await _snapshot(folder, target, prefix, pendingName);
      if (snapshot['marker'] != args['marker'] ||
          snapshot['current'] != args['previous']) {
        throw StateError('Journal changed before saving. Reload and review.');
      }
      final encoded = args['record'] as String;
      final record =
          jsonDecode(utf8.decode(base64Decode(encoded)))
              as Map<String, dynamic>;
      if (record['phase'] != 'prepared' || record['version'] != 1) {
        throw StateError('Invalid prepared save record.');
      }
      if (args['previous'] != null) {
        final backup = record['backup'];
        final name = backup is String && backup.startsWith('backups/')
            ? backup.substring(8)
            : '';
        final directory = await _util.child(folder, ['backups']);
        if (!pendingName.hasMatch(name) ||
            directory == null ||
            await _readDocument(directory.uri, name) != args['previous']) {
          throw StateError('Pre-write recovery backup is missing or corrupt.');
        }
      }
      await _record(folder, '.$target.recovery.json', encoded);
      if (await _readDocument(folder, target) != args['previous']) {
        throw StateError(
          'Journal changed after recovery preparation. Saving is blocked.',
        );
      }
      final bytes = base64Decode(args['data'] as String);
      final file = await _util.child(folder, [target]);
      if (file != null) {
        if (file.isDir) throw StateError('Selected journal is a directory.');
        await _stream.writeFileUriBytes(file.uri, bytes, append: false);
      } else {
        final saved = await _stream.writeFileBytes(
          folder,
          target,
          'application/octet-stream',
          bytes,
          overwrite: false,
          append: false,
        );
        if (saved.fileName != target) {
          throw StateError(
            'Provider changed the filename. Inspect the test folder.',
          );
        }
      }
      if (await _readDocument(folder, target) != args['data']) {
        throw StateError(
          'Journal read-back differs. Save outcome is uncertain.',
        );
      }
      return null;
    }
    throw StateError('Unsupported SAF operation.');
  }
}
