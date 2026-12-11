"""Exercise the activity feed with a tiny DOM stub and local Node only."""

import shutil
import subprocess
from pathlib import Path

import pytest

from nexo.proc import HIDDEN

DETAIL = Path(__file__).resolve().parents[1] / "src/nexo/ui/js/detail.js"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_activity_polling_scroll_resets_and_selection():
    source = DETAIL.read_text(encoding="utf-8")
    activity = source.split("let activityState = null;", 1)[1].split("setInterval(pollActivity, 2000);", 1)[0] + "setInterval(pollActivity, 2000);"
    script = r'''
const assert = require('node:assert/strict');
let selected='a', tab='activity', view='tasks', detail={running:true};
const document={hidden:false};
let timer, requests=[], pending=null;
const batches=[];
function setInterval(fn,ms){assert.equal(ms,2000);timer=fn;}
function el(tag,cls,text){return {tagName:tag,className:cls,textContent:text,children:[],scrollTop:0,
  scrollHeight:600,clientHeight:100,setAttribute(){},
  append(...nodes){this.children.push(...nodes);},replaceChildren(...nodes){this.children=nodes;}};}
async function api(url){requests.push(url);return pending ? await pending : batches.shift();}
function batch(events,extra={}){return {events:events.map(([kind,text])=>({kind,text,t:'2026-12-10T00:00:00Z'})),
  files:[{status:' M',path:'app.py'}],source:'worker-1.log:1',offset:12,running:true,...extra};}
''' + 'let activityState = null;' + activity + r'''
(async()=>{
  batches.push(batch([['read','Read app.py'],['message','One'],['message','Two']]));
  const root=activityView({id:'a'}); await Promise.resolve(); await Promise.resolve();
  assert.equal(activityState.events.length,2); assert.equal(activityState.events[1].text,'One\nTwo');
  assert.equal(activityState.feed.children[1].tagName,'details'); // messages start collapsed
  assert.equal(activityState.feed.children[1].open,false);
  activityState.feed.children[1].open=true; activityState.feed.children[1].ontoggle();
  assert.equal(activityState.feed.scrollTop,600);
  activityState.feed.scrollTop=100; activityState.feed.onscroll();
  assert.equal(activityState.follow,false);
  batches.push(batch([['edit','Edit app.py']],{offset:24})); await timer();
  assert.equal(activityState.feed.children[1].open,true);
  assert.equal(activityState.feed.scrollTop,100); assert.match(requests.at(-1),/after=12&source=/);
  activityState.feed.scrollTop=500; activityState.feed.onscroll();
  batches.push(batch([['test','pytest']],{offset:32})); await timer();
  assert.equal(activityState.feed.scrollTop,600);
  batches.push(batch([['read','Read next.py']],{offset:10,reset:true,source:'worker-2.log:2'})); await timer();
  assert.equal(activityState.events.length,1); assert.equal(activityView({id:'a'}),root);
  const before=requests.length;
  document.hidden=true; await timer(); assert.equal(requests.length,before); document.hidden=false;
  tab='diff'; await timer(); assert.equal(requests.length,before); tab='activity';
  let resolve; pending=new Promise(r=>resolve=r); const flight=timer();
  await timer(); assert.equal(requests.length,before+1); // no overlapping requests
  selected='b'; batches.push(batch([['message','New task']])); pending=null;
  activityView({id:'b'}); await Promise.resolve(); await Promise.resolve();
  resolve(batch([['error','Old task']])); await flight;
  assert.equal(activityState.id,'b'); assert.equal(activityState.events[0].text,'New task');
  detail.running=false; batches.push(batch([['message','Final output']],{running:false})); await timer();
  assert.match(activityState.events.at(-1).text,/Final output/);
  const done=requests.length; await timer(); assert.equal(requests.length,done);
})().catch(e=>{console.error(e);process.exitCode=1;});
'''
    result = subprocess.run(["node", "-"], input=script, text=True, capture_output=True, encoding="utf-8", **HIDDEN)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("script", ["detail.js", "tasks.js"])
def test_activity_scripts_parse(script):
    result = subprocess.run(["node", "--check", str(DETAIL.with_name(script))], capture_output=True, text=True, **HIDDEN)
    assert result.returncode == 0, result.stderr
