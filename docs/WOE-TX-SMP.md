# SR7420 双核 WOE TX USB 实验发行

这版 USB 固件合入 CPU1 warm handover 和 5 GHz Wi‑Fi 下行硬件加速。原厂端在 PCIe 静默后加载配套 CPU1 停泊模块，再将控制权交给 Linux `6.18.60`。历史开发机验证过双核上线、CPU1 hotplug 和软件回退。新组装的 USB 固件、dlspeed 冷启动以及整机卡死时的独立复位仍待实机验证。

## 下载

- [双核 USB 固件、launcher 和一键脚本](https://github.com/liuchuhan1/sr7420-immortalwrt/releases/tag/usb44-woe-tx-smp-20261201)
- [完整签名 APK 软件源](https://github.com/liuchuhan1/sr7420-kmods-woe-tx/tree/smp-20261201)
- [在线签名索引](https://raw.githubusercontent.com/liuchuhan1/sr7420-kmods-woe-tx/smp-20261201/aarch64_cortex-a53/6.18.60~2b497291254683b6ce56b38338fafb7e-r1/packages.adb)

软件源包含本次全量构建的 1109 个 kmod APK 和 1 个 kernel APK。完整 ABI 为 `6.18.60~2b497291254683b6ce56b38338fafb7e-r1`。新固件内置双核发行对应的索引 URL 与公钥。按本版完整 USB 归档安装即可匹配启动内核和模块。

## Windows GUI

[下载 Windows x64 EXE](https://github.com/liuchuhan1/sr7420-immortalwrt/releases/download/usb44-woe-tx-smp-20261201/SR7420-USB44-SMP-GUI-v1.2.exe) · [SHA256](https://github.com/liuchuhan1/sr7420-immortalwrt/releases/download/usb44-woe-tx-smp-20261201/SR7420-USB44-SMP-GUI-v1.2.sha256) · [使用与构建说明](../windows-gui/README.md)

双击运行，无需安装 Python。v1.2 整合“Telnet 配置”与“U 盘固件”两页，均取消原厂版本限制，仅在运行记录中提示当前版本。电脑连接 LAN1–3 并启用 DHCP：未开启 Telnet 时，可在“Telnet 配置”页用原厂管理员密码备份并生成 4 字段候选配置、确认上传并自动验证 LAN Telnet（WAN Telnet 保持关闭）；随后凭据会自动填入“U 盘固件”页（也可手动输入或导入 JSON），用于检测、预检、安装双核固件及单次启动或配置原厂自启。首次安装需要确认清空目标 U 盘，离线安装使用工具下载并校验的本版 ZIP。

## 安装与回退

在已获授权的原厂 root shell 运行配套脚本。全新安装会按脚本的磁盘条件格式化目标 U 盘。首次切换后，从外部检查 SSH、LuCI、USB 根与无线，再在 5 分钟内执行 `sr7420-usb-confirm`。在 USB 系统用 `cat /sys/devices/system/cpu/online` 检查双核是否上线，预期为 `0-1`。

```sh
sh sr7420-usb-one-click-install.sh
sh sr7420-usb-one-click-boot.sh
```

`--persistent` 一并配置 dlspeed 自启和 USB 确认策略，`--stable` 与 `--autostart` 是兼容别名。启动确认超时会尝试软件回退。原厂侧停泊模块使用已验证的原厂内核模块 ABI，启动前校验模块与原厂环境。PPU 微码和无线校准在安装时从设备导入。

## 硬件转发

防火墙默认保留软件转发设置。开启硬件流量卸载后，可通过流的 `[HW_OFFLOAD]` 标记与 5 GHz WBM128 完成计数核对下行。无线 RX 走主机路径。
