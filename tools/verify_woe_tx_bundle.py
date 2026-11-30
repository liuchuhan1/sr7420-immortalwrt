#!/usr/bin/env python3
"""Check the assembled WOE TX bundle without requiring a router."""
import argparse
import json
import subprocess
import tarfile
from pathlib import Path

from build_woe_tx_bundle import ABI, BASE_OFFLINE, KERNEL, MODULES
from usb_artifacts import sha256

EXPECTED_MODULES = {
    'npu.ko': 'df183dda1dbed9e3af0fc5838be9612a2567c21bf9e878fcff106dbc7501b671',
    'fnoffload.ko': '3f62efb35d5da6120e643c98aa695d62e858982a2fb941dfe7d1e20b81acb935',
    'ath12k.ko': '6bd3a167c8fe723498ca0b24883c9dbdaa41f88556dbcd4dca446f1129424adc',
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--r2-release', required=True, type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    base = args.r2_release / 'sr7420-usb44-offline.tar.gz'
    report = json.loads((output / 'bundle-report.json').read_text())
    payload, root, launcher = (output / name for name in ('payload', 'rootfs', 'launcher'))
    assert report['kernel_release'] == KERNEL and report['kernel_abi'] == ABI
    assert report['rollback_confirmation_seconds'] == 300
    assert sha256(base) == BASE_OFFLINE
    with tarfile.open(base, 'r:gz') as original:
        for name in ('Image', 'kexec', 'board-template.dtb', 'pci-quiesce'):
            path = f'boot/{name}'
            assert (payload / path).read_bytes() == original.extractfile(path).read(), path
    for directory, manifest in ((payload, payload / 'bundle.sha256'),
                                (payload / 'boot', payload / 'boot/boot.sha256'),
                                (root, payload / 'root.sha256'),
                                (launcher, launcher / 'launcher.sha256')):
        subprocess.run(['sha256sum', '-c', '--status', manifest], cwd=directory, check=True)
    assert (payload / 'root.sha256').read_bytes() == (payload / 'boot/root.sha256').read_bytes()
    assert (payload / 'woe-tx').read_text() == 'sr7420-woe-tx-v1\n'
    assert 'sr7420_woe_tx_en=1' in (root / 'etc/modules.d/30-zte-npu').read_text()
    assert 'sr7420_woe_tx_en=1' in (root / 'usr/sbin/sr7420-radio-start').read_text()
    assert not list(root.rglob('mcode_qca9224_v2.bin'))
    for _, name in MODULES:
        path = root / 'lib/modules' / KERNEL / name
        assert sha256(path) == EXPECTED_MODULES[name] == report['module_sha256'][name], name
        blob = path.read_bytes()
        assert blob[:4] == b'\x7fELF' and blob[18:20] == b'\xb7\0'
        assert b'vermagic=6.18.60 SMP mod_unload aarch64' in blob
    for path in ('sr7420-usb.sh', 'sr7420-install-online.sh',
                 'sr7420-usb-one-click-install.sh', 'sr7420-usb-one-click-boot.sh'):
        subprocess.run(['sh', '-n', output / path], check=True)
    helper = launcher / 'dlspeed-tar-check'
    assert helper.stat().st_mode & 0o111
    assert 'INTERP' not in subprocess.check_output(['readelf', '-l', helper], text=True)
    script = (launcher / 'sr7420-usb.sh').read_text()
    assert '__WOE_TX__' not in script and '__BUNDLE_' not in script
    assert report['bundle_sha256'] in script and '--persistent' in script
    assert 'sleep 300' in script
    assert '-lt 300' in (root / 'usr/sbin/sr7420-boot-guard').read_text()
    assert '/Plugin/apps/.sr7420-usb-dlspeed' in (launcher / 'autostart/host.sh').read_text()
    for asset, key in (('sr7420-usb44-offline.tar.gz', 'bundle_sha256'),
                       ('sr7420-usb44-launcher.tar.gz', 'launcher_sha256')):
        assert sha256(output / asset) == report[key]
    print('Verified boot base, four integrity manifests, module hashes, launcher scripts and static dlspeed helper.')


if __name__ == '__main__':
    main()
