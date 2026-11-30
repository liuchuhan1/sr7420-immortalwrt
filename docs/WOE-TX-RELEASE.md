# SR7420 5 GHz WOE 下行实验发行

[下载与校验和](https://github.com/liuchuhan1/sr7420-immortalwrt/releases/tag/usb44-woe-tx-20261201)

此 USB 发行使用 r2 的已验证启动内核和 `6.18.60` 模块 ABI。5 GHz 下行采用经过 RAM 实机压测的 NPU、fnoffload 和 ath12k 模块。安装器从设备原厂系统导入所需 PPU 微码与无线校准。公开归档无需包含原厂分区备份或设备校准。

- `sr7420-usb44-offline.tar.gz` 包含 USB 系统。
- `sr7420-usb44-launcher.tar.gz` 包含安装器和离线所需工具。与同一发行的系统归档配套使用。
- 三个 `kmod-*.apk` 和 `packages.adb` 是以 r2 信任公钥验证的同 ABI 增量源。r2 完整依赖源保留。
- `sr7420-usb-one-click-install.sh` 和 `sr7420-usb-one-click-boot.sh` 分别执行在线安装和启动。

## 安装和首次确认

先把要安装的 U 盘接到路由器。在已获授权的原厂 root shell 中执行下载的一键安装脚本。全新安装需要格式化时，只会针对唯一满足检测、序列号和未挂载检查的可移动 USB 磁盘操作。已验证的同版介质可以复用。

```sh
sh sr7420-usb-one-click-install.sh
sh sr7420-usb-one-click-boot.sh
```

一条命令执行安装和启动时可用 `sh sr7420-usb-one-click-install.sh --boot`。离线方式用 `sh sr7420-usb.sh install --persistent --device /dev/sdX --serial SERIAL --erase --offline sr7420-usb44-offline.tar.gz`，其中设备和序列号取自 `sh sr7420-usb.sh detect`。

`--persistent` 同时安装 U 盘确认策略和原厂 dlspeed 插件自启项。旧参数 `--stable`、`--autostart` 均是别名。已验证介质可用 `install --persistent` 复用。使用 `disable-persistent` 可撤销原厂插件自启。首次进入 USB 系统后，从电脑确认 SSH、LuCI、可写 USB 根和无线，再在 **5 分钟**内经 SSH 运行 `sr7420-usb-confirm`。之后同一介质可以进行本机就绪检查并自动确认。

## 启用硬件转发与确认 WOE

新系统已配置 5 GHz WOE TX 模块。全局硬件流量卸载仍由 OpenWrt 防火墙开关控制，出厂配置保持软件卸载。需要在本机防火墙中开启硬件流量卸载，才能把符合条件的下行流送入 WOE。测试时同时确认连接的 `[HW_OFFLOAD]` 标记和 5 GHz WBM128 完成计数增长。

```sh
uci set 'firewall.@defaults[0].flow_offloading=1'
uci set 'firewall.@defaults[0].flow_offloading_hw=1'
uci commit firewall
/etc/init.d/firewall restart
```

实机证据覆盖 5 GHz WOE TX 下行的内容校验和持续负载，RX 沿主机路径。此次 USB 归档、安装器和持久化流程另做离线验收，新的整包冷启动和断电自启结果另行记录。RFC 1918 测速地址等用户现场设置未写入发布配置。
