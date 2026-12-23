@Plugin()
library;

import 'dart:async';

import 'package:denial_flutter_sdk/dashboard.dart';
import 'package:denial_flutter_sdk/plugin_settings.dart';
import 'package:denial_flutter_sdk/status_bar.dart';
import 'package:denial_flutter_sdk/theme.dart';
import 'package:denial_sdk/composition.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:material_ui/material_ui.dart';

import 'src/proxy.dart';

@Provides(ShellSettingsPage)
final class ProxySettings implements ShellSettingsPage {
  const ProxySettings();

  @override
  String get id => 'denial_proxy.settings';

  @override
  String title(BuildContext context) => '网络代理';

  @override
  List<SettingsRow> rows(BuildContext context) => const [
    SettingsRow(
      proxyModeOption,
      label: '代理',
      description: '关闭、手动填写主机和端口，或使用 PAC 地址',
      choices: proxyModeChoices,
    ),
    SettingsRow(
      proxyHostOption,
      label: '代理主机',
      description: 'IP 或域名，例如 192.0.2.1',
    ),
    SettingsRow(
      proxyPortOption,
      label: '代理端口',
      description: '1–65535，例如 8080',
    ),
    SettingsRow(
      proxyBypassOption,
      label: '绕过代理',
      description: '逗号分隔，例如 localhost, 127.0.0.1, *.local',
    ),
    SettingsRow(
      proxyPacOption,
      label: 'PAC 地址',
      description: '自动配置模式使用，例如 http://192.0.2.1/proxy.pac',
    ),
  ];
}

@Provides(ShellQuickTile)
final class ProxyQuickTile implements ShellQuickTile {
  const ProxyQuickTile();

  @override
  String get id => 'denial_proxy.tile';

  @override
  QuickTileState? watch(BuildContext context, WidgetRef ref) {
    final status = ref.watch(proxyStatusProvider);
    return QuickTileState(
      icon: status.active ? Icons.vpn_lock_rounded : Icons.lock_open_rounded,
      title: '网络代理',
      subtitle: status.busy
          ? '正在应用…'
          : _shorten(status.summary, 42),
      active: status.active,
      enabled: !status.busy,
      busy: status.busy,
    );
  }

  @override
  void activate(WidgetRef ref) {
    unawaited(ref.read(proxyStatusProvider.notifier).toggle());
  }
}

@Provides(ShellStatusMark)
final class ProxyStatusMark implements ShellStatusMark {
  const ProxyStatusMark();

  @override
  String get id => 'denial_proxy.mark';

  @override
  StatusMarkState? watch(BuildContext context, WidgetRef ref) {
    final status = ref.watch(proxyStatusProvider);
    if (!status.active) return null;
    return StatusMarkState(icon: Icons.vpn_lock_rounded, label: '网络代理已开启');
  }
}

@Provides(ShellDashboardCard)
final class ProxyDashboardCard implements ShellDashboardCard {
  const ProxyDashboardCard();

  @override
  String get id => 'denial_proxy.card';

  @override
  Widget build(BuildContext context) => const _ProxyCard();
}

class _ProxyCard extends ConsumerWidget {
  const _ProxyCard();

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final status = ref.watch(proxyStatusProvider);
    final colors = context.shellColors;
    final accent = context.shellTheme.accentPalette.primary;
    final active = status.active;

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Row(
          children: [
            Icon(
              active ? Icons.vpn_lock_rounded : Icons.lock_open_rounded,
              color: active ? accent : colors.textSecondary,
            ),
            const SizedBox(width: 12),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    '网络代理',
                    style: ShellText.base.copyWith(color: colors.panelText),
                  ),
                  Text(
                    status.busy ? '正在应用…' : status.summary,
                    style: ShellText.base.copyWith(
                      color: colors.textSecondary,
                      fontSize: 12,
                    ),
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                  ),
                ],
              ),
            ),
            IconButton(
              tooltip: status.mode == 'none' ? '开启代理' : '关闭代理',
              onPressed: status.busy
                  ? null
                  : () => unawaited(
                      ref.read(proxyStatusProvider.notifier).toggle(),
                    ),
              icon: Icon(
                status.mode == 'none'
                    ? Icons.play_arrow_rounded
                    : Icons.stop_rounded,
                color: active ? accent : colors.panelText,
              ),
            ),
          ],
        ),
        if (active && status.isManual && status.bypass.isNotEmpty)
          Padding(
            padding: const EdgeInsets.only(top: 4),
            child: Text(
              '绕过：${status.bypass.join(', ')}',
              style: ShellText.base.copyWith(
                color: colors.textSecondary,
                fontSize: 11,
              ),
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
            ),
          ),
        if (status.mode == 'none' && status.error == null)
          Padding(
            padding: const EdgeInsets.only(top: 4),
            child: Text(
              '在 设置 → 插件 → 网络代理 中填写主机和端口',
              style: ShellText.base.copyWith(
                color: colors.textSecondary,
                fontSize: 11,
              ),
            ),
          ),
      ],
    );
  }
}

String _shorten(String value, int max) {
  if (value.length <= max) return value;
  return '${value.substring(0, max - 1)}…';
}

