# SR7420 双核 USB 固件工具（Windows）

[下载 Windows x64 EXE](https://github.com/liuchuhan1/sr7420-immortalwrt/releases/download/usb44-woe-tx-smp-20261201/SR7420-USB44-SMP-GUI-v1.1.exe) · [SHA256 校验文件](https://github.com/liuchuhan1/sr7420-immortalwrt/releases/download/usb44-woe-tx-smp-20261201/SR7420-USB44-SMP-GUI-v1.1.sha256)

双击 EXE 即可运行，无需安装 Python。工具专用于 `usb44-woe-tx-smp-20261201`，内置这个预发行版的 launcher，并按固定 SHA256 验证双核固件和离线 ZIP。EXE 未做 Authenticode 签名。

1. 电脑接路由器 LAN1–3，使用 DHCP 自动获取 IPv4。保持路由器在原厂系统，填入原厂 LAN 地址及已有的 root Telnet 密码，也可导入先前保存的 `telnet-credentials.json`。在可信局域网中使用原厂明文 Telnet。Windows 防火墙需允许此工具在专用网络向路由器临时提供包文件。
2. 点击 **检测 U 盘**，按容量和序列号选中目标盘，再点 **预检所选 U 盘**。备份 U 盘后点 **安装双核固件…**。首次安装需要确认清空目标整盘。若需离线安装，先用 **下载…** 获取并保存本版 ZIP，然后选择该 ZIP。未选 ZIP 时由路由器联网获取固件。
3. 安装完成后点 **单次启动…**。如需配置 dlspeed 开机自启，选 **设置自启并启动…**。界面会尝试对连接路由器的 Windows 网卡续租 DHCP，并在五分钟窗口内核对 U 盘序列号、双核状态、LuCI 和 SSH 启动回执。已修改新系统 root 密码时，在启动前填入当前密码。可在原厂系统通过 **撤销原厂自启…** 关闭该设置。

v1.1 连接后在运行记录里显示当前原厂内核版本。版本号和读取失败均不会阻止 GUI 操作。启动器仍会核对设备、U 盘、CPU1 模块及 WOE 微码等安装条件。

Windows x64 EXE 已完成启动和内置 launcher 校验。USB 操作使用发布版安装器，组合包首次上机、断电冷启动和 dlspeed 自启仍待实机验证。

## 从源码构建

在 Windows 使用 Python 3.11 x64 和下列命令。构建脚本会获取并校验本发行的 launcher，也可用 `--launcher` 指定已下载文件。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe build_windows.py --output ..\dist\windows-gui --work ..\build\windows-gui
```
