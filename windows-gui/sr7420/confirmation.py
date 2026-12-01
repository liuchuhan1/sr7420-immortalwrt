"""Computer-side DHCP and SSH confirmation for the published USB44 SMP system."""
from dataclasses import dataclass
import http.client
import ipaddress
import os
from pathlib import Path
import re
import shlex
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import urlencode

import paramiko

from .common import lan_host, require


USB_HOST = "192.168.77.1"
USB_SUBNET = ipaddress.IPv4Network("192.168.77.0/24")
USB_PASSWORD = "password"  # Default documented in the pinned SMP release.
WAIT_SECONDS = 300
RENEW_SECONDS = 8
POWERSHELL_PREFIX = "$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.Encoding]::UTF8; "
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass(frozen=True)
class DhcpAdapter:
    index: int
    alias: str


def _system_exe(name):
    return str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / name)


def _powershell(script, timeout):
    return subprocess.run(
        [_system_exe("WindowsPowerShell/v1.0/powershell.exe"), "-NoProfile", "-NonInteractive",
         "-Command", POWERSHELL_PREFIX + script],
        capture_output=True, encoding="utf-8", errors="replace", timeout=timeout,
        creationflags=NO_WINDOW, check=False,
    )


def resolve_dhcp_adapter(stock_host):
    """Use the route to the stock router to select the sole adapter we can renew."""
    require(sys.platform == "win32", "启动自动确认需要 Windows DHCP 网卡。")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect((lan_host(stock_host), 23))
        address = str(ipaddress.IPv4Address(probe.getsockname()[0]))
    script = (
        f"$a=Get-NetIPAddress -AddressFamily IPv4 -IPAddress '{address}'; "
        "if (@($a).Count -ne 1) { exit 2 }; "
        "$i=Get-NetIPInterface -AddressFamily IPv4 -InterfaceIndex $a.InterfaceIndex; "
        "if ($i.Dhcp -ne 'Enabled') { exit 3 }; "
        "[Console]::WriteLine([string]$i.InterfaceIndex + '|' + $i.InterfaceAlias)"
    )
    try:
        result = _powershell(script, 10)
        require(result.returncode == 0, "未找到连接原厂路由器的 DHCP 网卡。请将电脑连接 LAN1–3 并启用自动获取 IPv4。")
        index, alias = result.stdout.strip().split("|", 1)
        require(index.isascii() and index.isdecimal() and alias.isprintable()
                and not alias.startswith(("/", "-")) and not any(char in alias for char in '*?"'),
                "无法识别用于 DHCP 续租的网卡名称。")
        return DhcpAdapter(int(index), alias)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("读取 Windows DHCP 网卡超时。") from exc


def _dhcp_address(adapter, timeout):
    result = _powershell(
        f"Get-NetIPAddress -AddressFamily IPv4 -InterfaceIndex {adapter.index} -ErrorAction SilentlyContinue "
        "| Where-Object { $_.PrefixOrigin -eq 'Dhcp' -and $_.AddressState -eq 'Preferred' } "
        "| ForEach-Object { [Console]::WriteLine($_.IPAddress) }", timeout,
    )
    if result.returncode == 0:
        for line in result.stdout.splitlines():
            try:
                address = ipaddress.IPv4Address(line.strip())
            except ValueError:
                continue
            if address in USB_SUBNET and str(address) != USB_HOST and address.packed[-1] not in (0, 255):
                return str(address)
    return None


def _renew(adapter):
    return subprocess.Popen(
        [_system_exe("ipconfig.exe"), "/renew", adapter.alias],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=NO_WINDOW,
    )


def _finish_renew(process):
    if process is not None and process.poll() is None:
        try:
            process.kill()
            process.wait(timeout=0.5)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            pass


class RetryConfirmation(Exception):
    """Services or the boot guard are still starting."""


def _read_ssh(client, command, deadline):
    channel = client.get_transport().open_session(timeout=_remaining(deadline))
    try:
        channel.settimeout(_remaining(deadline))
        channel.exec_command(command)
        output = bytearray()
        while True:
            delay = _remaining(deadline)
            if channel.recv_ready():
                output.extend(channel.recv(1024))
                require(len(output) <= 4096, "新系统返回了异常的 SSH 状态。")
            elif channel.exit_status_ready():
                return channel.recv_exit_status(), output.decode("utf-8", "replace").strip()
            else:
                time.sleep(min(0.1, delay))
    finally:
        channel.close()


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return remaining


def _check_luci(source, password, deadline):
    connection = http.client.HTTPConnection(USB_HOST, timeout=min(2, _remaining(deadline)),
                                            source_address=(source, 0))
    try:
        connection.request("POST", "/cgi-bin/luci/admin/network/network",
                           body=urlencode({"luci_username": "root", "luci_password": password}),
                           headers={"Content-Type": "application/x-www-form-urlencoded"})
        response = connection.getresponse()
        authenticated = any(name.lower() == "set-cookie" and re.match(r"sysauth(?:_http)?=[^;\s]+", value)
                            for name, value in response.getheaders())
        if response.status not in (200, 302, 303) or not authenticated:
            raise RetryConfirmation
    finally:
        connection.close()


class UsbConfirmation:
    """Check the selected disk over SSH, submit once per boot and verify the guard receipt."""

    def __init__(self, serial, stable, password, progress):
        self.serial = serial
        self.stable = stable
        self.password = password
        self.progress = progress
        self.submitted = None
        self.receipt = None
        self.host_key = None

    def check(self, source, budget):
        deadline = time.monotonic() + budget
        with socket.create_connection((USB_HOST, 22), min(1.5, budget), (source, 0)) as peer:
            timer = threading.Timer(_remaining(deadline), _shutdown, args=(peer,))
            timer.daemon = True
            timer.start()
            try:
                with paramiko.SSHClient() as client:
                    client.load_system_host_keys()
                    if self.host_key is not None:
                        client.get_host_keys().add(USB_HOST, self.host_key.get_name(), self.host_key)
                        client.set_missing_host_key_policy(paramiko.RejectPolicy())
                    else:
                        # Fresh installs generate a host key. Keep the first key in memory for this boot.
                        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
                    client.connect(USB_HOST, sock=peer, username="root", password=self.password,
                                   timeout=min(2, _remaining(deadline)), banner_timeout=2, auth_timeout=2,
                                   channel_timeout=2, allow_agent=False, look_for_keys=False)
                    self.host_key = client.get_transport().get_remote_server_key()
                    self._check_boot(client, source, deadline)
            finally:
                timer.cancel()

    def _check_boot(self, client, source, deadline):
        status, boot_id = _read_ssh(client,
            "test -x /usr/sbin/sr7420-usb-confirm || exit 2; "
            f"test \"$(cat /etc/sr7420-usb-serial)\" = {shlex.quote(self.serial)} || exit 3; "
            "cat /proc/sys/kernel/random/boot_id", deadline)
        if status == 3:
            raise ValueError("SSH 登录的系统与所选 U 盘序列号不匹配，已停止自动确认。")
        if status != 0 or re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", boot_id) is None:
            raise RetryConfirmation
        status, cpus = _read_ssh(client, 'cat /sys/devices/system/cpu/online', deadline)
        if status != 0 or cpus != '0-1':
            raise RetryConfirmation
        status, _ = _read_ssh(client,
            "grep -q '^READY externally confirmed .* boot=" + boot_id + "$' /boot-state/stages.log", deadline)
        if status != 0:
            if self.submitted != boot_id:
                _check_luci(source, self.password, deadline)
                status, _ = _read_ssh(client, "/usr/sbin/sr7420-usb-confirm", deadline)
                if status != 0:
                    raise RetryConfirmation
                self.submitted = boot_id
                self.progress("SSH 已提交本次启动确认，正在等待读取回退守护的回执。")
            raise RetryConfirmation
        if self.receipt != boot_id:
            self.receipt = boot_id
            if self.stable:
                self.progress("已收到本次启动回执，正在检查 stable 状态是否已写入。")
        if self.stable:
            status, output = _read_ssh(client, "/usr/sbin/sr7420-usb-policy status", deadline)
            if status != 0 or "SR7420-STABLE: stable=confirmed" not in output.splitlines():
                raise RetryConfirmation


def _shutdown(peer):
    try:
        peer.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def wait_for_confirmation(adapter, serial, stable, password, countdown, progress):
    """Show the handoff, periodically renew DHCP and wait for the current boot receipt."""
    start = time.monotonic()
    deadline = start + WAIT_SECONDS
    next_renew = start
    renew_process = None
    renew_attempts = 0
    confirmation = UsbConfirmation(serial, stable, password, progress)
    waiting_phase = "等待电脑获得 192.168.77.x DHCP 地址"
    last_phase = waiting_phase
    progress(waiting_phase + "…")
    countdown(waiting_phase, deadline)
    try:
        while time.monotonic() < deadline:
            now = time.monotonic()
            if renew_process is not None and (status := renew_process.poll()) is not None:
                if status != 0:
                    progress("本次 DHCP 续租尚未成功，将继续等待并重试。")
                renew_process = None
            if now >= next_renew:
                _finish_renew(renew_process)
                renew_process = None
                try:
                    renew_process = _renew(adapter)
                    renew_attempts += 1
                    progress(f"已请求第 {renew_attempts} 次 DHCP 续租（ipconfig /renew）。")
                except OSError:
                    progress("无法启动 ipconfig /renew，继续检测 Windows 的 DHCP 地址。")
                next_renew = now + RENEW_SECONDS
            try:
                address = _dhcp_address(adapter, min(3, _remaining(deadline)))
            except (OSError, subprocess.TimeoutExpired):
                address = None
            phase = "已获取 DHCP 地址，正在检查 LuCI、SSH 和启动回执" if address else waiting_phase
            if phase != last_phase:
                progress(phase + "…")
                last_phase = phase
                countdown(phase, deadline)
            remaining = deadline - time.monotonic()
            if address and remaining >= 4:
                try:
                    confirmation.check(address, min(7, remaining))
                    return "boot-confirmed"
                except paramiko.BadHostKeyException as exc:
                    raise ValueError("新系统的 SSH 主机密钥与电脑记录不一致，已停止自动确认。") from exc
                except paramiko.AuthenticationException as exc:
                    raise ValueError("新系统拒绝了 SSH 登录。请使用当前 root 密码手动确认本次启动。") from exc
                except (OSError, EOFError, paramiko.SSHException, http.client.HTTPException, RetryConfirmation):
                    pass
            time.sleep(max(0, min(1, deadline - time.monotonic())))
        return "stable-unconfirmed" if stable and confirmation.receipt else "boot-unconfirmed"
    finally:
        _finish_renew(renew_process)
