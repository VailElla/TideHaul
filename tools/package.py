"""Build a native portable distribution with the already-tested Go engine."""
import hashlib
import importlib.metadata as metadata
import os
import platform
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import APP_NAME, APP_VERSION


def notices(dest):
    """Bundle local dependency notices, not absolute module or interpreter paths."""
    with dest.open('w', encoding='utf-8') as out:
        def section(name, files):
            print(f'\n===== {name} =====\n', file=out)
            for file in files:
                print(file.read_text(encoding='utf-8', errors='replace'), file=out)

        python_license = Path(sys.base_prefix if os.name == 'nt' else sysconfig.get_path('stdlib')) / 'LICENSE.txt'
        section(f'Python {platform.python_version()}', [python_license])
        for dist in sorted(metadata.distributions(), key=lambda d: d.name.lower()):
            files = [Path(dist.locate_file(p)) for p in dist.files or ()
                     if p.name.upper().startswith(('LICENSE', 'LICENCE', 'COPYING', 'NOTICE')) and '.dist-info/' in str(p)]
            section(f'{dist.name} {dist.version}', files)
        go_root = subprocess.check_output(['go', 'env', 'GOROOT'], text=True).strip()
        root = Path(go_root)
        section('Go', [next(p for p in (root / 'LICENSE', root.parent / 'LICENSE') if p.is_file())])
        modules = subprocess.check_output([
            'go', 'list', '-deps', '-mod=readonly', '-tags', 'nowebtorrent,purego_utp',
            '-f', '{{if .Module}}{{if not .Module.Main}}{{.Module.Path}} {{.Module.Version}} {{.Module.Dir}}{{end}}{{end}}',
            './cmd/pan-engine'], cwd=ROOT / 'pan', text=True)
        for line in sorted(set(modules.splitlines()) - {''}):
            name, version, folder = line.split(' ', 2)
            files = sorted(p for p in Path(folder).iterdir() if p.is_file()
                           and p.name.upper().startswith(('LICENSE', 'LICENCE', 'COPYING', 'NOTICE', 'UNLICENSE')))
            if not files:
                raise ValueError(f'Missing license for {name} {version}')
            section(f'{name} {version} (https://pkg.go.dev/{name}@{version})', files)

            if name == 'github.com/anacrolix/upnp':
                # The module LICENCE is MPL-2.0. The ported code carries additional BSD terms.
                source = (Path(folder) / 'upnp.go').read_text(encoding='utf-8')
                print(source.split('\n\n', 1)[0], file=out)


def main():
    system = {'win32': 'windows', 'darwin': 'macos', 'linux': 'linux'}[sys.platform]
    arch = {'amd64': 'x64', 'x86_64': 'x64', 'arm64': 'arm64', 'aarch64': 'arm64'}[platform.machine().lower()]
    name = f'{APP_NAME}-{APP_VERSION}-{system}-{arch}'
    engine = 'pan-engine.exe' if os.name == 'nt' else 'pan-engine'
    build = ROOT / 'build'
    staging = build / 'portable'
    bundle = staging / APP_NAME
    subprocess.run([
        sys.executable, '-m', 'PyInstaller', '--noconfirm', '--onedir', '--noupx',
        '--name', APP_NAME, '--paths', str(ROOT), '--specpath', str(build),
        '--distpath', str(staging), '--workpath', str(build / 'freeze'),
        '--add-data', f'{ROOT / "web/static"}:web/static', '--add-data', f'{ROOT / "LICENSE"}:.',
        '--add-binary', f'{build / engine}:build', '--collect-submodules', 'yt_dlp.extractor',
        *[flag for dist in ('yt-dlp', 'curl-cffi', 'websockets', 'requests', 'urllib3', 'certifi',
                            'brotli', 'mutagen', 'pycryptodomex') for flag in ('--copy-metadata', dist)],
        str(ROOT / 'tools/launcher.py')], cwd=ROOT, check=True)
    for doc in ('LICENSE', 'README.md', 'RELEASING.md'):
        shutil.copyfile(ROOT / doc, bundle / doc)
    shutil.copyfile(ROOT / 'web/README.md', bundle / 'WEB.md')
    for guide in ('ACCOUNTS.md', 'PARITY.md'):
        shutil.copyfile(ROOT / 'web' / guide, bundle / guide)
    notices(bundle / 'THIRD-PARTY.txt')
    archive = Path(shutil.make_archive(str(ROOT / 'dist' / name), 'zip' if os.name == 'nt' else 'gztar',
                                       root_dir=staging, base_dir=APP_NAME))
    with archive.open('rb') as f:
        digest = hashlib.file_digest(f, 'sha256').hexdigest()
    archive.with_name(archive.name + '.sha256').write_text(f'{digest}  {archive.name}\n', encoding='ascii', newline='\n')
    print(archive.name, digest)


if __name__ == '__main__':
    main()
