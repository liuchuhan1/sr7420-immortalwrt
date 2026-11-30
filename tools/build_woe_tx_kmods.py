#!/usr/bin/env python3
"""Build and verify the b6 WOE TX kmod updates on a Linux APK build host."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile

from apk_metadata import sha256


ABI = '6.18.60~2b497291254683b6ce56b38338fafb7e-r1'
ARCH = 'aarch64_cortex-a53'
PUBLIC_KEY_HASH = '53b3fe6c8bb045e65f6dcc6519c510ec458bc5bf5b4ee13c9c0d3e436252d8f2'
R2_INDEX_HASH = '14a629ae8bd39065a4f255cba97ac06776d05f224649f637e6762ae9a2e95e44'
NPU_DEP = 'kmod-zte-npu=6.18.60-r2'
MODULES = {
    'kmod-zte-npu': (
        '6.18.60-r1', 'npu.ko',
        'e43f7e66d27b3648ecb8576ef424b7b00b2a8b8dcf213ecf31b1509ea3579dc4',
        'df183dda1dbed9e3af0fc5838be9612a2567c21bf9e878fcff106dbc7501b671',
    ),
    'kmod-zte-fnoffload': (
        '6.18.60-r1', 'fnoffload.ko',
        '35b39ab7d5e8afcfbaceb1ee7a5c7b961d4f8efe98d3812cd0eadd4fd557c05d',
        '3f62efb35d5da6120e643c98aa695d62e858982a2fb941dfe7d1e20b81acb935',
    ),
    'kmod-ath12k': (
        '6.18.60.6.18.26-r1', 'ath12k.ko',
        '4b6d99eaa77e56ef1b22689df01dfe70cb93d312a4e0dfff68a6f298a36b9791',
        '6bd3a167c8fe723498ca0b24883c9dbdaa41f88556dbcd4dca446f1129424adc',
    ),
}


def run(*argv):
    result = subprocess.run([str(arg) for arg in argv], capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f'{Path(argv[0]).name} failed\n{result.stdout}{result.stderr}')
    return result.stdout


def require(condition, message):
    if not condition:
        raise ValueError(message)


def fields(dump, section):
    """Read the scalar and array fields emitted by adbdump for these APKs."""
    match = re.search(rf'^{section}:\n((?:  [^\n]*\n)+)', dump, re.MULTILINE)
    require(match is not None, f'Missing APK {section} section')
    body = match[1]
    entries = list(re.finditer(r'^  ([a-z-]+): (.*)\n', body, re.MULTILINE))
    require(bool(entries) and entries[0].start() == 0, f'Invalid APK {section} section')
    values = {}
    for index, entry in enumerate(entries):
        key, value = entry.groups()
        end = entries[index + 1].start() if index + 1 < len(entries) else len(body)
        detail = body[entry.end():end].splitlines(keepends=True)
        if value == '|':
            require(all(line.startswith('    ') for line in detail), f'Invalid APK field {key}')
            value = ''.join(line[4:] for line in detail)
        elif re.fullmatch(r'# \d+ items?', value):
            require(all(line.startswith('    - ') for line in detail), f'Invalid APK array {key}')
            value = [line[6:].rstrip('\n') for line in detail]
        else:
            require(not detail, f'Unexpected content in APK field {key}')
        require(key not in values, f'Duplicate APK field {key}')
        values[key] = value
    return values


def pkginfo(dump):
    info = {
        key: value for key, value in fields(dump, 'info').items()
        if key not in {'hashes', 'installed-size', 'file-size'}
    }
    # adbdump renders the description as a block and adds a display newline.
    # A newline in the encoded description corrupts the legacy installed database.
    info['description'] = info['description'].removesuffix('\n')
    require('\n' not in info['description'], f'Unexpected multiline description for {info["name"]}')
    return info


def payload(root):
    records = {}
    for path in root.rglob('*'):
        metadata = path.lstat()
        if path.is_symlink():
            content = os.readlink(path)
        elif path.is_file():
            content = sha256(path)
        else:
            require(path.is_dir(), f'Unexpected package path {path}')
            content = None
        records[path.relative_to(root)] = (stat.S_IMODE(metadata.st_mode),
                                           metadata.st_uid, metadata.st_gid, content)
    return records


def build_one(name, apk, key, keys_dir, feed, modules, output, work):
    old_version, module, old_hash, module_hash = MODULES[name]
    source = feed / f'{name}-{old_version}.apk'
    require(sha256(source) == old_hash, f'r2 APK hash mismatch for {source.name}')
    run(apk, '--keys-dir', keys_dir, 'verify', source)
    dump = run(apk, 'adbdump', source)
    info = pkginfo(dump)
    scripts = fields(dump, 'scripts')
    require((info['name'], info['version'], info['arch']) == (name, old_version, ARCH),
            f'Unexpected metadata for {source.name}')
    require([dep for dep in info['depends'] if dep.startswith('kernel=')] == [f'kernel={ABI}'],
            f'Unexpected kernel dependency for {source.name}')
    require(not re.search(r'^(triggers|replaces-priority):', dump, re.MULTILINE),
            f'Unexpected top-level metadata for {source.name}')

    root = work / name / 'source'
    root.mkdir(parents=True)
    run(apk, '--keys-dir', keys_dir, 'extract', '--destination', root, source)
    module_path = Path('lib/modules/6.18.60') / module
    installed = root / module_path
    require(installed.is_file() and not installed.is_symlink(), f'Missing module {module_path}')
    candidate = modules / module
    module_bytes = candidate.read_bytes()
    require(sha256(candidate) == module_hash, f'b6 module hash mismatch for {module}')
    old_stat = installed.stat()
    installed.write_bytes(module_bytes)
    os.utime(installed, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    expected_payload = payload(root)
    require(expected_payload[module_path][-1] == module_hash, f'Staged hash mismatch for {module}')

    info['version'] = old_version.removesuffix('-r1') + '-r2'
    if name == 'kmod-ath12k':
        info['depends'].append(NPU_DEP)
    if name == 'kmod-zte-fnoffload':
        deps = info['depends']
        deps[deps.index('kmod-zte-npu')] = NPU_DEP
    result = output / f'{name}-{info["version"]}.apk'
    options = []
    for field, value in info.items():
        if isinstance(value, list):
            value = ' '.join(value)
        options.extend(('--info', f'{field}:{value}'))
    for phase, script in scripts.items():
        script_file = root.parent / phase
        script_file.write_text(script)
        options.extend(('--script', f'{phase}:{script_file}'))
    run(apk, 'mkpkg', '--sign-key', key, '--files', root, '--output', result, *options)
    run(apk, '--keys-dir', keys_dir, 'verify', result)
    rebuilt = run(apk, 'adbdump', result)
    require(pkginfo(rebuilt) == info and fields(rebuilt, 'scripts') == scripts,
            f'APK metadata or scripts changed during packaging for {name}')
    check_root = root.parent / 'verified'
    check_root.mkdir()
    run(apk, '--keys-dir', keys_dir, 'extract', '--destination', check_root, result)
    require(payload(check_root) == expected_payload, f'APK payload mismatch for {name}')
    return {
        'file': result.name,
        'name': name,
        'version': info['version'],
        'depends': info['depends'],
        'provides': info['provides'],
        'bytes': result.stat().st_size,
        'sha256': sha256(result),
        'r2_apk_sha256': old_hash,
        'module': module_path.as_posix(),
        'module_sha256': module_hash,
    }


def install_closure(apk, feed, index, r2_root, records, work):
    require(sha256(r2_root / 'etc/apk/keys/public-key.pem') == PUBLIC_KEY_HASH,
            'r2 root does not trust the verified r2 signer')
    root = work / 'clean-root'
    run('cp', '-a', r2_root, root)
    opts = [apk, '--root', root, '--arch', ARCH, '--no-network', '--no-cache',
            '--repositories-file', '/dev/null']
    query = [*opts, 'query', '--from', 'installed', '--fields', 'name,version', '--format', 'json']
    require(json.loads(run(*query, 'kernel')) == [{'name': 'kernel', 'version': ABI}],
            'r2 root has the wrong kernel ABI')
    for name, (version, _, _, _) in MODULES.items():
        existing = json.loads(run(*query, name))
        if name == 'kmod-zte-fnoffload' and not existing:
            continue
        require(existing == [{'name': name, 'version': version}], f'r2 root has unexpected {name}')
    requested = [f'{record["name"]}={record["version"]}' for record in records]
    transcript = run(*opts, '--repository', index, '--repository', feed / 'packages.adb',
                     'add', '--upgrade', '--no-scripts', *requested)
    for record in records:
        require(sha256(root / record['module']) == record['module_sha256'],
                f'Clean root installed the wrong module for {record["name"]}')
        expected = [{'name': record['name'], 'version': record['version']}]
        require(json.loads(run(*query, record['name'])) == expected,
                f'Unexpected installed version for {record["name"]}')
    installed = json.loads(run(*query, '--recursive', *MODULES))
    return installed, transcript


def make_archive(output):
    checksum_file = output / 'SHA256SUMS.txt'
    paths = sorted(path for path in output.rglob('*') if path.is_file())
    checksum_file.write_text(''.join(
        f'{sha256(path)}  {path.relative_to(output).as_posix()}\n' for path in paths
    ))
    archive = output / 'sr7420-woe-tx-kmods.tar.gz'
    with tarfile.open(archive, 'w:gz') as bundle:
        for path in [*paths, checksum_file]:
            bundle.add(path, arcname=path.relative_to(output).as_posix())
    (output / f'{archive.name}.sha256').write_text(f'{sha256(archive)}  {archive.name}\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apk', type=Path, required=True, help='OpenWrt apk-tools host executable')
    parser.add_argument('--r2-feed', type=Path, required=True, help='Directory with the verified r2 APKs and packages.adb')
    parser.add_argument('--modules', type=Path, required=True, help='Directory with the stripped b6 modules')
    parser.add_argument('--private-key', type=Path, required=True)
    parser.add_argument('--public-key', type=Path, required=True)
    parser.add_argument('--r2-root', type=Path, required=True,
                        help='Verified r2 USB root filesystem to copy for the offline test install')
    parser.add_argument('--output', type=Path, required=True,
                        help='New directory for the signed package bundle')
    args = parser.parse_args()

    apk, feed, modules, key, public, output = (
        path.resolve() for path in (args.apk, args.r2_feed, args.modules,
                                    args.private_key, args.public_key, args.output)
    )
    require(sha256(public) == PUBLIC_KEY_HASH, 'Public key differs from the verified r2 key')
    require(run('openssl', 'pkey', '-in', key, '-pubout').encode() == public.read_bytes(),
            'Signing key does not match the verified r2 key')
    require(sha256(feed / 'packages.adb') == R2_INDEX_HASH, 'Feed index differs from verified r2')
    require(not output.exists(), f'Output directory already exists: {output}')
    with tempfile.TemporaryDirectory(prefix='.woe-tx-', dir=output.parent) as directory:
        work = Path(directory)
        staging = work / 'bundle'
        keys = staging / 'keys'
        keys.mkdir(parents=True)
        shutil.copy2(public, keys / 'public-key.pem')
        run(apk, '--keys-dir', keys, 'verify', feed / 'packages.adb')
        records = [build_one(name, apk, key, keys, feed, modules, staging, work) for name in MODULES]
        packages = [staging / record['file'] for record in records]
        index = staging / 'packages.adb'
        run(apk, '--keys-dir', keys, 'mkndx', '--sign-key', key, '--description',
            f'SR7420 WOE TX updates for {ABI}', '--output', index, *packages)
        run(apk, '--keys-dir', keys, 'verify', index)
        installed, transcript = install_closure(apk, feed, index, args.r2_root.resolve(),
                                                records, work)
        (staging / 'clean-root-install.log').write_text(transcript)
        report = {
            'kernel_abi': ABI,
            'arch': ARCH,
            'public_key_sha256': PUBLIC_KEY_HASH,
            'r2_index_sha256': R2_INDEX_HASH,
            'index_sha256': sha256(index),
            'packages': records,
            'all_signatures_verified': True,
            'clean_root_install': {'scripts_executed': False, 'installed': installed},
        }
        (staging / 'manifest.json').write_text(json.dumps(report, indent=2) + '\n')
        make_archive(staging)
        staging.rename(output)
    print(output)


if __name__ == '__main__':
    main()
