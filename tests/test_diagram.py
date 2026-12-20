import io
import unittest

from PIL import Image

from gongtu.diagram import describe, measure_bars


class DiagramTest(unittest.TestCase):
    def fixture(self, *, ink=15, extra=None, connections=()):
        im = Image.new("L", (122, 90), 255)
        for start in (12, 36, 72, 93):
            im.paste(ink, (start, 15, start + 9, 67))
        for bounds in connections:
            im.paste(ink, bounds)
        if extra:
            im.putpixel(extra, ink)
        image = io.BytesIO()
        im.save(image, format="PNG")
        return image.getvalue()

    def test_shifted_shapes(self):
        m = measure_bars("模拟图上有哪些图形相接？", self.fixture(connections=((45, 27, 72, 35),)))
        self.assertEqual(m["count"], 4)
        self.assertEqual([p["width_px"] for p in m["gaps"]], [15, 27, 12])
        self.assertEqual([p["joined_rows"] for p in m["gaps"]], [0, 8, 0])
        self.assertIn("第 2 和第 3 条之间有横向连接", describe(m))
        self.assertIn("仅反映图中像素", describe(m))

    def test_abstain(self):
        q = "示意图中有横向连接吗"
        for params in (dict(ink=225), dict(extra=(0, 0)), dict(extra=(105, 37)),
                       dict(connections=((45, 27, 70, 35),)), dict(connections=((45, 27, 72, 28),)),
                       dict(connections=((45, 27, 72, 30), (45, 35, 72, 37)))):
            with self.subTest(params=params):
                self.assertIsNone(measure_bars(q, self.fixture(**params)))
        self.assertIsNone(measure_bars("能否放行焊点", self.fixture()))
        self.assertIsNone(measure_bars("测量电气连通性", self.fixture()))
