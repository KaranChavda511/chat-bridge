"""Render the README pictures. Needs Google Chrome (or Chromium), Pillow and, for the fonts, the internet.
Run from anywhere: python3 docs/images/src/render.py
Only some of them: add their names, for example: render.py ask step1

  ask, step1 to step5   scenes.html, one sharp PNG per scene, trimmed to the card
  demo                  demo.html, the moving picture (WebP)
  overview.png          not made here: open chat-bridge.pen in Pen (pen.dev) and export the frame "Overview" at 2x.
                        Before you commit it, delete the line "fileToken": it can lead to the file when it is shared in Pen"""
import json, os, re, shutil, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor
from PIL import Image, ImageChops

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.dirname(HERE)
NAMES = sys.argv[1:] or ['ask', 'step1', 'step2', 'step3', 'step4', 'step5', 'demo']
CHROME = next((c for c in ('google-chrome', 'chromium', 'chromium-browser') if shutil.which(c)), None)
if not CHROME:
    sys.exit('Google Chrome or Chromium is needed.')


def chrome(page, *options):
    with tempfile.TemporaryDirectory(prefix='cb-chrome-', ignore_cleanup_errors=True) as tmp:
        return subprocess.run([CHROME, '--headless=new', '--disable-gpu', '--hide-scrollbars', '--user-data-dir=' + tmp, *options,
                               f'file://{HERE}/{page}'], check=True, capture_output=True, text=True).stdout


def shot(page, width, height, scale):
    with tempfile.TemporaryDirectory(prefix='cb-shot-') as tmp:
        chrome(page, f'--force-device-scale-factor={scale}', f'--window-size={width},{height}', f'--screenshot={tmp}/shot.png')
        return Image.open(f'{tmp}/shot.png').convert('RGB')


def scene(name):
    im = shot(f'scenes.html#{name}', 1100, 1800, 2)
    box = ImageChops.difference(im, Image.new('RGB', im.size, (255, 0, 255))).getbbox()  # the page around the card is magenta
    im.crop(box).save(os.path.join(OUT, f'{name}.png'), optimize=True)


def demo(fps=20, scale=1.5, at_once=10):
    plan = json.loads(re.search(r'<body>(\[\[.*?\]\])', chrome(f'demo.html?plan={fps}', '--dump-dom'), re.S).group(1))
    w, h = int(1000 * scale), int(500 * scale)

    def part(some):
        im = shot('demo.html?at=' + ','.join(str(t) for t, _ in some), 1000, 500 * len(some), scale)
        return [im.crop((0, i * h, w, (i + 1) * h)) for i in range(len(some))]
    with ThreadPoolExecutor(4) as pool:
        frames = [f for p in pool.map(part, [plan[i:i + at_once] for i in range(0, len(plan), at_once)]) for f in p]
    frames[0].save(os.path.join(OUT, 'demo.webp'), save_all=True, append_images=frames[1:], duration=[round(ms) for _, ms in plan],
                   loop=0, quality=80, method=4)


for name in NAMES:
    demo() if name == 'demo' else scene(name)
    path = os.path.join(OUT, name + ('.webp' if name == 'demo' else '.png'))
    print(f'{path}  {"x".join(map(str, Image.open(path).size))}  {os.path.getsize(path) // 1024} KB')
