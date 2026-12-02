/* vCCA web app — vanilla JS, no external dependencies. Hash routes:
   #/login #/overview #/jobs[/<id>] #/results[/<run>[?state]] #/data #/config #/help
   API: relative URLs (works behind a reverse proxy sub-path); writes carry X-VCCA-CSRF.
   Shared controls, icons and the result browser come from report.js / report.css. */
(function(){
"use strict";
var R=window.VccaReport,esc=R.esc,icon=R.icon,store=R.store;
var S={user:null,csrf:null,season:null,seasons:[],maxUpload:512,token:0,timers:[],dirty:false,lastHash:null,runState:{},report:null,status:null,svg:{}};
var NAV=[["overview","概览"],["jobs","运行"],["results","结果"],["data","数据"],["config","设置"],["help","说明"]];
var ROOT=document.getElementById("app");
Object.assign(R.ICONS,{
 play:'<path d="M7 4.5v15l12-7.5z"/>',
 fetch:'<path d="M7 18a5 5 0 0 1-.5-9.97A6 6 0 0 1 18 9a4.5 4.5 0 0 1-.5 9"/><path d="M12 12v8M9 17l3 3 3-3"/>',
 compute:'<rect x="5" y="5" width="14" height="14" rx="2"/><path d="M9 9h6v6H9z"/>',
 export:'<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6M12 18v-6M9 15l3 3 3-3"/>',
 flask:'<path d="M9 3h6M10 3v6L4.5 18.5A1.7 1.7 0 0 0 6 21h12a1.7 1.7 0 0 0 1.5-2.5L14 9V3"/>',
 upload:'<path d="M12 16V4M7 9l5-5 5 5M4 16v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3"/>',
 file:'<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6"/>',
 db:'<ellipse cx="12" cy="5.5" rx="8" ry="2.5"/><path d="M4 5.5v13c0 1.4 3.6 2.5 8 2.5s8-1.1 8-2.5v-13M4 12c0 1.4 3.6 2.5 8 2.5s8-1.1 8-2.5"/>',
 info:'<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/>',
 error:'<circle cx="12" cy="12" r="9"/><path d="M12 7.5v5.5M12 16.5h.01"/>',
 sun:'<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
 moon:'<path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"/>',
 auto:'<circle cx="12" cy="12" r="8.5"/><path d="M12 3.5v17a8.5 8.5 0 0 0 0-17z" fill="currentColor"/>',
 eye:'<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>'
});

/* ---------- helpers ---------- */
function $(sel,root){return (root||document).querySelector(sel);}
function $$(sel,root){return Array.prototype.slice.call((root||document).querySelectorAll(sel));}
function el(tag,cls,html){var e=document.createElement(tag);if(cls)e.className=cls;if(html!=null)e.innerHTML=html;return e;}
function pad(n){return (n<10?"0":"")+n;}
function num(n){return n==null?"—":Number(n).toLocaleString("en-US");}
function sum(o,pre){return Object.keys(o||{}).filter(function(k){return !pre||k.indexOf(pre)===0;}).reduce(function(a,k){return a+o[k];},0);}
function tzLabel(d){var o=-(d||new Date()).getTimezoneOffset(),s=o>=0?"+":"−";o=Math.abs(o);return "UTC"+s+Math.floor(o/60)+(o%60?":"+pad(o%60):"");}
/* file times in the browser's zone; run names and report times are UTC */
function fmtTime(ts,full){if(!ts)return "—";var d=new Date(ts*1000);
 return (full?d.getFullYear()+"-":"")+pad(d.getMonth()+1)+"-"+pad(d.getDate())+" "+pad(d.getHours())+":"+pad(d.getMinutes());}
function utcMs(s){var m=/^(\d{4})-(\d\d)-(\d\d)[ _T](\d\d):?(\d\d)/.exec(s||"");return m?Date.UTC(+m[1],m[2]-1,+m[3],+m[4],+m[5]):null;}
function utcText(ms,date){if(ms==null)return "—";var d=new Date(ms),t=pad(d.getUTCHours())+":"+pad(d.getUTCMinutes());return date===false?t:pad(d.getUTCMonth()+1)+"-"+pad(d.getUTCDate())+" "+t;}
function ago(ts){var s=Date.now()/1000-ts;return s<90?"刚刚":s<3600?Math.round(s/60)+" 分钟前":s<86400?Math.round(s/3600)+" 小时前":Math.round(s/86400)+" 天前";}
function fmtSize(n){if(n==null)return "—";var u=["B","KB","MB","GB"],i=0;while(n>=1024&&i<3){n/=1024;i++;}return (i?n.toFixed(1):n)+" "+u[i];}
function fmtDur(s){s=Math.round(s||0);if(s<60)return s+" 秒";var m=Math.floor(s/60);if(m<60)return m+" 分 "+pad(s%60)+" 秒";return Math.floor(m/60)+" 时 "+pad(m%60)+" 分";}
function q(obj){return Object.keys(obj).filter(function(k){return obj[k]!=null&&obj[k]!=="";}).map(function(k){return encodeURIComponent(k)+"="+encodeURIComponent(obj[k]);}).join("&");}
function sq(extra){var o={season:S.season};for(var k in extra)o[k]=extra[k];return q(o);}
function fileUrl(run,name){return "files/"+encodeURIComponent(S.season)+"/"+encodeURIComponent(run)+"/"+encodeURIComponent(name);}
function runHref(run,state){return "#/results/"+encodeURIComponent(run)+(state?"?"+state:"");}
function seasonLabel(){var s=S.seasons.filter(function(x){return x.name===S.season;})[0];return s?s.label||s.name:S.season||"";}
function errList(list){return list&&list.length?"<ul>"+list.map(function(e){return "<li>"+esc(e)+"</li>";}).join("")+"</ul>":"";}
function note(kind,html){return '<div class="note '+kind+'">'+icon(kind==="ok"?"check":kind==="bad"?"error":kind==="warn"?"warn":"info")+"<div>"+html+"</div></div>";}
function pill(kind,text){return '<span class="pill '+(kind||"")+'">'+text+"</span>";}
/* guard badge of a run (/api/runs guard = {I1: n, ...} or null): passed, or the rules that fired; links to the summary tab */
function guardPill(r){var hits=R.guardHits(r.guard);if(!r.guard)return "";
 if(!hits.length)return '<a class="pill ok gd" href="'+runHref(r.name,"tab=overview")+'" title="兜底检查 I1–I6 均未触发">兜底通过</a>';
 var bad=hits.some(function(x){return R.GUARD[x[0]][2]==="bad";});
 return '<a class="pill '+(bad?"bad":"warn")+' gd" href="'+runHref(r.name,"tab=overview")+'" title="'+esc(hits.map(function(x){var g=R.GUARD[x[0]];return x[0]+" "+g[0]+" "+x[1]+" 次（"+g[1]+"）";}).join("；"))+'">兜底 '+
  hits.map(function(x){return x[0]+"×"+x[1];}).join(" ")+"</a>";}
function head(title,en,desc,extra){return '<div class="phead"><div style="flex:1;min-width:260px"><h1>'+title+'</h1><span class="eb">'+en+"</span>"+(desc?'<p class="muted">'+desc+"</p>":"")+"</div>"+(extra||"")+"</div>";}
function h2(title,en){return '<div><h2>'+title+"</h2>"+(en?'<span class="eb">'+en+"</span>":"")+"</div>";}
/* the dashed route line with a plane at fraction f */
function track(f){var p=Math.max(0,Math.min(1,f))*100;return '<span class="track" aria-hidden="true"><i style="width:'+p+'%"></i><span style="left:clamp(0px,calc('+p+'% - 10px),calc(100% - 20px))">'+icon("plane","plane")+"</span></span>";}
function setTimer(fn,ms){var id=setInterval(fn,ms);S.timers.push(id);return id;}

function api(method,url,body,opts){
 opts=opts||{};var headers={},init={method:method,credentials:"same-origin",headers:headers};
 if(body!==undefined){headers["Content-Type"]="application/json";init.body=JSON.stringify(body);}
 if(method!=="GET"&&S.csrf)headers["X-VCCA-CSRF"]=S.csrf;
 return fetch(url,init).then(function(r){return r.text().then(function(t){
  var d;try{d=t?JSON.parse(t):{};}catch(e){d={error:t.slice(0,300)};}
  if(r.status===401&&!opts.noRedirect){S.user=null;S.csrf=null;if(location.hash!=="#/login"){S.after=location.hash;location.hash="#/login";}}
  if(!r.ok){var e=new Error(d.error||("HTTP "+r.status));e.status=r.status;e.data=d;throw e;}
  return d;});});
}
/* the logo files are inlined so their dark parts follow the text colour */
function paintSvg(root){$$("[data-svg]",root).forEach(function(x){var n=x.getAttribute("data-svg");
 if(!S.svg[n])S.svg[n]=fetch("static/"+n).then(function(r){return r.ok?r.text():"";});
 S.svg[n].then(function(t){x.innerHTML=t;var s=x.firstElementChild;if(s)s.setAttribute("aria-hidden","true");});});}

/* ---------- toasts (top right; errors and actions stay until closed) ---------- */
function toast(title,o){
 o=o||{};var T=$("#toasts");if(!T){T=el("div");T.id="toasts";document.body.appendChild(T);}
 var kind=o.kind||"ok",d=el("div","card toast "+kind,'<span class="ti">'+icon(kind==="bad"?"error":o.action?"plane":"check",o.action&&kind!=="bad"?"plane":"bold")+'</span><div style="flex:1;min-width:0"><b>'+esc(title)+"</b>"+(o.text?'<div class="muted">'+esc(o.text)+"</div>":"")+"</div>");
 d.setAttribute("role",kind==="bad"?"alert":"status");
 if(o.action){var a=el("button","btn sm pri",esc(o.action.label));a.type="button";a.onclick=function(){d.remove();o.action.fn();};d.appendChild(a);}
 var x=el("button","btn sm icon ghost",icon("x","sm"));x.type="button";x.setAttribute("aria-label","关闭");x.onclick=function(){d.remove();};d.appendChild(x);
 T.appendChild(d);while(T.children.length>4)T.firstChild.remove();
 if(kind!=="bad"&&!o.action)setTimeout(function(){d.remove();},4000);
}
function errToast(e,title){var x=e&&e.data&&e.data.errors;toast(title||"操作失败",{kind:"bad",text:(e&&e.message||String(e))+(x&&x.length?"："+x.join("；"):"")});}

/* ---------- dialog (replaces confirm()): resolves to the <dialog> when confirmed, else null ---------- */
function dialog(o){return new Promise(function(resolve){
 var d=el("dialog","dlg card"+(o.kind==="danger"?" danger":"")+(o.wide?" wide":""));
 d.setAttribute("aria-label",o.title);
 d.innerHTML='<form method="dialog"><div class="dlg-b"><h2>'+esc(o.title)+"</h2>"+(o.lead?'<p class="muted">'+esc(o.lead)+"</p>":"")+
  (o.items?"<ul>"+o.items.map(function(x){return "<li>"+esc(x)+"</li>";}).join("")+"</ul>":"")+
  (o.rows&&o.rows.length?'<dl class="kv">'+o.rows.map(function(x){return "<dt>"+esc(x[0])+"</dt><dd>"+esc(x[1])+"</dd>";}).join("")+"</dl>":"")+(o.body||"")+
  (o.check?'<label class="chk"><input type="checkbox" name="check"> '+esc(o.check)+"</label>":"")+'</div><div class="dlg-f">'+
  (o.ok?'<span class="muted small sp"><span class="kbd">Esc</span> 取消</span><button class="btn" value="cancel" formnovalidate'+(o.kind==="danger"?" autofocus":"")+">"+esc(o.cancel||"取消")+'</button><button class="btn '+(o.kind==="danger"?"solid-bad":"pri")+'" value="ok"'+(o.kind==="danger"?"":" autofocus")+">"+esc(o.ok)+"</button>":'<span class="sp"></span><button class="btn" value="cancel" autofocus>关闭</button>')+"</div></form>";
 document.body.appendChild(d);
 d.addEventListener("close",function(){var ok=d.returnValue==="ok";d.remove();resolve(ok?d:null);});
 d.showModal();
});}
function checked(d,name){var c=d&&d.querySelector('[name="'+name+'"]');return !!(c&&c.checked);}

/* ---------- drop-down menu ---------- */
var openMenu=null;
function closeMenu(){if(openMenu){openMenu.btn.setAttribute("aria-expanded","false");openMenu.el.remove();openMenu=null;}}
function menu(btn,html,onPick){
 if(openMenu&&openMenu.btn===btn){closeMenu();return;}closeMenu();
 var m=el("div","card pop menu",html);m.setAttribute("role","menu");document.body.appendChild(m);
 var r=btn.getBoundingClientRect(),w=m.offsetWidth;
 m.style.top=(r.bottom+window.scrollY+4)+"px";m.style.left=Math.max(8,Math.min(r.right-w,document.documentElement.clientWidth-w-8))+"px";
 m.onclick=function(e){var it=e.target.closest("[data-v]");if(it){closeMenu();onPick(it.getAttribute("data-v"));}else if(e.target.closest("a"))closeMenu();};
 openMenu={el:m,btn:btn};btn.setAttribute("aria-expanded","true");
 var first=m.querySelector("a,button");if(first)first.focus();
}
document.addEventListener("click",function(e){if(openMenu&&!openMenu.el.contains(e.target)&&!openMenu.btn.contains(e.target))closeMenu();},true);
document.addEventListener("keydown",function(e){if(e.key==="Escape"&&openMenu){var b=openMenu.btn;closeMenu();b.focus();e.stopPropagation();}},true);

/* ---------- theme ---------- */
function paintTheme(){var b=$("#themeBtn");if(!b)return;var t=R.getTheme();b.innerHTML=icon(t==="light"?"sun":t==="dark"?"moon":"auto");
 b.title="主题："+R.THEME_ZH[t];b.setAttribute("aria-label","切换主题（当前："+R.THEME_ZH[t]+"）");}
function cycleTheme(){var T=R.THEMES;R.setTheme(T[(T.indexOf(R.getTheme())+1)%3]);paintTheme();}

/* ---------- shell ---------- */
var BRAND='<span class="logo" data-svg="acv-logo.svg" role="img" aria-label="Air China Virtual 虚拟中国国际航空公司"></span><span class="vsep"></span><span class="brandtx"><b>航季计划</b><span class="eb">Season Planner</span></span>';
function shell(){
 ROOT.innerHTML='<header class="top"><div class="topin"><a class="brand" href="#/overview">'+BRAND+'</a><nav class="nav" aria-label="主导航">'+
  NAV.map(function(n){return '<a href="#/'+n[0]+'" data-nav="'+n[0]+'">'+n[1]+"</a>";}).join("")+'</nav><span class="sp"></span><div class="topr">'+
  '<a id="jobChip" class="pill run lg" hidden></a><button type="button" id="seasonBtn" class="btn sm seasonchip" aria-haspopup="menu" title="切换航季"></button>'+
  '<button type="button" id="themeBtn" class="btn icon ghost"></button><button type="button" id="userBtn" class="btn ghost userbtn" aria-haspopup="menu" aria-label="账户菜单：'+esc(S.user)+'"><span class="avatar">'+esc(S.user.charAt(0).toUpperCase())+'</span><span class="uname">'+esc(S.user)+"</span></button></div></div></header>"+
  '<main id="page" class="page"></main><aside id="jobPanel" class="card jobpanel" aria-label="当前任务" hidden></aside>';
 paintSvg(ROOT);paintTheme();paintSeason();
 $("#themeBtn").onclick=cycleTheme;
 $("#seasonBtn").onclick=function(){seasonMenu(this);};
 $("#userBtn").onclick=function(){menu(this,'<div class="menu-h">已登录：<b>'+esc(S.user)+'</b></div><button type="button" data-v="out">退出登录</button>',function(){
  api("POST","api/logout").catch(function(){}).then(function(){S.user=null;S.csrf=null;J.id=null;J.job=null;location.hash="#/login";});});};
 paintJob();jobTick();
}
function paintSeason(){var b=$("#seasonBtn");if(b){b.innerHTML="<span>"+esc(seasonLabel()||"无航季")+"</span>"+icon("down","sm");}}
function seasonMenu(btn){
 menu(btn,'<div class="menu-h">切换航季</div>'+S.seasons.map(function(s){return '<button type="button" data-v="'+esc(s.name)+'"'+(s.name===S.season?' class="on"':"")+">"+esc(s.label||s.name)+' <span class="muted mono small">'+esc(s.name)+"</span></button>";}).join("")+'<hr><a href="#/data">新建航季…</a>',
  function(v){if(v===S.season)return;confirmLeave().then(function(ok){if(!ok)return;S.season=v;store("vcca-season",v);S.status=null;S.runState={};paintSeason();
   if(location.hash.indexOf("#/results/")===0)location.hash="#/results";else route(true);});});
}
function loadSeasons(){return api("GET","api/seasons").then(function(d){S.seasons=d.seasons;var saved=store("vcca-season");
 function has(n){return S.seasons.some(function(s){return s.name===n;});}
 S.season=has(S.season)?S.season:has(saved)?saved:d.default;paintSeason();});}
function confirmLeave(){if(!S.dirty)return Promise.resolve(true);
 return dialog({title:"放弃未保存的修改？",lead:"设置页有尚未保存的修改，离开后会丢失。",ok:"放弃修改",cancel:"继续编辑",kind:"danger"}).then(function(d){if(d)S.dirty=false;return !!d;});}
window.addEventListener("beforeunload",function(e){if(S.dirty){e.preventDefault();e.returnValue="";}});

/* ---------- router ---------- */
function parseHash(){var h=location.hash||"#/overview",s=h.replace(/^#\/?/,""),i=s.indexOf("?"),path=(i<0?s:s.slice(0,i)).split("/");
 return {h:h,page:path[0]||"overview",arg:decodeURIComponent(path.slice(1).join("/")||""),query:i<0?"":s.slice(i+1)};}
function route(force){
 var p=parseHash();
 if(!force&&p.h===S.lastHash)return;
 if(S.dirty&&p.page!=="config"&&S.lastHash&&S.lastHash.indexOf("#/config")===0){
  history.replaceState(null,"",S.lastHash);confirmLeave().then(function(ok){if(ok)location.hash=p.h;});return;}
 S.lastHash=p.h;
 S.timers.forEach(clearInterval);S.timers=[];S.token++;J.subs=[];closeMenu();
 if(S.report){S.report.destroy();S.report=null;}
 if(p.page==="login"||!S.user){return showLogin();}
 if(!$("#page"))shell();
 var fn={overview:pageOverview,jobs:pageJobs,results:pageResults,data:pageData,config:pageConfig,help:pageHelp}[p.page];
 if(!fn){p.page="overview";fn=pageOverview;}
 $$(".nav a").forEach(function(a){var on=a.getAttribute("data-nav")===p.page;a.classList.toggle("on",on);if(on)a.setAttribute("aria-current","page");else a.removeAttribute("aria-current");});
 document.title=(NAV.filter(function(n){return n[0]===p.page;})[0]||[0,""])[1]+" · vCCA 航季计划";
 var P=$("#page");
 P.onclick=null;
 /* a refresh of the same page keeps the old content until the new data arrives */
 if(!force||P.getAttribute("data-page")!==p.page){P.className="page";P.innerHTML='<div class="loading muted"><span class="spin"></span> 加载中…</div>';window.scrollTo(0,0);}
 P.setAttribute("data-page",p.page);
 paintJob();
 try{fn(P,p.arg,S.token,p.query);}catch(e){P.innerHTML=note("bad",esc(e.message));}
}
window.addEventListener("hashchange",function(){route(false);});
function alive(tok){return tok===S.token;}
function fail(P,tok){return function(e){if(alive(tok)&&e.status!==401){P.innerHTML=note("bad",esc(e.message)+errList(e.data&&e.data.errors));}};}

/* ---------- login (never shows real data) ---------- */
var ROUTES=[[500,168,"ZSSS",8,4],[420,246,"ZGGG",-48,4],[440,258,"ZGSZ",8,4],[270,176,"ZUUU",-44,4],[300,196,"ZUCK",6,14],[334,142,"ZLXY",6,4],
 [210,122,"ZLXN",-42,4],[70,58,"ZWWW",8,4],[540,30,"ZYHB",8,4],[506,98,"ZYTL",8,4],[250,238,"ZPPP",-44,4],[392,268,"ZJHK",-48,4]];
function loginMap(){return '<svg viewBox="0 0 600 280" aria-hidden="true"><path class="grid" d="M0 70H600M0 140H600M0 210H600M150 0V280M300 0V280M450 0V280"/>'+
 ROUTES.map(function(r){return '<path class="flow" d="M430 92Q'+Math.round((430+r[0])/2+(r[1]-92)*.12)+" "+Math.round((92+r[1])/2-(r[0]-430)*.12)+" "+r[0]+" "+r[1]+'"/><circle cx="'+r[0]+'" cy="'+r[1]+'" r="3.5"/><text x="'+(r[0]+r[3])+'" y="'+(r[1]+r[4])+'">'+r[2]+"</text>";}).join("")+
 '<circle class="ring" cx="430" cy="92" r="14"/><circle class="hub" cx="430" cy="92" r="6"/><text class="hubt" x="446" y="84">ZBAA</text></svg>';}
function showLogin(){
 var p=$("#jobPanel");if(p)p.hidden=true;J.id=null;J.job=null;clearTimeout(J.timer);
 document.title="登录 · vCCA 航季计划";
 ROOT.innerHTML='<div class="occ"><section class="occ-brand" aria-label="航季计划"><div class="occ-top"><span class="brand">'+BRAND+'</span><span class="sp"></span>'+
  '<div class="clocks"><div><span>UTC</span><b class="mono utc" id="utcClock"></b></div><div><span>北京</span><b class="mono" id="bjtClock"></b></div></div></div>'+
  '<div class="occ-map">'+loginMap()+'</div><div class="muted small">仅限 Air China Virtual 授权成员使用</div></section>'+
  '<section class="occ-form" aria-label="登录"><form id="lf" class="card"><div><h1>登录</h1><span class="eb">Sign in</span></div>'+
  '<label class="field"><span>用户名</span><input class="in" type="text" id="lu" autocomplete="username" required></label>'+
  '<label class="field"><span>密码</span><span class="pw"><input class="in" type="password" id="lp" autocomplete="current-password" required><button type="button" class="btn sm icon ghost" id="lshow" aria-label="显示密码" aria-pressed="false">'+icon("eye")+"</button></span></label>"+
  '<div id="lerr"></div><button class="btn pri" type="submit">登录</button><p class="muted small">账号由管理员在服务器上创建：<span class="mono">vcca_plan.py web-user set &lt;名字&gt;</span></p></form>'+
  '<button type="button" id="themeBtn" class="btn icon ghost occ-theme"></button></section></div>';
 paintSvg(ROOT);paintTheme();$("#themeBtn").onclick=cycleTheme;
 function clock(){var d=new Date(),u=$("#utcClock");if(!u)return;u.innerHTML=pad(d.getUTCHours())+'<i class="blink">:</i>'+pad(d.getUTCMinutes());$("#bjtClock").textContent=pad((d.getUTCHours()+8)%24)+":"+pad(d.getUTCMinutes());}
 clock();setTimer(clock,1000);
 $("#lshow").onclick=function(){var i=$("#lp"),show=i.type==="password";i.type=show?"text":"password";this.setAttribute("aria-pressed",show);this.setAttribute("aria-label",show?"隐藏密码":"显示密码");};
 $("#lu").focus();
 $("#lf").onsubmit=function(e){e.preventDefault();var btn=$("#lf button[type=submit]");btn.disabled=true;
  api("POST","api/login",{username:$("#lu").value,password:$("#lp").value},{noRedirect:true}).then(function(d){
   S.user=d.user;S.csrf=d.csrf;return loadSeasons();}).then(function(){var to=S.after&&S.after!=="#/login"?S.after:"#/overview";S.after=null;ROOT.innerHTML="";S.lastHash=null;
   if(location.hash===to)route(true);else location.hash=to;})
  .catch(function(err){btn.disabled=false;$("#lerr").innerHTML='<div role="alert">'+note("bad",esc(err.message))+"</div>";});};
}

/* ---------- jobs: global watcher, panel and starting ---------- */
var CMD={run:"全流程",fetch:"抓取 FR24 航班记录",build:"计算",export:"导出",status:"状态检查",test:"运行测试"};
var J={id:null,job:null,log:"",next:0,done:false,busy:false,timer:0,subs:[],closed:false,collapsed:window.innerWidth<700};
function jobName(j){return j.cmd==="fetch"&&j.opts&&j.opts.dry_run?"抓取预览":CMD[j.cmd]||j.cmd;}
function running(){return J.job&&J.job.status==="running"?J.job:null;}
function stPill(j){return {running:pill("run",'<span class="spin"></span>运行中'),done:pill("ok","已完成"),failed:pill("bad","失败"+(j.rc!=null?" · 退出码 "+esc(j.rc):"")),
 cancelled:pill("warn","已停止"),interrupted:pill("bad","服务重启中断")}[j.status]||pill("",esc(j.status));}
function pct(p){return p?Math.min(100,100*p.done/Math.max(1,p.total)):0;}
function level(line){
 if(/Traceback|\bERROR\b|错误|^\s*失败 |登录失败|提前停止|\[任务失败|\bFAIL/.test(line))return "e";
 if(/\bWARN|警告|429|限流|!!|中断/.test(line))return "w";
 return /^\$ |^=== |^==== |\[任务|^完成 /.test(line)?"i":"";}
function logHtml(lines){return lines.map(function(l){var k=level(l);return k?'<span class="lvl-'+k+'">'+esc(l)+"</span>":esc(l);}).join("\n");}
function health(j,log){
 if(j.status==="failed")return ["bad","任务失败（退出码 "+j.rc+"），请查看日志。"];
 if(j.status==="cancelled")return ["warn","任务已停止。"];
 if(j.status==="interrupted")return ["bad","服务重启，任务中断。"];
 if(j.status==="done")return ["ok","已完成，用时 "+fmtDur(j.elapsed_s)+"。"];
 var n=(log.match(/429 限流/g)||[]).length,f=(log.match(/^\s*失败 /gm)||[]).length,x=[];
 if(n)x.push("限流 "+n+" 次，已自动降速重试");if(f)x.push(f+" 个目标查询失败，下次重试");
 if(/提前停止/.test(log))return ["bad","抓取提前停止，进度已保存。"];
 return [f?"warn":"ok",x.length?"运行中："+x.join("；")+"。":"运行正常。"];}
function follow(job){J.id=job.id;J.job=job;J.log="";J.next=0;J.done=false;J.closed=false;}
function jobTick(){
 clearTimeout(J.timer);if(!S.user||J.busy)return;J.busy=true;
 var p=J.id&&!J.done?api("GET","api/jobs/"+encodeURIComponent(J.id)+"?since="+J.next,undefined,{noRedirect:true}).then(function(d){
   if(d.job.id!==J.id)return;if(d.text)J.log+=d.text;J.next=d.next;J.job=d.job;
   if(d.job.status!=="running"){if(!d.text){J.done=true;finished(d.job);}else J.job=Object.assign({},d.job,{status:"running"});}
  }):api("GET","api/jobs?limit=1",undefined,{noRedirect:true}).then(function(d){if(d.current&&d.current.id!==J.id)follow(d.current);});
 p.catch(function(e){if(e.status===404){J.id=null;J.job=null;}}).then(function(){J.busy=false;paintJob();J.subs.forEach(function(f){f();});
  if(S.user)J.timer=setTimeout(jobTick,J.id&&!J.done?1200:5000);});
}
function finished(j){
 var name=jobName(j),page=parseHash().page,dry=j.opts&&j.opts.dry_run;
 if(j.status==="done"){
  var open=function(){location.hash=j.run_dir?runHref(j.run_dir):"#/jobs/"+j.id;};
  var act=j.cmd==="fetch"&&!dry?{label:"运行计算",fn:function(){startJob("build",{});}}:
   j.cmd==="build"&&j.run_dir?{label:"导出结果",fn:function(){startJob("export",{run:j.run_dir});}}:
   (j.cmd==="export"||j.cmd==="run")&&j.run_dir?{label:"打开结果",fn:open}:
   {label:"查看日志",fn:function(){location.hash="#/jobs/"+j.id;}};
  toast(j.cmd==="fetch"&&!dry?"FR24 抓取完成":name+"完成",{action:act,text:"用时 "+fmtDur(j.elapsed_s)+(j.progress&&!dry?" · "+num(j.progress.done)+" 个目标":"")});
 }else if(j.status==="cancelled")toast(name+"已停止",{text:"用时 "+fmtDur(j.elapsed_s)});
 else toast(name+"失败",{kind:"bad",text:"退出码 "+j.rc,action:{label:"查看日志",fn:function(){location.hash="#/jobs/"+j.id;}}});
 if(store("vcca-notify")&&window.Notification&&Notification.permission==="granted"){try{new Notification("vCCA 航季计划",{body:name+(j.status==="done"?"完成":j.status==="cancelled"?"已停止":"失败"),tag:j.id});}catch(e){}}
 S.status=null;
 /* pages showing data the job changed are reloaded (never the settings form being edited) */
 if(page==="overview"||page==="data"||page==="jobs"||(page==="results"&&(!parseHash().arg||j.cmd==="export"&&j.run_dir===parseHash().arg)))route(true);
}
function paintJob(){
 var P=$("#jobPanel"),chip=$("#jobChip"),j=J.job,run=running();
 if(chip){chip.hidden=!run;if(run){chip.href="#/jobs/"+run.id;chip.innerHTML='<span class="spin"></span><span>'+esc(run.cmd==="fetch"?"FR24 抓取中":jobName(run)+"运行中")+(run.progress?" · "+Math.floor(pct(run.progress))+"%":"")+"</span>";}}
 if(!P)return;
 var show=j&&(!J.done||!J.closed)&&parseHash().page!=="jobs";P.hidden=!show;document.body.classList.toggle("has-job",!!show);if(!show)return;
 if(P.getAttribute("data-id")!==j.id){P.setAttribute("data-id",j.id);
  P.innerHTML='<div class="jp-h"><span data-r="ic"></span><div style="flex:1;min-width:0"><b data-r="name"></b><div class="muted small" data-r="meta"></div></div>'+
   '<button type="button" class="btn sm icon ghost" data-r="fold"></button><button type="button" class="btn sm icon ghost" data-r="close" aria-label="关闭">'+icon("x")+'</button></div><div data-r="body"><div class="jp-b"><div data-r="prog"><div class="bar"><i></i></div><div class="jp-n"><span class="mono" data-r="count"></span><span class="muted" data-r="eta"></span></div></div><div data-r="health"></div></div>'+
   '<pre class="log" data-r="log"></pre><div class="muted small jp-b" data-r="hint"></div><div class="jp-f"><label class="chk" data-r="notifyl"><input type="checkbox" data-r="notify"> 完成时通知</label><span class="sp"></span><a class="btn sm" data-r="full">完整日志</a><button type="button" class="btn sm danger" data-r="stop">停止</button></div></div>';
  var r=function(n){return P.querySelector('[data-r="'+n+'"]');};
  r("fold").onclick=function(){J.collapsed=!J.collapsed;paintJob();};
  r("close").onclick=function(){J.closed=true;paintJob();};
  r("stop").onclick=function(){stopJob(J.job);};
  r("notifyl").hidden=!window.Notification;
  r("notify").checked=!!store("vcca-notify")&&window.Notification&&Notification.permission==="granted";
  r("notify").onchange=function(){var box=this;if(!box.checked){store("vcca-notify",null);return;}
   Notification.requestPermission().then(function(p){if(p==="granted")store("vcca-notify","1");else{box.checked=false;toast("浏览器未允许通知",{kind:"bad",text:"请在浏览器的网站设置里允许本站发送通知"});}});};
 }
 var g=function(n){return P.querySelector('[data-r="'+n+'"]');},live=j.status==="running",h=health(j,J.log),prog=live&&j.progress;
 g("ic").innerHTML=live?'<span class="spin info"></span>':icon(j.status==="done"?"check":j.status==="cancelled"?"warn":"error",j.status==="done"?"bold okc":"errc");
 g("name").textContent=jobName(j);
 g("meta").textContent=(live?"已运行 ":"用时 ")+fmtDur(j.elapsed_s)+" · "+(j.user||"—")+(J.collapsed&&prog?" · "+Math.floor(pct(prog))+"%":"");
 g("fold").innerHTML=icon("down",J.collapsed?"flip":"");g("fold").setAttribute("aria-label",J.collapsed?"展开":"收起");g("fold").setAttribute("aria-expanded",!J.collapsed);
 g("close").hidden=live;g("body").hidden=J.collapsed;g("prog").hidden=!prog;
 if(prog){g("prog").querySelector("i").style.width=pct(prog)+"%";g("count").textContent=num(prog.done)+" / "+num(prog.total);g("eta").textContent="预计剩余 "+prog.eta;}
 g("health").innerHTML=note(h[0],esc(h[1]));
 var lines=J.log.replace(/\s+$/,"").split("\n");g("log").innerHTML=logHtml(lines.slice(-6));
 g("hint").textContent=live&&j.cmd==="fetch"&&!(j.opts&&j.opts.dry_run)?"抓取完成后，请在「同步流程」第 3 步运行计算。":"";g("hint").hidden=!g("hint").textContent;
 g("full").href="#/jobs/"+j.id;g("stop").hidden=!live||j.cancel_requested;
}
function stopJob(j){if(!j)return;var net=j.cmd==="fetch"||j.cmd==="run",p=j.progress;
 dialog({title:"停止"+(j.cmd==="fetch"?"抓取":jobName(j))+"？",lead:p?"已完成 "+num(p.done)+" / "+num(p.total)+" 个目标。":"",
  items:net?["已抓取的数据会保留，下次从断点继续"].concat(j.cmd==="run"?["本次不再计算和导出"]:[]):["任务立即结束，可重新运行"],ok:j.cmd==="fetch"?"停止抓取":"停止任务",cancel:"继续运行",kind:"danger"})
 .then(function(ok){if(!ok)return;api("POST","api/jobs/"+encodeURIComponent(j.id)+"/cancel").then(function(){toast("已请求停止");jobTick();}).catch(errToast);});}
function startJob(cmd,opts){
 return api("POST","api/jobs",{cmd:cmd,season:S.season,opts:opts||{}}).then(function(d){follow(d.job);J.collapsed=window.innerWidth<700;paintJob();jobTick();toast("已开始："+jobName(d.job));return d.job;})
  .catch(function(e){if(e.status===409&&e.data&&e.data.job){follow(e.data.job);paintJob();jobTick();}errToast(e,"无法开始任务");return null;});
}
/* jobs that talk to FR24 are confirmed first */
function askJob(cmd,opts){
 opts=opts||{};if(cmd!=="run"&&(cmd!=="fetch"||opts.dry_run))return startJob(cmd,opts);
 return getStatus().then(function(d){return d;},function(){return null;}).then(function(d){
  var st=d&&d.ok&&d.cache&&d.cache.stats,rows=[];
  if(st)rows.push(["到期目标",num(st.stale_targets)+" 个"+(opts.flights||opts.regs||opts.boards?"（本次只抓指定目标）":"")]);
  rows.push(["运行期间","暂停保存设置与上传数据"]);
  return dialog({title:cmd==="run"?"开始全流程？":"开始抓取？",lead:cmd==="run"?"依次执行：抓取 FR24 → 计算 → 导出。":"访问 FR24，可能需要几十分钟，期间可以关闭页面。",rows:rows,
   check:cmd==="run"?"全机队注册号扫描（更完整，耗时更长）":null,ok:"开始"}).then(function(d){if(!d)return null;if(cmd==="run")opts.deep=checked(d,"check")||!!opts.deep;return startJob(cmd,opts);});
 });
}
function getStatus(force){
 if(S.status&&S.status.season===S.season&&!force&&Date.now()-S.status.at<30000)return Promise.resolve(S.status.d);
 var season=S.season;return api("GET","api/status?"+sq(force?{refresh:1}:{})).then(function(d){S.status={season:season,at:Date.now(),d:d};return d;});
}

/* ---------- overview ---------- */
function barcode(seed){var h=0,x=0,o=[];for(var i=0;i<seed.length;i++)h=(h*31+seed.charCodeAt(i))>>>0;
 while(x<130){h=(h*1103515245+12345)>>>0;var w=1+(h>>>16)%4;if(x+w>133)break;o.push('<rect x="'+x+'" width="'+w+'" height="30"/>');x+=w+1+(h>>>8)%3;}
 return '<svg class="barcode" aria-hidden="true" viewBox="0 0 133 30" preserveAspectRatio="none">'+o.join("")+"</svg>";}
function boardingPass(c,v){
 var s=utcMs(c.start_date+" 00:00"),e=utcMs(c.end_date+" 00:00"),days=Math.round((e-s)/864e5)+1,weeks=Math.ceil(days/7),now=Date.now();
 var week=now<s?0:Math.min(weeks,Math.floor((now-s)/6048e5)+1),f=(now-s)/(e+864e5-s);
 function md(x){return esc(x.slice(5).replace("-","/"));}
 var code="999 "+c.start_date.slice(2,4)+c.end_date.slice(2,4)+" "+pad(week)+pad(weeks);
 return '<div class="boarding" aria-label="航季日期"><div class="bp-head"><span class="wordmark" data-svg="acv-wordmark.svg" role="img" aria-label="Air China Virtual"></span><span class="sp"></span><span>Season pass · 航季</span></div><div class="bp-body"><div class="bp-main">'+
  '<div class="bp-row muted"><span>From 开始</span><span>To 结束</span></div><div class="bp-route"><b class="mono">'+md(c.start_date)+"</b>"+track(f)+'<b class="mono">'+md(c.end_date)+'</b></div><div class="bp-row muted"><span>'+esc(c.start_date.slice(0,4))+"</span><span>"+esc(c.end_date.slice(0,4))+"</span></div>"+
  '<dl class="bp-grid"><div><dt>航季编号</dt><dd class="mono">'+esc(c.season_name)+'</dd></div><div><dt>天数</dt><dd class="mono">'+days+'</dd></div><div><dt>VAMSYS 航线</dt><dd class="mono">'+(v.ok?num(v.counts.routes):"—")+"</dd></div></dl></div>"+
  '<div class="bp-stub"><div class="muted small">Week 周次</div><div class="mono bp-week">'+(week?pad(week):"—")+'<span class="muted">/'+pad(weeks)+"</span></div>"+barcode(c.season_name+c.start_date)+'<div class="mono bp-code" aria-hidden="true">'+code+"</div></div></div></div>";
}
function pageOverview(P,arg,tok){
 if(!S.season){P.innerHTML=head("概览","Overview")+'<div class="card empty"><b>还没有航季</b><span class="muted">在数据页新建航季并上传计划文件。</span><a class="btn sm pri" href="#/data">新建航季</a></div>';return;}
 Promise.all([getStatus(),api("GET","api/runs?"+sq())]).then(function(res){
  var d=res[0],runs=res[1].runs,latest=runs.filter(function(x){return x.exported;})[0];
  var info=latest?api("GET","api/runs/"+encodeURIComponent(latest.name)+"?"+sq()).catch(function(){return null;}):Promise.resolve(null);
  return info.then(function(i){if(alive(tok))drawOverview(P,d,runs,latest,i&&i.summary||{},tok);});
 }).catch(fail(P,tok));
}
function drawOverview(P,d,runs,latest,sum_,tok){
 if(!d.ok){P.innerHTML=head(esc(seasonLabel()),"Overview")+note("bad","<b>配置错误</b>"+errList(d.errors))+'<p><button type="button" class="btn pri" data-act="refresh">重新检查</button> <a class="btn" href="#/config">去设置页修改</a></p>';bindOv();return;}
 var c=d.config,pl=d.plan,v=d.vamsys,cr=d.credentials,ca=d.cache,st=ca.stats,built=runs.filter(function(x){return x.has_decisions;})[0];
 var nFiles=pl.files.filter(function(f){return f.exists;}).length,planOk=pl.ok&&!pl.error;
 var builtAt=built?utcMs(built.name)/1000:0,revNow=v.ok?v.revision:null,rev=sum_.vamsys_revision;
 var planNewer=built&&pl.files.some(function(f){return f.exists&&f.mtime>builtAt+90;}),fetchNewer=built&&st&&st.last_fetch_at>builtAt+90,vamsNewer=latest&&built&&latest.name===built.name&&rev!=null&&revNow!=null&&rev!==revNow;
 var stale=!built||planNewer||fetchNewer||vamsNewer,csvN=latest?latest.csv.length:0,review=latest?latest.needs_review||0:0;
 var missing=[!planOk&&"计划文件",!(v.ok)&&"VAMSYS 数据库",!cr.source&&"FR24 账号"].filter(Boolean);
 P.innerHTML='<section class="hero" aria-label="当前航季"><div class="hero-t"><h1>'+esc(c.season_label)+'</h1><p class="muted" id="heroText"></p><div class="row" id="heroBtns"></div></div>'+boardingPass(c,v)+"</section>"+
  '<section class="card flow" aria-label="同步流程"><div class="flow-h">'+h2("同步流程","Workflow")+'<span class="muted small">按顺序完成 5 步，本航季航线即同步至 VAMSYS</span><span class="sp"></span><button type="button" class="btn sm" data-job="run">'+icon("play","sm")+'运行全流程（1–4 步）</button></div><div id="flowTrack"></div><ol class="steps" id="steps"></ol></section>'+
  '<section aria-label="待处理" class="block">'+h2("待处理","Action required")+'<div class="card todo" id="todo"></div></section>'+
  '<div class="cols"><section class="card pad latest" aria-label="最近一次结果" id="latest"></section><section class="card pad sources" aria-label="数据源" id="sources"></section></div>';
 paintSvg(P);
 /* ----- hero + workflow (follow the running job) ----- */
 function drawFlow(){
  var j=running(),jc=j&&j.cmd,dry=j&&j.opts&&j.opts.dry_run;
  var phase=!j||dry?0:jc==="fetch"?2:jc==="build"?3:jc==="export"?4:jc==="run"?(j.run_dir?3:2):0;
  var done=[!missing.length,!!(st&&st.last_fetch_at)&&!st.stale_targets,!!built&&!stale,!!(built&&built.exported)&&!stale,false];
  var text=j?jobName(j)+"进行中"+(j.progress?"，预计 "+j.progress.eta+" 后完成":"")+(jc==="fetch"&&!dry?"，完成后请运行计算":"")+"。":
   missing.length?"还缺："+missing.join("、")+"。":!built?"本季尚未计算。":stale?"数据在上次计算后有更新，请运行计算。":!built.exported?"最新一次计算还没有导出。":csvN?"上次结果有 "+csvN+" 个 CSV 待导入 FlightOpsDesk。":"上次计算（"+utcText(builtAt*1000)+" UTC）之后数据没有变化，无需导入。";
  $("#heroText").innerHTML=esc(text)+(review?" 另有 <b>"+num(review)+" 条航线待确认</b>。":"");
  var main=review?'<a class="btn pri" href="'+runHref(latest.name,"tab=review")+'">确认 '+num(review)+" 条航线</a>":!j&&stale&&!missing.length?'<button type="button" class="btn pri" data-job="build">运行计算</button>':latest?'<a class="btn pri" href="'+runHref(latest.name)+'">查看结果</a>':'<a class="btn pri" href="#/data">管理数据</a>';
  $("#heroBtns").innerHTML=main+'<button type="button" class="btn" data-act="season">切换航季</button>';
  function step(n,title,pillHtml,body,btn){var on=phase===n,ok=!on&&done[n-1];
   return '<li class="step'+(on?" on":n===5?" manual":"")+'"><div class="step-h"><span class="num'+(on?" run":ok?" ok":"")+'">'+(on?'<span class="spin"></span>':ok?icon("check","sm bold"):n)+"</span><b>"+title+"</b>"+(on?pill("run","进行中"):pillHtml)+"</div>"+body+'<div class="step-f">'+btn+"</div></li>";}
  function line(t){return "<p>"+t+"</p>";}
  var prog=phase===2&&j.progress?'<div><div class="bar"><i style="width:'+pct(j.progress)+'%"></i></div><div class="small"><b>'+num(j.progress.done)+"</b> / "+num(j.progress.total)+" 个目标 · 剩余 "+esc(j.progress.eta)+"</div></div>":"";
  $("#steps").innerHTML=
   step(1,"准备数据",missing.length?pill("bad","缺 "+missing.length+" 项"):pill("ok","已就绪"),
    line(planOk?"CAAC 计划 "+nFiles+" 份"+(pl.rows!=null?"，共 "+num(pl.rows)+" 行":""):"CAAC 计划文件缺失或无法读取")+line(v.ok?"VAMSYS 数据库 "+ago(v.mtime)+"更新":"VAMSYS 数据库不可用")+line(cr.source?"FR24 账号已配置":"FR24 账号未配置"),'<a class="btn sm" href="#/data">管理数据</a>')+
   step(2,"抓取 FR24",st?st.stale_targets?pill("warn","待更新"):pill("ok","已是最新"):pill("","未抓取"),
    prog+line(st&&st.last_fetch_at?"最后抓取 "+utcText(st.last_fetch_at*1000)+" UTC":"尚未抓取")+(st?line(num(st.stale_targets)+" 个目标到期待抓"):""),
    phase===2?'<a class="btn sm" href="#/jobs/'+esc(j.id)+'">查看进度</a>':'<button type="button" class="btn sm" data-job="fetch"'+(j?" disabled":"")+">增量抓取</button> <button type=\"button\" class=\"btn sm ghost\" data-job=\"fetch\" data-dry"+(j?" disabled":"")+">预览</button>")+
   step(3,"计算",built&&!stale?pill("ok","已完成"):pill(built?"warn":"","待运行"),
    line(j&&jc==="fetch"&&!dry?"抓取完成后手动运行":stale&&built?"数据有更新，需要重新计算":"生成每条航线的结论")+line(built?"上次："+utcText(builtAt*1000)+" UTC":"尚无计算结果"),
    '<button type="button" class="btn sm'+(stale&&!j&&!missing.length?" dark":"")+'" data-job="build"'+(j?" disabled":"")+">运行计算"+(j&&phase!==3?"（"+(jc==="fetch"&&!dry?"抓取中":"任务运行中")+"）":"")+"</button>")+
   step(4,"导出",built&&built.exported&&!stale?pill("ok","已完成"):pill(built&&!built.exported?"warn":"","待运行"),
    line("生成导入用的 CSV")+line(latest?csvN?"上次结果 "+csvN+" 个 CSV":"上次结果无需导入":"尚无导出结果"),
    built&&!built.exported?'<button type="button" class="btn sm dark" data-job="export"'+(j?" disabled":"")+">导出最新计算</button>":latest?'<a class="btn sm" href="'+runHref(latest.name)+'">查看上次结果</a>':'<button type="button" class="btn sm" disabled>查看上次结果</button>')+
   step(5,"导入",csvN?pill("warn","待导入"):pill("","手动"),line("在 FlightOpsDesk 按 01 → 04 依次导入")+line("完成后上传新 workspaces.db 并重新计算核对"),'<a class="btn sm" href="#/data">上传 workspaces.db</a>');
  var at=phase||done.indexOf(false)+1||5;$("#flowTrack").innerHTML=track((at-1)*.2+.1);
 }
 drawFlow();J.subs.push(drawFlow);
 /* ----- to do ----- */
 var T=[];
 function todo(kind,title,text,btn){T.push('<div class="todo-i '+kind+'"><span class="ti">'+icon(kind==="ok"?"check":kind==="info"?"info":"warn",kind==="ok"?"bold":"")+'</span><div><b>'+title+'</b>'+(text?'<div class="muted small">'+text+"</div>":"")+"</div>"+(btn||"")+"</div>");}
 if(!planOk)todo("bad","CAAC 计划文件缺失或无法读取",esc(pl.error||pl.files.filter(function(f){return !f.exists;}).map(function(f){return f.name;}).join("、")),'<a class="btn sm" href="#/data">上传</a>');
 if(!v.ok)todo("bad","VAMSYS 数据库不可用",esc(v.error||"尚未上传 workspaces.db"),'<a class="btn sm" href="#/data">上传</a>');
 if(!cr.source)todo("bad","没有 FR24 账号","抓取无法登录。",'<a class="btn sm" href="#/config">填写账号</a>');
 c.warnings.forEach(function(w){todo("warn","配置警告",esc(w),'<a class="btn sm ghost" href="#/config">查看设置</a>');});
 if(v.ok&&v.unrated.length)todo("warn",v.unrated.length+" 个机场未定级",esc(v.unrated.join(", "))+"（暂按 4C 处理）",'<button type="button" class="btn sm" data-act="grades">去定级</button>');
 if(review){var flags=Object.keys(sum_.review_flags||{}),drop=flags.length===1&&flags[0]==="WEEKDAY_DROPPED";
  todo("warn",num(review)+" 条航线"+(drop?"建议删减班期":"待确认"),drop?"FR24 显示部分星期未执行，需逐条确认。":flags.map(function(k){return esc(k)+" "+sum_.review_flags[k];}).join(" · "),'<a class="btn sm pri" href="'+runHref(latest.name,"tab=review")+'">逐条确认</a>');}
 if(csvN)todo("warn",csvN+" 个 CSV 待导入 FlightOpsDesk","按 01 → 04 的顺序导入；「待复核」文件确认后再并入。",'<a class="btn sm" href="'+runHref(latest.name)+'">打开结果</a>');
 if(vamsNewer)todo("info","VAMSYS 数据已更新（revision "+esc(rev)+" → "+esc(revNow)+"）","重新计算后核对是否已全部导入。",'<button type="button" class="btn sm" data-job="build">运行计算</button>');
 if(latest)(latest.warnings||[]).filter(function(w){return !latest.guard||!R.isGuardWarning(w);}).forEach(function(w){todo("info",esc(w),"",'<a class="btn sm ghost" href="'+runHref(latest.name,/End Date/.test(w)?"tab=cat:RETIRE_REDUNDANT":"tab=overview")+'">查看</a>');});
 if(latest){var cl=sum_.closure;if(latest.closure_ok)todo("ok","核对通过",cl?"VAMSYS 中 "+num(cl.expected)+" 条航线均有对应结论，无遗漏或重复。":"");
  else todo("bad","去向核账不平",cl?"已决 "+num(cl.decided)+" / 应有 "+num(cl.expected):"",'<a class="btn sm" href="'+runHref(latest.name,"tab=overview")+'">查看</a>');}
 /* guard findings: one item (their texts are listed on the result's summary tab, not here) */
 var ghit=latest?R.guardHits(latest.guard):[],gerr=ghit.some(function(x){return R.GUARD[x[0]][2]==="bad";});
 if(ghit.length)todo(gerr?"bad":"warn",gerr?"兜底检查发现程序错误":"兜底检查有提醒",ghit.map(function(x){return esc(x[0]+" "+R.GUARD[x[0]][0]+" "+x[1]+" 次（"+R.GUARD[x[0]][1]+"）");}).join(" · ")+(gerr?"。I2–I5 不应出现，请先反馈再导入。":""),'<a class="btn sm" href="'+runHref(latest.name,"tab=overview")+'">查看</a>');
 $("#todo").innerHTML=T.join("")||'<div class="todo-i ok"><span class="ti">'+icon("check","bold")+"</span><div><b>没有待处理事项</b></div></div>";
 /* ----- latest result ----- */
 var L=$("#latest");
 if(latest){var counts=latest.counts||{},keys=Object.keys(counts).sort(function(a,b){return counts[b]-counts[a];}),total=sum(counts),zh=latest.cat_zh||{},cat=function(k){var c=R.CAT[k]||[k,k,"#7a828c"];return zh[k]?[c[0],zh[k],c[2]]:c;};
  L.innerHTML='<div class="row between">'+h2("最近一次结果","Latest result")+'<span class="muted mono small">'+utcText(utcMs(latest.name))+' UTC</span><span class="sp"></span><a class="btn sm" href="'+runHref(latest.name)+'">打开结果</a></div>'+
   '<div class="stats"><div><span>航线总数</span><b class="mono">'+num(total)+'</b></div><div class="'+(review?"warn":"")+'"><span>待确认</span><b class="mono">'+num(review)+'</b></div><div><span>CSV 导入行</span><b class="mono">'+num(sum(latest.csv_counts))+'</b></div><div><span>核对</span><b class="'+(latest.closure_ok?"okc":"errc")+'">'+(latest.closure_ok?"通过":"不平")+"</b></div></div>"+
   (latest.guard?'<div class="row small gdrow">'+guardPill(latest)+"</div>":"")+
   '<div class="catbar" role="img" aria-label="各类结论占比">'+keys.map(function(k){return '<i style="flex:'+counts[k]+' 1 0;background:'+cat(k)[2]+'" title="'+esc(cat(k)[1])+" "+counts[k]+'"></i>';}).join("")+"</div><ul class=\"cats\">"+
   keys.map(function(k){return '<li><a href="'+runHref(latest.name,"tab=cat:"+k)+'"><span class="dot" style="background:'+cat(k)[2]+'"></span>'+esc(cat(k)[1])+(k==="CHARTER"||k==="POSITIONING"?' <span class="muted">· 仅报告</span>':"")+'<span class="sp"></span><span class="mono">'+num(counts[k])+"</span></a></li>";}).join("")+"</ul>"+
   (latest.csv.length?'<div class="csvs">'+latest.csv.map(function(n){return '<a class="pill mono'+(n.indexOf("待复核")>=0?" warn":"")+'" href="'+fileUrl(latest.name,n)+'" download>'+esc(n)+"</a>";}).join("")+"</div>":"");
 }else L.innerHTML=h2("最近一次结果","Latest result")+'<div class="empty"><b>本航季暂无计算结果</b><span class="muted">运行一次全流程后，结果将显示在这里。</span><a class="btn sm pri" href="#/jobs">前往运行</a></div>';
 /* ----- sources ----- */
 function src(ok,name,text){return '<div class="src"><span class="dot '+ok+'"></span><div><dt>'+name+'</dt><dd class="muted">'+text+"</dd></div></div>";}
 $("#sources").innerHTML='<div class="row between">'+h2("数据源","Data sources")+'<span class="sp"></span><button type="button" class="btn sm ghost" data-act="refresh">刷新</button><button type="button" class="btn sm ghost" data-act="detail">明细</button></div><dl>'+
  src(planOk?"ok":"bad","CAAC 计划",nFiles+" / "+pl.files.length+" 份"+(pl.rows!=null?" · "+num(pl.rows)+" 行":""))+
  src(v.ok?(v.unrated.length?"warn":"ok"):"bad","VAMSYS",v.ok?num(v.counts.routes)+" 条航线 · "+ago(v.mtime)+"更新":esc(v.error||"尚未上传"))+
  src(st?(st.stale_targets?"warn":"ok"):"warn","FR24 缓存",st?num(st.rows)+" 条记录 · "+(st.stale_targets?'<span class="warnc">'+num(st.stale_targets)+" 个目标待更新</span>":"无到期目标"):esc(ca.stats_error||"尚未创建"))+
  src(cr.source?"ok":"bad","FR24 账号",cr.source?"已配置（"+(CRED[cr.source]||esc(cr.source))+"）":"未配置")+
  '</dl><p class="muted small">文件时间按本机时区（'+tzLabel()+"）显示；运行编号与报告时间为 UTC。</p>";
 function bindDetail(){dialog({title:"数据源明细",wide:true,body:statusDetail(d)});}
 bindOv();
 function bindOv(){P.onclick=function(e){var b=e.target.closest("[data-job],[data-act]");if(!b||!P.contains(b))return;
  var job=b.getAttribute("data-job"),act=b.getAttribute("data-act");
  if(job)askJob(job,job==="fetch"&&b.hasAttribute("data-dry")?{dry_run:true}:job==="export"?{run:built.name}:{});
  else if(act==="season"){e.stopPropagation();seasonMenu(b);}
  else if(act==="grades"){S.cfgKey="airport_grades";location.hash="#/config";}
  else if(act==="detail")bindDetail();
  else if(act==="refresh"){b.disabled=true;getStatus(true).then(function(){if(alive(tok))route(true);}).catch(errToast);}};}
}
var CRED={WEB:"网页设置",ENV:"环境变量"};
function statusDetail(d){
 var c=d.config,pl=d.plan,v=d.vamsys,cr=d.credentials,ca=d.cache,st=ca.stats;
 function kv(rows){return '<dl class="kv">'+rows.map(function(x){return "<dt>"+x[0]+"</dt><dd>"+x[1]+"</dd>";}).join("")+"</dl>";}
 return "<h3>航季</h3>"+kv([["起止",esc(c.start_date)+" ~ "+esc(c.end_date)+"（"+(c.dates_source==="config"?"设置":"由计划 FD23/FD24 推导")+"）"],["计划时区","UTC"+(c.plan_tz_offset_min>=0?"+":"")+c.plan_tz_offset_min/60],
   ["生效时间",esc(c.effective_time)+" UTC（"+esc(c.effective_time_mode)+"）"],["目标航司",esc(c.target_ops.join(", "))+"（货运 "+esc(c.cargo_ops.join(", ")||"无")+"）"],["运行记录",d.runs.count+" 次"+(d.runs.latest?"，最新 "+esc(d.runs.latest):"")]])+
  '<h3>CAAC 计划文件</h3><div class="scroll card"><table class="tbl"><tbody>'+pl.files.map(function(f){return "<tr><td>"+(f.exists?pill("ok","存在"):pill("bad","缺失"))+'</td><td class="wrap">'+esc(f.name)+"</td><td>"+(f.exists?fmtSize(f.size):"")+"</td><td>"+(f.exists?fmtTime(f.mtime):"")+"</td></tr>";}).join("")+"</tbody></table></div>"+
  (pl.rows!=null?kv([["各文件行数",Object.keys(pl.rows_by_file).map(function(k){return esc(k)+" "+pl.rows_by_file[k];}).join("<br>")],["航段",num(pl.legs)+"（"+pl.legs_by_op.map(function(x){return esc(x[0])+" "+x[1];}).join(", ")+"）"],["班号 / 航段组",pl.numbers+" / "+pl.groups],["单日行 / 去回程缺失",pl.single_day+" / "+pl.gaps],["FD23 / FD24 众数",esc(pl.fd23)+" / "+esc(pl.fd24)]]):"")+
  "<h3>VAMSYS</h3>"+(v.ok?kv([["文件",esc(v.path)+"（"+fmtSize(v.size)+"，"+fmtTime(v.mtime,true)+"）"],["工作区",esc(v.workspace_name)+" · revision "+v.revision+" · StorageRevision "+v.storage_revision],["机场 / 机队 / 飞机 / 航路",[v.counts.airports,v.counts.fleets,v.counts.aircraft,v.counts.routings].join(" / ")],["航线",v.counts.routes+"（商业 "+v.counts.commercial_routes+"，特殊 "+v.counts.special_routes+"，已设 End Date "+v.counts.routes_with_end_date+"）"],["按呼号前缀",Object.keys(v.counts.routes_by_op).map(function(k){return k+" "+v.counts.routes_by_op[k];}).join(", ")]]):note("bad",esc(v.error||("数据库不存在: "+v.path))))+
  "<h3>FR24 账号（只检查是否存在）</h3>"+kv(cr.checked.map(function(x){return [x.user&&x.password?pill("ok","可用"):x.user||x.password?pill("bad","不全"):pill("","无"),esc(x.path)];}))+
  "<h3>FR24 缓存</h3>"+kv([["目录",esc(ca.dir)],["fr24_cache.db",ca.db.exists?fmtSize(ca.db.size)+"，"+fmtTime(ca.db.mtime,true):"尚未创建"]].concat(st?[["记录",num(st.rows)],["最后抓取",esc(st.last_fetch_fmt||"无")],["目标",Object.keys(st.targets_by_priority).map(function(k){return k+" "+st.targets_by_priority[k];}).join(" · ")],["到期目标",st.stale_targets]]:[]));
}

/* ---------- jobs page ---------- */
var CMDS=[["日常"],["run","play","抓取 → 计算 → 导出 · 访问 FR24"],["fetch","fetch","获取各班号、各架飞机近期的实际起降记录；只刷新过期部分，已抓的不重复"],
 ["build","compute","生成本航季的航线结论"],["export","export","CSV 与结果页数据"],["检查"],["status","check","配置、计划文件、VAMSYS、账号、缓存"],["test","flask","规则与格式测试"]];
function pageJobs(P,arg,tok){
 P.innerHTML=head("运行任务","Operations","同一时间只运行一个任务；运行期间暂停保存设置与上传数据。")+'<div class="jobs"><aside class="cmds" aria-label="任务" id="cmds"></aside><div class="jobmain"><div id="jobview"></div><section aria-label="任务历史"><div class="row between">'+h2("任务历史","History")+'<span class="sp"></span><span class="muted small">时间按本机时区（'+tzLabel()+'）</span></div><div class="card scroll" id="hist"></div></section></div></div>';
 var sel=S.selCmd||"fetch",opts=S.jobOpts||(S.jobOpts={dry_run:true}),runs=[],stats=null,view=null;   /* options survive the reload after a job */
 function sw(name,label,hint){return '<label class="tg"><span>'+label+(hint?'<span class="muted small">'+hint+"</span>":"")+'</span><input type="checkbox" role="switch" class="sw" data-o="'+name+'"'+(opts[name]?" checked":"")+"></label>";}
 function field(name,label,ph){return '<label class="field"><span>'+label+'</span><input class="in" type="text" data-o="'+name+'" placeholder="'+ph+'" autocomplete="off" value="'+esc(opts[name]||"")+'"></label>';}
 function options(cmd){
  if(cmd==="fetch"){var s="";if(stats){var t=stats.targets_by_priority,keys=Object.keys(t),total=sum(t),bar=[["P0","从未抓过或失败","var(--red)"],["P1","结论未定","var(--gold)"],["P2","已稳定","var(--line)"]];
     s='<div class="muted small">目标 '+num(total)+" 个，其中 <b>"+num(stats.stale_targets)+'</b> 个到期待抓</div><div class="catbar">'+bar.filter(function(b){return t[b[0]];}).map(function(b){return '<i style="flex:'+t[b[0]]+' 1 0;background:'+b[2]+'"></i>';}).join("")+'</div><div class="prios small">'+
      bar.map(function(b){return '<span><i style="background:'+b[2]+'"></i>'+b[1]+' <b class="mono">'+num(t[b[0]]||0)+"</b></span>";}).join("")+keys.filter(function(k){return !/^P[012]$/.test(k);}).map(function(k){return "<span>"+esc(k)+" "+t[k]+"</span>";}).join("")+"</div>";}
   return s+sw("dry_run","只预览要抓哪些目标","不联网，不消耗请求")+sw("deep","逐架查询整个机队","能发现计划外航班，耗时更长；平时按设置定期自动执行")+sw("fleet_pages","刷新航司机队名单","先从 FR24 机队页更新注册号名单；平时按设置定期自动更新")+sw("search","按班号前缀搜索新航班","用于发现新开或改号的航班")+
    "<details"+(opts.flights||opts.regs||opts.boards?" open":"")+"><summary>只抓指定目标</summary>"+field("flights","班号","CA1234, CA5678")+field("regs","飞机注册号","B-2091")+field("boards","机场起降看板（ICAO）","ZBAA")+"</details>";}
  if(cmd==="run")return sw("deep","逐架查询整个机队","耗时更长");
  if(cmd==="export")return '<label class="field"><span>计算结果</span><select class="in" data-o="run"><option value="">最新一次</option>'+runs.filter(function(r){return r.has_decisions;}).map(function(r){return '<option'+(opts.run===r.name?" selected":"")+">"+esc(r.name)+"</option>";}).join("")+"</select></label>";
  if(cmd==="test")return sw("verbose","详细输出");
  return "";
 }
 function allowed(cmd){var keys={fetch:["dry_run","deep","fleet_pages","search","flights","regs","boards"],run:["deep"],export:["run"],test:["verbose"]}[cmd]||[],o={};keys.forEach(function(k){if(opts[k]!==undefined&&opts[k]!=="")o[k]=opts[k];});return o;}
 function startLabel(){return sel==="fetch"?(opts.dry_run?"开始预览":"开始抓取"):"开始";}
 function drawCmds(){
  var busy=!!running();
  $("#cmds").innerHTML=CMDS.map(function(c){if(c.length===1)return '<div class="grouplbl">'+c[0]+"</div>";var on=c[0]===sel;
   return '<div class="cmd'+(on?" on":"")+'"><button type="button" class="cmd-h" data-cmd="'+c[0]+'" aria-expanded="'+on+'"><span class="ci">'+icon(c[1])+'</span><span><b>'+CMD[c[0]]+'</b><span class="muted small">'+c[2]+"</span></span></button>"+
    (on?'<div class="cmd-o">'+options(c[0])+'<div class="row"><button type="button" class="btn pri" data-start'+(busy?" disabled":"")+">"+startLabel()+'</button><span class="muted small">'+(busy?"已有任务运行中":"航季 "+esc(S.season||""))+"</span></div></div>":"")+"</div>";}).join("");
 }
 $("#cmds").onclick=function(e){var h=e.target.closest("[data-cmd]");if(h){sel=S.selCmd=h.getAttribute("data-cmd");drawCmds();$('#cmds [data-cmd="'+sel+'"]').focus();return;}
  if(e.target.closest("[data-start]"))askJob(sel,allowed(sel)).then(function(j){if(j&&alive(tok)){location.hash="#/jobs/"+j.id;}});};
 $("#cmds").oninput=$("#cmds").onchange=function(e){var k=e.target.getAttribute("data-o");if(!k)return;opts[k]=e.target.type==="checkbox"?e.target.checked:e.target.value.trim();var b=$("#cmds [data-start]");if(b)b.textContent=startLabel();};
 drawCmds();
 getStatus().then(function(d){if(alive(tok)&&d.ok&&d.cache.stats){stats=d.cache.stats;drawCmds();}},function(){});
 api("GET","api/runs?"+sq()).then(function(d){if(alive(tok)){runs=d.runs;if(sel==="export")drawCmds();}},function(){});
 /* ----- history ----- */
 var hist=[];
 function drawHist(){
  $("#hist").innerHTML=hist.length?'<table class="tbl hist"><thead><tr><th>开始</th><th>任务</th><th>状态</th><th>用时</th><th>发起人</th><th>结果</th></tr></thead><tbody>'+hist.map(function(j){
   var cur=running();if(cur&&cur.id===j.id)j=cur;
   return '<tr data-id="'+esc(j.id)+'"'+(view&&view.id===j.id?' class="sel"':"")+'><td class="mono">'+fmtTime(j.started)+'</td><td><a href="#/jobs/'+esc(j.id)+'"><b>'+esc(jobName(j))+"</b></a>"+(j.season&&j.season!==S.season?' <span class="muted small">'+esc(j.season)+"</span>":"")+"</td><td>"+stPill(j)+'</td><td class="mono">'+fmtDur(j.elapsed_s)+"</td><td>"+esc(j.user)+"</td><td>"+(j.run_dir?'<a class="mono" href="'+runHref(j.run_dir)+'">'+esc(j.run_dir)+"</a>":'<span class="muted">'+esc(j.note||"—")+"</span>")+"</td></tr>";}).join("")+"</tbody></table>":'<div class="empty muted">还没有任务</div>';
 }
 $("#hist").onclick=function(e){var tr=e.target.closest("tr[data-id]");if(tr&&!e.target.closest("a"))location.hash="#/jobs/"+tr.getAttribute("data-id");};
 api("GET","api/jobs?limit=30").then(function(d){if(!alive(tok))return;hist=d.jobs;if(d.current&&d.current.id!==J.id){follow(d.current);jobTick();}
  var id=arg||(d.current&&d.current.id)||(hist[0]&&hist[0].id);
  if(id)show(id);else $("#jobview").innerHTML='<div class="card empty"><span class="muted">选择左侧任务开始运行；日志会显示在这里。</span></div>';
  drawHist();}).catch(fail($("#hist"),tok));
 /* ----- one job: header, progress, log with level filter / search ----- */
 function show(id){
  view={id:id,job:null,log:"",next:0,level:"",q:"",auto:true,drawn:-1,own:!(J.id===id)};
  var V=$("#jobview");
  V.innerHTML='<section class="card jobcard" aria-label="任务日志"><div class="jc-h"><div style="flex:1;min-width:240px"><div class="row"><b class="jc-t" data-r="name"></b><span data-r="st"></span></div><div class="muted mono small" data-r="args"></div></div><div class="muted small jc-m" data-r="meta"></div><a class="btn sm" data-r="res" hidden>查看结果</a><button type="button" class="btn sm danger" data-r="stop" hidden>停止</button></div>'+
   '<div class="jc-p" data-r="prog" hidden><div class="bar"><i></i></div><div class="row between small"><span data-r="count"></span><span class="muted" data-r="eta"></span></div></div>'+
   '<div class="jc-bar"><div class="seg" role="group" aria-label="日志级别" data-r="seg"></div><label class="vr-search"><span class="muted">'+icon("search","sm")+'</span><input type="search" data-r="q" aria-label="搜索日志" placeholder="在日志中查找"></label><span class="sp"></span><label class="chk"><input type="checkbox" data-r="auto" checked> 自动滚动</label><button type="button" class="btn sm" data-r="dl">下载日志</button></div><pre class="log" data-r="log" tabindex="0"></pre></section>';
  var g=function(n){return V.querySelector('[data-r="'+n+'"]');},mine=view;
  g("auto").onchange=function(){view.auto=this.checked;};
  g("q").oninput=function(){view.q=this.value.toLowerCase();view.drawn=-1;paint();};
  g("seg").onclick=function(e){var b=e.target.closest("[data-l]");if(!b)return;view.level=b.getAttribute("data-l");view.drawn=-1;paint();};
  g("dl").onclick=function(){var a=el("a");a.href=URL.createObjectURL(new Blob([view.log],{type:"text/plain;charset=utf-8"}));a.download="job-"+id+".log";document.body.appendChild(a);a.click();a.remove();setTimeout(function(){URL.revokeObjectURL(a.href);},1000);};
  g("stop").onclick=function(){stopJob(view.job);};
  function paint(){
   if(view!==mine||!alive(tok))return;var j=view.job;if(!j)return;
   g("name").textContent=jobName(j);g("st").innerHTML=stPill(j);g("args").textContent="vcca_plan.py "+(j.args||[]).join(" ");
   g("meta").innerHTML="开始 "+fmtTime(j.started)+" · "+(j.status==="running"?"已用 ":"用时 ")+fmtDur(j.elapsed_s)+"<br>发起人 "+esc(j.user||"—")+(j.note?" · "+esc(j.note):"");
   var live=j.status==="running",p=live&&j.progress;g("stop").hidden=!live||j.cancel_requested;g("res").hidden=live||!j.run_dir;if(j.run_dir)g("res").href=runHref(j.run_dir);
   g("prog").hidden=!p;if(p){g("prog").querySelector("i").style.width=pct(p)+"%";g("count").innerHTML='<b class="mono">'+num(p.done)+"</b> / "+num(p.total)+" 个目标 · "+Math.floor(pct(p))+"%";g("eta").textContent="预计剩余 "+p.eta;}
   if(view.drawn===view.log.length)return;view.drawn=view.log.length;
   var lines=view.log.replace(/\n$/,"").split("\n"),n={w:0,e:0};lines.forEach(function(l){var k=level(l);if(k in n)n[k]++;});
   g("seg").innerHTML=[["","全部"],["w","警告 "+n.w],["e","错误 "+n.e]].map(function(x){return '<button type="button" data-l="'+x[0]+'" aria-pressed="'+(view.level===x[0])+'">'+x[1]+"</button>";}).join("");
   var shown=lines.filter(function(l){return (!view.level||level(l)===view.level)&&(!view.q||l.toLowerCase().indexOf(view.q)>=0);}),L=g("log");
   L.innerHTML=shown.length>4000?'<span class="lvl-t">… 前 '+(shown.length-4000)+" 行请下载日志查看 …</span>\n"+logHtml(shown.slice(-4000)):logHtml(shown);
   if(view.auto)L.scrollTop=L.scrollHeight;
  }
  /* the running job is read by the global watcher; older jobs are fetched here */
  function pull(){if(view!==mine||!alive(tok))return;
   api("GET","api/jobs/"+encodeURIComponent(id)+"?since="+view.next).then(function(d){if(view!==mine||!alive(tok))return;view.job=d.job;view.log+=d.text;view.next=d.next;paint();
    if(d.text)pull();else if(d.job.status==="running"){follow(d.job);view.own=false;jobTick();}})
   .catch(function(e){if(view===mine&&alive(tok))V.innerHTML=note("bad",e.status===404?"没有这个任务":esc(e.message));});}
  function fromWatcher(){if(view!==mine||view.own||J.id!==id)return;view.job=J.job;view.log=J.log;paint();drawHist();}
  J.subs=[fromWatcher,function(){var b=$("#cmds [data-start]");if(b&&b.disabled!==!!running())drawCmds();}];
  if(view.own)pull();else fromWatcher();
  drawHist();
 }
}

/* ---------- results: list of runs ---------- */
function pageResults(P,arg,tok,query){if(arg)return pageRun(P,arg,tok,query);
 api("GET","api/runs?"+sq()).then(function(d){if(!alive(tok))return;
  var usable=d.runs.filter(function(r){return r.has_decisions;});
  var h=[head("计算结果","Results","每次计算生成一份结果，编号为计算时的 UTC 时间。",usable.length>1?'<button type="button" class="btn" data-act="compare" title="选两次计算，列出新增、消失和变化的航线结论">结果对比</button>':"")];
  if(!d.runs.length)h.push('<div class="card empty"><b>本航季暂无计算结果</b><span class="muted">运行一次全流程后，结果将显示在这里。</span><a class="btn sm pri" href="#/jobs">前往运行</a></div>');
  h.push('<div class="runs">');
  d.runs.forEach(function(r,i){var c=r.counts,t=utcMs(r.name),dt=new Date(t),csvRows=sum(r.csv_counts);
   function stat(label,v,cls){return '<div class="'+(cls||"")+'"><span>'+label+'</span><b class="mono">'+num(v)+"</b></div>";}
   h.push('<article class="card run'+(i===0?" latest":"")+'"><div class="when">'+(i===0?'<span class="pill red">最新</span>':"")+'<span class="mono time">'+utcText(t,false)+"</span><b>"+(dt.getUTCMonth()+1)+" 月 "+dt.getUTCDate()+' 日 · UTC</b><span class="mono muted small">'+esc(r.name)+'</span></div><div class="mid">'+
    (c?'<div class="stats five">'+stat("新增",sum(c,"CREATE"))+stat("调整",c.UPDATE||0)+stat("停用",sum(c,"RETIRE"))+stat("一致",sum(c,"KEEP"))+stat("待确认",r.needs_review||0,r.needs_review?"warn":"")+"</div>":'<div class="muted">'+(r.has_decisions?"已计算，尚未导出。":"没有决策文件，无法浏览结果。")+"</div>")+
    '<div class="row small">'+(r.closure_ok==null?"":r.closure_ok?pill("ok","核对通过"):pill("bad","核对不平"))+guardPill(r)+(c?'<span class="muted">CSV 导入行 '+num(csvRows)+(r.csv.length?" · "+r.csv.length+" 个文件":"")+"</span>":"")+(r.warnings||[]).filter(function(w){return !r.guard||!R.isGuardWarning(w);}).slice(0,1).map(function(w){return '<span class="muted">· '+esc(w)+"</span>";}).join("")+(r.exported_at?'<span class="muted">· 导出 '+utcText(utcMs(r.exported_at),false)+"</span>":"")+"</div>"+
    (r.csv.length?'<div class="csvs">'+r.csv.map(function(n){return '<a class="pill mono'+(n.indexOf("待复核")>=0?" warn":"")+'" href="'+fileUrl(r.name,n)+'" download>'+esc(n)+"</a>";}).join("")+"</div>":"")+'</div><div class="act">'+
    (r.has_decisions?'<a class="btn'+(i===0?" pri":"")+'" href="'+runHref(r.name)+'">打开结果</a>':'<a class="btn" href="'+runHref(r.name)+'">查看文件</a>')+(r.has_decisions&&!r.exported?'<button type="button" class="btn sm" data-export="'+esc(r.name)+'">导出</button>':"")+
    '<a class="btn sm" href="api/runs/'+encodeURIComponent(r.name)+"/zip?"+sq()+'" download>下载 zip</a></div></article>');});
  h.push("</div>");
  if(usable.length>1)h.push('<div class="hint">'+icon("info")+"<span>在任一结果中打开「与上次对比」，可逐条查看两次计算之间新增、消失和变化的结论。</span></div>");
  P.innerHTML=h.join("");
  P.onclick=function(e){var x=e.target.closest("[data-export]");if(x){startJob("export",{run:x.getAttribute("data-export")});return;}
   if(e.target.closest('[data-act="compare"]'))compare(usable);};
 }).catch(fail(P,tok));
}
function compare(runs){
 function opt(sel){return runs.map(function(r){return "<option"+(r.name===sel?" selected":"")+">"+esc(r.name)+"</option>";}).join("");}
 dialog({title:"结果对比",lead:"列出两次计算之间新增、消失和变化的航线结论。",ok:"对比",
  body:'<label class="field"><span>较早的结果</span><select class="in" name="a">'+opt(runs[1].name)+'</select></label><label class="field"><span>较新的结果</span><select class="in" name="b">'+opt(runs[0].name)+"</select></label>"})
 .then(function(d){if(!d)return;var a=d.querySelector("[name=a]").value,b=d.querySelector("[name=b]").value;
  if(a===b){toast("请选择两次不同的结果",{kind:"bad"});return;}if(a>b){var t=a;a=b;b=t;}location.hash=runHref(b,"tab=diff&prev="+encodeURIComponent(a));});
}

/* ---------- results: one run ---------- */
function pageRun(P,run,tok,query){
 if(!query&&S.runState[run])query=S.runState[run];
 var prev=new URLSearchParams(query).get("prev")||"auto";
 Promise.all([api("GET","api/runs/"+encodeURIComponent(run)+"?"+sq()),getStatus().catch(function(){return null;})]).then(function(res){if(!alive(tok))return;
  var info=res[0],status=res[1],s=info.summary,csv=info.files.filter(function(f){return f.kind==="csv";}),other=info.files.filter(function(f){return f.kind!=="csv";}),t=utcMs(run),bj=new Date(t+288e5);
  var rev=status&&status.ok&&status.vamsys.ok?status.vamsys.revision:null,cl=s&&s.closure;
  P.className="page wide";
  P.innerHTML='<div class="runhead"><div style="flex:1;min-width:280px"><nav aria-label="位置" class="small"><a href="#/results">结果</a> <span class="muted">/</span> <span class="mono muted">'+esc(run)+"</span></nav>"+
   "<h1>"+utcText(t)+' UTC 计算结果 <span class="muted">北京时间 '+pad(bj.getUTCHours())+":"+pad(bj.getUTCMinutes())+'</span></h1><div class="row small">'+
   (s?(s.closure_ok?pill("ok",icon("check","sm bold")+"核对通过"+(cl?" "+num(cl.decided)+" / "+num(cl.expected):"")):pill("bad","核对不平"+(cl?" "+num(cl.decided)+" / "+num(cl.expected):""))):"")+
   (s&&rev!=null?rev===s.vamsys_revision?'<span class="muted">VAMSYS 无变动</span>':pill("warn","VAMSYS 已更新（revision "+esc(s.vamsys_revision)+" → "+esc(rev)+"）"):"")+"</div></div>"+
   (!s?pill("warn lg","未导出"):csv.length?'<span class="pill warn lg">'+csv.length+" 个 CSV 待导入</span>":'<span class="pill lg" title="这次计算没有生成需要导入 FlightOpsDesk 的 CSV">无需导入</span>')+
   '<button type="button" class="btn sm" data-act="dl" aria-haspopup="menu">下载'+icon("down","sm")+"</button>"+(info.has_decisions?'<button type="button" class="btn sm'+(s?" ghost":" pri")+'" data-act="export">'+(s?"重新导出":"导出")+"</button>":"")+'</div><div id="rep"></div>';
  $('[data-act="dl"]',P).onclick=function(){
   var h=['<div class="menu-h">FlightOpsDesk 导入顺序</div>'];
   if(!csv.length)h.push('<div class="menu-n">无 CSV</div>');
   csv.forEach(function(f){h.push('<a href="'+fileUrl(run,f.name)+'" download><span class="mono">'+esc(f.name)+'</span><span class="muted small">'+fmtSize(f.size)+"</span></a>");});
   if(csv.some(function(f){return f.name.indexOf("待复核")>=0;}))h.push('<div class="menu-n">「待复核」文件确认后再并入主 CSV</div>');
   h.push('<hr><a href="api/runs/'+encodeURIComponent(run)+"/zip?"+sq()+'" download>全部文件（zip）</a>');
   if(info.has_decisions)h.push('<a href="api/runs/'+encodeURIComponent(run)+"/report.html?"+sq()+'" download>离线报告（html）</a>');
   if(other.length)h.push('<hr><div class="menu-h">运行目录里的其他文件</div>');
   other.forEach(function(f){h.push('<a href="'+fileUrl(run,f.name)+'" download><span>'+esc(f.name)+'</span><span class="muted small">'+fmtSize(f.size)+"</span></a>");});
   if(info.log_tail)h.push('<button type="button" data-v="log">查看运行日志</button>');
   menu(this,h.join(""),function(){dialog({title:"run.log",wide:true,body:'<pre class="log">'+logHtml(info.log_tail.split("\n"))+"</pre>"});});};
  var ex=$('[data-act="export"]',P);if(ex)ex.onclick=function(){
   if(!s){startJob("export",{run:run});return;}
   dialog({title:"重新导出 "+run+"？",lead:"覆盖这次结果的 CSV 和结果页数据，计算结论不变。",ok:"重新导出"}).then(function(ok){if(ok)startJob("export",{run:run});});};
  var box=$("#rep");
  if(!info.has_decisions){box.innerHTML=note("warn","这次运行没有决策文件，无法浏览结果。");return;}
  mountRun(box,info,tok,query,prev);
 }).catch(fail(P,tok));
}
/* table rows first; the per-row detail (2/3 of the data) only when a detail is opened; another comparison run only
   fetches the diff */
function mountRun(box,info,tok,query,prev){
 var run=info.name,base="api/runs/"+encodeURIComponent(run),payload=null,detail=null,state=query;
 function save(s){state=s;var full=s+(prev!=="auto"?(s?"&":"")+"prev="+encodeURIComponent(prev):"");S.runState[run]=full;
  var h=runHref(run,full);history.replaceState(null,"",h);S.lastHash=h;}
 function mount(){if(S.report)S.report.destroy();if(detail)payload.detail=detail;
  S.report=R.mount(box,payload,{header:false,state:state,onState:save,fileUrl:function(n){return fileUrl(run,n);},diffRuns:info.earlier_runs,
   notify:function(m){toast(m);},
   loadDetail:function(){return api("GET",base+"/report/detail?"+sq()).then(function(d){detail=d;return d;});},
   onDiffChange:function(p){prev=p;var u=new URLSearchParams(state);u.set("tab","diff");state=u.toString().replace(/%3A/g,":");loadDiff();}});}
 function loadDiff(){if(S.report){S.report.destroy();S.report=null;}box.innerHTML='<div class="loading muted"><span class="spin"></span> 对比中…</div>';
  api("GET",base+"/diff?"+sq({prev:prev})).then(function(d){if(!alive(tok))return;payload.diff=d.diff;mount();}).catch(fail(box,tok));}
 box.innerHTML='<div class="loading muted"><span class="spin"></span> 加载结果…</div>';
 api("GET",base+"/report?"+sq()).then(function(d){if(!alive(tok))return;payload=d;
  if(prev!=="auto"&&(!d.diff||d.diff.prev_run!==prev))loadDiff();else mount();}).catch(fail(box,tok));
}

/* ---------- data ---------- */
function upload(url,file,onProgress){var x=new XMLHttpRequest();var p=new Promise(function(resolve,reject){
 x.open("POST",url);x.setRequestHeader("X-VCCA-CSRF",S.csrf||"");x.setRequestHeader("X-Filename",encodeURIComponent(file.name));
 x.setRequestHeader("Content-Type","application/octet-stream");
 x.upload.onprogress=function(e){if(e.lengthComputable&&onProgress)onProgress(e.loaded/e.total);};
 x.onload=function(){var d;try{d=JSON.parse(x.responseText);}catch(e){d={error:x.responseText};}if(x.status>=200&&x.status<300)resolve(d);else{var er=new Error(d.error||("HTTP "+x.status));er.status=x.status;er.data=d;reject(er);}};
 x.onerror=function(){reject(new Error("网络错误"));};x.onabort=function(){var e=new Error("已取消上传");e.aborted=true;reject(e);};x.send(file);});
 return {done:p,abort:function(){x.abort();}};}
function drop(id,accept,title,hint,busy){return '<div class="drop'+(busy?" off":"")+'" data-drop="'+id+'"><span class="di">'+icon("upload")+'</span><div><b>'+title+'</b> 或 <label class="link">选择文件<input type="file" accept="'+accept+'"'+(busy?" disabled":"")+'></label><div class="muted small">'+hint+'</div></div></div><div data-up="'+id+'" aria-live="polite"></div>';}
function newSeasonCard(){return '<section class="card pad newseason" aria-label="新建航季">'+h2("新建航季","New season")+'<p class="muted small">新建航季文件夹并生成 season.toml，然后上传计划文件、在设置页填写名称与日期。</p><div class="fields"><label class="field"><span>文件夹名</span><input class="in" type="text" id="nsname" placeholder="例如 2027-1"></label><label class="field"><span>season.toml</span><select class="in" id="nsfrom"><option value="">新建（精简模板）</option>'+
 S.seasons.map(function(s){return '<option value="'+esc(s.name)+'">复制自 '+esc(s.name)+"</option>";}).join("")+'</select></label></div><div class="row"><button type="button" class="btn pri" id="nscreate">新建航季</button><span class="muted small">新航季首次抓取约 30–40 分钟</span></div></section>';}
function bindNewSeason(){$("#nscreate").onclick=function(){var n=$("#nsname").value.trim();if(!n){toast("请填写文件夹名",{kind:"bad"});return;}
 api("POST","api/seasons",{name:n,copy_from:$("#nsfrom").value}).then(function(r){toast("已新建航季 "+r.season,{text:r.next});S.season=r.season;store("vcca-season",r.season);S.status=null;
  return loadSeasons().then(function(){route(true);});}).catch(function(e){errToast(e,"新建失败");});};}
function pageData(P,arg,tok){
 if(!S.season){P.innerHTML=head("数据文件","Data sources")+note("warn","$VCCA_HOME/seasons 下还没有航季，请先新建一个。")+newSeasonCard();bindNewSeason();return;}
 api("GET","api/data?"+sq()).then(function(d){if(!alive(tok))return;var v=d.vamsys,c=d.cache,busy=d.busy,cur=running();
  var h=[head("数据文件","Data sources","计算所用的三类数据。上传前会校验格式，旧文件自动备份。")];
  if(S.flash){h.push(S.flash);S.flash=null;}
  if(busy)h.push('<div class="note warn" role="status">'+icon("warn")+'<div style="flex:1"><b>'+(cur?esc(jobName(cur))+"运行中":"有任务运行中")+"</b>，完成后才能上传文件或切换工作区。</div><a href=\"#/jobs\"><b>查看任务</b></a></div>");
  var nExist=d.plan_files.filter(function(f){return f.exists;}).length,newest=Math.max.apply(null,d.plan_files.map(function(f){return f.mtime||0;}).concat(0));
  function sum_(ok,ic,label,value,sub,id){return '<div class="sumc"><span class="si '+ok+'">'+icon(ic,ic==="plane"?"plane":"")+'</span><div><div class="muted small">'+label+'</div><div class="big" id="'+id+'v">'+value+'</div><div class="muted small" id="'+id+'s">'+sub+"</div></div></div>";}
  h.push('<div class="card summary">'+sum_(nExist?"ok":"bad","file","CAAC 计划",nExist+" 份",newest?"最近更新 "+fmtTime(newest):"尚未上传","sp")+
   sum_(v.revision!=null?"ok":"bad","db","VAMSYS 数据库",v.revision!=null?"rev "+esc(v.revision):v.exists?"需选择工作区":"未上传",v.exists?ago(v.mtime):"","sv")+
   sum_(c.exists?"ok":"warn","plane","FR24 缓存",c.exists?fmtSize(c.size):"尚未创建",c.exists?"更新于 "+fmtTime(c.mtime):"首次抓取时创建","sc")+"</div>");
  var ws=v.workspaces,sel=v.workspace_id&&ws.some(function(x){return x.id===v.workspace_id;})?v.workspace_id:v.selected;
  function backups(list){return list.length?'<ul class="files">'+list.map(function(b){return '<li><span class="mono">'+esc(b.name)+'</span><span class="muted">'+fmtSize(b.size)+"</span></li>";}).join("")+"</ul>":'<div class="muted small">暂无备份</div>';}
  h.push('<div class="cols data"><section class="card pad" aria-label="VAMSYS 数据库">'+h2("VAMSYS 数据库","VAMSYS")+'<dl class="kv"><dt>文件</dt><dd class="mono">'+esc(v.path)+"</dd><dt>大小 / 时间</dt><dd>"+(v.exists?fmtSize(v.size)+" · "+fmtTime(v.mtime,true):pill("bad","不存在"))+"</dd>"+
   (v.revision!=null?"<dt>版本</dt><dd>revision "+esc(v.revision)+"（StorageRevision "+esc(v.storage_revision)+"）</dd>":"")+"<dt>当前工作区</dt><dd class=\"mono\">"+(v.workspace_id?esc(v.workspace_id)+(v.workspace_source==="season"?" "+pill("warn","本航季"):""):pill("bad","未设置"))+"</dd>"+(v.error?'<dt>读取</dt><dd class="errc">'+esc(v.error)+"</dd>":"")+"</dl>"+
   (ws.length?'<h3>工作区</h3><div class="row"><select class="in" id="wsel" aria-label="工作区" style="flex:1 1 240px">'+ws.map(function(w){return '<option value="'+esc(w.id)+'"'+(w.id===sel?" selected":"")+">"+esc(w.name)+" · "+num(w.routes)+" 条航线 · rev "+esc(w.revision)+"</option>";}).join("")+'</select><button type="button" class="btn" id="wsave">保存到全局设置</button></div><div class="mono muted small" id="wid"></div><div id="rws"></div>':"")+
   "<h3>上传新版本</h3>"+drop("db",".db,.sqlite,application/octet-stream","拖入 workspaces.db","上限 "+d.max_upload_mb+" MB · 只保留本工具用到的三张表，不保存 secrets",busy)+
   '<h3>备份 <span class="muted small">保留最近 5 份</span></h3>'+backups(v.backups)+"</section>");
  h.push('<section class="card pad" aria-label="CAAC 计划文件">'+h2("CAAC 计划文件","CAAC schedule")+'<p class="mono muted small">'+esc(d.season_dir)+'</p><div class="scroll card"><table class="tbl"><thead><tr><th>文件</th><th>状态</th><th>大小</th><th>修改</th></tr></thead><tbody>'+
   d.plan_files.map(function(f){return '<tr><td class="wrap">'+esc(f.name)+"</td><td>"+(!f.exists?pill("bad","缺失"):f.configured?pill("ok","已配置"):pill("","未配置"))+'</td><td class="mono">'+(f.exists?fmtSize(f.size):"")+'</td><td class="mono">'+(f.exists?fmtTime(f.mtime):"")+"</td></tr>";}).join("")+"</tbody></table></div>"+
   "<h3>上传计划文件</h3>"+drop("xls",".xls,application/vnd.ms-excel","拖入 .xls","Excel 97-2003 格式；同名文件先备份到 .plan_history/",busy)+'<label class="chk"><input type="checkbox" id="fadd" checked> 上传后加入本航季的计划文件列表</label></section>');
  h.push('<section class="card pad" aria-label="FR24 缓存">'+h2("FR24 缓存","FR24 cache")+'<dl class="kv"><dt>文件</dt><dd class="mono">'+esc(c.path)+"</dd><dt>大小 / 时间</dt><dd>"+(c.exists?fmtSize(c.size)+" · "+fmtTime(c.mtime,true):"尚未创建（首次抓取时创建）")+'</dd><dt>内容</dt><dd id="ccontent">—</dd></dl><h3>从其他服务器导入</h3>'+drop("cache",".db,application/octet-stream","拖入 fr24_cache.db","先校验结构；当前文件备份，保留最近 3 份",busy)+
   (c.backups.length?'<h3>备份</h3>'+backups(c.backups):"")+"</section>");
  h.push(newSeasonCard()+"</div>");
  P.innerHTML=h.join("");
  getStatus().then(function(s){if(!alive(tok)||!s.ok)return;var pl=s.plan,st=s.cache.stats;
   if(pl.rows!=null)$("#spv").textContent=pl.files.filter(function(f){return f.exists;}).length+" 份 · "+num(pl.rows)+" 行";
   if(s.vamsys.ok)$("#svs").textContent=num(s.vamsys.counts.routes)+" 条航线 · "+ago(s.vamsys.mtime);
   if(st){$("#scv").textContent=num(st.rows)+" 条";$("#scs").textContent=st.stale_targets?num(st.stale_targets)+" 个目标待更新":"无到期目标";
    $("#ccontent").textContent=num(st.rows)+" 条记录 · 目标 "+num(sum(st.targets_by_priority))+" 个 · 最后抓取 "+(st.last_fetch_fmt||"无");}},function(){});
  var SKIP=["ok","next","config","backup","path","name","workspaces","selected","configured","needs_selection","dropped_tables"];
  var KEY={rows:"行数",sheets:"工作表",size:"大小",workspace_name:"工作区",revision:"revision",storage_revision:"StorageRevision",routes:"航线",targets:"目标"};
  var targets={db:{what:"VAMSYS 数据库",url:function(){return "api/upload/vamsys?"+sq();}},xls:{what:"计划文件",url:function(){return "api/upload/plan?"+sq({add:$("#fadd").checked?"1":""});}},cache:{what:"FR24 缓存",url:function(){return "api/upload/fr24cache?"+sq();}}};
  function send(id,file){var t=targets[id],R_=$('[data-up="'+id+'"]',P);if(!file||busy)return;
   if(file.size>d.max_upload_mb*1048576){toast("上传失败",{kind:"bad",text:"文件 "+fmtSize(file.size)+"，超过 "+d.max_upload_mb+" MB 上限；原文件未改动"});return;}
   dialog({title:"上传"+t.what+"？",lead:file.name+"（"+fmtSize(file.size)+"）",items:id==="xls"?["同名文件会替换，旧版本先备份"]:["校验通过后替换当前的"+t.what,"当前文件自动备份"],ok:"上传"}).then(function(ok){if(!ok||!alive(tok))return;
    R_.innerHTML='<div class="card upc"><div class="row"><span class="spin info"></span><div style="flex:1;min-width:0"><b class="mono">'+esc(file.name)+'</b> <span class="muted">'+fmtSize(file.size)+'</span></div><span class="mono" data-r="pc">0%</span><button type="button" class="btn sm icon ghost" aria-label="取消上传">'+icon("x","sm")+'</button></div><div class="bar"><i style="width:0"></i></div><div class="muted small" data-r="ph">上传后自动校验</div></div>';
    var up=upload(t.url(),file,function(p){var pc=(p*100).toFixed(0)+"%",b=R_.querySelector(".bar i");if(!b)return;b.style.width=pc;R_.querySelector('[data-r="pc"]').textContent=pc;if(p>=1){R_.querySelector('[data-r="ph"]').textContent="正在校验…";R_.querySelector("button").hidden=true;}});
    R_.querySelector("button").onclick=up.abort;
    up.done.then(function(r){
     S.flash=note("ok","<b>"+t.what+"已更新</b>"+(r.backup?"（旧文件备份为 "+esc(r.backup)+"）":"")+"<br>"+esc(Object.keys(r).filter(function(k){return SKIP.indexOf(k)<0&&r[k]!=null;}).map(function(k){return (KEY[k]||k)+" "+(k==="size"?fmtSize(r[k]):Array.isArray(r[k])?r[k].join(", "):typeof r[k]==="object"?JSON.stringify(r[k]):r[k]);}).join(" · "))+
      (r.dropped_tables&&r.dropped_tables.length?"<br>未保存的表："+esc(r.dropped_tables.join(", ")):"")+"<br><b>"+esc(r.next||"")+"</b>")+
      (r.config&&r.config.ok===false?note("warn","计划文件列表未更新："+errList(r.config.errors)):"");
     toast("上传完成",{text:file.name});S.status=null;if(alive(tok))route(true);
    }).catch(function(e){if(!alive(tok))return;if(e.aborted){R_.innerHTML="";toast("已取消上传");return;}
     R_.innerHTML=note("bad","上传失败："+esc(e.message)+errList(e.data&&e.data.errors)+"原文件未改动。");errToast(e,"上传失败");});});}
  $$("[data-drop]",P).forEach(function(z){var id=z.getAttribute("data-drop"),inp=z.querySelector("input");
   inp.onchange=function(){send(id,inp.files[0]);inp.value="";};
   z.ondragover=function(e){e.preventDefault();if(!busy)z.classList.add("over");};
   z.ondragleave=function(e){if(!z.contains(e.relatedTarget))z.classList.remove("over");};
   z.ondrop=function(e){e.preventDefault();z.classList.remove("over");if(busy){toast("有任务运行中，完成后才能上传",{kind:"bad"});return;}send(id,e.dataTransfer.files[0]);};});
  if($("#wsel")){var upd=function(){var val=$("#wsel").value;$("#wid").textContent=val;$("#wsave").disabled=busy||val===v.workspace_id;};
   $("#wsel").onchange=upd;upd();
   if(v.workspace_id!==$("#wsel").value)$("#rws").innerHTML=note("warn",(v.workspace_id?"当前设置的工作区不在数据库里。":"还没有选择工作区。")+"确认下拉框里的工作区后保存。");
   $("#wsave").onclick=function(){$("#wsave").disabled=true;
    api("POST","api/vamsys/workspace",{season:S.season,workspace_id:$("#wsel").value}).then(function(r){
     toast("工作区已保存",{text:r.saved===false?"全局设置里已经是这个工作区":"已写入 settings.toml"+(r.backup?"，旧版本已备份":"")});
     if(r.warnings&&r.warnings.length)S.flash=note("warn",errList(r.warnings));S.status=null;if(alive(tok))route(true);
    }).catch(function(e){$("#wsave").disabled=false;$("#rws").innerHTML=note("bad",esc(e.message)+errList(e.data&&e.data.errors));});};}
  bindNewSeason();
 }).catch(fail(P,tok));
}

/* ---------- settings ---------- */
/* Settings form: [section, key, label, type, hint, unit]. Types: text date int num codes ints pair pairs efftime ci ws
   ops (target operators with a cargo checkbox each; also writes operators.cargo), alias (rows of code → VAMSYS code). Rows whose key the server does not
   report are left out. */
var CFG_FORM=[
 {id:"season",t:"本航季",note:"写入 season.toml",f:[
  ["season","name","名称","text","留空 = 用文件夹名"],
  ["season","start_date","开始日期","date","留空 = 按计划文件推导（FD23 众数）"],
  ["season","end_date","结束日期","date","留空 = 按计划文件推导（FD24 众数）"],
  ["season","plan_tz_offset_min","计划时刻时区","int","CAAC 计划为北京时间 = 480","分钟"]]},
 {id:"export",t:"导出",f:[
  ["export","effective_time","生效时间","efftime","用于停用航线的 End Date 和新建航线的 Start Date"],
  ["export","default_cost_index","默认 Cost Index","ci","新建航线使用；每个目标航司都要填写"]]},
 {id:"ops",t:"VAMSYS 与航司",f:[
  ["vamsys","workspace_id","工作区","ws",""],
  ["vamsys","collection","Collection","int",""],
  ["operators","target","目标航司","ops","勾选「货运」的航司：航线类型为 cargo、使用货机机队、FR24 记录按货运归属，其飞机每次抓取都会查询"],
  ["operators","number_prefix","航班号前缀","text","呼号 CCA1234 → 航班号 CA1234"]]},
 {id:"airports",t:"机场",f:[
  ["airports","alias","机场别名","alias","计划或 FR24 里的机场代码 → VAMSYS 库里的代码；手写的优先于下方的内置和自动别名"]]},
 {id:"fetch",t:"FR24 抓取",f:[
  ["fetch","rate_per_sec","每秒请求数","num",""],
  ["fetch","ttl_uncertain_h","不确定航班重抓间隔","int","结论未定的目标（P1）","小时"],
  ["fetch","ttl_stable_h","稳定航班重抓间隔","int","已稳定的目标（P2）","小时"],
  ["fetch","deep_scan_every_days","全机队注册号扫描间隔","int","","天"],
  ["fetch","fleet_page_every_days","机队页面刷新间隔","int","每隔这么多天从 FR24 航司机队页更新注册号名单（全机队扫描时立即更新）","天"],
  ["fetch","reg_drop_after_days","注册号移出期限","int","这么多天未出现即移出目标","天"],
  ["fetch","max_consecutive_failures","连续失败上限","int","达到后停止抓取","次"]]},
 {id:"thresholds",t:"阈值",fold:true,note:"成对的值是 起飞/落地 容差（分钟）。修改前可在结果页「汇总」查看各阈值的命中数。",f:[
  ["thresholds","recent_window_days","近期窗口（天）","int",""],
  ["thresholds","time_tolerance_min","时刻视为一致（分钟）","int",""],
  ["thresholds","bank_merge","时段聚类容差","pairs","满足任意一组即合并"],
  ["thresholds","plan_attach","计划子段归入 FR24 时段","pair",""],
  ["thresholds","plan_calibrate","计划时段校准到最近 FR24 时段","pair",""],
  ["thresholds","vamsys_bank_match","现行 ID 吻合 FR24 时段","pair",""],
  ["thresholds","micro_split_merge","单时段微拆分合并容差","pair",""],
  ["thresholds","extra_slot_separation","离所有计划时段多远算缺失时段","pair",""],
  ["thresholds","time_override_min_acts","FR24 覆盖计划时刻所需实飞次数","int",""],
  ["thresholds","weekday_add_min_weeks","增补星期所需周数","int",""],
  ["thresholds","weekday_drop_min_weeks","删除星期所需周数","int",""],
  ["thresholds","weekday_drop_min_coverage","删除星期：其他计划星期最低执行率","num","0–1"],
  ["thresholds","fr24_ac_min_share","机型计入宽/窄体的最低占比","num","0–1；0 = 任意 2 班都算"],
  ["thresholds","single_day_promote_acts","单日行升格所需实飞次数","int",""],
  ["thresholds","carrier_change_min_acts","判定换承运所需近期实飞次数","int",""],
  ["thresholds","fr24_add_min_acts","计划外补漏新增所需实飞次数","int",""],
  ["thresholds","fr24_add_min_weeks","计划外补漏新增所需周数","int",""],
  ["thresholds","rotation_gap_add_min_acts","轮换缺口补漏所需实飞次数","int",""],
  ["thresholds","extra_slot_min_acts","缺失时段所需实飞次数","int",""],
  ["thresholds","bank_supersede_days","换季中途调时（天）","int",""],
  ["thresholds","slot_pair_day_penalty","配对星期差异罚分","int",""],
  ["thresholds","dst_shift_min","整点偏移候选（分钟）","ints","夏令时等整小时偏移，逗号分隔"],
  ["thresholds","bank_weight_actual","时段权重：实飞","int",""],
  ["thresholds","bank_weight_recent","时段权重：近期","int",""],
  ["thresholds","real_time_round_min","实际时刻取整（分钟）","int",""],
  ["thresholds","never_flown_lookback_days","判定\"从未飞过\"的回看天数","int",""]]}
];
var EFFTIME_AUTO="next_bjt_midnight",SRC={default:["","默认"],site:["ok","全局"],season:["warn","本航季"]};
function srcPill(s){var x=SRC[s]||["",s];return pill(x[0],x[1]);}
function canon(v){if(Array.isArray(v))return "["+v.map(canon).join(",")+"]";
 if(v&&typeof v==="object")return "{"+Object.keys(v).sort().map(function(k){return JSON.stringify(k)+":"+canon(v[k]);}).join(",")+"}";
 return JSON.stringify(v);}
function isEmptyVal(v){return v===""||v==null||(typeof v==="object"&&Object.keys(v).length===0);}
function cfgShow(v,ty){
 if(v===""||v==null)return "（空）";
 if(ty==="pair")return v[0]+"/"+v[1];
 if(ty==="pairs")return v.map(function(p){return p[0]+"/"+p[1];}).join(", ");
 if(ty==="efftime")return v===EFFTIME_AUTO?"次日北京时间 0 点":v+" UTC";
 if(ty==="alias"){var a=Object.keys(v||{});return a.length?a.map(function(x){return x+"→"+v[x];}).join(", "):"（空）";}
 if(Array.isArray(v))return v.join(", ")||"（空）";
 if(typeof v==="object"){var k=Object.keys(v);return k.length?k.map(function(x){return x+" "+v[x];}).join(" · "):"（空）";}
 return String(v);}

function pageConfig(P,arg,tok){
 api("GET","api/config?"+sq()).then(function(d){if(!alive(tok))return;
  var cur=d.files.filter(function(f){return f.key===S.cfgKey;})[0];
  P.onclick=null;
  if(!cur){S.cfgKey="form";pageCfgForm(P,d);}else pageCfgFile(P,d,cur);
 }).catch(fail(P,tok));
}
function cfgHead(d,key){
 var h=head("设置","Settings")+'<div class="tabs" role="tablist" aria-label="设置方式"><button type="button" role="tab" data-k="form" aria-selected="'+(key==="form")+'">表单</button><span class="tabsep">TOML 文件</span>'+
  d.files.map(function(f){return '<button type="button" role="tab" class="mono" data-k="'+f.key+'" aria-selected="'+(f.key===key)+'" title="'+esc(f.path)+'">'+esc(f.key)+".toml</button>";}).join("")+"</div>";
 if(S.flash){h+=S.flash;S.flash=null;}
 return h;}
function cfgTabs(P){$$(".tabs button",P).forEach(function(b){b.onclick=function(){if(b.getAttribute("aria-selected")==="true")return;confirmLeave().then(function(ok){if(ok){S.cfgKey=b.getAttribute("data-k");route(true);}});};});}
function busyText(){var j=running();return (j?jobName(j):"任务")+"运行中，完成后才能保存";}

/* ----- settings form ----- */
function pageCfgForm(P,d){
 var e=d.effective||{rows:[],warnings:[]},rows={},F=[],ready=false;   /* ready: the form is in the document */
 e.rows.forEach(function(r){rows[r.section+"."+r.key]=r;});
 var mt={};d.files.forEach(function(f){mt[f.key]=f.mtime_ns;});
 function add(spec){var r=rows[spec[0]+"."+spec[1]];if(!r)return null;var f={sect:spec[0],key:spec[1],label:spec[2],ty:spec[3],hint:spec[4],unit:spec[5],i:F.length,cur:r.value,def:r.default,fb:r.fallback!==undefined?r.fallback:r.default,src:r.source,reset:false};F.push(f);return f;}
 CFG_FORM.forEach(function(g){g.fields=[];g.f.forEach(function(s){var f=add(s);if(!f)return;g.fields.push(f);
  if(f.ty==="ops")f.cargo=add(["operators","cargo","货运航司","cargo",""])||{cur:[],fb:[],def:[],src:"default"};});});
 var groups=CFG_FORM.filter(function(g){return g.fields.length;});
 function field(sect,key){return F.filter(function(f){return f.sect===sect&&f.key===key;})[0];}
 var h=cfgHead(d,"form");
 if(e.warnings&&e.warnings.length)h+=note("warn","<b>警告</b>"+errList(e.warnings));
 h+='<div class="cfg" id="cfgpage"><nav class="snav" aria-label="设置分组">'+groups.map(function(g){return '<button type="button" data-sec="'+g.id+'">'+g.t+'<span data-badge="'+g.id+'">'+(g.fold?'<span class="muted">'+g.fields.length+"</span>":"")+"</span></button>"+(g.id==="fetch"?'<button type="button" data-sec="account">FR24 账户</button>':"");}).join("")+
  '<button type="button" data-sec="effall">全部生效值</button><div class="order muted small"><b>取值顺序</b><br>默认 → 全局 → 本航季<br>后者覆盖前者；改动写回该项当前所在的文件。</div></nav><div class="cfgmain">';
 groups.forEach(function(g){var body=g.fields.map(rowHtml).join(""),nChg=g.fields.filter(function(f){return f.src!=="default";}).length;
  if(g.fold)h+='<details class="card grp" id="sec-'+g.id+'"'+(S.cfgOpen&&S.cfgOpen[g.id]?" open":"")+'><summary><b>'+g.t+'</b> <span class="muted small">'+g.fields.length+" 项"+(nChg?" · "+nChg+" 项非默认值":"")+" · "+g.note+"</span></summary>"+body+"</details>";
  else h+='<section class="card grp" id="sec-'+g.id+'" aria-label="'+g.t+'"><h2>'+g.t+(g.note?' <span class="muted small">'+g.note+"</span>":"")+"</h2>"+body+(g.id==="fetch"&&d.fr24?'<div id="sec-account"></div>':"")+(g.id==="airports"?'<div id="aliasro" class="aliasro" aria-live="polite"></div>':"")+"</section>";});
 h+='<details class="card grp" id="sec-effall"'+(S.cfgOpen&&S.cfgOpen.effall?" open":"")+'><summary><b>全部生效值</b> <span class="muted small">只读，包括表单里没有的项</span></summary>'+effTable(e)+'</details><p class="muted small">计划文件、机场名称、机场等级和机队规则请在上方的 TOML 文件标签里修改。</p><div id="fres" aria-live="polite"></div></div></div>'+
  '<div class="savebar card"><span id="fcount"></span><span class="sp"></span><button type="button" class="btn ghost" id="fundo" disabled>撤销修改</button><button type="button" class="btn pri" id="fsave" disabled>保存</button></div>';
 P.innerHTML=h;ready=true;cfgTabs(P);
 var account=d.fr24;
 if(account&&$("#sec-account"))drawFr24Account($("#sec-account"),account,d.busy,function(a){account=a;});
 /* a job starting or ending while the form is open: enable / disable saving without losing the edits */
 J.subs.push(function(){var busy=!!running();if(busy===d.busy||!$("#cfgpage"))return;d.busy=busy;update();
  $$("#fasave,#faclear",P).forEach(function(b){b.disabled=busy;});});
 $$("details.grp",P).forEach(function(x){x.ontoggle=function(){S.cfgOpen=S.cfgOpen||{};S.cfgOpen[x.id.slice(4)]=x.open;};});
 $(".snav",P).onclick=function(ev){var b=ev.target.closest("[data-sec]");if(!b)return;var t=$("#sec-"+b.getAttribute("data-sec"));if(!t)return;if(t.tagName==="DETAILS")t.open=true;t.scrollIntoView({behavior:"smooth",block:"start"});
  $$(".snav button",P).forEach(function(x){x.classList.toggle("on",x===b);});};
 if($("#effonly"))$("#effonly").onchange=function(){var only=this.checked;$$("#efftbl tr.same").forEach(function(tr){tr.hidden=only;});};

 function ciOps(){var t=field("operators","target"),ops=t?(t.cur||[]).slice():[];
  if(t&&ready){var r=readField(t);if(!r.err)ops=r.v;}
  var ci=field("export","default_cost_index"),have=ci?Object.keys(ci.cur||{}):[];if(!ops.length)return have;
  return have.filter(function(k){return ops.indexOf(k)>=0;}).concat(ops.filter(function(k){return have.indexOf(k)<0;}));}   /* keep the file's key order */
 function opChip(code,cargo){return '<span class="opchip'+(cargo?" cargo":"")+'" data-code="'+esc(code)+'"><b class="mono">'+esc(code)+'</b><label><input type="checkbox" data-in="ops" data-cargo'+(cargo?" checked":"")+'> 货运</label><button type="button" class="btn sm icon ghost" data-rmop aria-label="移除 '+esc(code)+'">'+icon("x","sm")+"</button></span>";}
 function inputHtml(f,v,cargo){var id='data-in="'+f.i+'" aria-label="'+esc(f.label)+'"';
  switch(f.ty){
  case "text":return '<input class="in wide" type="text" '+id+' value="'+esc(v)+'">';
  case "date":return '<input class="in" type="date" '+id+' value="'+esc(v)+'">';
  case "int":case "num":return '<input class="in short" type="number" '+id+' step="'+(f.ty==="int"?"1":"any")+'" value="'+esc(v)+'">'+(f.unit?' <span class="muted small">'+f.unit+"</span>":"");
  case "codes":case "ints":return '<input class="in wide" type="text" '+id+' value="'+esc((v||[]).join(", "))+'">';
  case "ops":return '<div class="ops">'+(v||[]).map(function(c){return opChip(c,(cargo||[]).indexOf(c)>=0);}).join("")+'<input class="in mono addop" type="text" data-addop maxlength="4" placeholder="+ 添加三字码" aria-label="添加航司"></div>';
  case "pairs":return '<input class="in wide" type="text" '+id+' value="'+esc(cfgShow(v,f.ty))+'" placeholder="45/60, 20/75">';
  case "pair":return '<span class="pair"><span class="muted small">起飞 ±</span><input class="in short" type="number" step="1" min="0" '+id+' value="'+esc(v[0])+'"><span class="muted small">落地 ±</span><input class="in short" type="number" step="1" min="0" '+id+' value="'+esc(v[1])+'"></span>';
  case "efftime":var auto=v===EFFTIME_AUTO;return '<span class="pair"><select class="in" '+id+'><option value="auto"'+(auto?" selected":"")+'>次日北京时间 0 点（自动）</option><option value="fixed"'+(auto?"":" selected")+'>固定时间（UTC）</option></select>'+
   '<input class="in" type="text" '+id+' placeholder="YYYY-MM-DD HH:MM:SS" value="'+(auto?"":esc(v))+'"'+(auto?" hidden":"")+"></span>";
  case "ci":return '<span class="pair">'+ciOps().map(function(op){return '<label class="ci"><b class="mono">'+esc(op)+'</b><input class="in short" type="number" step="1" min="0" '+id+' data-op="'+esc(op)+'" value="'+(v&&v[op]!=null?esc(v[op]):"")+'"></label>';}).join("")+"</span>";
  case "ws":return '<span class="mono small">'+esc(v||"未设置")+'</span><div class="small"><a href="#/data">在数据页选择</a></div>';
  case "alias":var al=Object.keys(v||{});return '<div class="alias">'+al.map(function(k){return aliasRow(f.i,k,v[k]);}).join("")+
   '<button type="button" class="btn sm ghost" data-addal>+ 添加别名</button></div>';}
  return "";}
 function aliasRow(i,a,b){var at=' data-in="'+i+'" type="text" maxlength="4" spellcheck="false" autocomplete="off"';
  return '<div class="arow"><input class="in mono code"'+at+' data-a="from" aria-label="原代码" placeholder="原代码" value="'+esc(a)+'"><span class="muted" aria-hidden="true">→</span>'+
   '<input class="in mono code"'+at+' data-a="to" aria-label="VAMSYS 代码" placeholder="VAMSYS" value="'+esc(b)+'">'+
   '<button type="button" class="btn sm icon ghost" data-rmal aria-label="删除这一行">'+icon("x","sm")+'</button><span class="aerr" role="alert"></span></div>';}
 function sources(f){var s=f.src,c=f.cargo&&f.cargo.src,rank={default:0,site:1,season:2};return c&&rank[c]>rank[s]?c:s;}
 function srcHtml(f,edited){
  var s=sources(f),ovr=s==="season"&&f.sect!=="season",can=s!=="default"&&!f.reset&&f.ty!=="ws"&&(f.sect==="season"||!isEmptyVal(f.fb));
  var tag=f.reset?pill("run",ovr?"保存后用全局值":"保存后恢复默认"):srcPill(s);
  var rb=can?'<button type="button" class="btn sm ghost" data-reset="'+f.i+'" title="'+(ovr?"删除本航季的覆盖，改用全局值 "+esc(cfgShow(f.fb,f.ty)):"从文件里删掉这一项"+(isEmptyVal(f.def)?"":"，使用默认值 "+esc(cfgShow(f.def,f.ty))))+'">'+
   (ovr?"用全局值":isEmptyVal(f.def)?"清空":"恢复默认")+"</button>":"";
  return tag+(edited?pill("warn","● 未保存"):"")+rb;}
 function hintHtml(f){var hint=[];if(f.hint)hint.push(esc(f.hint));if(f.src!=="default"&&f.ty!=="ws"&&!isEmptyVal(f.def)&&canon(f.cur)!==canon(f.def))hint.push("默认 "+esc(cfgShow(f.def,f.ty)));return hint.join(" · ");}
 function rowHtml(f){var hint=hintHtml(f);
  return '<div class="fr" data-row="'+f.i+'"><div class="fl-b">'+esc(f.label)+"<code>"+f.sect+"."+f.key+(f.ty==="ops"?" · cargo":"")+'</code></div><div class="fin"><div class="fctl">'+inputHtml(f,f.reset?f.fb:f.cur,f.cargo&&(f.reset?f.cargo.fb:f.cargo.cur))+"</div>"+
   (hint?'<div class="muted small">'+hint+"</div>":"")+'<div class="ferr" role="alert"></div></div><div class="fsrc">'+srcHtml(f)+"</div></div>";}
 function readField(f){var row=$('[data-row="'+f.i+'"]',P),els=$$('[data-in="'+f.i+'"]',row),ty=f.ty,s=els[0]?els[0].value.trim():"",i,o;
  function bad(m){return {err:m};}
  function isInt(x){return x!==""&&/^-?\d+$/.test(x);}
  switch(ty){
  case "text":case "date":return {v:s};
  case "int":if(!isInt(s))return bad("应为整数");return {v:parseInt(s,10)};
  case "num":if(s===""||!isFinite(Number(s)))return bad("应为数字，例如 1.5");return {v:Number(s)};
  case "codes":return {v:s.split(/[\s,，]+/).filter(Boolean).map(function(x){return x.toUpperCase();})};
  case "ops":var chips=$$(".opchip",row),codes=chips.map(function(c){return c.getAttribute("data-code");}),add_=$("[data-addop]",row).value.trim();
   if(add_)return bad(/^[A-Za-z]{3}$/.test(add_)?"按回车添加 "+add_.toUpperCase():"应为三个字母的 ICAO 代码");
   if(!codes.length)return bad("至少要有一个目标航司");
   return {v:codes,cargo:chips.filter(function(c){return $("[data-cargo]",c).checked;}).map(function(c){return c.getAttribute("data-code");})};
  case "ints":o=[];s.split(/[\s,，]+/).filter(Boolean).forEach(function(x){o.push(isInt(x)?parseInt(x,10):NaN);});
   return o.some(isNaN)?bad("应为逗号分隔的整数"):{v:o};
  case "pairs":o=[];var parts=s.split(/[,，;；]+/).map(function(x){return x.trim();}).filter(Boolean);
   for(i=0;i<parts.length;i++){var m=/^(\d+)\s*\/\s*(\d+)$/.exec(parts[i]);if(!m)return bad("格式：起飞/落地，多组用逗号分隔，如 45/60, 20/75");o.push([+m[1],+m[2]]);}
   return o.length?{v:o}:bad("至少要有一组");
  case "pair":var a=els[0].value.trim(),b=els[1].value.trim();if(!isInt(a)||!isInt(b))return bad("起飞和落地都应为整数");return {v:[parseInt(a,10),parseInt(b,10)]};
  case "efftime":if(els[0].value==="auto")return {v:EFFTIME_AUTO};var t=els[1].value.trim();
   if(!/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}(:\d{2})?$/.test(t))return bad("格式 YYYY-MM-DD HH:MM:SS（UTC）");return {v:t.length===16?t+":00":t};
  case "alias":o={};var nbad=0,seen={};$$(".arow",row).forEach(function(ar){
    var a=$('[data-a="from"]',ar).value.trim().toUpperCase(),b=$('[data-a="to"]',ar).value.trim().toUpperCase(),m="";
    if(!a&&!b)m="";else if(!/^[A-Z]{4}$/.test(a)||!/^[A-Z]{4}$/.test(b))m="两个代码都应为 4 位字母";
    else if(a===b)m="原代码和目标相同";else if(seen[a])m=a+" 重复";else{seen[a]=1;o[a]=b;}
    $(".aerr",ar).textContent=m;ar.classList.toggle("bad",!!m);if(m)nbad++;});
   return nbad?bad(nbad+" 行有误，改正后才能保存"):{v:o};
  case "ci":o={};for(i=0;i<els.length;i++){var op=els[i].getAttribute("data-op"),x=els[i].value.trim();if(!isInt(x)||+x<0)return bad(op+" 应为非负整数");o[op]=parseInt(x,10);}return {v:o};
  }
  return {v:f.cur};}
 function sameSet(a,b){return canon((a||[]).slice().sort())===canon((b||[]).slice().sort());}
 function collect(){var ch=[],errs=0,rowsChanged=0,bad={};
  groups.forEach(function(g){g.fields.forEach(function(f){var row=$('[data-row="'+f.i+'"]',P),r=readField(f),c=[];
   row.querySelector(".ferr").textContent=r.err||"";row.classList.toggle("bad",!!r.err);
   if(r.err){errs++;bad[g.id]=(bad[g.id]||0)+1;}
   else if(f.reset){c.push({section:f.sect,key:f.key,value:null});if(f.ty==="ops"&&f.cargo.src!=="default")c.push({section:"operators",key:"cargo",value:null});}
   else if(f.ty==="ops"){if(canon(r.v)!==canon(f.cur))c.push({section:f.sect,key:f.key,value:r.v});
    if(!sameSet(r.cargo,f.cargo.cur))c.push({section:"operators",key:"cargo",value:r.cargo});}
   else if(f.ty!=="ws"&&canon(r.v)!==canon(f.cur))c.push({section:f.sect,key:f.key,value:r.v});
   var edited=!!c.length;row.classList.toggle("edited",edited||!!r.err);
   var src=row.querySelector(".fsrc"),html=srcHtml(f,edited&&!f.reset);if(src._h!==html){src._h=html;src.innerHTML=html;}
   if(edited){rowsChanged++;ch=ch.concat(c);g.changed=(g.changed||0)+1;}});});
  return {changes:ch,errs:errs,n:rowsChanged,bad:bad};}
 function update(){groups.forEach(function(g){g.changed=0;});var r=collect();S.dirty=r.n>0||r.errs>0;
  $("#fcount").innerHTML=(r.n?'<b class="warnc">● '+r.n+" 项未保存</b> ":"")+(r.errs?'<b class="errc">'+r.errs+" 项格式错误</b> ":"")+(!r.n&&!r.errs?'<span class="muted">没有修改</span>':"")+(d.busy?' <span class="muted small">· '+esc(busyText())+"</span>":"");
  $("#fundo").disabled=!S.dirty;$("#fsave").disabled=!r.n||r.errs>0||d.busy;$(".savebar",P).classList.toggle("dirty",S.dirty);
  groups.forEach(function(g){var b=$('[data-badge="'+g.id+'"]',P);if(!b)return;
   b.innerHTML=r.bad[g.id]?pill("bad",r.bad[g.id]):g.changed?pill("warn",g.changed):g.fold?'<span class="muted">'+g.fields.length+"</span>":"";});
  $$("details.grp",P).forEach(function(x){if(x.querySelector(".fr.edited"))x.open=true;});aliasRo();}
 /* built-in and automatic aliases (read-only, from /api/status); manual ones are in the editor above */
 var aliasSt=null;
 if($("#aliasro",P)){$("#aliasro",P).innerHTML='<div class="muted small">正在读取内置和自动别名…</div>';
  getStatus().then(function(st){if(!$("#aliasro",P))return;var c=st.config||{};
   aliasSt={rows:(c.airport_aliases||[]).filter(function(r){return r.source!=="manual";}),partial:!!c.airport_alias_partial,known:!!c.airport_aliases};aliasRo();})
  .catch(function(e){if($("#aliasro",P))$("#aliasro",P).innerHTML=note("warn","读不到内置和自动别名："+esc(e.message));});}
 function aliasRo(){var box=$("#aliasro",P);if(!box||!aliasSt)return;var man={};
  $$('[data-a="from"]',P).forEach(function(x){var v=x.value.trim().toUpperCase();if(v)man[v]=1;});
  var SRCA={builtin:["","内置"],auto:["run","自动"]},h='<h3 class="aro-h">内置和自动别名<span class="eb">Built-in and automatic</span></h3>';
  if(!aliasSt.known)h+='<div class="muted small">配置有错误，暂时读不到。</div>';
  else if(!aliasSt.rows.length)h+='<div class="muted small">没有生效中的内置或自动别名（与手写别名同一原代码的不再列出）。</div>';
  else h+='<div class="scroll"><table class="tbl"><thead><tr><th>原代码</th><th>VAMSYS 代码</th><th>IATA</th><th>来源</th></tr></thead><tbody>'+
   aliasSt.rows.map(function(r){var o=man[r.from],x=SRCA[r.source]||["",esc(r.source)];
    return '<tr'+(o?' class="ovr"':"")+'><td class="mono">'+esc(r.from)+'</td><td class="mono">'+esc(r.to)+'</td><td class="mono">'+esc(r.iata||"—")+"</td><td>"+pill(x[0],x[1])+(o?" "+pill("warn","已被手写覆盖"):"")+"</td></tr>";}).join("")+"</tbody></table></div>";
  if(aliasSt.partial)h+='<div class="muted small">还没有 VAMSYS 库或 FR24 缓存，自动别名暂时看不到。</div>';
  if(box._h!==h){box._h=h;box.innerHTML=h;}}
 function rerow(f){var row=$('[data-row="'+f.i+'"]',P);row.outerHTML=rowHtml(f);}
 function refreshCi(){var ci=field("export","default_cost_index");if(!ci)return;var keep=readField(ci),row=$('[data-row="'+ci.i+'"] .fctl',P);row.innerHTML=inputHtml(ci,keep.err?ci.cur:keep.v);}
 var W=$("#cfgpage");W.oninput=onEdit;W.onchange=onEdit;
 function onEdit(ev){var t=ev.target,i=t.getAttribute&&t.getAttribute("data-in");
  if(t.hasAttribute&&t.hasAttribute("data-addop")){if(ev.type==="change"&&t.value.trim())addOp(t);else update();return;}
  if(i==null)return;
  if(t.hasAttribute("data-a")&&t.value!==t.value.toUpperCase()){var cp=t.selectionStart;t.value=t.value.toUpperCase();t.setSelectionRange(cp,cp);}
  if(i==="ops"){t.closest(".opchip").classList.toggle("cargo",t.checked);i=t.closest("[data-row]").getAttribute("data-row");}
  var f=F[+i];
  if(f.ty==="efftime"&&t.tagName==="SELECT"){var x=$$('[data-in="'+f.i+'"]',P)[1];x.hidden=t.value==="auto";if(!x.hidden&&!x.value)x.focus();}
  f.reset=false;update();}
 function addOp(inp){var code=inp.value.trim().toUpperCase(),row=inp.closest("[data-row]");
  if(!/^[A-Z]{3}$/.test(code)){update();return;}
  if(!$('.opchip[data-code="'+code+'"]',row))inp.insertAdjacentHTML("beforebegin",opChip(code,false));
  inp.value="";F[+row.getAttribute("data-row")].reset=false;refreshCi();update();}
 W.onkeydown=function(ev){if(ev.key!=="Enter")return;var t=ev.target;
  if(t.hasAttribute("data-addop")){ev.preventDefault();addOp(t);}
  else if(t.getAttribute("data-a")==="to"&&!t.closest(".arow").nextElementSibling.classList.contains("arow")){ev.preventDefault();t.closest(".alias").querySelector("[data-addal]").click();}};
 W.onclick=function(ev){var rm=ev.target.closest("[data-rmop]");
  if(rm){var row=rm.closest("[data-row]");rm.closest(".opchip").remove();F[+row.getAttribute("data-row")].reset=false;refreshCi();update();return;}
  var al=ev.target.closest("[data-addal],[data-rmal]");
  if(al){var arow=al.closest("[data-row]"),af=F[+arow.getAttribute("data-row")];af.reset=false;
   if(al.hasAttribute("data-addal")){al.insertAdjacentHTML("beforebegin",aliasRow(af.i,"",""));al.previousElementSibling.querySelector("input").focus();}
   else{var ar=al.closest(".arow"),nx=ar.nextElementSibling;(nx.querySelector("input")||nx).focus();ar.parentNode.removeChild(ar);}
   update();return;}
  var b=ev.target.closest("[data-reset]");if(!b)return;var f=F[+b.getAttribute("data-reset")];f.reset=true;rerow(f);if(f.ty==="ops")refreshCi();update();};
 $("#fundo").onclick=function(){S.dirty=false;route(true);};
 $("#fsave").onclick=function(){var r=collect();if(!r.changes.length||r.errs)return;var btn=this;btn.disabled=true;$("#fres").innerHTML="";
  api("POST","api/config/form",{season:S.season,changes:r.changes,mtimes:mt}).then(function(res){S.dirty=false;S.status=null;
   var sm=res.summary;toast("已保存 "+r.n+" 项设置",{text:(res.files&&res.files.length?"写入 "+res.files.join("、")+"，旧版本已备份":"文件内容未变化")+(sm?" · "+sm.start+" ~ "+sm.end+"，生效 "+sm.effective_time+" UTC":"")});
   if(res.warnings&&res.warnings.length)S.flash=note("warn","<b>警告</b>"+errList(res.warnings));
   loadSeasons().catch(function(){});route(true);})
  .catch(function(e){var x=e.data||{};btn.disabled=false;
   $("#fres").innerHTML=note("bad","<b>"+({config:"配置校验失败",conflict:"保存冲突",syntax:"TOML 语法错误"}[x.stage]||"保存失败")+"</b>"+(x.errors&&x.errors.length?errList(x.errors):" "+esc(e.message))+
    "没有写入任何文件。"+(x.stage==="conflict"?' <button type="button" class="btn sm" id="freload">重新加载（放弃修改）</button>':""));
   if($("#freload"))$("#freload").onclick=function(){S.dirty=false;route(true);};
   errToast(e,"保存失败");$("#fres").scrollIntoView({block:"nearest"});});};
 update();
}
/* FR24 account: saved on its own (not part of the TOML form); the password is write-only */
function drawFr24Account(box,a,busy,onSaved){
 var envOk=a.env.user&&a.env.password,web=!!(a.user&&a.has_password);
 box.innerHTML='<div class="fr"><div class="fl-b">FR24 账户<code>单独保存，立即生效</code></div><div class="fin"><input class="in wide" type="text" id="fau" aria-label="FR24 账号" placeholder="FR24 登录邮箱" autocomplete="off" spellcheck="false" value="'+esc(a.user)+'">'+
  '<input class="in wide" type="password" id="fap" aria-label="FR24 密码" autocomplete="new-password" placeholder="'+(web?"已保存，留空表示不修改":"密码")+'"><div class="muted small">保存在服务器 $VCCA_HOME/state/fr24_account.json（只有服务账号可读），保存后不再显示；下次抓取用新账号登录。</div><div class="ferr" id="faerr" role="alert"></div>'+
  '<div class="row"><button type="button" class="btn sm" id="fasave"'+(busy?" disabled":"")+">保存账户</button>"+(web?'<button type="button" class="btn sm ghost" id="faclear"'+(busy?" disabled":"")+">删除网页账户</button>":"")+
  '<span class="muted small">抓取使用：'+(a.source?CRED[a.source]||esc(a.source):"无（抓取无法登录）")+(web&&envOk?"（环境变量里也有账号，网页填写的优先）":"")+'</span></div></div><div class="fsrc">'+(web?pill("ok","已保存"):a.source?pill("","环境变量"):pill("bad","未填写"))+"</div></div>";
 function err(m){$("#faerr").textContent=m||"";}
 function done(info,msg){toast(msg);S.status=null;if(onSaved)onSaved(info);drawFr24Account(box,info,!!running(),onSaved);}
 $("#fasave").onclick=function(){var u=$("#fau").value.trim(),p=$("#fap").value;err("");
  if(!u)return err("请填写账号");if(!p&&!(web&&u===a.user))return err("请填写密码");
  var b=this;b.disabled=true;api("POST","api/fr24/account",{user:u,password:p}).then(function(info){done(info,"FR24 账户已保存");}).catch(function(e){b.disabled=false;err(e.message);});};
 if($("#faclear"))$("#faclear").onclick=function(){
  dialog({title:"删除网页填写的 FR24 账户？",lead:envOk?"之后改用环境变量里的账号。":"环境变量里也没有账号，之后抓取将无法登录。",ok:"删除",kind:"danger"}).then(function(ok){
   if(ok)api("POST","api/fr24/account",{clear:true}).then(function(info){done(info,"已删除网页填写的 FR24 账户");}).catch(function(e){err(e.message);});});};
}
function fmtVal(v){return typeof v==="string"?JSON.stringify(v):JSON.stringify(v).replace(/,/g,", ").replace(/:/g," = ");}
function effTable(e){
 return '<label class="chk"><input type="checkbox" id="effonly"> 只看与默认不同的</label>'+
  '<div class="scroll card"><table class="tbl" id="efftbl"><thead><tr><th>节</th><th>键</th><th>生效值</th><th>来源</th><th>默认值</th></tr></thead><tbody>'+
  e.rows.map(function(r){return '<tr class="'+(r.changed?"chg":"same")+'"><td class="mono">['+esc(r.section)+']</td><td class="mono">'+esc(r.key)+'</td><td class="mono wrap">'+esc(fmtVal(r.value))+"</td><td>"+srcPill(r.source)+'</td><td class="mono wrap muted">'+esc(fmtVal(r.default))+"</td></tr>";}).join("")+
  "</tbody></table></div>";}

/* ----- TOML file editor ----- */
function lineDiff(a,b){var n=a.length,m=b.length,L=[],i,j,out=[];
 for(i=0;i<=n;i++)L.push(new Int32Array(m+1));
 for(i=n-1;i>=0;i--)for(j=m-1;j>=0;j--)L[i][j]=a[i]===b[j]?L[i+1][j+1]+1:Math.max(L[i+1][j],L[i][j+1]);
 i=0;j=0;while(i<n||j<m){if(i<n&&j<m&&a[i]===b[j]){out.push([" ",a[i]]);i++;j++;}else if(j>=m||(i<n&&L[i+1][j]>=L[i][j+1])){out.push(["-",a[i]]);i++;}else{out.push(["+",b[j]]);j++;}}
 return out;}
function diffHtml(a,b){var d=lineDiff(a.replace(/\r/g,"").split("\n"),b.replace(/\r/g,"").split("\n")),show=d.map(function(){return false;}),k,o=[],skip=0;
 d.forEach(function(x,i){if(x[0]!==" ")for(k=Math.max(0,i-2);k<=Math.min(d.length-1,i+2);k++)show[k]=true;});
 if(!show.some(Boolean))return '<div class="muted">与当前内容完全相同。</div>';
 d.forEach(function(x,i){if(!show[i]){skip++;return;}if(skip){o.push('<span class="dskip">… '+skip+" 行相同 …</span>");skip=0;}
  o.push('<span class="d'+(x[0]==="+"?"add":x[0]==="-"?"del":"")+'">'+(x[0]===" "?"  ":x[0]+" ")+esc(x[1])+"</span>");});
 if(skip)o.push('<span class="dskip">… '+skip+" 行相同 …</span>");
 return '<pre class="diff">'+o.join("\n")+"</pre>";}
function pageCfgFile(P,d,cur){
 P.innerHTML=cfgHead(d,cur.key)+
  '<div id="cfgfile">'+(d.busy?note("warn",esc(busyText())):"")+'<div class="row cfgbar"><span id="cstat" class="cstat" aria-live="polite"></span><span id="cdirty"></span><span class="sp"></span>'+
  '<button type="button" class="btn sm" id="chist" aria-haspopup="true"></button><button type="button" class="btn sm pri" id="csave" disabled title="Ctrl+S">保存</button></div>'+
  '<div class="editor card" id="edbox"><pre class="gut" id="gut" aria-hidden="true"></pre><textarea id="ced" aria-label="'+esc(cur.key)+'.toml" spellcheck="false" wrap="off"></textarea></div><div id="cres" aria-live="polite"></div><div id="hprev"></div></div>';
 cfgTabs(P);
 var ed=$("#ced"),gut=$("#gut"),errLine=null,vt=null,vseq=0,state="clean";
 cur.text=cur.text.replace(/\r\n?/g,"\n");    /* a textarea always uses \n: compare (and save) like that */
 ed.value=cur.text;
 var STAGE={syntax:"TOML 语法错误",config:"配置校验失败",conflict:"保存冲突"};
 function status(html){$("#cstat").innerHTML=html;}
 function idle(){status('<span class="muted mono small">'+esc(cur.path)+"</span>");}
 function setDirty(v){S.dirty=v;$("#cdirty").innerHTML=v?'<b class="warnc small">● 未保存</b> <button type="button" class="btn sm ghost" id="cundo">撤销</button>':"";
  if(v)$("#cundo").onclick=function(){ed.value=cur.text;ed.oninput();};
  $("#csave").disabled=!v||state==="bad"||d.busy;}
 function gutter(){var n=ed.value.split("\n").length,o=[];for(var i=1;i<=n;i++)o.push(i===errLine?"<b>"+i+"</b>":String(i));gut.innerHTML=o.join("\n")+"\n";gut.scrollTop=ed.scrollTop;
  $("#edbox").style.height=Math.min(Math.max(n+1,12)*18+18,Math.round(window.innerHeight*0.72))+"px";}
 function show(r,saved){errLine=r.syntax&&r.syntax.line||null;gutter();
  var warn=r.warnings&&r.warnings.length?note("warn","<b>警告</b>"+errList(r.warnings)):"";
  if(r.ok){state="ok";status('<b class="okc">✓ '+(saved?"已保存":"校验通过")+"</b>"+(saved&&r.backup?'<span class="muted small"> · 旧版本已备份</span>':"")+
    (r.summary?'<span class="muted small"> · '+esc(r.summary.season)+" "+esc(r.summary.start)+" ~ "+esc(r.summary.end)+" · 生效 "+esc(r.summary.effective_time)+" UTC</span>":""));$("#cres").innerHTML=warn;}
  else{state="bad";status('<b class="errc">✗ '+(STAGE[r.stage]||"失败")+(r.syntax&&r.syntax.line?"（第 "+r.syntax.line+" 行）":"")+"</b>");
   $("#cres").innerHTML=note("bad",errList(r.errors)+(saved===false?"文件未改动。":""));}
  setDirty(S.dirty);}
 function validate(){var my=++vseq,text=ed.value;
  api("POST","api/config/validate",{season:S.season,key:cur.key,text:text}).then(function(r){if(my===vseq&&ed.isConnected)show(r);})
   .catch(function(e){if(my!==vseq||!ed.isConnected)return;if(e.data&&e.data.stage)show(e.data);else{state="ok";status('<span class="muted">无法校验：'+esc(e.message)+"</span>");}});}
 ed.oninput=function(){var dirty=ed.value!==cur.text;clearTimeout(vt);vseq++;
  if(!dirty){state="clean";errLine=null;idle();$("#cres").innerHTML="";}
  else{state="checking";status('<span class="muted"><span class="spin"></span> 校验中…</span>');vt=setTimeout(validate,700);}
  setDirty(dirty);gutter();};
 ed.onscroll=function(){gut.scrollTop=ed.scrollTop;};
 ed.onkeydown=function(e){if(e.key==="Tab"&&!e.shiftKey){e.preventDefault();var s=ed.selectionStart;ed.setRangeText("    ",s,ed.selectionEnd,"end");ed.oninput();}
  else if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==="s"){e.preventDefault();save();}};
 function save(){if(!S.dirty||state==="bad")return;if(d.busy){toast(busyText(),{kind:"bad"});return;}
  clearTimeout(vt);vseq++;$("#csave").disabled=true;var text=ed.value;
  api("POST","api/config/save",{season:S.season,key:cur.key,text:text,mtime_ns:cur.mtime_ns}).then(function(r){
   cur.text=text;cur.mtime_ns=r.mtime_ns;S.dirty=false;S.status=null;show(r,true);setDirty(ed.value!==cur.text);toast("已保存 "+cur.key+".toml",{text:"旧版本已备份"});loadHist();loadSeasons().catch(function(){});})
  .catch(function(e){if(e.data&&e.data.stage)show(e.data,false);else{$("#cres").innerHTML=note("bad",esc(e.message));setDirty(true);}errToast(e,"保存失败");});}
 $("#csave").onclick=save;
 /* history: drop-down list, diff against the editor, restore */
 var hb=$("#chist");
 function drawHist(){var H=cur.history||[];hb.textContent="历史（"+H.length+"）";hb.hidden=!H.length;}
 hb.onclick=function(){var H=cur.history||[];
  menu(hb,'<div class="menu-n">每次保存前自动备份；对比 = 历史版本 → 编辑器当前内容</div><div class="hlist">'+H.map(function(v){
   return '<div><span><span class="mono">'+esc(v.version)+'</span> <span class="muted small">'+fmtTime(v.mtime)+'</span></span><span><button type="button" class="btn sm" data-v="c'+esc(v.version)+'">对比</button> <button type="button" class="btn sm" data-v="r'+esc(v.version)+'">恢复</button></span></div>';}).join("")+"</div>",
   function(x){var ver=x.slice(1);
    if(x.charAt(0)==="c")api("GET","api/config/history?"+sq({key:cur.key,version:ver})).then(function(r){
     $("#hprev").innerHTML='<div class="card pad"><div class="row"><b>'+esc(r.version)+' → 当前内容</b><span class="sp"></span><button type="button" class="btn sm" id="hclose">关闭</button></div>'+diffHtml(r.text,ed.value)+"</div>";
     $("#hclose").onclick=function(){$("#hprev").innerHTML="";};$("#hprev").scrollIntoView({block:"nearest"});}).catch(errToast);
    else dialog({title:"恢复历史版本 "+ver+"？",lead:"用它替换当前的 "+cur.key+".toml。当前文件会先备份，恢复同样需要通过校验。",items:S.dirty?["编辑器里未保存的修改会丢失"]:null,ok:"恢复",kind:S.dirty?"danger":null}).then(function(ok){if(!ok)return;
     api("POST","api/config/restore",{season:S.season,key:cur.key,version:ver,mtime_ns:cur.mtime_ns}).then(function(){S.dirty=false;S.status=null;toast("已恢复 "+ver);route(true);})
      .catch(function(e){if(e.data&&e.data.stage)show(e.data,false);errToast(e,"恢复失败");});});});};
 function loadHist(){api("GET","api/config?"+sq()).then(function(dd){var f=dd.files.filter(function(x){return x.key===cur.key;})[0];cur.history=f.history;drawHist();});}
 drawHist();idle();gutter();setDirty(false);
 J.subs.push(function(){var busy=!!running();if(busy===d.busy||!ed.isConnected)return;d.busy=busy;setDirty(S.dirty);});
}

/* ---------- help ---------- */
var HELP=[["daily","日常流程","Daily routine"],["import","导入顺序","Import order"],["report","只列报告的类别","Report only"],["season","换季","New season"],["time","时间与生效","Time"],["notes","注意事项","Notes"]];
function pageHelp(P){
 function sec(i,body,title){return '<section class="card pad" id="help-'+HELP[i][0]+'"><h2>'+(title||HELP[i][1])+'</h2><span class="eb">'+HELP[i][2]+"</span>"+body+"</section>";}
 function steps(list){return '<ol class="hsteps">'+list.map(function(x,i){return '<li><span class="num red">'+(i+1)+"</span><div><b>"+x[0]+'</b><span class="muted small">'+x[1]+"</span></div></li>";}).join("")+"</ol>";}
 function gate(n,file,text,tag){return '<div class="gate"><span class="mono">'+n+'</span><div><code>'+file+'</code><div class="muted small">'+text+"</div></div>"+(tag?pill("warn",tag):"<span></span>")+"</div>";}
 P.innerHTML=head("使用说明","Guide")+'<div class="help"><nav class="snav" aria-label="目录">'+HELP.map(function(h){return '<button type="button" data-h="'+h[0]+'">'+h[1]+"</button>";}).join("")+'</nav><div class="helpmain">'+
  sec(0,steps([["运行全流程",'在<a href="#/jobs">运行</a>页执行，或依次抓取、计算、导出。日常增量抓取通常几十到几百个请求。'],["查看最新结果","按结论浏览；单条航线可对照计划、VAMSYS、建议与 FR24，并查看逐日执行记录。"],["处理待确认条目","确认无误的行并入对应主 CSV；不同意的行删除。"],["按顺序导入 FlightOpsDesk","结果页「下载」菜单里的文件已按导入顺序排列。"],["上传新的 workspaces.db 并重新计算",'FlightOpsDesk 同步 VAMSYS 后在<a href="#/data">数据</a>页上传，结果应只剩新的变化。']]))+
  '<section class="card gates" id="help-import"><div class="pad"><h2>FlightOpsDesk 导入顺序</h2><span class="eb">Import order</span></div>'+gate("01","01_airports_add_*.csv","新增机场（如有）")+gate("02","02_routes_retire_*.csv","停用航线，写入 End Date")+gate("02b","02b_routes_retire_deferred_*.csv","暂缓停用","确认后再导")+gate("03","03_routes_update_*.csv","调整现有航线")+gate("04","04_routes_create_*.csv","新建航线")+'<div class="gate-n">文件名带「_待复核」的 CSV 不直接导入，逐行确认后并入对应主文件。</div></section>'+
  sec(2,'<dl class="kv"><dt class="mono">CHARTER</dt><dd>临时加班 / 包机</dd><dt class="mono">POSITIONING</dt><dd>调机 / 测试</dd><dt class="mono">WATCH_PLAN</dt><dd>计划内，近期 FR24 未见执行</dd><dt class="mono">HOLD</dt><dd>数据不足，保持不动</dd></dl>',"只列报告、不导出的类别")+
  '<div class="cols">'+sec(3,steps([['<a href="#/data">数据</a>页新建航季',"精简模板只含 [season]"],["上传本季 CAAC 计划","三份「（三字码）.xls」"],['<a href="#/config">设置</a>页填写名称与日期',"日期留空则按计划文件推导"],["状态检查后运行全流程","新航季首次抓取约 30–40 分钟"]]))+
  sec(4,'<ul class="reasons"><li>运行编号与报告中的时刻均为 <b>UTC</b>。</li><li>页面上的文件时间按本机时区显示，并标注时区。</li><li>生效时间默认为运行当天的<b>次日 00:00 北京时间</b>（UTC 16:00），用于停用航线的 End Date 与新建航线的 Start Date。</li></ul>')+"</div>"+
  sec(5,'<ul class="reasons"><li>同一时间只运行一个任务；运行期间暂停保存设置与上传数据。</li><li>停止抓取会保留已抓取的数据，再次运行从断点继续。</li><li>设置保存前完整校验，失败时文件不变；每次保存前的旧版本可在 TOML 文件的「历史」中恢复。</li><li>账号由管理员在服务器上创建：<code>vcca_plan.py web-user set &lt;名字&gt;</code></li></ul>')+"</div></div>";
 $(".snav",P).onclick=function(e){var b=e.target.closest("[data-h]");if(!b)return;$("#help-"+b.getAttribute("data-h")).scrollIntoView({behavior:"smooth",block:"start"});
  $$(".snav button",P).forEach(function(x){x.classList.toggle("on",x===b);});};
}

/* ---------- boot ---------- */
R.applyTheme();
api("GET","api/me",undefined,{noRedirect:true}).then(function(d){S.user=d.user;S.csrf=d.csrf;S.maxUpload=d.max_upload_mb;return loadSeasons();})
 .then(function(){if(!location.hash||location.hash==="#/login")location.hash="#/overview";route(true);})
 .catch(function(){S.after=location.hash&&location.hash!=="#/login"?location.hash:null;showLogin();});
})();
