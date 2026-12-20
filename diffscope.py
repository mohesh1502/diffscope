#!/usr/bin/env python3
"""Turn Git numstat metadata into a private, interactive review queue."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import signal
import subprocess
import threading
import sys
import unicodedata

CODE = {'py','js','jsx','ts','tsx','mjs','cjs','go','java','kt','rs','rb','php','cs','cpp','c','h','swift'}
MAX_BYTES = 4 * 1024 * 1024
MAX_FILES = 5000
DEMO = (b'87\t23\tsrc/billing/invoice.ts\0'
        b'56\t12\tsrc/billing/receipt.ts\0'
        b'39\t2\ttests/billing/receipt.test.ts\0'
        b'18\t7\tui/Checkout.tsx\0'
        b'3\t0\t\0docs/service.md\0docs/billing.md\0'
        b'-\t-\tui/assets/card.png\0')


def display(path):
    """Show control bytes and directional formatting explicitly in every output."""
    if not path:
        raise ValueError('Missing path')
    result = []
    for char in path.decode('utf-8', 'surrogateescape'):
        if char == '\\':
            result.append('\\\\')
        elif unicodedata.category(char) in {'Cc', 'Cf', 'Cs', 'Zl', 'Zp'}:
            result.append(ascii(char)[1:-1])
        else:
            result.append(char)
    return ''.join(result)


def parse(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError('Report exceeds 4 MiB. Narrow the comparison.')
    if raw and not raw.endswith(b'\0'):
        raise ValueError('Truncated Git output')
    parts = iter(raw.split(b'\0')[:-1])
    rows = []
    for record in parts:
        plus, minus, path = record.split(b'\t', 2)
        binary = plus == minus == b'-'
        if not binary and not (plus.isdigit() and minus.isdigit()):
            raise ValueError('Invalid line totals')
        previous = ''
        if not path:
            previous = display(next(parts, b''))
            path = next(parts, b'')
        rows.append(dict(path=display(path), previous=previous, binary=binary,
                         plus=0 if binary else int(plus), minus=0 if binary else int(minus)))
        if len(rows) > MAX_FILES:
            raise ValueError('More than 5,000 changed files. Narrow the comparison.')
    return rows


def classify(path):
    p = PurePosixPath(path)
    # Strip case-sensitive word boundaries before case folding. Preserve Contest,
    # Inspector and other ordinary stems that happen to contain test or spec.
    shorn = re.sub(r'^(?:Tests?|Specs?)(?=[A-Z0-9])|(?<=[a-zA-Z0-9])(?:Tests?|Specs?)$', '', p.stem)
    bare = re.sub(r'^(?:tests?|specs?)[_.-]|[_.-](?:tests?|specs?)$', '', shorn.casefold())
    directories = {part.casefold() for part in p.parts[:-1]}
    test = bare != p.stem.casefold() or bool({'test','tests','__tests__','spec','specs'} & directories)
    code = p.suffix[1:].casefold() in CODE
    return ('test' if test and code else 'code' if code else 'other'), bare


def report(rows, mode, private=False):
    tests = {base for role,base in map(classify, (r['path'] for r in rows if not r['binary'])) if role=='test'}
    files = []
    for n, source in enumerate(rows, 1):
        r = source.copy()
        role, base = classify(r['path'])
        r['kind'] = ('Binary' if r['binary'] else 'Test' if role=='test' else
                     'Test changed' if role=='code' and base in tests else
                     'Check tests' if role=='code' else 'Other')
        r['lines'] = r['plus'] + r['minus']
        if private:
            r['path'] = f'File {n:04}'
            r['previous'] = 'Renamed' if r['previous'] else ''
        files.append(r)
    files.sort(key=lambda r: (-r['lines'], r['path']))
    return dict(mode=mode, redacted=private, files=files,
                plus=sum(r['plus'] for r in files), minus=sum(r['minus'] for r in files),
                binary=sum(r['binary'] for r in files),
                check=sum(r['kind']=='Check tests' for r in files))


def bounded_read(command, env, timeout=30):
    """Retain at most MAX_BYTES + 1 bytes of output, including the overflow probe."""
    with subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, start_new_session=os.name=='posix') as child:
        expired = threading.Event()

        def terminate():
            # Keep an exited POSIX leader unreaped until its stdout closes.
            # A helper may still be holding the inherited write end.
            if child.returncode is None:
                try:
                    if os.name == 'posix':
                        os.killpg(child.pid, signal.SIGKILL)
                    else:
                        child.kill()
                except ProcessLookupError:
                    pass

        def expire():
            expired.set()
            terminate()

        timer = threading.Timer(timeout, expire)
        timer.daemon = True
        timer.start()
        try:
            output = child.stdout.read(MAX_BYTES+1)
            if len(output) > MAX_BYTES:
                raise ValueError('Report exceeds 4 MiB. Narrow the comparison.')
            status = child.wait()
            if expired.is_set():
                raise subprocess.TimeoutExpired(command, timeout)
            if status:
                raise subprocess.CalledProcessError(status, command)
            return output
        finally:
            timer.cancel()
            timer.join()
            terminate()
            child.wait()


def git_data(repo, staged=False, base=None):
    # Refuse implicit object downloads in partial clones. No checkout or index refresh.
    command = ['git','--no-lazy-fetch','--no-optional-locks','--no-pager',
               '-c','core.fsmonitor=false','-C',str(repo)]
    env = {k:v for k,v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_TERMINAL_PROMPT='0', GIT_ALLOW_PROTOCOL='')
    def read(*args):
        try:
            return bounded_read(command+list(args), env)
        except (OSError, subprocess.SubprocessError):
            raise ValueError('Git read failed. Check repository, revision, local objects and --no-lazy-fetch support.') from None
    if staged and base:
        raise ValueError('Choose staged or base mode.')
    extra = ['--cached'] if staged else []
    if base is not None:
        if not base or base.startswith('-'):
            raise ValueError('Invalid base revision')
        oid = read('rev-parse','--verify','--end-of-options',base+'^{commit}').strip()
        if not re.fullmatch(b'(?:[0-9a-f]{40}|[0-9a-f]{64})',oid):
            raise ValueError('Unable to resolve base commit')
        extra = [oid.decode('ascii')]
    return read('diff','--no-ext-diff','--no-textconv','--find-renames','-l150','--numstat','-z',*extra,'--')


def terminal(data):
    yield f"DIFFSCOPE   {data['mode']}   {len(data['files'])} files   +{data['plus']} -{data['minus']}   {data['binary']} binary"
    for r in data['files']:
        stats = 'binary' if r['binary'] else f"+{r['plus']} -{r['minus']}"
        old = r['previous']+' → ' if r['previous'] else ''
        yield f"{stats:>13}  {r['kind']:<13}  {old}{r['path']}"
    yield f"{data['check']} code files without a same-stem changed test. Check coverage separately."


def digest(s):
    return base64.b64encode(hashlib.sha256(s.encode()).digest()).decode()


def html(data):
    payload = base64.b64encode(json.dumps(data, ensure_ascii=False).encode()).decode()
    policy = ("default-src 'none'; base-uri 'none'; form-action 'none'; object-src 'none'; "
              f"script-src 'sha256-{digest(JS)}'; style-src 'sha256-{digest(CSS)}'")
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta http-equiv="Content-Security-Policy" content="{policy}">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>Diffscope · Review queue</title><style>{CSS}</style></head>'
            f'<body data-snapshot="{payload}">{BODY}<script>{JS}</script></body></html>')


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--repo',type=Path,default=Path('.'))
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument('--demo', action='store_true', help='use a synthetic diff without opening a repository')
    mode.add_argument('--staged',action='store_true',help='review staged changes')
    mode.add_argument('--base',metavar='REV',help='compare current tracked worktree against a local commit')
    cli.add_argument('--redact',action='store_true',help='replace paths with file numbers')
    cli.add_argument('--json',action='store_true',help='emit machine-readable results')
    cli.add_argument('--html',type=Path,metavar='NEW.html',help='also create an offline report without overwriting files')
    args=cli.parse_args(argv)
    try:
        mode = 'Synthetic demo' if args.demo else 'Staged' if args.staged else 'Against base' if args.base is not None else 'Unstaged'
        data = report(parse(DEMO if args.demo else git_data(args.repo,args.staged,args.base)),mode,args.redact)
        if args.html:
            if args.html.suffix.lower() != '.html':
                raise ValueError('Output must be a new .html file')
            content=html(data)
            fd=os.open(args.html,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(fd,'w',encoding='utf-8',newline='') as f:
                f.write(content)
        print(json.dumps(data,ensure_ascii=False) if args.json else '\n'.join(terminal(data)))
        return 0
    except (OSError,ValueError) as exc:
        message = str(exc) if isinstance(exc,ValueError) else 'Cannot write report. Choose a new writable path.'
        print('diffscope:',message,file=sys.stderr)
        return 2


CSS = """
:root{--ink:#15352f;--muted:#506862;--bg:#f5f4ee;--accent:#b6f58d;--border:#d3dcd4;--teal:#127461;--rose:#b54129;--mono:ui-monospace,'DejaVu Sans Mono',monospace}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,sans-serif}
header,footer,.toolbar,.heading,.path,.totals,.brand,.item,.mini,.line{display:flex;align-items:center;gap:12px}
header,footer,.heading,.line{justify-content:space-between}
header,footer{padding:20px 0}main,header,footer{width:min(1080px,92%);margin:auto}
.brand{font-weight:820;letter-spacing:-.7px;font-size:21px}.brand svg{width:34px}
button,input,select{font:inherit;min-width:0;border:1px solid #586e64;color:inherit;background:#fff;border-radius:9px;padding:10px 14px}
button{cursor:pointer;font-weight:650}button:hover,.item:hover{background:#eff7e9}button:focus-visible,input:focus-visible,select:focus-visible{outline:3px solid #ad530e;outline-offset:3px}
button[aria-pressed=true],.dark{color:white;background:var(--ink);border-color:var(--ink)}
button.dark:hover{background:#225648}button:disabled{opacity:.5;cursor:default}
.card{padding:clamp(19px,3vw,36px);border-radius:19px;background:#123e36;color:white;display:grid;grid-template-columns:1.05fr 1fr;gap:32px;align-items:center}
.eyebrow,.id,.key,.indicator{font:600 12px/1.5 var(--mono);letter-spacing:1px;text-transform:uppercase}
.eyebrow{color:var(--accent)}h1,h2,p{margin:0}h1{font-size:clamp(35px,5vw,57px);font-weight:650;letter-spacing:-2px;line-height:1.16;margin:9px 0 14px}
h2{font-size:24px;letter-spacing:-.6px}
.totals{font:550 16px var(--mono);gap:18px;flex-wrap:wrap}.card .plus{color:var(--accent)}.card .minus{color:#ffb099}
.plus{color:var(--teal)}.minus{color:var(--rose)}
.report{background:#174c42;border:1px solid #3c695d;border-radius:14px;padding:20px;min-width:0}
.chart{width:100%;height:56px;display:block;margin:18px 0 12px}
.indicator{color:#d4e5da}
.key{letter-spacing:0;color:var(--muted)}
.kicker{font-size:13px;color:#d4e5da;overflow-wrap:anywhere}
.heading{margin:32px 0 18px}
progress{height:8px;width:100px;accent-color:var(--teal)}
.review{font-size:13px;color:var(--muted)}
.toolbar{gap:8px;flex-wrap:wrap;margin-bottom:14px;font-size:14px}
input{flex:1;min-width:140px}
.legend{font-size:13px;color:var(--muted);margin:8px 0 16px}
#queue{background:#fff;border:1px solid var(--border);border-radius:15px;overflow:hidden}
.item{padding:17px 20px;border-bottom:1px solid #e4e8e3;gap:17px}
.item:last-child{border-bottom:0}
.check{min-width:38px;width:38px;height:38px;border-radius:50%;padding:0;line-height:1;font-size:16px;color:#687e74}
.item.done{background:#f5f8f2}.done .file{text-decoration:line-through;color:var(--muted)}
.path{flex:1;min-width:0;display:block;font-family:var(--mono);font-size:14px;overflow-wrap:anywhere}
.old{font-size:12px;color:var(--muted);display:block}.file{font-weight:bold;display:block}
.badge{display:inline-block;background:#edf1ed;border-radius:5px;margin-top:5px;padding:2px 7px;color:#50645e;font:600 12px system-ui}
.test{background:#fff0d6;color:#874500}
.mini{flex:0 0 35%;justify-content:flex-end}
.mini svg{width:47%;min-width:0;height:14px}
.mini span{font:600 13px var(--mono);width:55px;text-align:right;overflow-wrap:anywhere}
.empty{padding:30px;text-align:center;color:var(--muted)}
.heading .mini{flex:0 1 auto;flex-wrap:wrap;justify-content:flex-start}
footer{border-top:1px solid var(--border);margin-top:24px;color:var(--muted);font-size:13px}
#reset{font-size:13px;background:transparent}
@media(max-width:740px){
.card{grid-template-columns:1fr;gap:20px}.report{padding:14px}.chart{height:32px;margin:10px 0}.totals{gap:10px;font-size:14px}
header{padding:14px 0}.brand{font-size:18px;gap:8px}.dark{font-size:13px;padding:10px}
.heading{align-items:flex-start;flex-wrap:wrap;margin-top:24px}
.toolbar{display:grid;grid-template-columns:1fr 1fr}.toolbar input,.toolbar select{grid-column:span 2;width:100%}
.toolbar button{font-size:13px;padding:11px 5px}
.item{display:grid;grid-template-columns:38px minmax(0,1fr);padding:14px;gap:12px}.mini{grid-column:2;justify-content:space-between}
.path{font-size:13px}.mini span{font-size:12px}footer{align-items:start;flex-wrap:wrap}progress{width:75px}
}
"""

BODY = """
<header>
<div class="brand"><svg viewBox="0 0 36 36" aria-hidden="true"><rect x="0" y="0" width="36" height="36" rx="10" fill="#15352f"/><path d="M9 23V13h6m6 0h6v10h-6M17 9l-2 18" stroke="#b6f58d" stroke-width="3" fill="none"/></svg>Diffscope</div>
<button class="dark" id="export">Save checklist ↓</button>
</header>
<main>
<section class="card">
<div>
<div class="eyebrow" id="mode"></div>
<h1 id="count"></h1>
<div class="totals"><span class="plus" id="plus"></span><span class="minus" id="minus"></span><span id="binary"></span></div>
</div>
<div class="report">
<div class="line"><span class="indicator">Change footprint</span><b id="share"></b></div>
<svg id="chart" class="chart" viewBox="0 0 480 56" preserveAspectRatio="none" role="img" aria-label="Added and removed lines by file"></svg>
<p class="kicker" id="lead"></p>
</div>
</section>
<div class="heading">
<h2>Review queue</h2>
<div class="mini review"><progress id="meter" aria-label="Files reviewed" value="0" max="1"></progress><div id="progress" role="status"></div></div>
</div>
<div class="toolbar">
<input type="search" id="query" placeholder="Find a file or folder" aria-label="Filter files">
<button id="untested" aria-pressed="false"></button>
<button id="remaining" aria-pressed="false">Unreviewed</button>
<select id="sort" aria-label="Order files"><option value="size">Largest change</option><option value="name">File path</option><option value="removed">Most deletions</option></select>
</div>
<div class="legend" id="legend">“Check tests” means no changed test shares the file’s base name. It cannot establish coverage.</div>
<section id="queue" aria-label="Changed files"></section>
</main>
<footer><div>Offline report · Progress lasts until you close or reload the page.<br>Save a checklist to keep your review state.</div><button id="reset">Clear filters</button></footer>
"""

JS = r"""
'use strict';
const $ = id=>document.getElementById(id);
const data=JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(document.body.dataset.snapshot),c=>c.charCodeAt(0))));
const files=data.files;
const done=new Set();
const num=n=>n.toLocaleString('en-US');
const element=(tag,cls='',text='')=>{const e=document.createElement(tag);e.className=cls;e.textContent=text;return e};
const svg=(tag,atts)=>{const e=document.createElementNS('http://www.w3.org/2000/svg',tag);for(const k in atts)e.setAttribute(k,atts[k]);return e};
const total=data.plus+data.minus;
const peak=Math.max(1,...files.map(f=>f.lines));
const bars=f=>{const view=svg('svg',{viewBox:'0 0 140 12',preserveAspectRatio:'none','aria-hidden':'true'});
 view.append(svg('rect',{width:140,height:12,rx:3,fill:'#eff1ee'}));
 const add=140*f.plus/peak;
 if(f.plus)view.append(svg('rect',{x:0,y:0,width:add,height:12,fill:'#13816e'}));
 if(f.minus)view.append(svg('rect',{x:add,y:0,width:140*f.minus/peak,height:12,fill:'#dc7254'}));
 return view};
$('mode').textContent=data.mode+(data.redacted?' · Redacted':' · Local snapshot');
$('count').textContent=files.length===0?'No changes':num(files.length)+' file'+(files.length===1?'':'s')+' changed';
$('plus').textContent='+'+num(data.plus);
$('minus').textContent='−'+num(data.minus);
$('binary').textContent=num(data.binary)+' binary';
$('untested').textContent='Check tests ('+data.check+')';
$('share').textContent=num(total)+' lines';
$('lead').textContent=total?Math.round(files[0].lines/total*100)+'% of edited lines in '+files[0].path:files.length?'Only renames or binary files.':'Nothing to review here.';
let origin=0;
for(const f of files){
 if(!f.lines)continue;
 const width=f.lines/total*480;
 const bucket=svg('g',{}),title=svg('title',{});
 title.textContent=f.path+'  +'+f.plus+' −'+f.minus;
 bucket.append(title);
 const height=56*f.plus/f.lines;
 for(const [top,h,color] of [[0,height,'#b6f58d'],[height,56-height,'#ffab92']])
   if(h>0)bucket.append(svg('rect',{x:origin,y:top,width:width*.98,height:h,fill:color}));
 $('chart').append(bucket);origin+=width;
}
const on=id=>$(id).getAttribute('aria-pressed')==='true';
function render(focus){
 const search=$('query').value.trim().toLowerCase();
 const visible=files.filter(f=>(!on('remaining')||!done.has(f))&&(!on('untested')||f.kind==='Check tests')&&
        [f.path,f.previous].some(s=>s.toLowerCase().includes(search)));
 if($('sort').value==='name')visible.sort((a,b)=>a.path.localeCompare(b.path));
 if($('sort').value==='removed')visible.sort((a,b)=>b.minus-a.minus);
 const fragment=document.createDocumentFragment();
 $('meter').max=Math.max(files.length,1);$('meter').value=done.size;
 $('progress').textContent=done.size+' / '+files.length+' reviewed · '+visible.length+' shown';
 for(const [i,f] of visible.entries()){
  const row=element('article','item'+(done.has(f)?' done':''));
  const check=element('button','check',done.has(f)?'✓':'');
  check.setAttribute('aria-label','Reviewed '+f.path);
  check.setAttribute('aria-pressed',String(done.has(f)));
  check.onclick=()=>{done.has(f)?done.delete(f):done.add(f);render(i)};
  const path=element('div','path');
  if(f.previous)path.append(element('span','old',f.previous+' →'));
  path.append(element('span','file',f.path),element('span','badge'+(f.kind==='Check tests'?' test':''),f.kind));
  const stat=element('div','mini');
  if(f.binary)stat.append(element('div','key','No line count'));
  else stat.append(bars(f),element('span','plus','+'+num(f.plus)),element('span','minus','−'+num(f.minus)));
  row.append(check,path,stat);fragment.append(row);
 }
 if(!visible.length)fragment.append(element('div','empty',files.length?'No files match these filters.':'No tracked changes in this comparison.'));
 $('queue').replaceChildren(fragment);
 if(focus!==undefined){
  const buttons=$('queue').querySelectorAll('button');
  (buttons[Math.min(focus,buttons.length-1)]||$('reset')).focus({preventScroll:true});
 }
}
for(const id of ['untested','remaining'])$(id).onclick=()=>{$(id).setAttribute('aria-pressed',String(!on(id)));render()};
$('sort').onchange=$('query').oninput=()=>render();
$('reset').onclick=()=>{for(const id of ['untested','remaining'])$(id).setAttribute('aria-pressed','false');$('query').value='';$('sort').value='size';render()};
$('export').onclick=()=>{
 const rows=files.map(f=>'['+(done.has(f)?'x':' ')+'] '+f.path+(f.previous?' (from '+f.previous+')':'')+'   '+f.kind+(f.binary?'':'   +'+f.plus+' -'+f.minus));
 const url=URL.createObjectURL(new Blob(['DIFFSCOPE / '+data.mode+'\n'+rows.join('\n')+'\n'],{type:'text/plain;charset=utf-8'}));
 const a=element('a');a.href=url;a.download='diffscope-checklist.txt';document.body.append(a);
 try{a.click()}finally{a.remove();setTimeout(()=>URL.revokeObjectURL(url),30000)}
};
$('export').disabled=!files.length;
render();
"""
if __name__ == '__main__':
    sys.exit(main())
