"""The pages of web/ and their scripts agree. No model nor web stack needed: runs everywhere, CI included."""
import os, re, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class PageTest(unittest.TestCase):
    def test_scripts_only_look_up_existing_elements(self):
        """A button removed from the page but still looked up by the script stops it there (the menu did not open)."""
        for folder in os.listdir(os.path.join(ROOT, "web")):
            page, script = (os.path.join(ROOT, "web", folder, f) for f in ("index.html", "app.js"))
            if not os.path.isfile(script):
                continue
            with open(page, encoding="utf-8") as f, open(script, encoding="utf-8") as g:
                html, js = f.read(), g.read()
            missing = sorted(i for i in set(re.findall(r'\$\("#([\w-]+)"\)', js)) if f'id="{i}"' not in html)
            self.assertEqual(missing, [], folder)
