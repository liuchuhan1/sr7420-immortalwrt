# SR7420 双核 USB 固件工具（Windows）

[下载 Windows x64 EXE](https://github.com/liuchuhan1/sr7420-immortalwrt/releases/download/usb44-woe-tx-smp-20261201/SR7420-USB44-SMP-GUI-v1.2.exe) · [SHA256 校验文件](https://github.com/liuchuhan1/sr7420-immortalwrt/releases/download/usb44-woe-tx-smp-20261201/SR7420-USB44-SMP-GUI-v1.2.sha256) · [依赖许可说明](https://github.com/liuchuhan1/sr7420-immortalwrt/releases/download/usb44-woe-tx-smp-20261201/SR7420-USB44-SMP-GUI-v1.2-notices.zip)

双击 EXE 即可运行，无需安装 Python。工具专用于 `usb44-woe-tx-smp-20261201`，内置这个预发行版的 launcher，并按固定 SHA256 验证双核固件和离线 ZIP。EXE 未做 Authenticode 签名。

v1.2 整合了原厂 **Telnet 配置** 与 **U 盘固件** 两个页面，均取消原厂版本限制，仅在运行记录中提示当前原厂固件版本或内核版本。

## 1. 开启原厂 LAN Telnet（“Telnet 配置”页）

如果路由器尚未开启 root Telnet：

1. 电脑接路由器 LAN1–3，填入原厂 LAN IPv4（如 `192.168.1.1`）、原厂管理员密码与结果父目录。
2. 点击 **下载配置、生成 Telnet 并上传…**。程序登录原厂后台并在运行记录中提示当前设备型号与原厂固件版本（不限制原厂固件版本），随后下载原始配置 `original.bin`，生成仅修改 4 个 Telnet 字段（WAN Telnet 保持关闭）的候选配置 `candidate.bin`，并以受限权限保存原始备份、候选配置、报告和 `telnet-credentials.json`。
3. 弹出确认框后同意上传才会提交恢复（可能导致路由器重启和短暂断网，不会重复上传）。路由器接受后，程序自动等待并验证 LAN Telnet 登录，成功后会自动将凭据填入“U 盘固件”页。

## 2. 安装与启动双核 USB 固件（“U 盘固件”页）

1. 电脑接路由器 LAN1–3 并使用 DHCP 自动获取 IPv4。在“U 盘固件”页使用上一步自动填入的 root Telnet 凭据，或手动输入密码 / 导入已有的 `telnet-credentials.json`。Windows 防火墙需允许此工具在专用网络向路由器临时提供包文件。
2. 点击 **检测 U 盘**，按容量和序列号选中目标盘，再点 **预检所选 U 盘**。运行记录会显示当前原厂内核版本（版本号和读取失败均不会阻止 GUI 操作；启动器仍会核对设备型号、U 盘身份、CPU1 模块布局及 WOE 微码等安装条件）。
3. 备份 U 盘后点 **安装双核固件…**。首次安装需要确认清空目标整盘。若需离线安装，先用 **下载…** 获取并保存本版 ZIP，然后选择该 ZIP。未选 ZIP 时由路由器联网获取固件。
4. 安装完成后点 **单次启动…**。如需配置 dlspeed 开机自启，选 **设置自启并启动…**。界面会对连接路由器的 Windows 网卡续租 DHCP，并在五分钟窗口内核对 U 盘序列号、双核状态、LuCI 和 SSH 启动回执。已修改新系统 root 密码时，在启动前填入当前密码。可在原厂系统通过 **撤销原厂自启…** 关闭该设置。

Windows x64 EXE 已完成启动、Telnet 编解码与内置 launcher 校验。USB 操作使用发布版安装器，组合包首次上机、断电冷启动、dlspeed 自启及其他原厂版本实机流程仍待实机验证。

## 从源码构建

在 Windows 使用 Python 3.11 x64 和下列命令。构建脚本会获取并校验本发行的 launcher，也可用 `--launcher` 指定已下载文件。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe build_windows.py --output ..\dist\windows-gui --work ..uild\windows-gui
```
