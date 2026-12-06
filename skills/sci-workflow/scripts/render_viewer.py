"""Render an offline, text-safe analysis browser with windowed source snapshots and Tier 1/2/3 perf dashboard."""
import argparse
import base64
import json
import os
from pathlib import Path
import tempfile

from analysis_io import inspect_source, load_analysis, source_path

IMAGE_MIMES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
}

REQUIRED_LIST_KEYS = (
    "evidence", "sources", "nodes", "edges", "data_objects", "claims",
    "runs", "metrics", "experiments", "gaps",
)


def _validate_render_input(data):
    if not isinstance(data, dict) or data.get("schema_version") != "1.0":
        raise ValueError("Expected analysis schema version 1.0")
    if not isinstance(data.get("project"), dict) or not data["project"].get("name"):
        raise ValueError("Missing valid project metadata")
    for key in REQUIRED_LIST_KEYS:
        if not isinstance(data.get(key), list):
            raise ValueError(f"Expected list for top-level field: {key}")


def _embed_canvas_image(canvas, asset_root, max_bytes=5_000_000):
    if not canvas or not asset_root:
        return None
    rel_path = canvas.get("image_path")
    if not rel_path:
        return None
    try:
        resolved = source_path(asset_root, rel_path)
        mime = IMAGE_MIMES.get(resolved.suffix.lower())
        if not mime or not resolved.is_file() or resolved.stat().st_size > max_bytes:
            return {"state": "unavailable", "error": f"Unsupported or oversized image: {rel_path}"}
        encoded = base64.b64encode(resolved.read_bytes()).decode("ascii")
        return {"state": "embedded", "data_uri": f"data:{mime};base64,{encoded}"}
    except (OSError, ValueError) as exc:
        return {"state": "unavailable", "error": str(exc)}


def render(data, source_root=None, context_lines=4, asset_root=None):
    _validate_render_input(data)
    snapshots = {}
    if source_root:
        for source in data["sources"]:
            try:
                inspected = inspect_source(source_root, source)
                lines = inspected["lines"]
                start = max(1, source["start_line"] - context_lines)
                end = min(len(lines), source["end_line"] + context_lines)
                snippet_lines = [] if inspected["state"] == "stale" else lines[start - 1:end]
                snapshots[source["id"]] = {
                    "state": inspected["state"],
                    "encoding": inspected["encoding"],
                    "actual_sha256": inspected["actual_sha256"],
                    "line_ending_mismatch": inspected["line_ending_mismatch"],
                    "snippet_start": start,
                    "snippet_lines": snippet_lines,
                }
            except (OSError, ValueError, UnicodeError) as exc:
                snapshots[source["id"]] = {"state": "unavailable", "error": str(exc)}
    canvas_asset = _embed_canvas_image(data.get("visual_canvas"), asset_root or source_root)
    payload = json.dumps(
        {"analysis": data, "snapshots": snapshots, "canvas_asset": canvas_asset},
        ensure_ascii=True, allow_nan=False,
    )
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return TEMPLATE.replace("__PAYLOAD__", payload)


TEMPLATE = r'''<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>科学计算分析查看器</title>
<style>
:root{color-scheme:light;font-family:system-ui,"Microsoft YaHei",sans-serif;color:#203042;background:#f2f5f8}
*{box-sizing:border-box}body{margin:0}header{padding:22px 28px;background:#132d46;color:#fff}h1{margin:0 0 8px;font-size:23px}p{line-height:1.6}
main{display:grid;grid-template-columns:minmax(340px,48%) minmax(0,52%);gap:18px;padding:20px}section{background:white;border-radius:10px;padding:18px;min-width:0}
button,select{font:inherit;padding:8px;border:1px solid #c7d5df;border-radius:5px;background:#fff;color:#203042}button{cursor:pointer}button:hover{background:#e8f3fc}
.item{display:block;width:100%;text-align:left;margin:7px 0;overflow-wrap:anywhere}.muted{color:#526579;font-size:13px}.tag{display:inline-block;font-size:12px;margin:0 6px 6px 0;background:#edf3f8;padding:3px 7px;border-radius:4px}
.tag-ok{background:#e3f5e8;color:#1d6336}.tag-warn{background:#fff1df;color:#8a4b0f}
pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:13px;background:#f4f7fa;padding:12px;line-height:1.65;border-radius:6px}code{display:block;font-family:Consolas,monospace}.line{display:block}.highlight{background:#ffedaa;color:#242424}
svg{display:block;width:100%;min-height:80px;background:#f7fafc;border-radius:6px}svg text{font:12px system-ui;pointer-events:none}svg g{cursor:pointer}
.node-physical{fill:#eef6ec;stroke:#4f8a5b}.node-algorithm{fill:#f3effa;stroke:#7859a8}.node-code{fill:#e8f2fb;stroke:#467eb3}.node-stage{fill:#fff4e5;stroke:#c47a27}.node-data{fill:#eaf7f6;stroke:#2f8c8a}
.legend{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0 12px;font-size:12px;color:#3d5063}.warning{color:#92451b}
.tier-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:10px;margin:10px 0 14px}
.card{border:1px solid #d9e3ec;border-radius:8px;padding:10px 12px;background:#fafcfe}.card h4{margin:0 0 4px;font-size:13px}.card .big{font-size:18px;font-weight:600;color:#132d46}
.bar-row{margin:8px 0}.bar-label{display:flex;justify-content:space-between;font-size:12px;margin-bottom:3px;gap:8px}.bar-track{height:10px;background:#e6eef5;border-radius:5px;overflow:hidden}.bar-fill{height:100%;border-radius:5px}
.fill-compute{background:#2d6ca2}.fill-transfer{background:#d9822b}.fill-cache{background:#2f8c8a}.fill-hw{background:#6b5ca5}
.perf-block{border-top:1px solid #e6edf3;padding-top:12px;margin-top:14px}
.trace-card{border:1px solid #d5e2ee;border-left:4px solid #2d6ca2;border-radius:6px;padding:10px 12px;margin:8px 0;background:#fbfdff;cursor:pointer}.trace-card:hover{background:#f0f7fd}
.canvas-wrap{position:relative;display:inline-block;width:100%;border:1px solid #d5e2ee;border-radius:8px;overflow:hidden;background:#f7fafc;margin:8px 0 14px}.canvas-wrap img{display:block;width:100%;height:auto}
.hotspot{position:absolute;border:2px solid rgba(30,90,150,0.85);background:rgba(45,108,162,0.16);border-radius:4px;cursor:pointer;padding:0;transition:background .15s}.hotspot:hover{background:rgba(45,108,162,0.34)}.hotspot span{position:absolute;top:2px;left:4px;font-size:11px;background:rgba(19,45,70,0.82);color:#fff;padding:1px 5px;border-radius:3px}
#detail{position:sticky;top:12px;max-height:92vh;overflow:auto}h2{font-size:18px;margin-top:22px}h3{font-size:15px;margin-top:16px}details{margin-top:12px}summary{cursor:pointer;color:#145b9c;font-size:13px}
@media(max-width:900px){main{grid-template-columns:1fr}#detail{position:static;max-height:none}}
</style>
<header><h1 id="title"></h1><div id="summary"></div><div id="project-badges" style="margin-top:8px"></div></header>
<main><section><p class="muted">observed：证据直接支持 · inferred：有依据推断 · unconfirmed：待确认。代码事实不等于运行事实。</p>
<div class="legend"><span class="tag">physical 物理</span><span class="tag">algorithm 算法</span><span class="tag">code 代码</span><span class="tag">stage 阶段</span><span class="tag">data 数据</span><span class="tag">实线粗=observed_call</span><span class="tag">虚线=静态/推断</span><span class="tag">点线=数据读写</span></div>
<div id="visual-canvas"></div>
<label>视图 <select id="filter"><option value="all">全部节点</option><option value="physical">科学背景</option><option value="algorithm">数值算法</option><option value="code">代码结构</option><option value="stage">执行阶段</option><option value="data">数据对象</option></select></label>
<div id="graph"></div><div id="list"></div>
<h2>关系</h2><div id="edges"></div>
<h2>性能剖析与分级探测（Tier 1 / 2 / 3）</h2><div id="perf-dashboard"></div>
<h2>运行与测量清单</h2><div id="runs"></div>
<h2>结论与优化实验（Perf ↔ 优化文件）</h2><div id="claims"></div>
<h2>缺失项</h2><div id="gaps"></div></section>
<section id="detail"><h2>选择节点、关系或性能记录</h2><p>查看说明、证据、源码片段、分层性能指标及 Perf↔优化文件溯源关系。</p></section></main>
<script type="application/json" id="payload">__PAYLOAD__</script>
<script>
const {analysis:a,snapshots,canvas_asset}=JSON.parse(document.getElementById('payload').textContent);
const $=id=>document.getElementById(id);
const append=(parent,tag,text,cls)=>{const el=document.createElement(tag);if(text!==undefined)el.textContent=text;if(cls)el.className=cls;parent.append(el);return el};
const entities=[...a.nodes,...a.data_objects], byId=new Map(entities.map(x=>[x.id,x]));
const runsById=new Map(a.runs.map(x=>[x.id,x]));
const sources=new Map(a.sources.map(x=>[x.id,x])), evidence=new Map(a.evidence.map(x=>[x.id,x]));
$('title').textContent=a.project.name;
$('summary').textContent=`源码版本：${a.project.source_revision||'未确认'} · ${a.nodes.length} 个节点 · ${a.data_objects.length} 个数据对象 · ${a.runs.length} 次运行 · ${a.metrics.length} 项指标 · ${a.gaps.length} 项缺失`;
const badges=$('project-badges');
if(a.project.native_baseline){append(badges,'span',`native 基线: ${a.project.native_baseline.workspace_path} (${a.project.native_baseline.immutable?'只读保护':'可变'})`,'tag tag-ok');}
if(a.project.problem_rules_doc){append(badges,'span',`赛题规则: ${a.project.problem_rules_doc}`,'tag');}
if(a.project.competition_profile){
 const cp=a.project.competition_profile;
 const parts=[cp.series,cp.task_type,cp.power_limit_watts?`可选功耗上限 ${cp.power_limit_watts}W`:null].filter(Boolean);
 if(parts.length)append(badges,'span',parts.join(' · '),'tag');
}
function button(parent,label,action){const b=append(parent,'button',label,'item');b.onclick=action;return b;}
function truncate(text,limit){return text.length>limit?text.slice(0,limit-1)+'…':text;}
function inferTier(m){
 const ext=m.extensions||{};
 if(ext.perf_tier)return ext.perf_tier;
 const n=(m.name||'').toLowerCase();
 if(['compute','data_transfer','communication','io','wall_time'].includes(ext.perf_category)||/(wall_time|compute|transfer|memcpy|comm|io_time)/.test(n))return 'tier1';
 if(['cache','hw_event','sw_event','bandwidth'].includes(ext.perf_category)||/(cache|l1|llc|tlb|ipc|cycle|instr|branch|fault|switch|migrat|bandwidth)/.test(n))return 'tier2';
 return 'tier3';
}
function inferCategory(m){
 const ext=m.extensions||{};
 if(ext.perf_category)return ext.perf_category;
 const n=(m.name||'').toLowerCase();
 if(/(transfer|memcpy|h2d|d2h|comm|mpi|io)/.test(n))return 'data_transfer';
 if(/(compute|kernel|solve|wall_time)/.test(n))return 'compute';
 if(/(cache|l1|llc|tlb)/.test(n))return 'cache';
 if(/(fault|switch|migrat|task-clock)/.test(n))return 'sw_event';
 return 'hw_event';
}
function showSource(ref,parent){
 const source=sources.get(ref);if(!source){append(parent,'p',`缺失源码引用：${ref}`,'warning');return;}
 const snap=snapshots[ref];const state=snap?.state||'not embedded';
 append(parent,'h3',`${source.path}:${source.start_line}–${source.end_line}`);
 append(parent,'p',`快照状态：${state}${snap?.encoding?` · 编码：${snap.encoding}`:''} · SHA-256：${source.sha256||'未记录'}`,'muted');
 if(state==='stale'){
  const msg=snap?.line_ending_mismatch?'源码哈希不一致（仅 CRLF/LF 换行符差异），原行号映射已标记过期。请统一换行符或重新核对。':'源码已变化，原行号映射过期。请重新分析后定位。';
  append(parent,'p',msg,'warning');return;
 }
 if(!snap?.snippet_lines?.length){append(parent,'p',snap?.error||'未嵌入源码；请使用 --source-root 重新生成。','warning');return;}
 if(state==='unverified')append(parent,'p','未记录预期 hash，以下为未验证定位。','warning');
 const pre=append(parent,'pre');
 const startLine=snap.snippet_start||1;
 snap.snippet_lines.forEach((content,idx)=>{
  const ln=startLine+idx;
  const line=append(pre,'code',`${String(ln).padStart(5)}  ${content}`,'line');
  if(ln>=source.start_line&&ln<=source.end_line)line.classList.add('highlight');
 });
}
function show(item){
 const d=$('detail');d.replaceChildren();append(d,'h2',item.label||item.name||item.text||item.change||item.id);
 const meta=[];
 if(item.kind)meta.push(`类型: ${item.kind}`);
 if(item.status)meta.push(`状态: ${item.status}`);
 if(item.version_role)meta.push(`版本角色: ${item.version_role}`);
 if(item.run_track)meta.push(`运行轨道: ${item.run_track==='clean_benchmark'?'纯净基准':'剖析采样'}`);
 if(item.relation)meta.push(`关系: ${item.relation}`);
 if(item.quality)meta.push(`质量: ${item.quality}`);
 if(item.extensions?.perf_tier)meta.push(`探测档次: ${item.extensions.perf_tier}`);
 if(item.extensions?.perf_category)meta.push(`分类: ${item.extensions.perf_category}`);
 if(item.correctness)meta.push(`正确性: ${item.correctness}`);
 if(item.outcome)meta.push(`结论: ${item.outcome}`);
 if(item.user_decision)meta.push(`用户决策: ${item.user_decision}`);
 if(item.run_id)meta.push(`运行: ${item.run_id}`);
 if(meta.length){const bar=append(d,'div');meta.forEach(m=>append(bar,'span',m,'tag'));}
 if(item.description||item.meaning||item.notes)append(d,'p',item.description||item.meaning||item.notes);
 if(item.value!==undefined)append(d,'p',`数值：${item.value} ${item.unit||''}（方法：${item.method||'-'}，范围：${item.scope||'-'}）`);
 if(item.perf_artifacts?.length){append(d,'h3','关联 Perf 剖析产物');item.perf_artifacts.forEach(p=>append(d,'p',p,'muted'));}
 if(item.perf_profile_refs?.length){append(d,'h3','触发/验证 Perf 文件');item.perf_profile_refs.forEach(p=>append(d,'p',p,'muted'));}
 if(item.optimization_files?.length){append(d,'h3','关联优化文件 / 补丁');item.optimization_files.forEach(p=>append(d,'p',p,'muted'));}
 if(item.evidence_ids?.length){append(d,'h3','证据');for(const id of item.evidence_ids){const ev=evidence.get(id);append(d,'pre',ev?`${ev.id} [${ev.kind}] ${ev.locator}\n范围：${ev.scope}${ev.run_id?`\n运行：${ev.run_id}`:''}`:`缺失证据 ${id}`);}}
 const refs=item.source_refs||[];for(const ref of refs)showSource(ref,d);
 for(const id of item.evidence_ids||[]){const ev=evidence.get(id);if(ev?.source_ref&&!refs.includes(ev.source_ref))showSource(ev.source_ref,d);}
 if(item.from){append(d,'h3','关联对象');for(const id of [item.from,item.to]){const node=byId.get(id);if(node)button(d,node.label,()=>show(node));}}
 const raw=append(d,'details');append(raw,'summary','查看完整原始 JSON');append(raw,'pre',JSON.stringify(item,null,2));
}
function svgEl(tag,attrs){const el=document.createElementNS('http://www.w3.org/2000/svg',tag);for(const [k,v]of Object.entries(attrs))el.setAttribute(k,v);return el;}
function edgeStyle(edge){
 if(edge.relation==='observed_call')return {stroke:'#1e5a96',width:'2.2',dash:''};
 if(['reads','writes','updates','communicates'].includes(edge.relation))return {stroke:'#2f8c8a',width:'1.5',dash:'2 3'};
 return {stroke:'#69839a',width:'1.4',dash:edge.status==='observed'?'':'5 4'};
}
function draw(items){
 const host=$('graph');host.replaceChildren();if(!items.length){append(host,'p','当前视图没有节点。','muted');return;}
 if(items.length>60){append(host,'p','节点较多（>60），请使用下方可点击列表或按视图筛选。','muted');return;}
 const height=items.length*58+24,svg=svgEl('svg',{viewBox:`0 0 640 ${height}`,role:'img','aria-label':'节点与关系图，节点亦可通过下方按钮选择'});host.append(svg);
 const positions=new Map(items.map((x,i)=>[x.id,{x:24,y:18+i*58}]));
 const defs=svgEl('defs',{}),marker=svgEl('marker',{id:'arrow',viewBox:'0 0 10 10',refX:9,refY:5,markerWidth:5,markerHeight:5,orient:'auto-start-reverse'});
 marker.append(svgEl('path',{d:'M 0 0 L 10 5 L 0 10 z',fill:'#506b85'}));defs.append(marker);svg.append(defs);
 let edgeIndex=0;
 for(const edge of a.edges){
  const p=positions.get(edge.from),q=positions.get(edge.to);if(!p||!q)continue;
  const style=edgeStyle(edge);
  const ctrlX=480+(edgeIndex%6)*24;edgeIndex++;
  const path=svgEl('path',{d:`M 444 ${p.y+18} C ${ctrlX} ${p.y+18} ${ctrlX} ${q.y+18} 444 ${q.y+18}`,fill:'none',stroke:style.stroke,'stroke-width':style.width,'stroke-dasharray':style.dash,'marker-end':'url(#arrow)'});
  const title=svgEl('title',{});title.textContent=`${edge.relation} · ${edge.status}`;path.append(title);path.style.cursor='pointer';path.onclick=()=>show(edge);svg.append(path);
 }
 for(const item of items){
  const p=positions.get(item.id),kind=item.kind||'data',g=svgEl('g',{});
  g.append(svgEl('rect',{x:p.x,y:p.y,width:420,height:36,rx:kind==='data'?14:5,class:`node-${kind}`}));
  const t=svgEl('text',{x:p.x+10,y:p.y+23});t.textContent=`${kind} · ${truncate(item.label,26)} · ${item.status}`;
  g.append(t);g.onclick=()=>show(item);svg.append(g);
 }
}
function renderPerfDashboard(){
 const host=$('perf-dashboard');host.replaceChildren();
 const byTier={tier1:[],tier2:[],tier3:[]};
 a.metrics.forEach(m=>{const t=inferTier(m);(byTier[t]||byTier.tier3).push(m);});
 const grid=append(host,'div',undefined,'tier-grid');
 [['tier1','一档：计算与搬运时间'],['tier2','二档：软硬件与缓存命中'],['tier3','三档：全量探测']].forEach(([key,title])=>{
  const c=append(grid,'div',undefined,'card');append(c,'h4',title);
  append(c,'div',byTier[key].length?`${byTier[key].length} 项指标`:'未采集','big');
  append(c,'span',byTier[key].length?'已入库':'待采集',byTier[key].length?'tag tag-ok':'tag tag-warn');
 });
 if(!a.metrics.length){append(host,'p','当前尚无实测或估算的性能探测数据。请按分级指南采集并使用 ingest_perf.py 导入。','muted');return;}

 if(byTier.tier1.length){
  const blk=append(host,'div',undefined,'perf-block');
  append(blk,'h3','一档视图：计算 vs 数据搬运 / 通信耗时');
  const maxVal=Math.max(...byTier.tier1.map(m=>Math.abs(m.value)||0),1e-9);
  byTier.tier1.forEach(m=>{
   const cat=inferCategory(m);const run=runsById.get(m.run_id);const role=run?.version_role?` [${run.version_role}]`:'';
   const row=append(blk,'div',undefined,'bar-row');row.style.cursor='pointer';row.onclick=()=>show(m);
   const lbl=append(row,'div',undefined,'bar-label');
   append(lbl,'span',`${m.run_id||'static'}${role} · ${m.name} (${cat})`);
   append(lbl,'span',`${m.value} ${m.unit} [${m.quality}]`);
   const track=append(row,'div',undefined,'bar-track');
   const fill=append(track,'div',undefined,`bar-fill ${cat==='compute'?'fill-compute':'fill-transfer'}`);
   fill.style.width=`${Math.max(3,Math.min(100,(Math.abs(m.value)/maxVal)*100))}%`;
  });
 }

 if(byTier.tier2.length){
  const blk=append(host,'div',undefined,'perf-block');
  append(blk,'h3','二档视图：缓存命中率与软/硬件事件');
  const pctMetrics=byTier.tier2.filter(m=>m.unit==='%'&&m.value>=0&&m.value<=100);
  const otherT2=byTier.tier2.filter(m=>!(m.unit==='%'&&m.value>=0&&m.value<=100));
  pctMetrics.forEach(m=>{
   const row=append(blk,'div',undefined,'bar-row');row.style.cursor='pointer';row.onclick=()=>show(m);
   const lbl=append(row,'div',undefined,'bar-label');
   append(lbl,'span',`${m.run_id||'static'} · ${m.name}`);
   append(lbl,'span',`${m.value}% [${m.quality}]`);
   const track=append(row,'div',undefined,'bar-track');
   const fill=append(track,'div',undefined,`bar-fill ${inferCategory(m)==='cache'?'fill-cache':'fill-hw'}`);
   fill.style.width=`${Math.max(2,Math.min(100,m.value))}%`;
  });
  if(otherT2.length){
   const cards=append(blk,'div',undefined,'tier-grid');
   otherT2.forEach(m=>{
    const c=append(cards,'div',undefined,'card');c.style.cursor='pointer';c.onclick=()=>show(m);
    append(c,'h4',`${m.name} (${inferCategory(m)})`);
    append(c,'div',`${m.value} ${m.unit}`,'big');
    append(c,'span',`${m.run_id||'static'} · ${m.quality}`,'muted');
   });
  }
 }

 if(byTier.tier3.length){
  const blk=append(host,'div',undefined,'perf-block');
  append(blk,'h3','三档视图：全量探测与细粒度指标');
  byTier.tier3.forEach(m=>button(blk,`${m.run_id||'static'} · ${m.name}: ${m.value} ${m.unit} [${m.quality}]`,()=>show(m)));
 }
}
function renderVisualCanvas(){
 const host=$('visual-canvas');host.replaceChildren();
 const vc=a.visual_canvas;if(!vc)return;
 append(host,'h2','物理/流程主体图热区画布');
 if(vc.caption)append(host,'p',vc.caption,'muted');
 if(!canvas_asset||canvas_asset.state!=='embedded'){
  append(host,'p',canvas_asset?.error||`主体图 ${vc.image_path} 未嵌入（请传入 --asset-root 或 --source-root）。`,'warning');return;
 }
 const wrap=append(host,'div',undefined,'canvas-wrap');
 const img=append(wrap,'img');img.src=canvas_asset.data_uri;img.alt=vc.caption||vc.image_path;
 for(const hs of vc.hotspots||[]){
  const btn=append(wrap,'button',undefined,'hotspot');
  btn.style.left=`${hs.x*100}%`;btn.style.top=`${hs.y*100}%`;
  btn.style.width=`${hs.w*100}%`;btn.style.height=`${hs.h*100}%`;
  btn.title=hs.label;append(btn,'span',hs.label);
  btn.onclick=()=>{const target=byId.get(hs.target_id);if(target)show(target);};
 }
}
function refresh(){const filter=$('filter').value;const items=entities.filter(x=>filter==='all'||(x.kind||'data')===filter);$('list').replaceChildren();draw(items);for(const item of items)button($('list'),`${item.label} [${item.kind||'data'} / ${item.status}]`,()=>show(item));
 $('edges').replaceChildren();const ids=new Set(items.map(x=>x.id));for(const edge of a.edges.filter(x=>filter==='all'||ids.has(x.from)||ids.has(x.to)))button($('edges'),`${byId.get(edge.from)?.label||edge.from} → ${byId.get(edge.to)?.label||edge.to} · ${edge.relation} [${edge.status}]`,()=>show(edge));}
$('filter').onchange=refresh;renderVisualCanvas();refresh();renderPerfDashboard();
for(const run of a.runs){
 const pc=run.parallel_config;
 const pTxt=pc?` · ${pc.nodes||1}N/${pc.mpi_ranks||1}R/${pc.omp_threads||1}T${pc.gpus?`/${pc.gpus}GPU`:''}`:'';
 const trk=run.run_track?` · ${run.run_track==='clean_benchmark'?'纯净基准':'剖析采样'}`:'';
 const pw=run.power_measurement;
 const limit=a.project.competition_profile?.power_limit_watts;
 const pwTxt=pw?.peak_w!==undefined?` · peak=${pw.peak_w}W${limit?(pw.peak_w>limit?' [超功耗!]':' [合规]'):''}`:'';
 button($('runs'),`${run.id}${run.version_role?` [${run.version_role}]`:''}${trk} · ${run.status} · correctness=${run.correctness}${pTxt}${pwTxt}${run.perf_artifacts?.length?` · perf:${run.perf_artifacts.length}`:''}`,()=>show(run));
}
for(const metric of a.metrics)button($('runs'),`[${inferTier(metric)}] ${metric.name}: ${metric.value} ${metric.unit} (${metric.run_id||'static'} / ${metric.quality})`,()=>show(metric));
for(const claim of a.claims)button($('claims'),`${claim.text} [${claim.status}]`,()=>show(claim));
function wallTimeOf(runIds){
 const vals=a.metrics.filter(m=>m.name==='wall_time'&&m.quality==='measured'&&runIds.includes(m.run_id)).map(m=>m.value).filter(v=>v>0);
 return vals.length?vals.reduce((s,v)=>s+v,0)/vals.length:null;
}
for(const exp of a.experiments){
 const card=append($('claims'),'div',undefined,'trace-card');card.onclick=()=>show(exp);
 const bt=wallTimeOf(exp.baseline_run_ids||[]), ct=wallTimeOf(exp.candidate_run_ids||[]);
 const speedup=(bt&&ct)?` · 加速比 ${(bt/ct).toFixed(2)}x`:'';
 const dec=exp.user_decision?` · ${exp.user_decision==='accepted'?'已接受':exp.user_decision==='rejected'?'已拒绝':'待确认'}`:'';
 append(card,'strong',`${exp.id} · ${exp.change} [${exp.outcome} / correctness=${exp.correctness}${speedup}${dec}]`);
 append(card,'div',`基线: ${exp.baseline_run_ids.join(', ')||'-'} → 候选: ${exp.candidate_run_ids.join(', ')||'-'}`,'muted');
 if(exp.perf_profile_refs?.length)append(card,'div',`Perf 依据: ${exp.perf_profile_refs.join(' ; ')}`,'muted');
 if(exp.optimization_files?.length)append(card,'div',`优化文件: ${exp.optimization_files.join(' ; ')}`,'muted');
}
for(const gap of a.gaps)button($('gaps'),`${gap.stage}: ${gap.description}`,()=>show(gap));
if(!a.runs.length&&!a.metrics.length)append($('runs'),'p','尚无运行与测量记录。','muted');
</script></html>'''


def write_html(output, content, overwrite=False):
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    if not overwrite:
        with output.open("x", encoding="utf-8", newline="\n") as target:
            target.write(content)
        return output.resolve()
    fd, tmp_name = tempfile.mkstemp(prefix=".report-", suffix=".tmp", dir=output.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as target:
            target.write(content)
        os.replace(tmp_path, output)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return output.resolve()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("analysis", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source-root", type=Path)
    parser.add_argument("--asset-root", type=Path, help="Optional root directory for visual_canvas image (defaults to --source-root)")
    parser.add_argument("--overwrite", action="store_true", help="Atomically replace an existing output HTML file")
    args = parser.parse_args()
    try:
        data = load_analysis(args.analysis)
        content = render(data, args.source_root, asset_root=args.asset_root)
        print(write_html(args.output, content, overwrite=args.overwrite))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"Render failed: {exc}\n")


if __name__ == "__main__":
    main()
