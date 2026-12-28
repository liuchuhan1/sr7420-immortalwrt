# ZTE SR7420 ImmortalWrt 开发移植

这是 SR7420 开发移植、补丁与 USB 系统切换工具的源码仓库。这里提供的是原厂系统完成硬件初始化后通过 `kexec` 启动的 U 盘系统，**不是**原厂网页升级页可直接接受的刷机包。

## 当前推荐版本：USB44 方案 3 完整系统（2026-12-28）

- [完整系统预发布与安装说明](https://github.com/liuchuhan1/sr7420-immortalwrt/releases/tag/usb44-plan3-full-20261228)
- [Windows x64 一键安装器 v1.6](https://github.com/liuchuhan1/sr7420-immortalwrt/releases/download/usb44-plan3-full-20261228/SR7420-USB44-Plan3-GUI-v1.6.exe)
- [完整 USB 离线包](https://github.com/liuchuhan1/sr7420-immortalwrt/releases/download/usb44-plan3-full-20261228/sr7420-usb44-offline.tar.gz) · [配套启动器](https://github.com/liuchuhan1/sr7420-immortalwrt/releases/download/usb44-plan3-full-20261228/sr7420-usb44-launcher.tar.gz) · [SHA-256 清单](https://github.com/liuchuhan1/sr7420-immortalwrt/releases/download/usb44-plan3-full-20261228/SHA256SUMS)
- [签名全量 kmod 软件源 `plan3-20261218`](https://github.com/liuchuhan1/sr7420-kmods-woe-tx/tree/plan3-20261218) · [方案 3 实测记录](docs/SR7420-MEMORY-RECLAIM-PLAN3.md)

当前完整发行已经集成：

1. 方案 1：`ath12k` 使用 `sr7420_mem_mode=1 sr7420_no_caldb=1`。
2. 方案 2：Wi-Fi WOE 预留从原厂 173 MiB 缩为 66 MiB。
3. 方案 3：SE hash 预留由 128 MiB 在 fail-closed 检查通过后缩为 16 MiB。实机 `MemTotal=883428 kB`，比方案 1 + 2 多回收约 111.8 MiB。
4. 双核 `0-1`、5 GHz WOE **TX + RX 双向硬件卸载**、双频 AP、`fw4 flowtable ft`、`CMA_FAILS=0`、`FAULTS: NONE`。

完整包使用与验证设备一致的 120 个根系统模块；配套源包含 1110 个签名 APK（1109 kmod + 1 kernel）。已通过 GUI v1.6 完成空白 U 盘实机安装、自启部署、300 秒超时自动回滚保护与外部管理确认（38 秒确认并写入 `boot-ready`）；独立断电自启仍待单独验收。

### Windows 一键安装与启动

1. 电脑网线插在 **LAN1–LAN3** 任意口，上级网线插在 **LAN4（WAN）**（或首次确认期间先拔掉上级网线，避免同桥双 DHCP 抢占导致确认超时），插入一块已备份的 U 盘。首次安装会清空所选 U 盘。
2. 运行 Windows v1.6 安装器，在「U 盘固件」页填入原厂 LAN 地址与已有 root Telnet 凭据，检测并选择目标 U 盘。
3. 点击「安装并启动…」并核对设备提示。安装器会校验下载、安装完整系统，启动后尝试外部管理确认。离线可先由 GUI 下载配套 ZIP，再选择本地包安装。

也可使用发行页的 `sr7420-usb-one-click-install.sh` 和 `sr7420-usb-one-click-boot.sh`。启动走原厂初始化后的 `kexec` 路径；完整包与启动器必须使用同一发行标签。

## 仓库导航

| 内容 | 当前说明 |
| --- | --- |
| `overlay/` | 固定版本内核、无线、firewall4 与目标补丁 |
| `files/` | 脱敏后的根文件系统默认配置和启动服务 |
| `source/ath12k/` | vendor ABI bridge 最终源码 |
| `config/` | 发行配置与内核片段 |
| `installer/` | USB 安装/启动、Telnet 配置工具源码 |
| `tools/` | 构建、报告、隐私扫描与软件源工具 |
| `tests/` | 脚本与离线数据的合成测试 |
| `docs/SR7420-MEMORY-RECLAIM-PLAN3.md` | 方案 3 fail-closed 门控与实机验证 |
| `docs/REPOSITORIES.md` | 软件源说明（旧 r2 基线） |

参考：[构建说明](docs/BUILD.md) · [安装器设计](docs/INSTALLER.md) · [隐私处理](docs/PRIVACY.md) · [兼容性说明](docs/PORT.md) · [无线 WOE 研究记录](docs/WIFI-WOE.md)

`docs/WIFI-WOE.md` 与 `docs/USB-MEMORY.md` 包含早期调研和阶段性结论，历史内容不代表当前版本能力；当前状态以本 README 和方案 3 文档为准。

## 发布与分支说明

- `main`：唯一当前源码和文档入口。
- 其余本地历史分支仅保存旧发行源码快照，不提供当前使用说明。
- 最新完整系统标签：`usb44-plan3-full-20261228`（修复了清单符号链接、原厂 `grep -qx`、旧 QCA 微码校验、`dlspeed-tar-check` 误拒 `libstdc++.so.6` 及 BusyBox v1.17.2 缺失 `head`/`tail`/`mktemp` 问题，配套 Windows 安装器 v1.6）。
- `usb44-plan3-full-20261227` 的 `dlspeed-tar-check` 会误拒原厂 `dlspeed_rt.tar.gz` 中的 `libstdc++.so.6` 且 `dlspeed-manage.sh` 使用了原厂缺失的 `head`/`tail`/`mktemp`，已被 `usb44-plan3-full-20261228` 替代。
- `usb44-plan3-full-20261226` 仍包含原厂 `grep -qx` 检查与旧版 `mcode_qca9224_v2.bin` 强校验，已被 `usb44-plan3-full-20261228` 替代。
- `usb44-plan3-full-20261218` 存在 [Issue #2](https://github.com/liuchuhan1/sr7420-immortalwrt/issues/2) 清单包含符号链接导致安装报错的问题，已被 `usb44-plan3-full-20261228` 替代。
- `usb44-memory-plan3-20261217` 是旧的增量更新标签，仅用于历史验证记录，不再作为安装入口。
- 更早的 `usb44-woe-tx*`、`usb44-r2*`、`usb44-dev*` 标签均为历史预发布。其正文中的“未完成/待验证”只描述当时的版本，不适用于当前方案 3。

## 当前状态（2026-12-28）

| 项目 | 状态 |
| --- | --- |
| 原厂 `kexec` 启动 USB 系统 | 已实机验证 |
| USB ext4 根分区可写 | 已验证 |
| 网口、DHCP、SSH、LuCI | 已验证 |
| 双频 AP、hostapd/netifd/LuCI | 已验证 |
| 双核 `0-1` | 方案 3 实机验证 |
| 5 GHz WOE TX/RX 双向硬件卸载 | 方案 3 实机验证 |
| 方案 1 + 2 内存预留 | 已包含于当前完整发行 |
| 方案 3 内存回收 | fail-closed 门控、16 MiB 映射与 `MemTotal=883428 kB` 已验证 |
| 全量 kmod | 1110 个签名 APK，ABI `6.18.60~2b497291254683b6ce56b38338fafb7e-r1` |
| 空白 U 盘完整安装 | 已通过 GUI v1.6 实机验收（含自启部署、300 秒超时回滚保护、38 秒外部管理确认与 `boot-ready`） |
| 独立断电自启、故障注入、双向吞吐压测 | 自启已武装（`STABLE_ARMED`），断电自启、故障注入与双向吞吐压测待验证 |
| 原厂网页一次上传安装 | 不提供，不生成伪装的原厂升级包 |

## 公开版默认设置

- 用户名 `root`，密码 `password`。
- 主机名 `ImmortalWrt`；LAN 管理地址 `192.168.77.1`；LAN1–3 为 LAN，LAN4 为 WAN。
- 两个无线网络默认开启，SSID 都是 `immortalwrt`，不设密码。
- 默认使用 2.4 GHz HE20、5 GHz HE80。
- SSH 管理服务限 LAN；软件包签名校验保留。
- 设备自己的 MAC、校准和板级数据由安装器在本机读取，不随公共镜像分发。

## 历史验证记录

早期 r2 在线安装、复用与启动分阶段验证结果保留在发行页和 `reports/r2/online-install-test-r2.json`。当前方案 3 新整包（`usb44-plan3-full-20261228` / GUI v1.6）的空白 U 盘实机安装与首次确认已于 2026-12-28 实机通过。
