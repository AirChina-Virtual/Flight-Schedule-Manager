/* vCCA result renderer — VccaReport.mount(rootEl, payload, opts)
   Shared by the web app (vcca/web/app.js) and the single-file report.html (export_html inlines this file).
   payload = export_html.build_payload(...) JSON: rows = table rows; detail[i] = the detail of row i (plan / VAMSYS /
   target / FR24 evidence), inline in report.html, else fetched once with opts.loadDetail when a detail is opened.
   opts (all optional):
     header      true  -> title header with a theme button (report.html); false -> the caller shows its own
     hash        true  -> keep tab / filters / selected row in location.hash (report.html)
     state       initial state string (same format as the hash: "tab=review&q=zbaa&sel=12")
     onState(s)  called whenever that state changes
     fileUrl(name) -> URL: CSV names become download links
     diffRuns    [run names] offered as "compare with" choices on the diff tab
     onDiffChange(runName) called when another comparison run is picked
     loadDetail() -> Promise of payload.detail (when the payload has none)
     notify(msg) short confirmation ("链接已复制")
   Returns {destroy()}. No fixed element ids; everything lives inside rootEl. */
(function(global){
"use strict";
var DAY=86400000,PAGE=400,WD=["一","二","三","四","五","六","日"];
function esc(s){return String(s==null?"":s).replace(/[&<>"']/g,function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[c];});}
function store(k,v){try{if(v===undefined)return localStorage.getItem(k);if(v===null)localStorage.removeItem(k);else localStorage.setItem(k,v);}catch(e){}return null;}

var ICONS={check:'<path d="M5 12.5l4.5 4.5L19 7.5"/>',x:'<path d="M6 6l12 12M18 6L6 18"/>',down:'<path d="M6 9l6 6 6-6"/>',
 left:'<path d="M15 6l-6 6 6 6"/>',right:'<path d="M9 6l6 6-6 6"/>',
 search:'<circle cx="11" cy="11" r="6.5"/><path d="M16 16l4.5 4.5"/>',
 warn:'<path d="M12 3.5L2.5 20h19z"/><path d="M12 10v4.5M12 17.5h.01"/>',
 plane:'<path d="M17.8 19.2 16 11l3.5-3.5C21 6 21.5 4 21 3c-1-.5-3 0-4.5 1.5L13 8 4.8 6.2c-.5-.1-.9.1-1.1.5l-.3.5c-.2.5-.1 1 .3 1.3L9 12l-2 3H4l-1 1 3 2 2 3 1-1v-3l3-2 3.5 5.3c.3.4.8.5 1.3.3l.5-.2c.4-.3.6-.7.5-1.2z"/>'};
function icon(n,cls){return '<svg class="ic'+(cls?" "+cls:"")+'" viewBox="0 0 24 24" aria-hidden="true">'+(ICONS[n]||"")+"</svg>";}

/* ---------- theme (shared with the app) ---------- */
var THEMES=["auto","light","dark"],THEME_ZH={auto:"自动",light:"浅色",dark:"深色"};
function getTheme(){var t=store("vcca-theme")||"auto";return THEMES.indexOf(t)<0?"auto":t;}
function applyTheme(t){t=t||getTheme();var d=document.documentElement;if(t==="auto")d.removeAttribute("data-theme");else d.setAttribute("data-theme",t);return t;}
function setTheme(t){store("vcca-theme",t);applyTheme(t);}

/* category -> [short label, long label, colour] */
var CAT={KEEP:["与 VAMSYS 一致","与 VAMSYS 一致","#aab3bf"],UPDATE:["调整","时刻 / 班期 / 机队需调整","#e07a2f"],
 CREATE_PLAN:["新增","计划内，建议新增","#178b5d"],CREATE_EXTRA_SLOT:["新增时段","计划漏列时段，建议新增","#4fae78"],
 CREATE_FR24:["计划外新增","计划外实飞，建议新增","#86c9a3"],WATCH_PLAN:["计划内未执行","计划内，FR24 未见执行","#d9a21b"],
 KEEP_UNPLANNED:["计划外在飞","计划外，FR24 在飞","#2a5bb8"],RETIRE:["停用","建议停用","#8f0f14"],
 RETIRE_REDUNDANT:["冗余时段","冗余时段，建议停用","#d71920"],RETIRE_DEFERRED:["暂缓停用","暂缓停用","#ee7d81"],
 HOLD:["保持不动","数据不足，保持不动","#7a828c"],CHARTER:["加班 / 包机","加班 / 包机","#8a6bd1"],
 POSITIONING:["调机 / 试飞","调机 / 试飞","#2f9e95"],AIRPORT_ADD:["新增机场","需新增机场","#5b8def"]};
var EV={active:"在飞",sched_only:"仅排班",stale_sched:"排班过期",carrier_changed:"换承运",route_changed:"改飞航段",
 stopped_pre_season:"季前停飞",never_flown:"未见执飞",no_data:"无数据"};
var CONF={high:"高",medium:"中",low:"低"};
/* slot evidence (判定逻辑优化 §4 C4): weekday / day codes, whole-slot status (row ss = its first letter), proof sources */
var SEZH={F:"在飞",D:"重复",M:"偏时",A:"未执行",S:"季中停飞",U:"不能判断"},SSORD="fdmasu-";
var SSZH={f:"在飞",d:"重复",m:"偏时",a:"未执行",s:"季中停飞",u:"不能判断","-":"无时段证据"};
var SVZH={flown:"在飞",duplicate:"重复",moved:"偏时",absent:"未执行",stopped:"季中停飞",unknown:"不能判断"};
var PROOFZH={target:"目标历史",fleet:"机队证明",mixed:"目标历史 + 机队证明",t:"目标历史",f:"机队证明"};
var UZH={cutoff_unknown:"观测截止时刻未知",window_open:"当天还没结束，暂不能判断",coverage_insufficient:"抓取覆盖不完整",
 no_complete_fleet_snapshot:"缺少完整的机队名单",member_history_missing:"缺少部分机队成员的抓取记录",source_stale:"数据来源过期",
 ambiguous_assignment:"实飞归属不唯一",unresolved_flight:"附近有状态未定的航班",arrival_unknown:"实飞到达时刻未知",
 unassigned_service_flight:"当天有未归属的实飞",multiple_planned_times:"同一天有多个计划时刻",
 target_identity_unproven:"班号与本航线的对应未经证实",target_history_missing:"缺少该班号的抓取记录"};
function uzh(c){return UZH[c]||c;}
/* text of a U exception: reason, plus the gap of each proof. Without fleet_reason, a coverage-type reason is the
   fleet proof's gap; with fleet_reason, reason explains the actual flight (ambiguous / unresolved ...). */
var UFLEET={cutoff_unknown:1,window_open:1,coverage_insufficient:1,no_complete_fleet_snapshot:1,member_history_missing:1,source_stale:1};
function uNote(e){var main=e.reason,fr=e.fleet_reason,tr=e.target_reason,u=[];
 if(!fr&&tr&&UFLEET[main]){fr=main;main=null;}
 if(main!=null)u.push(uzh(main)+(e.flight?"（实飞 "+e.flight+"）":""));
 if(fr&&fr===tr)u.push("机队证明、班号历史（"+uzh(fr)+"）");
 else{if(fr)u.push("机队证明（"+uzh(fr)+"）");if(tr)u.push("班号历史（"+uzh(tr)+"）");}
 return u.join("；")||"原因未知";}
function seCls(c){return SEZH[c]?"s"+c:"sn";}
/* 7-cell weekday bar of a table row (r.se) */
function seBar(se){if(!se)return '<span class="muted small">—</span>';var h=[],t=[];
 for(var i=0;i<7;i++){var c=se.charAt(i);h.push('<i class="'+seCls(c)+'"></i>');if(SEZH[c])t.push("周"+WD[i]+" "+SEZH[c]);}
 return '<span class="se" title="'+esc(t.join(" · "))+'">'+h.join("")+"</span>";}
/* reason group of a row's reason text: up to the first bracket / colon, numbers (but not "FR24") folded to "…" */
function rzKind(z){return String(z).split(/[（(：:]/)[0].replace(/FR24/g,"\u0001").replace(/\d+(?:[:.\/-]\d+)*/g,"…").replace(/\u0001/g,"FR24").trim()||String(z);}
/* label of a reason code (filter option) from one of its texts: bracketed parameters dropped, then as rzKind.
   RKZH names the codes whose text leads with a parameter (field name, fleet rule, airport) or a bare "注意". */
var RKZH={FIELD_CHANGED:"字段需调整",FLEET_GRADE_WARNING:"机型与飞行区等级不符",FLEET_MISSING:"机队需补齐",UNRATED_AIRPORT:"机场未定级，暂按窄体池",GUARD_DOWNGRADED:"兜底降级"};
function rkLabel(c,z){return RKZH[c]||rzKind(String(z).replace(/（[^）]*）|\([^)]*\)|\[[^\]]*\]/g,""));}
/* guard rules (判定逻辑优化 §4 C2): rule -> [short meaning, kind, pill class]. I1 downgrades a create, I2–I5 are
   program errors, I6 only warns. guardHits(g) -> [[rule, n]] of the rules that fired; g null = run not checked. */
var GUARD={I1:["新增门槛","已降级","warn"],I2:["机场","程序错误","bad"],I3:["停用依据","程序错误","bad"],I4:["去向闭合与幂等","程序错误","bad"],
 I5:["保持与改动依据","程序错误","bad"],I6:["同日重复","警告","warn"]};
function guardN(v){return v==null?0:typeof v==="number"?v:(v.n||0);}
function guardHits(g){return g?Object.keys(GUARD).filter(function(k){return guardN(g[k]);}).map(function(k){return [k,guardN(g[k])];}):[];}
/* a guard finding in meta.warnings: "I6 重复班次 [CCA CCA1109 ZBAA ZBXH]：…" */
var GUARD_RE=/^(I[1-6]) (程序错误|兜底降级|重复班次) \[/;

/* weekdays: "1.3.5.7" -> {0:1,2:1,...}; chips(cls) draws one chip per day with a class (dk dn dd da dx) */
function fdset(s){var o={};for(var i=0;i<7;i++)if(s&&s.charAt(i)&&s.charAt(i)!==".")o[i]=1;return o;}
function chips(cls,xs){return '<span class="wd'+(xs?" xs":"")+'">'+WD.map(function(w,i){var c=cls(i);return '<i class="'+c+'">'+(c==="dn"?"·":w)+"</i>";}).join("")+"</span>";}
/* days of ``s`` compared with ``base`` (added green, dropped struck through) plus explicitly dropped digits */
function daysChips(s,base,dropped,xs){var a=fdset(s),b=base?fdset(base):null;
 return chips(function(i){if(a[i])return b&&!b[i]?"da":"dk";return (b&&b[i])||(dropped&&dropped.indexOf(i+1)>=0)?"dd":"dn";},xs);}
function dayNames(digits){return "周"+String(digits).split("").map(function(d){return WD[d-1];}).join("、");}
function hmMin(s){var m=/^(\d\d):(\d\d)$/.exec(s||"");return m?(+m[1])*60+(+m[2]):null;}
function circAbs(a,b){var d=Math.abs(a-b)%1440;return Math.min(d,1440-d);}
function dUTC(s){var p=s.split("-");return Date.UTC(+p[0],+p[1]-1,+p[2]);}
function dStr(t){return new Date(t).toISOString().slice(0,10);}
function monday(t){return t-((new Date(t).getUTCDay()+6)%7)*DAY;}
function copyText(s){
 if(global.navigator.clipboard&&global.isSecureContext)return global.navigator.clipboard.writeText(s);
 var t=document.createElement("textarea");t.value=s;document.body.appendChild(t);t.select();
 var ok=document.execCommand("copy");t.remove();return ok?Promise.resolve():Promise.reject();}

var COLS=[["c","结论",1],["v","VAMSYS ID",0],["op","航司",0],["cs","呼号",1],["num","航班号",0],["route","航线",1],
 ["dep","起飞 UTC",1],["arr","到达 UTC",1],["days","班期",1],["se","星期状态",1],["acts","本季实飞",1],["la","末次实飞",0],["rv","待确认",1],
 ["chg","变更",0],["st","证据",0],["conf","置信度",0],["csv","CSV",0],["why","原因",0]];
var FIELDS=[["op","航司"],["cs","呼号"],["num","航班号"],["o","起飞机场"],["d","到达机场"],["ty","类型"],["dep","起飞"],["arr","到达"],
 ["days","班期"],["fl","机型"],["ci","CI"],["sd","Start Date"],["ed","End Date"],["hid","隐藏"]];
var FMAP={orig:"o",dest:"d",type:"ty",callsign:"cs",number:"num",fleet_ids:"fl",cost_index:"ci",start_date:"sd",end_date:"ed",dep:"dep",arr:"arr",days:"days",hidden:"hid"};
var FZH={};FIELDS.forEach(function(f){FZH[f[0]]=f[1];});

function mount(root,D,opts){
opts=opts||{};
var ROWS=D.rows,S=D.summary,M=D.meta,AP=D.airports||{},CR=D.cal_range||{},tol=CR.tol||45;
var CATZH={};D.cats.forEach(function(c){CATZH[c.code]=c.zh;});
/* cat_zh (newer payloads) also names the categories this run has none of */
var CATALL={};Object.keys(D.cat_zh||{}).forEach(function(k){CATALL[k]=D.cat_zh[k];});Object.keys(CATZH).forEach(function(k){CATALL[k]=CATZH[k];});
/* reason filter: by reason code (r.rk, index-aligned with r.rz) when the run has it, else by the reason text's group */
var HASRK=ROWS.some(function(r){return r.rk&&r.rk.length;}),RKNAME={};
var CSVNAME={};(D.csv||[]).forEach(function(c){if(c.key)CSVNAME[c.key]=c.name;});
var DET=D.detail||null,detP=null,allWeeks=false,moreOpen=false,shown=PAGE,list=[];
var st={tab:"all",q:"",op:"",ev:"",conf:"",ss:"",rz:"",chg:"",gap:"",gd:"",sort:"",desc:"",sel:""};
(function(s){if(!s)return;if(s.indexOf("=")<0){st.tab=s;return;}new URLSearchParams(s).forEach(function(v,k){if(k in st)st[k]=v;});})(
 opts.state||(opts.hash?decodeURIComponent((location.hash||"").slice(1)):""));
/* guard: the rules that fired, their route keys, their warning texts (kept out of the top note) */
var G=D.guard||null,GH=guardHits(G),GW={},GKEY={},TOPW=[];
(S.warnings||[]).forEach(function(w){var m=G&&GUARD_RE.exec(w);if(m)(GW[m[1]]=GW[m[1]]||[]).push(w);else TOPW.push(w);});
if(st.gd&&!(G&&G[st.gd]))st.gd="";
function guardKeys(k){if(!GKEY[k]){var o={};((G&&G[k]&&G[k].keys)||[]).forEach(function(x){o[x.join("|")]=1;});GKEY[k]=o;}return GKEY[k];}
var cols;
function loadCols(){var s=null;try{s=JSON.parse(store("vcca-cols"));}catch(e){}cols=COLS.filter(function(c){return Array.isArray(s)?s.indexOf(c[0])>=0:c[2];});}
loadCols();

/* complete a table row with its detail: r.tgt / r.cur / r.ev / r.plan / ... (as one object per row) */
function expand(r){if(r.tgt)return r;var x=DET&&DET[r.i]||{};
 r.tgt={op:r.op,cs:r.cs,num:r.num,o:r.o,d:r.d,ty:x.ty,dep:r.dep,arr:r.arr,days:r.days,fl:x.fl,ci:x.ci,hid:x.hid,sd:x.sd,ed:x.ed};
 r.cur=x.cur;r.ev=x.ev||{};r.plan=x.plan;r.dap=x.dap;r.si=x.si;r.det=x.det;r.ra=x.ra;r.rc=x.rc||[];r.sev=x.sev||null;return r;}
/* category names come from the backend (cats[].zh, cat_zh); CAT only gives colours. A category neither names
   (an older run's diff) shows its code. */
function catName(c){return CATALL[c]||c;}
function rzKinds(r){if(!r._rk){var o=[];
  if(HASRK)(r.rk||[]).forEach(function(c,j){if(o.indexOf(c)<0)o.push(c);if(!(c in RKNAME)&&r.rz[j]!=null)RKNAME[c]=rkLabel(c,r.rz[j]);});
  else r.rz.forEach(function(z){var k=rzKind(z);if(o.indexOf(k)<0)o.push(k);});
  r._rk=o;}return r._rk;}
function catPill(r){return '<span class="pill" title="'+esc(CATZH[r.c]||r.c)+'">'+(r.c==="KEEP"?"":'<span class="dot" style="background:'+(CAT[r.c]||["","","#7a828c"])[2]+'"></span>')+esc(catName(r.c))+"</span>";}
function city(a){return AP[a]||"";}
function fileLink(name,label){if(!name)return "";return opts.fileUrl?'<a href="'+esc(opts.fileUrl(name))+'" download>'+esc(label||name)+"</a>":esc(label||name);}
function csvCell(r){var n=CSVNAME[r.csv];return n?fileLink(n,r.csv):esc(r.csv);}
function reviewNote(r){return r.rn||r.rf.join(",");}

var box=document.createElement("div");box.className="vr"+(opts.header?"":" embedded");
box.innerHTML=(opts.header?'<header class="vr-head"><div style="flex:1;min-width:240px"><h1>航季计划 · '+esc(M.season_label)+' 重算结果</h1><div class="muted small">'+
 "航季 "+esc(M.season)+" · 计算 "+esc(D.meta_fmt.generated_at)+" · 生效 "+esc(D.meta_fmt.effective_time)+" · VAMSYS revision "+esc(M.vamsys_revision)+
 " · FR24 "+esc(M.fr24_rows)+" 行，最新航班 "+esc(D.meta_fmt.fr24_latest)+'</div></div><button type="button" class="btn sm" data-act="theme"></button></header>':"")+
 '<div class="vr-wrap">'+guardNote()+(TOPW.length?'<div class="note warn">'+icon("warn")+"<div>"+TOPW.map(esc).join("<br>")+"</div></div>":"")+
 '<div class="vr-chips" role="tablist" aria-label="按结论筛选" data-r="chips"></div><div data-r="view"></div></div>';
root.innerHTML="";root.appendChild(box);
/* one line above every tab when a guard rule fired; the summary tab lists the details */
function guardNote(){if(!GH.length)return "";var bad=GH.some(function(x){return GUARD[x[0]][2]==="bad";});
 return '<div class="note '+(bad?"bad":"warn")+' vr-gnote">'+icon("warn")+"<div><b>兜底检查：</b>"+GH.map(function(x){return esc(x[0]+" "+GUARD[x[0]][0]+" "+x[1]+" 次（"+GUARD[x[0]][1]+"）");}).join("；")+
  ' <button type="button" class="btn sm ghost" data-tab="overview">查看</button></div></div>';}
function $(r){return box.querySelector('[data-r="'+r+'"]');}
var VIEW=$("view");
function paintTheme(){var b=box.querySelector('[data-act="theme"]');if(b)b.textContent="主题："+THEME_ZH[getTheme()];}
if(opts.header){applyTheme();paintTheme();}

/* ---------- tabs ---------- */
var TABS=[["all","全部",ROWS.length],["review","待确认",S.needs_review],null];
D.cats.filter(function(c){return c.n;}).sort(function(a,b){return b.n-a.n;}).forEach(function(c){TABS.push(["cat:"+c.code,catName(c.code),c.n]);});
TABS.push(null);
if(D.diff||(opts.diffRuns&&opts.diffRuns.length))TABS.push(["diff","与上次对比",D.diff?D.diff.added.length+D.diff.removed.length+D.diff.changed.length:null]);
TABS.push(["overview","汇总",null]);
function tabOf(id){return TABS.filter(function(t){return t&&t[0]===id;})[0];}
function isTable(){return st.tab!=="diff"&&st.tab!=="overview";}
function drawChips(){$("chips").innerHTML=TABS.map(function(t){return t?'<button type="button" role="tab" class="chip'+(t[0]===st.tab?" on":"")+'" aria-selected="'+(t[0]===st.tab)+'" data-tab="'+esc(t[0])+'">'+esc(t[1])+(t[2]!=null?' <span class="n">'+t[2].toLocaleString("en-US")+"</span>":"")+"</button>":"<hr>";}).join("");}
function stateStr(){var p=new URLSearchParams();Object.keys(st).forEach(function(k){if(st[k]!==""&&!(k==="tab"&&st[k]==="all"))p.set(k,st[k]);});return p.toString().replace(/%3A/g,":");}
function sync(){var s=stateStr();
 if(opts.hash){try{history.replaceState(null,"",location.href.split("#")[0]+(s?"#"+s:""));}catch(e){}}
 if(opts.onState)opts.onState(s);}
function go(id){st.tab=tabOf(id)?id:"all";shown=PAGE;drawChips();
 if(st.tab==="diff"){st.sel="";drawDiff();}else if(st.tab==="overview"){st.sel="";drawOverview();}else drawTable();
 sync();}

/* all decisions on the same route key (op, callsign, orig, dest), numbered S1..Sn by departure time */
var SIB=null;
function siblings(r){
 if(!SIB){SIB={};ROWS.forEach(function(x){if(x.c==="AIRPORT_ADD"||!x.cs)return;var k=[x.op,x.cs,x.o,x.d].join("|");(SIB[k]=SIB[k]||[]).push(x);});
  Object.keys(SIB).forEach(function(k){SIB[k].sort(function(a,b){return (a.dep||"")<(b.dep||"")?-1:(a.dep||"")>(b.dep||"")?1:a.i-b.i;});});}
 return r.cs&&SIB[[r.op,r.cs,r.o,r.d].join("|")]||[r];
}
/* index (in sibs) of the slot whose target dep is nearest to hm within tol, else -1 */
function slotOf(sibs,hm){var m=hmMin(hm),best=-1,bd=1e9;if(m==null)return -1;
 sibs.forEach(function(x,j){var t=hmMin(x.dep);if(t==null)return;var d=circAbs(m,t);if(d<=tol&&d<bd){bd=d;best=j;}});return best;}

/* ---------- table ---------- */
function cell(r,k){
 switch(k){
  case "c":return catPill(r);
  case "cs":return '<b class="mono">'+esc(r.cs)+"</b>";
  case "route":var a=city(r.o),b=city(r.d),codes=esc(r.o)+(r.d?" → "+esc(r.d):"");
   return a||b?esc(a||r.o)+(r.d?" → "+esc(b||r.d):"")+'<span class="sub">'+codes+"</span>":'<span class="mono">'+codes+"</span>";
  case "days":return daysChips(r.days,r.cd,r.dd);
  case "se":return seBar(r.se);
  case "acts":return '<span class="mono">'+esc(r.acts)+"</span> 班";
  case "rv":return r.rv?'<span class="pill warn">'+esc(reviewNote(r))+"</span>":"";
  case "chg":return r.ch.map(function(c){return '<span class="pill warn">'+esc(FZH[FMAP[c.f]]||c.f)+"</span>";}).join(" ");
  case "st":return esc(EV[r.st]||r.st);
  case "conf":return esc(CONF[r.conf]||r.conf);
  case "csv":return csvCell(r);
  case "why":return esc(r.rz.join("；"));
  default:return '<span class="mono">'+esc(r[k])+"</span>";
 }
}
function sortVal(r,k){return k==="chg"?r.ch.length:k==="why"?r.rz.join(" "):k==="route"?r.o+r.d:k==="c"?catName(r.c):k==="rv"?(r.rv?reviewNote(r):""):k==="se"?SSORD.indexOf(r.ss||"-")+(r.se||""):r[k];}
function hay(r){if(!r._h)r._h=[r.c,CATZH[r.c],r.v,r.op,r.cs,r.num,r.o,r.d,city(r.o),city(r.d),r.dep,r.arr,r.days,r.st,r.csv,r.rn,r.rz.join(" "),r.rf.join(" "),r.ch.map(function(c){return c.f;}).join(" "),(r.pr||[]).join(" ")].join(" ").toLowerCase();return r._h;}
function filtered(){
 var out=ROWS,t=st.tab;
 if(t.indexOf("cat:")===0)out=out.filter(function(r){return r.c===t.slice(4);});
 else if(t==="review")out=out.filter(function(r){return r.rv;});
 var q=st.q.trim().toLowerCase().split(/\s+/).filter(Boolean);
 out=out.filter(function(r){
  if(st.op&&r.op!==st.op||st.ev&&r.st!==st.ev||st.conf&&r.conf!==st.conf||st.chg&&!r.ch.length||st.gap&&!r.gap||st.ss&&(r.ss||"-")!==st.ss)return false;
  if(st.rz&&rzKinds(r).indexOf(st.rz)<0)return false;
  if(st.gd&&!guardKeys(st.gd)[[r.op,r.cs,r.o,r.d].join("|")])return false;
  if(q.length){var h=hay(r);for(var i=0;i<q.length;i++)if(h.indexOf(q[i])<0)return false;}return true;});
 if(st.sort){var k=st.sort,d=st.desc?-1:1;out=out.slice().sort(function(a,b){var x=sortVal(a,k),y=sortVal(b,k);
  if(typeof x==="number"&&typeof y==="number")return d*(x-y);return d*String(x==null?"":x).localeCompare(String(y==null?"":y),"zh");});}
 return out;
}
function select(key,label,names){var s={};ROWS.forEach(function(r){var v=r[key==="ev"?"st":key];if(v!==""&&v!=null)s[v]=1;});
 return '<select class="in" data-f="'+key+'" aria-label="'+label+'"><option value="">'+label+"：全部</option>"+Object.keys(s).sort().map(function(v){return '<option value="'+esc(v)+'"'+(st[key]===v?" selected":"")+">"+label+"："+esc(names&&names[v]||v)+"</option>";}).join("")+"</select>";}
/* select over counted values: opts = [[value, text, count]] */
function cselect(key,label,o,cls){if(st[key]&&!o.some(function(x){return x[0]===st[key];}))o.push([st[key],st[key],0]);
 return '<select class="in'+(cls?" "+cls:"")+'" data-f="'+key+'" aria-label="'+label+'"><option value="">'+label+"：全部</option>"+o.map(function(x){return '<option value="'+esc(x[0])+'"'+(st[key]===x[0]?" selected":"")+">"+label+"："+esc(x[1])+"（"+x[2]+"）</option>";}).join("")+"</select>";}
function ssOpts(){var n={};ROWS.forEach(function(r){var k=r.ss||"-";n[k]=(n[k]||0)+1;});
 return Object.keys(n).sort(function(a,b){return SSORD.indexOf(a)-SSORD.indexOf(b);}).map(function(k){return [k,SSZH[k]||k,n[k]];});}
function rzOpts(){var n={};ROWS.forEach(function(r){rzKinds(r).forEach(function(k){n[k]=(n[k]||0)+1;});});
 return Object.keys(n).sort(function(a,b){return n[b]-n[a]||a.localeCompare(b,"zh");}).map(function(k){return [k,RKNAME[k]||k,n[k]];});}
function seLegend(){return '<span class="se-key">星期状态'+Object.keys(SEZH).map(function(c){return '<span><i class="'+seCls(c)+'"></i>'+SEZH[c]+"</span>";}).join("")+'<span><i class="sn"></i>不适用</span></span>';}
function drawTable(){
 var nGap=ROWS.filter(function(r){return r.gap;}).length;
 VIEW.innerHTML='<div class="vr-bar"><label class="vr-search">'+icon("search","muted")+'<input type="search" data-r="q" aria-label="搜索" placeholder="呼号、航班号、机场或城市" value="'+esc(st.q)+'"><span class="kbd">/</span></label>'+
  select("op","航司")+select("ev","证据",EV)+select("conf","置信度",CONF)+cselect("ss","时段结论",ssOpts())+cselect("rz","原因",rzOpts(),"rzsel")+
  '<button type="button" class="chip" data-t="gap" aria-pressed="'+!!st.gap+'" title="计划里去程或回程缺一段的航线">去回程缺失 <span class="n">'+nGap+"</span></button>"+
  '<button type="button" class="chip" data-t="chg" aria-pressed="'+!!st.chg+'">只看有变更</button>'+
  (st.gd?'<button type="button" class="chip" data-act="gdclear" aria-pressed="true" title="清除兜底检查筛选">兜底 '+esc(st.gd+" "+GUARD[st.gd][0])+" "+icon("x","sm")+"</button>":"")+
  '<span class="sp"></span><span class="muted small" data-r="cnt"></span>'+
  '<button type="button" class="btn sm" data-act="cols" aria-haspopup="true">显示列</button>'+
  '<button type="button" class="btn sm" data-act="link">复制链接</button>'+
  '<button type="button" class="btn sm" data-act="csv" title="把当前筛选结果导出为 CSV 文件">导出当前筛选为 CSV</button>'+
  '<div class="card pop vr-cols" data-r="colpop" hidden></div></div>'+
  '<div class="vr-split" data-r="split"><section class="vr-list" aria-label="航线列表"><div class="card vr-tbl'+(store("vcca-dense")?" dense":"")+'" data-r="tbl"><table class="tbl"><thead></thead><tbody></tbody></table></div>'+
  '<div class="vr-foot"><span data-r="more"></span>'+seLegend()+'<span class="keys"><span class="kbd">↑</span> <span class="kbd">↓</span> 上一条 / 下一条</span><span class="keys"><span class="kbd">Esc</span> 关闭详情</span><span class="keys"><span class="kbd">/</span> 搜索</span><span class="keys">筛选条件随链接保存，可直接分享</span></div></section>'+
  '<div class="vr-drag" data-r="drag" role="separator" aria-orientation="vertical" title="拖动调整宽度，双击复原"></div><aside class="card vr-detail" data-r="detail" aria-label="航线详情"></aside></div>';
 var q=$("q"),timer=null;q.oninput=function(){clearTimeout(timer);timer=setTimeout(function(){st.q=q.value;refilter();},120);};
 VIEW.querySelectorAll("select[data-f]").forEach(function(s){s.onchange=function(){st[s.getAttribute("data-f")]=s.value;refilter();};});
 bindDrag();drawHead();fill();
 if(st.sel!==""){if(ROWS[st.sel]&&list.indexOf(ROWS[st.sel])>=0){reveal(list.indexOf(ROWS[st.sel]));openDetail(+st.sel);}else st.sel="";}
}
function refilter(){shown=PAGE;fill();$("tbl").scrollTop=0;if(st.sel!=="")renderDetail(+st.sel);sync();}
function drawHead(){VIEW.querySelector("thead").innerHTML="<tr>"+cols.map(function(c){return '<th data-k="'+c[0]+'"'+(st.sort===c[0]?' aria-sort="'+(st.desc?"descending":"ascending")+'"':"")+">"+esc(c[1])+"</th>";}).join("")+"</tr>";}
function rowHtml(r){return '<tr data-i="'+r.i+'"'+(String(r.i)===String(st.sel)?' class="sel"':"")+">"+cols.map(function(c){return "<td"+(c[0]==="why"?' class="why"':"")+">"+cell(r,c[0])+"</td>";}).join("")+"</tr>";}
function fill(){
 list=filtered();
 var n=Math.min(shown,list.length),h=[];
 for(var i=0;i<n;i++)h.push(rowHtml(list[i]));
 VIEW.querySelector("tbody").innerHTML=h.join("")||'<tr><td colspan="'+(cols.length||1)+'" class="vr-empty">没有匹配的记录</td></tr>';
 $("cnt").textContent=list.length.toLocaleString("en-US")+" 条";
 $("more").innerHTML=n<list.length?"已显示 "+n+' 条 <button type="button" class="btn sm" data-act="morerows">再显示 '+Math.min(PAGE*2,list.length-n)+' 条</button> <button type="button" class="btn sm" data-act="allrows">全部显示</button>':"";
}
function reveal(k){if(k>=shown){shown=k+PAGE;fill();}}
function bindDrag(){
 var split=$("split"),drag=$("drag"),w=+store("vcca-detail-w");
 if(w)split.style.setProperty("--dw",w+"px");
 drag.onpointerdown=function(e){e.preventDefault();var x0=e.clientX,w0=$("detail").offsetWidth;drag.setPointerCapture(e.pointerId);
  drag.onpointermove=function(ev){w=Math.round(Math.max(340,Math.min(split.clientWidth-372,w0+x0-ev.clientX)));split.style.setProperty("--dw",w+"px");};
  drag.onpointerup=drag.onpointercancel=function(){drag.onpointermove=null;if(w)store("vcca-detail-w",w);};};
 drag.ondblclick=function(){store("vcca-detail-w",null);split.style.removeProperty("--dw");w=0;};
}
function drawCols(){var p=$("colpop");
 p.innerHTML='<b>显示列</b><div class="muted small">仅保存在本机</div><div class="grid">'+COLS.map(function(c){return '<label><input type="checkbox" data-col="'+c[0]+'"'+(cols.indexOf(c)>=0?" checked":"")+"> "+esc(c[1])+"</label>";}).join("")+
  '</div><button type="button" class="btn sm ghost" data-act="dense">'+(store("vcca-dense")?"宽松行距":"紧凑行距")+'</button> <button type="button" class="btn sm ghost" data-act="coldef">恢复默认</button>';}

/* ---------- CSV of the current filter (built in the browser, so it works offline too) ---------- */
function exportCsv(){
 var head=["结论","类别代码","VAMSYS ID","航司","呼号","航班号","起飞机场","起飞机场名称","到达机场","到达机场名称","起飞UTC","到达UTC","班期","VAMSYS班期","本季实飞","末次实飞","星期状态","时段结论","证据","置信度","待确认","复核标记","变更","CSV","原因","计划来源"];
 var rows=filtered().map(function(r){return [CATZH[r.c]||r.c,r.c,r.v,r.op,r.cs,r.num,r.o,city(r.o),r.d,city(r.d),r.dep,r.arr,r.days,r.cd||"",r.acts,r.la,r.se||"",SSZH[r.ss||"-"],EV[r.st]||r.st,CONF[r.conf]||r.conf,
  r.rv?reviewNote(r):"",r.rf.join(" "),r.ch.map(function(c){return (FZH[FMAP[c.f]]||c.f)+": "+c.o+" → "+c.n;}).join("；"),r.csv,r.rz.join("；"),(r.pr||[]).join("；")];});
 /* a leading = + - @ would be read as a formula by spreadsheet programs */
 function q(v){v=String(v==null?"":v);if(/^[=+\-@\t\r]/.test(v))v="'"+v;return /[",\r\n]/.test(v)?'"'+v.replace(/"/g,'""')+'"':v;}
 var text="﻿"+[head].concat(rows).map(function(x){return x.map(q).join(",");}).join("\r\n")+"\r\n";
 var a=document.createElement("a"),run=String(M.generated_at||"").slice(0,16).replace(" ","_").replace(":","");
 a.href=URL.createObjectURL(new Blob([text],{type:"text/csv;charset=utf-8"}));
 a.download="vcca_"+M.season+"_"+run+"_"+st.tab.replace(/^cat:/,"").toLowerCase()+"_"+rows.length+".csv";
 document.body.appendChild(a);a.click();a.remove();setTimeout(function(){URL.revokeObjectURL(a.href);},1000);
 if(opts.notify)opts.notify("已导出 "+rows.length+" 条");
}

/* ---------- detail ---------- */
function openDetail(i){
 st.sel=String(i);VIEW.querySelectorAll("tbody tr.sel").forEach(function(x){x.classList.remove("sel");});
 var t=VIEW.querySelector('tbody tr[data-i="'+i+'"]');if(t){t.classList.add("sel");scrollRow(t);}
 $("split").classList.add("open");renderDetail(i);$("detail").scrollTop=0;sync();
}
/* keep the selected row visible inside the table box without scrolling the page */
function scrollRow(tr){var b=$("tbl"),h=VIEW.querySelector("thead").offsetHeight,r=tr.getBoundingClientRect(),a=b.getBoundingClientRect();
 if(r.top<a.top+h)b.scrollTop-=a.top+h-r.top;else if(r.bottom>a.bottom)b.scrollTop+=r.bottom-a.bottom;}
function closeDetail(){if(st.sel==="")return;st.sel="";var s=$("split");if(s)s.classList.remove("open");
 VIEW.querySelectorAll("tbody tr.sel").forEach(function(x){x.classList.remove("sel");});sync();}
function step(d){if(!list.length)return;var k=st.sel===""?-1:list.indexOf(ROWS[st.sel]);
 k=k<0?(d>0?0:list.length-1):Math.max(0,Math.min(list.length-1,k+d));reveal(k);openDetail(list[k].i);}
function dhead(r){
 var k=list.indexOf(r),t=tabOf(st.tab);
 function end(a){return "<span><b>"+esc(a)+'</b><span class="dim">'+esc(city(a))+"</span></span>";}
 return '<div class="vr-dhead"><div style="flex:1;min-width:0"><div class="dim">'+esc(t[1])+" "+(k<0?"—":k+1)+" / "+list.length+'</div>'+
  '<div class="vr-od" style="flex-wrap:wrap;margin-top:2px">'+(r.cs?'<b class="mono" style="font-size:20px;margin-right:4px">'+esc(r.cs)+"</b>":"")+end(r.o)+(r.d?icon("plane","plane")+end(r.d):"")+"</div>"+
  (r.tgt?'<div class="dim mono" style="margin-top:4px">'+esc(catName(r.c))+" · VAMSYS ID "+esc(r.v||"—")+" · 置信度 "+esc(CONF[r.conf]||r.conf)+" · "+(r.csv?"CSV "+csvCell(r):"不导出 CSV")+(r.si?" · 时段 "+esc(r.si):"")+"</div>":"")+"</div>"+
  '<button type="button" class="btn sm icon" data-act="prev" aria-label="上一条" title="上一条（↑）">'+icon("left")+'</button><button type="button" class="btn sm icon" data-act="next" aria-label="下一条" title="下一条（↓）">'+icon("right")+
  '</button><button type="button" class="btn sm icon ghost" data-act="close" aria-label="关闭详情" title="关闭（Esc）">'+icon("x")+"</button></div>";
}
function renderDetail(i){
 var P=$("detail");if(!P)return;
 if(!DET&&opts.loadDetail){
  P.innerHTML=dhead(ROWS[i])+'<div class="vr-body muted"><span class="spin"></span> 加载详情…</div>';
  if(!detP)detP=opts.loadDetail().then(function(d){DET=d||[];},function(e){detP=null;throw e;});
  detP.then(function(){if(st.sel===String(i)&&box.isConnected)renderDetail(i);},function(e){
   if(st.sel===String(i))P.innerHTML=dhead(ROWS[i])+'<div class="vr-body"><div class="note bad">详情加载失败：'+esc(e&&e.message||e)+"</div></div>";});
  return;}
 var r=expand(ROWS[i]),cur=r.cur==="same"?r.tgt:r.cur,p=r.plan,m=calModel(r,cur),h=[];
 if(r.rv){var why=r.rz.filter(function(z,j){return r.rf.indexOf(r.rc[j])>=0;});
  h.push('<div class="note warn"><div><b style="font-size:14px">'+esc(r.dd?"建议取消"+dayNames(r.dd)+"班期":"待确认："+reviewNote(r))+"</b>"+why.map(function(z){return "<div>"+esc(z)+"</div>";}).join("")+
   "<div>"+(!CSVNAME[r.csv]?"本次不导出 CSV，只需确认结论。":CSVNAME[r.csv].indexOf("待复核")>=0?"同意：将「待复核」CSV 中此行并入主 CSV；不同意：删除该行。":"同意：按导入顺序导入；不同意：从 CSV 中删除该行。")+"</div></div></div>");}
 h.push("<h3>计划 / VAMSYS / 建议 / FR24 对照</h3>"+compare(r,cur,m));
 if(m)h.push(calendar(r,m));
 if(r.c!=="AIRPORT_ADD")h.push(slotEv(r));
 var sib=slotTable(r);if(sib)h.push('<h3 data-r="sibs">同航线其他时段（共 '+siblings(r).length+" 个排期）</h3>"+sib);
 h.push('<h3>依据</h3><ul class="reasons">'+r.rz.map(function(z,j){return "<li>"+esc(z)+(r.rf.indexOf(r.rc[j])>=0?' <span class="pill warn">待确认</span>':"")+" <code>"+esc(r.rc[j])+"</code></li>";}).join("")+"</ul>");
 h.push('<div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:16px">'+(r.v?'<button type="button" class="btn sm" data-act="copyid">复制 VAMSYS ID</button>':"")+(sib?'<button type="button" class="btn sm" data-act="sibs">同航线其他时段</button>':"")+"</div>");
 h.push(more(r,cur));
 P.innerHTML=dhead(r)+'<div class="vr-body">'+h.join("")+"</div>";
 var d=P.querySelector("details");if(d)d.ontoggle=function(){moreOpen=d.open;};
}
function banksText(r,k){return (r.ev.banks||[]).map(function(b){return b[k];}).join(" / ");}
/* the FR24 slot(s) of this schedule: those within tolerance of the recommended departure, else the two nearest */
function nearBanks(r,k){var dep=hmMin(r.tgt.dep),all=(r.ev.banks||[]).slice();if(dep==null)return banksText(r,k);
 function gap(b){var m=hmMin(b.dep);return m==null?1e9:circAbs(m,dep);}
 all.sort(function(a,b){return gap(a)-gap(b);});
 var near=all.filter(function(b){return gap(b)<=tol;}),use=near.length?near:all.slice(0,2);
 return use.map(function(b){return b[k];}).join(" / ")+(use.length<all.length&&!near.length?" …":"");}
function acText(r){var a=r.ev.ac||{};return Object.keys(a).map(function(k){return k+" ×"+a[k];}).join("　");}
/* four-way comparison: the fields that matter, plus any other field that changes */
function compare(r,cur,m){
 var p=r.plan||{},tgt=r.tgt,chg={};r.ch.forEach(function(c){chg[FMAP[c.f]||c.f]=1;});
 if(m&&m.dchg)chg.days=1;
 var keys=["dep","arr","days","fl","ci"];Object.keys(chg).forEach(function(k){if(keys.indexOf(k)<0&&FZH[k])keys.push(k);});
 function v(x){return x===""||x==null?"—":esc(x);}
 var h=['<div class="g4"><div class="h"></div><div class="h">CAAC 计划</div><div class="h">VAMSYS</div><div class="h">建议</div><div class="h">FR24</div>'];
 keys.forEach(function(k){var c=chg[k]?' class="c mono"':' class="mono"';
  h.push('<div class="k">'+esc(FZH[k])+"</div>");
  if(k==="days")h.push("<div>"+(p.days?daysChips(p.days,null,null,1):"—")+"</div><div>"+(cur?daysChips(cur.days,null,null,1):"—")+"</div><div"+(chg[k]?' class="c"':"")+">"+daysChips(tgt.days,m&&m.base,r.dd,1)+"</div><div>"+
   (m&&m.cal.length?chips(function(i){return m.flown[i]?"da":(m.planned(i)&&m.seen[i])?"dx":"dn";},1):"—")+"</div>");
  else h.push('<div class="mono">'+v(p[k])+'</div><div class="mono">'+v(cur&&cur[k])+"</div><div"+c+">"+v(tgt[k])+'</div><div class="mono">'+(k==="dep"||k==="arr"?(banksText(r,k)?"≈"+esc(nearBanks(r,k)):"—"):k==="fl"?v(acText(r)):"—")+"</div>");});
 return h.join("")+"</div>";
}
/* FR24 evidence by date, matched to this route's slots */
function calModel(r,cur){
 if(!CR.start)return null;
 var cal=r.ev.cal||[],sibs=siblings(r),multi=sibs.length>1,me=sibs.indexOf(r),tdep=hmMin(r.tgt.dep),by={},maxD=CR.latest||CR.start;
 cal.forEach(function(e){var p=e.split(" "),a=p[2]==="A",j=multi?slotOf(sibs,p[1]):-1,near=multi?j===me:(tdep!=null&&circAbs(hmMin(p[1]),tdep)<=tol);
  (by[p[0]]=by[p[0]]||[]).push({hm:p[1],a:a,j:j,near:near});if(p[0]>maxD)maxD=p[0];});
 var s0=dUTC(CR.start),end=CR.end?dUTC(CR.end):Infinity,latest=CR.latest?dUTC(CR.latest):dUTC(maxD);
 /* weekday changes are shown against VAMSYS when it differs from the target, else against the CAAC plan
    (e.g. WEEKDAY_DROPPED on a route VAMSYS already matches) */
 var tg=fdset(r.tgt.days),base=cur&&cur.days!==r.tgt.days?cur.days:(r.plan&&r.plan.days&&r.c.indexOf("RETIRE")!==0&&r.plan.days!==r.tgt.days?r.plan.days:null),b=fdset(base);
 var seen=[0,0,0,0,0,0,0],hit=[0,0,0,0,0,0,0],flown=[0,0,0,0,0,0,0];
 for(var t=s0;t<=Math.min(latest,end);t+=DAY){var i=(new Date(t).getUTCDay()+6)%7,day=by[dStr(t)]||[];seen[i]++;
  if(day.some(function(o){return o.a&&o.near;})){hit[i]++;flown[i]=1;}}
 return {cal:cal,by:by,multi:multi,s0:s0,end:end,latest:latest,last:Math.min(dUTC(maxD),end),tg:tg,b:b,base:base,dchg:!!base,seen:seen,hit:hit,flown:flown,
  planned:function(i){return !!(tg[i]||b[i]);}};
}
/* one row per week (Mon-Sun, UTC): the last four weeks, or the whole season */
function calendar(r,m){
 if(!m.cal.length)return "";
 var w0=monday(m.s0),wEnd=monday(m.last),from=allWeeks?w0:Math.max(w0,monday(m.latest)-21*DAY),to=allWeeks?wEnd:Math.min(from+21*DAY,m.end===Infinity?from+21*DAY:monday(m.end));
 var h=['<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:18px 0 8px"><h3 style="margin:0">FR24 '+(allWeeks?"整季":"近 4 周")+'执行</h3><span class="muted small">UTC 起飞时刻</span><span class="sp"></span><button type="button" class="btn sm ghost" data-act="weeks">'+(allWeeks?"只看近 4 周":"显示整季")+'</button></div><div class="cal"><div></div>'];
 for(var i=0;i<7;i++)h.push('<div class="hd'+(m.dchg&&m.b[i]&&!m.tg[i]?" x":m.dchg&&!m.b[i]&&m.tg[i]?" p":"")+'">'+WD[i]+"</div>");
 var other=false,sched=false;
 for(var w=from;w<=to;w+=7*DAY){h.push('<div class="lb">'+dStr(w).slice(5).replace("-","/")+"</div>");
  for(i=0;i<7;i++){var t=w+i*DAY,ds=dStr(t),day=(m.by[ds]||[]).slice().sort(function(x,y){return x.hm<y.hm?-1:1;});
   if(t<m.s0||t>m.end){h.push('<div class="c out"></div>');continue;}
   var past=t<=m.latest;
   if(day.length)h.push('<div class="c" title="'+ds+'">'+day.map(function(o){var c=o.a?(o.near?"a":o.j>=0?"ob":"ao"):(past?"sx":"s");if(c==="ao")other=true;if(c==="ob")sched=true;
     return '<span class="fl '+c+'">'+esc(o.hm)+(o.j>=0?"<sub>S"+(o.j+1)+"</sub>":"")+"</span>";}).join("")+"</div>");
   else if(past&&m.planned(i))h.push('<div class="c miss" title="'+ds+'">—</div>');
   else if(!past&&m.tg[i])h.push('<div class="c f" title="'+ds+'">'+esc(r.tgt.dep)+"</div>");
   else h.push('<div class="c" title="'+ds+'">'+(past?"·":"")+"</div>");}}
 h.push('<div class="lb">整季</div>');for(i=0;i<7;i++)h.push('<div class="sum" title="本时段实飞天数 / 已过天数">'+m.hit[i]+"/"+m.seen[i]+"</div>");
 function key(css,label){return '<span><i style="'+css+'"></i>'+label+"</span>";}
 h.push('</div><div class="legend">'+key("background:var(--ok-bg);outline:1px solid var(--ok)","已执行")+key("background:var(--bad-bg);outline:1px solid var(--bad)","计划内未执行")+key("outline:1px dashed var(--muted)","未到日期")+
  (other?key("background:var(--gold-bg);outline:1px solid var(--gold)","其他时段"):"")+(sched?key("background:var(--info-bg);outline:1px solid var(--info)","其他排期（Sn）"):"")+"<span>本时段 = "+esc(r.tgt.dep||"—")+" ±"+tol+" 分</span></div>");
 return h.join("");
}
/* slot evidence of this row (detail.sev, 判定逻辑优化 §4 C4): status, FR24 slot, freshness, each weekday and
   the per-day grid (rows = weekdays, columns = weeks from week0, UTC) with the notes of the non-F days */
function slotEv(r){
 var v=r.sev,h=['<h3>时段证据</h3>'];
 if(!v)return h[0]+'<div class="muted">本次运行没有时段证据</div>';
 var days=v.days||{},wds=Object.keys(days).sort(),daily=v.daily||{},dp=v.daily_proof||{},nw=v.weeks||0,w0=v.week0?dUTC(v.week0):null;
 function pz(p){return p?'<span class="pill warn">'+esc(PROOFZH[p]||p)+"</span>":"";}
 function code(c){return '<span class="se-c"><i class="'+seCls(c)+'"></i>'+esc(SEZH[c]||c)+"</span>";}
 function date(wd,wk){return w0==null?"":dStr(w0+(7*wk+(+wd))*DAY);}
 var tg=v.target;
 h.push('<dl class="kv"><dt>整段结论</dt><dd>'+esc(SVZH[v.status]||v.status)+(v.proof?" "+pz(v.proof):"")+"</dd>"+
  "<dt>FR24 时段</dt><dd>"+(v.bank?'<span class="mono">'+esc(v.bank)+"</span>，实飞 "+esc(v.bank_acts)+" 班":'<span class="muted">未找到对应时段</span>')+"</dd>"+
  "<dt>数据新鲜度</dt><dd>"+(!v.last_fetch?'<span class="pill">没有可归属的抓取来源</span>':(v.fresh?'<span class="pill ok">新鲜</span>':'<span class="pill warn">不新鲜</span>')+' <span class="muted">最近抓取</span> <span class="mono">'+esc(v.last_fetch)+"</span>")+"</dd>"+
  (tg?"<dt>新目标时段</dt><dd class=\"mono\">"+esc(tg.dep)+"–"+esc(tg.arr)+'</dd>':"")+
  "<dt>观测范围</dt><dd>"+(v.week0?'<span class="mono">'+esc(v.week0)+"</span> 起 "+esc(nw)+" 周（UTC）":"—")+"</dd></dl>");
 if(!wds.length)return h.join("")+'<div class="muted" style="margin-top:6px">没有适用的星期</div>';
 h.push('<div class="scroll card" style="margin-top:10px"><table class="tbl"><thead><tr><th>星期</th><th>结论</th><th>实飞</th><th>近期</th><th>最近实飞</th><th>负证来源</th>'+(tg?"<th>新目标 实飞 / 近期</th>":"")+"</tr></thead><tbody>"+
  wds.map(function(k){var d=days[k],t=tg&&tg.days&&tg.days[k];return "<tr><td>周"+WD[k]+"</td><td>"+code(d.s)+'</td><td class="mono">'+esc(d.acts)+'</td><td class="mono">'+esc(d.recent)+'</td><td class="mono">'+esc(d.last||"—")+"</td><td>"+(d.proof?esc(PROOFZH[d.proof]||d.proof):"")+"</td>"+
   (tg?'<td class="mono">'+(t?esc(t.acts)+" / "+esc(t.recent):"")+"</td>":"")+"</tr>";}).join("")+"</tbody></table></div>");
 /* notes of the exception days, grouped by text */
 var ex={},notes={},order=[];
 (v.exceptions||[]).forEach(function(e){var k=e.weekday+"_"+e.week,t;
  if("reason" in e||e.target_reason||e.fleet_reason)t="不能判断："+uNote(e);
  else if(e.covered_by)t="由其他库行承接："+e.covered_by.map(function(c){return "ID "+(c.vroute_id||"—")+(c.flight?" 实飞 "+c.flight:"");}).join("；");
  else if(e.flight||e.bank)t="偏时：实飞 "+(e.flight||"—")+" 归入时段 "+(e.bank||"—");
  else t=JSON.stringify(e);
  ex[k]=t;if(!(t in notes)){notes[t]=[];order.push(t);}notes[t].push(date(e.weekday,e.week));});
 if(nw&&w0!=null){
  var g=['<div class="sev-grid" style="grid-template-columns:34px repeat('+nw+',28px)"><div></div>'];
  for(var w=0;w<nw;w++)g.push('<div class="hd" title="'+dStr(w0+7*w*DAY)+' 起的一周">'+dStr(w0+7*w*DAY).slice(5).replace("-","/")+"</div>");
  wds.forEach(function(k){var s=daily[k]||"F".repeat(nw),p=dp[k]||"";g.push('<div class="lb">周'+WD[k]+"</div>");
   for(var w=0;w<nw;w++){var c=s.charAt(w)||".",pr=(c==="A"||c==="D")?p.charAt(w):"",x=ex[k+"_"+w],t=date(k,w)+" 周"+WD[k]+" "+(SEZH[c]||"无应飞机会")+(pr&&pr!=="."?" · 负证："+(PROOFZH[pr]||pr):"")+(x?" · "+x:"");
    g.push('<div class="'+seCls(c)+(x?" x":"")+'" title="'+esc(t)+'">'+(c==="."?"":esc(c))+(pr&&pr!=="."?"<sub>"+esc(pr)+"</sub>":"")+"</div>");}});
  h.push('<div class="muted small" style="margin:12px 0 6px">逐日（列 = 周，日期为 UTC；A / D 格的角标 t = 目标历史，f = 机队证明；右上有圆点的格子见下方说明）</div><div class="scroll">'+g.join("")+"</div></div>");}
 if(order.length)h.push('<ul class="reasons" style="margin-top:10px">'+order.map(function(t){var ds=notes[t].sort();return "<li>"+esc(t)+' <span class="muted mono small">'+esc(ds.slice(0,8).map(function(d){return d.slice(5);}).join(" "))+(ds.length>8?" … 共 "+ds.length+" 天":"")+"</span></li>";}).join("")+"</ul>");
 return h.join("");
}
/* every schedule of this route side by side, FR24 actuals assigned to the nearest slot */
function slotTable(r){
 var sibs=siblings(r);if(sibs.length<2)return "";
 var acts=sibs.map(function(){return 0;}),last=sibs.map(function(){return "";}),free=0;
 (r.ev.cal||[]).forEach(function(e){var p=e.split(" ");if(p[2]!=="A")return;var j=slotOf(sibs,p[1]);
  if(j<0){free++;return;}acts[j]++;if(p[0]>last[j])last[j]=p[0];});
 return '<div class="scroll card"><table class="tbl"><thead><tr><th>排期</th><th>结论</th><th>起飞</th><th>到达</th><th>班期</th><th>FR24 实飞</th><th>末次</th><th>VAMSYS ID</th><th>变更</th><th>CSV</th></tr></thead><tbody>'+
  sibs.map(function(x,j){return '<tr data-i="'+x.i+'" style="cursor:pointer'+(x.i===r.i?";background:var(--sel)":"")+'"><td><b>S'+(j+1)+"</b>"+(x.i===r.i?"（当前）":"")+"</td><td>"+catPill(x)+(x.rv?' <span class="pill warn">'+esc(reviewNote(x))+"</span>":"")+
  '</td><td class="mono">'+esc(x.dep)+'</td><td class="mono">'+esc(x.arr)+"</td><td>"+daysChips(x.days,x.cd,x.dd,1)+"</td><td>"+acts[j]+'</td><td class="mono">'+esc(last[j])+'</td><td class="mono">'+esc(x.v)+"</td><td>"+cell(x,"chg")+"</td><td>"+esc(x.csv)+"</td></tr>";}).join("")+
  '</tbody></table></div><div class="muted small" style="margin-top:4px">实飞按起飞时刻归入最近的排期（±'+tol+" 分）"+(free?"；另有 "+free+" 班不属于任何排期":"")+"。点行查看该排期。</div>";
}
/* every field of the four sources, the FR24 evidence and the plan rows */
function more(r,cur){
 var p=r.plan||{},ev=r.ev,key=p.key?p.key.split(" "):[],plan={op:key[0],cs:key[1],o:key[2],d:key[3],dep:p.dep,arr:p.arr,days:p.days},chg={};
 r.ch.forEach(function(c){chg[FMAP[c.f]||c.f]=1;});
 var fr={dep:banksText(r,"dep"),arr:banksText(r,"arr"),days:banksText(r,"fd3"),fl:acText(r)};
 var h=['<details'+(moreOpen?" open":"")+'><summary>全部字段与 FR24 证据</summary><h3>字段对照</h3><div class="g4 wide"><div class="h"></div><div class="h">CAAC 计划</div><div class="h">VAMSYS</div><div class="h">建议</div><div class="h">FR24</div>'];
 function v(x){return x===""||x==null?"":esc(x);}
 FIELDS.forEach(function(f){var k=f[0],c=chg[k]?' class="c mono"':' class="mono"';
  h.push('<div class="k">'+esc(f[1])+'</div><div class="mono">'+v(plan[k])+"</div><div"+c+">"+(cur?v(cur[k]):"—")+"</div><div"+c+">"+v(r.tgt[k])+'</div><div class="mono">'+v(fr[k])+"</div>");});
 h.push("</div>");
 if(r.ch.length)h.push('<h3>变更</h3><ul class="reasons">'+r.ch.map(function(c){return "<li><b>"+esc(FZH[FMAP[c.f]]||c.f)+"</b>："+esc(c.o)+" → "+esc(c.n)+"</li>";}).join("")+"</ul>");
 function kv(rows){return '<dl class="kv">'+rows.map(function(x){return "<dt>"+esc(x[0])+"</dt><dd>"+esc(x[1])+"</dd>";}).join("")+"</dl>";}
 function pairs(a){return (a||[]).map(function(x){return x.join("/");}).join("，");}
 h.push("<h3>FR24 证据</h3>"+kv([["状态",EV[r.st]||r.st],["实飞 / 观测 / 近期实飞",r.acts+" / "+(ev.obs==null?"":ev.obs)+" / "+(r.ra==null?"":r.ra)],["末次实飞",r.la],["机型",acText(r)],
  ["注册号",(ev.regs||[]).join(", ")],["日期",(ev.dates||[]).join(", ")],["同班号他司",pairs(ev.oo)],["同呼号其他航段",pairs(ev.od)]]));
 if(ev.banks&&ev.banks.length)h.push('<h3>FR24 时段</h3><div class="scroll card"><table class="tbl"><thead><tr><th>起飞</th><th>到达</th><th>班期</th><th>实飞</th><th>观测</th><th>近期观测</th></tr></thead><tbody>'+
  ev.banks.map(function(b){return '<tr><td class="mono">'+esc(b.dep)+'</td><td class="mono">'+esc(b.arr)+'</td><td class="mono">'+esc(b.fd3)+"</td><td>"+esc(b.acts)+"</td><td>"+esc(b.obs)+"</td><td>"+esc(b.recent_obs)+"</td></tr>";}).join("")+"</tbody></table></div>");
 h.push("<h3>计划来源</h3><div>"+((p.refs||[]).map(esc).join("<br>")||'<span class="muted">（无计划行）</span>')+"</div>");
 if(r.dap&&r.dap.length)h.push("<h3>依赖新增机场</h3><div>"+esc(r.dap.join(", "))+"</div>");
 var dk=Object.keys(r.det||{});if(dk.length)h.push("<h3>其他</h3>"+kv(dk.map(function(k){return [k,JSON.stringify(r.det[k])];})));
 return h.join("")+"</details>";
}

/* ---------- events ---------- */
function onClick(e){
 var t=e.target,pop=$("colpop");
 if(pop&&!pop.hidden&&!t.closest('[data-r="colpop"]')&&!t.closest('[data-act="cols"]'))pop.hidden=true;
 if(t.closest("a"))return;
 var tab=t.closest("[data-tab]");if(tab){go(tab.getAttribute("data-tab"));return;}
 var tg=t.closest("[data-t]");if(tg){var k=tg.getAttribute("data-t");st[k]=st[k]?"":"1";tg.setAttribute("aria-pressed",!!st[k]);refilter();return;}
 var th=t.closest("th[data-k]");if(th){var s=th.getAttribute("data-k");if(st.sort===s)st.desc=st.desc?"":"1";else{st.sort=s;st.desc="";}shown=PAGE;drawHead();fill();sync();return;}
 var b=t.closest("[data-act]");
 if(b){var a=b.getAttribute("data-act");
  if(a==="theme"){setTheme(THEMES[(THEMES.indexOf(getTheme())+1)%3]);paintTheme();}
  else if(a==="close")closeDetail();else if(a==="prev")step(-1);else if(a==="next")step(1);
  else if(a==="weeks"){allWeeks=!allWeeks;var y=$("detail").scrollTop;renderDetail(+st.sel);$("detail").scrollTop=y;}
  else if(a==="copyid")copyText(ROWS[st.sel].v).then(function(){flash(b,"VAMSYS ID 已复制");},function(){});
  else if(a==="sibs"){var el=$("sibs");if(el)el.scrollIntoView({block:"center",behavior:"smooth"});}
  else if(a==="cols"){if(pop.hidden)drawCols();pop.hidden=!pop.hidden;}
  else if(a==="coldef"){store("vcca-cols",null);store("vcca-dense",null);loadCols();drawCols();$("tbl").classList.remove("dense");drawHead();fill();}
  else if(a==="dense"){store("vcca-dense",store("vcca-dense")?null:"1");$("tbl").classList.toggle("dense",!!store("vcca-dense"));drawCols();}
  else if(a==="link")copyText(location.href).then(function(){flash(b,"链接已复制");},function(){flash(b,"请从地址栏复制");});
  else if(a==="csv")exportCsv();
  else if(a==="gd"){var k=b.getAttribute("data-gd");st.gd=k;["q","op","ev","conf","ss","rz","chg","gap"].forEach(function(x){st[x]="";});go("all");}
  else if(a==="gdclear"){st.gd="";drawTable();sync();}
  else if(a==="morerows"){shown+=PAGE*2;fill();}else if(a==="allrows"){shown=list.length;fill();}
  return;}
 var tr=t.closest("tbody tr[data-i]");if(tr&&isTable())openDetail(+tr.getAttribute("data-i"));
}
function flash(btn,msg){if(opts.notify){opts.notify(msg);return;}var old=btn.textContent;btn.textContent=msg;setTimeout(function(){btn.textContent=old;},1500);}
function onChange(e){var c=e.target.getAttribute&&e.target.getAttribute("data-col");if(c){
  var on=Array.prototype.map.call($("colpop").querySelectorAll("[data-col]:checked"),function(x){return x.getAttribute("data-col");});
  store("vcca-cols",JSON.stringify(on));cols=COLS.filter(function(x){return on.indexOf(x[0])>=0;});drawHead();fill();}
 else if(e.target.getAttribute&&e.target.getAttribute("data-r")==="diffsel"&&e.target.value&&opts.onDiffChange)opts.onDiffChange(e.target.value);}
function onKey(e){
 if(!box.isConnected){document.removeEventListener("keydown",onKey);return;}
 if(!isTable()||document.querySelector("dialog[open]"))return;
 var t=e.target,typing=t&&(t.isContentEditable||/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName));
 if(e.key==="Escape"){var pop=$("colpop");if(pop&&!pop.hidden)pop.hidden=true;else if(typing)t.blur();else closeDetail();return;}
 if(typing||e.ctrlKey||e.metaKey||e.altKey)return;
 if(e.key==="/"){e.preventDefault();var q=$("q");q.focus();q.select();}
 else if(e.key==="ArrowDown"||e.key==="ArrowUp"){e.preventDefault();step(e.key==="ArrowDown"?1:-1);}
}
box.addEventListener("click",onClick);box.addEventListener("change",onChange);document.addEventListener("keydown",onKey);

/* ---------- diff ---------- */
function drawDiff(){
 var df=D.diff,h=[];
 if(opts.diffRuns&&opts.diffRuns.length)h.push('<div class="vr-bar"><label>对比运行 <select class="in" data-r="diffsel">'+(df?"":'<option value="">（选择）</option>')+
   opts.diffRuns.map(function(n){return "<option"+(df&&df.prev_run===n?" selected":"")+">"+esc(n)+"</option>";}).join("")+"</select></label></div>");
 if(!df){VIEW.innerHTML=h.join("")+'<div class="card vr-empty">没有上一次运行可对比</div>';return;}
 h.push('<p class="muted">与运行 <b class="mono">'+esc(df.prev_run)+"</b> 对比（按 VAMSYS ID，或 航司 + 呼号 + 起降 + 时段 匹配）。</p>");
 function table(title,items,withDiff){h.push('<section class="card vr-sec"><h3>'+esc(title)+"（"+items.length+"）</h3>");if(!items.length){h.push('<div class="pad muted">无</div></section>');return;}
  h.push('<div class="scroll"><table class="tbl"><thead><tr><th>结论</th>'+(withDiff?"<th>上次结论</th>":"")+"<th>VAMSYS ID</th><th>航线</th><th>起飞</th><th>到达</th><th>班期</th><th>待确认</th>"+(withDiff?"<th>差异</th>":"")+"</tr></thead><tbody>"+
  items.map(function(e){return '<tr><td><span class="pill">'+esc(catName(e.category))+"</span></td>"+(withDiff?"<td>"+esc(catName(e.prev_category))+"</td>":"")+'<td class="mono">'+esc(e.vroute_id||"")+'</td><td class="mono">'+esc(e.label)+'</td><td class="mono">'+esc(e.dep)+'</td><td class="mono">'+esc(e.arr)+"</td><td>"+(e.days?daysChips(e.days,null,null,1):"")+"</td><td>"+(e.needs_review?'<span class="pill warn">是</span>':"")+"</td>"+
   (withDiff?'<td class="wrap">'+e.diffs.map(function(x){return "<b>"+esc(FZH[FMAP[x.field]]||x.field)+"</b>："+esc(x.old)+" → "+esc(x.new);}).join("<br>")+"</td>":"")+"</tr>";}).join("")+"</tbody></table></div></section>");}
 table("新增的结论",df.added);table("消失的结论",df.removed);table("变化的结论",df.changed,true);
 VIEW.innerHTML=h.join("");
}

/* ---------- summary tab ---------- */
function section(title,body){return '<section class="card vr-sec"><h3>'+title+"</h3>"+body+"</section>";}
function grid(head,rows,empty){return rows.length?'<div class="scroll"><table class="tbl"><thead><tr>'+head.map(function(x){return "<th>"+x+"</th>";}).join("")+"</tr></thead><tbody>"+rows.map(function(r){return "<tr>"+r.map(function(c){return "<td"+(String(c).length>40?' class="wrap"':"")+">"+c+"</td>";}).join("")+"</tr>";}).join("")+"</tbody></table></div>":'<div class="pad muted">'+(empty||"无")+"</div>";}
function dl(rows){return '<dl class="kv">'+rows.map(function(x){return "<dt>"+x[0]+"</dt><dd>"+x[1]+"</dd>";}).join("")+"</dl>";}
/* guard result (only on checked runs): a pass line, or each rule that fired with its route filter and warnings */
function guardSec(){
 if(!G)return "";
 if(!GH.length)return '<div class="note ok">'+icon("check")+"<div><b>兜底检查通过</b>（I1–I6 均未触发）</div></div>";
 var rows=GH.map(function(x){var k=x[0],g=GUARD[k],keys=(G[k].keys||[]).length,w=GW[k]||[];
  return '<div class="vr-grule"><div class="vr-gh"><b class="mono">'+k+"</b><span>"+esc(g[0])+'</span><span class="pill '+g[2]+'">'+esc(g[1])+'</span><span class="mono">'+x[1]+" 次</span>"+
   '<span class="sp"></span>'+(keys?'<button type="button" class="btn sm" data-act="gd" data-gd="'+k+'">筛出 '+keys+" 条航线"+(keys>=50?"（最多 50）":"")+"</button>":"")+"</div>"+
   (w.length?"<details><summary>说明（"+w.length+" 条）</summary><ul class=\"reasons\">"+w.map(function(t){return "<li>"+esc(t)+"</li>";}).join("")+"</ul></details>":"")+"</div>";});
 var quiet=Object.keys(GUARD).filter(function(k){return !guardN(G[k]);});
 return section("兜底检查",'<div class="pad">'+rows.join("")+(quiet.length?'<div class="muted small" style="margin-top:8px">'+quiet.join("、")+" 未触发。I2–I5 是程序错误，I1 已把不合格的新增降为待观察，I6 只提醒、不改结论。</div>":"")+"</div>");
}
function drawOverview(){
 var c=S.closure,h=[guardSec()];
 h.push(section("数据源",dl([["航季",esc(M.season_label)+"（"+esc(M.season_start)+" ~ "+esc(M.season_end)+"）"],["计算时间",esc(D.meta_fmt.generated_at)],["生效时间",esc(D.meta_fmt.effective_time)],
  ["CAAC 计划","目标航司行 "+esc(M.plan_rows)+"，航段 "+esc(M.plan_legs)+"，班号 "+esc(M.plan_numbers)],
  ["VAMSYS","revision "+esc(M.vamsys_revision)+"（StorageRevision "+esc(M.vamsys_storage_revision)+"），航线 "+esc(M.vamsys_routes)+"，商业 "+esc(M.vamsys_commercial_routes)],
  ["FR24 缓存",esc(M.fr24_rows)+" 行；最新航班 "+esc(D.meta_fmt.fr24_latest)+"；最后抓取 "+esc(D.meta_fmt.fr24_last_fetch)]])));
 h.push(section("结论分类",grid(["类别","说明","数量","待确认","CSV"],D.cats.map(function(x){return ['<span class="mono">'+esc(x.code)+"</span>",esc(x.zh),x.n,x.rv||"",esc(x.csv||"只列报告")];}))));
 h.push(section("去向核账",dl([["结果",S.closure_ok?'<span class="pill ok">通过</span>':'<span class="pill bad">不平</span>'],["已决 / 应有",esc(c.decided)+" / "+esc(c.expected)],["重复去向",esc(c.duplicates.join(", ")||"无")]])));
 h.push(section("CSV 文件（按导入顺序）",D.csv.length?'<div class="pad">'+D.csv.map(function(x){return '<div class="mono">'+fileLink(x.name)+"</div>";}).join("")+"</div>":'<div class="pad muted">无需导入的变更</div>'));
 h.push(section("人工复核标记",grid(["标记","条数"],Object.keys(S.review_flags).map(function(k){return ['<span class="mono">'+esc(k)+"</span>",S.review_flags[k]];}))));
 audit(h);
 var names=Object.keys(M.thresholds||{});Object.keys(M.threshold_hits||{}).forEach(function(k){if(names.indexOf(k)<0)names.push(k);});
 h.push(section("阈值与命中",grid(["阈值","取值","命中航线"],names.map(function(k){var t=M.thresholds[k];return ['<span class="mono">'+esc(k)+"</span>",'<span class="mono">'+esc(t==null?"":JSON.stringify(t))+"</span>",esc(M.threshold_hits[k]==null?"":M.threshold_hits[k])];}))));
 VIEW.innerHTML=h.join("");
}

/* fleet use before / after, airports without a grade, airports missing from VAMSYS */
function audit(h){
 var A=D.audit;if(!A)return;
 function mono(x){return '<span class="mono">'+esc(x)+"</span>";}
 function routes(e){return e.routes.map(esc).join("；")+(e.more?" … 另 "+e.more+" 条":"");}
 if(A.fleets)h.push(section("机队使用情况（"+A.fleets.length+" 个 VAMSYS 机队）",grid(["机队 ID","机型","类别","飞机数","现航线数","执行后","规则内","备注"],A.fleets.map(function(f){
  return [mono(f.fleet_id),mono(f.type_code),esc(f.kind),f.aircraft,f.routes_now,f.routes_after===f.routes_now?f.routes_after:'<span class="pill warn">'+f.routes_after+"</span>",f.in_rules?"是":"否",esc(f.note)];}))));
 if(A.aliases){var SRC={manual:"手写",auto:"自动",builtin:"内置"},cf=A.alias_conflicts||[];
  h.push(section("机场别名（"+A.aliases.length+"）",(cf.length?'<div class="pad"><div class="note warn">'+icon("warn")+"<div><b>同一 IATA 对应多个 ICAO，未自动映射（"+cf.length+"）</b><ul>"+
   cf.map(function(c){return "<li>"+mono(c.code)+"（IATA "+mono(c.iata)+"）候选："+(c.candidates||[]).map(mono).join("、")+"</li>";}).join("")+"</ul></div></div></div>":"")+
   grid(["原代码","VAMSYS 代码","IATA","来源","影响航线"],A.aliases.map(function(a){return [mono(a.from)+'<span class="sub">'+esc(city(a.from))+"</span>",mono(a.to)+'<span class="sub">'+esc(city(a.to))+"</span>",mono(a.iata||"—"),
    '<span class="pill'+(a.source==="manual"?" run":"")+'">'+esc(SRC[a.source]||a.source)+"</span>",a.routes];}),"无生效的机场别名")));}
 if(A.unrated)h.push(section("未定级机场（"+A.unrated.length+" 个，机队暂按 4C 窄体池）",grid(["机场","名称","航线数","涉及航线"],A.unrated.map(function(e){return [mono(e.icao),esc(city(e.icao)),e.n,routes(e)];}))));
 h.push(section("VAMSYS 缺场（"+A.missing.length+"）",grid(["机场","名称","航线数","涉及航线","CSV","待确认"],A.missing.map(function(e){
  return [mono(e.icao),e.unlisted?'<span class="pill warn">未列入新增</span>':esc(e.name||city(e.icao)),e.n,routes(e),esc(e.csv),e.rv?"是":""];}))));
}

go(st.tab);
return {destroy:function(){document.removeEventListener("keydown",onKey);box.removeEventListener("click",onClick);box.removeEventListener("change",onChange);root.innerHTML="";}};
}

global.VccaReport={mount:mount,GUARD:GUARD,guardHits:guardHits,isGuardWarning:function(w){return GUARD_RE.test(w);},applyTheme:applyTheme,getTheme:getTheme,setTheme:setTheme,THEMES:THEMES,THEME_ZH:THEME_ZH,CAT:CAT,ICONS:ICONS,icon:icon,esc:esc,store:store,copyText:copyText};
})(window);
