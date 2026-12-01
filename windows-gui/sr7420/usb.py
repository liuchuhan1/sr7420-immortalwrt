"""Owner-operated SR7420 USB launcher operations over the existing root Telnet."""
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import io
import ipaddress
from pathlib import Path
import re
import secrets
import shlex
import socket
import tarfile
import threading

from .common import lan_host, require
from .telnet import PROMPT, Telnet
from .offline_package import (
    LAUNCHER_SHA256 as ARCHIVE_SHA256,
    cleanup_extracted_package,
    embedded_launcher,
    extract_verified_package,
)


MAX_ARCHIVE_SIZE = 8 * 1024 * 1024
MAX_FIRMWARE_SIZE = 48 * 1024 * 1024
HASH_TOOL_SIZE = 324136
HASH_TOOL_SHA256 = "8ff4bde2872b94cb1a451f12440478d83179b87ecd5a9345082747975e942bbd"
# hexdump returns two hex characters per byte plus one line ending per 32 bytes.
USB_RESPONSE_LIMIT = 2 * HASH_TOOL_SIZE + 2 * (HASH_TOOL_SIZE // 32 + 1) + 65536
DIRECT_TELNET_COMMAND_LIMIT = 1200
TELNET_COMMAND_CHUNK_SIZE = 192
SERIAL_PATTERN = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
USB_LINE = re.compile(
    r"^SR7420-USB: USB device=(/dev/sd[a-z]) serial=([A-Za-z0-9_.:-]{1,128}) "
    r"sectors=([0-9]{1,20}) vendor=(.{0,64}) model=(.{0,64})$"
)
EXISTING_SYSTEM = 'SR7420-USB: verified existing sr7420-usb44; no download or format needed'
ERASE_REQUIRED = 'SR7420-USB: ERROR: installation requires --erase; nothing has been erased'
NO_USB = 'SR7420-USB: ERROR: no removable USB disk detected; no disk has been changed'
BOOT_PENDING_ERROR = ('SR7420-USB: ERROR: previous USB boot was not confirmed ready; '
                      'stock system retained (manual --retry required)')
PROGRESS_MESSAGES = {
    'SR7420-GUI: verifying launcher': '正在校验路由器收到的启动器…',
    'SR7420-GUI: transferring hash tool': '原厂缺少 SHA256 工具，正在传送并校验配套工具…',
    'SR7420-GUI: reusing cached hash tool': '正在复用本次开机期间已校验的 SHA256 工具…',
    'SR7420-GUI: waiting for hash approval': '正在核对 SHA256 工具并等待电脑校验…',
    'SR7420-GUI: unmounting confirmed USB volumes': '正在卸载已确认的 USB 卷…',
    'SR7420-GUI: transferring offline firmware': '正在通过局域网传送离线固件…',
    'SR7420-USB: using offline bundle': '安装器正在校验离线固件…',
    'SR7420-USB: downloading bundle before touching the USB disk': '安装器正在下载固件…',
    EXISTING_SYSTEM: '已验证 U 盘上的现有系统，将保留该系统。',
    'SR7420-USB: ready; invoke the boot command from the stock system to switch kernels': 'U 盘系统已就绪。',
    'SR7420-USB: switching from the stock kernel to the USB-root system': '路由器正在切换到 U 盘系统…',
}
BOOT_HANDOFF = r"(?:^|[\r\n])SR7420-USB: switching from the stock kernel to the USB-root system[\r\n]"
INSTALLER_ERRORS = {
    'SR7420-USB: ERROR: USB serial does not match': 'U 盘序列号已变化，请重新检测。',
    'SR7420-USB: ERROR: bundle checksum mismatch; USB unchanged': '固件 SHA256 校验失败，U 盘未改动。',
    'SR7420-USB: ERROR: at least 256 MiB available RAM is required; disk unchanged':
        '路由器可用内存不足，U 盘未改动。',
}


class UsbBootPending(ValueError):
    """The stock launcher explicitly refused to switch because of a pending boot."""


def validate_usb_target(device, serial):
    require(re.fullmatch(r"/dev/sd[a-z]", device or "") is not None,
            "Select a whole USB disk from the detection list")
    require(SERIAL_PATTERN.fullmatch(serial or "") is not None,
            "Detected USB serial is invalid")
    return device, serial


def parse_detected_usb(text):
    devices = []
    for line in text.splitlines():
        match = USB_LINE.fullmatch(line.strip())
        if match:
            device, serial, sectors, vendor, model = match.groups()
            devices.append({
                "device": device,
                "serial": serial,
                "sectors": int(sectors),
                "vendor": vendor.strip(),
                "model": model.strip(),
            })
    return devices


def _router_reachable_local_ip(host):
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect((lan_host(host), 23))
        local_ip = probe.getsockname()[0]
    finally:
        probe.close()
    address = ipaddress.ip_address(local_ip)
    require(address.version == 4 and not address.is_loopback and not address.is_unspecified,
            "Cannot determine the LAN interface used to reach the router")
    return local_ip


def launcher_payloads(archive):
    """Read the launcher and extract only its pinned hash helper on the PC."""
    with archive.open("rb") as source:
        data = source.read(MAX_ARCHIVE_SIZE + 1)
    require(len(data) <= MAX_ARCHIVE_SIZE and hashlib.sha256(data).hexdigest() == ARCHIVE_SHA256,
            "启动器 SHA256 校验失败，已停止。")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as members:
        member = members.getmember("sha256")
        require(member.isfile() and member.size == HASH_TOOL_SIZE, "发布包中的 SHA256 工具格式不符。")
        with members.extractfile(member) as handle:
            helper = handle.read()
    require(hashlib.sha256(helper).hexdigest() == HASH_TOOL_SHA256,
            "发布包中的 SHA256 工具校验失败。")
    return {"launcher.tar.gz": data, "sha256": helper}


@contextmanager
def serve_private_files(host, files):
    """Serve only exact tokenized paths on the LAN interface; never log requests."""
    bind_ip = _router_reachable_local_ip(host)
    token = secrets.token_urlsafe(24)
    limits = {"launcher.tar.gz": MAX_ARCHIVE_SIZE, "firmware.tar.gz": MAX_FIRMWARE_SIZE, "sha256": HASH_TOOL_SIZE}
    payloads = {}
    for name, source in files.items():
        require(name in limits, "Unexpected transfer file")
        if isinstance(source, Path):
            with source.open("rb") as handle:
                data = handle.read(limits[name] + 1)
        else:
            data = bytes(source)
        require(0 < len(data) <= limits[name], "Invalid transfer file size")
        payloads[name] = data

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            prefix = "/" + token + "/"
            if self.client_address[0] != host or not self.path.startswith(prefix):
                self.send_error(404)
                return
            name = self.path[len(prefix):]
            data = payloads.pop(name, None)
            if data is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            try:
                self.end_headers()
                self.wfile.write(data)
            except OSError:
                pass

        def log_message(self, fmt, *args):
            return

    server = ThreadingHTTPServer((bind_ip, 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        yield lambda name: f"http://{bind_ip}:{port}/{token}/{name}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _q(value):
    return shlex.quote(str(value))


def send_remote_command(session, command, stage_id, pattern, seconds, on_data=None,
                        response_limit=65536, progress=None, *, handoff_pattern=None):
    """Stage oversized shell commands in protected RAM instead of sending one long line."""
    if handoff_pattern:
        pattern = f"{pattern}|{handoff_pattern}"
    if len(command) <= DIRECT_TELNET_COMMAND_LIMIT:
        session.send(command)
        return session.receive(pattern, seconds=seconds, on_data=on_data,
                               response_limit=response_limit)

    require(command.isascii() and "\r" not in command and "\n" not in command,
            "USB operation command cannot be transferred safely")
    path = "/var/sr7420-gui-command-" + stage_id
    staged = command
    chunks = [staged[i:i + TELNET_COMMAND_CHUNK_SIZE]
              for i in range(0, len(staged), TELNET_COMMAND_CHUNK_SIZE)]
    require(all("\n" not in chunk and "\r" not in chunk for chunk in chunks),
            "Invalid command chunk")
    ready = f"SR7420-GUI-COMMAND-READY-{stage_id}"
    session.send(
        "umask 077; p=" + _q(path) + "; [ ! -e \"$p\" ] && [ ! -L \"$p\" ] "
        "&& : >\"$p\" && chmod 600 \"$p\" "
        "&& printf '%s\\n' " + _q(ready)
    )
    response = session.receive(PROMPT, seconds=8)
    require(ready in response,
            "路由器未能建立私有命令暂存文件；USB 操作未执行。")

    try:
        for index, chunk in enumerate(chunks, 1):
            if progress and (index == 1 or index == len(chunks) or index % 8 == 0):
                progress(f"正在安全分段传送路由器命令（{index}/{len(chunks)}）…")
            marker = f"SR7420-GUI-COMMAND-CHUNK-{stage_id}-{index}"
            line = ("printf %s " + _q(chunk) + " >> " + _q(path)
                    + "; rc=$?; printf '\\n" + marker + ":%s\\n' \"$rc\"")
            require(len(line) <= 1024, "Router command chunk exceeds the safe Telnet line length")
            session.send(line)
            response = session.receive(PROMPT, seconds=8)
            require(re.search(r"(?:^|\n)" + re.escape(marker) + r":0\r?(?:\n|$)", response) is not None,
                    "路由器没有确认完整接收 USB 命令；命令未执行。")

        if progress:
            progress("命令已完整传送，正在由路由器执行…")
        executed = f"SR7420-GUI-COMMAND-EXECUTED-{stage_id}"
        session.send(
            "sh " + _q(path) + "; rc=$?; rm -f " + _q(path)
            + "; printf '\\n" + executed + ":%s\\n' \"$rc\""
        )
        response = session.receive(pattern, seconds=seconds, on_data=on_data,
                                   response_limit=response_limit)
        if handoff_pattern and re.search(handoff_pattern, response) and not re.search(PROMPT, response):
            # A kernel switch can take down the shell before its wrapper returns.
            return response
        require(re.search(r"(?:^|\n)" + re.escape(executed) + r":[0-9]{1,3}\r?(?:\n|$)", response)
                is not None, "路由器未确认 USB 命令执行结束。")
        return response
    except Exception:
        try:
            cleanup = f"SR7420-GUI-COMMAND-CLEAN-{stage_id}"
            session.send("rm -f " + _q(path) + "; printf '%s\\n' " + _q(cleanup))
            session.receive(PROMPT, seconds=2)
        except (OSError, TimeoutError, ValueError):
            pass
        raise


def inspect_usb_mounts(host, username, password, device, serial):
    """Read mountpoints for one validated USB disk without changing router state."""
    device, serial = validate_usb_target(device, serial)
    name = device.removeprefix("/dev/")
    script = "; ".join((
        "set -eu",
        f"disk={_q(name)}",
        "sys=/sys/class/block/$disk",
        "[ -b /dev/$disk ] && [ -d \"$sys\" ] && [ ! -e \"$sys/partition\" ] || exit 1",
        "[ \"$(cat \"$sys/removable\")\" = 1 ] || exit 1",
        "case \"$(readlink -f \"$sys/device\")\" in */usb[0-9]*/*) :;; *) exit 1;; esac",
        "p=$(readlink -f \"$sys/device\"); actual=",
        "while [ \"$p\" != / ] && [ -n \"$p\" ]; do "
        "if [ -r \"$p/serial\" ]; then actual=$(tr -d '\\r\\n' <\"$p/serial\"); break; fi; "
        "p=${p%/*}; [ -n \"$p\" ] || p=/; done",
        f"[ \"$actual\" = {_q(serial)} ] || exit 1",
        "printf '%s\\n' SR7420-MOUNT-CHECK-BEGIN",
        "for node in /sys/class/block/$disk /sys/class/block/$disk[0-9]*; do "
        "[ -r \"$node/dev\" ] || continue; devno=$(cat \"$node/dev\"); "
        "awk -v dev=\"$devno\" '$3==dev {print \"MOUNT:\" $5}' /proc/self/mountinfo; done",
        "printf '%s\\n' SR7420-MOUNT-CHECK-END",
    ))
    with closing(Telnet(host, 23)) as session:
        session.login(username, password)
        session.send("sh -c " + _q(script))
        response = session.receive(PROMPT, seconds=12)
    require("SR7420-MOUNT-CHECK-BEGIN" in response and "SR7420-MOUNT-CHECK-END" in response,
            "未能读取所选 U 盘的挂载状态；操作已停止。")
    paths = []
    inside = False
    for line in response.splitlines():
        line = line.strip()
        if line == "SR7420-MOUNT-CHECK-BEGIN":
            inside = True
        elif line == "SR7420-MOUNT-CHECK-END":
            break
        elif inside and line.startswith("MOUNT:"):
            mountpoint = line.removeprefix("MOUNT:")
            require(re.fullmatch(r"/(?:mnt|media)/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*", mountpoint)
                    is not None and ".." not in mountpoint.split("/"),
                    "所选 U 盘存在不安全挂载点；操作已停止。")
            if mountpoint not in paths:
                paths.append(mountpoint)
    return paths


def _unmount_selected_usb_lines(device, serial):
    """Build a guarded normal-unmount step for the previously confirmed disk."""
    name = device.removeprefix("/dev/")
    return [
        "phase=unmount_usb",
        "printf '%s\\n' 'SR7420-GUI: unmounting confirmed USB volumes'",
        "sys=/sys/class/block/" + _q(name),
        "[ -b " + _q(device) + " ] && [ -d \"$sys\" ] && [ ! -e \"$sys/partition\" ] || exit 48",
        "[ \"$(cat \"$sys/removable\")\" = 1 ] || exit 48",
        "case \"$(readlink -f \"$sys/device\")\" in */usb[0-9]*/*) :;; *) exit 48;; esac",
        "p=$(readlink -f \"$sys/device\"); actual=",
        "while [ \"$p\" != / ] && [ -n \"$p\" ]; do "
        "if [ -r \"$p/serial\" ]; then actual=$(tr -d '\\r\\n' <\"$p/serial\"); break; fi; "
        "p=${p%/*}; [ -n \"$p\" ] || p=/; done",
        "[ \"$actual\" = " + _q(serial) + " ] || exit 48",
        "mount_list=\"$d/mountpoints\"; : >\"$mount_list\"",
        "for node in /sys/class/block/" + _q(name) + " /sys/class/block/" + _q(name) + "[0-9]*; do "
        "[ -r \"$node/dev\" ] || continue; devno=$(cat \"$node/dev\"); "
        "awk -v dev=\"$devno\" '$3==dev {print $5}' /proc/self/mountinfo >>\"$mount_list\"; done",
        "while IFS= read -r mp; do [ -n \"$mp\" ] || continue; "
        "case \"$mp\" in /mnt/*|/media/*) :;; *) exit 47;; esac; "
        "case \"$mp\" in *[!A-Za-z0-9_./-]*|*/../*|*/..|../*) exit 47;; esac; "
        "umount \"$mp\" || exit 47; "
        "done <\"$mount_list\"; rm -f \"$mount_list\"",
        "for node in /sys/class/block/" + _q(name) + " /sys/class/block/" + _q(name) + "[0-9]*; do "
        "[ -r \"$node/dev\" ] || continue; devno=$(cat \"$node/dev\"); "
        "if awk -v dev=\"$devno\" '$3==dev {found=1} END {exit !found}' /proc/self/mountinfo; "
        "then exit 47; fi; done",
    ]


def build_remote_command(stage_id, launcher_url, archive_hash, action,
                         device=None, serial=None, firmware_url=None,
                         unmount_mounted=False, *, retry_previous_boot=False):
    require(re.fullmatch(r"[a-f0-9]{16,32}", stage_id or "") is not None,
            "Invalid temporary operation id")
    require(action in {"detect", "check", "install", "boot", "permanent", "clear-autostart"},
            "Unsupported USB operation")
    require(not retry_previous_boot or action == "boot", "USB retry requires a manual boot action")
    launcher_match = re.fullmatch(
        r"http://((?:[0-9]{1,3}\.){3}[0-9]{1,3}):([0-9]{1,5})/([A-Za-z0-9_-]{16,64})/launcher\.tar\.gz",
        launcher_url or "",
    )
    require(launcher_match is not None, "Invalid temporary launcher URL")
    try:
        bind_ip = ipaddress.ip_address(launcher_match.group(1))
        bind_port = int(launcher_match.group(2))
    except ValueError as exc:
        raise ValueError("Invalid temporary launcher URL") from exc
    require(bind_ip.is_private and not bind_ip.is_loopback and 1024 <= bind_port <= 65535,
            "Launcher transfer must use a private LAN address and unprivileged port")
    require(archive_hash == ARCHIVE_SHA256, "Unexpected USB launcher checksum")
    if action in {"check", "install", "boot", "permanent"}:
        validate_usb_target(device, serial)
    require(not unmount_mounted or action in {"check", "install", "boot", "permanent"},
            "USB unmount requires a selected disk action")
    if action == "install" and firmware_url is not None:
        firmware_match = re.fullmatch(
            r"http://((?:[0-9]{1,3}\.){3}[0-9]{1,3}):([0-9]{1,5})/([A-Za-z0-9_-]{16,64})/firmware\.tar\.gz",
            firmware_url,
        )
        require(firmware_match is not None and firmware_match.groups() == launcher_match.groups(),
                "Missing or inconsistent offline firmware transfer")

    directory = "/var/sr7420-gui-" + stage_id
    staging_kib = 72 * 1024 if firmware_url else 24 * 1024
    hash_tool_url = launcher_url.removesuffix("launcher.tar.gz") + "sha256"
    hash_cache = f"/tmp/sr7420-gui-sha256-{HASH_TOOL_SHA256[:16]}"
    script = [
        "set -eu",
        "umask 077",
        "stock_kernel=$(uname -r 2>/dev/null) || stock_kernel=",
        "printf '%s%s\\n' 'SR7420-GUI: stock-kernel=' \"$stock_kernel\"",
        "[ \"$(tr -d '\\000\\r\\n' </proc/device-tree/model)\" = 'ZTE 133' ] || exit 44",
        "d=" + _q(directory),
        "phase=prepare_temp; "
        f"trap 'rc=$?; if [ \"$rc\" -ne 0 ]; then printf \"\\nSR7420-GUI-ERROR-{stage_id}:%s:%s\\n\" \"$phase\" \"$rc\"; fi; "
        "umount \"$d\" 2>/dev/null || :; rmdir \"$d\" 2>/dev/null || :' EXIT",
        "mkdir -m 700 \"$d\"",
        "trap 'exit 143' HUP TERM",
        "phase=mount_temp",
        f"mount -t tmpfs -o size={staging_kib}k,mode=700 tmpfs \"$d\"",
        "phase=download_launcher",
        f"curl --fail --silent --show-error --connect-timeout 10 --max-time 180 "
        f"--max-filesize {MAX_ARCHIVE_SIZE} "
        + _q(launcher_url) + " -o \"$d/launcher.tar.gz\"",
        "printf '%s\\n' 'SR7420-GUI: verifying launcher'",
        "phase=verify_launcher",
        "if command -v sha256sum >/dev/null 2>&1; then sums=$(sha256sum \"$d/launcher.tar.gz\"); "
        "elif sums=$(busybox sha256sum \"$d/launcher.tar.gz\" 2>/dev/null); then :; "
        "elif command -v openssl >/dev/null 2>&1; then "
        "sums=$(openssl dgst -sha256 -r \"$d/launcher.tar.gz\"); "
        "else "
        f"cache_dir={_q(hash_cache)}; hash_helper=; "
        "if [ -d \"$cache_dir\" ] && [ ! -L \"$cache_dir\" ] "
        "&& [ -f \"$cache_dir/sha256\" ] && [ ! -L \"$cache_dir/sha256\" ] "
        f"&& [ \"$(stat -c '%u:%a' \"$cache_dir\" 2>/dev/null)\" = '0:700' ] "
        f"&& [ \"$(stat -c '%u:%a:%s' \"$cache_dir/sha256\" 2>/dev/null)\" = '0:700:{HASH_TOOL_SIZE}' ]; then "
        "hash_helper=\"$cache_dir/sha256\"; "
        "printf '%s\\n' 'SR7420-GUI: reusing cached hash tool'; "
        "else "
        "[ ! -e \"$cache_dir\" ] && [ ! -L \"$cache_dir\" ] || exit 45; "
        "printf '%s\\n' 'SR7420-GUI: transferring hash tool'; "
        "phase=download_hash_tool; "
        "command -v hexdump >/dev/null 2>&1 || exit 42; "
        f"curl --fail --silent --show-error --connect-timeout 10 --max-time 30 "
        f"--max-filesize {HASH_TOOL_SIZE} " + _q(hash_tool_url) + " -o \"$d/sha256\" || exit 45; "
        f"[ \"$(wc -c <\"$d/sha256\")\" -eq {HASH_TOOL_SIZE} ] || exit 45; "
        f"printf '\\n%s\\n' SR7420-GUI-HASH-BEGIN-{stage_id}; "
        "hexdump -v -e '32/1 \"%02x\" \"\\n\"' \"$d/sha256\" || exit 45; "
        f"printf '%s\\n' SR7420-GUI-HASH-END-{stage_id}; "
        "printf '%s\\n' 'SR7420-GUI: waiting for hash approval'; "
        "phase=readback_hash_tool; "
        "IFS= read -r approved || exit 45; "
        f"[ \"$approved\" = {stage_id} ] || exit 45; "
        "chmod 700 \"$d/sha256\" || exit 45; "
        # stat lets the next USB operation reuse the tool only if root-owned and sealed.
        "phase=cache_hash_tool; "
        "if command -v stat >/dev/null 2>&1; then "
        "mkdir -m 700 \"$cache_dir\" || exit 45; "
        "mv \"$d/sha256\" \"$cache_dir/sha256\" || exit 45; "
        "chmod 700 \"$cache_dir\" \"$cache_dir/sha256\" || exit 45; "
        "hash_helper=\"$cache_dir/sha256\"; "
        "else hash_helper=\"$d/sha256\"; fi; fi; "
        "phase=run_hash_tool; "
        "sums=$(\"$hash_helper\" \"$d/launcher.tar.gz\") || exit 46; fi",
        "phase=compare_launcher_hash",
        "actual=${sums%% *}",
        "[ \"$actual\" = " + _q(archive_hash) + " ] || exit 43",
        "phase=extract_launcher",
        "mkdir \"$d/launcher\"",
        "tar -xzf \"$d/launcher.tar.gz\" -C \"$d/launcher\"",
        "[ -x \"$d/launcher/sr7420-usb.sh\" ] && [ -x \"$d/launcher/sha256\" ]",
    ]
    installer = '"$d/launcher/sr7420-usb.sh"'
    if action == "detect":
        script.append("phase=run_installer")
        script.append("sh " + installer + " detect")
    elif action == "check":
        if unmount_mounted:
            script.extend(_unmount_selected_usb_lines(device, serial))
        script.append("phase=run_installer")
        script.append("sh " + installer + " install --device " + _q(device)
                      + " --serial " + _q(serial))
    elif action == "install":
        if firmware_url is not None:
            script.extend([
                "phase=download_firmware",
                "printf '%s\\n' 'SR7420-GUI: transferring offline firmware'",
                f"curl --fail --silent --show-error --connect-timeout 10 --max-time 600 "
                f"--max-filesize {MAX_FIRMWARE_SIZE} "
                + _q(firmware_url) + " -o \"$d/firmware.tar.gz\"",
            ])
        if unmount_mounted:
            script.extend(_unmount_selected_usb_lines(device, serial))
        script.append("phase=run_installer")
        install_args = ("sh " + installer + " install --device " + _q(device)
                        + " --serial " + _q(serial) + " --erase")
        if firmware_url is not None:
            install_args += " --offline \"$d/firmware.tar.gz\""
        script.append(install_args)
    elif action == "boot":
        if unmount_mounted:
            script.extend(_unmount_selected_usb_lines(device, serial))
        script.append("phase=run_installer")
        script.append("sh " + installer + " boot --device " + _q(device)
                      + " --serial " + _q(serial) + (" --retry" if retry_previous_boot else ""))
    elif action == "permanent":
        if unmount_mounted:
            script.extend(_unmount_selected_usb_lines(device, serial))
        script.extend([
            "phase=run_installer",
            "sh " + installer + " install --device " + _q(device) + " --serial "
            + _q(serial) + " --persistent",
        ])
    else:
        script.append("phase=run_installer")
        script.append("sh " + installer + " disable-autostart")
    return ("sh -c " + _q("; ".join(script))
            + f"; printf '\\nSR7420-GUI-DONE-{stage_id}:%s\\n' \"$?\"")


def usb_output_handler(session, stage_id, progress):
    """Verify the remote helper's bytes before allowing the stock shell to execute it."""
    pending = ""
    helper = None
    invalid = False
    begin = f"SR7420-GUI-HASH-BEGIN-{stage_id}"
    end = f"SR7420-GUI-HASH-END-{stage_id}"

    def on_data(chunk):
        nonlocal pending, helper, invalid
        *lines, pending = (pending + chunk).replace("\r", "\n").split("\n")
        for line in lines:
            line = line.strip()
            if line == begin:
                helper = bytearray()
                invalid = False
            elif helper is not None and line == end:
                verified = (not invalid and len(helper) == HASH_TOOL_SIZE
                            and hashlib.sha256(helper).hexdigest() == HASH_TOOL_SHA256)
                session.send(stage_id if verified else "reject")
                helper = None
            elif helper is not None and line:
                if not re.fullmatch(r"(?:[0-9a-f]{2}){1,32}", line):
                    invalid = True
                elif len(helper) + len(line) // 2 > HASH_TOOL_SIZE:
                    invalid = True
                else:
                    helper.extend(bytes.fromhex(line))
            elif progress and line.startswith('SR7420-GUI: stock-kernel='):
                version = line.partition('=')[2]
                if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+~-]{0,127}', version):
                    progress(f'当前原厂内核版本 {version}')
                else:
                    progress('当前原厂内核版本未能读取。')
            elif progress and line in PROGRESS_MESSAGES:
                progress(PROGRESS_MESSAGES[line])

    return on_data


def execute_usb_operation(host, username, password, action, device=None, serial=None,
                          offline_package=None, progress=None,
                          unmount_mounted=False, *, retry_previous_boot=False):
    """Execute one fixed launcher action; never retry automatically."""
    host = lan_host(host)
    require(username == "root", "USB installer requires an existing stock root Telnet credential")
    package_dir = extract_verified_package(offline_package) if offline_package else None
    try:
        archive = embedded_launcher()
        files = launcher_payloads(archive)
        if action == "install" and package_dir:
            files["firmware.tar.gz"] = package_dir / "firmware.tar.gz"
        session = Telnet(host, 23)
        try:
            if progress:
                progress("正在通过 root Telnet 登录原厂系统…")
            session.login(username, password)
            with serve_private_files(host, files) as url_for:
                stage_id = secrets.token_hex(12)
                command = build_remote_command(
                    stage_id,
                    url_for("launcher.tar.gz"),
                    ARCHIVE_SHA256,
                    action,
                    device=device,
                    serial=serial,
                    firmware_url=url_for("firmware.tar.gz") if action == "install" and package_dir else None,
                    unmount_mounted=unmount_mounted,
                    retry_previous_boot=retry_previous_boot,
                )
                timeout = 1200 if action == "install" else 300 if action == "permanent" else 240
                if progress:
                    labels = {
                        "detect": "正在检测原厂系统识别到的 USB 磁盘…",
                        "check": "正在检查 USB 身份、容量、挂载状态和已安装系统…",
                        "install": ("正在传送已校验的离线固件包并安装；目标 U 盘将被重新分区和格式化…"
                                    if package_dir else "正在安装固件；目标 U 盘将被重新分区和格式化…"),
                        "boot": "正在执行单次启动；Telnet 可能因网络切换而断开…",
                        "permanent": "正在设置 USB 确认策略与原厂开机自启…",
                        "clear-autostart": "正在撤销原厂开机自启（保留 U 盘系统）…",
                    }
                    progress(labels[action])
                report_chunk = usb_output_handler(session, stage_id, progress)
                try:
                    response = send_remote_command(
                        session, command, stage_id, PROMPT, timeout, on_data=report_chunk,
                        response_limit=USB_RESPONSE_LIMIT, progress=progress,
                        handoff_pattern=BOOT_HANDOFF if action == "boot" else None,
                    )
                except OSError:
                    if action == "boot":
                        raise ValueError("收到切换提示前 Telnet 已中断，无法确定启动结果。请先检查路由器状态。") from None
                    raise
                if action == "boot" and re.search(BOOT_HANDOFF, response) and not re.search(PROMPT, response):
                    # Keep the shell alive briefly for kexec; a returned prompt lets us report a failure.
                    try:
                        response += session.receive(PROMPT, seconds=3, on_data=report_chunk)
                    except OSError:
                        return "boot-handoff"
                return operation_result(action, response, stage_id, serial=serial)
        finally:
            session.close()
    finally:
        if package_dir:
            cleanup_extracted_package(package_dir)


def operation_result(action, response, stage_id, serial=None):
    lines = [line.strip() for line in response.splitlines()]
    marker = f"SR7420-GUI-DONE-{stage_id}:"
    error_marker = f"SR7420-GUI-ERROR-{stage_id}:"
    failures = [line[len(error_marker):] for line in lines if line.startswith(error_marker)]
    statuses = [line[len(marker):] for line in lines if line.startswith(marker)]
    require(len(statuses) == 1 and re.fullmatch(r"[0-9]{1,3}", statuses[0]) is not None,
            "没有收到安装器的完成状态。请先检查路由器及 U 盘状态。")
    status = int(statuses[0])
    if action == "boot" and status == 1 and failures == ["run_installer:1"] and BOOT_PENDING_ERROR in lines:
        raise UsbBootPending("上一次 U 盘启动未确认，启动器已保留原厂系统。")
    if action == "detect" and (status == 0 or (status == 1 and NO_USB in lines)):
        return parse_detected_usb(response)
    if action == "check" and status == 1 and ERASE_REQUIRED in lines:
        return "preflight-passed"
    if status == 42:
        raise ValueError("原厂系统无法读回配套 SHA256 工具，操作已停止。")
    if status == 43:
        raise ValueError("路由器收到的启动器 SHA256 不匹配，操作已停止。")
    if status == 44:
        raise ValueError("路由器设备型号与 SR7420 不匹配。")
    if status == 45:
        raise ValueError("配套 SHA256 工具传送或校验失败，请检查局域网连接后重试。")
    if status == 46:
        raise ValueError("已校验的 SHA256 工具无法运行；路由器未执行 USB 操作。")
    if status == 47:
        raise ValueError("已确认卸载所选 U 盘，但挂载点不安全或卷仍被占用；未继续操作。")
    if status == 48:
        raise ValueError("U 盘设备身份在操作前发生变化；未卸载或继续操作。请重新检测。")
    if status != 0:
        phase_names = {
            "prepare_temp": "准备临时目录",
            "mount_temp": "挂载临时 RAM 目录",
            "download_launcher": "下载启动器",
            "verify_launcher": "校验启动器",
            "download_hash_tool": "下载 SHA256 工具",
            "readback_hash_tool": "电脑核验 SHA256 工具",
            "cache_hash_tool": "缓存 SHA256 工具",
            "run_hash_tool": "运行 SHA256 工具",
            "compare_launcher_hash": "比对启动器 SHA256",
            "extract_launcher": "解包启动器",
            "download_firmware": "下载离线固件",
            "unmount_usb": "卸载已确认挂载的 U 盘",
            "run_installer": "执行 USB 安装器",
        }
        if len(failures) == 1:
            match = re.fullmatch(r"([a-z_]+):([0-9]{1,3})", failures[0])
            if match and int(match.group(2)) == status:
                phase = phase_names.get(match.group(1))
                if phase:
                    detail = []
                    for line in lines:
                        if not line.startswith(("SR7420-USB: ERROR:", "SR7420-AUTOSTART: ERROR:")):
                            continue
                        safe = re.sub(
                            r"(?i)\b(serial|password|credential|token|pin)\s*[:=]\s*[^\s,;]+",
                            r"\1=<redacted>", line,
                        )
                        if serial:
                            safe = safe.replace(serial, "<redacted>")
                        if "password" in safe.lower() or "credential" in safe.lower():
                            safe = re.sub(r"(?i)(password|credential)[^:]*:.*", r"\1: <redacted>", safe)
                        if safe not in detail:
                            detail.append(safe[:240])
                        if len(detail) == 3:
                            break
                    suffix = ("\n" + "\n".join(detail)) if detail else ""
                    raise ValueError(
                        f"USB 操作在“{phase}”阶段失败（退出码 {status}）。"
                        "请检查运行记录和设备状态。" + suffix
                    )
        for line in lines:
            if line in INSTALLER_ERRORS:
                raise ValueError(INSTALLER_ERRORS[line])
        raise ValueError(f"安装器返回错误（退出码 {status}）。请检查局域网连通性和 U 盘状态。")
    if action in {"check", "install"} and EXISTING_SYSTEM in lines:
        return "existing-system"
    if action == "check":
        raise ValueError("安装器未报告 U 盘预检结果。")
    if action == "boot":
        raise ValueError("安装器已返回原厂 shell，未完成系统切换。请先检查路由器状态。")
    return "complete"
