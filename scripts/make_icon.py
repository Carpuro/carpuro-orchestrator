"""Draw the app icon: a central orchestrator node wired to three agent nodes.

Writes src/orch/ui/orch.ico (multi-size, for the window and Desktop shortcut)
and src/orch/ui/orch.png (favicon). Run: python scripts/make_icon.py
"""

from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parents[1] / "src" / "orch" / "ui"
S = 1024  # draw large, downsample for crisp small sizes

BG = (24, 26, 38, 255)
LINE = (124, 156, 255, 255)
HUB = (124, 156, 255, 255)
NODES = [(232, 130, 90, 255), (111, 211, 155, 255), (240, 180, 90, 255)]


def draw() -> Image.Image:
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((32, 32, S - 32, S - 32), radius=210, fill=BG)

    hub = (S // 2, S // 2 + 70)
    nodes = [(S // 2, 250), (265, 720), (S - 265, 720)]
    for x, y in nodes:
        d.line((hub, (x, y)), fill=LINE, width=46)
    r_hub, r_node = 120, 92
    d.ellipse((hub[0] - r_hub, hub[1] - r_hub, hub[0] + r_hub, hub[1] + r_hub), fill=HUB)
    d.ellipse((hub[0] - 52, hub[1] - 52, hub[0] + 52, hub[1] + 52), fill=BG)
    for (x, y), color in zip(nodes, NODES):
        d.ellipse((x - r_node, y - r_node, x + r_node, y + r_node), fill=color, outline=BG, width=22)
    return img


def main() -> None:
    img = draw()
    img.resize((256, 256), Image.LANCZOS).save(OUT / "orch.png")
    img.save(OUT / "orch.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print(f"wrote {OUT / 'orch.ico'} and {OUT / 'orch.png'}")


if __name__ == "__main__":
    main()
