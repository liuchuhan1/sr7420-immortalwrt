"""The stock kernel release is informational for every GUI action."""
import shlex
import unittest
from unittest.mock import Mock

from sr7420.usb import ARCHIVE_SHA256, build_remote_command, operation_result, usb_output_handler


STAGE = '0123456789abcdef'
SERIAL = 'fixture-smp-drive-101'
LAUNCHER = 'http://192.168.1.10:8080/abcdefghijklmnop/launcher.tar.gz'


class StockVersionTests(unittest.TestCase):
    def test_version_is_read_without_a_gate_for_each_action(self):
        for action in ('detect', 'check', 'install', 'boot', 'permanent', 'clear-autostart'):
            with self.subTest(action=action):
                wrapper = build_remote_command(STAGE, LAUNCHER, ARCHIVE_SHA256, action,
                                               device='/dev/sda', serial=SERIAL)
                script = shlex.split(wrapper)[2]
                self.assertIn('stock_kernel=$(uname -r 2>/dev/null) || stock_kernel=', script)
                self.assertIn("'SR7420-GUI: stock-kernel=' \"$stock_kernel\"", script)
                self.assertEqual(script.count('stock_kernel'), 3)
                self.assertNotIn('5.4.196', script)
                self.assertIn("= 'ZTE 133' ] || exit 44", script)
                if action == 'install':
                    self.assertIn(f'--device /dev/sda --serial {SERIAL} --erase', script)

    def test_other_versions_and_unavailable_version_are_information(self):
        progress = Mock()
        session = Mock()
        receive = usb_output_handler(session, STAGE, progress)
        for value in ('5.4.196', '5.4.220-oem+5', ''):
            receive('SR7420-GUI: stock-kernel=' + value[:4])
            receive(value[4:] + '\r\n')
        self.assertEqual([call.args[0] for call in progress.call_args_list], [
            '当前原厂内核版本 5.4.196', '当前原厂内核版本 5.4.220-oem+5', '当前原厂内核版本未能读取。',
        ])
        session.send.assert_not_called()

    def test_model_refusal_still_reports_model_error(self):
        with self.assertRaisesRegex(ValueError, '设备型号'):
            operation_result('detect', f'SR7420-GUI-DONE-{STAGE}:44', STAGE)


if __name__ == '__main__':
    unittest.main()
