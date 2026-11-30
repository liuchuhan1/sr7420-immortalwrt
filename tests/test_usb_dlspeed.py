#!/usr/bin/env python3
"""Exercise stock dlspeed setup and archive validation on temporary files."""
import io
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]
PAYLOAD = REPO / 'installer/autostart'
SHELL = os.environ.get('SR7420_TEST_SHELL', 'sh')
PIN = ':'.join(['0' * 64] * 4)
MONITOR = b'#!/bin/sh\nexit 0\n'
MEMBER = 'dlspeed_rt/dlspeed_monitor.sh'
OWNER = b'sr7420-usb-dlspeed-v3\n'
STARTUP = b'''#!/bin/sh
if [ -e /apps/apps/dlspeed_rt.tar.gz ]; then
 tar -zxv -f /apps/apps/dlspeed_rt.tar.gz -C /dlspeedPlugin/
elif [ -e /etc/dlspeed_rt.tar.gz ]; then
 tar -zxv -f /etc/dlspeed_rt.tar.gz -C /dlspeedPlugin/
fi
'''
SHIM = r'''
id() { printf '0\n'; }
readlink() { printf './Plugin\n'; }
busybox() { printf 'setsid\n'; }
df() { printf 'Filesystem 1K-blocks Used Available Mounted\nfixture 10000 0 10000 /Plugin\n'; }
sync() { :; }
ln() {
 if [ -e ./fail-publication ]; then return 9; fi
 command ln "$@"
}
'''


def tar_payload(path, mode='w:gz', *, monitor=MONITOR, additional=None):
    with tarfile.open(path, mode, format=tarfile.USTAR_FORMAT) as archive:
        for name, data in [(MEMBER, monitor), ('dlspeed_rt/fixture.bin', b'unchanged fixture')]:
            member = tarfile.TarInfo(name)
            member.mode = 0o755
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
        if additional is not None:
            archive.addfile(additional)


class USBPlugin(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='sr7420-dlspeed-')
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.state = self.work / 'Plugin/apps/.sr7420-usb-dlspeed'
        self.old_state = self.work / 'Plugin/sr7420-usb-autostart'
        self.overlay = self.work / 'Plugin/apps/dlspeed_rt.tar.gz'
        self.overlay.parent.mkdir(parents=True)
        self.component = self.work / 'stock/dlspeed_rt.tar.gz'
        self.component.parent.mkdir()
        tar_payload(self.component)
        self.write('stock/init.norm', STARTUP)
        self.write('proc/model', b'ZTE 133\x00')
        self.write('proc/compatible', b'zte,133\x00')
        self.write('proc/mounts', b'root / jffs2 ro 0 0\nram /var tmpfs rw 0 0\nplugin /Plugin jffs2 rw 0 0\n')
        self.write('launcher/reboot', b'#!/bin/sh\nexit 77\n').chmod(0o755)
        self.write('launcher/sha256', b'#!/bin/sh\nexec sha256sum "$@"\n').chmod(0o755)
        self.write('launcher/sr7420-usb.sh', b'#!/bin/sh\n')
        validator = os.environ.get('SR7420_TEST_TAR_CHECK')
        if validator:
            shutil.copyfile(validator, self.work / 'launcher/dlspeed-tar-check')
        else:
            self.write('launcher/dlspeed-tar-check', b'#!/bin/sh\nexit 0\n')
        (self.work / 'launcher/dlspeed-tar-check').chmod(0o755)
        for name in ('host.sh', 'dlspeed-hook.sh', 'guest-config.sh'):
            self.write('payload/' + name, (PAYLOAD / name).read_bytes())
        self.write('payload/manage.sh', b'''#!/bin/sh
[ "$*" = disable ] || exit 2
[ ! -e ./legacy-blocked ] || exit 1
rm -f ./Plugin/sr7420-usb-autostart/managed ./legacy-login
rmdir ./Plugin/sr7420-usb-autostart
''')
        source = (PAYLOAD / 'dlspeed-manage.sh').read_text(encoding='utf-8')
        for old, new in {
            'dlspeed_state=/Plugin/': 'dlspeed_state=./Plugin/', 'old_state=/Plugin/': 'old_state=./Plugin/', 'overlay=/Plugin/': 'overlay=./Plugin/',
            'component=/etc/': 'component=./stock/', 'init=/etc/': 'init=./stock/',
            '= /Plugin ]': '= ./Plugin ]', ' /Plugin/apps ]': ' ./Plugin/apps ]',
            'mktemp -d /Plugin/': 'mktemp -d ./Plugin/',
            'lock=/var/sr7420-usb-dlspeed.setup': 'lock=./setup',
            '/proc/device-tree/model': './proc/model', '/proc/device-tree/compatible': './proc/compatible',
            '/proc/mounts': './proc/mounts', '/sbin/reboot': './launcher/reboot',
            '(cd "$run/tree"; tar -cf "$run/override.tar" dlspeed_rt)':
                'tar -cf "$run/override.tar" -C "$run/tree" dlspeed_rt',
        }.items():
            source = source.replace(old, new)
        shebang, body = source.split('\n', 1)
        self.write('payload/dlspeed-manage.sh', (shebang + '\n' + SHIM + body).encode())

    def write(self, name, data):
        path = self.work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def manage(self, action, expected=0, pin=PIN):
        args = ['./launcher', 'FIXTURE-USB', pin] if action != 'disable' else []
        result = subprocess.run([SHELL, './payload/dlspeed-manage.sh', action, *args],
                                cwd=self.work, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, expected, (result.stdout, result.stderr))
        self.assertFalse((self.work / 'setup').exists())
        return result.stdout + result.stderr

    def test_install_update_retry_and_disable(self):
        self.manage('check')
        self.assertFalse(self.state.exists())
        self.manage('install')
        self.assertIn('already enabled', self.manage('install'))
        self.assertEqual((self.state / 'managed').read_bytes(), OWNER)
        previous = self.overlay.read_bytes()
        monitor = MONITOR.replace(b'exit 0', b'echo stock; exit 0')
        tar_payload(self.component, monitor=monitor)
        pin = ':'.join(['a' * 64] * 4)
        self.manage('install', pin=pin)
        self.assertNotEqual(self.overlay.read_bytes(), previous)
        self.assertEqual((self.state / 'usb-pin').read_text().strip(), pin)
        with tarfile.open(self.overlay) as archive:
            hook = (PAYLOAD / 'dlspeed-hook.sh').read_bytes()
            self.assertEqual(archive.extractfile(MEMBER).read(), hook + monitor.split(b'\n', 1)[1])
            self.assertEqual(archive.extractfile('dlspeed_rt/fixture.bin').read(), b'unchanged fixture')
        self.manage('disable')
        self.assertFalse(self.overlay.exists())
        self.assertFalse(self.state.exists())

    def test_interruption_after_staging_is_retry_safe(self):
        failure = self.write('fail-publication', b'')
        self.assertIn('could not publish', self.manage('install', expected=1))
        self.assertFalse((self.state / 'enabled').exists())
        self.assertTrue((self.state / 'overlay.next').exists())
        self.assertFalse(self.overlay.exists())
        failure.unlink()
        self.manage('install')
        self.assertTrue((self.state / 'enabled').exists())
        self.assertFalse((self.state / 'overlay.next').exists())

    def test_foreign_override_is_not_overwritten(self):
        self.overlay.write_bytes(b'foreign override')
        self.assertIn('another tool', self.manage('install', expected=1))
        self.assertEqual(self.overlay.read_bytes(), b'foreign override')
        self.assertFalse(self.state.exists())

    def test_disable_disarms_an_overlay_modified_after_install(self):
        self.manage('install')
        self.overlay.write_bytes(b'changed override')
        self.assertIn('disarmed', self.manage('disable', expected=1))
        self.assertFalse((self.state / 'enabled').exists())
        self.assertEqual(self.overlay.read_bytes(), b'changed override')

    def test_legacy_cleanup_must_succeed_before_publication(self):
        self.write('Plugin/sr7420-usb-autostart/managed', b'sr7420-usb-autostart-v1\n')
        old_login = self.write('legacy-login', b'fixture')
        blocked = self.write('legacy-blocked', b'')
        self.manage('install', expected=1)
        self.assertFalse(self.overlay.exists())
        self.assertTrue(old_login.exists())
        blocked.unlink()
        self.manage('install')
        self.assertFalse(old_login.exists())
        self.assertTrue((self.state / 'enabled').exists())

    def test_previous_dlspeed_state_moves_into_plugin_storage(self):
        self.write('Plugin/sr7420-usb-autostart/managed', b'sr7420-usb-dlspeed-v2\n')
        self.write('Plugin/sr7420-usb-autostart/enabled', b'sr7420-usb44-dlspeed\n')
        saved = self.write('Plugin/sr7420-usb-autostart/overlay.tar.gz', b'previous owned override')
        self.overlay.write_bytes(saved.read_bytes())
        self.manage('install')
        self.assertFalse(self.old_state.exists())
        self.assertEqual((self.state / 'managed').read_bytes(), OWNER)
        self.assertTrue((self.state / 'enabled').exists())
        self.manage('disable')
        self.assertFalse(self.overlay.exists())

    def test_missing_startup_capability_prevents_changes(self):
        self.write('stock/init.norm', STARTUP.replace(b'/apps/apps/', b'/different/path/'))
        self.assertIn('override capability', self.manage('install', expected=1))
        self.assertFalse(self.overlay.exists())
        self.assertFalse(self.state.exists())


@unittest.skipUnless(os.environ.get('SR7420_TEST_TAR_CHECK'), 'Set SR7420_TEST_TAR_CHECK to a native validator')
class PluginTar(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='sr7420-dlspeed-tar-')
        self.addCleanup(temp.cleanup)
        self.archive = Path(temp.name) / 'test.tar'
        self.validator = os.environ['SR7420_TEST_TAR_CHECK']

    def run_check(self):
        return subprocess.run([self.validator, self.archive], capture_output=True, timeout=10).returncode

    def test_normal_archive_and_invalid_trailing_bytes(self):
        tar_payload(self.archive, 'w')
        self.assertEqual(self.run_check(), 0)
        with self.archive.open('ab') as archive:
            archive.write(b'invalid extra byte')
        self.assertEqual(self.run_check(), 1)

    def test_rejects_links_duplicates_and_unsafe_names(self):
        for name, kind in [
            ('dlspeed_rt/link', tarfile.SYMTYPE), ('dlspeed_rt/link', tarfile.LNKTYPE),
            ('dlspeed_rt/../outside', tarfile.REGTYPE), ('/dlspeed_rt/absolute', tarfile.REGTYPE),
            ('dlspeed_rt/bin\nother', tarfile.REGTYPE), (MEMBER, tarfile.REGTYPE),
        ]:
            with self.subTest(name=name, kind=kind):
                member = tarfile.TarInfo(name)
                member.type = kind
                member.linkname = 'other' if kind in (tarfile.SYMTYPE, tarfile.LNKTYPE) else ''
                tar_payload(self.archive, 'w', additional=member)
                self.assertEqual(self.run_check(), 1)


if __name__ == '__main__':
    unittest.main()
