# P5Y6 原厂解码库测试

只处理本机采集、SHA256 已匹配的四个 ARM64 库。目标为 4 KiB 页、glibc 2.36 以上的 Debian ARM64。只在临时目录使用这些库。原件和转换后的二进制都不入库。

## 准备

主机需要 Python 3、支持 APS2 的 llvm-readelf 以及带 libx264 的 FFmpeg。在仓库根目录选一个新的输出目录，转换器会拒绝覆盖已有文件。

```powershell
$dir = 'out/tmp/vsp-check/test1'
python -B src/vsp/prepare_decoder.py $dir (Get-ChildItem out/tmp/android_pull/vsp_libs/*dec_hw_sprd.so).FullName
python -B src/vsp/make_avc_sample.py $dir
python -B src/vsp/make_avc_sample.py $dir --color
python -B src/vsp/make_avc_sample.py $dir --inter
python -B src/vsp/make_avc_sample.py $dir --hd
python -B src/vsp/make_avc_sample.py $dir --fhd
```

使用 Debian ARM64 或其交叉工具链和 Linux 用户态头文件编译兼容库。将生成的 libp30.so 与转换库放到同一个目录。

```sh
cc -O2 -fPIC -shared -Wl,-z,defs,-soname,libp30.so -o libp30.so src/vsp/p30_codec_compat.c
```

转换器展开 APS2、保留 DT_RELR 和 PLT，去掉 Android 专属版本依赖。AVC 的 VSP_OPEN_Dev 和 munmap 原先使用 0x14000，P5Y6 的 DT 只描述 0xc000。只为 AVC 副本适配了这两处长度，其他库仅测试装载。VP9 的 system-uncached DMA 堆也需单独验证。

## 平板

把目录内容与 check_decoder.py、avc_smoke.py 放在平板同一临时目录。第一步只装载和测试 AVC NAL 头解析。第二步起需要独占 VSP，脚本会调用原厂库，通过 /dev/sprd_vsp 初始化硬件。先看初始化与内核日志，若有 IOMMU 故障或超时，停止后续测试。

```sh
cd /tmp/smoke
python3 -u check_decoder.py .
timeout 12 python3 -u avc_smoke.py . --init-only
timeout 12 python3 -u avc_smoke.py .
```

若在起始码轮询时超时，可在下次测试前用同一工具链构建可选诊断库，把它放在测试目录，并为 avc_smoke.py 加上 `--trace`。该库在原厂轮询返回时读取寄存器，不写寄存器。查看 `+0x1080` 是否为输入 IOVA 除以 16、`+0x1c` 是否为首个 VPN、`+0x44..0x60` 是否有地址错误。若初始化时已报告 AXIM busy，应先排除上一次超时残留。

```sh
cc -O2 -fPIC -shared -Wl,-z,defs,-soname,libp30trace.so -o libp30trace.so src/vsp/p30_vsp_trace.c
```

默认使用 #108 验证过的 320×256 单 slice 灰阶 IDR。灰阶通过后可分步测试彩色和帧间预测。每步查看内核日志，若出现超时、IOMMU 或 IRQ 故障，停止测试。只使用生成器的合成样本，脚本的缓冲区大小和帧顺序限定于这些样本。

```sh
timeout 12 python3 -u avc_smoke.py . --color 1
timeout 20 python3 -u avc_smoke.py . --color 8
timeout 20 python3 -u avc_smoke.py . --inter 8
timeout 15 python3 -u avc_smoke.py . --hd 1
timeout 30 python3 -u avc_smoke.py . --hd 30
```

`--color` 在同一解码器中提交连续 IDR，每帧均有 SPS/PPS。若重复参数集引发问题，可比较首帧和后续帧的 NAL 返回值。`--inter` 只在开头提交一次 SPS/PPS，接着是一个 IDR 和七个 P 帧，Baseline、单参考、无 B 帧。参数为要验证的帧数，定位失败时可将 `--inter` 缩短到 2 帧。

`--hd` 是 1280×720、标称 30 fps 的移动彩条，单参考，1 个 IDR 接 29 个 P 帧。输入、外部工作区和运动向量区各分配 1、8、16 MiB，每帧另分配 2 MiB，30 帧共 85 MiB。先检查单帧的内存请求、输出和中断，再进行 30 帧测试。`decode_calls_ms` 为所有 NAL 解码调用累计耗时，`verification_loop_ms` 还包含同步、日志、逐帧复制与哈希。两者都不包含初始化和释放。

脚本通过同一个 VSP 描述符映射输入、重建图像、工作内存和运动向量。HD/FHD 使用三个画面槽。回调按指针计数，仍有引用时禁止覆盖，释放时须归零。每帧检查 VSP 中断增量与 FFmpeg 参考哈希。1080p 自动核对跨度与色度起始行，只向播放器输出可见的 3110400 字节 NV12。

## 720p 与 1080p 显示

把 play_hd.sh 和 avc_smoke.py 放到样本目录。以下命令在 p30 Wayland 会话下由设备 root shell 分别执行。检查每步成功且 dmesg 无异常再继续。

```sh
timeout 20 python3 -u avc_smoke.py . --fhd 1
timeout 40 python3 -u avc_smoke.py . --fhd 30
timeout 45 python3 -u avc_smoke.py . --fhd 30 --cycles 3
bash play_hd.sh 3 hd
bash play_hd.sh 30 fhd
```

首参数为同一解码器内重复 30 帧 GOP 的次数，限 1–30。校验与下一帧解码重叠，最多一个待写画面，校验通过才向普通用户的 mpv 写 NV12。检查 slots、binds、held、最终退出码、丢帧和总耗时。启动耗时和管道复制均计入 elapsed_ms。

## 导入受控 MP4 样本

仅对本地生成的可信片段，在主机运行 `python -B src/vsp/make_avc_sample.py out/tmp/vsp-check/motion --hd --mp4 clip.mp4`。FFmpeg 无转码提取视频并另做软件参考。目标为 1280×720 或用 --fhd 指定 1920×1080、30 fps、Constrained Baseline、单参考、单 slice、1 IDR + 29 P，30 帧各不相同。将生成的 h264 和 json 放入独立测试目录，带上相同的两个库和脚本。该测试只处理视频，不提供音频同步、B 帧或任意文件的 mpv 后端。不要把需要 root 的测试库注册到桌面文件关联。

## HEVC Main profile

`prepare_decoder.py` 的输出仍包含通用的 HEVC 寄存器窗口；HEVC 专用适配器只把该副本的映射和解除映射长度从 0x14000 改为 P5Y6 的 0xc000。原件保持不动，转换后的二进制只用于 `/run` 临时测试。

```powershell
python -B src/vsp/prepare_decoder.py out/tmp/vsp-check/hevc-converted `
  out/tmp/android_pull/vsp_libs/libomx_hevcdec_hw_sprd.so
python -B src/vsp/hevc_prepare.py out/tmp/vsp-check/hevc-converted `
  out/tmp/vsp-check/hevc-p30
```

样本由 x265 生成单参考 Main profile、单 slice、1 IDR 后接 7 个 P 帧，无 B 帧。默认输出目录中分别保留 `hevc.h265`、逐帧 NV12/NV21/YUV420P/YV12 参考 `hevc.json` 和尺寸/摘要表 `matrix.json`：

```powershell
python -B src/vsp/make_codec_samples.py out/tmp/vsp-check/hevc-run --codec hevc --width 320 --height 256 --frames 8 --fps 25
python -B src/vsp/make_codec_samples.py out/tmp/vsp-check/hevc-hd --codec hevc --width 1280 --height 720 --frames 8 --fps 30
python -B src/vsp/make_codec_samples.py out/tmp/vsp-check/hevc-fhd --codec hevc --width 1920 --height 1080 --frames 8 --fps 30
```

将目录内容与 `hevc_smoke.py`、`vsp_io.py` 放到平板同一目录，再逐级检查初始化和帧输出。HEVC 初始化还会调用外部工作区和 MV 区分配回调；脚本打印两个请求大小并检查是否落在预留容量内。高分辨率当前使用 1 MiB 输入、64 MiB 外部区、16 MiB MV 区及每帧 4 MiB 画面槽，尚未模拟播放器的画面槽复用。

```sh
timeout 12 python3 -u hevc_smoke.py . --init-only
timeout 30 python3 -u hevc_smoke.py . --frames 1
timeout 60 python3 -u hevc_smoke.py . --frames 8
```

新 SPS 后的首个 slice 可返回 `used=0`，此时必须原样重试同一 NAL 一次；脚本仅在该条件下重试，其他长度不足立即失败。每张输出检查 VSP IRQ 增长、NV12 色度顺序和逐帧内容，自动搜索跨度及色度起始行。退出检查两个原厂回调引用的释放计数归零。测试只证明 Main profile 的受控单参考帧序列；未覆盖 Main10、B 帧、长 GOP、HEVC 播放器后端或普通视频文件自动调用。

## VP8

`prepare_decoder.py` 的通用输出仍按 0x14000 映射 VSP。`vp8_prepare.py` 只接受该转换器生成的原始 VP8 库（SHA256 `dff82608437b930754fb7f06c6e0df285abbe1d74aec90e43024218ee1e28f89`），把 `VSP_OPEN_Dev` 与关闭清理路径中的两组 `mov w1, #0x4000`/`movk w1, #0x1, lsl #16` 改成 `0xc000`/NOP，即 `0x8d98/0x8da4` 与 `0xa268/0xa26c`。产物库 SHA256 为 `c4c90af7e715d3010287eb5adf9c8c490d3fcde61a5c757c15d9317c8d8bb424`。

```powershell
python -B src/vsp/prepare_decoder.py out/tmp/vsp-check/vp8-converted `
  out/tmp/android_pull/vsp_libs/libomx_vpxdec_hw_sprd.so
python -B src/vsp/vp8_prepare.py out/tmp/vsp-check/vp8-converted `
  out/tmp/vsp-check/vp8-p30
python -B src/vsp/make_codec_samples.py out/tmp/vsp-check/vp8-run `
  --codec vp8 --width 320 --height 256 --frames 8 --fps 25
```

样本为 4 个 keyframe 与 4 个 inter frame 的 320×256、25 fps IVF；`matrix.json` 给出 `vp8.ivf` 的逐帧偏移和长度，`vp8.json` 给出每帧 NV12/NV21/YUV420P/YV12 的 FFmpeg 参考 SHA256。将 `vp8-p30` 目录内容、`vp8_smoke.py`、`vsp_io.py` 和同一个 `libp30.so` 放到平板同一临时目录，再逐级测试：

```sh
cd /run/vp8-test
timeout 12 python3 -u vp8_smoke.py . --offline
timeout 12 python3 -u vp8_smoke.py . --init-only
timeout 30 python3 -u vp8_smoke.py . --frames 1
timeout 60 python3 -u vp8_smoke.py . --frames 8
```

脚本核对 `libp30.so` 与转换库的 SHA256，使用 `/dev/dma_heap/system` 分配并映射外部工作区。初始化后检查内部 arena：`backing+0x4180` 的 `used/size`、`backing+0x4188` 的 host/iova；当前要求 `host == backing+0x41d0`、`iova == 0x41d0`、`size == len(backing)-0x41d0`、`used >= 12`，外部工作区为 4 MiB，输入缓冲为 64 KiB，每帧另分配 1 MiB 画面槽。脚本按 5 参数调用 `VP8DecSetCurRecPic(handle, picture.ptr, picture.dev, picture.ptr, id)`，并在 `handle[2..4]` 注册 bind、unbind、alloc_extra 回调；回调地址必须用 `c.cast(callback, ptr).value` 写入，不能使用 `c.addressof(bind)`。

首帧在分辨率切换时会返回 `-10`，同时将新尺寸写为 `320x256` 且 `ready=0`。脚本只在该条件下原样重试同一帧一次；不重试时断言失败且 VSP IRQ 不增长（见 `vp8-1-neg10.log`）。回调地址错误曾导致用户态 SIGSEGV（`vp8-1-segv.log`，`RUN_RC=139`），当时 dmesg 与 IRQ 均无变化，不是内核故障。

#137 实测 8 帧全部成功：初始化 `mem_init=0`，`alloc_extra` 请求 `689984` B（`0xa8740`），每帧 VSP IRQ 增量 1（累计 52→60），逐帧 NV12 哈希与 FFmpeg 一致。首帧定位到唯一布局 `stride=320 lines=256 uv_offset=81920 uv_stride=320`，结束时 `bind=8 unbind=8 held=0`、`release=0`，并输出 `P30_VP8_FRAME_PASS frames=8 layout=nv12`。脚本还会检查 `release` 后设备 fd 关闭以及回调引用全部释放。

当前只证明上述受控 VP8 样本；测试器仍为每帧单独分配画面槽，未覆盖槽复用、长片、码率变化、播放器封装或 mpv 通用后端。

## VP9

`prepare_decoder.py` 的通用输出仍按 0x14000 映射 VSP。`vp9_prepare.py` 只接受该转换器生成的原始 VP9 库（SHA256 `bc1892d5821e589e72497a378925ca3d1e63a42d2e00d54b99b18b46e763c1b4`），将 `0x105a8/0x105b4` 与 `0x11cdc/0x11ce0` 两处映射长度改为 `0xc000`/NOP，产物库 SHA256 为 `db0b5c402f6d614934fb5b05e8d3b94eb78e4795df3940a41ff00f5c3ff6fe7e`。

```powershell
python -B src/vsp/prepare_decoder.py out/tmp/vsp-check/vp9-converted `
  out/tmp/android_pull/vsp_libs/libomx_vp9dec_hw_sprd.so
python -B src/vsp/vp9_prepare.py out/tmp/vsp-check/vp9-converted `
  out/tmp/vsp-check/vp9-p30
python -B src/vsp/make_codec_samples.py out/tmp/vsp-check/vp9-run `
  --codec vp9 --width 320 --height 256 --frames 8 --fps 25
```

VP9 要求内核提供真正的 `/dev/dma_heap/system-uncached`（write-combine 映射且分配时清刷线性映射 dcache，#139 起已支持）。不仅原厂库内部参考缓冲通过 `DmabufHeapAlloc(..., "system-uncached", ...)` 申请，用户传入的 16 MiB 外部工作区 `arena` 也必须分配自 `system-uncached`；若将 `arena` 放在 cached `system` 堆且帧间不做 sync，第 4 帧（第 2 个 inter frame）即因缓存不一致失配。

将适配库、`libp30.so`、`matrix.json`、`vp9.ivf`、`vp9.json`、`vp9_smoke.py`、`vsp_io.py` 放到平板 `/run/vp9-test/` 后逐级验证：

```sh
cd /run/vp9-test
timeout 12 python3 -u vp9_smoke.py . --offline
timeout 12 python3 -u vp9_smoke.py . --init-only
timeout 20 python3 -u vp9_smoke.py . --frames 1
timeout 30 python3 -u vp9_smoke.py . --frames 8
```

#139 实测全部通过：`VP9DecInit` 返回 `init=0 fd=4 ip=20`，首帧分辨率切换返回 `-10` 并写入 `320x256`，原样重试一次后 `alloc_extra` 请求 `3184448` B（`0x309740`），输出 `out+0x08` 指向 UV 平面（`host + 81920`）。320×256、25 fps 的 4 个 keyframe 与 4 个 inter frame 共 8 帧全部逐帧匹配 FFmpeg NV12 参考（`stride=320 lines=256 uv_offset=81920 uv_stride=320`），每帧 VSP IRQ 增 1（14→22），退出时 `bind=9 unbind=9 held=0`、`release=0`，输出 `P30_VP9_FRAME_PASS frames=8 layout=nv12`，全程 `dmesg` 行数不变、`taint=0`。当前仅验收 320×256 受控 8 帧，未覆盖高分辨率、槽复用、长片或通用播放器后端。
