"""Windows front end for the pinned SR7420 USB44 SMP release with Telnet setup."""
import argparse
from datetime import datetime
import hashlib
import http.client
import json
import os
from pathlib import Path
import queue
import secrets
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from sr7420 import GUI_VERSION
from sr7420.codec import decode, encode
from sr7420.common import lan_host, require
from sr7420.config import MODEL, patch
from sr7420.confirmation import USB_PASSWORD, resolve_dhcp_adapter, wait_for_confirmation
from sr7420.offline_package import FIRMWARE_TAG, download_offline_package, embedded_launcher
from sr7420.telnet import RESTORE_WAIT_SECONDS, wait_for_telnet
from sr7420.usb import (UsbBootPending, execute_usb_operation, inspect_usb_mounts,
                        launcher_payloads, validate_usb_target)
from sr7420.web import Router


TITLE = f'SR7420 双核 USB 固件工具 v{GUI_VERSION}'
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
LABELS = {
    'detect': '检测 U 盘',
    'check': '预检所选 U 盘',
    'install': '安装双核固件…',
    'boot': '单次启动…',
    'permanent': '设置自启并启动…',
    'clear-autostart': '撤销原厂自启…',
}


def _restrict(path):
    """Restrict a result file/directory where the host OS exposes that API."""
    os.chmod(path, 0o700 if Path(path).is_dir() else 0o600)
    if os.name != 'nt':
        return
    account = os.environ.get('USERDOMAIN', '') + '\\' + os.environ.get('USERNAME', '')
    if not account.strip('\\'):
        raise OSError('Windows account name is unavailable')
    grants = ([account + ':(OI)(CI)F', '*S-1-5-18:(OI)(CI)F'] if Path(path).is_dir()
              else [account + ':F', '*S-1-5-18:F'])
    result = subprocess.run(
        ['icacls', str(path), '/inheritance:r', '/grant:r', *grants],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=NO_WINDOW, check=False,
    )
    if result.returncode != 0:
        raise OSError('Could not restrict result permissions with icacls')


def _new_result_dir(parent):
    parent = Path(parent).expanduser().resolve()
    require(parent.is_dir(), '结果父目录不存在。')
    if not getattr(sys, 'frozen', False):
        app_dir = Path(__file__).resolve().parent
        require(parent != app_dir and app_dir not in parent.parents,
                '请选择工具源码目录之外的结果父目录。')
    for _ in range(10):
        candidate = parent / ('sr7420-telnet-' + time.strftime('%Y%m%d-%H%M%S') + '-' + secrets.token_hex(4))
        try:
            candidate.mkdir()
        except FileExistsError:
            continue
        try:
            _restrict(candidate)
        except OSError:
            candidate.rmdir()
            raise
        return candidate
    raise OSError('Could not create a unique result directory')


def _write_private(path, data):
    path = Path(path)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        _restrict(path)
        with os.fdopen(descriptor, 'wb') as handle:
            descriptor = -1
            handle.write(data)
    except OSError:
        if descriptor >= 0:
            os.close(descriptor)
        path.unlink(missing_ok=True)
        raise


def _write_json(path, value):
    _write_private(path, (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))


def _rewrite_json(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + '.' + secrets.token_hex(6) + '.tmp')
    try:
        _write_private(temporary, (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _prepare_candidate(blob):
    xml, chunk_size = decode(blob)
    telnet_password = secrets.token_urlsafe(24)
    modified, changes = patch(xml, telnet_password)
    candidate = encode(modified, chunk_size)
    return candidate, telnet_password, changes


class UploadContext:
    def __init__(self, router, candidate):
        self.router = router
        self.candidate = candidate
        self.accepted = None
        self.decision = threading.Event()


class App:
    def __init__(self, root):
        self.root = root
        self.events = queue.Queue()
        self.busy = False
        self.context = None
        self.devices = []
        self.buttons = []
        self.entries = []
        self.countdown = None
        self.host = tk.StringVar(value='192.168.1.1')
        self.admin_password = tk.StringVar()
        self.output_parent = tk.StringVar(value=str(Path.home()))
        self.stock_secret = tk.StringVar()
        self.credentials_info = tk.StringVar(value='可直接填入密码、导入 JSON，或在“Telnet 配置”页生成')
        self.usb_secret = tk.StringVar()
        self.package = tk.StringVar()
        self.selected = tk.StringVar()
        self.status = tk.StringVar(value='等待开始。未开启 Telnet 请先在“Telnet 配置”页启用，或直接到“U 盘固件”页操作。')
        self._layout()
        root.after(100, self.process_events)
        root.protocol('WM_DELETE_WINDOW', self.close)

    def _layout(self):
        self.root.title(TITLE)
        self.root.minsize(700, 560)
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        pane = ttk.Frame(self.root, padding=14)
        pane.grid(sticky='nsew')
        pane.columnconfigure(0, weight=1)
        pane.rowconfigure(3, weight=1)

        ttk.Label(pane, text=TITLE, font=('Microsoft YaHei UI', 15, 'bold')).grid(row=0, column=0, sticky='w')
        ttk.Label(pane, text=f'绑定固件版本：{FIRMWARE_TAG}（不限制原厂版本，仅提示当前版本）').grid(
            row=1, column=0, sticky='w', pady=(2, 10))

        self.notebook = ttk.Notebook(pane)
        self.notebook.grid(row=2, column=0, sticky='ew')
        telnet_page = ttk.Frame(self.notebook, padding=10)
        usb_page = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(telnet_page, text='Telnet 配置')
        self.notebook.add(usb_page, text='U 盘固件')

        telnet_page.columnconfigure(1, weight=1)
        self._field(telnet_page, 0, '路由器 LAN IP', self.host)
        self._field(telnet_page, 1, '原厂管理员密码', self.admin_password, show='*')
        self._field(telnet_page, 2, '结果父目录', self.output_parent)
        self._button(telnet_page, '浏览…', self.choose_output).grid(row=2, column=2, padx=(8, 0), pady=4)
        warning = (
            '仅用于你拥有合法管理权限的 SR7420。不限制原厂固件版本，登录后台后仅在运行记录中提示当前版本。'
            '管理网页为明文 HTTP；程序会下载原配置、校验并生成仅修改 4 个 Telnet 字段的候选配置（WAN Telnet 保持关闭），'
            '经你确认后再提交恢复；提交后路由器可能重启。'
        )
        ttk.Label(telnet_page, text=warning, wraplength=620, justify='left').grid(
            row=3, column=0, columnspan=3, sticky='w', pady=(10, 10))
        self.start_telnet_button = self._button(
            telnet_page, '下载配置、生成 Telnet 并上传…', self.start_telnet)
        self.start_telnet_button.grid(row=4, column=0, columnspan=3, sticky='ew', pady=(2, 4))

        usb_page.columnconfigure(1, weight=1)
        self._field(usb_page, 0, '原厂 LAN IPv4', self.host)
        self._field(usb_page, 1, '原厂 root Telnet 密码', self.stock_secret, show='*')
        self._button(usb_page, '导入已有凭据…', self.import_credentials).grid(row=1, column=2, padx=(8, 0), pady=4)
        ttk.Label(usb_page, text='凭据来源').grid(row=2, column=0, sticky='w', pady=2)
        ttk.Label(usb_page, textvariable=self.credentials_info, wraplength=480).grid(
            row=2, column=1, columnspan=2, sticky='w', pady=2)
        self._field(usb_page, 3, '新系统 root 密码', self.usb_secret, show='*')
        ttk.Label(usb_page, text='留空用发行默认密码').grid(row=3, column=2, sticky='w', padx=(8, 0))
        self._field(usb_page, 4, '离线安装 ZIP（可选）', self.package, state='readonly')
        files = ttk.Frame(usb_page)
        files.grid(row=4, column=2, sticky='w', padx=(8, 0))
        for label, action in (('选择…', self.choose_package), ('下载…', self.download_package),
                              ('清除', lambda: self.package.set(''))):
            self._button(files, label, action).pack(side='left', padx=(0, 4))
        ttk.Label(usb_page, text='路由器上的 U 盘').grid(row=5, column=0, sticky='w', pady=4)
        self.combo = ttk.Combobox(usb_page, textvariable=self.selected, state='readonly')
        self.combo.grid(row=5, column=1, columnspan=2, sticky='ew', pady=4)
        operations = ttk.Frame(usb_page)
        operations.grid(row=6, column=0, columnspan=3, sticky='ew', pady=(8, 4))
        for column in range(3):
            operations.columnconfigure(column, weight=1)
        for index, (action, label) in enumerate(LABELS.items()):
            self._button(operations, label, lambda action=action: self.start(action)).grid(
                row=index // 3, column=index % 3, sticky='ew', padx=(0, 6), pady=2)

        log_frame = ttk.LabelFrame(pane, text='运行记录', padding=6)
        log_frame.grid(row=3, column=0, sticky='nsew', pady=(10, 0))
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)
        self.log = tk.Text(log_frame, height=10, width=78, state='disabled', wrap='word')
        self.log.grid(row=0, column=0, sticky='nsew')
        scroll = ttk.Scrollbar(log_frame, command=self.log.yview)
        scroll.grid(row=0, column=1, sticky='ns')
        self.log.configure(yscrollcommand=scroll.set)
        ttk.Label(pane, textvariable=self.status, wraplength=650).grid(
            row=4, column=0, sticky='w', pady=(8, 0))
        self.host.trace_add('write', lambda *_: self.update_devices([]))

    def _field(self, pane, row, label, variable, **options):
        ttk.Label(pane, text=label).grid(row=row, column=0, sticky='w', padx=(0, 12), pady=4)
        entry = ttk.Entry(pane, textvariable=variable, **options)
        entry.grid(row=row, column=1, sticky='ew', pady=4)
        self.entries.append((entry, options.get('state', 'normal')))
        return entry

    def _button(self, pane, label, action):
        button = ttk.Button(pane, text=label, command=action)
        self.buttons.append(button)
        return button

    def set_busy(self, busy):
        self.busy = busy
        for button in self.buttons:
            button.configure(state='disabled' if busy else 'normal')
        for entry, normal in self.entries:
            entry.configure(state='disabled' if busy else normal)
        self.combo.configure(state='disabled' if busy else 'readonly')

    def update_devices(self, devices):
        self.devices = devices
        self.combo.configure(values=[
            f"{disk['device']}  {disk['model']}  {disk['sectors'] / 2097152:.1f} GiB  {disk['serial']}"
            for disk in devices
        ])
        self.selected.set('')
        if len(devices) == 1:
            self.combo.current(0)

    def choose_output(self):
        selected = filedialog.askdirectory(parent=self.root, title='选择结果父目录', mustexist=True)
        if selected:
            self.output_parent.set(selected)

    def import_credentials(self):
        filename = filedialog.askopenfilename(parent=self.root, title='导入已有的原厂 root Telnet 凭据',
                                              filetypes=(('Telnet credentials', 'telnet-credentials.json'), ('JSON', '*.json')))
        if not filename:
            return
        try:
            with Path(filename).open('rb') as source:
                data = source.read(16385)
            require(len(data) <= 16384, '凭据文件过大。')
            config = json.loads(data)
            require(isinstance(config, dict) and config.get('username') == 'root'
                    and config.get('port') == 23, '需要 root / 23 的凭据文件。')
            host = lan_host(config.get('host'))
            secret = self.validate_secret(config.get('password'))
        except (OSError, TypeError, ValueError):
            messagebox.showerror(TITLE, '无法读取有效的 root Telnet 凭据文件。', parent=self.root)
            return
        self.host.set(host)
        self.stock_secret.set(secret)
        self.credentials_info.set(f'已导入：{filename}')
        self.record('已导入原厂 root Telnet 凭据；密码不会写入日志。')

    @staticmethod
    def validate_secret(value):
        require(isinstance(value, str) and 0 < len(value) <= 256
                and value.isascii() and value.isprintable(), '请填写已有的原厂 root Telnet 密码。')
        return value

    def choose_package(self):
        filename = filedialog.askopenfilename(parent=self.root, title='选择本版离线安装包',
                                              filetypes=(('ZIP', '*.zip'),))
        if filename:
            self.package.set(filename)

    def download_package(self):
        filename = filedialog.asksaveasfilename(parent=self.root, title='保存本版离线安装包',
                                                defaultextension='.zip', filetypes=(('ZIP', '*.zip'),),
                                                initialfile='SR7420-USB44-SMP-offline.zip')
        if filename:
            self.launch(lambda: ('package', download_offline_package(filename, self.progress)))

    def start_telnet(self):
        if self.busy:
            return
        try:
            host = lan_host(self.host.get().strip())
            admin_pw = self.admin_password.get()
            output_parent = self.output_parent.get().strip()
            require(admin_pw and output_parent, '请填写路由器 IP、原厂管理员密码和结果父目录。')
        except ValueError as exc:
            messagebox.showerror(TITLE, str(exc), parent=self.root)
            return
        self.set_busy(True)
        self.record('开始 Telnet 配置流程。管理员密码不会写入运行记录。')
        threading.Thread(target=self.telnet_worker, args=(host, admin_pw, output_parent), daemon=True).start()

    def telnet_worker(self, host, admin_pw, output_parent):
        router = None
        try:
            self.progress('正在登录路由器管理员账户…')
            router = Router(host)
            router.login(admin_pw)
            self.progress('管理员登录成功，正在读取设备型号和原厂固件版本…')
            identity = router.identity()
            model = identity.get('model') or '未知'
            firmware = identity.get('firmware') or '未知'
            self.progress(f'当前原厂设备型号：{model}，原厂固件版本：{firmware}')
            require(identity.get('model') == MODEL,
                    f'设备型号不在支持范围内（当前：{model}，预期：{MODEL}），已停止。')
            self.progress('已跳过固件版本限制，正在请求下载原始配置…')
            original = router.backup()
            self.progress(f'原始配置下载完成（{len(original)} 字节），正在校验并生成候选…')
            candidate, telnet_pw, changes = _prepare_candidate(original)
            self.progress('候选配置校验通过：仅修改 4 个 Telnet 字段，WAN Telnet 保持关闭。')
            result_dir = _new_result_dir(output_parent)
            self.progress('正在以受限权限保存原始配置、候选配置、报告和凭据…')
            _write_private(result_dir / 'original.bin', original)
            _write_private(result_dir / 'candidate.bin', candidate)
            report = {
                'status': 'PREPARED_NOT_APPLIED',
                'model': model,
                'firmware': firmware,
                'host': host,
                'original_sha256': hashlib.sha256(original).hexdigest(),
                'candidate_sha256': hashlib.sha256(candidate).hexdigest(),
                'original_bytes': len(original),
                'candidate_bytes': len(candidate),
                'changes': changes,
                'wan_telnet_enabled': False,
                'crc_and_roundtrip_verified': True,
                'warning': 'Configuration restore may reboot the router; preserve original.bin.',
            }
            _write_json(result_dir / 'candidate-report.json', report)
            cred_path = result_dir / 'telnet-credentials.json'
            _write_json(cred_path, {
                'host': host, 'port': 23, 'username': 'root', 'password': telnet_pw,
            })
            self.events.put(('credentials_ready', {'path': str(cred_path), 'host': host, 'password': telnet_pw}))
            context = UploadContext(router, candidate)
            self.context = context
            self.progress('文件已保存。等待确认是否上传；取消不会修改路由器配置。')
            self.events.put(('confirm_upload', context))
            context.decision.wait()
            if not context.accepted:
                router.close()
                self.events.put(('telnet_done', f'已取消上传。原始配置、候选文件和凭据已保存：{result_dir}'))
                return
            self.progress('正在提交配置恢复请求（不会重复上传）…')
            upload_accepted = False
            try:
                report['status'] = 'UPLOAD_IN_PROGRESS_DO_NOT_RETRY'
                _rewrite_json(result_dir / 'candidate-report.json', report)
                router.restore(candidate)
                upload_accepted = True
                self.events.put(('clear_admin_password', None))
                self.progress('路由器已接受配置，正在等待 LAN Telnet 可用…')
                router.close()
                report['status'] = 'UPLOAD_ACCEPTED_WAITING_TELNET'
                _rewrite_json(result_dir / 'candidate-report.json', report)
                last_update = 0

                def show_wait(elapsed):
                    nonlocal last_update
                    if elapsed - last_update >= 5:
                        last_update = elapsed
                        self.progress(f'等待 LAN Telnet 已用 {elapsed} 秒，最长等待 {RESTORE_WAIT_SECONDS} 秒。')

                verification = wait_for_telnet(host, telnet_pw, progress=show_wait)
                report['telnet_verification'] = verification
                report['status'] = ('UPLOAD_ACCEPTED_TELNET_VERIFIED' if verification == 'verified'
                                    else 'UPLOAD_ACCEPTED_CHECK_ROUTER')
                _rewrite_json(result_dir / 'candidate-report.json', report)
            except Exception:
                report['status'] = ('UPLOAD_ACCEPTED_CHECK_ROUTER' if upload_accepted
                                    else 'UPLOAD_RESULT_UNKNOWN_DO_NOT_RETRY')
                _rewrite_json(result_dir / 'candidate-report.json', report)
                raise
            self.events.put(('upload_result', (verification, str(cred_path))))
        except (ValueError, OSError, KeyError, TimeoutError, http.client.HTTPException) as exc:
            if router is not None:
                try:
                    router.close()
                except OSError:
                    pass
            self.events.put(('error', str(exc)))
        except Exception as exc:
            if router is not None:
                try:
                    router.close()
                except OSError:
                    pass
            self.events.put(('error', f'发生未预期错误（{type(exc).__name__}）。请检查结果目录中的状态报告；若上传请求可能已发出，不要盲目重试。'))
        finally:
            self.events.put(('clear_admin_password', None))

    def confirm_upload(self, context):
        answer = messagebox.askyesno(
            '确认上传',
            '原始配置已保存，候选配置也已通过校验。\n\n'
            '现在上传会修改路由器配置并可能导致重启和断网。\n'
            '确认继续上传？',
            default='no', parent=self.root,
        )
        context.accepted = answer
        context.decision.set()

    def start(self, action):
        try:
            host = lan_host(self.host.get().strip())
            secret = self.validate_secret(self.stock_secret.get())
            device = serial = None
            if action not in {'detect', 'clear-autostart'}:
                index = self.combo.current()
                require(0 <= index < len(self.devices), '请先检测并选择路由器上的目标 U 盘。')
                disk = self.devices[index]
                device, serial = validate_usb_target(disk['device'], disk['serial'])
        except (ValueError, TypeError) as exc:
            messagebox.showerror(TITLE, str(exc), parent=self.root)
            return
        package = self.package.get() or None
        usb_secret = self.usb_secret.get() or USB_PASSWORD
        if action in {'boot', 'permanent'}:
            self.usb_secret.set('')
        if action == 'detect':
            self.update_devices([])
        self.launch(lambda: self.operate(action, host, secret, device, serial, package, usb_secret))

    def launch(self, callback):
        if self.busy:
            return
        self.set_busy(True)

        def run():
            try:
                self.events.put(('done', callback()))
            except (OSError, ValueError, TimeoutError, http.client.HTTPException) as exc:
                self.events.put(('error', str(exc)))
            except Exception as exc:
                self.events.put(('error', f'操作中止（{type(exc).__name__}）。请检查路由器状态。'))

        threading.Thread(target=run, daemon=True).start()

    def progress(self, message):
        self.events.put(('log', message))

    def ask(self, message):
        result = queue.Queue(maxsize=1)
        self.events.put(('ask', (message, result)))
        return result.get()

    def operate(self, action, host, secret, device, serial, package, usb_secret):
        self.progress(LABELS[action].rstrip('…') + '…')
        prompts = {
            'install': f'首次安装会清空路由器上的整块 {device}（{serial}）。数据已备份并确认安装？',
            'boot': '启动所选 U 盘会短暂中断网络。确认切换并从电脑尝试确认启动？',
            'permanent': '为已安装的所选 U 盘配置原厂测速组件自启，然后切换并确认首次启动？',
            'clear-autostart': '撤销原厂开机自启并保留 U 盘系统？',
        }
        mounts = inspect_usb_mounts(host, 'root', secret, device, serial) if device else []
        if action in prompts and not self.ask(prompts[action]):
            return 'cancelled', None
        if mounts and not self.ask('下列卷已挂载。是否先普通卸载再继续？\n\n' + '\n'.join(mounts)):
            return 'cancelled', None

        def run(operation, *, unmount=False, retry=False):
            return execute_usb_operation(host, 'root', secret, operation, device=device, serial=serial,
                                         offline_package=package, progress=self.progress,
                                         unmount_mounted=unmount, retry_previous_boot=retry)

        if action not in {'boot', 'permanent'}:
            return action, run(action, unmount=bool(mounts))
        adapter = resolve_dhcp_adapter(host)
        if action == 'permanent':
            run('permanent', unmount=bool(mounts))
            self.progress('原厂自启已配置，正在启动以完成首次确认。')
        try:
            run('boot', unmount=bool(mounts) and action == 'boot')
        except UsbBootPending:
            if not self.ask('上一次启动未确认。是否对已选 U 盘手动重试一次？'):
                return 'cancelled', None
            run('boot', retry=True)
        return action, wait_for_confirmation(
            adapter, serial, action == 'permanent', usb_secret,
            countdown=lambda phase, deadline: self.events.put(('countdown', (phase, deadline))),
            progress=self.progress,
        )

    def record(self, message):
        self.status.set(message)
        timestamp = datetime.now().strftime('%H:%M:%S')
        self.log.configure(state='normal')
        self.log.insert('end', f'[{timestamp}] {message}\n')
        self.log.see('end')
        self.log.configure(state='disabled')

    def process_events(self):
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == 'ask':
                    message, result = value
                    result.put(messagebox.askyesno(TITLE, message, default='no', parent=self.root))
                elif kind == 'confirm_upload':
                    self.confirm_upload(value)
                elif kind == 'clear_admin_password':
                    self.admin_password.set('')
                elif kind == 'credentials_ready':
                    self.host.set(value['host'])
                    self.stock_secret.set(value['password'])
                    self.credentials_info.set(f"已自动载入：{value['path']}")
                    self.record('已将生成的 root Telnet 凭据自动填入“U 盘固件”页；密码不会显示或写入日志。')
                elif kind == 'log':
                    self.record(value)
                elif kind == 'countdown':
                    self.countdown = value
                elif kind == 'telnet_done':
                    self.countdown = None
                    self.context = None
                    self.set_busy(False)
                    self.record(value)
                elif kind == 'upload_result':
                    verification, cred_path = value
                    self.countdown = None
                    self.context = None
                    self.set_busy(False)
                    if verification == 'verified':
                        self.record('配置已生效，LAN Telnet 登录验证通过。')
                        self.notebook.select(1)
                        messagebox.showinfo(
                            'Telnet 配置完成',
                            '已使用新凭据登录路由器，并已自动填入“U 盘固件”页，可直接检测 U 盘。',
                            detail=cred_path, parent=self.root,
                        )
                    else:
                        summary = ('已连接 LAN Telnet，但新凭据未通过验证。' if verification == 'login-unverified'
                                   else '路由器已接受配置，等待 LAN Telnet 可用超时。')
                        self.record(summary)
                        messagebox.showwarning(
                            '配置待核验', summary + ' 请检查路由器和当前 LAN 连接，避免重复上传。',
                            detail=cred_path, parent=self.root,
                        )
                else:
                    self.countdown = None
                    self.context = None
                    self.set_busy(False)
                    if kind == 'error':
                        self.record('操作中止：' + value)
                        messagebox.showerror(TITLE, value, parent=self.root)
                    else:
                        self.complete(*value)
        except queue.Empty:
            pass
        if self.countdown:
            phase, deadline = self.countdown
            remaining = max(0, int(deadline - time.monotonic()))
            self.status.set(f'{phase}（剩余 {remaining} 秒）')
        self.root.after(100, self.process_events)

    def complete(self, action, result):
        if action == 'detect':
            self.update_devices(result)
            self.record(f'检测到 {len(result)} 块符合条件的 U 盘。')
        elif action == 'package':
            self.package.set(str(result))
            self.record('离线安装包已下载并通过 SHA256 校验。')
        elif action == 'cancelled':
            self.record('已取消后续操作。')
        elif action in {'boot', 'permanent'} and result != 'boot-confirmed':
            self.record('未收到完整确认回执，请检查路由器当前状态。')
        else:
            messages = {
                'check': 'U 盘预检通过。',
                'install': '双核 USB 固件已就绪。可点击“单次启动”。',
                'boot': '已验证双核上线并收到本次启动确认回执。',
                'permanent': '首次启动已确认，原厂开机自启已配置。',
                'clear-autostart': '原厂自启已撤销。',
            }
            self.record(messages[action])

    def close(self):
        if self.context is not None and not self.context.decision.is_set():
            self.context.accepted = False
            self.context.decision.set()
        if self.busy:
            messagebox.showinfo(TITLE, '请等待当前操作结束后再关闭窗口。', parent=self.root)
        else:
            self.root.destroy()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--self-test', type=Path, metavar='REPORT')
    args = parser.parse_args()
    root = tk.Tk()
    if args.self_test:
        root.withdraw()
    app = App(root)
    if args.self_test:
        root.update()
        assert set(launcher_payloads(embedded_launcher())) == {'launcher.tar.gz', 'sha256'}
        assert app.root.title() == TITLE and len(app.combo['values']) == 0
        assert app.notebook.index('end') == 2
        sample = b'<DB><Tbl name="T"><Row><DM name="A" val="1"/></Row></Tbl></DB>'
        assert decode(encode(sample, 65536))[0] == sample
        report = {
            'passed': True, 'tk': tk.TkVersion, 'release': FIRMWARE_TAG,
            'gui_version': GUI_VERSION, 'tabs': 2,
        }
        args.self_test.write_text(json.dumps(report), encoding='utf-8')
        root.destroy()
    else:
        root.mainloop()


if __name__ == '__main__':
    main()
