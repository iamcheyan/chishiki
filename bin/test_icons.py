"""Check that browser icon references are distributable and usable."""
import json
from html.parser import HTMLParser
from pathlib import Path
import struct
import unittest
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parent.parent


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == 'link':
            self.links.append(dict(attrs))


class IconTests(unittest.TestCase):
    def test_icon_links_and_manifest(self):
        parser = Links()
        parser.feed((ROOT / 'web/index.html').read_text(encoding='utf-8'))
        hashes = json.loads((ROOT / 'bin/.template-manifest.json').read_text(encoding='utf-8'))['hashes']
        for rel, name, mime, size in (
            ('icon', 'icon.svg', 'image/svg+xml', None),
            ('alternate icon', 'favicon.png', 'image/png', '32x32'),
            ('apple-touch-icon', 'apple-touch-icon.png', None, '180x180'),
        ):
            with self.subTest(name=name):
                link = next(link for link in parser.links if link.get('rel') == rel)
                self.assertEqual(link.get('href'), name)
                if mime:
                    self.assertEqual(link.get('type'), mime)
                if size:
                    self.assertEqual(link.get('sizes'), size)
                self.assertIn('web/' + name, hashes)
                self.assertTrue((ROOT / 'web' / name).is_file())

    def test_icon_formats(self):
        svg = ET.parse(ROOT / 'web/icon.svg').getroot()
        self.assertEqual(svg.tag, '{http://www.w3.org/2000/svg}svg')
        self.assertEqual(svg.get('viewBox'), '0 0 128 128')
        for name, dimensions in (('favicon.png', (32, 32)), ('apple-touch-icon.png', (180, 180))):
            with self.subTest(name=name):
                data = (ROOT / 'web' / name).read_bytes()
                self.assertEqual(data[:8], b'\x89PNG\r\n\x1a\n')
                self.assertEqual(data[12:16], b'IHDR')
                self.assertEqual(struct.unpack('>II', data[16:24]), dimensions)


if __name__ == '__main__':
    unittest.main()
