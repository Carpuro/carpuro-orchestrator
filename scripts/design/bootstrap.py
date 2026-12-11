"""Create the first source-based Pencil baseline. Never overwrite reviewed designs."""

import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
UI = ROOT / "src/nexo/ui"
serial = 0


def node(kind, name, x=0, y=0, **props):
    global serial
    serial += 1
    return dict(id=f"nexo-{serial:05}", type=kind, name=name, x=x, y=y, **props)


def frame(name, x, y, width, height, children=(), fill="$bg", **props):
    return node("frame", name, x, y, width=width, height=height, layout="none",
                fill=fill, children=list(children), **props)


def text(content, x, y, width=300, size=14, color="$text", weight="400"):
    lines = content.count("\n") + 1
    return node("text", content.splitlines()[0][:65], x, y, width=width,
                height=round(size * 1.5 * lines + 3), textGrowth="fixed-width-height",
                content=content, fontFamily="Segoe UI", fontSize=size, fontWeight=weight,
                lineHeight=1.45, fill=color)


def rect(name, x, y, width, height, fill="$border", radius=0):
    return node("rectangle", name, x, y, width=width, height=height, fill=fill, cornerRadius=radius)


def pill(label, x, y, width=110, color="$accent-text", bg="$accent-bg"):
    return frame(label, x, y, width, 26, [text(label, 8, 4, width-16, 11, color)],
                 fill=bg, cornerRadius=6)


def button(label, x, y, width=110, primary=False):
    return frame(label, x, y, width, 30,
                 [text(label, 10, 5, width-20, 12, "$solid-ink" if primary else "$text")],
                 fill="$accent" if primary else "$surface-2", cornerRadius=6,
                 stroke="$border", strokeWidth=1)


def mono(content, x, y, width=300, color="$text"):
    item = text(content, x, y, width, 12, color)
    item["fontFamily"] = "Cascadia Code"
    return item


def ref(component, x=0, y=0):
    return node("ref", component["name"], x, y, ref=component["id"])


def variables():
    css = (UI / "vendor/radix-colors.css").read_text(encoding="utf-8")
    palettes = {}
    for mode, suffix in (("light", ": light"), ("dark", "-dark: explicit")):
        values = {}
        for color in ("slate", "indigo", "violet", "green", "amber", "red"):
            match = re.search(r"/\* " + color + re.escape(suffix) + r" \*/\s*[^\{]+\{([^}]+)", css)
            if not match:
                raise ValueError(f"Missing source palette {color} {mode}")
            values.update(re.findall(r"--([\w-]+):\s*(#[0-9a-f]+);", match[1]))
        palettes[mode] = values
    aliases = {"bg":"slate-1", "surface-1":"slate-2", "surface-2":"slate-3",
               "border":"slate-6", "text":"slate-12", "text-2":"slate-11",
               "text-3":"slate-10", "accent":"indigo-9", "accent-text":"indigo-11",
               "accent-bg":"indigo-3", "green":"green-11", "green-bg":"green-3",
               "amber":"amber-11", "amber-bg":"amber-3", "red":"red-11",
               "red-bg":"red-3", "violet":"violet-11", "violet-bg":"violet-3"}
    result = {name:{"type":"color", "value":[{"value":palettes[mode][radix],"theme":{"mode":mode}}
                  for mode in ("light", "dark")]} for name, radix in aliases.items()}
    # tokens.css slightly lifts dark secondary text to meet its contrast target.
    base, high = palettes["dark"]["slate-11"], palettes["dark"]["slate-12"]
    lifted = "#" + "".join(f"{round(int(base[i:i+2],16)*.96+int(high[i:i+2],16)*.04):02x}" for i in (1,3,5))
    result["text-2"]["value"][1]["value"] = lifted
    result["solid-ink"] = {"type":"color", "value":"#fcfcfd"}
    for n in (4,8,12,16,24):
        result[f"space-{n}"] = {"type":"number", "value":n}
    return result, aliases


def agent(name, x, used):
    c = [rect("Logo tile", 16, 16, 30, 30, "$surface-1", 6), text(name[0],25,20,20,14),
         text(name,58,14,180,14,weight="600"), text("● Ready",58,37,130,11,"$green"),
         text("5h window",16,68,135,11,"$text-2"), text(f"{used}% used",193,68,76,11,"$text-2"),
         rect("Usage track",16,91,247,5,"$border",2), rect("Usage fill",16,91,247*used/100,5,"$accent",2),
         text("Sample usage",16,105,180,11,"$text-2")]
    return frame(name, x, 0, 280, 132, c, "$surface-2", cornerRadius=10, stroke="$border", strokeWidth=1)


def sidebar():
    c=[text("‹ Collapse",16,12,250,11,"$text-2"),button("Current  6",12,44,125,True),button("History",145,44,136),
       text("Recovery & idle settings",16,88,265,11,"$text-2"),text("Needs you · 1",16,122,265,12,"$amber", "600"),
       text("Restore project navigation",24,154,252,12),pill("Review",24,181,76,"$amber","$amber-bg"),
       rect("Section divider",0,224,300,1),text("▾ Nexo Development",16,242,280,14,weight="600"),
       text("Queue ON · Running 0/3",24,274,260,11,"$green"),text("Next: Restart when idle",24,298,260,11,"$text-2"),
       button("Project settings",16,330,132),button("+ Objective",156,330,126)]
    for i,(title,count,color) in enumerate([( "O1 · Nothing gets lost or stuck","13/26","$accent-text"),
          ("O2 · Precise with tokens","3/5","$violet"),("O3 · See everything live","3/17","$green"),
          ("O4 · Plan like Jira","6/6","$amber")]):
        y=382+i*92
        c.extend([text(title,20,y,267,12,color,"600"),text(count,20,y+23,80,11,"$text-2"),
                  rect("Objective progress track",85,y+30,193,4,"$border",2),
                  rect("Objective progress",85,y+30,193*[.5,.6,.18,1][i],4,color,2)])
        if i<3:c.append(text(["Restart when idle · Queued #1","Explain model routing · Start","Live activity feed · Review"][i],30,y+49,250,11,"$text-2"))
    c.extend([text("Unplanned",20,760,267,12,"$text-2"),text("+ New task",30,788,250,12,"$accent-text")])
    return frame("Project and objective navigation",0,0,300,840,c,"$surface-1",reusable=True)


def progress():
    c=[]
    for i,label in enumerate(["Work","Commit","Checks","Review","Approval","Merged"]):
        x=i*100
        if i<5:c.append(rect("Step connector",x+24,9,77,2,"$accent" if i<4 else "$border"))
        c.append(node("ellipse",label+" step",x,0,width=18,height=18,fill="$green" if i<4 else "$accent" if i==4 else "$surface-1",
                      stroke="$border",strokeWidth=1))
        if i<4:c.append(text("✓",x+3,0,15,12,"$solid-ink"))
        c.append(text(label,x,25,90,11,"$accent-text" if i==4 else "$text-2"))
    return frame("Six-step task progress",0,0,590,54,c,"#00000000",reusable=True)


def shell(name,width,nav,mode="light"):
    c=[text("Nexo",20,16,75,16,weight="600")]
    x=110
    for title,w in [("Tasks",70),("Agents",82),("Workspace",110),("Context",90),("Models & usage",140),("Connections",115),("Settings",85)]:
        c.append(text(title,x,20,w,13,"$accent-text" if title=="Tasks" else "$text-2", "600" if title=="Tasks" else "400"))
        if title=="Tasks":c.append(rect("Active navigation underline",x,49,50,2,"$accent"))
        x+=w
    if width>=1300:c.extend([button("+ New task",width-190,12,110,True),button("Chat",width-68,12,54)])
    else:c.append(button("+ Task",width-89,12,74,True))
    c.extend([rect("Header divider",0,52,width,1),frame("Agent cards row",16,66,width-32,132,
               [agent("Claude Code",0,25),agent("Codex",292,42),agent("Antigravity",584,60)],"$surface-1"),
              rect("Agent row divider",0,214,width,1),ref(nav,0,215),rect("Navigation divider",300,215,1,840)])
    return frame(name,0,0,width,1055,c,"$bg",theme={"mode":mode},clip=True)


def task_panel(width,steps,active="Diff",compact=False):
    c=[text("Nexo Development  ›  O1 · Nothing gets lost or stuck  ›  sample01",16,12,width-80,12,"$text-2"),
       text("Restore project navigation",16,44,width-80,21,weight="600"),ref(steps,35,94),
       frame("Task alert",16,166,width-80,62,[text("Ready for your decision. Review the changes, then approve or send them back.",12,8,width-104,11,"$amber"),text("View output",12,33,160,11,"$amber")],"$amber-bg",cornerRadius=6),
       text("WORKER   Codex · default",16,245,width-80,12),text("REVIEWER   Antigravity · role default",16,270,width-80,12),
       text("5.8 min    Worker time       8.4 min    Total time       1    Round",16,305,width-80,12,"$text-2"),
       text("▸ More details",16,339,width-80,12,"$text-2")]
    header=frame("Task header",24,20,width-48,377,c,"$surface-2",cornerRadius=10,stroke="$border",strokeWidth=1)
    c=[header,frame("Owner decision",24,413,width-48,70,[text("Ready to merge",12,8,180,12,"$amber"),button("Approve & merge",12,32,148,True),button("Send back",172,32,110),button("Reject",294,32,80)],"$amber-bg",cornerRadius=6)]
    x=24
    for label in ["Spec","Trail","Diff","Review","Checks","Logs"]:
        c.append(text(label,x,511,78,13,"$accent-text" if label==active else "$text-2","600" if label==active else "400"))
        if label==active:c.append(rect("Selected detail tab",x,540,52,2,"$accent"))
        x+=80 if not compact else 72
    c.append(rect("Tabs divider",24,542,width-48,1))
    if active=="Diff":
        c.extend([text("src/nexo/ui/js/tasks.js   |   4 lines changed",24,561,width-48,12,"$text-2"),
                  frame("Diff output",24,596,width-48,170,[
                      mono("@@ project navigation refresh @@",12,12,width-72,"$violet"),
                      mono("  async function refresh() {",12,42,width-72),
                      mono("+   const projects = loadObjectiveData();",12,70,width-72,"$green"),
                      mono("    await loadTaskDelta();",12,98,width-72),
                      mono("+   await projects;",12,126,width-72,"$green")],"$surface-2",cornerRadius=6),
                  text("Sample diff · source layout reference",24,789,width-48,11,"$text-2")])
    else:
        for i,(title,detail) in enumerate([("Work completed","Codex · changes committed in the isolated worktree"),("Checks passed","Validation completed · regression coverage included"),("Review approved","Antigravity · ready for the owner's decision")]):
            y=564+i*78
            c.extend([rect("Event rail",33,y+10,2,67,"$border"),text("●",28,y,18,12,"$accent-text"),
                      text(title,62,y,width-90,13,weight="600"),text(detail,62,y+27,width-90,11,"$text-2")])
    return frame("Task detail — "+active,300,215,width,840,c,"$bg")


def objective_panel(width,selected=False):
    board_width=width-528 if selected else width
    c=[text("Nexo Development",24,20,board_width-48,12,"$text-2"),text("O1 · Nothing gets lost or stuck",24,48,board_width-48,22,weight="600"),
       text("Acceptance criteria",24,97,board_width-48,14,weight="600"),
       text("✓ Keep project navigation available\n✓ Show load failures with Retry\n○ Complete restart recovery",24,127,board_width-48,12,"$text-2"),
       text("Queue ON · Running 0/3",24,211,board_width-48,12,"$green"),
       button("Plan remaining criteria",24,245,180),button("+ Task",216,245,75),
       text("All      Running      Needs you      Queued",24,297,board_width-48,12,"$text-2")]
    columns=[("Backlog","Keep workers alive"),("Ready","Restart when idle"),("In progress","No tasks running"),("In review","Restore navigation"),("Done","Queue safeguards")]
    col_width=(board_width-64)/5 if not selected else (board_width-60)/2
    for i,(label,title) in enumerate(columns):
        x=24+i*(col_width+4) if not selected else 24+(i%2)*(col_width+12)
        y=341 if not selected else 341+(i//2)*147
        c.append(frame(label,x,y,col_width,132,[text(label,10,10,col_width-20,12,"$text-2","600"),
             frame(title,8,43,col_width-16,76,[text(title,8,8,col_width-32,11),text("Sample task",8,44,col_width-32,11,"$text-2")],"$surface-2",cornerRadius=10)],"$surface-1",cornerRadius=14,stroke="$border",strokeWidth=1))
    c.append(text("▸ Discarded · 0",24,492 if not selected else 792,board_width-48,12,"$text-2"))
    panel=frame("Objective workspace",300,215,width,840,c,"$bg")
    if selected:
        panel["children"].append(rect("Resizable task divider",board_width,0,8,840,"$border"))
        # The production objective workspace opens selected task detail alongside the board.
        side=frame("Selected task detail",board_width+8,0,520,840,[text("Selected task",16,20,480,12,"$text-2"),
             text("Restore navigation",16,52,480,21,weight="600"),text("Work  ›  Commit  ›  Checks  ›  Review",16,99,480,12,"$green"),
             text("Approval  ›  Merged",16,125,480,12,"$accent-text"),pill("Needs approval",16,168,145,"$amber","$amber-bg"),
             button("Approve & merge",16,220,150,True),text("Spec   Trail   Diff   Review   Checks   Logs",16,284,490,12,"$text-2"),
             rect("Active Diff indicator",117,312,29,2,"$accent"),text("src/nexo/ui/js/tasks.js",16,337,480,12,"$text-2"),
             text("+ loadObjectiveData();\n  await loadTaskDelta();",16,377,480,12,"$green")],"$bg")
        panel["children"].append(side)
    return panel


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,required=True)
    args=parser.parse_args()
    if args.out.exists():raise SystemExit("Refusing to overwrite an existing design. Edit it in Pencil.")
    vars_,aliases=variables()
    nav,steps=sidebar(),progress()
    screens=[]
    specs=[("Tasks · Diff · Light",1440,"light","Diff"),("Tasks · Diff · Dark",1440,"dark","Diff"),
           ("Tasks · Trail",1440,"light","Trail"),("Tasks · Narrow desktop",1100,"light","Diff")]
    for i,(name,width,mode,tab) in enumerate(specs):
        screen=shell(name,width,nav,mode)
        screen["x"],screen["y"]=(i%2)*1520,(i//2)*1140
        screen["children"].append(task_panel(width-300,steps,tab,width<1300))
        screens.append(screen)
    for i,selected in enumerate((False,True)):
        screen=shell("Objective · "+("Selected task" if selected else "Board"),1440,nav)
        screen["x"],screen["y"]=i*1520,2280
        screen["children"].append(objective_panel(1140,selected))
        screens.append(screen)
    library=frame("Components · Existing application language",0,0,1440,1055,[
        text("Nexo components",24,20,800,26,weight="600"),text("Existing Slate / Indigo system · first baseline draft",24,66,1000,14,"$text-2"),
        nav,frame("Component examples",330,122,1050,750,[steps,frame("Agent example",30,120,280,132,[agent("Codex",0,42)],"$bg"),
            button("Primary action",350,140,150,True),button("Secondary action",520,140,150),
            pill("Running",350,200),pill("Needs approval",470,200,150,"$amber","$amber-bg"),
            pill("Merged",640,200,100,"$green","$green-bg"),pill("Failed",760,200,100,"$red","$red-bg"),
            text("Tabs keep one order across all task states",30,300,950,16,weight="600"),
            frame("Task tabs",30,342,600,40,[text(label,i*80,0,80,13,"$accent-text" if label=="Diff" else "$text-2") for i,label in enumerate(["Spec","Trail","Diff","Review","Checks","Logs"])],"#00000000"),
            rect("Tab underline",190,371,35,2,"$accent"),
            text("Spacing: 4 / 8 / 12 / 16 / 24 px",30,420,950,14),text("Corners: 6 / 10 / 14 px",30,460,950,14),
            text("Segoe UI + Cascadia Code",30,500,950,14),
            text("Sample objective colors: O1 Indigo · O2 Violet · O3 Green · O4 Amber",30,550,950,14,"$text-2")],"$bg")],"$bg")
    nav["x"],nav["y"]=0,120
    steps["x"],steps["y"]=30,30
    document={"version":"2.27","themes":{"mode":["light","dark"]},"variables":vars_,"children":[
        {"type":"page","id":"current-layout","name":"Current layout · Source-based draft","children":screens},
        {"type":"page","id":"components","name":"Existing components","children":[library]}]}
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(json.dumps(document,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    token_path=args.out.parent/"tokens.json"
    if not token_path.exists():
        mapped = {"green":"--merged", "green-bg":"--merged-bg", "amber":"--approval", "amber-bg":"--approval-bg",
                  "red":"--failed", "red-bg":"--failed-bg", "violet":"--review", "violet-bg":"--review-bg"}
        token_path.write_text(json.dumps({"source":"src/nexo/ui/css/tokens.css","paletteSource":"src/nexo/ui/vendor/radix-colors.css",
             "note":"Opaque Radix step 3 approximates alpha tints; dark secondary text includes the application lift.",
             "pencilToCss":{key:mapped.get(key,"--"+key) for key in aliases},"radixAliases":aliases,
             "variables":vars_},indent=2)+"\n",encoding="utf-8")
    print(f"Created {args.out}: six workspace states and one component sheet.")


if __name__=="__main__":main()
