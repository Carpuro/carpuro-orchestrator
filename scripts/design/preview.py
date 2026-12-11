"""Validate the baseline's supported Pencil subset and render offline SVG previews."""

import argparse
import copy
import html
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class Preview:
    supported = {"frame", "rectangle", "ellipse", "text", "ref"}

    def __init__(self, document):
        self.document = document
        self.nodes = {}
        if document.get("version") != "2.27":
            raise ValueError("This offline preview supports the baseline's 2.27 schema only; use Pencil for other versions.")
        for page in document["children"]:
            if page["type"] != "page":
                raise ValueError("Document root children must be pages")
            self.index(page)
        for node in self.nodes.values():
            if node["type"] == "page":
                continue
            if node["type"] not in self.supported:
                raise ValueError(f"Unsupported node type {node['type']}: export this design with Pencil.")
            if node["type"] == "ref":
                target = self.nodes.get(node["ref"])
                if not target or not target.get("reusable"):
                    raise ValueError(f"Invalid component reference {node['ref']}")
            elif node["type"] == "frame" and node.get("layout") != "none":
                raise ValueError("Offline preview supports absolute layout only; use Pencil for flex layouts.")
            for key in ("width", "height"):
                if key in node and (not isinstance(node[key], (int, float)) or node[key] < 0):
                    raise ValueError(f"Invalid {key} on {node['id']}")
            for key, value in node.items():
                if isinstance(value, str) and value.startswith("$"):
                    if value[1:] not in document["variables"]:
                        raise ValueError(f"Unknown variable {value} on {node['id']}")

    def index(self, node):
        if node["id"] in self.nodes:
            raise ValueError(f"Duplicate node ID: {node['id']}")
        if "/" in node["id"]:
            raise ValueError("Node IDs cannot contain slashes")
        self.nodes[node["id"]] = node
        for child in node.get("children", []):
            self.index(child)

    def value(self, value, mode):
        if not isinstance(value, str) or not value.startswith("$"):
            return value
        variable = self.document["variables"][value[1:]]["value"]
        if not isinstance(variable, list):
            return self.value(variable, mode)
        found = None
        for choice in variable:
            if not choice.get("theme") or choice["theme"].get("mode", mode) == mode:
                found = choice["value"]
        if found is None:
            raise ValueError(f"No value for {value} in {mode}")
        return self.value(found, mode)

    def draw(self, node, mode="light", resolving=()):
        if node["type"] == "ref":
            if node["ref"] in resolving:
                raise ValueError("Circular component reference")
            target = copy.deepcopy(self.nodes[node["ref"]])
            target.update({k:v for k,v in node.items() if k not in {"type", "ref", "descendants"}})
            if node.get("descendants"):
                raise ValueError("Use Pencil to export component descendant overrides")
            return self.draw(target, mode, (*resolving, node["ref"]))
        mode = node.get("theme", {}).get("mode", mode)
        x,y,w,h = (node.get(k,0) for k in ("x","y","width","height"))
        fill = self.value(node.get("fill", "#00000000"), mode)
        stroke = self.value(node.get("stroke", "none"), mode)
        sw = node.get("strokeWidth", 0)
        if not all(isinstance(v,str) for v in (fill,stroke)) or not isinstance(sw,(int,float)):
            raise ValueError("Use Pencil to export complex fills and strokes")
        attrs = f'fill="{html.escape(fill)}" stroke="{html.escape(stroke)}" stroke-width="{sw}"'
        kind = node["type"]
        if kind == "text":
            size = self.value(node.get("fontSize",14), mode)
            line = size * node.get("lineHeight",1.45)
            content = node.get("content", "")
            chunks=[]
            for i,value in enumerate(content.splitlines()):
                chunks.append(f'<tspan x="0" y="{size+i*line}">{html.escape(value)}</tspan>')
            return (f'<g transform="translate({x},{y})"><text fill="{html.escape(fill)}" '
                    f'font-family="{html.escape(node.get("fontFamily","Segoe UI"))},sans-serif" '
                    f'font-size="{size}" font-weight="{node.get("fontWeight","400")}">'
                    + ''.join(chunks) + '</text></g>')
        if kind == "ellipse":
            return f'<ellipse cx="{x+w/2}" cy="{y+h/2}" rx="{w/2}" ry="{h/2}" {attrs}/>'
        radius = node.get("cornerRadius",0)
        if not isinstance(radius,(int,float)):
            raise ValueError("Use Pencil to export per-corner radii")
        shape=f'<rect x="0" y="0" width="{w}" height="{h}" rx="{radius}" {attrs}/>'
        children=''.join(self.draw(child,mode,resolving) for child in node.get("children",[]))
        return f'<g transform="translate({x},{y})">{shape}{children}</g>'

    def artboard(self, board):
        board = dict(board, x=0, y=0)
        return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{board["width"]}" '
                f'height="{board["height"]}" viewBox="0 0 {board["width"]} {board["height"]}" '
                f'role="img" aria-label="{html.escape(board["name"])}">'
                f'<title>{html.escape(board["name"])}</title>{self.draw(board)}</svg>')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--design",type=Path,default=ROOT/"design/nexo.pen")
    parser.add_argument("--check",action="store_true")
    args=parser.parse_args()
    design=json.loads(args.design.read_text(encoding="utf-8"))
    preview=Preview(design)
    boards=[board for page in design["children"] for board in page.get("children",[])]
    rendered=[(board,preview.artboard(board)) for board in boards]
    if args.check:
        print(f"Valid baseline subset: {len(preview.nodes)} unique nodes, {len(boards)} artboards; all references and variables resolve.")
        return
    folder=args.design.parent/"previews"
    folder.mkdir(exist_ok=True)
    figures=[]
    options=[]
    for i,(board,svg) in enumerate(rendered):
        slug=re.sub(r"[^a-z0-9]+","-",board["name"].lower()).strip("-")
        (folder/(slug+".svg")).write_text(svg+"\n",encoding="utf-8")
        options.append(f'<option value="screen-{i}">{html.escape(board["name"])}</option>')
        figures.append(f'<figure id="screen-{i}" {"hidden" if i else ""}><img src="previews/{slug}.svg" alt="{html.escape(board["name"])}" width="{board["width"]}" height="{board["height"]}"></figure>')
    page='''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Nexo design baseline</title><style>
*{box-sizing:border-box}body{margin:0;background:#17191f;color:#eceef3;font:14px/1.5 'Segoe UI',sans-serif}
header{padding:16px 24px;border-bottom:1px solid #343640;display:flex;flex-wrap:wrap;gap:16px;align-items:center}
h1{font-size:18px;margin:0}label{margin-left:auto}select,button{font:inherit;padding:7px 10px;background:#252832;color:#eceef3;border:1px solid #505465;border-radius:6px}
a{color:#b7caff}p{margin:0;padding:12px 24px;font-size:12px;color:#bfc2ce}figure{margin:12px auto 30px;max-width:1440px;padding:0 12px}img{display:block;width:100%;height:auto;border:1px solid #343640;border-radius:8px}[hidden]{display:none!important}
</style></head><body><header><h1>Nexo · Current layout baseline</h1><a href="README.md">Setup &amp; workflow</a><a href="nexo.pen">Editable .pen source</a><label>Screen <select id="screen-picker">OPTIONS</select></label><button id="zoom" type="button" aria-pressed="false">Actual size</button></header><p>Source-based draft · c30a887 · sample content · owner review pending. Offline SVG preview; Pencil rendering remains unverified.</p>FIGURES
<script>
const picker=document.getElementById('screen-picker'),zoom=document.getElementById('zoom');
picker.addEventListener('change',()=>{document.querySelectorAll('figure').forEach(f=>f.hidden=f.id!==picker.value);});
zoom.addEventListener('click',()=>{const actual=zoom.getAttribute('aria-pressed')!=='true';zoom.setAttribute('aria-pressed',String(actual));zoom.textContent=actual?'Fit to window':'Actual size';document.querySelectorAll('figure').forEach(f=>{f.style.maxWidth=actual?'none':'1440px';f.querySelector('img').style.width=actual?f.querySelector('img').getAttribute('width')+'px':'100%';});});
</script></body></html>'''.replace('OPTIONS',''.join(options)).replace('FIGURES','\n'.join(figures))
    (args.design.parent/"index.html").write_text(page,encoding="utf-8")
    print(f"Rendered {len(boards)} SVGs and {args.design.parent/'index.html'}")


if __name__=="__main__":main()
