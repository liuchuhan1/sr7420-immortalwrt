# USB 持久安装与回退

`install --persistent` 在同一次安装中启用原厂测速插件自启和 USB 管理就绪策略。原厂启动并初始化硬件后，`dlspeed_monitor.sh` 启动 USB 启动器。第一次成功启动时，需要从另一台设备通过 SSH 确认。之后，同一套已确认的 USB 系统通过本机管理就绪检查即可完成确认。

## 安装

从已授权的 SR7420 原厂 root shell 执行以下命令。启动器和离线包须来自同一发行版。

```sh
# 复用已通过校验的安装，安排下次原厂启动后自动切换
sh sr7420-usb.sh install --persistent

# 新安装。先用 detect 读取 U 盘序列号，然后显式授权格式化
sh sr7420-usb.sh detect
sh sr7420-usb.sh install --persistent --device /dev/sda --serial SERIAL --erase \
  --offline sr7420-usb44-offline.tar.gz --boot
```

`--boot` 在安装验证完成后立即切换到 USB 系统。省略该选项时，可以等待下次原厂启动，也可以手动执行 `sh sr7420-usb.sh boot`。已安装且与当前启动器绑定的 USB 系统会直接复用。新安装在校验离线包、确认 `--erase` 和 U 盘序列号后才开始格式化。`--stable` 和 `--autostart` 是 `--persistent` 的兼容别名。

安装前会检查原厂系统的 SR7420 设备树、挂载布局、测速插件启动链和归档结构。遇到不支持的布局或其他工具管理的插件覆盖包会明确拒绝。插件覆盖包只把启动钩子加到原厂测速监控脚本，保留测速应用其余内容。本安装流程无需原厂登录凭据。

## 确认与回退

1. USB 系统启动后，从另一台设备测试 DHCP、SSH 和 LuCI。
2. 在已建立的 SSH 会话中运行 `/usr/sbin/sr7420-usb-confirm`。本版 USB 系统的管理确认和原厂交接恢复窗口为 300 秒。
3. 运行 `/usr/sbin/sr7420-usb-policy status` 检查状态。只有外部确认和本次启动的守护回执都已写入，状态才变为 `stable=confirmed`。

自动切换只接受安装时绑定的 USB 序列号和已校验的启动文件。USB 缺失、插有多块可移动磁盘、校验失败或存在 `boot-pending` 时，保留原厂系统。USB 启动后未能确认管理就绪时，守护脚本重启回原厂并保留 `boot-pending`。排除问题后，在原厂 shell 中运行 `sh sr7420-usb.sh boot --retry` 手动重试。恢复需要内核和硬件仍能执行重启，也可移除 USB 后重新上电。

## 停用与迁移

在原厂 root shell 中运行 `sh sr7420-usb.sh disable-persistent`。`disable-autostart` 也可使用。操作先停用启动钩子，再移除由本工具发布且校验匹配的测速插件覆盖包。如果覆盖包后来被更改，保留该文件并报告需要检查。USB 中的设置和启动状态可以继续用于手动启动。若也要撤销 USB 本地自动确认，在运行的 USB 系统中执行 `/usr/sbin/sr7420-usb-policy disable`。

安装会迁移本工具拥有的旧自启状态。旧版 nativeC 启动条目及其保存的登录文件必须先成功清理。对旧测速插件覆盖包则检查其与本工具的保存副本一致，随后在 `/Plugin/apps` 原子替换归档，将安装状态迁移到 `/Plugin/apps/.sr7420-usb-dlspeed` 并重新启用。中断后可重新运行同一安装命令。

早期版本的验收记录保存在仓库中。本版测速插件入口和 300 秒确认窗口需另行实机验证。已发布的 11 月 r2 系统归档继续使用其中原有的 USB 管理确认窗口。

- [历史稳定策略验收](../reports/r2/usb-stable-hardware-test.json)
- [历史 nativeC 自启验收](../reports/r2/usb-autostart-hardware-test.json)
