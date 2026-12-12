"""The dashboard's inline script must parse (catches broken escapes in edits)."""

import shutil
import subprocess
from pathlib import Path

import pytest

UI_DIR = Path(__file__).resolve().parents[1] / "src" / "nexo" / "ui"
PAGE = UI_DIR / "index.html"


def _js(name: str) -> str:
    return (UI_DIR / "js" / name).read_text(encoding="utf-8")


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_task_refresh_delta_visibility_and_deferred_detail():
    from nexo.proc import HIDDEN

    tasks_js = _js("tasks.js").split("/* ---------------- composer", 1)[0]
    loader = "function taskTextareaFocused" + _js("detail.js").split("function taskTextareaFocused", 1)[1]
    script = r'''
const assert = require('node:assert/strict');
let selected='a', selectedObjective=null, tab='diff', openLog='worker.log', view='tasks';
let detail={id:'a',status:'merge_failed',updated_at:'old'}, tasks=[{...detail}];
let requests=[], renders=0, listRenders=0, pending=null;
const document={hidden:false,activeElement:null};
const parent={scrollTop:43,scrollLeft:0,parentElement:null};
function node(tag,cls='',extra={}) {return {tagName:tag,className:cls,id:'',scrollTop:0,scrollLeft:0,...extra};}
let textarea=node('TEXTAREA','',{placeholder:'Feedback',value:'Keep my draft'});
let code=node('PRE','code',{scrollTop:81,scrollLeft:19});
let more=node('DETAILS','task-details',{open:true,querySelector(){return {textContent:'More'};}});
const box=node('SECTION','detail',{scrollTop:120,parentElement:parent,
  contains(n){return n===textarea;},
  querySelectorAll(s){return s==='textarea'?[textarea]:s==='details'?[more]:[textarea,more,code];}});
function detailTarget(){return box;}
function renderDetail(){renders++; box.scrollTop=0; parent.scrollTop=0;
  textarea={...textarea,value:''}; code={...code,scrollTop:0,scrollLeft:0}; more={...more,open:false};}
function renderLevels(){listRenders++;}
async function loadAgents(){} async function loadObjectiveData(){} function renderObjectivePage(){}
async function loadUsage(){}
function toast(msg){throw Error(msg);}
async function api(url){requests.push(url); if(url.startsWith('/api/tasks?'))return {
  tasks:[{id:'a',status:'merged',updated_at:'new'}],server_time:'2026-01-01T00:00:03.500Z'};
  return pending ? await pending : {id:'a',status:'merged',updated_at:'new'};}
''' + tasks_js + loader + r'''
(async()=>{
  const old={id:'a',updated_at:'same',status:'merge_failed',running:false};
  assert.equal(needsRefresh(old,{...old}),false);
  assert.equal(needsRefresh(old,{...old,status:'merged'}),true);
  assert.equal(needsRefresh(old,{...old,updated_at:'later'}),true);
  assert.equal(needsRefresh(old,{...old,running:true}),true);
  assert.equal(needsRefresh(null,old),true); assert.equal(needsRefresh(old,null),false);
  document.hidden=true; await refresh(); assert.equal(requests.length,0);
  document.hidden=false; document.activeElement=textarea;
  await refresh(); assert.equal(tasks[0].status,'merged'); assert.equal(detail.status,'merge_failed');
  assert.equal(renders,0); assert.equal(requests.length,1);
  document.activeElement=null; await refresh();
  assert.equal(detail.status,'merged'); assert.equal(renders,1);
  assert.equal(box.scrollTop,120); assert.equal(code.scrollTop,81); assert.equal(code.scrollLeft,19);
  assert.equal(parent.scrollTop,43); assert.equal(textarea.value,'Keep my draft'); assert.equal(more.open,true);
  assert.equal(tab,'diff'); assert.equal(openLog,'worker.log');
  assert.equal(decodeURIComponent(requests[1].split('since=')[1]),'2026-01-01T00:00:02.500Z');
  await refresh(); assert.equal(renders,1); // unchanged terminal task
  let resolve; pending=new Promise(r=>resolve=r);
  const flight=loadDetail({preserve:true}); document.activeElement=textarea;
  resolve({id:'a',status:'rejected',updated_at:'latest'}); await flight;
  assert.equal(detail.status,'merged'); assert.equal(renders,1); // typing began during fetch
  document.activeElement=null;
  pending=new Promise(r=>resolve=r); const switched=loadDetail({preserve:true}); selected='b';
  resolve({id:'a',status:'rejected',updated_at:'latest'}); await switched;
  assert.equal(detail.status,'merged'); assert.equal(renders,1);
})().catch(e=>{console.error(e);process.exitCode=1;});
'''
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", **HIDDEN)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def _referenced_assets() -> tuple[list[str], list[str]]:
    import re
    html = PAGE.read_text(encoding="utf-8")
    styles = re.findall(r'<link\s+rel="stylesheet"\s+href="([^"]+)"', html)
    scripts = re.findall(r'<script\s+src="([^"]+)"', html)
    return styles, scripts


def _all_page_js() -> str:
    """Concatenate all app scripts under ui/js/ in the exact order index.html loads them."""
    _, scripts = _referenced_assets()
    parts = []
    for src in scripts:
        if src.startswith("/js/"):
            parts.append((UI_DIR / src.lstrip("/")).read_text(encoding="utf-8"))
    return "\n".join(parts)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_theme_storage_system_changes_and_objective_colors():
    from nexo.proc import HIDDEN

    theme = PAGE.with_name("theme.js").read_text(encoding="utf-8")
    interface = PAGE.with_name("interface.js").read_text(encoding="utf-8")
    palette = "function objectivePalette" + interface.split("function objectivePalette", 1)[1].split("const objectiveDrafts", 1)[0]
    script = r'''
const assert = require('node:assert/strict'), vm = require('node:vm');
function boot(stored, blocked = false) {
  const listeners = {}, events = [], writes = [];
  const system = {matches:true, addEventListener(_, fn){this.change=fn;}};
  const root = {dataset:{}};
  const window = {matchMedia:()=>system, addEventListener(k,fn){listeners[k]=fn;}, dispatchEvent(e){events.push(e.type);}};
  const localStorage = {getItem(){if(blocked)throw Error('blocked');return stored;},
    setItem(k,v){if(blocked)throw Error('blocked');writes.push([k,v]);}};
  vm.runInNewContext(THEME, {window,document:{documentElement:root},localStorage,Event:class{constructor(type){this.type=type;}}});
  return {window,root,system,events,writes,listeners};
}
for (const stored of [null,'garbage','system']) {
  const t=boot(stored); assert.equal(t.root.dataset.theme,'system'); assert.equal(t.window.nexoTheme.isDark(),true);
  t.system.matches=false; t.system.change(); assert.equal(t.window.nexoTheme.isDark(),false);
  assert.equal(t.events.length,2);
}
for (const choice of ['light','dark']) {
  const t=boot(choice); assert.equal(t.root.dataset.theme,choice);
  t.system.change(); assert.equal(t.events.length,1);
  t.window.nexoTheme.set('system'); assert.equal(t.root.dataset.theme,'system');
  assert.deepEqual(t.writes,[['nexo.theme','system']]);
  t.listeners.storage({key:'nexo.theme',newValue:'light'}); assert.equal(t.root.dataset.theme,'light');
  t.listeners.storage({key:null,newValue:null}); assert.equal(t.root.dataset.theme,'system');
}
const blocked=boot(null,true); blocked.window.nexoTheme.set('dark'); assert.equal(blocked.root.dataset.theme,'dark');
assert.equal(objectivePalette({id:'a',title:'O1 Reliability'}),'indigo');
assert.equal(objectivePalette({id:'b',title:'O2 Tokens'}),'violet');
assert.equal(objectivePalette({id:'c',title:'O3 Live'}),'green');
assert.equal(objectivePalette({id:'d',title:'O4 Planning'}),'amber');
assert.equal(objectivePalette({id:'e',title:'O5 Later'}),'indigo');
assert.equal(objectivePalette({id:'stable',title:'Untitled'}),objectivePalette({id:'stable',title:'Renamed'}));
'''
    import json
    script = "const THEME = " + json.dumps(theme) + ";\n" + palette + script
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", **HIDDEN)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_project_lifecycle_controls_and_visible_queue_state():
    from nexo.proc import HIDDEN
    interface = PAGE.with_name("interface.js").read_text(encoding="utf-8")
    settings = "function editProject(" + interface.split("function editProject(", 1)[1].split("async function editObjective", 1)[0]
    board = "function projectQueue(" + interface.split("function projectQueue(", 1)[1].split("function openWorkItem", 1)[0]
    script = r'''
const assert=require('node:assert/strict');
function el(tag,cls,text) { return {tag,cls,textContent:text || '',children:[],style:{},
 classList:{add(){},remove(){}},setAttribute(k,v){this[k]=v;},
 append(...x){this.children.push(...x);},replaceChildren(...x){this.children=x;}}; }
function walk(n){return typeof n==='object' ? [n,...n.children.flatMap(walk)] : [];}
function texts(n){return walk(n).map(n=>n.textContent).join(' ');}
const root=el('div'), detailBox=el('div'); const $=id=>id==='workBoard'?root:detailBox;
let selectedObjective, selected, selectedWork, detail, listMode='current';
const p={id:'p',name:'Old project',repos:['/old'],check_cmd:'',archived:false,queue_enabled:false,queue_ready_count:2};
const projectData=[p], objectiveData=[{id:'o',project_id:'p',title:'Hidden objective',progress:{done:0,total:1,ratio:0}}];
const tasks=[{id:'t',repo:'/old',status:'ready'}], workItems=[], historyWork=[];
const collapsedProjects=new Set(['p']); let workSummary=null, requests=[], failDelete=false;
const sameRepo=(a,b)=>a===b, taskClosed=t=>t.status==='merged', needsAttention=()=>false;
const pendingTask=t=>t.status==='ready', priorityOrder=()=>0, sortedObjectives=p=>objectiveData.filter(o=>o.project_id===p.id);
const prefSet=()=>{}, colorObjective=()=>{}, openRecoverySettings=()=>{}, loadHistory=async()=>{}, repoName=x=>x, toast=()=>{};
const openObjective=()=>{}, backlogRow=t=>el('div',null,t.id), taskRow=backlogRow;
const workRow=backlogRow, historyRow=backlogRow;
async function loadObjectiveData(){}
async function post(url,body){requests.push({url,body});
 if(url.endsWith('/delete') && failDelete) throw new Error('Cannot delete project: 2 open tasks items. Archive project instead.');
 if(url.endsWith('/queue')) Object.assign(p,body);
 if(url.endsWith('/restore')) p.archived=false;
 return p;
}
''' + settings + board + r'''
(async()=>{
 renderLevels(); // State remains visible even with the project collapsed.
 assert.match(texts(root),/Queue OFF/); assert.match(texts(root),/Queue is off: 2 ready tasks waiting/);
 const off=walk(root).find(n=>n.textContent==='Queue OFF'); assert.match(off.cls,/s-idle/);
 await walk(root).find(n=>n.textContent==='Turn on').onclick();
 assert.equal(requests[0].body.queue_enabled,true); assert.match(texts(root),/Queue ON/);
 assert.match(walk(root).find(n=>n.textContent==='Queue ON').cls,/s-ok/);
 assert.doesNotMatch(texts(root),/ready tasks waiting/);
 p.queue_running=2; p.max_parallel=2;
 p.queue_next={title:'Next task',may_conflict:[{title:'Running task',files:['src/nexo/server.py']}]};
 renderLevels();
 assert.match(texts(root),/Running 2\/2 · next: Next task \(waiting: shares server.py with Running task\)/);
 p.queue_running=1; renderLevels();
 assert.match(texts(root),/Running 1\/2 · next: Next task \(waiting: shares server.py with Running task\)/);
 const parallel=walk(root).find(n=>n['aria-label']==='Maximum parallel tasks');
 parallel.value='4'; await parallel.onchange();
 assert.equal(requests.at(-1).body.max_parallel,4);
 p.queue_next.queue_waiting='waiting: Codex quota'; renderLevels();
 assert.match(texts(root),/waiting: Codex quota/);
 p.archived=true; collapsedProjects.clear(); renderLevels();
 assert.doesNotMatch(texts(root),/Old project|Hidden objective/);
 listMode='history'; renderLevels();
 assert.match(texts(root),/Archived projects/); assert.match(texts(root),/Hidden objective/);
 await walk(root).find(n=>n.textContent==='Restore project').onclick();
 assert.equal(p.archived,false); assert.ok(requests.some(r=>r.url.endsWith('/restore')));
 editProject(p); requests=[];
 const remove=walk(detailBox).find(n=>n.textContent==='Delete project');
 remove.onclick(); assert.equal(requests.length,0); assert.equal(remove.textContent,'Delete Old project?');
 failDelete=true; await remove.onclick();
 assert.equal(requests[0].body.confirm_name,'Old project'); assert.match(texts(detailBox),/Archive project instead/);
 assert.equal(walk(detailBox).find(n=>n.textContent==='Archive project').disabled,false);
 failDelete=false; await remove.onclick(); assert.match(texts(detailBox),/Task history and repository files were kept/);
})().catch(e=>{console.error(e);process.exitCode=1;});
'''
    result = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", **HIDDEN)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_objective_planning_polling_cancel_and_inline_errors():
    from nexo.proc import HIDDEN
    interface = PAGE.with_name("interface.js").read_text(encoding="utf-8")
    code = "const objectiveDrafts" + interface.split("const objectiveDrafts", 1)[1].split("function objectiveProgress", 1)[0]
    script = r'''
const assert = require('node:assert/strict');
let timers = [], cleared = [], posts = [], gets = [], renders = 0;
function setTimeout(fn, ms) { timers.push({fn,ms}); return timers.length; }
function clearTimeout(id) { cleared.push(id); }
function renderObjectivePage() { renders++; }
let nextPost = {job:'j'}, nextGet = {state:'running',elapsed:42,count:5,planner:'fake model',messages:[]};
async function post(url, body) { posts.push({url,body}); return nextPost; }
async function api(url) { gets.push(url); if(nextGet instanceof Error) throw nextGet; return nextGet; }
''' + code + r'''
(async () => {
  const objective = {id:'o'};
  await startObjectivePlan(objective, [0,1,2,3,4]);
  const job = objectivePlans.get('o');
  assert.equal(posts.length,1); assert.deepEqual(posts[0].body.criteria,[0,1,2,3,4]);
  assert.equal(job.elapsed,42); assert.equal(job.planner,'fake model');
  assert.equal(timers[0].ms,2000);
  await startObjectivePlan(objective,[0]); assert.equal(posts.length,1);
  nextGet = {state:'done',drafts:[{criterion_index:0,title:'Editable draft'}],messages:[]};
  await timers[0].fn();
  assert.equal(objectiveDrafts.get('o')[0].title,'Editable draft');
  assert.equal(posts.length,1); // No tasks created before acceptance.

  nextPost = {job:'cancel'}; nextGet = {state:'running',elapsed:1};
  await startObjectivePlan({id:'c'},[1]);
  const cancelled = objectivePlans.get('c');
  let resolve;
  nextGet = new Promise(r => resolve = r);
  const pending = pollObjectivePlan('c',cancelled);
  cancelObjectivePlan('c');
  resolve({state:'done',drafts:[{criterion_index:1}],messages:[]});
  await pending;
  assert.equal(cancelled.state,'discarded'); assert.ok(discardedPlanJobs.has('cancel'));
  assert.equal(objectiveDrafts.has('c'),false); assert.ok(cleared.length);
  const reads = gets.length;
  await pollObjectivePlan('c',cancelled); assert.equal(gets.length,reads);

  nextPost = {job:'error'}; nextGet = {state:'error',error:'Advisor unavailable',messages:[]};
  await startObjectivePlan({id:'e'},[0]);
  assert.equal(objectivePlans.get('e').error,'Advisor unavailable');
  nextPost = {job:'network'}; nextGet = new Error('Connection lost');
  await startObjectivePlan({id:'n'},[0]);
  assert.match(objectivePlans.get('n').error,/Could not check planning progress: Connection lost/);
})().catch(e => {console.error(e);process.exitCode=1;});
'''
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", **HIDDEN)
    assert proc.returncode == 0, proc.stderr
    assert 'timeout:180000' not in interface
    assert 'Planning ${planning.count} criteria with ${planning.planner}' in interface
    assert 'plan([index])).disabled = planningBusy' in interface


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_objective_order_and_task_spec_below_tabs():
    from nexo.proc import HIDDEN
    detail_js = _js("detail.js")
    interface = PAGE.with_name("interface.js").read_text(encoding="utf-8")
    sorting = "function sortedObjectives(" + interface.split("function sortedObjectives(", 1)[1].split("function projectQueue", 1)[0]
    rendering = "function renderDetail()" + detail_js.split("function renderDetail()", 1)[1].split("function mergeRecoveryBox", 1)[0]
    assert "for (const objective of sortedObjectives(project))" in interface
    script = r'''
const assert=require('node:assert/strict');
const objectiveData=[{project_id:'p',title:'O4 Planning'},{project_id:'p',title:'O2 Tokens'},
 {project_id:'q',title:'O1 Other'},{project_id:'p',title:'O10 Later'},{project_id:'p',title:'O1 Reliability'}];
function el(tag,cls,text){return {tag,cls,text,children:[],append(...x){this.children.push(...x);},replaceChildren(){this.children=[];}};}
const root=el('section'), detailTarget=()=>root;
const detail={id:'t',task:'Full task prompt\nCONTEXT MANIFEST',status:'working',logs:[],options:{}};
let tab='trail',openLog=null;
const taskDetailHeader=()=>el('header'),trailView=()=>el('div','trail'),textView=t=>el('pre','log',t);
const tasks=[{id:'t',group_id:'g',agent:'fake',status:'working'}];
const logo=()=>el('img'),modelLabel=()=> 'Fake',label=s=>s;
const attentionNote=()=>el('div','attention'),readinessCard=()=>el('div','readiness');
const taskRecoveryBox=()=>el('div','task-recovery'),mergeRecoveryBox=()=>el('div','merge-recovery');
const decisionBox=()=>el('div','decision');
''' + sorting + rendering + r'''
assert.deepEqual(sortedObjectives({id:'p'}).map(o=>o.title),['O1 Reliability','O2 Tokens','O4 Planning','O10 Later']);
assert.equal(objectiveData[0].title,'O4 Planning');
renderDetail();
assert.equal(root.children[0].tag,'header'); assert.equal(root.children[1].cls,'actions');
assert.equal(root.children[2].cls,'tabs'); assert.equal(root.children[3].cls,'trail');
assert.ok(!root.children.some(n=>n.text===detail.task));
root.children[2].children.find(n=>n.text==='Spec').onclick();
const tabsIndex=root.children.findIndex(n=>n.cls==='tabs');
const promptIndex=root.children.findIndex(n=>n.cls==='tasktext task-spec');
assert.equal(promptIndex,tabsIndex+1); assert.equal(root.children[promptIndex].text,detail.task);
for (const [status,expected] of [
 ['working',['actions','group','note']],
 ['failed',['actions','group','attention','readiness','note','task-recovery','merge-recovery']],
 ['merge_failed',['actions','group','readiness','note','merge-recovery']],
 ['awaiting_approval',['actions','group','note','readiness','note','merge-recovery','decision']]
]) {
 Object.assign(detail,{status,group_id:'g',note:'Status note',attention:true,merge_conflicts:['src/conflict.py'],
   readiness:{checks:[{key:'commits',state:'ok'}]}});
 for (const activeTab of ['trail','spec']) {
  tab=activeTab; renderDetail();
  const index=root.children.findIndex(n=>n.cls==='tabs');
  assert.equal(root.children[0].tag,'header');
  assert.deepEqual(root.children.slice(1,index).map(n=>n.cls),expected);
  assert.equal(root.children[index+1].cls,activeTab==='spec'?'tasktext task-spec':'trail');
  assert.equal(root.children.length,index+2);
  assert.ok(!root.children.slice(0,index+1).some(n=>n.text===detail.task));
 }
}
for (const status of ['awaiting_approval','merge_failed','failed','error']) {
 for (const [behind,conflicts,saved,commits,running,expected] of [
  [0,[],[],true,false,false], [3,[],[],true,false,true],
  [0,['a.py'],[],true,false,true], [0,[],['a.py'],true,false,true],
  [3,[],[],false,false,false], [3,[],[],true,true,false]
 ]) {
  Object.assign(detail,{status,running,merge_conflicts:saved,readiness:{behind,conflicts,
    checks:[{key:'commits',state:commits?'ok':'fail'}]}});
  renderDetail();
  assert.equal(root.children.some(n=>n.cls==='merge-recovery'),expected,JSON.stringify({status,behind,conflicts,saved,commits,running}));
 }
}
'''
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", **HIDDEN)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_step_state_and_objective_progress():
    from nexo.proc import HIDDEN
    detail_js = _js("detail.js")
    interface = PAGE.with_name("interface.js").read_text(encoding="utf-8")
    helpers = "function stepState(task)" + detail_js.split("function stepState(task)", 1)[1].split("function taskDetailHeader", 1)[0]
    helpers += "function objectiveProgress(objective, items)" + interface.split("function objectiveProgress(objective, items)", 1)[1].split("function detailTarget", 1)[0]
    script = "const assert=require('node:assert/strict');\n" + helpers + r'''
assert.equal(stepState({status:'backlog'}).current, 'Work');
assert.equal(stepState({status:'checking'}).current, 'Checks');
const checking=stepState({status:'checking',rounds:1,options:{max_rounds:2}});
assert.deepEqual(checking.steps.map(s=>s.state),['done','done','current','pending','pending','pending']);
assert.equal(checking.steps[2].detail,'round 1/2');
assert.equal(checking.steps[2].tab,null);
const running=stepState({status:'working (round 1)',running:true,current_round_seconds:84.9,rounds:1,options:{max_rounds:2}});
assert.equal(running.current,'Work'); assert.equal(running.steps[0].state,'current');
assert.equal(running.steps[0].detail,'1:24 · round 1/2');
const failedChecks=stepState({status:'awaiting_approval',check_status:'failed',logs:[
 {name:'check-1.log',text:'2 failed, 287 passed'}, {name:'check-2.log',text:'1 failed, 288 passed'}]});
assert.equal(failedChecks.steps[2].state,'failed');
assert.equal(failedChecks.steps[2].detail,'1 of 289 failed');
assert.equal(failedChecks.steps[2].tab,'checks');
assert.equal(stepState({status:'reviewing',verdict:'CHANGES'}).steps[3].tab,'review');
const fixing=stepState({status:'working',check_status:'failed',rounds:2,options:{max_rounds:4}});
assert.equal(fixing.current,'Work'); assert.equal(fixing.failed,'Checks');
assert.equal(fixing.round,2); assert.equal(fixing.maxRounds,4);
assert.equal(stepState({status:'reviewing',check_status:'passed',verdict:'CHANGES'}).failed,'Review');
assert.equal(stepState({status:'error',pending_node:'reviewer'}).failed,'Review');
assert.equal(stepState({status:'merge_failed'}).failed,'Merged');
assert.equal(stepState({status:'awaiting_approval'}).current,'Approval');
assert.ok(stepState({status:'merged',check_status:'failed'}).steps.every(s=>s.state==='done'));
const objective={id:'o',criteria:[{met:true},{met:false}]};
const items=[{id:'1',objective_id:'o',status:'merged'},{id:'2',objective_id:'o',status:'working'},
 {id:'3',objective_id:'other',status:'merged'}];
assert.deepEqual(objectiveProgress(objective,items),{done:1,total:2,criteria_met:1,criteria_total:2,ratio:.5});
assert.equal(objectiveProgress({id:'empty'},[]).ratio,0);
assert.equal(objectiveProgress({id:'o',criteria:[{met:true}]},[]).ratio,1);
assert.equal(items[1].status,'working'); assert.equal(objective.criteria[1].met,false);
'''
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", **HIDDEN)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_objective_board_keeps_task_detail_inline_and_drafts_unstarted():
    from nexo.proc import HIDDEN
    detail_js = _js("detail.js")
    interface = PAGE.with_name("interface.js").read_text(encoding="utf-8")
    workspace = "let selectedObjective" + interface.split("let selectedObjective", 1)[1].split("const repoName", 1)[0]
    workspace += "function appendQueuePlan(" + interface.split("function appendQueuePlan(", 1)[1].split("\n}\n", 1)[0] + "\n}\n"
    header = "function stepState(task)" + detail_js.split("function stepState(task)", 1)[1].split("function renderDetail()", 1)[0]
    work_panel = "function renderWorkPanel(item)" + interface.split("function renderWorkPanel(item)", 1)[1].split("// ---------------------------------------------------------------- worker review", 1)[0]
    work_summary = "function briefSummary(item)" + interface.split("function briefSummary(item)", 1)[1].split("async function requestSummary", 1)[0]
    script = r'''
const assert=require('node:assert/strict');
function el(tag, cls, text) { return {tag,cls,text:text || '',children:[],style:{setProperty(k,v){this[k]=v;}},dataset:{},value:'',scrollTop:0,
 classList:{add(){},remove(){}},setAttribute(k,v){this[k]=v;},append(...x){this.children.push(...x);},
 replaceChildren(...x){this.children=x;}}; }
const root=el('div'); root.id='detail';
function walk(n) {return typeof n==='object' ? [n,...n.children.flatMap(walk)] : [];}
const $=id=>walk(root).find(n=>n.id===id);
const document={activeElement:null};
function Option(text,value){this.text=text;this.value=value;this.children=[];}
const NAMES={fake:'Fake'}, firstLine=s=>s.split('\n')[0], label=s=>s, statusClass=()=>'', WORK_STATE_CLASS=()=>'';
const logo=()=>el('img'), pendingTask=t=>['ready','backlog'].includes(t.status), repoName=()=> 'Demo', sameRepo=(a,b)=>a===b;
const dur=n=>n+'s', modelLabel=m=>m || 'default'; let selected=null,selectedWork=null,detail=null,tab=null,openLog=null,loads=0,posts=[];
const projectData=[{id:'p',name:'Project',repos:['/repo'],queue_enabled:false}];
const usageData={agents:{fake:{windows:[{used:42},{used:null}]}}};
const objectiveData=[{id:'o',project_id:'p',title:'Objective',why:'Purpose',criteria:[{text:'Works',met:false}],
 tasks:[{id:'a',title:'First',task:'Spec',status:'backlog',criterion_index:0},{id:'b',title:'Second',task:'Other',status:'ready'}],work:[]}];
const tasks=[],workItems=[],historyWork=[];
const workReadiness={},workExpanded={},workSummaries={},workCoord={claims:[],messages:[]};
const ago=()=> 'just now', workerControls=()=>el('div'), readinessCard=()=>el('div');
async function loadDetail(){loads++;} function toast(){} async function refresh(){}
let rendered=0;
function renderDetail(){rendered++;}
async function post(url,body){posts.push({url,body});return {};}
async function api(){return {drafts:[{criterion_index:0,title:'Draft',task:'CONTEXT MANIFEST\n- exact.js',estimate:'S',acceptance:'Works'}]};}
''' + workspace + interface[interface.index('function projectQueue('):interface.index('function renderLevels()')] + header + work_panel + work_summary + r'''
(async()=>{
 selectedObjective='o'; renderObjectivePage();
 assert.ok($('objectiveMain')); assert.ok($('objectiveDetail'));
 const pane=$('objectiveDetail');
 const cards=walk(root).filter(n=>n.cls==='objective-card'); assert.equal(cards.length,2);
 cards[0].onclick(); assert.equal(selected,'a'); assert.equal(loads,1);
 assert.equal(selectedObjective,'o'); assert.equal($('objectiveDetail'),pane);
 const ready=cards[0].children.find(n=>n.text==='Mark Ready');
 await ready.onclick({stopPropagation(){}}); assert.equal(posts[0].url,'/api/tasks/a/ready');
 objectiveDrafts.set('o',[{criterion_index:0,title:'Draft',task:'CONTEXT MANIFEST\n- exact.js',estimate:'S',acceptance:'Works'}]);
 renderObjectivePage(); assert.equal(posts.length,1);
 const form=walk(root).find(n=>n.cls==='objective-draft');
 await form.onsubmit({preventDefault(){}});
 assert.equal(posts.at(-1).url,'/api/tasks'); assert.equal(posts.at(-1).body.backlog,true);
 assert.equal(posts.at(-1).body.criterion_index,0); assert.deepEqual(posts.at(-1).body.acceptance,['Works']);
 const head=taskDetailHeader({id:'a',title:'First',repo:'/repo',base:'main',branch:'feature',agent:'fake',
  status:'working',check_status:'failed',rounds:2,running:true,current_round_seconds:84,options:{max_rounds:3},
  live_changes:{files:['feature.js'],added:3,removed:1},objective:{id:'o',title:'Objective'},
  logs:[{name:'check-1.log',text:'FAILED test_feature - 1 failed, 288 passed'}],created_at:new Date().toISOString()});
 const text=walk(head).map(n=>n.text).join(' ');
 assert.match(text,/round 2\/3/); assert.match(text,/Fake is fixing it in round 2/);
 assert.match(text,/FAILED test_feature/); assert.match(text,/Details/);
 assert.match(text,/WORKER/); assert.match(text,/REVIEWER/); assert.ok(!text.includes('→'));
 assert.match(text,/42%/); assert.match(text,/1 · \+3\/−1/); assert.match(text,/84s/);
 assert.ok(walk(head).some(n=>n.tag==='a' && n.text==='Objective'));
 assert.ok(walk(head).some(n=>n.cls==='task-copy' && n['aria-label']==='Copy task ID'));
 const stepper=walk(head).find(n=>n.cls==='task-steps');
 assert.equal(stepper.children.length,6);
 assert.ok(!walk(stepper).some(n=>n.tag==='button'));
 const current=stepper.children[0];
 assert.equal(current['aria-current'],'step');
 assert.ok(walk(current).some(n=>n.cls==='step-status' && n.text==='1:24 · round 2/3'));
 const failedStep=stepper.children[2];
 assert.equal(failedStep.cls,'step failed');
 assert.ok(walk(failedStep).some(n=>n.cls==='step-circle' && n.text==='×'));
 const outputLink=walk(failedStep).find(n=>n.tag==='a');
 assert.equal(outputLink.href,'#checks');
 let prevented=false;
 outputLink.onclick({preventDefault(){prevented=true;}});
 assert.equal(tab,'checks'); assert.equal(rendered,1); assert.ok(prevented);
 // Worker snapshots use prefixed ids; preserve the task id and linked criterion.
 workItems.push({id:'task:a',files:['feature.js'],activity:{state:'working',numstat:[{file:'feature.js',added:3,removed:1}]}});
 const live=objectiveItems(objectiveData[0])[0];
 assert.equal(live.id,'a'); assert.equal(live.criterion_index,0);
 assert.deepEqual(live.files,['feature.js']); assert.equal(live.activity.numstat[0].added,3);
 renderObjectivePage();
 assert.match(walk(root).map(n=>n.text).join(' '),/1 files/);
 // Historical work has no activity snapshot. Open both closed card columns,
 // including the real summary renderer so its activity reads are covered too.
 for (const status of ['merged','abandoned','superseded','reassigned','archived']) {
   const expectedColumn = status === 'merged' ? 'Done' : 'Discarded';
   assert.equal(objectiveColumn({status}), expectedColumn);
   const closed={id:'closed-'+status,intent:'Historical work',status,agent:'fake',
     files:[],conflicts:[],exists:false,repo:'/repo',base:'main',branch:'old'};
   historyWork.push(closed); objectiveData[0].work.push({id:closed.id,status});
   renderObjectivePage();
   const col=walk(root).find(n=>n.dataset?.column===expectedColumn);
   const card=walk(col).find(n=>n.cls==='objective-card' && n.dataset.id===closed.id);
   assert.ok(card); card.onclick();
   const panelText=walk($('objectiveDetail')).map(n=>n.text).join(' ');
   assert.match(panelText,/Historical work/); assert.match(panelText,/0 commits/);
   assert.match(panelText,new RegExp(status));
   assert.equal(closed.activity,undefined);
 }
})().catch(e=>{console.error(e);process.exitCode=1;});
'''
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", **HIDDEN)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_update_banner_retry_discard_and_worker_actions():
    import re
    from nexo.proc import HIDDEN
    html = PAGE.read_text(encoding="utf-8")
    all_js = _all_page_js()
    detail_js = _js("detail.js")
    interface = PAGE.with_name("interface.js").read_text(encoding="utf-8")
    chat_js = PAGE.with_name("chat.js").read_text(encoding="utf-8")
    assert not re.search(r"\b(?:alert|confirm|prompt)\(", html + all_js + interface + chat_js)
    banner = "async function checkForUpdate()" + interface.split("async function checkForUpdate()", 1)[1].split("// Only in a real page:", 1)[0]
    recovery = "function taskRecoveryBox(d)" + detail_js.split("function taskRecoveryBox(d)", 1)[1].split("function decisionBox(d)", 1)[0]
    workers = "function workerControls(item)" + interface.split("function workerControls(item)", 1)[1]
    script = r'''
const assert = require('node:assert/strict');
function el(tag, cls, text) {
  return {tag,textContent:text || '',children:[],value:'',append(...x){this.children.push(...x);},
    replaceChildren(...x){this.children=x;},remove(){document.body.children=document.body.children.filter(n=>n!==this);}};
}
const document={body:{children:[],insertBefore(n){this.children.unshift(n);}},
  getElementById(id){return this.body.children.find(n=>n.id===id);}};
const posts=[],drafts={},NAMES={}; let selectedWork=null;
let health={stale:true,version:'0.12.0',installed:'0.12.0'};
async function api(){return health;}
async function post(url,body){posts.push({url,body});}
async function refresh(){} async function loadWorkBoard(){} function renderDetail(){} function toast(){}
''' + banner + recovery + workers + r'''
(async()=>{
  await checkForUpdate();
  const bar=document.getElementById('updateBanner');
  assert.match(bar.children[0].textContent,/code changed/);
  assert.equal(bar.children[1].textContent,'Restart Nexo');
  await bar.children[1].onclick(); assert.equal(posts.at(-1).url,'/api/restart');
  assert.deepEqual(posts.at(-1).body,{when:'idle'});
  health.draining=true; health.running=2; health.terminals=1; await checkForUpdate();
  assert.match(bar.children[0].textContent,/Restarting when idle · 2 running · 1 terminal/);
  assert.equal(bar.children[1].textContent,'Cancel');
  await bar.children[1].onclick(); assert.deepEqual(posts.at(-1).body,{when:'cancel'});
  health.draining=false;
  health.stale=false; await checkForUpdate(); assert.equal(document.body.children.length,0);
  const failed=taskRecoveryBox({id:'deadbeef',status:'failed'});
  const row=failed.children[1]; assert.equal(row.children[0].textContent,'Retry');
  assert.equal(row.children[1].textContent,'Retry with another agent/model');
  failed.children[0].value='Try again'; await row.children[0].onclick();
  assert.deepEqual(posts.at(-1),{url:'/api/tasks/deadbeef/retry',body:{feedback:'Try again'}});
  row.children[2].onclick(); await failed.children.at(-1).onclick();
  assert.equal(posts.at(-1).url,'/api/tasks/deadbeef/discard');
  assert.equal(taskRecoveryBox({id:'cafe',status:'no_changes'}).children[1].children[0].textContent,'Retry with instructions');
  const controls=workerControls({id:'cafebabe',kind:'work',status:'active'});
  for(const title of ['Nudge','Reassign','Pause','Archive','Abandon'])
    assert.ok(controls.children.some(c=>c.textContent===title));
  await controls.children.find(c=>c.textContent==='Nudge').onclick();
  assert.equal(posts.at(-1).url,'/api/work/cafebabe/nudge');
  await controls.children.find(c=>c.textContent==='Archive').onclick();
  assert.equal(posts.at(-1).url,'/api/work/cafebabe/archive');
})().catch(e=>{console.error(e);process.exitCode=1;});
'''
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", **HIDDEN)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_task_readiness_and_recovery_controls():
    from nexo.proc import HIDDEN

    detail_js = _js("detail.js")
    interface = PAGE.with_name("interface.js").read_text(encoding="utf-8")
    readiness = interface.split("function readinessCard(item)", 1)[1].split('// ---------------------------------------------------------------- "Nexo was updated"', 1)[0]
    recovery = detail_js.split("function mergeRecoveryBox(d)", 1)[1].split("function decisionBox(d)", 1)[0]
    script = r'''
const assert = require('node:assert/strict');
function el(tag, cls, text) {
  return {tag, textContent:text || '', children:[], append(...items){this.children.push(...items);}};
}
const workReadiness={}, READY_ICON={ok:'ok',fail:'fail'};
let loads=0, posts=[];
async function loadDetail(){loads++;}
async function refresh(){}
async function api(){throw Error('Task must not fetch agent work readiness');}
async function post(url){posts.push(url);}
''' + "function readinessCard(item)" + readiness + "function mergeRecoveryBox(d)" + recovery + r'''
(async()=>{
  const task={id:'deadbeef', task:'Fix conflicts', readiness:{ready:false,summary:'1 blocker',
    checks:[{state:'fail',label:'Conflicts',detail:'hello.txt',action:'rebase'}]}};
  const card=readinessCard(task);
  assert.equal(card.children[0].children[1].textContent,'1 blocker');
  assert.equal(card.children[1].children.length,3); // task fixes use recovery controls
  await card.children[0].children[2].onclick();
  assert.equal(loads,1);
  const controls=mergeRecoveryBox(task);
  assert.equal(controls.children[1].textContent,'Update from main');
  assert.equal(controls.children[2].textContent,'Resolve conflicts');
  await controls.children[1].onclick();
  await controls.children[2].onclick();
  assert.deepEqual(posts,['/api/tasks/deadbeef/rebase','/api/tasks/deadbeef/resolve']);
})().catch(e=>{console.error(e);process.exitCode=1;});
'''
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", **HIDDEN)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_workspace_opens_first_change_and_handles_deleted_empty_and_plain_targets():
    from nexo.proc import HIDDEN

    prelude = r'''
const assert = require('node:assert/strict');
const nodes = {};
function el(tag, cls, text) {
  return {tag, textContent:text || '', value:'', hidden:false, style:{}, children:[],
    classList:{add(){},toggle(){}}, setAttribute(){},
    append(...items){this.children.push(...items);}, replaceChildren(...items){this.children=items;}};
}
const $ = id => {
  if (id === 'objectiveMain' || id === 'objectiveDetail') return walk(nodes.detail).find(n => n?.id === id) || null;
  return nodes[id] || (nodes[id] = el('div'));
};
function diffView(text) { return el('pre', null, text); }
let files=[{file:'a.txt',status:'M',added:1,removed:1},{file:'gone.txt',status:'D',added:0,removed:1}];
let review=true, requests=[];
async function api(url) {
  requests.push(url);
  if (url.includes('/tree?')) return {root:'/worktree',entries:[{name:'a.txt',path:'a.txt',directory:false}]};
  if (url.includes('/file?')) return {path:'a.txt',content:'editable\n',version:'1'};
  if (url.includes('path=')) return {diff:'@@ -1 +1 @@\n-old\n+new'};
  return {review,files};
}
'''
    assertions = r'''
(async()=>{
  wsTarget={work_id:'work1'};
  await wsLoadTree();
  assert.equal($('wsExplorer').children[0].textContent,'Changes (2)');
  assert.equal(wsSelectedPath,'a.txt');
  assert.equal($('wsDiff').hidden,false);
  assert.match($('wsDiff').children[0].textContent,/\+new/);
  assert.equal($('wsFileToggle').hidden,false);
  await wsOpenFile('a.txt');
  assert.equal($('wsEditBody').hidden,false);
  assert.equal($('wsCode').value,'editable\n');
  await wsOpenDiff('gone.txt');
  assert.equal($('wsFileToggle').hidden,true);
  assert.equal($('wsDiff').hidden,false);
  files=[]; wsSelectedPath=null;
  await wsLoadTree();
  assert.equal($('wsExplorer').children[0].textContent,'Changes (0)');
  assert.equal($('wsDiff').children[0].textContent,'No changes in this PR yet');
  review=false; wsTarget={repo:'/repo'}; requests=[];
  await wsLoadTree();
  assert.equal($('wsExplorer').children.length,1);
  assert.equal(requests.length,2);
  assert.deepEqual(wsParseTarget('work:work1'),{work_id:'work1'});
})().catch(e=>{console.error(e);process.exitCode=1;});
'''
    script = prelude + PAGE.with_name("workspace.js").read_text(encoding="utf-8") + assertions
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", **HIDDEN)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_ui_request_times_out_and_agents_do_not_wait_for_usage():
    core_js = _js("core.js")
    agents_js = _js("agents.js")
    api_function = "async function api(" + core_js.split("async function api(", 1)[1].split("const post", 1)[0]
    agents_function = "async function loadAgents()" + agents_js.split("async function loadAgents()", 1)[1].split('$("agClose")', 1)[0]
    script = r'''
const assert = require('node:assert/strict');
const TOKEN='test'; let calls=0;
let fetch = (path, opts) => { calls++; return new Promise((resolve,reject)=>
  opts.signal.addEventListener('abort',()=>{const e=new Error();e.name='AbortError';reject(e);})); };
''' + api_function + r'''
(async()=>{
  await assert.rejects(api('/hung',{method:'POST',timeout:5}),/did not respond/);
  assert.equal(calls,1);
  fetch=async()=>({ok:true,json:async()=>[{name:'codex'}]});
  let agentInfo={}, rendered=0;
  const renderAgents=()=>rendered++;
  const loadUsage=()=>new Promise(()=>{});
''' + agents_function + r'''
  await loadAgents();
  assert.equal(rendered,1); assert.equal(agentInfo.codex.name,'codex');
})().catch(e=>{console.error(e);process.exitCode=1;});
'''
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_page_script_parses():
    import re
    html = PAGE.read_text(encoding="utf-8")
    inline_scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
    check = "const src = require('fs').readFileSync(0, 'utf8'); new Function(src);"
    for script in inline_scripts:
        proc = subprocess.run(["node", "-e", check], input=script, capture_output=True, text=True, encoding="utf-8")
        assert proc.returncode == 0, proc.stderr
    _, script_srcs = _referenced_assets()
    for src in script_srcs:
        file = UI_DIR / src.lstrip("/")
        proc = subprocess.run(["node", "-e", check], input=file.read_text(encoding="utf-8"), capture_output=True, text=True, encoding="utf-8")
        assert proc.returncode == 0, f"{src}: {proc.stderr}"
    # Also verify all split scripts parse when concatenated in index.html load order.
    combined = "\n".join(inline_scripts) + "\n" + _all_page_js()
    proc = subprocess.run(["node", "-e", check], input=combined, capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_usage_cards_render_cached_unknown_and_limited_data():
    html = PAGE.read_text(encoding="utf-8")
    agents_js = _js("agents.js")
    assert "codex-watermark" not in html and "codex-watermark" not in agents_js
    functions = "function windowLabel" + agents_js.split("function windowLabel", 1)[1].split("const yesNo", 1)[0]
    script = r'''
const assert = require('node:assert/strict');
function el(tag, cls, text) {
  return {tag, cls, text, style: {}, children: [], append(...items) { this.children.push(...items); }};
}
const fmtTime = x => x || 'never';
let usageLoaded = 0;
let usageData = {agents: {
  codex: {level: 'reserve', source: 'cache', windows: [{name: '5-hour', used: 110}], runs_today: 1},
  agy: {level: 'ok', source: 'api', windows: [
    {name: 'Gemini 5-hour', used: 20},
    {name: 'Gemini weekly', used: 45},
    {name: 'Claude/GPT weekly', used: 25}
  ], runs_today: 2},
  kimi: {level: 'unknown', windows: [], runs_today: 3},
  claude: {level: 'limited', limited: {until: 'tomorrow'}, windows: [], runs_today: 2}
}};
''' + functions + r'''
assert.deepEqual(windowLabel('5-hour'), {span: '5-hour', pool: ''});
assert.deepEqual(windowLabel('weekly'), {span: 'Weekly', pool: ''});
assert.deepEqual(windowLabel('Gemini 5-hour'), {span: '5-hour', pool: 'Gemini'});
assert.deepEqual(windowLabel('Gemini weekly'), {span: 'Weekly', pool: 'Gemini'});
assert.deepEqual(windowLabel('Claude/GPT weekly'), {span: 'Weekly', pool: 'Claude/GPT'});
assert.deepEqual(windowLabel('Daily'), {span: 'Daily', pool: ''});

const known = usageBars('codex');
assert.equal(known.cls, 'usage reserve');
assert.equal(known.children.length, 6);
assert.equal(known.children[0].children[0].text, '5-hour');
assert.equal(known.children[0].children[1].text, '110%');
assert.equal(known.children[1].children[0].style.width, '100%');
assert.equal(known.children[2].children[0].text, 'Weekly');
assert.equal(known.children[2].children[1].text, '—');
assert.equal(known.children[3].children[0].style.width, '0%');
assert.equal(known.children[4].text, 'Personal reserve reached');

const agy = usageBars('agy');
assert.equal(agy.children.length, 6);
assert.equal(agy.children[0].children[0].text, '5-hour');
assert.equal(agy.children[0].children[1].text, 'Gemini 20% · Claude/GPT —');
assert.equal(agy.children[2].children[0].text, 'Weekly');
assert.equal(agy.children[2].children[1].text, 'Gemini 45% · Claude/GPT 25%');
assert.equal(agy.children[4].text, '');

const kimi = usageBars('kimi');
assert.equal(kimi.children.length, 6);
assert.equal(kimi.children[0].children[1].text, '—');
assert.equal(kimi.children[1].children[0].style.width, '0%');
assert.equal(kimi.children[2].children[1].text, '—');
assert.equal(kimi.children[3].children[0].style.width, '0%');
assert.equal(kimi.children[4].text, 'not reported · 3 runs today');

const claude = usageBars('claude');
assert.equal(claude.children.length, 6);
assert.match(claude.children[4].text, /Limit reached/);

const missing = usageBars('missing');
assert.equal(missing.children.length, 6);
assert.equal(missing.children[0].children[1].text, '—');
assert.equal(missing.children[4].text, 'Usage unavailable');
'''
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_usage_refresh_updates_cards_and_dialog_from_one_snapshot():
    agents_js = _js("agents.js")
    functions = "function windowLabel" + agents_js.split("function windowLabel", 1)[1].split("// Counts, success rate", 1)[0]
    overview = "function agOverview" + agents_js.split("function agOverview", 1)[1].split("function agActivity", 1)[0]
    opening = "async function openAgentDialog" + agents_js.split("async function openAgentDialog", 1)[1].split("function agStat", 1)[0]
    script = r'''
const assert = require('node:assert/strict');
function el(tag, cls, text) {
  return {tag, cls, text, className:cls, style:{}, children:[], append(...kids){this.children.push(...kids);}};
}
const textOf = node => [node.text || '', ...(node.children || []).map(textOf)].join(' ');
const fmtTime = x => x || 'never';
const ago = x => '31m ago';
const document = {hidden:false};
const dialog = {open:false, showModal(){this.open=true;}};
const $ = id => dialog;
const STATE_TEXT = {ready:'Ready'};
const agentState = () => 'ready';
const agSection = (title, ...kids) => {const n=el('section', '', title); n.append(...kids); return n;};
let usageData=null, usageLoaded=0, calls=0, renders=0, card, detail;
let rolesCfg={}, models={loaded:true}, board={}, openAgent='antigravity';
const snapshot = {agents:{antigravity:{level:'reserve', used:82, as_of:new Date(Date.now()-31*60000).toISOString(), windows:[
  {name:'Gemini 5-hour', used:4}, {name:'Claude/GPT 5-hour', used:82},
  {name:'Gemini weekly', used:26}, {name:'Claude/GPT weekly', used:33}
]}}};
const api = async path => {if(path==='/api/usage'){calls++; return snapshot;} return {};};
function renderAgentDialog(){detail=agOverview(openAgent, {});}
function renderAgents(){renders++; card=usageBars(openAgent); if(dialog.open) renderAgentDialog();}
''' + functions + overview + opening + r'''
(async () => {
  await openAgentDialog();
  if(usagePending) await usagePending;
  assert.equal(calls, 1);
  assert.strictEqual(usageData, snapshot);
  assert.match(textOf(card), /Gemini 4% · Claude\/GPT 82%/);
  assert.match(textOf(card), /Gemini 26% · Claude\/GPT 33%/);
  assert.match(textOf(card), /Claude\/GPT pool in reserve/);
  assert.match(textOf(card), /updated 31m ago/);
  assert.match(card.cls, /stale/);
  assert.match(textOf(detail), /82%/);
  assert.match(textOf(detail), /4%/);
  snapshot.agents.antigravity.windows[1].used=84;
  await loadUsage(true);
  assert.match(textOf(card), /84%/);
  assert.match(textOf(detail), /84%/);
  await loadUsage();
  assert.equal(calls, 2);
  document.hidden=true;
  await loadUsage(true);
  assert.equal(calls, 2);
  document.hidden=false; usageLoaded=Date.now()-61000;
  await Promise.all([loadUsage(), loadUsage()]);
  assert.equal(calls, 3);
  assert.equal(renders, 3);
})().catch(e => {console.error(e); process.exitCode=1;});
'''
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
    assert 'setInterval(() => { if (!document.hidden) loadUsage().catch(() => {}); }, 60000)' in _js("app.js")
    assert 'if (usageChanged) loadUsage(true)' in _js("tasks.js")


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_interface_preserves_hidden_navigation_and_resets_agent_preset_fields():
    prelude = r'''
const assert = require('node:assert/strict');
const nodes = {};
function element(tag, cls, text) {
  return {tag, cls, value:'', children:[], hidden:false, checked:false, disabled:false,
    textContent:text || '', style:{}, append(...children){this.children.push(...children);},
    replaceChildren(...children){this.children=children;}, focus(){}, setAttribute(){},
    querySelector(){return null;}};
}
const el = element;
const $ = id => nodes[id] || (nodes[id] = element('div'));
let view='workspace';
const catalog = {}, agentInfo={}, NAMES={};
const document = {createTextNode: text => ({textContent:text})};
let visited = [];
function setView(name) {visited.push(name);}
'''
    assertions = r'''
for (const [id, node] of Object.entries(NAV_IDS)) {
  navigationButtons[id]=$(node); $(node).textContent=NAV_LABELS[id];
}
openAddAgent();
assert.equal(visited.at(-1),'agents');
assert.equal(libraryTab,'account');
openAddAgent('demo');
assert.equal(visited.at(-1),'agents');
assert.equal(librarySelected,'demo');
assert.equal(libraryTab,'setup');
navigationSettings.items.find(i=>i.id==='workspace').visible=false;
filterNavigation('');
assert.equal($('navWorkspace').hidden,true);
filterNavigation('workspace');
assert.equal($('navWorkspace').hidden,true);
filterNavigation('');
assert.equal($('navTasks').hidden,false);
agentPresets=[{key:'demo',display:'Demo CLI',worker:['demo','--run'],reviewer:['demo'],
  prompt_via:'stdin',model_args:['-m','{model}'],logo:'demo',installed:true}];
$('aPreset').value='demo'; selectAgentPreset();
assert.equal($('aWorker').value,'demo\n--run');
assert.equal($('aDisplay').value,'Demo CLI');
assert.equal($('aAdvanced').open,false);
assert.equal($('aSetupNote').hidden,true);
assert.equal($('aSave').disabled,false);
$('aPreset').value='__custom'; selectAgentPreset();
assert.equal($('aWorker').value,'');
assert.equal($('aModelArgs').value,'');
assert.equal($('aLogo').value,'');
assert.equal($('aAdvanced').open,true);
agentPresets.push({key:'missing',display:'Missing CLI',worker:['missing'],installed:false,install:'install missing'});
$('aPreset').value='missing'; selectAgentPreset();
assert.equal($('aTest').disabled,true);
assert.equal($('aTest').checked,false);
assert.equal($('aSave').textContent,'Add agent');
assert.equal($('aSetupNote').hidden,false);
$('aPreset').value=''; selectAgentPreset();
assert.equal($('aSave').disabled,true);
const setupHost=element('div');
beginAgentSetup({name:'demo',registered:false,installed:true,logo:'/logos/demo.svg'},setupHost);
assert.equal($('aLogo').value,'demo');
assert.equal($('aWorker').value,'demo\n--run');
assert.equal(setupHost.children[0],$('agentSetupPanel'));
'''
    script = prelude + PAGE.with_name("interface.js").read_text(encoding="utf-8") + assertions
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_trail_groups_rounds_preserves_full_comments_and_expansion():
    from nexo.proc import HIDDEN

    detail_js = _js("detail.js")
    functions = "const trailExpanded" + detail_js.split("const trailExpanded", 1)[1].split("function renderDetail", 1)[0]
    script = r'''
const assert = require('node:assert/strict');
function el(tag, cls, text) {
  return {tag,cls,textContent:text || '',children:[],append(...nodes){this.children.push(...nodes);}};
}
const logo = name => el('img', null, name);
''' + functions + r'''
const comments='<script>untrusted</script>\n'+'full review comments\n'.repeat(1000);
const events=[
  {id:'a',round:0,actor:'owner',summary:'Created',created_at:'2026-12-06'},
  {id:'b',round:1,actor:'reviewer',agent:'codex',summary:'Changes',body:comments,created_at:'2026-12-06',data:{verdict:'CHANGES'}},
  {id:'c',round:2,actor:'reviewer',summary:'Approve',created_at:'2026-12-06',data:{verdict:'APPROVE'}}
];
const root=trailView(events);
assert.deepEqual(root.children.filter(n=>n.tag==='h3').map(n=>n.textContent),['Task setup','Round 1','Round 2']);
const details=root.children.filter(n=>n.tag==='details');
assert.equal(details[1].children[1].textContent,comments);
assert.equal(details[1].children[0].children[3].textContent,'CHANGES');
assert.match(details[2].children[0].children[3].cls,/s-ok/);
details[1].open=true; details[1].ontoggle();
assert.equal(trailView(events).children.filter(n=>n.tag==='details')[1].open,true);
'''
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", **HIDDEN)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_order_agents_keeps_saved_appends_new_and_drops_unknown():
    from nexo.proc import HIDDEN

    agents_js = _js("agents.js")
    fn = "function orderAgents(" + agents_js.split("function orderAgents(", 1)[1].split("function loadAgentOrder(", 1)[0]
    script = r'''
const assert = require('node:assert/strict');
''' + fn + r'''
assert.deepEqual(orderAgents(['claude', 'codex', 'kimi'], ['kimi', 'claude']), ['kimi', 'claude', 'codex']);
assert.deepEqual(orderAgents(['claude', 'codex'], ['gone', 'codex', 'also-gone', 'codex']), ['codex', 'claude']);
assert.deepEqual(orderAgents(['claude', 'codex'], []), ['claude', 'codex']);
assert.deepEqual(orderAgents(['claude', 'codex'], null), ['claude', 'codex']);
'''
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", **HIDDEN)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_chat_panel_picker_threads_and_plain_text():
    from nexo.proc import HIDDEN

    prelude = r'''
const assert = require('node:assert/strict');
const nodes = {}, storage = {};
function el(tag, cls, text) {
  return {tag, cls:cls || '', textContent:text || '', value:'', label:'', hidden:false, disabled:false,
    scrollTop:0, scrollHeight:0, children:[], attrs:{},
    classList:{classes:new Set(), toggle(c, on){if(on)this.classes.add(c);else this.classes.delete(c);}},
    setAttribute(k, v){this.attrs[k]=v;}, focus(){},
    append(...items){this.children.push(...items);},
    replaceChildren(...items){this.children=items;}};
}
const $ = id => {
  if (id === 'objectiveMain' || id === 'objectiveDetail') return walk(nodes.detail).find(n => n?.id === id) || null;
  return nodes[id] || (nodes[id] = el('div'));
};
const localStorage = {getItem: k => storage[k] ?? null, setItem: (k, v) => { storage[k] = String(v); }};
const AGENTS = ['claude', 'codex', 'kimi'];
const NAMES = {claude:'Claude Code', codex:'Codex', kimi:'Kimi'};
const modelLabel = m => m ? m.replace(/^kimi-code\//, '') : 'default';
let models = {
  claude: {models:['claude-sonnet-4-6', 'claude-haiku-4-5'], efforts:['low', 'medium', 'high']},
  codex: {models:['o3'], efforts:['low', 'high']},
  kimi: {models:['kimi-code/kimi-for-coding'], efforts:[]},
};
let rolesCfg = {advisor: {agent:'claude', model:'claude-haiku-4-5', effort:''}};
let agentInfo = {claude:{state:'signed_out'}, codex:{state:'ready'}, kimi:{state:'ready'}};
let usageData = {agents: {kimi:{level:'limited'}}};
let threads = [], threadDetails = {}, sentBodies = [], deletedIds = [], gate = null;
async function api(url, opts = {}) {
  if (url === '/api/models') return models;
  if (url === '/api/roles') return rolesCfg;
  if (url === '/api/chat/threads') return threads;
  if (url.startsWith('/api/chat/threads/')) return threadDetails[url.split('/').pop()];
  if (url === '/api/chat/send') {
    const body = JSON.parse(opts.body);
    sentBodies.push(body);
    if (gate) await gate;
    const tid = body.thread_id || 'abcd1234';
    const detail = {
      id: tid, title: body.text.slice(0, 60), agent: body.agent, model: body.model, effort: body.effort,
      messages: [
        {id:'m1', role:'user', text:body.text},
        {id:'m2', role:'assistant', text:'<b>safe plain text</b>\nline 2', agent:'codex', model:body.model || 'o3', seconds:1.2},
      ],
    };
    threadDetails[tid] = detail;
    threads = [{id:tid, title:detail.title, agent:detail.agent, model:detail.model, effort:detail.effort}];
    return {thread_id:tid, reply:detail.messages[1].text};
  }
  throw new Error('Unexpected ' + url);
}
async function post(url, body) {
  if (url.endsWith('/delete')) {
    const id = url.split('/')[4];
    deletedIds.push(id);
    threads = threads.filter(t => t.id !== id);
    delete threadDetails[id];
    return {deleted:id};
  }
  return api(url, {method:'POST', body:JSON.stringify(body || {})});
}
'''
    assertions = r'''
(async()=>{
  storage['nexo.chatOpen'] = '1';
  $('chatPanel').hidden = true;
  initChat();
  await new Promise(r => setTimeout(r, 10));
  assert.equal($('chatPanel').hidden, false);
  assert.equal($('chatToggle').attrs['aria-expanded'], 'true');

  const picker = $('chatModel');
  assert.equal(picker.children[0].value, 'auto');
  assert.equal(picker.children[0].textContent, 'Auto (advisor: claude claude-haiku-4-5)');
  assert.equal(picker.children[1].disabled, true);
  assert.match(picker.children[1].children[0].textContent, /signed out/);
  assert.equal(picker.children[2].disabled, false);
  assert.equal(picker.children[2].children[0].value, 'codex::o3');
  assert.equal(picker.children[3].disabled, true);
  assert.match(picker.children[3].children[0].textContent, /limited/);
  assert.equal($('chatEffort').hidden, true);

  picker.value = 'codex::o3'; picker.onchange();
  assert.equal($('chatEffort').hidden, false);
  $('chatEffort').value = 'high'; $('chatEffort').onchange();

  let release; gate = new Promise(r => { release = r; });
  $('chatInput').value = 'Hello advisor';
  const inflight = chatSendMessage();
  const pendingBubble = $('chatMessages').children.at(-1).children[0];
  assert.match(pendingBubble.textContent, /thinking\.\.\. \(codex o3 · \d+s\)/);
  release();
  await inflight;

  assert.deepEqual(sentBodies[0], {thread_id:null, text:'Hello advisor', agent:'codex', model:'o3', effort:'high'});
  assert.equal($('chatMessages').children[1].children[0].textContent, '<b>safe plain text</b>\nline 2');

  $('chatNew').onclick();
  picker.value = 'auto'; picker.onchange();
  assert.equal($('chatEffort').hidden, true);
  await chatSelectThread('abcd1234');
  assert.equal(picker.value, 'codex::o3');
  assert.equal($('chatEffort').hidden, false);
  assert.equal($('chatEffort').value, 'high');

  await chatDeleteCurrent();
  assert.deepEqual(deletedIds, ['abcd1234']);
  assert.equal($('chatDelete').hidden, true);

  $('chatClose').onclick();
  assert.equal($('chatPanel').hidden, true);
  assert.equal(storage['nexo.chatOpen'], '0');
})().catch(e=>{console.error(e);process.exitCode=1;});
'''
    script = prelude + PAGE.with_name("chat.js").read_text(encoding="utf-8") + assertions
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", **HIDDEN)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_reset_countdown_and_agent_activity():
    from nexo.proc import HIDDEN

    agents_js = _js("agents.js")
    code = "function resetCountdown" + agents_js.split("function resetCountdown", 1)[1].split("let agTab", 1)[0]
    script = code + r'''
const assert = require('node:assert/strict');
const now = Date.parse('2026-01-10T12:00:00Z');
assert.equal(resetCountdown('2026-01-10T15:12:30Z', now), 'resets in 3h 12m');
assert.equal(resetCountdown('2026-01-10T12:20:00Z', now), 'resets in 20m');
assert.equal(resetCountdown('2026-01-12T16:00:00Z', now), 'resets in 2d 4h');
assert.equal(resetCountdown('2026-01-10T11:00:00Z', now), 'reset due');
assert.equal(resetCountdown('', now), '');
const mk = (i, agent, status, secs, day) => ({id: 't' + i, agent, status, worker_seconds: secs, rounds: 1,
  created_at: `2026-01-${day}T10:00:00`, reviewer: 'codex'});
const list = [mk(1, 'claude', 'merged', 100, '10'), mk(2, 'claude', 'failed', 200, '09'),
  mk(3, 'claude', 'working', 0, '10'), mk(4, 'kimi', 'merged', 50, '10')];
for (let i = 5; i < 17; i++) list.push(mk(i, 'claude', 'merged', 0, '01'));
const a = agentActivity('claude', list, Date.parse('2026-01-10T18:00:00'));
assert.equal(a.total, 15); assert.equal(a.running.length, 1); assert.equal(a.today, 2);
assert.equal(a.avgSeconds, 150); assert.equal(a.last.length, 10);
assert.equal(a.successRate, 13 / 14); assert.equal(a.last[0].id, 't1');
const none = agentActivity('x', [], now);
assert.equal(none.successRate, null); assert.equal(none.avgSeconds, null); assert.equal(none.total, 0);
'''
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", **HIDDEN)
    assert proc.returncode == 0, proc.stderr


def test_index_html_is_slim():
    lines = PAGE.read_text(encoding="utf-8").splitlines()
    assert len(lines) < 500, f"index.html has {len(lines)} lines (expected < 500)"
    assert "<style>" not in "\n".join(lines)


def test_no_duplicate_functions_across_ui_scripts():
    import re
    _, script_srcs = _referenced_assets()
    seen: dict[str, str] = {}
    duplicates: list[tuple[str, str, str]] = []
    pattern = re.compile(r"^(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(", re.M)
    for src in script_srcs:
        if src.startswith("/vendor/"):
            continue
        text = (UI_DIR / src.lstrip("/")).read_text(encoding="utf-8")
        for name in pattern.findall(text):
            if name in seen:
                duplicates.append((name, seen[name], src))
            else:
                seen[name] = src
    assert not duplicates, f"Duplicate top-level functions: {duplicates}"


def test_all_referenced_assets_exist_and_are_served():
    import threading
    import urllib.error
    import urllib.request
    from nexo import server

    styles, scripts = _referenced_assets()
    assert styles and scripts

    httpd = server.Server(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        for href in styles:
            path = UI_DIR / href.lstrip("/")
            assert path.is_file(), f"Missing stylesheet: {href}"
            with urllib.request.urlopen(base + href) as res:
                assert res.status == 200
                assert res.headers["Content-Type"].startswith("text/css"), href
                assert res.read() == path.read_bytes()
        for src in scripts:
            path = UI_DIR / src.lstrip("/")
            assert path.is_file(), f"Missing script: {src}"
            with urllib.request.urlopen(base + src) as res:
                assert res.status == 200
                assert res.headers["Content-Type"].startswith("text/javascript"), src
                assert res.read() == path.read_bytes()

        # Verify path traversal and cross-type requests are rejected.
        for bad in ("/css/../index.html", "/js/../index.html", "/css/core.js", "/js/tokens.css", "/css/missing.css"):
            req = urllib.request.Request(base + bad, headers={"X-Nexo-Token": server.TOKEN})
            with pytest.raises(urllib.error.HTTPError) as exc:
                urllib.request.urlopen(req)
            assert exc.value.code == 404, bad
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_running_summary_urgency_groups_live_strip_filters_and_notifications():
    from nexo.proc import HIDDEN

    detail_js = _js("detail.js")
    interface = PAGE.with_name("interface.js").read_text(encoding="utf-8")
    step_fn = "function stepState(task)" + detail_js.split("function stepState(task)", 1)[1].split("function taskDetailHeader", 1)[0]
    script = r'''
const assert = require('node:assert/strict');
const nodes = {}, storage = {};
let blockStorage = false;
function el(tag, cls, text) {
  return {
    tag, cls: cls || '', textContent: text != null ? String(text) : '', value: '',
    hidden: false, checked: false, disabled: false, dataset: {}, style: { setProperty(k, v) { this[k] = v; } },
    children: [], attrs: {}, scrollTop: 0,
    classList: { add() {}, remove() {}, toggle() {} },
    setAttribute(k, v) { this.attrs[k] = v; },
    append(...items) { this.children.push(...items); },
    prepend(...items) { this.children.unshift(...items); },
    replaceChildren(...items) { this.children = items; },
    querySelector(sel) {
      if (sel === '.nav-entry') return walk(this).find(n => n?.cls === 'nav-entry') || null;
      if (sel === '.nav-badges') return walk(this).find(n => n?.cls === 'nav-badges') || null;
      return null;
    },
    querySelectorAll(sel) {
      if (sel === '.live-elapsed') return walk(this).filter(n => n.cls === 'live-elapsed');
      return [];
    },
    focus() {},
  };
}
function walk(n) { return typeof n === 'object' && n ? [n, ...(n.children || []).flatMap(walk)] : [n]; }
function texts(n) { return walk(n).map(x => typeof x === 'string' ? x : x?.textContent || '').filter(Boolean).join(' ').replace(/\s+/g, ' ').trim(); }
const $ = id => {
  if (id === 'objectiveMain' || id === 'objectiveDetail') return walk(nodes.detail).find(n => n?.id === id) || null;
  return nodes[id] || (nodes[id] = el('div'));
};
const localStorage = {
  getItem(k) { if (blockStorage) throw new Error('blocked'); return Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null; },
  setItem(k, v) { if (blockStorage) throw new Error('blocked'); storage[k] = String(v); },
};
const document = { createTextNode: text => ({ textContent: text }), activeElement: null };
function Option(text, value) { this.text = text; this.value = value; this.children = []; }
let view = 'models', selected = null, detail = null, tab = null, openLog = null;
const visitedViews = [], selectedIds = [], toasts = [];
function setView(v) { view = v; visitedViews.push(v); }
function select(id) { selected = id; selectedIds.push(id); }
function toast(msg) { toasts.push(msg); }
function renderList() {}
function loadDetail() {}
const catalog = {}, agentInfo = {}, NAMES = { claude: 'Claude Code', codex: 'Codex' };
const logo = name => el('span', 'logo', name);
const firstLine = s => String(s || '').trim().split(/\r?\n/)[0];
const label = s => s === 'awaiting_approval' ? 'needs approval' : String(s).replace('_', ' ');
const statusClass = () => '';
const agentPair = () => el('span', 'pair');
const ago = () => 'just now';
const dur = s => `${Math.round(s)}s`;
const modelLabel = m => m || 'default';
let tasks = [];
''' + step_fn + interface + r'''
// 1. Pure helper: urgencyGroups(tasks)
const sampleTasks = [
  { id: 't-run', title: 'Build strip', status: 'checking', running: true, agent: 'claude', updated_at: '2026-12-08T10:05:00Z', repo: '/repo' },
  { id: 't-app', title: 'Approve PR', status: 'awaiting_approval', running: false, agent: 'codex', updated_at: '2026-12-08T10:04:00Z', repo: '/repo' },
  { id: 't-fail', title: 'Broken run', status: 'failed', running: false, agent: 'claude', updated_at: '2026-12-08T10:03:00Z', repo: '/repo' },
  { id: 't-conf', title: 'Conflict run', status: 'merge_failed', merge_conflicts: ['a.js'], running: false, agent: 'codex', updated_at: '2026-12-08T10:02:00Z', repo: '/repo' },
  { id: 't-q2', title: 'Second ready', status: 'ready', priority: 2, created_at: '2026-12-08T09:00:00Z', repo: '/repo' },
  { id: 't-q1', title: 'First ready', status: 'ready', priority: 1, created_at: '2026-12-08T09:05:00Z', repo: '/repo' },
  { id: 't-back', title: 'Backlog item', status: 'backlog', created_at: '2026-12-08T08:00:00Z', repo: '/repo' },
  { id: 't-done', title: 'Merged item', status: 'merged', repo: '/repo' },
  { id: 't-bench', title: 'Bench item', status: 'working', running: true, group_id: 'bench-1', repo: '/repo' },
];
const g = urgencyGroups(sampleTasks);
assert.deepEqual(g.running.map(t => t.id), ['t-run']);
assert.deepEqual(g.needsYou.map(t => t.id), ['t-app', 't-fail', 't-conf']);
assert.deepEqual(g.queued.map(t => t.id), ['t-q1', 't-q2']);
assert.deepEqual(g.rest.map(t => t.id), ['t-back']);

// 2. Pure helper: runningSummary(tasks, work)
const sampleWork = [
  { id: 'task:t-run', kind: 'task', agent: 'claude', intent: 'Build strip', activity: { state: 'working' } }, // must NOT double-count
  { id: 'w-1', kind: 'work', agent: 'codex', intent: 'Refactor UI', status: 'active', activity: { state: 'editing', commits: [], numstat: [] }, files: [], conflicts: [], updated_at: '2026-12-08T10:04:00Z', repo: '/repo' },
  { id: 'w-2', kind: 'work', agent: 'claude', intent: 'Ready PR', status: 'submitted', activity: { state: 'ready to merge', commits: [], numstat: [] }, files: [], conflicts: [], updated_at: '2026-12-08T10:01:00Z', repo: '/repo' },
];
const now = Date.parse('2026-12-08T10:06:30Z');
const sum = runningSummary(sampleTasks, sampleWork, { now, projects: [{ id: 'p1', max_parallel: 3, archived: false, queue_enabled: true }] });
assert.equal(sum.visible, true);
assert.equal(sum.runningCount, 2);
assert.equal(sum.maxParallel, 3);
assert.equal(sum.runningItems[0].step, 'Checks');
assert.equal(formatElapsed(sum.runningItems[0].elapsedSeconds), '1:30');
assert.equal(sum.runningItems[1].kind, 'work');
assert.equal(sum.needsYouCount, 4); // 3 tasks + 1 submitted work item
assert.equal(sum.queuedCount, 2);
assert.equal(sum.nextQueued.title, 'First ready');

// Hidden when nothing is running or waiting
const idle = runningSummary([{ id: 'm', status: 'merged' }, { id: 'b', status: 'backlog' }], []);
assert.equal(idle.visible, false);
assert.equal(idle.runningCount, 0);
assert.equal(idle.needsYouCount, 0);
assert.equal(idle.queuedCount, 0);

// 3. Live strip & Tasks tab badge
tasks = sampleTasks;
workItems = sampleWork;
projectData = [{ id: 'p1', name: 'Nexo', repos: ['/repo'], archived: false, max_parallel: 3, queue_enabled: true }];
renderLiveStrip();
assert.equal($('liveStrip').hidden, false);
assert.match(texts($('liveStrip')), /RUNNING 2\/3/);
assert.match(texts($('liveStrip')), /Build strip/);
assert.match(texts($('liveStrip')), /Checks/);
assert.match(texts($('liveStrip')), /4 need you/);
assert.match(texts($('liveStrip')), /2 queued · next: First ready/);
assert.match(texts($('navTasks')), /●2/);
assert.match(texts($('navTasks')), /⚠4/);
// Clicking a running task chip switches to tasks view and selects it
const runChip = walk($('liveStrip')).find(n => n.cls === 'live-chip live-chip-run');
runChip.onclick();
assert.equal(visitedViews.at(-1), 'tasks');
assert.equal(selectedIds.at(-1), 't-run');

// Live strip hides when empty
tasks = [{ id: 'b', status: 'backlog', repo: '/repo' }];
workItems = [];
renderLiveStrip();
assert.equal($('liveStrip').hidden, true);
assert.equal($('navTasks').querySelector('.nav-badges').hidden, true);

// 4. Left column urgency order: Running -> Needs you -> Projects
tasks = sampleTasks;
workItems = sampleWork;
objectiveData = [];
listMode = 'current';
renderLevels();
const boardChildren = $('workBoard').children;
const runIdx = boardChildren.findIndex(n => n.cls.includes('level-running'));
const needIdx = boardChildren.findIndex(n => n.cls.includes('level-needs-you'));
const projIdx = boardChildren.findIndex(n => n.cls === 'level-project');
assert.ok(runIdx > 0 && needIdx > runIdx && projIdx > needIdx, `Expected Running (${runIdx}) < Needs you (${needIdx}) < Project (${projIdx})`);
assert.match(texts(boardChildren[runIdx]), /Running · 2/);
assert.match(texts(boardChildren[needIdx]), /Needs you · 4/);

// 5. Objective board filters with counts & try/catch storage
objectiveData = [{
  id: 'o1', project_id: 'p1', title: 'O1 Live', why: 'Visibility', criteria: [],
  tasks: [
    { id: 't-run', title: 'Build strip', status: 'checking', running: true },
    { id: 't-app', title: 'Approve PR', status: 'awaiting_approval', running: false },
    { id: 't-q1', title: 'First ready', status: 'ready', priority: 1 },
    { id: 't-back', title: 'Backlog item', status: 'backlog' },
  ],
  work: [],
}];
selectedObjective = 'o1';
renderObjectivePage();
const filterBtns = walk($('detail')).filter(n => typeof n === 'object' && n && (n.cls.startsWith('board-filter ') || n.cls === 'board-filter'));
assert.equal(filterBtns.length, 4);
assert.match(texts(filterBtns[0]), /Running 1/);
assert.match(texts(filterBtns[1]), /Needs you 1/);
assert.match(texts(filterBtns[2]), /Queued 1/);
assert.match(texts(filterBtns[3]), /All 4/);
// Select "Needs you" filter and verify storage + card filtering
filterBtns[1].onclick();
assert.equal(storage['nexo.boardFilter'], 'needs_you');
assert.equal(walk($('detail')).filter(n => n.cls === 'objective-card').length, 1);
// Blocked storage still works gracefully
blockStorage = true;
filterBtns[0].onclick();
assert.equal(walk($('detail')).filter(n => n.cls === 'objective-card').length, 1);
blockStorage = false;
saveBoardFilter('all');

// 6. Desktop notifications: off by default, fires on transition, graceful fallback
assert.equal(desktopNotificationsEnabled(), false);
// First poll seeds statuses without firing
assert.deepEqual(checkTaskNotifications([{ id: 'n1', title: 'T1', status: 'working' }, { id: 'n2', title: 'T2', status: 'awaiting_approval' }]), []);
// Transition while OFF does not notify
assert.deepEqual(checkTaskNotifications([{ id: 'n1', title: 'T1', status: 'awaiting_approval' }, { id: 'n2', title: 'T2', status: 'awaiting_approval' }]), []);
// Turn ON; without Notification API -> falls back to toast (no alert)
prefSet('nexo.desktopNotifications', 'on');
assert.equal(desktopNotificationsEnabled(), true);
const fallbackFired = checkTaskNotifications([{ id: 'n1', title: 'T1', status: 'merge_failed' }]);
assert.equal(fallbackFired.length, 1);
assert.equal(fallbackFired[0].via, 'fallback');
assert.match(toasts.at(-1), /Merge failed/);
// With Notification API granted -> uses Notification
const sentNotifs = [];
global.Notification = class {
  static permission = 'granted';
  constructor(title, opts) { sentNotifs.push({ title, opts }); }
};
const apiFired = checkTaskNotifications([{ id: 'n1', title: 'T1', status: 'failed' }]);
assert.equal(apiFired.length, 1);
assert.equal(apiFired[0].via, 'notification');
assert.equal(sentNotifs.length, 1);
assert.match(sentNotifs[0].title, /Task failed/);
'''
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", **HIDDEN)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_backlog_queue_actions_estimates_and_keyboard_reorder():
    from nexo.proc import HIDDEN

    interface = PAGE.with_name("interface.js").read_text(encoding="utf-8")
    helpers = "const pendingTask =" + interface.split("const pendingTask =", 1)[1].split("function historyRow", 1)[0]
    script = r'''
const assert = require('node:assert/strict');
''' + helpers + r'''
const a = {id:'a', status:'ready', project_id:'p', repo:'/one', priority:0, created_at:'2026-01-01'};
const b = {...a, id:'b', priority:1, repo:'/two'};
const c = {...a, id:'c', status:'backlog', priority:2};
const other = {...a, id:'other', project_id:'other', priority:-1};
const list = [b, c, other, a];
assert.equal(queuePosition(a, list), 1);
assert.equal(queuePosition(b, list), 2); // Same project, different repo
assert.equal(queuePosition(c, list), null);
assert.deepEqual(list.map(t=>t.id), ['b','c','other','a']); // Sorting is pure
assert.equal(queuePosition({...a,project_id:null,repo:'C:\\repo\\'}, [
  {...a,project_id:null,repo:'c:/repo'}, {...b,project_id:null,repo:'c:/else'}]), 1);
const tied = [ {...a,id:'z',priority:null}, {...a,id:'d',priority:0,created_at:'2026-01-02'}, {...a,id:'c'} ];
assert.equal(queuePosition(tied[0], tied), 3);
assert.equal(queuePosition(tied[2], tied), 1);
assert.equal(rowAction(c,list).action, 'ready');
assert.equal(rowAction(b,list).label, 'Queued · #2');
assert.equal(rowAction({...b,depends_on:'["dep"]'},list).label, 'Waiting for dep');
assert.equal(rowAction({...b,depends_on:['dep']},[...list,{id:'dep',title:'Design tokens',status:'working'}]).label, 'Waiting for Design tokens');
assert.equal(rowAction({...b,depends_on:['dep']},[...list,{id:'dep',status:'merged'}]).kind, 'queued');
assert.equal(rowAction({...b,blocked_by:['Design tokens']},list).action, 'unready');
assert.equal(rowAction({...b,status:'working',running:true},list).label, 'Working');
assert.equal(rowAction({...b,status:'checking'},list).label, 'Checking');
assert.equal(rowAction({...b,status:'reviewing'},list).label, 'Reviewing');
assert.equal(rowAction({...b,status:'awaiting_approval'},list).action, 'open');

const task = {...c,agent:'codex',estimate:'M'};
const history = [300,900,3600].map((total,i)=>({...task,id:'h'+i,status:'merged',worker_seconds:[200,600,3000][i],total_seconds:total,quota_delta:[2,10,90][i]}));
const est = estimateFor(task,history);
assert.equal(est.text, '~15 min · ~10% Codex');
assert.equal(est.workerSeconds,600); assert.equal(est.totalSeconds,900);
assert.equal(estimateFor(task,history.slice(0,2)).text,'~?');
assert.equal(estimateFor(task,[...history.slice(0,2),{...history[2],status:'failed'}]).text,'~?');
assert.equal(estimateFor({...task,agent:'claude'},history).text,'~?');
assert.equal(estimateFor({...task,estimate:'S'},history).text,'~?');
assert.equal(estimateFor(task,history.map(({quota_delta,...t})=>t)).text,'~15 min');
assert.equal(estimateFor(task,[...history,{...history[0],worker_seconds:NaN}]).samples,3);
assert.equal(estimateFor(task,[...history,{...history[0],total_seconds:1500,quota_delta:20}]).text,'~20 min · ~15% Codex');
const dated = history.map(({total_seconds,...t})=>({...t,created_at:'2026-01-01T00:00:00Z',finished_at:'2026-01-01T00:15:00Z'}));
assert.equal(estimateFor(task,dated).totalSeconds,900);
assert.match(backlogTooltip({...task,manifest_files:['src/a.js','src/b.js'],depends_on:['a']},[{...a,title:'Tokens'}],est), /Size M · Manifest: 2 files · Dependencies: Tokens/);
assert.match(backlogTooltip({...task,task:'CONTEXT MANIFEST (read ONLY): src/a.js, package.json\nDO\nChange src/other.js'},[],est), /Manifest: 2 files/);

// Render with a small DOM double: exercise the actual action and keyboard handlers.
function el(tag,cls,text) {return {tag,cls,textContent:text||'',children:[],dataset:{},style:{},
  append(...nodes){this.children.push(...nodes)},setAttribute(){},focus(){}};}
const firstLine = t => t || '', logo = () => el('img'), formatElapsed = s => String(s);
const tasks = [task,a,b], projectData = [{id:'p',repos:['/one','/two']}];
const sameRepo = (a,b)=>a===b, selected=null;
let calls=[], opened=[], suppressAgentClick=false;
const select = id=>opened.push(id), toast = msg=>{throw Error(msg)}, renderLevels=()=>{};
const post = async(url,body)=>calls.push([url,body]);
const loadObjectiveData=async()=>{}, refresh=async()=>{}, $=()=>({querySelector:()=>null});
let pointerOptions;
const startAgentPointer=(e,row,box,id,options)=>{pointerOptions=options};
(async()=>{
 const row=backlogRow(task,[a,b,task]);
 assert.equal(row.children[1].tag,'img');
 assert.equal(row.children[3].textContent,'~?');
 const actions=row.children.at(-1);
 assert.equal(actions.children[0].textContent,'▶ Start');
 await actions.children[0].onclick();
 assert.deepEqual(calls.pop(),['/api/tasks/c/ready',{}]);
 row.onkeydown({altKey:true,key:'ArrowUp',preventDefault(){}});
 await new Promise(r=>setImmediate(r));
 assert.deepEqual(calls.pop(),['/api/tasks/c/priority',{before:'b'}]);
 const top=backlogRow(a,[a,b,task]);
 top.onkeydown({altKey:true,key:'ArrowDown',preventDefault(){}});
 await new Promise(r=>setImmediate(r));
 assert.deepEqual(calls.pop(),['/api/tasks/a/priority',{before:'c'}]);
 row.parentElement={querySelectorAll:()=>[row]};
 row.onpointerdown({target:{closest:()=>true},preventDefault(){}});
 assert.equal(pointerOptions.selector,'.backlog-row[data-reorder]');
 pointerOptions.onDrop(); await new Promise(r=>setImmediate(r));
 assert.deepEqual(calls.pop(),['/api/tasks/c/priority',{position:'last'}]);
 const review=backlogRow({...task,status:'awaiting_approval'},[]);
 review.children.at(-1).children[0].onclick(); assert.deepEqual(opened,['c']);
})().catch(e=>{console.error(e);process.exitCode=1;});
'''
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", **HIDDEN)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_project_navigation_with_ready_backlog_and_load_failures():
    from nexo.proc import HIDDEN

    interface = PAGE.with_name("interface.js").read_text(encoding="utf-8")
    tasks_js = _js("tasks.js").split("/* ---------------- composer", 1)[0]
    script = r'''
const assert = require('node:assert/strict');
function node(tag) {return {tag,children:[],dataset:{},style:{setProperty(){}},
 classList:{add(){},remove(){},toggle(){}},append(...xs){this.children.push(...xs)},
 replaceChildren(...xs){this.children=xs},setAttribute(k,v){this[k]=v},
 querySelector(){return null},querySelectorAll(){return []}};}
const roots={};
const document={hidden:false,activeElement:null,createElement:node,getElementById:id=>roots[id]??=node('div')};
const localStorage={getItem(){return null}}, TOKEN='test';
const project={id:'p',name:'Nexo Development',repos:['/repo'],archived:false,queue_enabled:true};
const objectives=[1,2,3,4].map(n=>({id:'o'+n,project_id:'p',title:'O'+n+' Objective',status:'active',
 progress:{done:0,total:1,ratio:0,criteria_met:0,criteria_total:1}}));
const backlog=objectives.map((o,n)=>({id:'t'+n,repo:'/repo',agent:'codex',objective_id:o.id,
 title:'Ready task '+n,status:'ready',running:false,priority:n,depends_on:'[]'}));
let failProjects=false, failObjectives=false, failTasks=false, requests=[], errors=[];
console.error=(...args)=>errors.push(args);
async function fetch(url) {
 requests.push(url);
 if(url.startsWith('/api/tasks') && failTasks) {const e=Error('deadline');e.name='AbortError';throw e;}
 const key=url.split('/api/')[1].split('?')[0];
 const failure=(key==='projects' && failProjects)||(key==='objectives' && failObjectives);
 const data=failure?{error:'Temporary load failure'}:
  key==='projects'?[project]:key==='objectives'?objectives:
  key==='tasks'?{tasks:backlog,server_time:'2026-12-10T23:01:00Z'}:
  key==='workers'?{workers:[],summary:{total:3,ready:3}}:key==='coord'?{claims:[],messages:[]}:null;
 return {ok:!failure,json:async()=>data};
}
const loadAgents=async()=>{};
function walk(n){return n && typeof n==='object'?[n,...n.children.flatMap(walk)]:[];}
function texts(n){return typeof n==='object'?[n.textContent||'',...n.children.map(texts)].join(' '):String(n);}
''' + _js("core.js") + interface + tasks_js + r'''
(async()=>{
 await refresh();
 assert.equal(tasks.filter(isRunningTask).length,0);
 const root=roots.workBoard;
 assert.match(texts(root),/Nexo Development/);
 for(const o of objectives) assert.match(texts(root),new RegExp(o.title));
 for(const t of backlog) assert.match(texts(root),new RegExp(t.title));
 assert.equal(walk(root).filter(n=>n.className==='backlog-row').length,4);
 assert.doesNotMatch(texts(root),/Nothing in progress/);
 // Reproduce the original startup: task polling exceeds api()'s deadline.
 projectData=[]; objectiveData=[]; tasks=[]; failTasks=true; requests=[];
 await refresh();
 assert.match(texts(root),/Nexo Development/);
 assert.equal(objectiveData.length,4);
 assert.ok(requests.includes('/api/projects?archived=1'));
 assert.ok(errors.some(args=>args[0]==='Could not refresh tasks'));
 // Initial project failure is persistent, escaped text, with a working inline Retry.
 failTasks=false; failProjects=true; projectData=[]; objectiveData=[];
 await refresh();
 assert.match(texts(root),/Could not load projects: Temporary load failure \u00b7/);
 assert.doesNotMatch(texts(root),/Nothing in progress/);
 assert.ok(errors.some(args=>args[0]==='Could not load projects' && args[1] instanceof Error));
 failProjects=false;
 await walk(root).find(n=>n.textContent==='Retry').onclick();
 assert.match(texts(root),/Nexo Development/);
 assert.doesNotMatch(texts(root),/Could not load projects/);
 // Objective failure must preserve the last successful pair of arrays.
 const previous=projectData; failObjectives=true;
 await assert.rejects(loadObjectiveData(),/Temporary load failure/);
 assert.equal(projectData,previous); assert.equal(objectiveData.length,4);
 assert.match(texts(root),/Could not load projects/);
 failObjectives=false;
 await walk(root).find(n=>n.textContent==='Retry').onclick();
 assert.doesNotMatch(texts(root),/Could not load projects/);
})().catch(e=>{process.stderr.write(e.stack);process.exitCode=1;});
'''
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", **HIDDEN)
    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_start_split_button_suggestions_menu_and_force_confirm():
    from nexo.proc import HIDDEN

    start_js = _js("start.js")
    script = r'''
const assert = require('node:assert/strict');
function makeNode(tag, cls = '', text = '') {
  const node = {
    tagName: tag.toUpperCase(), cls, className: cls, textContent: text || '',
    children: [], parentNode: null, dataset: {}, style: {}, disabled: false, open: false,
    append(...xs) {
      for (const x of xs) {
        this.children.push(x);
        if (x && typeof x === 'object') x.parentNode = this;
      }
    },
    replaceChildren(...xs) {
      this.children = [];
      this.append(...xs);
    },
    setAttribute(k, v) { this[k] = v; },
    contains(t) { return t === this || this.children.some(c => c && c.contains && c.contains(t)); },
    closest(sel) {
      const want = sel.startsWith('.') ? sel.slice(1) : sel;
      let cur = this;
      while (cur) {
        if (cur.cls && String(cur.cls).split(/\s+/).includes(want)) return cur;
        cur = cur.parentNode;
      }
      return null;
    },
    remove() { this.removed = true; },
    showModal() { this.open = true; lastDialog = this; },
    close() { this.open = false; if (this.onclose) this.onclose(); },
    getBoundingClientRect() { return { left: 100, right: 200, top: 100, bottom: 130 }; },
  };
  return node;
}
function el(tag, cls, text) { return makeNode(tag, cls, text); }
function Option(text, value) { return { text, value }; }
function walk(n) { return n && typeof n === 'object' ? [n, ...(n.children || []).flatMap(walk)] : []; }
let lastDialog = null, bodyChildren = [], posts = [], refreshed = 0;
const docListeners = { click: [], keydown: [] };
const document = {
  body: { append(...xs) { bodyChildren.push(...xs); } },
  addEventListener(type, fn) { (docListeners[type] || (docListeners[type] = [])).push(fn); },
  removeEventListener(type, fn) { if (docListeners[type]) docListeners[type] = docListeners[type].filter(f => f !== fn); },
};
const window = { innerWidth: 1200, innerHeight: 800 };
const NAMES = { claude: 'Claude Code', codex: 'Codex', kimi: 'Kimi', antigravity: 'Antigravity' };
const AGENTS = ['claude', 'codex', 'kimi', 'antigravity'];
const agentInfo = {
  claude: { name: 'claude', state: 'ready', installed: true, signed_in: true },
  codex: { name: 'codex', state: 'ready', installed: true, signed_in: true },
  kimi: { name: 'kimi', state: 'signed_out', installed: true, signed_in: false },
  antigravity: { name: 'antigravity', state: 'ready', installed: true, signed_in: true },
};
const models = {
  claude: { models: ['sonnet', 'opus'], efforts: ['low', 'high'] },
  codex: { models: ['gpt-5.3-codex'], efforts: ['medium', 'high'] },
  kimi: { models: [], efforts: [] },
  antigravity: { models: ['gemini-3-pro', 'claude-sonnet-4'], efforts: [] },
};
const usageData = {
  policy: { reserve_percent: 20, conserve_percent: 70 },
  agents: {
    claude: { level: 'reserve', used: 85, windows: [{ name: '5-hour', used: 85, resets_at: '2026-12-11T18:30:00Z', expired: false }] },
    codex: { level: 'ok', used: 30, windows: [{ name: '5-hour', used: 30, resets_at: '2026-12-11T18:00:00Z', expired: false }] },
    kimi: { level: 'unknown', used: null, windows: [] },
    antigravity: {
      level: 'reserve', used: 88,
      windows: [
        { name: 'Gemini 5-hour', used: 88, resets_at: '2026-12-11T19:00:00Z', expired: false },
        { name: 'Claude/GPT 5-hour', used: 25, resets_at: '2026-12-11T19:00:00Z', expired: false },
      ],
    },
  },
};
const board = {
  worker: [
    { candidate: 'claude:sonnet', agent: 'claude', model: 'sonnet', score: 96, n: 5, recommended: true },
    { candidate: 'codex:gpt-5.3-codex', agent: 'codex', model: 'gpt-5.3-codex', score: 91, n: 4, recommended: false },
    { candidate: 'antigravity:claude-sonnet-4', agent: 'antigravity', model: 'claude-sonnet-4', score: 78, n: 4, recommended: false },
  ],
  reviewer: [
    { candidate: 'codex:gpt-5.3-codex', agent: 'codex', model: 'gpt-5.3-codex', score: 94, n: 4, recommended: true },
    { candidate: 'antigravity:claude-sonnet-4', agent: 'antigravity', model: 'claude-sonnet-4', score: 89, n: 4, recommended: false },
  ],
};
let failParallelOnce = false;
async function post(url, body) {
  posts.push({ url, body });
  if (failParallelOnce) {
    failParallelOnce = false;
    const err = new Error('2 running · start anyway?');
    err.status = 409;
    err.data = { code: 'parallel_limit', running: 2, limit: 2 };
    throw err;
  }
  return { id: 't1', status: 'queued' };
}
async function loadObjectiveData() {}
async function refresh() { refreshed++; }
function toast(m) { throw new Error('unexpected toast: ' + m); }
''' + start_js + r'''
(async () => {
  // 1. Default in reserve -> suggestion picks best available by scoreboard (codex:gpt-5.3-codex, score 91)
  const task = { id: 't1', agent: 'claude', model: 'sonnet', reviewer: 'codex', reviewer_model: 'gpt-5.3-codex', status: 'ready' };
  const sug = suggestStart(task);
  assert.equal(sug.canRunDefault, false);
  assert.equal(sug.worker.agent, 'codex');
  assert.equal(sug.worker.model, 'gpt-5.3-codex');
  assert.match(sug.buttonLabel, /^Start with Codex/);
  assert.match(sug.tooltip, /In reserve \(85%/);
  // Reviewer must differ from the chosen worker agent+model by default!
  assert.notEqual(`${sug.reviewer.agent}:${sug.reviewer.model}`, `${sug.worker.agent}:${sug.worker.model}`);
  assert.equal(sug.reviewer.agent, 'antigravity');
  assert.equal(sug.reviewer.model, 'claude-sonnet-4');

  // 2. Per-pool Antigravity quota: Gemini pool is in reserve, Claude/GPT pool is available.
  assert.equal(candidateUsage('antigravity', 'gemini-3-pro').status, 'reserve');
  assert.equal(candidateUsage('antigravity', 'claude-sonnet-4').status, 'available');
  assert.equal(candidateUsage('kimi', '').status, 'unavailable');
  assert.equal(candidateUsage('kimi', '').reason, 'Signed out');

  // 3. Split button main click handles 409 parallel_limit with in-app dialog and force: true.
  const split = startSplitButton(task);
  const [mainBtn, toggleBtn] = split.children;
  assert.match(mainBtn.textContent, /Start with Codex/);
  assert.match(mainBtn.title, /In reserve/);
  failParallelOnce = true;
  const clickPromise = mainBtn.onclick({ stopPropagation() {} });
  await new Promise(r => setImmediate(r));
  assert.ok(lastDialog && lastDialog.open);
  assert.match(walk(lastDialog).map(n => n.textContent).join(' '), /2 running · start anyway\?/);
  const acceptBtn = walk(lastDialog).find(n => n.textContent === 'Start anyway');
  acceptBtn.onclick();
  await clickPromise;
  assert.equal(posts.length, 2);
  assert.equal(posts[0].url, '/api/tasks/t1/start');
  assert.equal(posts[0].body.agent, 'codex');
  assert.equal(posts[0].body.reviewer, 'antigravity');
  assert.equal(posts[1].body.force, true);
  assert.equal(refreshed, 1);

  // 4. Dropdown menu shows reserve (selectable) and unavailable (disabled + reason).
  toggleBtn.onclick({ stopPropagation() {} });
  const pop = bodyChildren.at(-1);
  const opts = walk(pop).filter(n => n.cls && n.cls.includes('start-opt'));
  const claudeOpt = opts.find(n => n.dataset.agent === 'claude' && n.dataset.model === 'sonnet');
  const kimiOpt = opts.find(n => n.dataset.agent === 'kimi');
  assert.equal(claudeOpt.disabled, false); // reserve is selectable
  assert.match(walk(claudeOpt).map(n => n.textContent).join(' '), /⚠ 85%/);
  assert.equal(kimiOpt.disabled, true); // signed_out is disabled
  assert.match(walk(kimiOpt).map(n => n.textContent).join(' '), /Signed out/);

  // 5. Cancelling parallel-limit dialog from menu keeps popover open and restores go.disabled.
  await new Promise(r => setTimeout(r, 10)); // let openStartMenu register document listeners
  const goBtn = walk(pop).find(n => n.cls && n.cls.includes('primary'));
  failParallelOnce = true;
  const goPromise = goBtn.onclick();
  await new Promise(r => setImmediate(r));
  assert.ok(lastDialog && lastDialog.open);
  assert.equal(goBtn.disabled, true);
  const cancelDlgBtn = walk(lastDialog).find(n => n.textContent === 'Cancel');
  // Simulate click bubbling to document while dialog is open & when clicking Cancel.
  for (const fn of [...docListeners.click]) fn({ target: cancelDlgBtn });
  assert.ok(activeStartMenu && !pop.removed);
  cancelDlgBtn.onclick({ stopPropagation() {} });
  await goPromise;
  assert.equal(goBtn.disabled, false);
  assert.ok(activeStartMenu && !pop.removed);
  closeStartMenu();

  // 6. Cancelling parallel-limit dialog on split button main click restores main.disabled.
  const split2 = startSplitButton(task);
  const [mainBtn2] = split2.children;
  failParallelOnce = true;
  const mainCancelPromise = mainBtn2.onclick({ stopPropagation() {} });
  await new Promise(r => setImmediate(r));
  assert.equal(mainBtn2.disabled, true);
  walk(lastDialog).find(n => n.textContent === 'Cancel').onclick({ stopPropagation() {} });
  await mainCancelPromise;
  assert.equal(mainBtn2.disabled, false);

  // 7. Available worker with unavailable or same-as-worker reviewer overrides reviewer.
  const availWithBadRev = suggestStart({
    id: 't2', agent: 'codex', model: 'gpt-5.3-codex', reviewer: 'kimi', reviewer_model: '', status: 'ready',
  });
  assert.equal(availWithBadRev.canRunDefault, true);
  assert.equal(availWithBadRev.overrides.reviewer, 'antigravity');
  assert.equal(availWithBadRev.overrides.reviewer_model, 'claude-sonnet-4');

  const availWithSameRev = suggestStart({
    id: 't3', agent: 'codex', model: 'gpt-5.3-codex', reviewer: 'codex', reviewer_model: 'gpt-5.3-codex', status: 'ready',
  });
  assert.equal(availWithSameRev.canRunDefault, true);
  assert.equal(availWithSameRev.overrides.reviewer, 'antigravity');
  assert.equal(availWithSameRev.overrides.reviewer_model, 'claude-sonnet-4');

  const availWithGoodRev = suggestStart({
    id: 't4', agent: 'codex', model: 'gpt-5.3-codex', reviewer: 'antigravity', reviewer_model: 'claude-sonnet-4', status: 'ready',
  });
  assert.deepEqual(availWithGoodRev.overrides, {});
})().catch(e => { console.error(e); process.exitCode = 1; });
'''
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", **HIDDEN)
    assert proc.returncode == 0, proc.stdout + proc.stderr
