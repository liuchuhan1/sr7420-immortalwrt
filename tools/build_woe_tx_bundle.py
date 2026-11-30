#!/usr/bin/env python3
"""Assemble a WOE TX USB release using the verified r2 boot image and runtime."""
import argparse
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from build_usb_bundle import REPOSITORY, configure_woe_autoload, render_installer, write_online_launchers
from stable_payload import autostart_payload, stable_payload
from usb_artifacts import archive_tree, manifest_tree, sha256, write

KERNEL = '6.18.60'
ABI = '2b497291254683b6ce56b38338fafb7e'
BASE_OFFLINE = '0936aaac1e8b3762dda9a4114feb0f17d7b1e81017ec20d2d4cb5d6961460e71'
BASE_LAUNCHER = '4a5d5bcadd39282d393f4231409265e329043372fa5bff4bd359c131e80c3bb5'
MODULES = (
    ('kmod-zte-npu', 'npu.ko'),
    ('kmod-zte-fnoffload', 'fnoffload.ko'),
    ('kmod-ath12k', 'ath12k.ko'),
)


def run(command, **kwargs):
    return subprocess.run([str(item) for item in command], check=True, **kwargs)


def unpack(archive, root):
    root.mkdir()
    run(['tar', '-xzf', archive, '--no-same-owner', '-C', root])


def package_root(args, repo, payload, root, release_url):
    apk = args.topdir / 'staging_dir/host/bin/apk'
    unpack(payload / 'rootfs.tar.gz', root)
    keys = root / 'etc/apk/keys'
    packages = []
    for name, _ in MODULES:
        matches = sorted(args.kmods.glob(name + '-6.18.60*.apk'))
        if len(matches) != 1:
            raise ValueError(f'Expected exactly one built package for {name}')
        packages.extend(matches)
    run([apk, '--keys-dir', keys, 'verify', *packages, args.kmods / 'packages.adb'])
    run([apk, '--root', root, '--arch', 'aarch64_cortex-a53', '--repositories-file', '/dev/null',
         '--no-network', '--no-scripts', 'add', *packages])
    for name, module in MODULES:
        run([apk, '--root', root, '--no-network', 'info', '-e', name])
        assert (root / 'lib/modules' / KERNEL / module).is_file(), module
    configure_woe_autoload(root)
    write(root / 'etc/apk/repositories.d/sr7420-woe-tx.list', release_url + '/packages.adb\n')
    for name in ('sr7420-radio-start', 'sr7420-boot-guard'):
        target = root / 'usr/sbin' / name
        shutil.copyfile(repo / 'files/usr/sbin' / name, target)
        target.chmod(0o755)
    immutable = [root / name for name in (row.split('  ', 1)[1]
                 for row in (payload / 'root.sha256').read_text().splitlines())]
    for target in (root / 'lib/modules' / KERNEL,):
        immutable.extend(path for path in target.glob('*.ko') if path not in immutable)
    manifest_tree(root, payload / 'root.sha256', immutable)
    shutil.copyfile(payload / 'root.sha256', payload / 'boot/root.sha256')
    manifest_tree(payload / 'boot', payload / 'boot/boot.sha256')
    write(payload / 'woe-tx', 'sr7420-woe-tx-v1\n')
    archive_tree(root, payload / 'rootfs.tar.gz')
    manifest_tree(payload, payload / 'bundle.sha256')


def compile_tar_check(args, repo, launcher):
    staging = args.topdir / 'staging_dir'
    cross, = staging.glob('toolchain-aarch64_cortex-a53_gcc-*_musl/bin/aarch64-openwrt-linux-musl-gcc')
    env = os.environ.copy()
    env['STAGING_DIR'] = str(staging / 'target-aarch64_cortex-a53_musl')
    run([cross, '-Os', '-static', '-Wall', '-Wextra', '-Werror',
         repo / 'installer/src/dlspeed-tar-check.c', '-o', launcher / 'dlspeed-tar-check'], env=env)


def package_launcher(args, repo, launcher, output, release_url, bundle):
    installer = render_installer(repo, release_url + '/' + bundle.name, sha256(bundle), woe_tx=True)
    for destination in (output / 'sr7420-usb.sh', launcher / 'sr7420-usb.sh'):
        write(destination, installer, 0o755)
    compile_tar_check(args, repo, launcher)
    for directory, members in (('policy', stable_payload(repo)), ('autostart', autostart_payload(repo))):
        for name, (data, mode) in members.items():
            target = launcher / directory / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            target.chmod(mode)
    for name in ('sr7420-usb-autostart.sh', 'sr7420-usb-disable.sh'):
        shutil.copyfile(repo / 'installer' / name, launcher / name)
        (launcher / name).chmod(0o755)
    manifest_tree(launcher, launcher / 'launcher.sha256')
    archive = output / 'sr7420-usb44-launcher.tar.gz'
    archive_tree(launcher, archive)
    write_online_launchers(repo, output, launcher, archive, release_url, 'WOE TX')
    return archive


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('topdir', 'r2-release', 'kmods', 'output'):
        parser.add_argument('--' + name, required=True, type=lambda path: Path(path).resolve())
    parser.add_argument('--tag', required=True)
    args = parser.parse_args()
    if not re.fullmatch(r'usb44-woe-tx-\d{8}', args.tag):
        parser.error('Use a fixed WOE TX release tag')
    repo = Path(__file__).resolve().parents[1]
    release_url = f'{REPOSITORY}/releases/download/{args.tag}'
    output = args.output
    output.mkdir()
    base_offline = args.r2_release / 'sr7420-usb44-offline.tar.gz'
    base_launcher = args.r2_release / 'sr7420-usb44-launcher.tar.gz'
    assert sha256(base_offline) == BASE_OFFLINE
    assert sha256(base_launcher) == BASE_LAUNCHER
    payload, root, launcher = (output / name for name in ('payload', 'rootfs', 'launcher'))
    unpack(base_offline, payload)
    unpack(base_launcher, launcher)
    package_root(args, repo, payload, root, release_url)
    bundle = output / base_offline.name
    archive_tree(payload, bundle)
    assert bundle.stat().st_size < 64 * 1024 * 1024
    launcher_archive = package_launcher(args, repo, launcher, output, release_url, bundle)
    assert launcher_archive.stat().st_size < 8 * 1024 * 1024
    for name in ('kexec-tools-corresponding-source.tar.gz', 'COPYING.kexec'):
        shutil.copyfile(args.r2_release / name, output / name)
    base_report = json.loads((args.r2_release / 'bundle-report.json').read_text())
    assert sha256(payload / 'boot/Image') == base_report['image_sha256']
    report = dict(base_report, release=args.tag, kernel_abi=ABI, kernel_release=KERNEL,
                  base_image='usb44-r2-20261118', woe_tx=True, rollback_confirmation_seconds=300,
                  woe_kmod_index_url=release_url + '/packages.adb',
                  hardware_verified=False, bundle_sha256=sha256(bundle),
                  bundle_bytes=bundle.stat().st_size, launcher_sha256=sha256(launcher_archive),
                  launcher_bytes=launcher_archive.stat().st_size,
                  module_sha256={module: sha256(root / 'lib/modules' / KERNEL / module)
                                 for _, module in MODULES})
    write(output / 'bundle-report.json', json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
