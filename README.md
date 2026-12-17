# ZTE SR7420 ImmortalWrt 开发移植

这是 SR7420 的开发移植、补丁和 USB 系统切换工具源码。目前不提供可直接交给原厂升级页的刷机包。

[下载方案 3 内存回收增量更新（预发布）](https://github.com/liuchuhan1/sr7420-immortalwrt/releases/tag/usb44-memory-plan3-20261217) · [下载 USB44 r2 实验预发布](https://github.com/liuchuhan1/sr7420-immortalwrt/releases/tag/usb44-r2-20261118) · [一行安装命令](docs/INSTALL-R2-ONE-LINE.sh) · [完整安装说明](docs/INSTALLER.md) · [Windows GUI 使用说明](docs/WINDOWS-GUI.md) · [r2 模块软件源](docs/REPOSITORIES.md)

## 最新进度：方案 3 内存回收（2026-12-17）

方案 3 已在单台设备上完成从原厂系统经 `kexec` 启动的实机核验：Linux `MemTotal` 从方案 1 + 2 的 `768960 kB` 提升到 `883428 kB`，净增约 111.8 MiB。fail-closed 逻辑只在新内核验证 XMAC/IDM 交接、SE/PPU 空闲、NPPT AXI 请求与写完成计数、映射钳制读回全部通过后，才在内存中把 SE 哈希预留从 128 MiB 缩为 16 MiB。U 盘原内核、完整 128 MiB `board.dtb` 与启动清单保持不变；任何失败路径仍保留完整预留。

- [方案 3 实测文档](docs/SR7420-MEMORY-RECLAIM-PLAN3.md)
- [方案 3 预发布与全部资产](https://github.com/liuchuhan1/sr7420-immortalwrt/releases/tag/usb44-memory-plan3-20261217)
- [方案 3 一键启动脚本](https://github.com/liuchuhan1/sr7420-immortalwrt/releases/download/usb44-memory-plan3-20261217/sr7420-plan3-boot.sh)
- [SHA256SUMS](https://github.com/liuchuhan1/sr7420-immortalwrt/releases/download/usb44-memory-plan3-20261217/SHA256SUMS)

方案 3 是增量更新，不是新的完整 USB 系统包。使用前必须先安装并验证 USB44 SMP WOE TX 根系统以及方案 1 + 2。方案 3 预发布包含 fail-closed 内核、16 MiB 安全回滚 `npu.ko`、CPU1 parking 模块、静态 SHA256 校验器和原厂端启动脚本。原始诊断日志、个人路径、设备身份、IP、序列号、MAC、密码与私有配置未上传。

### 方案 3 使用方法

在已获授权的原厂 Linux `5.4.196` root shell 中，确认已插入含有已验证 USB44 系统的 U 盘，然后下载并运行发布页中的启动脚本：

```sh
cd /var
curl -fL -o sr7420-plan3-boot.sh https://github.com/liuchuhan1/sr7420-immortalwrt/releases/download/usb44-memory-plan3-20261217/sr7420-plan3-boot.sh
sh sr7420-plan3-boot.sh --device /dev/sdX
```

`/dev/sdX` 必须替换为实际的 USB44 磁盘设备。脚本不会格式化磁盘，也不会修改 `/dev/sda1/Image`、`board.dtb`、`boot.sha256` 或 `device.sha256`。它会在校验资产、U 盘原始内核、128 MiB DTB、根分区身份与模块备份后，原子替换 USB 根分区中的 `npu.ko`，装载方案 3 内核与 CPU1 parking 模块，然后从原厂内核执行 `kexec`。启动后按项目既有流程从外部确认管理面。

实测覆盖“重启进入原厂系统后受控 `kexec` 到方案 3”的路径。独立断电自启、故障注入、驱动卸载回滚和双向吞吐仍待验证。更详细的启用条件、寄存器门控、实测数字和边界见 [方案 3 实测文档](docs/SR7420-MEMORY-RECLAIM-PLAN3.md)。

## 双核 SMP + 5 GHz WOE TX（Windows GUI）

[双核预发行页](https://github.com/liuchuhan1/sr7420-immortalwrt/releases/tag/usb44-woe-tx-smp-20261201) · [Windows x64 GUI 下载](https://github.com/liuchuhan1/sr7420-immortalwrt/releases/download/usb44-woe-tx-smp-20261201/SR7420-USB44-SMP-GUI-v1.2.exe) · [使用说明](https://github.com/liuchuhan1/sr7420-immortalwrt/blob/7799a33284f5443df0364d94e137eba8d258b470/windows-gui/README.md) · [SHA256](https://github.com/liuchuhan1/sr7420-immortalwrt/releases/download/usb44-woe-tx-smp-20261201/SR7420-USB44-SMP-GUI-v1.2.sha256)

双击 EXE 即可使用整合的“Telnet 配置”与“U 盘固件”两页：支持用原厂管理员密码备份并开启原厂 LAN Telnet（WAN Telnet 保持关闭），以及检测、预检、安装、启动 SR7420 双核 USB 固件和配置原厂 dlspeed 自启。v1.2 取消原厂固件与内核版本限制，仅在运行记录中提示当前版本；首次安装前请备份所选 U 盘。

## 快速开始：从原厂启动 U 盘系统

当前方案是在原厂完成硬件初始化后，通过 kexec 启动 U 盘中的 ImmortalWrt，使用可写 ext4 根分区；这不是 LXC 容器。需要已获授权的原厂 root shell，仅验证过原厂 Linux `5.4.196`。原厂网页升级页不支持此 USB 系统包；受支持的持久自启仅通过 Windows GUI 配置。

1. 备份 U 盘数据，只接入一块准备安装的 U 盘。在 [一行安装命令](docs/INSTALL-R2-ONE-LINE.sh) 中复制最后一整行，在原厂 root shell 执行。命令会从 GitHub 下载固定 r2 发行包并校验，**需要安装时会清空唯一符合条件的 U 盘**；已有完整、校验通过的同版系统会复用。
2. 安装结束仍停留在原厂系统。准备好承受网络中断后，复制 [一行启动命令](docs/BOOT-R2-ONE-LINE.sh) 的最后一整行，在原厂 root shell 执行，切换到已安装的 U 盘系统。
3. 电脑网口使用 DHCP 获取 `192.168.77.x` 地址。打开 LuCI `http://192.168.77.1`，用 `root` / `password` 登录，并检查网络配置页面能正常访问。
4. 在 **120 秒回退窗口内**，从电脑 SSH 登录本次启动的新系统，确认根分区可写后执行确认命令：

   ```sh
   ssh root@192.168.77.1
   # 登录后执行；SSH 密码为 password
   test -w / && mount | grep ' on / '
   sr7420-usb-confirm
   ```

每次 U 盘启动都需要新的外部确认。只打开 LuCI、只等本机服务就绪，均不会取消回退倒计时。完整操作、离线安装、失败处理和返回原厂的方法见 [安装说明](docs/INSTALLER.md)。

## 当前状态（2026-12-17）

| 项目 | 状态 |
| --- | --- |
| 原厂 kexec 进入新内核 | r2 USB 系统已实机验证 |
| USB 识别、挂载 ext4 根分区 | r2 已验证，可写 USB 根分区 |
| USB 根系统启动后网口获取地址/管理访问 | r2 DHCP、SSH、LuCI 登录与配置权限已验证 |
| 双无线、hostapd/netifd/LuCI 控制 | 双频 AP 已验证；5 GHz WOE TX/RX 已实机验证 |
| 双核 `0-1` | SMP WOE TX USB44 预发布与方案 3 实测通过；独立断电自启未单独验收 |
| 方案 1 + 2 内存预留 | `ath12k` 内存模式 1、禁用独立 CALDB 分配，WOE 预留 66 MiB |
| 方案 3 内存回收 | 单台设备经原厂 `kexec` 实测通过，净增约 111.8 MiB；fail-closed 门控与 16 MiB 映射已验证 |
| 全量 kmod | 1109 个目标可选包全部构建；403 个未选中项另行列出 |
| USB44 r2 在线安装与启动器 | 原厂一行命令在线下载安装、重复复用及新发布归档启动均已实机验证 |
| 原厂配置恢复/升级页一次上传安装 | 未验证，不生成伪装的原厂升级包 |
| 原厂持久自启入口 | 通过 Windows GUI 配置；首次启动仍须外部确认 |

源码固定 Linux **6.18.60**、无线 backports **6.18.26**。保留已经验证的 warm handover 与双无线 vendor ABI 适配。

## 公开版默认设置

- 用户名 `root`，密码 `password`。
- 主机名 `ImmortalWrt`；LAN 管理地址 `192.168.77.1`，LAN1–3 为 LAN，LAN4 为 WAN。
- 两个无线网络默认开启，SSID 都是 `immortalwrt`，不设密码。
- 默认使用已测试过的 2.4 GHz HE20、5 GHz HE80 设置。
- SSH 管理服务限 LAN；软件包签名校验保留。

这些是公开、统一的默认值。设备自己的 MAC、校准和板级数据由安装器在本机读取，不能随公共镜像分发。

## 内容

- `overlay/`：针对固定上游版本的目标、内核、无线及 firewall4 源文件/补丁。
- `files/`：脱敏后的根文件系统默认配置和正常启动服务。
- `source/ath12k/`：vendor ABI bridge 的最终源文件，用于核对补丁结果。
- `config/`：发行配置、内核片段、需要移除的旧板级文件。
- `installer/`：USB 安装/切换源码模板和辅助 C 程序。
- `tools/`：配置、模块选择/报告、隐私检查、签名软件源和空间整理工具。
- `tests/`：用合成数据测试 SHA、TLV、校准映射、DTB MAC 替换和脚本语法。
- `docs/SR7420-MEMORY-RECLAIM-PLAN3.md`：方案 3 fail-closed 内存回收实测文档。

参考 [构建说明](docs/BUILD.md)、[安装器状态与设计](docs/INSTALLER.md)、[隐私处理](docs/PRIVACY.md)、[兼容性说明](docs/PORT.md)。

同次内核构建的软件包发布在独立的 `sr7420-kmods-r2` 仓库：1109 个 kmod APK、1 个 kernel APK 和签名 `packages.adb`。精确内核 ABI 为 `6.18.60~2b497291254683b6ce56b38338fafb7e-r1`。原 `sr7420-kmods` r1 仓库及其软件包保留。`r2` 是系统/仓库代际，不改变 APK 版本尾部的 `-r1`。模块说明见 [模块报告](docs/KMODS.md)，软件源与验证结果见 [仓库说明](docs/REPOSITORIES.md)。

## r2 在线安装实测

2026-11-18 在真机上完成了 GitHub 在线安装、重复执行复用、独立校验，以及随后启动新安装系统的测试：

- 首次下载安装约 61.78 秒；重复复用约 14.66 秒，不再下载系统包或格式化。每次调用仍会下载并校验小型 launcher。
- 下载 404、系统包 SHA256 不符、目标分区已挂载，均在擦盘前停止，三项测试前后启动分区 SHA256 不变。
- 新系统通过可写 ext4 根分区、外部 DHCP、SSH、LuCI 登录及配置写权限、两个 radio 启动和默认无线设置检查。
- `apk update` 成功，实测可见 11468 个不同软件包；此前缺少的六个 kmod 已可用。不是所有模块都适用于本机硬件。

安装、复用、校验和启动是分次验收的；组合 `install ... --boot` 没有另做一次完整重装测试。详细记录见 [在线安装测试报告](reports/r2/online-install-test-r2.json)。双核、交换机独立冷启动、无线客户端吞吐和硬件加速不属于已完成结论。
