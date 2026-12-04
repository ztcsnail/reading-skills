#!/usr/bin/env python3
import argparse
import math
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from bs4 import BeautifulSoup


def font_css() -> str:
    candidates = [
        (Path("/System/Library/Fonts/STHeiti Light.ttc"), Path("/System/Library/Fonts/STHeiti Medium.ttc")),
        (Path("/mnt/c/Windows/Fonts/msyh.ttc"), Path("/mnt/c/Windows/Fonts/msyhbd.ttc")),
        (Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"), Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc")),
    ]
    for regular, bold in candidates:
        if regular.exists():
            bold = bold if bold.exists() else regular
            return f'@font-face{{font-family:MapCN;src:url("file://{regular}");font-weight:400}}\n@font-face{{font-family:MapCN;src:url("file://{bold}");font-weight:700}}'
    return ""


def map_markup(headings: list[str]) -> str:
    if not headings:
        headings = ["核心观点", "证据与边界", "行动与反馈"]
    group_count = min(4, len(headings))
    size = math.ceil(len(headings) / group_count)
    cards = []
    for index in range(group_count):
        items = headings[index * size:(index + 1) * size]
        if not items:
            continue
        body = "".join(f"<p>{item}</p>" for item in items)
        cards.append(f'<div class="route"><b>{index + 1:02d}</b><h3>学习路径 {index + 1}</h3>{body}</div>')
    return f'''<section class="map-page"><small>KNOWLEDGE ARCHITECTURE · 知识架构</small><h2>一张图，看懂全文</h2><p class="map-lead">先建立全局坐标，再进入具体章节；把观点放进“事实—模型—行动—反馈”的闭环中理解。</p><div class="north"><b>北极星问题</b><br>哪些观点值得保留，它们在什么条件下成立，又该如何转化为行动？</div><div class="flow">观察　→　建模　→　行动　→　反馈　→　更新　↺</div><div class="routes">{"".join(cards)}</div><div class="loop">学习闭环：事实优先 → 多模型检查 → 明确边界 → 小步行动 → 记录反馈 → 更新信念</div></section>'''


def build(source: Path, target: Path) -> None:
    if not source.is_file():
        raise FileNotFoundError(source)
    if target.exists():
        raise FileExistsError(target)
    soup = BeautifulSoup(source.read_text(encoding="utf-8"), "html.parser")
    article = soup.find("article")
    if article is None:
        raise ValueError("input HTML has no <article>")
    headings = [h.get_text(" ", strip=True) for h in article.find_all("h2")]
    for old in ("🧠", "📈", "🎲", "🌱", "⚙️", "📚"):
        for node in soup.find_all(string=lambda value: value and old in value):
            node.replace_with(node.replace(old, "◆"))
    cover = article.find("section")
    if cover:
        cover["class"] = list(cover.get("class", [])) + ["cover"]
        cover.insert_after(BeautifulSoup(map_markup(headings), "html.parser").section)
    for heading in article.find_all("h2"):
        if heading.parent.name == "section" and "map-page" not in heading.parent.get("class", []):
            heading.parent["class"] = list(heading.parent.get("class", [])) + ["chapter-head"]
    css = font_css() + '''
@page{size:A4;margin:15mm 14mm 17mm;@bottom-left{content:"LEARNING MAP";color:#718078;font-size:8pt}@bottom-right{content:counter(page);color:#718078;font-size:8pt}}
@page:first{margin:0;@bottom-left{content:none}@bottom-right{content:none}}
*{box-sizing:border-box}html,body{margin:0!important;padding:0!important;background:#f5f1e8!important}body{font-family:MapCN,"Microsoft YaHei",sans-serif!important;color:#25332d!important}article{max-width:none!important;margin:0!important;padding:0!important;background:transparent!important;font-size:10.5pt!important;line-height:1.76!important}.cover{height:297mm;margin:0!important;padding:64mm 25mm!important;border-radius:0!important;page-break-after:always}.map-page{page-break-after:always;min-height:250mm;padding:4mm 2mm}.map-page h2{font-size:23pt!important;color:#173b30!important;text-align:left!important}.map-page small{color:#9a6e35;font-weight:700;letter-spacing:.15em}.map-lead{color:#5a675f}.north{padding:6mm;border-radius:4mm;background:#1f493d;color:#fff;font-size:14pt}.flow{margin:5mm 0;text-align:center;color:#a97838;font-size:13pt}.routes{display:grid;grid-template-columns:1fr 1fr;gap:4mm}.route{min-height:46mm;padding:5mm;border:.35mm solid #d9c9aa;border-radius:4mm;background:#fffdf8}.route b{color:#28604d}.route h3{margin:2mm 0;color:#203d34}.route p{margin:1mm 0!important;color:#536158;font-size:9.5pt}.loop{margin-top:5mm;padding:4mm;border-left:1.4mm solid #b58b48;background:#f3ead9;font-weight:700}.chapter-head{margin-top:9mm!important;break-after:avoid}.chapter-head h2{color:#173b30!important;font-size:17pt!important}section{break-inside:avoid}p{orphans:3;widows:3}
'''
    style = soup.new_tag("style")
    style.string = css
    soup.head.append(style)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="learning-map-") as directory:
        intermediate = Path(directory) / "print.html"
        intermediate.write_text(str(soup), encoding="utf-8")
        if shutil.which("weasyprint"):
            subprocess.run(["weasyprint", str(intermediate), str(target)], check=True)
        else:
            subprocess.run([sys.executable, str(Path(__file__).with_name("render_pdf.py")), str(intermediate), str(target)], check=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build an A4 Learning Map PDF from a corrected WeChat HTML article.")
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    build(args.input.resolve(), args.output.resolve())
    print(args.output.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
