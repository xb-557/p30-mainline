# Teclast P30 Mainline — hardware status

Status of the mainline Linux port for the **Teclast P30 (P5Y6 / Unisoc UMS9230 / T606)**, based on Linux `7.1.0-rc1` and the board support in this repository. Facts below were verified on hardware during bring-up; missing vendor firmware or per-device calibration data is not included in this repo.

## Hardware matrix

| Subsystem | State | Verified capability | Remaining work |
|---|---|---|---|
| Boot chain | Working | Mainline kernel loaded from `boot_b` via LK bootloader; Android A slot preserved as rescue | Keep `boot_b` layout compatible with 64 MiB stock template |
| Display / panel | Working | DSI panel P5Y6 800x1280@60 Hz, DPU/DSI, PWM backlight, DPMS off/on, Denial compositor output | Rare DRM vblank timeout under investigation |
| Touch | Working | Silead touchscreen, multi-touch, orientation mapping | — |
| CPU | Working | 8 cores online (0-7), cpu7 guard service, thermal trips | CPU frequency policy / shared-rail tuning |
| GPU | Working | Panfrost Mali-G57 MC1, devfreq up to 850 MHz (thermal throttles to 768 MHz), GPU temperature via THM2 | PanVK Vulkan is experimental (intermittent faults) |
| Storage | Working | eMMC HS200 200 MHz with barriered SDHCI-SPRD ADMA2; ext4/F2FS/Btrfs root; F2FS zstd compression | Occasional vblank-triggered taint guard needs reboots in practice |
| Wi-Fi | Working | SC23xx over SPRD SIPC, 5 GHz STA + WPA2 AP/hotspot, DHCP, HTTPS, fixed MAC support | Power save disabled by default (stability trade-off) |
| Bluetooth | Working | `btsprdsipc` over SIPC, HCI, A2DP source, BLE HID keyboard/mouse (via uhid/uinput), OBEX | A2DP/HFP playback with real headset, headset mic |
| Audio | Working | UMS9230 sound card, ALSA UCM2, PipeWire/WirePlumber speaker + mic, jack detect, 1 kHz loopback | Music playback tuning, headset channel swap verification |
| Cameras | Working (basic) | OV5675 rear + OV02A10 front via libcamera 0.7.2 simple pipeline, WirePlumber, PipeWire, Snapshot preview (with gtk4paintablesink debug workaround) | Exposure/white balance tuning, front camera cropping, photo saving, quality |
| Video decode | Working | VSP IP20 `/dev/sprd_vsp`, IOMMU domain, `system-uncached` DMA heap; H.264/HEVC/VP8/VP9 via VA-API driver with user-supplied vendor libs | AV1 stays on CPU (no AV1 block); browser acceptance on more sites |
| Charger / battery | Working | sc27xx fuel gauge + BQ25601; hardware charge bypass (`charge_behaviour`) and conservation thresholds; battery-care service | Long-term battery health logging |
| USB | Working | MUSB role switch, USB OTG, USB ACM console, CDC serial rescue channel | Peripheral hotplug matrix |
| Suspend (s2idle) | Working | PMIC watchdog pause/reload, CPU7 idle-state workaround, RTC wake, >300 s suspend tested with SSH/Wi-Fi/BT/IIO recovery | Offline battery drain measurement, panel power-off in suspend |
| ZRAM / memory | Working | ZSTD zram (~100% RAM), swappiness 150, page-cluster 0 | Long-running memory pressure soak |
| RTC / sensors | Partial | RTC works; IIO accelerometer works on some boots | Full PMSYS sensor bring-up/calibration |
| GNSS | Not working | PMSYS/CM4 path not enabled | Vendor firmware/reset sequence |

## Important notes

- **Per-device data**: factory Wi-Fi and Bluetooth MAC addresses live in `/etc/p30/wifimac.txt` and `/etc/p30/btmac.txt` on the device and are **not** in this repository. The device scripts read them from there.
- **Proprietary pieces**: the repository contains no vendor firmware images (`silead/p5y6.fw`, `sprd/bt_config_*.bin`, `regulatory.db*`, etc.), no Android stock images/backups, and no VSP vendor libraries (`libp30.so`, `libomx_*dec_hw_sprd.so`). Supply them from your own device backup when deploying.
- **Camera preview workaround**: on the tested image, Snapshot's GStreamer preview needs `GST_DEBUG=gtk4paintablesink:5` in the user session environment (documented as a workaround; EGL/gtk4paintablesink timing issue under investigation).
- **Flashing safety**: only write `boot_b`; never touch `boot_a`, `vbmeta*`, `super`, or bootloader/firmware partitions. See `flashing.md`.
