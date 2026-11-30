#!/usr/bin/env python3
"""Exercise fresh and existing USB installs with a simulated stock shell."""
import hashlib
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'tools'))
from stable_payload import AUTOSTART_FILES, autostart_payload, stable_payload

SHELL = os.environ.get('SR7420_TEST_SHELL', 'sh')
BUNDLE = 'a' * 64
SERIAL = 'SYNTHETIC-USB'
WOE_BLOB = b'synthetic WOE firmware for stock import tests'
WOE_REL = 'lib/firmware/zte/zx279133/mcode_qca9224_v2.bin'
SERVICE_LINK = 'root/etc/rc.d/S12sr7420-usb-policy'

SHIM = r'''
id() { [ "$*" = '-u' ] && printf '0\n'; }
uname() { [ "$*" = '-r' ] && cat ./stock-kernel; }
readlink() {
 if [ "$*" = '-f ./sys/class/block/sda/device' ]; then
  printf '%s\n' ./sys/devices/usb1/fixture
 else command readlink "$@"; fi
}
unexpected() { printf '%s\n' "$*" >>./unexpected; exit 78; }
curl() { unexpected curl; }
tar() { [ -e ./simulate-format ] || unexpected tar; command tar "$@"; }
mknod() { unexpected mknod; }
busybox() {
 [ "$*" = --list ] || unexpected "busybox $*"
 if [ -f ./no-setsid ]; then printf '%s\n' sh; else printf '%s\n' setsid; fi
}
sync() { :; }
sleep() {
 [ "$*" = 2 ] || unexpected "sleep $*"
 printf '%s\n' "$1" >>./enumeration-waits
 if [ -f ./delayed-partition ]; then
  mv ./delayed-partition ./sys/class/block/sda2/dev
 fi
 if [ -f ./disable-during-wait ]; then rm -f ./autostart/enabled; fi
}
mount() {
 case "$*" in
 '-t tmpfs -o size=196608k,mode=700 tmpfs ./var/sr7420-usb-work.'[0-9]*) :;;
 '-t ext4 -o ro,noload /dev/sda1 ./boot'|'-t ext4 -o ro,noload /dev/sda2 ./root'|\
 '-t ext4 -o rw /dev/sda1 ./boot'|'-t ext4 -o rw /dev/sda2 ./root') :;;
 *) unexpected "mount $*";;
 esac
 printf '%s\n' "$*" >>./mount-calls
}
umount() {
 case "$*" in
 ./boot|./root) :;;
 ./var/sr7420-usb-work.[0-9]*)
  rm -f "$1/policy-identity"
  if [ -e ./simulate-format ]; then
   rm -rf "$1/unpack" "$1/device-firmware"
   rm -f "$1/archive.names" "$1/device-board.dtb" "$1/woe-microcode"
  fi;;
 *) unexpected "umount $*";;
 esac
}
'''
WINDOWS_MODE_SHIM = r'''
# Windows fixtures cannot model ext4 modes. Keep real file creation and symlinks.
mkdir() {
 if [ "$1" = -m ]; then [ "$2" = 700 ] || unexpected "mkdir $*"; shift 2; fi
 command mkdir "$@"
}
chmod() { case "$1" in 644|755) :;; *) unexpected "chmod $*";; esac; }
'''


class USBStableInstall(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='sr7420-stable-install-')
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.env = os.environ.copy()
        if os.name == 'nt':
            # MSYS can store Unix symlinks without Windows symlink privileges.
            self.env['MSYS'] = 'winsymlinks:sys'
        data = {
            'stock-kernel': '5.4.999\n', 'proc/device-tree/model': 'ZTE 133\0',
            'proc/device-tree/compatible': 'zte,133\0',
            'proc/mounts': 'root / jffs2 ro 0 0\nram /var tmpfs rw 0 0\n',
            'proc/meminfo': 'MemAvailable: 500000 kB\n', 'proc/self/mountinfo': '',
            'proc/swaps': '', 'sys/kernel/kexec_loaded': '0\n',
            'autostart/enabled': 'sr7420-usb44-dlspeed\n',
            'autostart/usb-serial': SERIAL + '\n',
            'autostart/usb-pin': ':'.join(['0' * 64] * 4) + '\n',
            'sys/class/block/sda/device/vendor': 'SYNTHETIC\n',
            'sys/class/block/sda/device/model': 'USB\n',
            'sys/class/block/sda/removable': '1\n', 'sys/class/block/sda/ro': '0\n',
            'sys/class/block/sda/queue/logical_block_size': '512\n',
            'sys/class/block/sda/size': '4194304\n',
            'sys/class/block/sda/dev': '8:0\n', 'sys/class/block/sda1/dev': '8:1\n',
            'sys/class/block/sda2/dev': '8:2\n', 'dev/sda': '', 'dev/sda1': '', 'dev/sda2': '',
            'sys/devices/usb1/fixture/serial': SERIAL + '\n',
            'boot/release-id': 'sr7420-usb44\n', 'boot/usb-serial': SERIAL + '\n',
            'boot/bundle-sha256': BUNDLE + '\n', 'boot/boot-pending': 'sr7420-usb44\n',
            'boot/board.dtb': 'fixture DTB', 'boot/Image': 'fixture kernel',
            'boot/kexec': '#!/bin/sh\nexit 77\n', 'boot/pci-quiesce': '#!/bin/sh\nexit 77\n',
            'root/sbin/init': '#!/bin/sh\nexit 77\n',
            'root/usr/sbin/sr7420-ram-init': '#!/bin/sh\nexit 77\n',
            'root/etc/sr7420-usb-release': 'sr7420-usb44\n',
            'root/etc/sr7420-usb-serial': SERIAL + '\n', 'root/etc/device.bin': 'fixture calibration',
            'root/etc/config/network': 'fixture preserved configuration\n',
        }
        for name, value in data.items():
            self.write(name, value.encode())
        for name in ['boot/kexec', 'boot/pci-quiesce', 'root/sbin/init', 'root/usr/sbin/sr7420-ram-init']:
            (self.work / name).chmod(0o755)
        for name in ['root/etc/init.d', 'root/etc/rc.d', 'tmp', 'var']:
            (self.work / name).mkdir()
        self.manifest('boot', 'boot/boot.sha256', ['Image', 'kexec', 'pci-quiesce'])
        self.manifest('boot', 'boot/device.sha256', ['board.dtb'])
        self.manifest('root', 'boot/root.sha256', ['sbin/init', 'usr/sbin/sr7420-ram-init'])
        self.manifest('root', 'root/etc/sr7420-device.sha256', ['etc/device.bin'])
        for name, (payload, _) in stable_payload(REPO).items():
            self.write('policy/' + name, payload)
        self.autostart_fixture()

        source = (REPO / 'installer/sr7420-usb.sh.in').read_text(encoding='utf-8')
        source = source.replace('mkdir "$WORK/boot" "$WORK/root"', ':')
        source = source.replace('"$n" -lt 75', '"$n" -lt 3')
        for original, fixture in {
            '__BUNDLE_SHA256__': BUNDLE, '__BUNDLE_URL__': 'https://example.invalid/bundle.tar.gz',
            '/sys/class/block': './sys/class/block', '/proc/device-tree/model': './proc/device-tree/model',
            '/proc/self/mountinfo': './proc/self/mountinfo', '/proc/meminfo': './proc/meminfo',
            '/proc/swaps': './proc/swaps', '/tmp/sr7420-usb.lock': './tmp/sr7420-usb.lock',
            '/sys/kernel/kexec_loaded': './sys/kernel/kexec_loaded', '/sbin/reboot': './stock-reboot',
            '/Plugin/apps/.sr7420-usb-dlspeed': './autostart',
            '/proc/device-tree/compatible': './proc/device-tree/compatible',
            '/proc/mounts': './proc/mounts', '__WOE_TX__': '0',
            '__SMP__': '0', '__PARK_SHA256__': '0', '__STOCK_LAYOUT_SHA256__': '0',
            '/var/sr7420-usb-work.': './var/sr7420-usb-work.',
            '$WORK/boot': './boot', '$WORK/root': './root',
            '-b "/dev/$name"': '-f "./dev/$name"',
        }.items():
            source = source.replace(original, fixture)
        shebang, body = source.split('\n', 1)
        shim = SHIM + (WINDOWS_MODE_SHIM if os.name == 'nt' else '')
        self.write('sr7420-usb.sh', (shebang + '\nexport PATH=/usr/sbin:/usr/bin:/sbin:/bin\n' + shim + body).encode())

    def write(self, name, data):
        path = self.work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def manifest(self, base, output, names):
        lines = [f'{hashlib.sha256((self.work / base / n).read_bytes()).hexdigest()}  {n}\n' for n in names]
        self.write(output, ''.join(lines).encode())

    def run_installer(self, args=('install', '--persistent'), expected=0, input_text=None):
        result = subprocess.run([SHELL, './sr7420-usb.sh', *args], cwd=self.work,
                                env=self.env, input=input_text, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, expected, (result.stdout, result.stderr))
        self.assertFalse((self.work / 'unexpected').exists())
        self.assertFalse((self.work / 'tmp/sr7420-usb.lock').exists())
        self.assertEqual(list((self.work / 'var').rglob('*')), [], (result.stdout, result.stderr))
        return result.stdout + result.stderr

    def test_install_reuses_r2_and_preserves_existing_files(self):
        protected = ['boot/Image', 'boot/root.sha256', 'boot/boot-pending',
                     'root/etc/config/network', 'root/etc/device.bin']
        before = [(self.work / p).read_bytes() for p in protected]
        self.assertIn('no download or format needed', self.run_installer())
        self.assertEqual(before, [(self.work / p).read_bytes() for p in protected])
        request = (self.work / 'boot/stable-request').read_bytes()
        self.assertRegex(request, rb'^[0-9a-f]{64}\n$')
        self.assertFalse((self.work / 'boot/stable-confirmed').exists())
        link = subprocess.check_output([SHELL, '-c', f'test -L ./{SERVICE_LINK} && readlink ./{SERVICE_LINK}'],
                                       cwd=self.work, env=self.env, text=True, timeout=10)
        self.assertEqual(link.strip(), '../init.d/sr7420-usb-policy')
        for name, (data, _) in stable_payload(REPO).items():
            target = 'etc/sr7420-policy.sha256' if name == 'policy.sha256' else name
            self.assertEqual((self.work / 'root' / target).read_bytes(), data)
        self.assertIn('previous USB boot was not confirmed ready', self.run_installer(('boot',), expected=1))

    def test_smp_verification_requires_both_pinned_boot_manifest_entries(self):
        module = b'synthetic CPU1 park module'
        checker = b'#!/bin/sh\nexit 77\n'
        self.write('boot/sr7420_cpu1_park.ko', module)
        self.write('boot/stock-module-layout', checker)
        (self.work / 'boot/stock-module-layout').chmod(0o755)
        installer = self.work / 'sr7420-usb.sh'
        script = installer.read_text().replace('SMP=0', 'SMP=1')
        script = script.replace('PARK_SHA=0', 'PARK_SHA=' + hashlib.sha256(module).hexdigest())
        script = script.replace('LAYOUT_SHA=0', 'LAYOUT_SHA=' + hashlib.sha256(checker).hexdigest())
        installer.write_text(script, newline='\n')
        members = ['Image', 'kexec', 'pci-quiesce', 'stock-module-layout']
        self.manifest('boot', 'boot/boot.sha256', members)
        self.run_installer(('verify',), expected=1)
        self.manifest('boot', 'boot/boot.sha256', members + ['sr7420_cpu1_park.ko'])
        self.run_installer(('verify',))
        self.write('boot/sr7420_cpu1_park.ko', b'untrusted replacement')
        self.manifest('boot', 'boot/boot.sha256', members + ['sr7420_cpu1_park.ko'])
        self.run_installer(('verify',), expected=1)

    def test_repeat_preserves_only_confirmation_bound_to_current_identity(self):
        self.run_installer()
        identity = (self.work / 'boot/stable-request').read_bytes()
        self.write('boot/stable-confirmed', identity)
        self.run_installer()
        self.assertEqual((self.work / 'boot/stable-confirmed').read_bytes(), identity)
        self.write('boot/stable-request', b'previous-policy\n')
        self.run_installer()
        self.assertEqual((self.work / 'boot/stable-request').read_bytes(), identity)
        self.assertFalse((self.work / 'boot/stable-confirmed').exists())

    def test_missing_or_invalid_installation_does_not_erase(self):
        self.write('boot/root.sha256', b'bad manifest\n')
        self.assertIn('requires --erase', self.run_installer(expected=1))
        self.assertNotIn('-o rw', (self.work / 'mount-calls').read_text())
        self.assertFalse((self.work / 'boot/stable-request').exists())

    def test_bad_payload_and_mounted_usb_stop_before_writable_media(self):
        self.write('proc/self/mountinfo', b'30 1 8:2 / /media/usb rw - ext4 /dev/sda2 rw\n')
        self.assertIn('mounted; refusing operation', self.run_installer(expected=1))
        self.assertFalse((self.work / 'mount-calls').exists())
        self.write('proc/self/mountinfo', b'')
        self.write('policy/usr/sbin/sr7420-usb-policy', b'bad payload\n')
        self.assertIn('invalid stable policy payload', self.run_installer(expected=1))
        self.assertNotIn('ext4', (self.work / 'mount-calls').read_text())

    def test_unmanaged_service_is_not_overwritten(self):
        self.write(SERVICE_LINK, b'not a managed symlink\n')
        self.assertIn('unmanaged policy service entry', self.run_installer(expected=1))
        self.assertEqual((self.work / SERVICE_LINK).read_bytes(), b'not a managed symlink\n')
        self.assertFalse((self.work / 'root/usr/sbin/sr7420-usb-policy').exists())
        self.assertFalse((self.work / 'boot/stable-request').exists())

    def test_wrong_modes_and_nonstock_layout_stop_without_mounting(self):
        self.assertIn('requires install', self.run_installer(('boot', '--stable'), expected=1))
        for option in ('--retry', '--load-only'):
            args = ('install', '--stable', '--autostart', option)
            self.assertIn('--persistent requires install', self.run_installer(args, expected=1))
        self.assertIn('--persistent requires install', self.run_installer(('boot', '--autostart'), expected=1))
        self.write('proc/mounts', b'root / ext4 rw 0 0\nram /var tmpfs rw 0 0\n')
        self.assertIn('use the SR7420 stock system', self.run_installer(expected=1))
        self.assertFalse((self.work / 'mount-calls').exists())

    def autostart_fixture(self):
        for name, (payload, _) in autostart_payload(REPO).items():
            self.write('autostart/' + name, payload)
        self.write('dlspeed-tar-check', b'#!/bin/sh\nexit 77\n')
        (self.work / 'dlspeed-tar-check').chmod(0o755)
        self.manifest('.', 'launcher.sha256', ['dlspeed-tar-check'])
        self.write('autostart/dlspeed-manage.sh', b'''#!/bin/sh
case "$1" in
 check) [ ! -e ./unsupported-dlspeed ] || exit 1;;
 install) printf '%s\\n' "$@" >./autostart-called; cat >./autostart-input;;
 disable) printf '%s\\n' "$@" >./autostart-called;;
 *) exit 77;;
esac
''')
        self.manifest('autostart', 'autostart/autostart.sha256', AUTOSTART_FILES)

    def test_legacy_flags_enable_one_persistent_mode(self):
        for option in ('--stable', '--autostart', '--persistent'):
            self.run_installer(('install', option), input_text='unused input\n')
            arguments = (self.work / 'autostart-called').read_text().splitlines()
            self.assertEqual(arguments[0::2], ['install', SERIAL])
            manifests = ['boot/boot.sha256', 'boot/device.sha256', 'boot/root.sha256', 'root/etc/sr7420-device.sha256']
            self.assertEqual(arguments[3], ':'.join(hashlib.sha256((self.work / p).read_bytes()).hexdigest() for p in manifests))
            self.assertTrue((self.work / 'boot/stable-request').exists())
            self.assertEqual((self.work / 'boot/boot-pending').read_text(), 'sr7420-usb44\n')
            self.assertEqual((self.work / 'autostart-input').read_bytes(), b'')

    def test_explicit_erase_reuses_a_verified_usb(self):
        self.run_installer(('install', '--persistent', '--serial', SERIAL, '--erase'))
        self.assertTrue((self.work / 'autostart-called').exists())
        self.assertTrue((self.work / 'boot/stable-request').exists())

    def test_explicit_erase_for_unverified_usb_still_requires_matching_serial(self):
        self.write('boot/root.sha256', b'bad manifest\n')
        self.assertIn('formatting requires the matching --serial', self.run_installer(
            ('install', '--persistent', '--erase'), expected=1))
        self.assertFalse((self.work / 'autostart-called').exists())

    def test_explicit_erase_refuses_unsupported_plugin_before_writable_media(self):
        self.write('boot/root.sha256', b'bad manifest\n')
        self.write('unsupported-dlspeed', b'')
        self.assertIn('stock speed-test capability check failed', self.run_installer(
            ('install', '--persistent', '--serial', SERIAL, '--erase'), expected=1))
        self.assertNotIn('-o rw', (self.work / 'mount-calls').read_text())
        self.assertFalse((self.work / 'autostart-called').exists())

    def test_credentials_are_rejected(self):
        for option in ('--tnu', '--tnp'):
            self.assertIn('takes no login credentials', self.run_installer(
                ('install', '--persistent', option, 'unused'), expected=1))
        self.assertFalse((self.work / 'autostart-called').exists())

    def test_corrupt_autostart_payload_fails_before_usb_mount(self):
        self.write('autostart/dlspeed-hook.sh', b'invalid')
        self.assertIn('invalid persistent launcher payload', self.run_installer(('install', '--autostart'), expected=1))
        self.assertNotIn('ext4', (self.work / 'mount-calls').read_text())
        self.assertFalse((self.work / 'autostart-called').exists())

    def test_disable_dispatches_without_usb(self):
        for command in ('disable-persistent', 'disable-autostart'):
            self.run_installer((command,))
            self.assertEqual((self.work / 'autostart-called').read_text(), 'disable\n')
        self.assertFalse((self.work / 'mount-calls').exists())

    def test_fresh_persistent_install_imports_and_rechecks_woe_microcode(self):
        self.write('simulate-format', b'')
        self.write('proc/device-tree/compatible', b'zte,133\x00other\x00')
        self.write('stock-microcode', WOE_BLOB)
        self.write('boot/root.sha256', b'uninstalled\n')
        for name, value in {'sda1/start': '2048', 'sda1/size': '262144', 'sda2/start': '264192'}.items():
            self.write('sys/class/block/' + name, f'{value}\n'.encode())
        for name in ('amss.bin', 'm3.bin', 'bdwlan.b01', 'bdwlan.b02', 'caldata_0.bin', 'caldata_1.bin', 'fw_ini_cfg.bin'):
            self.write('stock-radio/' + name, b'fixture')
        for name in ('kexec', 'pci-quiesce', 'Image'):
            self.write('payload/boot/' + name, (self.work / 'boot' / name).read_bytes())
            (self.work / 'payload/boot' / name).chmod(0o755)
        self.write('payload/boot/board-template.dtb', b'fixture DTB')
        self.manifest('payload/boot', 'payload/boot/boot.sha256', ['kexec', 'pci-quiesce', 'Image', 'board-template.dtb'])
        with tarfile.open(self.work / 'payload/rootfs.tar.gz', 'w:gz') as archive:
            for directory in ('sbin', 'usr', 'etc'):
                archive.add(self.work / 'root' / directory, arcname=directory)
        self.manifest('root', 'payload/root.sha256', ['sbin/init', 'usr/sbin/sr7420-ram-init'])
        self.write('payload/release-id', b'sr7420-usb44\n')
        self.write('payload/woe-tx', b'sr7420-woe-tx-v1\n')
        self.write('payload/stock-import', b'''#!/bin/sh
printf 'fixture radio' >"$2/amss.bin"
''')
        self.write('payload/tools/lib/ld-musl-aarch64.so.1', b'''#!/bin/sh
case "${3##*/}" in
 sfdisk)
  if [ "$4" != --version ]; then
   cat >/dev/null
   printf 'formatted\\n' >./format-calls
   rm -f ./boot/boot-pending
  fi;;
 mke2fs) :;;
 *) exit 77;;
esac
''')
        for name in ('stock-import', 'tools/lib/ld-musl-aarch64.so.1'):
            (self.work / 'payload' / name).chmod(0o755)
        self.manifest('payload', 'payload/bundle.sha256', ['boot/boot.sha256', 'root.sha256', 'woe-tx'])
        offline = self.work / 'offline.tar.gz'
        with tarfile.open(offline, 'w:gz') as archive:
            for entry in sorted((self.work / 'payload').iterdir()):
                archive.add(entry, arcname=entry.name)
        launcher = self.work / 'sr7420-usb.sh'
        script = launcher.read_text().replace('WOE_TX=0', 'WOE_TX=1').replace(BUNDLE, hashlib.sha256(offline.read_bytes()).hexdigest())
        script = script.replace('/lib/firmware/qcn9224', './stock-radio').replace('/etc/mcode_133/mcode_qca9224_v2.bin', './stock-microcode')
        script = script.replace('899700d1caba348807858ad70513a0d22524761d3ca7695e58fc3e595c7694cf', hashlib.sha256(WOE_BLOB).hexdigest())
        for number in (1, 2):
            partition = '${DEV}' + str(number)
            script = script.replace(f'mount -t ext4 "{partition}"', f'mount -t ext4 -o rw "{partition}"')
        launcher.write_text(script, newline='\n')
        args = ('install', '--persistent', '--serial', SERIAL, '--erase', '--offline', './offline.tar.gz')
        self.write('stock-microcode', b'wrong file')
        self.assertIn('compatible stock QCA9224 WOE microcode is unavailable', self.run_installer(args, expected=1))
        self.assertFalse((self.work / 'format-calls').exists())
        self.write('stock-microcode', WOE_BLOB)
        self.assertIn('persistent setup complete', self.run_installer(args))
        self.assertTrue((self.work / 'format-calls').exists())
        self.assertEqual((self.work / 'root' / WOE_REL).read_bytes(), WOE_BLOB)
        self.run_installer(('verify',))
        self.write('root/' + WOE_REL, b'corrupt microcode')
        self.assertIn('verification failed', self.run_installer(('verify',), expected=1))

    def attempt_auto_boot(self):
        return self.run_installer(
            ('boot', '--serial', SERIAL, '--autostart-pin', ':'.join(['0' * 64] * 4)), expected=1)

    def test_changed_usb_manifest_pin_blocks_autostart_before_handover(self):
        (self.work / 'boot/boot-pending').unlink()
        self.assertIn('USB manifests changed', self.attempt_auto_boot())
        self.assertFalse((self.work / 'boot/boot-pending').exists())
        self.assertNotIn('-o rw', (self.work / 'mount-calls').read_text())

    def test_autostart_waits_for_partitions_then_respects_pending(self):
        (self.work / 'sys/class/block/sda2/dev').rename(self.work / 'delayed-partition')
        output = self.attempt_auto_boot()
        self.assertIn('USB ready after 2 seconds', output)
        self.assertIn('previous USB boot was not confirmed ready', output)
        self.assertEqual((self.work / 'enumeration-waits').read_text().splitlines(), ['2'])
        self.assertEqual((self.work / 'boot/boot-pending').read_text(), 'sr7420-usb44\n')
        self.assertNotIn('-o rw', (self.work / 'mount-calls').read_text())

    def test_missing_usb_times_out_before_mounting(self):
        (self.work / 'sys/class/block/sda').rename(self.work / 'unavailable-disk')
        (self.work / 'boot/boot-pending').unlink()
        self.assertIn('USB enumeration timed out', self.attempt_auto_boot())
        self.assertEqual((self.work / 'enumeration-waits').read_text().splitlines(), ['2'] * 3)
        self.assertFalse((self.work / 'mount-calls').exists())
        self.assertFalse((self.work / 'boot/boot-pending').exists())

    def test_wrong_usb_is_refused_without_waiting(self):
        self.write('sys/devices/usb1/fixture/serial', b'ANOTHER-USB\n')
        self.assertIn('USB serial does not match autostart configuration', self.attempt_auto_boot())
        self.assertFalse((self.work / 'enumeration-waits').exists())
        self.assertFalse((self.work / 'mount-calls').exists())

    def test_disabling_stops_enumeration_without_mounting(self):
        (self.work / 'sys/class/block/sda2/dev').unlink()
        self.write('disable-during-wait', b'')
        self.assertIn('autostart disabled', self.attempt_auto_boot())
        self.assertEqual((self.work / 'enumeration-waits').read_text().splitlines(), ['2'])
        self.assertFalse((self.work / 'mount-calls').exists())

    def test_boot_without_stock_recovery_stops_before_loading_or_pending(self):
        pending = self.work / 'boot/boot-pending'
        pending.unlink()
        self.assertIn('stock reboot command unavailable', self.run_installer(('boot',), expected=1))
        self.write('stock-reboot', b'#!/bin/sh\nexit 77\n')
        (self.work / 'stock-reboot').chmod(0o755)
        self.write('no-setsid', b'')
        self.assertIn('stock recovery cannot detach', self.run_installer(('boot',), expected=1))
        self.assertFalse(pending.exists())
        self.assertNotIn('-o rw', (self.work / 'mount-calls').read_text())


if __name__ == '__main__':
    unittest.main()
