"""Автономный просмотр замечаний на фрагментах платы, координаты KiCad в мм.

python pcb_gallery.py before.json --after after.json --out gallery.html
Входные массивы tracks, vias, pads и findings описаны ниже в FIELDS.
В HTML попадает геометрия всей платы. Храните отчёт вместе с проектом.
"""
import argparse
import base64
import hashlib
import json
from pathlib import Path


FIELDS = {
    "tracks": "net layer a b width mid",
    "vias": "net at diameter drill layers widths",
    "pads": "net ref num at size layers angle shape radius",
    "findings": "kind net layer at message severity",
}


def _pack(board):
    """Исключаем метаданные проекта и проверяем координаты до вывода."""
    data = {}
    for key, fields in FIELDS.items():
        names = fields.split()
        data[key] = []
        for i, obj in enumerate(board.get(key, [])):
            coords = ("a", "b") if key == "tracks" else ("at",)
            if key == "tracks" and obj.get("mid") is not None:
                coords += ("mid",)
            for field in coords:
                pt = obj.get(field)
                if (not isinstance(pt, (tuple, list)) or len(pt) != 2 or
                        not all(type(v) in (float, int) for v in pt)):
                    raise ValueError(f"{key}[{i}].{field} — нужны две координаты в мм")
            data[key].append({k: obj[k] for k in names if k in obj})
    if "nets" in board:
        names = ("mm", "segments", "vias", "bends", "missing_mm", "unchecked_mm")
        data["nets"] = {net: {key: st[key] for key in names if key in st}
                        for net, st in board["nets"].items()}
    return data


def render(before, after=None) -> str:
    """Рисуем SVG только для выбранного замечания. Данные не исполняются."""
    snapshots = [_pack(before)]
    if after is not None:
        snapshots.append(_pack(after))
    data = json.dumps(snapshots, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    data = data.replace("&", r"\u0026").replace("<", r"\u003c").replace(">", r"\u003e")
    digest = base64.b64encode(hashlib.sha256(JS.encode("utf-8")).digest()).decode("ascii")
    return HTML.replace("@HASH@", digest).replace("@SCRIPT@", JS).replace("@DATA@", data)


HTML = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'sha256-@HASH@'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Проверка разводки</title>
<style>
*{box-sizing:border-box}
body{margin:0 auto;padding:24px;max-width:1600px;color:#142838;background:#f4f6f7;font:15px/1.45 system-ui,sans-serif}
header,nav,.row,.tools{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
header,.row{justify-content:space-between}
h1,h2,p{margin:0}h1{font-size:23px}h2{font-size:20px;overflow-wrap:anywhere}
button,select,input{font:inherit;background:white;color:inherit;border:1px solid #bdc9ce;border-radius:6px;padding:7px 10px;max-width:100%}
button,select{cursor:pointer}button:disabled{opacity:.5;cursor:default}
button:hover:not(:disabled){background:#e2eee9}button[aria-pressed=true]{background:#125546!important;color:white}
main{display:grid;grid-template-columns:310px minmax(0,1fr);gap:18px;margin-top:18px}
aside,article{background:white;border:1px solid #dce3e6;border-radius:10px;min-width:0;padding:16px}
aside{display:flex;flex-direction:column;gap:8px}
input[type=search],aside select{width:100%}
small,footer,#count,#point,#ref{color:#4d6473;font-size:13px;font-variant-numeric:tabular-nums}
#list{overflow:auto;max-height:58vh;display:grid;gap:4px;padding-right:3px}
#list button{border-color:transparent;background:#f4f6f7;text-align:left;overflow-wrap:anywhere;font-size:13px}
#list button[aria-current=true]{border-color:#13644f;background:#e1f3eb}
#list b{display:block;font-size:14px}#msg{white-space:pre-wrap;overflow-wrap:anywhere;margin:12px 0}
#point{margin-top:5px}.tools{margin:14px 0}.tools label{display:flex;align-items:center;gap:6px}
svg{display:block;width:100%;background:#10242e;border-radius:6px}
#ref{min-height:28px;padding-top:5px;overflow-wrap:anywhere}
.legend{display:flex;flex-wrap:wrap;gap:16px;font-size:13px}
.legend span:before{content:"";display:inline-block;background:var(--ink);border-radius:3px;width:11px;height:11px;margin-right:6px}
footer{margin-top:12px}#empty{padding:24px}
@media(max-width:850px){main{grid-template-columns:1fr}#list{max-height:22vh}body{padding:10px}}
@media print{header nav,aside,.tools,article nav{display:none}main{display:block}svg{print-color-adjust:exact}}
</style></head>
<body>
<header><h1>Проверка разводки</h1><nav id="sources" aria-label="Список замечаний"></nav></header>
<main><aside>
<label for="inspect"><strong>Участки и цепи</strong></label>
<select id="inspect" aria-label="Выбрать цепь"></select>
<input type="search" id="query" placeholder="Поиск по цепи или тексту" aria-label="Поиск">
<select id="severity" aria-label="Важность"><option value="">Все замечания</option><option value="error">Ошибки</option><option value="review">Проверить вручную</option></select>
<select id="kind" aria-label="Тип замечания"></select>
<select id="level" aria-label="Слой замечания"></select>
<div id="count" aria-live="polite"></div><div id="list"></div></aside>
<article><p id="empty" hidden>Участков по выбранным условиям нет. Выберите цепь в списке.</p>
<div id="detail">
<div class="row"><h2 id="net"></h2><nav aria-label="Навигация">
<button id="prev" title="Предыдущее (←)">←</button><span id="index"></span>
<button id="next" title="Следующее (→)">→</button></nav></div>
<div id="point"></div><p id="msg"></p><small id="metrics"></small>
<div class="tools"><nav id="views" aria-label="Геометрия участка"></nav>
<label>Слой <select id="layer"></select></label>
<label>Поле <select id="span"><option>4</option><option selected>8</option><option>16</option><option>32</option></select> мм</label>
<label><input type="checkbox" id="labels"> Выводы</label></div>
<svg id="map" role="img" aria-label="Фрагмент платы на выбранном слое" viewBox="0 0 800 520"></svg>
<div id="ref">Наведите курсор на проводник или площадку.</div>
<div class="legend"><span style="--ink:#159a7b">Выбранная цепь</span><span style="--ink:#657e90">Другие цепи</span><span style="--ink:#eeba55">Переходное отверстие</span><span style="--ink:#ed625a">Точка проверки</span></div>
</div></article></main>
<footer>Координаты KiCad, мм. Вид сверху, ось Y направлена вниз. Площадки и переходные отверстия показаны схематично. Заливки и контур платы не показаны.</footer>
<noscript>Для просмотра нужен JavaScript.</noscript>
<script type="application/json" id="snapshots">@DATA@</script>
<script>@SCRIPT@</script></body></html>"""


JS = r"""
'use strict';
const $=id=>document.getElementById(id);
const boards=JSON.parse($('snapshots').textContent), svg=$('map');
const types=new Map(Object.entries({
  acute_angle:'Острый угол',critical_bend:'Критичный изгиб',staircase:'Лесенка',
  overlap:'Наложение',backtrack:'Обратный ход',intersection:'Пересечение',
  decap_far:'Расстояние до развязки',decap_side:'Развязка на другой стороне',
  decap_missing:'Уточнить развязку',crystal_link:'Связь с кварцем',crystal_far:'Расстояние до кварца',
  crystal_side:'Кварц на другой стороне',mech_position:'Положение',mech_height:'Высота',
  mech_edge:'Край платы',mech_keepout:'Запретная зона'
}));
const kindName=s=>types.get(s)||s||'';
const fmt=x=>Number(x).toLocaleString('ru-RU',{maximumFractionDigits:4});
const layers=new Set(),nets=new Set();
for(const b of boards){
  for(const p of [...b.tracks,...b.vias,...b.pads]) if(p.net) nets.add(p.net);
  for(const t of [...b.tracks,...b.findings]) if(t.layer) layers.add(t.layer);
  for(const p of b.pads) for(const l of p.layers||[]) if(l!=='*.Cu') layers.add(l);
}
if(!layers.size)layers.add('F.Cu');
let source=0, view=0, matches=[], selected=0, offset=-1;
const pageSize=50;
function button(where,caption,fn){
  const b=document.createElement('button');
  b.textContent=caption; b.onclick=fn; $(where).append(b); return b;
}
function options(id,values,all){
  const e=$(id),old=e.value;
  e.replaceChildren();
  if(all)e.add(new Option(all,''));
  for(const s of [...values].sort())e.add(new Option(id==='kind'?kindName(s):s,s));
  if(values.has(old))e.value=old;
}
function mark(id,i){
  Array.from($(id).children).forEach((el,j)=>el.setAttribute('aria-pressed',j===i));
}
function itemsFor(b){
  const net=$('inspect').value;
  if(!net)return b.findings;
  const points=[];
  for(const [items,kind] of [[b.pads,'Площадка'],[b.vias,'Переход'],[b.tracks,'Дорожка']]){
    for(const p of items)if(p.net===net){
      const layer=p.layer||p.layers?.find(s=>layers.has(s))||'';
      const at=p.at||p.mid||[(p.a[0]+p.b[0])/2,(p.a[1]+p.b[1])/2];
      const message=p.ref ? p.ref+'.'+p.num : (p.at ? 'Сверление ⌀'+fmt(p.drill)+' мм' :
        'Ширина '+fmt(p.width)+' мм');
      points.push({layer,at,net,message,kind,ref:p.ref?message:'',severity:'info'});
    }
  }
  return points;
}
function changeSource(i){
  source=view=i; mark('sources',i);
  const items=itemsFor(boards[i]);
  $('severity').hidden=!!$('inspect').value;
  for(const [id,key,label] of [['kind','kind','Все типы'],['level','layer','Все слои']]){
    options(id,new Set(items.map(f=>f[key]).filter(Boolean)),label);
  }
  filter();
}
function filter(){
  const q=$('query').value.toLowerCase().trim();
  const items=itemsFor(boards[source]);
  matches=items.filter(f=>
    (!$('kind').value||f.kind===$('kind').value)&&(!$('level').value||f.layer===$('level').value)&&
    (!$('severity').value||f.severity===$('severity').value)&&
    [f.net,f.message,f.kind,kindName(f.kind),f.layer].join(' ').toLowerCase().includes(q));
  $('count').textContent='Найдено '+matches.length+' из '+items.length;
  $('empty').hidden=!!matches.length; $('detail').hidden=!matches.length;
  $('list').replaceChildren(); offset=-1;
  if(matches.length)select(0);
}
function select(i){
  if(i<0||i>=matches.length)return;
  selected=i;
  const f=matches[i], first=Math.floor(i/pageSize)*pageSize;
  if(first!==offset){
    offset=first; $('list').replaceChildren();
    if(first)button('list','↑ Предыдущая группа',()=>select(first-1));
    matches.slice(first,first+pageSize).forEach((item,j)=>{
      const b=button('list','',()=>select(first+j));
      b.dataset.n=first+j;
      const title=document.createElement('b');
      title.textContent=(first+j+1)+' · '+(item.net||'Без цепи')+' · '+(item.layer||'—');
      const prefix=item.severity==='info' ? '' : (item.severity==='error'?'Ошибка · ':'Проверить · ');
      b.append(title,prefix+kindName(item.kind)+(item.ref?' · '+item.ref:''));
    });
    if(first+pageSize<matches.length)button('list','↓ Следующая группа',()=>select(first+pageSize));
    $('list').scrollTop=0;
  }
  for(const b of $('list').children){
    const active=Number(b.dataset.n)===i;
    b.setAttribute('aria-current',active);
    if(active){
      const rect=b.getBoundingClientRect(),box=$('list').getBoundingClientRect();
      if(rect.top<box.top||rect.bottom>box.bottom)$('list').scrollTop+=rect.top-box.top-box.height/2;
    }
  }
  $('index').textContent=(i+1)+' / '+matches.length;
  $('prev').disabled=!i; $('next').disabled=i===matches.length-1;
  $('net').textContent=(f.net||'Без цепи')+'  ·  '+(f.layer||'Слой не указан');
  $('point').textContent='X '+fmt(f.at[0])+' мм   ·   Y '+fmt(f.at[1])+' мм   ·   '+kindName(f.kind)+
     (boards.length===2?'   ·   участок '+(source?'после':'до')+' правки':'');
  $('msg').textContent=f.message||'';
  if(f.layer)$('layer').value=f.layer;
  draw();
}
function draw(){
  if(!matches.length)return;
  const f=matches[selected], [x,y]=f.at, data=boards[view], layer=$('layer').value;
  const values=data.nets?.[f.net];
  $('metrics').textContent=values&&typeof values.mm==='number' ?
    fmt(values.mm)+' мм   ·   Отрезков '+values.segments+'   ·   Поворотов '+values.bends+
    '   ·   Переходов '+values.vias+'   ·   Вне опорной заливки ≈ '+fmt(values.missing_mm)+' мм'+
    (values.unchecked_mm?'   ·   Без оценки '+fmt(values.unchecked_mm)+' мм':'') : '';
  const w=+$('span').value,k=800/w,h=520/k;
  const X=u=>400+(u-x)*k,Y=v=>260+(v-y)*k;
  const visible=(u,v,r)=>Math.abs(u-x)<=w/2+r&&Math.abs(v-y)<=h/2+r;
  const color=p=>p.net&&p.net===f.net?'#52e0b2':'#657e90';
  const inLayer=p=>!p.layers?.length||p.layers.includes(layer)||p.layers.includes('*.Cu');
  mark('views',view);
  $('ref').textContent='Наведите курсор на проводник или площадку.';
  svg.replaceChildren();
  const frag=document.createDocumentFragment();
  function add(tag,attrs,label){
    const el=document.createElementNS(svg.namespaceURI,tag);
    for(const [key,val] of Object.entries(attrs))el.setAttribute(key,val);
    if(label)el.onpointerenter=()=>$('ref').textContent=label;
    frag.append(el);return el;
  }
  function text(u,v,s,size=14){
    add('text',{x:u,y:v,fill:'white',stroke:'#10242e','stroke-width':3,'paint-order':'stroke',
       'font-size':size,'text-anchor':'middle','pointer-events':'none'}).textContent=s;
  }
  const line=(x1,y1,x2,y2,stroke,width,label)=>add('line',{x1,y1,x2,y2,stroke,'stroke-width':width,'stroke-linecap':'round'},label);
  for(let i=0;i<800;i+=50)line(i,0,i,520,'#233c46',1);
  for(let i=10;i<520;i+=50)line(0,i,800,i,'#233c46',1);
  for(const t of data.tracks){
    if(t.layer!==layer)continue;
    const [a,b]=t.a,[c,d]=t.b,r=t.width/2;
    if(t.mid){
      const [m,n]=t.mid;
      const cross=(m-a)*(d-b)-(n-b)*(c-a);
      if(Math.abs(cross)>1e-12){
        const radius=k*Math.hypot(a-c,b-d)*Math.hypot(a-m,b-n)*Math.hypot(m-c,n-d)/(2*Math.abs(cross));
        const large=Number((a-m)*(c-m)+(b-n)*(d-n)>0);
        const path=['M',X(a),Y(b),'A',radius,radius,0,large,Number(cross>0),X(c),Y(d)].join(' ');
        add('path',{d:path,stroke:color(t),fill:'none','stroke-width':t.width*k,'stroke-linecap':'round'},
            (t.net||'—')+' · дуга · ширина '+fmt(t.width)+' мм');
        continue;
      }
    }
    if(Math.max(a,c)<x-w/2-r||Math.min(a,c)>x+w/2+r||Math.max(b,d)<y-h/2-r||Math.min(b,d)>y+h/2+r)continue;
    line(X(a),Y(b),X(c),Y(d),color(t),t.width*k,(t.net||'—')+' · ширина '+fmt(t.width)+' мм');
  }
  const names=[];
  for(const p of data.pads){
    const [a,b]=p.at,[u,v]=p.size;
    if(!inLayer(p)||!visible(a,b,Math.hypot(u,v)/2))continue;
    const rx=p.shape==='roundrect' ? (p.radius!=null?p.radius/Math.min(u,v):.2) : (p.shape==='oval'||p.shape==='circle' ? .5 : 0);
    const name=[p.ref,p.num].filter(q=>q!=null).join('.');
    add('rect',{x:-u*k/2,y:-v*k/2,width:u*k,height:v*k,rx:Math.min(u,v)*rx*k,
      transform:'translate('+X(a)+' '+Y(b)+') rotate('+(-Number(p.angle||0))+')',
      fill:color(p),stroke:'#dae6ed','stroke-width':1},name+' · '+(p.net||'—'));
    if($('labels').checked)names.push([X(a),Y(b)+4,name]);
  }
  for(const p of data.vias){
    const [a,b]=p.at;
    const diameter=p.widths?.[layer]??p.diameter;
    if(!inLayer(p)||!visible(a,b,diameter/2))continue;
    const pos={cx:X(a),cy:Y(b)};
    add('circle',{...pos,r:diameter*k/2,fill:color(p),stroke:'#eeba55','stroke-width':2},
        (p.net||'—')+' · переходное отверстие · площадка ⌀'+fmt(diameter)+' мм');
    add('circle',{...pos,r:(p.drill||p.diameter*.45)*k/2,fill:'#10242e','pointer-events':'none'});
  }
  for(const [a,b,name] of names)text(a,b,name,12);
  for(const [stroke,width] of [['#10242e',5],['#ff756b',2.5]]){
    add('circle',{cx:400,cy:260,r:18,fill:'none',stroke,'stroke-width':width,'pointer-events':'none'});
  }
  add('rect',{x:12,y:452,width:130,height:57,rx:5,fill:'#10242e',opacity:.93});
  line(27,491,127,491,'white',2);for(const x of [27,127])line(x,486,x,496,'white',2);
  text(77,476,fmt(100/k)+' мм');
  svg.append(frag);
}
if(boards.length===2){
  for(const [i,name] of ['До','После'].entries()){
    button('sources',name+' · '+boards[i].findings.length,()=>changeSource(i));
    button('views',name,()=>{view=i;draw()});
  }
}
options('layer',layers);
options('inspect',nets,'Замечания и изменения');
$('inspect').onchange=()=>{
  for(const id of ['query','kind','level','severity'])$(id).value='';
  changeSource(source);
};
for(const id of ['query','kind','level','severity'])$(id).oninput=filter;
for(const id of ['span','layer','labels'])$(id).onchange=draw;
$('prev').onclick=()=>select(selected-1);$('next').onclick=()=>select(selected+1);
document.addEventListener('keydown',e=>{
  if(e.target.matches('input,select')||e.ctrlKey||e.altKey||e.metaKey)return;
  if(e.key==='ArrowRight'||e.key==='ArrowLeft'){e.preventDefault();select(selected+(e.key==='ArrowRight'?1:-1))}
});
changeSource(boards.findIndex(b=>b.findings.length)===1?1:0);
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("--after", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.resolve() in {p.resolve() for p in (args.before, args.after) if p}:
        parser.error("Нельзя перезаписывать входной JSON")

    def read(path):
        return json.loads(path.read_text(encoding="utf-8-sig"))

    html = render(read(args.before), read(args.after) if args.after else None)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(html, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
