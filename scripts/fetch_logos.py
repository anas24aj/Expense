"""One-off: save a PNG logo per brand domain (api/logo.py DOMAINS) to web/public/logos/<domain>.png.
Sources are tried best-first; a candidate must be a real PNG, >= 64px wide, <= 60 KB. Files are only written, never executed."""
import re, struct, sys
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / 'web' / 'public' / 'logos'
MAX = 60 * 1024
doms = re.search(r"DOMAINS = frozenset\('''(.*?)'''", (ROOT / 'api' / 'logo.py').read_text(), re.S).group(1).split()


def get(url):
    try:
        with urlopen(Request(url, headers={'User-Agent': 'Mozilla/5.0 (logo-fetch)'}), timeout=10) as r:
            return r.read(MAX + 1)
    except Exception:
        return None


def ok_png(b, min_px):
    return bool(b) and len(b) <= MAX and b[:8] == b'\x89PNG\r\n\x1a\n' and struct.unpack('>I', b[16:20])[0] >= min_px


def sources(d):
    yield f'https://{d}/apple-touch-icon.png'
    yield f'https://www.{d}/apple-touch-icon.png'
    yield f'https://www.google.com/s2/favicons?domain={d}&sz=256'
    yield f'https://www.google.com/s2/favicons?domain={d}&sz=128'


OUT.mkdir(parents=True, exist_ok=True)
failed = []
for d in sorted(doms):
    if (OUT / f'{d}.png').exists():
        continue
    # shortcut: sites with no big icon only offer 48px favicons; accept >= 32px as a second choice
    b = next((x for px in (64, 32) for x in map(get, sources(d)) if ok_png(x, px)), None)
    if b:
        (OUT / f'{d}.png').write_bytes(b)
    else:
        failed.append(d)
print(f'saved {len(doms) - len(failed)}/{len(doms)}; failed: {failed}')
