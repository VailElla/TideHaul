"""Exercise the compiled engine without visiting a remote share."""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import APP_VERSION
from web.pan import PanEngine


def main():
    binary = ROOT / 'build' / ('pan-engine.exe' if os.name == 'nt' else 'pan-engine')
    with tempfile.TemporaryDirectory() as temp:
        base = Path(temp)
        engine = PanEngine(binary, base / 'state', base / 'downloads', APP_VERSION)
        try:
            print('Engine', engine.call('ping', timeout=15))
            if engine.call('listTasks'):
                raise RuntimeError('Expected a clean queue')
            result = engine.call('detect', text='https://pan.baidu.com/s/1Example')
            if not any(item['provider'] == 'baidu' for item in result['shares']):
                raise RuntimeError('Share detection failed')
        finally:
            engine.close()


if __name__ == '__main__':
    main()
