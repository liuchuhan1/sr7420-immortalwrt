#!/usr/bin/env python3
"""Verify actual USB release archives without booting or writing a device."""
import argparse, hashlib, io, json, posixpath, re, stat, struct, subprocess, tarfile, tempfile
from pathlib import Path, PurePosixPath
from luci_radio_labels import INSERT as RADIO_LABEL_INSERT, ASSET_SUFFIX
from build_usb_bundle import (OFFLINE_ARCHIVE, PARK_MODULE, PARK_SHA256, PARK_SOURCE_SHA256,
                              REPOSITORY, STOCK_LAYOUT_HELPER, STOCK_PARK_VERMAGIC, WOE_MARKER,
                              WOE_MODULES, WOE_NPU_LINE, render_installer, stock_park_source_hashes,
                              verify_accounts)
from usb_artifacts import canonical, module_info, sha256


def contents(data, *, executables=()):
    result = {}
    required, checked = set(executables), set()
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for item in archive:
            name = PurePosixPath(item.name)
            assert not name.is_absolute() and '..' not in name.parts and item.name not in result
            assert item.isfile() or item.isdir() or item.issym()
            assert item.uid == item.gid == 0 and item.uname == item.gname == '' and item.mtime == 0
            if item.name in required:
                assert item.isfile() and item.mode & stat.S_IXUSR, ('Archive member not owner-executable', item.name)
                checked.add(item.name)
            if item.isfile(): result[item.name] = archive.extractfile(item).read()
            elif item.issym(): result[item.name] = ('link', item.linkname)
    assert checked == required, ('Missing executable archive members', sorted(required - checked))
    return result


def resolve(tree, name, seen=None):
    seen = set() if seen is None else seen
    assert name not in seen and name in tree, ('Missing or cyclic archive member', name)
    seen.add(name)
    value = tree[name]
    if isinstance(value, tuple):
        target = value[1]
        name = posixpath.normpath(target.lstrip('/') if target.startswith('/') else posixpath.join(posixpath.dirname(name), target))
        assert name != '..' and not name.startswith('../')
        return resolve(tree, name, seen)
    return value


def manifest(tree, data, prefix=''):
    names = set()
    for line in data.decode().splitlines():
        digest, name = line.split('  ', 1)
        assert name not in names, ('Duplicate manifest member', name)
        assert re.fullmatch('[0-9a-f]{64}', digest)
        assert not name.startswith('/') and '..' not in PurePosixPath(name).parts
        assert hashlib.sha256(resolve(tree, prefix + name)).hexdigest() == digest, name
        names.add(name)
    assert names
    return len(names)


def parse_cpio(data):
    result, offset = {}, 0
    while True:
        assert data[offset:offset+6] == b'070701'
        fields = [int(data[offset+6+i*8:offset+14+i*8], 16) for i in range(13)]
        mode, size, length = fields[1], fields[6], fields[11]
        assert fields[2] == fields[3] == 0 and 0 < length <= 4096
        raw = data[offset+110:offset+110+length]; assert raw[-1:] == b'\0'
        name = raw[:-1].decode(); assert not name.startswith('/') and '..' not in PurePosixPath(name).parts
        offset = (offset + 110 + length + 3) & ~3
        assert offset + size <= len(data)
        if name == 'TRAILER!!!': break
        assert name not in result
        result[name] = (mode, data[offset:offset+size])
        offset = (offset + size + 3) & ~3
    return result


def aarch64(data, executable=False, static=False):
    assert data[:6] == b'\x7fELF\x02\x01' and struct.unpack_from('<H', data, 18)[0] == 183
    if executable: assert struct.unpack_from('<H', data, 16)[0] in [2, 3]
    if static:
        offset = struct.unpack_from('<Q', data, 32)[0]
        size, count = struct.unpack_from('<HH', data, 54)
        assert size >= 56 and offset + size * count <= len(data)
        assert all(struct.unpack_from('<I', data, offset + i * size)[0] != 3 for i in range(count))


def verify_smp(output, repo, report, payload, launch, root, bootstrap, archive, launcher):
    assert re.fullmatch(r'usb44-woe-tx-smp-\d{8}', report['release'])
    release_url = f"{REPOSITORY}/releases/download/{report['release']}"
    assert report['bundle_url'] == f'{release_url}/{OFFLINE_ARCHIVE}'
    assert report['woe_tx'] is True and report['rollback_confirmation_seconds'] == 300
    assert report['kmod_index_url'].endswith(f"/{report['apk_kernel_abi']}/packages.adb")
    assert re.fullmatch(re.escape(report['kernel_release'] + '~' + report['kernel_abi']) + r'-r[0-9]+',
                        report['apk_kernel_abi'])
    assert not any('sr7420_cpu1_park' in name for name in [*root, *bootstrap, *launch])
    for name, value in root.items():
        if name.startswith(('etc/modules.d/', 'etc/modules-boot.d/')):
            assert b'sr7420_cpu1_park' not in resolve(root, name), name
        assert not name.endswith('/mcode_qca9224_v2.bin'), name
    assert b'sr7420_cpu1_park' not in bootstrap['load-usb.sh'][1]
    assert payload['woe-tx'] == WOE_MARKER.encode()
    assert WOE_NPU_LINE.encode() in resolve(root, 'etc/modules.d/30-zte-npu').splitlines()
    assert b'sr7420_woe_tx_en=1' in root['usr/sbin/sr7420-radio-start']
    assert b'-lt 300' in root['usr/sbin/sr7420-boot-guard']
    boot_manifest = payload['boot/boot.sha256'].splitlines()
    payload_manifest = payload['bundle.sha256'].splitlines()
    assert PARK_SOURCE_SHA256 == stock_park_source_hashes(repo) == report['stock_park_source_sha256']
    assert report['stock_park_vermagic'] == STOCK_PARK_VERMAGIC
    park = payload['boot/' + PARK_MODULE]
    aarch64(park)
    assert struct.unpack_from('<H', park, 16)[0] == 1
    assert len(park) == 9056 and hashlib.sha256(park).hexdigest() == PARK_SHA256 == report['stock_park_sha256']
    layout = payload['boot/' + STOCK_LAYOUT_HELPER]
    aarch64(layout, executable=True, static=True)
    layout_sha = hashlib.sha256(layout).hexdigest()
    assert layout_sha == report['stock_layout_helper_sha256']
    for name, digest in ((PARK_MODULE, PARK_SHA256), (STOCK_LAYOUT_HELPER, layout_sha)):
        assert f'{digest}  {name}'.encode() in boot_manifest
        assert f'{digest}  boot/{name}'.encode() in payload_manifest
    marker_sha = hashlib.sha256(payload['woe-tx']).hexdigest()
    assert f'{marker_sha}  woe-tx'.encode() in payload_manifest
    with tempfile.TemporaryDirectory(prefix='sr7420-verify-smp-') as directory:
        path = Path(directory) / 'module.ko'
        for name in WOE_MODULES:
            data = root[f"lib/modules/{report['kernel_release']}/{name}"]
            aarch64(data)
            assert struct.unpack_from('<H', data, 16)[0] == 1
            assert hashlib.sha256(data).hexdigest() == report['module_sha256'][name]
            path.write_bytes(data)
            vermagic = module_info(path)['vermagic'].split()
            assert vermagic[0] == report['kernel_release'] and 'SMP' in vermagic[1:]
    helper = launch['dlspeed-tar-check']
    aarch64(helper, executable=True, static=True)
    digest = hashlib.sha256(helper).hexdigest()
    assert f'{digest}  dlspeed-tar-check'.encode() in launch['launcher.sha256'].splitlines()
    script = launch['sr7420-usb.sh']
    assert b'sleep 300' in script
    assert script == render_installer(repo, report['bundle_url'], sha256(archive), woe_tx=True,
                                      layout_sha=layout_sha).encode()
    online = (output / 'sr7420-install-online.sh').read_bytes()
    for setting, value in {'BASE': release_url, 'LAUNCHER_SHA': sha256(launcher),
                           'INSTALLER_SHA': hashlib.sha256(script).hexdigest(),
                           'SHA_TOOL_SHA': hashlib.sha256(launch['sha256']).hexdigest()}.items():
        lines = [line for line in online.splitlines() if line.startswith(f'{setting}='.encode())]
        assert lines == [f'{setting}={value}'.encode()], setting
    for operation, flags in (('install', ' --erase-single-usb --persistent'), ('boot', '')):
        wrapper = (output / f'sr7420-usb-one-click-{operation}.sh').read_bytes()
        assert wrapper == online.replace(b'#!/bin/sh\n', f'#!/bin/sh\nset -- {operation}{flags} "$@"\n'.encode(), 1)
    for name in ('sr7420-usb.sh', 'sr7420-install-online.sh',
                 'sr7420-usb-one-click-install.sh', 'sr7420-usb-one-click-boot.sh'):
        subprocess.run(['sh', '-n', output / name], check=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('output', type=Path)
    p.add_argument('--module-audit', type=Path, required=True)
    p.add_argument('--report', type=Path, required=True)
    p.add_argument('--repository-key', type=Path, required=True)
    a = p.parse_args(); repo = Path(__file__).resolve().parents[1]
    report = json.loads((a.output / 'bundle-report.json').read_text())
    archive = a.output / 'sr7420-usb44-offline.tar.gz'
    launcher = a.output / 'sr7420-usb44-launcher.tar.gz'
    assert sha256(archive) == report['bundle_sha256'] and sha256(launcher) == report['launcher_sha256']
    smp = report.get('smp', False)
    boot_executables = ('boot/kexec', 'boot/pci-quiesce')
    launch_executables = ('sr7420-usb.sh', 'sha256')
    if smp:
        boot_executables += ('boot/' + STOCK_LAYOUT_HELPER,)
        launch_executables += ('dlspeed-tar-check',)
    payload = contents(archive.read_bytes(), executables=boot_executables)
    launch = contents(launcher.read_bytes(), executables=launch_executables)
    counts = {'payload': manifest(payload, payload['bundle.sha256']),
              'boot': manifest(payload, payload['boot/boot.sha256'], 'boot/'),
              'launcher': manifest(launch, launch['launcher.sha256'])}
    root = contents(payload['rootfs.tar.gz'], executables=('usr/sbin/sr7420-ram-init',
                    'usr/sbin/sr7420-boot-guard', 'usr/sbin/sr7420-usb-confirm', 'usr/sbin/sr7420-radio-start'))
    counts['root'] = manifest(root, payload['root.sha256'])
    for name in ['etc/config/network', 'etc/config/wireless', 'usr/sbin/sr7420-ram-init', 'usr/sbin/sr7420-boot-guard', 'usr/sbin/sr7420-usb-confirm', 'lib/preinit/81_sr7420_usb_root']:
        assert root[name] == (repo / 'files' / name).read_bytes(), name
    assert RADIO_LABEL_INSERT.encode() in root['www/luci-static/resources/network.js']
    assert ASSET_SUFFIX.encode() in root['usr/share/ucode/luci/template/header.ut']
    with tempfile.TemporaryDirectory(prefix='sr7420-verify-usb-') as temp:
        temp = Path(temp); (temp / 'etc').mkdir()
        for name in ['passwd', 'shadow']: (temp / 'etc' / name).write_bytes(root['etc/' + name])
        accounts = verify_accounts(temp, repo / 'files/etc/shadow')
        record = next(x for x in root['etc/shadow'].decode().splitlines() if x.startswith('root:')).split(':')[1]
        parts = record.split('$'); assert parts[1] in ['1', '5', '6'] and len(parts) == 4
        calculated = subprocess.check_output(['openssl', 'passwd', '-' + parts[1], '-salt', parts[2], 'password'], text=True).strip()
        assert calculated == record, 'Default root password differs from public password'
        builtins = set(json.loads(a.module_audit.read_text())['builtin_module_names'])
        cpio = (a.output / 'bootstrap.cpio').read_bytes(); bootstrap = parse_cpio(cpio)
        assert bootstrap['init'][1] == (repo / 'installer/init-usb.sh').read_bytes()
        assert stat.S_ISCHR(bootstrap['dev/console'][0])
        assert bootstrap['sbin/insmod'][1] == b'kmodloader' and stat.S_ISLNK(bootstrap['sbin/insmod'][0])
        aarch64(bootstrap['sbin/kmodloader'][1], executable=True)
        assert stat.S_ISDIR(bootstrap['lib/modules/' + report['kernel_release']][0])
        requested_modules = set()
        loaded = set(builtins); module_count = 0
        for line in bootstrap['load-usb.sh'][1].decode().splitlines():
            match = re.search(r'/sbin/insmod (/lib/modules/[A-Za-z0-9_.+-]+/[A-Za-z0-9_.+-]+\.ko)', line)
            if not match: continue
            name = match.group(1).lstrip('/'); requested_modules.add(name); data = bootstrap[name][1]; aarch64(data)
            target = temp / Path(name).name; target.write_bytes(data); info = module_info(target)
            assert info['vermagic'].split()[0] == report['kernel_release']
            dependencies = {canonical(x) for x in info.get('depends', '').split(',') if x}
            assert dependencies <= loaded, (name, sorted(dependencies - loaded))
            loaded.add(canonical(info.get('name', target.stem))); module_count += 1
        required = {'usbcore','phy_generic','dwc3','dwc3_generic_plat','xhci_hcd','xhci_plat_hcd','usb_storage','scsi_mod','sd_mod','ext4'}
        assert required <= loaded
        assert requested_modules == {n for n in bootstrap if n.endswith('.ko')}
    image = payload['boot/Image']; assert image[56:60] == b'ARMd' and image.count(cpio) == 1
    assert hashlib.sha256(image).hexdigest() == report['image_sha256']
    aarch64(payload['boot/kexec'], executable=True, static=True)
    assert hashlib.sha256(payload['boot/kexec']).hexdigest() == report['kexec_sha256']
    assert root['etc/apk/keys/public-key.pem'] == a.repository_key.read_bytes()
    assert root['etc/apk/repositories.d/sr7420.list'] == (report['kmod_index_url'] + '\n').encode(), 'Repository list must be the exact URL with LF newline'
    assert report['kernel_abi'] in report['kmod_index_url']
    assert b'__BUNDLE_' not in launch['sr7420-usb.sh'] and payload['release-id'] == b'sr7420-usb44\n'
    assert launch['sr7420-usb.sh'] == (a.output / 'sr7420-usb.sh').read_bytes()
    assert report['bundle_sha256'].encode() in launch['sr7420-usb.sh']
    if smp:
        verify_smp(a.output, repo, report, payload, launch, root, bootstrap, archive, launcher)
    for name in root:
        assert not re.search(r'(?:^|/)(?:cal-pci-[^/]+|board-2)\.bin$', name), name
        if name.startswith(('etc/config/', 'etc/banner', 'etc/openwrt_release', 'etc/board.json', 'etc/sr7420', 'usr/lib/os-release')) and isinstance(root[name], bytes):
            assert b'sr1010' not in root[name].lower(), name
    result = {'passed': True, 'scope': 'offline artifact checks; no router boot or network test',
              'kernel_release': report['kernel_release'], 'kernel_abi_hash': report['kernel_abi'],
              'manifest_entries_checked': counts, 'bootstrap_modules_checked': module_count,
              'bootstrap_embedded_in_image': True, 'bootstrap_offset': image.find(cpio),
              'default_password_verified': True, 'accounts': accounts,
              'device_calibration_included': False, 'hardware_verified': False}
    if smp:
        result.update(smp=True, stock_park_verified=True, stock_cpu1_park_sha256=PARK_SHA256,
                      woe_tx=True, rollback_confirmation_seconds=300, online_launchers_verified=True)
    a.report.write_text(json.dumps(result, indent=2) + '\n'); print(json.dumps(result))


if __name__ == '__main__': main()
