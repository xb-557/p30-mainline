# VSP IP20 驱动与逆向验证工具

本目录存放 UNISOC UMS9230（T606）VSP IP20 视频解码硬件相关的辅助材料：

- `sprd_vsp.c` / `p30_vsp_test.c` / `p30_vsp_trace.c` / `p30_codec_compat.c`：内核侧 `/dev/sprd_vsp` 驱动与用户态测试/兼容桥的参考源码（GPL-2.0-only）。
- `0001-ums9230-describe-ap-vsp-domain.patch`：新增 `AP_VSP` 电源域描述的补丁。
- `prepare_decoder.py` / `check_decoder.py` / `*_prepare.py` / `*_smoke.py` / `make_*_sample.py` / `play_hd.sh` / `vsp_io.py` / `test_power.py`：面向用户自有原厂库的转换、校验与离线/实机测试工具。
- `decoder-test.md`：受控样本验收记录与复现命令（中文）。

## 重要说明

- 本目录**不包含**任何原厂二进制：`libomx_avcdec_hw_sprd.so`、`libomx_hevcdec_hw_sprd.so`、`libomx_vpxdec_hw_sprd.so`、`libomx_vp9dec_hw_sprd.so`、`libp30.so` 及转换后的副本均需从**你自己设备的原厂固件/分区**提取，不能由本仓库分发。
- `prepare_decoder.py` 等脚本只做本地转换与校验，不随附原厂代码；使用前请确认你所在司法辖区对设备固件/原厂库的备份与修改规定。
- 用户态 VA-API 解码驱动见独立仓库 `p30-libva-sprd-vsp`；内核侧补丁已包含在 `p30-linux-build` 仓库的补丁队列中。

## 证据文件命名

原厂分析记录中引用的 Android 取证文件（运行时 FDT、`vpu.ko`、`sprd-vsp-pw-domain.ko` 等）属于本机取证材料，不随本仓库发布；如需复核，请从自己的设备备份中提取同名文件并核对文中列出的 SHA256。
