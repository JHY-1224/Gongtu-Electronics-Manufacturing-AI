"""Conservative pixel measurements on flat diagrams, never electrical inspection."""
from io import BytesIO
from itertools import groupby
import re

from PIL import Image


def measure_bars(question, frame):
    """Return horizontal spans for simple upright bars, or abstain on ambiguous rasters."""
    if not (re.search(r"横向|相连|连接|连通|间隙|相接|相隔", question)
            and re.search(r"示意|模拟|图形|竖向|竖条|直条", question)):
        return None
    with Image.open(BytesIO(frame)) as src:
        im = src.convert("RGB")
    width, height = im.size
    if min(width, height) < 32 or max(width, height) > 1536:
        return None
    colors = im.getcolors(256)
    if not colors or len(colors) < 2:
        return None
    (bg_count, bg), (count, ink) = sorted(colors, reverse=True)[:2]
    if (bg_count + count < width * height * 0.95 or count < width * height * 0.01
            or max(abs(a-b) for a,b in zip(bg, ink)) < 50):
        return None
    if any(im.getpixel(p) != bg for p in [(0,0), (0,height-1), (width-1,0), (width-1,height-1)]):
        return None
    # Exact foreground only. Resampling, natural texture and partial occlusion can cause abstention.
    pixels = im.load()
    columns = [[y for y in range(height) if pixels[x,y] == ink] for x in range(width)]
    top = min(c[0] for c in columns if c)
    end = max(c[-1] for c in columns if c) + 1
    span = end - top
    if span < 12 or span < height / 10:
        return None
    bars = []
    for full, group in groupby(range(width), lambda i: len(columns[i]) >= span * 0.8):
        if full:
            indexes = list(group)
            if len(indexes) < 3 or len(indexes) >= span:
                return None
            if any(columns[x][-1] - columns[x][0] + 1 != len(columns[x]) for x in indexes):
                return None
            bars.append((indexes[0], indexes[-1]+1))
    if not 2 <= len(bars) <= 16:
        return None
    if any(columns[x] for x in range(bars[0][0])) or any(columns[x] for x in range(bars[-1][1],width)):
        return None
    gaps = []
    for index, ((_, left), (right, _)) in enumerate(zip(bars, bars[1:]), 1):
        if right-left < 2:
            return None
        rows = [y for y in range(top,end) if all(pixels[x,y] == ink for x in range(left-1,right+1))]
        if any(pixels[x,y] != bg for y in range(top,end) if y not in rows for x in range(left,right)):
            return None
        if rows and (len(rows) < 2 or len(rows) > span/2 or rows[-1]-rows[0]+1 != len(rows)):
            return None
        gaps.append({"pair": [index,index+1], "width_px": right-left, "joined_rows": len(rows)})
    return {"size": [width,height], "count": len(bars), "gaps": gaps}


def describe(measurement):
    observations = []
    for gap in measurement["gaps"]:
        a, b = gap["pair"]
        relation = f'有横向连接（连续 {gap["joined_rows"]} 行像素）' if gap["joined_rows"] else f'有 {gap["width_px"]} 像素间隙'
        observations.append(f"第 {a} 和第 {b} 条之间{relation}")
    return (f'图形测量（从左到右，共 {measurement["count"]} 条）\n' + "。".join(observations)
            + "。仅反映图中像素关系，电气导通与缺陷性质需另行确认。")
