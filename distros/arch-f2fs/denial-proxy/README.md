# denial_proxy — Denial 网络代理配置插件

类似 Android 的代理配置：在 Denial 中选择关闭、手动（主机 + 端口 + 绕过列表）或自动配置（PAC 地址）。

## 行为

- 手动模式写入 Denial 的「应用环境」（`applicationEnvironment.default`），让 Denial 启动的应用拿到 `HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY` / `NO_PROXY`（含小写形式）
- 手动模式同时写入 `org.gnome.system.proxy`（`mode=manual`，HTTP/HTTPS/FTP 主机与端口，`ignore-hosts`），并写入 `~/.config/environment.d/90-denial-proxy.conf`、`systemctl --user set-environment` 与 D-Bus activation environment
- PAC 模式写入 `org.gnome.system.proxy` 的 `autoconfig-url` 与 `mode=auto`，并通过 `auto_proxy` 环境变量让 Chromium 等应用读取 PAC
- 关闭模式恢复 `mode=none`，并移除插件写入的应用环境、环境变量文件和 D-Bus activation environment
- 提供快捷设置磁贴、桌面仪表盘卡片、设置页和状态栏标记
- Denial 不是 GNOME，Chromium 等应用会走环境变量；切换代理后，已运行的应用需要重启才能读到新环境

## 安装

```sh
denial-plugins add /path/to/denial-proxy
denial-plugins apply
```

安装后可在 Denial 设置 → 插件 → 「网络代理」中配置。
