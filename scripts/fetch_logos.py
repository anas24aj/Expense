"""Save a PNG logo per brand domain (api/logo.py DOMAINS) to web/public/logos/<domain>.png.
Official sources first (Wikimedia Commons logo files / brand URLs in OFFICIAL), then the site's own icon, then Google's favicon.
A candidate must be a real PNG, >= 128px wide, <= 80 KB. Files are only written, never executed.
Usage: fetch_logos.py [--force dom ...]   (--force alone re-fetches the LOW list; with domains, just those)"""
import io, re, struct, sys, time
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / 'web' / 'public' / 'logos'
MAX, MIN_PX = 80 * 1024, 128
UA = 'LedgerLogoFetch/1.0 (personal finance app; logo cache)'
doms = re.search(r"DOMAINS = frozenset\('''(.*?)'''", (ROOT / 'api' / 'logo.py').read_text(), re.S).group(1).split()
# domain -> Commons file titles (rendered to 256px) or full https URLs, best first
OFFICIAL = {
    'airtel.in': ['Airtel logo.svg'], 'axisbank.com': ['Axis Bank logo.svg'],
    'federalbank.co.in': ['Federal-Bank-Logo SVG.svg'], 'flynas.com': ['Flynas Logo.svg'],
    'hdfcbank.com': ['HDFC Bank Logo.svg'], 'jahez.net': ['جاهز - Jahez.svg'],
    'luluhypermarket.com': ['Lulu Hypermarket logo.png'], 'mobily.com.sa': ['Mobily Logo.svg'],
    'qatarairways.com': ['Qatar Airways logo.svg'], 'sbi.co.in': ['SBI-logo.svg', 'State Bank of India.svg'],
    'stc.com.sa': ['STC-01.svg'], 'alrajhibank.com.sa': ['Al Rajhi Bank Logo.svg'],
    'amazon.com': ['Amazon logo.svg'], 'hotstar.com': ['Disney+ Hotstar logo.svg'],
    'ikea.com': ['Ikea logo.svg'], 'jio.com': ['Reliance Jio Logo.svg'],
    'mcdonalds.com': ["McDonald's Golden Arches.svg"], 'netflix.com': ['Netflix Logomark.png'],
    'paytm.com': ['Paytm Logo (standalone).svg'], 'play.google.com': ['Google Play 2022 logo.svg'],
    'sab.com': ['SAB logo (since 2023).svg'], 'saudia.com': ['Saudia wordmark logo.svg'],
    'spotify.com': ['Spotify logo Square.svg'], 'talabat.com': ['Talabat logo.svg'],
    'carrefourksa.com': ['https://en.wikipedia.org/wiki/Special:FilePath/Carrefour_Groupe.svg?width=256'],
    'jarir.com': ['https://en.wikipedia.org/wiki/Special:FilePath/Jarir_Bookstore_logo.svg?width=256'],
    'getonecard.app': ['https://www.getonecard.app/images/OneCard_Logo_OneCard_Logo_1.png'],
    'shriramproperties.com': ['https://www.shriramproperties.com/themes/shriram/images/New-logo-1.png'],
    'tiqmo.com': ['https://www.tiqmo.com/assets/big-logo.png'],
    'urpay.com.sa': ['https://urpay.com.sa/neo-api/media/file/urpay_revamp_logo-3.webp'],
}
LOW = '''alrajhibank.com.sa amazon.com carrefourksa.com getonecard.app hotstar.com ikea.com jio.com mcdonalds.com netflix.com
paytm.com play.google.com sab.com saudia.com shriramproperties.com spotify.com talabat.com tiqmo.com'''.split()


def get(url):
    for wait in (0, 8, 20):  # Wikimedia answers 429 when hit fast
        time.sleep(wait)
        try:
            with urlopen(Request(url, headers={'User-Agent': UA}), timeout=15) as r:
                return r.read(4 << 20)
        except Exception as e:
            if getattr(e, 'code', 0) != 429:
                return None


def width(b):
    return struct.unpack('>I', b[16:20])[0] if b and b[:8] == b'\x89PNG\r\n\x1a\n' else 0


def square(b):
    """Re-encode as PNG, at most 256px, padded onto a transparent square (wordmarks); unchanged without Pillow."""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(b)).convert('RGBA')
    except Exception:
        return b
    im.thumbnail((256, 256))
    s = max(im.size)
    c = Image.new('RGBA', (s, s), (0, 0, 0, 0))
    c.paste(im, ((s - im.width) // 2, (s - im.height) // 2))
    o = io.BytesIO()
    c.save(o, 'PNG', optimize=True)
    return o.getvalue()


def sources(d):
    for s in OFFICIAL.get(d, []):
        yield s if s.startswith('http') else f'https://commons.wikimedia.org/wiki/Special:FilePath/{quote(s)}?width=256'
    yield f'https://{d}/apple-touch-icon.png'
    yield f'https://www.{d}/apple-touch-icon.png'
    yield f'https://www.google.com/s2/favicons?domain={d}&sz=256'


if __name__ == '__main__':
    OUT.mkdir(parents=True, exist_ok=True)
    args = sys.argv[1:]
    force = set(args[1:] or LOW) if args[:1] == ['--force'] else set()
    failed = []
    for d in sorted(doms):
        if (OUT / f'{d}.png').exists() and d not in force:
            continue
        b = next((y for y in (square(x) for x in map(get, sources(d)) if x) if width(y) >= MIN_PX and len(y) <= MAX), None)
        if b:
            (OUT / f'{d}.png').write_bytes(b)
        else:
            failed.append(d)
    print(f'failed: {failed}')
