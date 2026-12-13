"""Build the GPL source archive exclusively from the current commit."""
import hashlib
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import APP_NAME, APP_VERSION


def main():
    if subprocess.check_output(['git', 'status', '--porcelain'], cwd=ROOT):
        sys.exit('Commit or set aside local changes first')
    name = f'{APP_NAME}-{APP_VERSION}'
    out = ROOT / 'dist' / f'{name}-source.zip'
    out.parent.mkdir(exist_ok=True)
    subprocess.run(['git', 'archive', '--format=zip', f'--prefix={name}/',
                    f'--output={out}', 'HEAD'], check=True, cwd=ROOT)
    with zipfile.ZipFile(out) as archive:
        for path in ('LICENSE', 'README.md', 'web/server.py', 'pan/go.sum', 'app/__init__.py'):
            if archive.read(f'{name}/{path}') != (ROOT / path).read_bytes().replace(b'\r\n', b'\n'):
                sys.exit(f'Unexpected archive file: {path}')
        if archive.testzip():
            sys.exit('Corrupt source archive')
    checksum = hashlib.sha256(out.read_bytes()).hexdigest()
    out.with_suffix('.zip.sha256').write_text(f'{checksum}  {out.name}\n', encoding='ascii')
    print(out.name, checksum)


if __name__ == '__main__':
    main()
