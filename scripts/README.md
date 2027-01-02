# scripts/ 核心脚本说明

只保留构建/打包、防变砖刷机护栏、串口救砖通道与离线长睡核验等长期脚本；临时排查脚本请放在 `out/tmp/` 用完即清。

| 脚本 | 用途 | 是否访问设备 |
|---|---|---|
| `build_kernel.py` | 同步 `kernel/` 到构建机上的内核 Git 仓并构建 `Image` + `ums9230-teclast-p30.dtb` + 可选 QEMU 自检（`--qemu`） + `boot.img` + 通用内核包 | 否（构建机） |
| `pack_device.py` | 从 `device/` 产出通用 `tar.gz` / Debian `.deb` / Arch `PKGBUILD` / Fedora `.spec`（可选非自由固件包） | 否 |
| `pack_vaapi.py` | 打包 VA-API 驱动（`libva-sprd-vsp`，MIT）与本地 VSP 原厂运行库（`p30-vsp-vendor`，非自由，不入库） | 否 |
| `p30_flash.py` | 安全刷写守卫：通过 `--serial` 或 `P30_SERIAL` 指定设备、校验 LK fastboot、仅允许刷 `boot_b` | 是（fastboot） |
| `p30_control.py` / `p30_sendfile.py` | USB ACM 串口救砖控制与文件传输 | 是（串口） |
| `p30_sleep_report.py` | 离线核验 dmesg 休眠模式、区间内 CPU 下线与恢复、RCU 停滞和看门狗重载 | 否 |

## 环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `P30_SERIAL` | 无（必填） | `p30_flash.py` 的 fastboot 目标序列号，也可用 `--serial` 传入；序列号请通过 `fastboot devices` 自行获取 |
| `P30_PAIRING_KEY` | `~/.config/p30/paired-host.key` | `p30_control.py` / `p30_sendfile.py` 使用的 64 字节配对密钥文件 |
| `P30_RUNTIME_DIR` | `out/runtime` | 串口锁文件目录，不存在会自动创建 |

## 注意事项

- `build_kernel.py` 需要本机配置好 `plink` 会话名、内核 Git 仓与私有的原厂 `boot_b` 模板；模板和构建机路径请按实际环境调整，原厂镜像不要提交到仓库。
- `pack_vaapi.py --with-vendor-libs` 需要的原厂解码库只能来自你自己的设备备份，仓库不提供、也不再分发转换后的二进制。
