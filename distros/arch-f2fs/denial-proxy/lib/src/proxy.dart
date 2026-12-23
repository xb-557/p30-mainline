import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:denial_flutter_sdk/plugin_settings.dart';
import 'package:denial_flutter_sdk/settings.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

const proxyModeOption = ChoiceOption('denial_proxy.mode', initial: 'none');
const proxyHostOption = TextOption('denial_proxy.host', initial: '');
const proxyPortOption = TextOption('denial_proxy.port', initial: '8080');
const proxyBypassOption = TextOption(
  'denial_proxy.bypass',
  initial: 'localhost,127.0.0.1,::1,192.168.0.0/16,10.0.0.0/8,172.16.0.0/12',
);
const proxyPacOption = TextOption('denial_proxy.pac', initial: '');

const proxyModeChoices = <String, String>{
  'none': '关闭',
  'manual': '手动',
  'pac': '自动配置（PAC）',
};

const _proxyEnvNames = <String>[
  'HTTP_PROXY',
  'HTTPS_PROXY',
  'ALL_PROXY',
  'NO_PROXY',
  'http_proxy',
  'https_proxy',
  'all_proxy',
  'no_proxy',
  'auto_proxy',
];

class _Marker {
  const _Marker({this.mode, this.env = const {}});

  final String? mode;
  final Map<String, String> env;
}

@immutable
class ProxyStatus {
  const ProxyStatus({
    this.mode = 'none',
    this.host = '',
    this.portText = '8080',
    this.port,
    this.bypass = const [],
    this.pacUrl = '',
    this.busy = false,
    this.error,
  });

  final String mode;
  final String host;
  final String portText;
  final int? port;
  final List<String> bypass;
  final String pacUrl;
  final bool busy;
  final String? error;

  bool get active => mode != 'none' && error == null;
  bool get isManual => mode == 'manual';
  bool get isPac => mode == 'pac';

  String get endpoint {
    if (host.isEmpty) return '';
    return port == null ? host : '$host:$port';
  }

  String get summary {
    if (error != null) return error!;
    return switch (mode) {
      'manual' => host.isEmpty ? '未配置代理主机' : '手动 · $endpoint',
      'pac' => pacUrl.isEmpty ? '未配置 PAC 地址' : 'PAC · $pacUrl',
      _ => '未开启',
    };
  }
}

@immutable
class _ProxyConfig {
  const _ProxyConfig({
    required this.mode,
    required this.host,
    required this.portText,
    required this.bypass,
    required this.pacUrl,
  });

  final String mode;
  final String host;
  final String portText;
  final List<String> bypass;
  final String pacUrl;

  @override
  bool operator ==(Object other) =>
      other is _ProxyConfig &&
      other.mode == mode &&
      other.host == host &&
      other.portText == portText &&
      listEquals(other.bypass, bypass) &&
      other.pacUrl == pacUrl;

  @override
  int get hashCode =>
      Object.hash(mode, host, portText, pacUrl, Object.hashAll(bypass));
}

final proxyStatusProvider = NotifierProvider<ProxyController, ProxyStatus>(
  ProxyController.new,
);

final class ProxyController extends Notifier<ProxyStatus> {
  Timer? _timer;
  bool _disposed = false;
  bool _busy = false;
  _ProxyConfig? _applied;
  String _lastActiveMode = 'manual';

  @override
  ProxyStatus build() {
    ref.listen(shellSettingsProvider, (_, _) {
      unawaited(_refresh());
    });
    _timer = Timer.periodic(const Duration(seconds: 2), (_) {
      unawaited(_refresh());
    });
    ref.onDispose(() {
      _disposed = true;
      _timer?.cancel();
    });
    unawaited(Future<void>.microtask(_refresh));
    return const ProxyStatus();
  }

  Future<void> toggle() async {
    if (_busy) return;
    final config = _configFrom(ref.read(shellSettingsProvider));
    if (config.mode == 'none') {
      ref
          .read(shellSettingsProvider.notifier)
          .setPluginOption(proxyModeOption.id, _lastActiveMode);
    } else {
      _lastActiveMode = config.mode;
      ref
          .read(shellSettingsProvider.notifier)
          .setPluginOption(proxyModeOption.id, 'none');
    }
    await _refresh();
  }

  Future<void> syncNow() async {
    if (_busy) return;
    await _refresh();
  }

  Future<void> _refresh() async {
    if (_disposed || _busy) return;
    final config = _configFrom(ref.read(shellSettingsProvider));
    if (config.mode == 'manual' || config.mode == 'pac') {
      _lastActiveMode = config.mode;
    }
    final status = _statusFrom(config);
    if (_applied == config) {
      _setState(status.copyWith(error: state.error, busy: false));
      return;
    }

    _busy = true;
    _setState(status.copyWith(busy: true, clearError: true));
    try {
      await _applyConfig(config);
      _applied = config;
      _setState(status);
    } catch (error) {
      _applied = config;
      _setState(status.copyWith(error: _describeError(error)));
    } finally {
      _busy = false;
    }
  }

  Future<void> _applyConfig(_ProxyConfig config) async {
    switch (config.mode) {
      case 'manual':
        final host = config.host;
        final port = int.tryParse(config.portText);
        if (host.isEmpty || port == null || port < 1 || port > 65535) {
          await _clearSystemProxy();
          throw const FormatException('请填写有效的代理主机和端口（1–65535）');
        }
        final ignoreHosts = _gvariantStringList(config.bypass);
        await _runChecked('gsettings', [
          'set',
          'org.gnome.system.proxy',
          'use-same-proxy',
          'true',
        ]);
        for (final schema in const [
          'org.gnome.system.proxy.http',
          'org.gnome.system.proxy.https',
          'org.gnome.system.proxy.ftp',
        ]) {
          await _runChecked('gsettings', ['set', schema, 'host', host]);
          await _runChecked('gsettings', ['set', schema, 'port', '$port']);
        }
        await _runChecked('gsettings', [
          'set',
          'org.gnome.system.proxy',
          'ignore-hosts',
          ignoreHosts,
        ]);
        await _runChecked('gsettings', [
          'set',
          'org.gnome.system.proxy',
          'mode',
          'manual',
        ]);
        final environment = _environmentValues(host, port, config.bypass);
        await _applyLaunchEnvironment(environment);
        await _writeMarker('manual', environment);
      case 'pac':
        final pacUrl = config.pacUrl;
        if (!_validPacUrl(pacUrl)) {
          await _clearSystemProxy();
          throw const FormatException('请填写有效的 PAC 地址（http/https/file）');
        }
        await _runChecked('gsettings', [
          'set',
          'org.gnome.system.proxy',
          'autoconfig-url',
          pacUrl,
        ]);
        await _runChecked('gsettings', [
          'set',
          'org.gnome.system.proxy',
          'mode',
          'auto',
        ]);
        final environment = <String, String>{'auto_proxy': pacUrl};
        await _applyLaunchEnvironment(environment);
        await _writeMarker('pac', environment);
      case 'none':
        await _clearSystemProxy();
      default:
        throw FormatException('未知代理模式：${config.mode}');
    }
  }

  Map<String, String> _environmentValues(
    String host,
    int port,
    List<String> bypass,
  ) {
    final url = _proxyUrl(host, port);
    final noProxy = bypass.join(',');
    return <String, String>{
      'HTTP_PROXY': url,
      'HTTPS_PROXY': url,
      'ALL_PROXY': url,
      'NO_PROXY': noProxy,
      'http_proxy': url,
      'https_proxy': url,
      'all_proxy': url,
      'no_proxy': noProxy,
    };
  }

  Future<void> _applyLaunchEnvironment(Map<String, String> desired) async {
    final marker = await _readMarker();
    final previous = _previousEnvironment(marker);
    final stale = <String, String>{
      for (final entry in previous.entries)
        if (!desired.containsKey(entry.key)) entry.key: entry.value,
    };
    final controller = ref.read(shellSettingsProvider.notifier);
    if (stale.isNotEmpty) {
      final current = ref
          .read(shellSettingsProvider)
          .applicationEnvironment
          .variables;
      for (final entry in stale.entries) {
        if (current[entry.key] == entry.value) {
          controller.removeApplicationEnvironmentOverride(entry.key);
        }
      }
    }
    for (final entry in desired.entries) {
      controller.setApplicationEnvironmentOverride(entry.key, entry.value);
    }
    final file = File(_envPath);
    if (desired.isEmpty) {
      await _deleteIfExists(file);
    } else {
      await file.parent.create(recursive: true);
      await file.writeAsString(
        '${desired.entries.map((entry) => '${entry.key}=${entry.value}').join('\n')}\n',
      );
    }
    if (stale.isNotEmpty) {
      final names = stale.keys.toList();
      await _runQuiet('systemctl', ['--user', 'unset-environment', ...names]);
      await _runQuiet(
        'dbus-update-activation-environment',
        names.map((name) => '$name=').toList(),
      );
    }
    if (desired.isNotEmpty) {
      await _runQuiet('systemctl', [
        '--user',
        'set-environment',
        ...desired.entries.map((entry) => '${entry.key}=${entry.value}'),
      ]);
      await _runQuiet(
        'dbus-update-activation-environment',
        desired.entries.map((entry) => '${entry.key}=${entry.value}').toList(),
      );
    }
  }

  Map<String, String> _previousEnvironment(_Marker marker) {
    if (marker.env.isNotEmpty) return marker.env;
    final config = _configFrom(ref.read(shellSettingsProvider));
    if (marker.mode == 'manual') {
      final port = int.tryParse(config.portText);
      if (config.host.isNotEmpty && port != null) {
        return _environmentValues(config.host, port, config.bypass);
      }
    } else if (marker.mode == 'pac' && _validPacUrl(config.pacUrl)) {
      return <String, String>{'auto_proxy': config.pacUrl};
    }
    return const {};
  }

  Future<void> _clearEnvironmentProxy() async {
    await _deleteIfExists(File(_envPath));
    await _runQuiet('systemctl', [
      '--user',
      'unset-environment',
      ..._proxyEnvNames,
    ]);
    await _runQuiet(
      'dbus-update-activation-environment',
      _proxyEnvNames.map((name) => '$name=').toList(),
    );
  }

  Future<void> _clearSystemProxy() async {
    Object? failure;
    final marker = File(_markerPath);
    if (await marker.exists()) {
      try {
        await _runChecked('gsettings', [
          'set',
          'org.gnome.system.proxy',
          'mode',
          'none',
        ]);
      } catch (error) {
        failure = error;
      }
      await _applyLaunchEnvironment(const {});
      await _deleteIfExists(marker);
    } else {
      await _clearEnvironmentProxy();
    }
    if (failure != null) throw failure;
  }

  Future<void> _writeMarker(
    String mode, [
    Map<String, String> env = const {},
  ]) async {
    final marker = File(_markerPath);
    await marker.parent.create(recursive: true);
    await marker.writeAsString(
      jsonEncode(<String, Object?>{
        'mode': mode,
        if (env.isNotEmpty) 'env': env,
      }),
    );
  }

  Future<_Marker> _readMarker() async {
    final marker = File(_markerPath);
    if (!await marker.exists()) return const _Marker();
    try {
      final raw = (await marker.readAsString()).trim();
      if (!raw.startsWith('{')) {
        return _Marker(mode: raw.isEmpty ? null : raw);
      }
      final decoded = jsonDecode(raw);
      if (decoded is! Map) return const _Marker();
      final env = <String, String>{};
      final rawEnv = decoded['env'];
      if (rawEnv is Map) {
        for (final entry in rawEnv.entries) {
          if (entry.key is String && entry.value is String) {
            env[entry.key as String] = entry.value as String;
          }
        }
      }
      final mode = decoded['mode'];
      return _Marker(mode: mode is String ? mode : null, env: env);
    } on Object {
      return const _Marker();
    }
  }

  Future<void> _runChecked(String executable, List<String> arguments) async {
    final result = await Process.run(
      executable,
      arguments,
    ).timeout(const Duration(seconds: 5));
    if (result.exitCode != 0) {
      throw FormatException(
        _tail('${result.stdout}\n${result.stderr}').isEmpty
            ? '$executable 执行失败'
            : _tail('${result.stdout}\n${result.stderr}'),
      );
    }
  }

  Future<void> _runQuiet(String executable, List<String> arguments) async {
    try {
      await Process.run(
        executable,
        arguments,
      ).timeout(const Duration(seconds: 3));
    } catch (_) {
      // Environment variables are a best-effort addition to GSettings.
    }
  }

  _ProxyConfig _configFrom(ShellSettings settings) {
    final bypass = proxyBypassOption
        .read(settings)
        .split(RegExp(r'[,\n]'))
        .map((item) => item.trim())
        .where((item) => item.isNotEmpty)
        .toList(growable: false);
    return _ProxyConfig(
      mode: proxyModeOption.read(settings).trim().toLowerCase(),
      host: _cleanHost(proxyHostOption.read(settings)),
      portText: proxyPortOption.read(settings).trim(),
      bypass: bypass,
      pacUrl: proxyPacOption.read(settings).trim(),
    );
  }

  ProxyStatus _statusFrom(_ProxyConfig config) {
    return ProxyStatus(
      mode: config.mode,
      host: config.host,
      portText: config.portText,
      port: int.tryParse(config.portText),
      bypass: config.bypass,
      pacUrl: config.pacUrl,
    );
  }

  String _cleanHost(String raw) {
    var host = raw.trim();
    if (host.contains('://')) {
      final parsed = Uri.tryParse(host);
      if (parsed != null && parsed.host.isNotEmpty) host = parsed.host;
    }
    while (host.endsWith('/')) {
      host = host.substring(0, host.length - 1);
    }
    return host;
  }

  bool _validPacUrl(String value) {
    final uri = Uri.tryParse(value);
    if (uri == null) return false;
    return uri.scheme == 'http' ||
        uri.scheme == 'https' ||
        uri.scheme == 'file';
  }

  String _proxyUrl(String host, int port) {
    final authority = host.contains(':') && !host.startsWith('[')
        ? '[$host]'
        : host;
    return 'http://$authority:$port';
  }

  String _gvariantStringList(List<String> items) {
    final escaped = items.map((item) {
      final value = item.replaceAll('\\', '\\\\').replaceAll("'", "\\'");
      return "'$value'";
    });
    return '[${escaped.join(', ')}]';
  }

  String _tail(String text) {
    final lines = text
        .split('\n')
        .map((line) => line.trim())
        .where((line) => line.isNotEmpty)
        .toList();
    if (lines.isEmpty) return '';
    final last = lines.last;
    return last.length > 240 ? last.substring(last.length - 240) : last;
  }

  String _describeError(Object error) {
    final text = error.toString().replaceFirst('FormatException: ', '');
    return text.length > 240 ? text.substring(text.length - 240) : text;
  }

  Future<void> _deleteIfExists(File file) async {
    try {
      if (await file.exists()) await file.delete();
    } on FileSystemException {
      // Best-effort cleanup.
    }
  }

  void _setState(ProxyStatus next) {
    if (_disposed) return;
    final current = state;
    if (current.mode == next.mode &&
        current.host == next.host &&
        current.portText == next.portText &&
        current.port == next.port &&
        listEquals(current.bypass, next.bypass) &&
        current.pacUrl == next.pacUrl &&
        current.busy == next.busy &&
        current.error == next.error) {
      return;
    }
    state = next;
  }

  String get _configDir {
    final home = Platform.environment['HOME'] ?? '/home/p30';
    return '$home/.config/denial-proxy';
  }

  String get _markerPath => '$_configDir/applied';

  String get _envPath {
    final home = Platform.environment['HOME'] ?? '/home/p30';
    return '$home/.config/environment.d/90-denial-proxy.conf';
  }
}

extension on ProxyStatus {
  ProxyStatus copyWith({bool? busy, String? error, bool clearError = false}) {
    return ProxyStatus(
      mode: mode,
      host: host,
      portText: portText,
      port: port,
      bypass: bypass,
      pacUrl: pacUrl,
      busy: busy ?? this.busy,
      error: clearError ? null : (error ?? this.error),
    );
  }
}

