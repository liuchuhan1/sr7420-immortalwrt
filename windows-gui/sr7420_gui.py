"""Windows front end for the pinned SR7420 USB44 SMP release."""
import argparse
import json
from pathlib import Path
import queue
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from sr7420 import GUI_VERSION
from sr7420.common import lan_host, require
from sr7420.confirmation import USB_PASSWORD, resolve_dhcp_adapter, wait_for_confirmation
from sr7420.offline_package import FIRMWARE_TAG, download_offline_package, embedded_launcher
from sr7420.usb import (UsbBootPending, execute_usb_operation, inspect_usb_mounts,
                        launcher_payloads, validate_usb_target)


TITLE = f'SR7420 双核 USB 固件工具 v{GUI_VERSION}'
LABELS = {
    'detect': '检测 U 盘',
    'check': '预检所选 U 盘',
    'install': '安装双核固件…',
    'boot': '单次启动…',
    'permanent': '设置自启并启动…',
    'clear-autostart': '撤销原厂自启…',
}


class App:
    def __init__(self, root):
        self.root = root
        self.events = queue.Queue()
        self.busy = False
        self.devices = []
        self.buttons = []
        self.entries = []
        self.countdown = None
        self.host = tk.StringVar(value='192.168.1.1')
        self.stock_secret = tk.StringVar()
        self.usb_secret = tk.StringVar()
        self.package = tk.StringVar()
        self.selected = tk.StringVar()
        self.status = tk.StringVar(value='请填入已有的原厂 root Telnet 凭据，然后检测 U 盘。')
        self._layout()
        root.after(100, self.process_events)
        root.protocol('WM_DELETE_WINDOW', self.close)

    def _layout(self):
        self.root.title(TITLE)
        self.root.minsize(680, 520)
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        pane = ttk.Frame(self.root, padding=16)
        pane.grid(sticky='nsew')
        pane.columnconfigure(1, weight=1)
        pane.rowconfigure(8, weight=1)
        ttk.Label(pane, text=TITLE, font=('Microsoft YaHei UI', 16, 'bold')).grid(
            row=0, column=0, columnspan=3, sticky='w')
        ttk.Label(pane, text=FIRMWARE_TAG).grid(row=1, column=0, columnspan=3, sticky='w', pady=(2, 12))
        self._field(pane, 2, '原厂 LAN IPv4', self.host)
        self._field(pane, 3, '原厂 root Telnet 密码', self.stock_secret, show='*')
        self._button(pane, '导入已有凭据…', self.import_credentials).grid(row=3, column=2, padx=(8, 0))
        self._field(pane, 4, '新系统 root 密码', self.usb_secret, show='*')
        ttk.Label(pane, text='留空用发行默认密码').grid(row=4, column=2, padx=(8, 0))
        self._field(pane, 5, '离线安装 ZIP（可选）', self.package, state='readonly')
        files = ttk.Frame(pane)
        files.grid(row=5, column=2, sticky='w', padx=(8, 0))
        for label, action in (('选择…', self.choose_package), ('下载…', self.download_package),
                              ('清除', lambda: self.package.set(''))):
            self._button(files, label, action).pack(side='left', padx=(0, 4))
        ttk.Label(pane, text='路由器上的 U 盘').grid(row=6, column=0, sticky='w', pady=4)
        self.combo = ttk.Combobox(pane, textvariable=self.selected, state='readonly')
        self.combo.grid(row=6, column=1, columnspan=2, sticky='ew', pady=4)
        operations = ttk.Frame(pane)
        operations.grid(row=7, column=0, columnspan=3, sticky='ew', pady=(8, 10))
        for column in range(3):
            operations.columnconfigure(column, weight=1)
        for index, (action, label) in enumerate(LABELS.items()):
            self._button(operations, label, lambda action=action: self.start(action)).grid(
                row=index // 3, column=index % 3, sticky='ew', padx=(0, 6), pady=2)
        log_frame = ttk.LabelFrame(pane, text='运行记录', padding=6)
        log_frame.grid(row=8, column=0, columnspan=3, sticky='nsew')
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)
        self.log = tk.Text(log_frame, height=9, width=76, state='disabled', wrap='word')
        self.log.grid(row=0, column=0, sticky='nsew')
        scroll = ttk.Scrollbar(log_frame, command=self.log.yview)
        scroll.grid(row=0, column=1, sticky='ns')
        self.log.configure(yscrollcommand=scroll.set)
        ttk.Label(pane, textvariable=self.status, wraplength=630).grid(
            row=9, column=0, columnspan=3, sticky='w', pady=(8, 0))
        self.host.trace_add('write', lambda *_: self.update_devices([]))

    def _field(self, pane, row, label, variable, **options):
        ttk.Label(pane, text=label).grid(row=row, column=0, sticky='w', padx=(0, 12), pady=4)
        entry = ttk.Entry(pane, textvariable=variable, **options)
        entry.grid(row=row, column=1, sticky='ew', pady=4)
        self.entries.append((entry, options.get('state', 'normal')))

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

    def import_credentials(self):
        filename = filedialog.askopenfilename(parent=self.root, title='导入已有的原厂 root Telnet 凭据',
                                              filetypes=(('JSON', '*.json'),))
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
        self.record('已导入原厂 root Telnet 凭据。')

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
            except (OSError, ValueError, TimeoutError) as exc:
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
        self.log.configure(state='normal')
        self.log.insert('end', message + '\n')
        self.log.see('end')
        self.log.configure(state='disabled')

    def process_events(self):
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == 'ask':
                    message, result = value
                    result.put(messagebox.askyesno(TITLE, message, default='no', parent=self.root))
                elif kind == 'log':
                    self.record(value)
                elif kind == 'countdown':
                    self.countdown = value
                else:
                    self.countdown = None
                    self.set_busy(False)
                    if kind == 'error':
                        self.record('操作中止。')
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
        report = {'passed': True, 'tk': tk.TkVersion, 'release': FIRMWARE_TAG, 'gui_version': GUI_VERSION}
        args.self_test.write_text(json.dumps(report), encoding='utf-8')
        root.destroy()
    else:
        root.mainloop()


if __name__ == '__main__':
    main()
