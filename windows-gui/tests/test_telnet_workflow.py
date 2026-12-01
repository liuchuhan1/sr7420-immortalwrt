"""Verify integrated Telnet setup removes firmware version gate while keeping safety checks."""
import queue
import unittest
from unittest.mock import patch

from sr7420.codec import decode, encode
from sr7420.config import MODEL, patch as patch_xml
import sr7420_gui


SAMPLE_XML = (
    b'<DB>'
    b'<Tbl name="TelnetCfg"><Row>'
    b'<DM name="TS_UName" val="root"/>'
    b'<DM name="TS_Port" val="23"/>'
    b'<DM name="TS_Enable" val="0"/>'
    b'<DM name="Lan_Enable" val="0"/>'
    b'<DM name="Wan_Enable" val="0"/>'
    b'<DM name="TS_UPwd" val="old"/>'
    b'</Row></Tbl>'
    b'<Tbl name="FWLevel"><Row>'
    b'<DM name="Enable" val="1"/>'
    b'<DM name="Ipv4Enable" val="1"/>'
    b'<DM name="Ipv6Enable" val="1"/>'
    b'<DM name="Ipv4Level" val="High"/>'
    b'<DM name="Ipv6Level" val="High"/>'
    b'</Row></Tbl>'
    b'<Tbl name="PortControl"><Row>'
    b'<DM name="ServName" val="TELNET"/>'
    b'<DM name="PortValue" val="23"/>'
    b'<DM name="ServIPMode" val="0"/>'
    b'<DM name="PortEnable" val="0"/>'
    b'<DM name="PortLANEnable" val="1"/>'
    b'</Row></Tbl>'
    b'</DB>'
)


class DummyApp:
    def __init__(self):
        self.events = queue.Queue()
        self.context = None

    def progress(self, message):
        self.events.put(('log', message))


class TelnetWorkflowTests(unittest.TestCase):
    def test_prepare_candidate_changes_four_fields_and_keeps_wan_off(self):
        blob = encode(SAMPLE_XML, 65536)
        candidate, secret, changes = sr7420_gui._prepare_candidate(blob)
        self.assertGreaterEqual(len(secret), 24)
        self.assertEqual(len(changes), 4)
        xml, _ = decode(candidate)
        self.assertIn(b'name="Wan_Enable" val="0"', xml)
        self.assertIn(b'name="TS_Enable" val="1"', xml)
        self.assertIn(b'name="Lan_Enable" val="1"', xml)

    def test_telnet_worker_allows_arbitrary_firmware_version_and_logs_it(self):
        app = DummyApp()
        events = []

        class FakeRouter:
            def __init__(self, host):
                self.host = host
                self.closed = False

            def login(self, pw):
                pass

            def identity(self):
                return {'model': MODEL, 'firmware': 'V9.9.9.9B9.9999'}

            def backup(self):
                raise ValueError('STOP_AFTER_BACKUP_REACHED')

            def close(self):
                self.closed = True

        with patch.object(sr7420_gui, 'Router', FakeRouter):
            sr7420_gui.App.telnet_worker(app, '192.168.1.1', 'admin-pw', '.')
        while not app.events.empty():
            events.append(app.events.get())
        logs = [v for k, v in events if k == 'log']
        errors = [v for k, v in events if k == 'error']
        self.assertTrue(any('V9.9.9.9B9.9999' in line for line in logs), logs)
        self.assertEqual(errors, ['STOP_AFTER_BACKUP_REACHED'])

    def test_telnet_worker_rejects_wrong_model(self):
        app = DummyApp()

        class WrongModelRouter:
            def __init__(self, host): pass
            def login(self, pw): pass
            def identity(self): return {'model': 'OTHER-ROUTER', 'firmware': 'V1.0.0.2B4.8000'}
            def backup(self): raise AssertionError('backup must not run for wrong model')
            def close(self): pass

        with patch.object(sr7420_gui, 'Router', WrongModelRouter):
            sr7420_gui.App.telnet_worker(app, '192.168.1.1', 'admin-pw', '.')
        errors = []
        while not app.events.empty():
            k, v = app.events.get()
            if k == 'error':
                errors.append(v)
        self.assertEqual(len(errors), 1)
        self.assertIn('设备型号', errors[0])


if __name__ == '__main__':
    unittest.main()
