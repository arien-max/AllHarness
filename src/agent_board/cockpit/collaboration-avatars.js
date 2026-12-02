/* AllHarness Multi-Agent Collaboration · Abstract Expert Emblems, Cyber Mecha Avatars, Smart Matching & Refined Editor UI */
(function(){
'use strict';

var DEFAULT_MAX_OUTPUT_TOKENS = 50000;
var DEFAULT_MAX_TOTAL_TOKENS = 524288;
var svgSeq = 0;

var PALETTES = [
  ['#1E1B4B','#4F46E5','#A5B4FC','#312E81','#6366F1','#818CF8'],
  ['#0C4A6E','#0284C7','#7DD3FC','#0F172A','#0EA5E9','#38BDF8'],
  ['#451A03','#D97706','#FDE68A','#292524','#F59E0B','#FBBF24'],
  ['#064E3B','#059669','#6EE7B7','#0F172A','#10B981','#34D399'],
  ['#4C0519','#E11D48','#FDA4AF','#1F2937','#F43F5E','#FB7185'],
  ['#2E1065','#7C3AED','#DDD6FE','#1E1B4B','#8B5CF6','#A78BFA'],
  ['#164E63','#0891B2','#A5F3FC','#0F172A','#06B6D4','#22D3EE'],
  ['#431407','#EA580C','#FDBA74','#1C1917','#F97316','#FB923C'],
  ['#581C87','#C026D3','#F5D0FE','#1E1B4B','#D946EF','#E879F9'],
  ['#0F172A','#334155','#93C5FD','#1E293B','#3B82F6','#60A5FA'],
  ['#134E4A','#0D9488','#99F6E4','#0F172A','#14B8A6','#2DD4BF'],
  ['#172554','#2563EB','#BFDBFE','#0F172A','#3B82F6','#93C5FD']
];

var CATALOG = [
  {id:'quant-auditor',category:'expert',labelZh:'量化审计官',labelEn:'Quant Auditor',accent:'#F59E0B',roles:['reviewer','worker'],backends:['api'],
    recipe:{kind:'expert',pal:2,bg:0,motif:2,ornament:0,rotation:0,detail:1},
    keywords:['量化','回测','过拟合','未来函数','数据泄漏','样本外','purged','embargo','dsr','夏普','滑点','涨跌停','净期望','风控','审计','quant','backtest']},
  {id:'quant-strategist',category:'expert',labelZh:'量化策略师',labelEn:'Quant Strategist',accent:'#0EA5E9',roles:['worker','lead'],backends:['api'],
    recipe:{kind:'expert',pal:1,bg:1,motif:4,ornament:2,rotation:1,detail:0},
    keywords:['策略','因子','选股','alpha','投研','交易','资金流','板块','信号','波动率','股票','金融','行情','仓位','portfolio','factor','trading']},
  {id:'architect-lead',category:'expert',labelZh:'架构主理人',labelEn:'Lead Architect',accent:'#3B82F6',roles:['lead'],backends:['api','cli','harness'],
    recipe:{kind:'expert',pal:11,bg:2,motif:7,ornament:1,rotation:5,detail:0},
    keywords:['主理人','群主','架构','统筹','编排','拆解','技术总监','规划','协调','lead','architect','orchestrat','planner','coordinator','dag','方案']},
  {id:'fullstack-engineer',category:'expert',labelZh:'全栈工程师',labelEn:'Full-Stack Engineer',accent:'#8B5CF6',roles:['worker'],backends:['api','cli','harness'],
    recipe:{kind:'expert',pal:5,bg:3,motif:8,ornament:3,rotation:4,detail:2},
    keywords:['全栈','代码','开发','工程','后端','前端','java','spring','vue','react','python','typescript','sql','接口','api','重构','执行专家','code','fullstack','engineer']},
  {id:'security-guardian',category:'expert',labelZh:'安全审计盾',labelEn:'Security Guardian',accent:'#EA580C',roles:['reviewer'],backends:['api','cli','harness'],
    recipe:{kind:'expert',pal:7,bg:4,motif:5,ornament:2,rotation:2,detail:1},
    keywords:['安全','漏洞','渗透','权限','合规','审查','独立审计','拦截','鉴权','xss','csrf','注入','security','audit','reviewer','guardian','compliance']},
  {id:'data-scientist',category:'expert',labelZh:'数据科学家',labelEn:'Data Scientist',accent:'#14B8A6',roles:['worker'],backends:['api'],
    recipe:{kind:'expert',pal:10,bg:1,motif:3,ornament:0,rotation:6,detail:3},
    keywords:['数据','算法','机器学习','深度学习','统计','建模','评估','特征','指标','分析','data','ml','ai','model','statistics','analytics']},
  {id:'product-acceptor',category:'expert',labelZh:'甲方终验官',labelEn:'Acceptance Officer',accent:'#F43F5E',roles:['reviewer','lead'],backends:['api'],
    recipe:{kind:'expert',pal:4,bg:2,motif:9,ornament:4,rotation:3,detail:1},
    keywords:['甲方','终验','验收','业务闭环','产品','打假','体验','可读性','操作员','需求','pm','product','acceptance','qa','质量','挑剔']},
  {id:'devops-sre',category:'expert',labelZh:'运维发布官',labelEn:'DevOps & SRE',accent:'#06B6D4',roles:['worker'],backends:['api','cli','harness'],
    recipe:{kind:'expert',pal:6,bg:0,motif:0,ornament:3,rotation:2,detail:2},
    keywords:['运维','部署','发布','网关','sre','devops','docker','k8s','ci','cd','监控','告警','性能','压测','容器','linux','服务','watchdog']},
  {id:'research-scholar',category:'expert',labelZh:'深度研究员',labelEn:'Research Scholar',accent:'#6366F1',roles:['worker','lead'],backends:['api'],
    recipe:{kind:'expert',pal:0,bg:2,motif:1,ornament:1,rotation:7,detail:0},
    keywords:['研究','调研','文献','知识库','百科','洞察','报告','咨询','取证','research','scholar','wiki','knowledge','study','report']},
  {id:'creative-designer',category:'expert',labelZh:'交互设计师',labelEn:'UX Designer',accent:'#D946EF',roles:['worker'],backends:['api'],
    recipe:{kind:'expert',pal:8,bg:4,motif:6,ornament:4,rotation:5,detail:2},
    keywords:['设计','ui','ux','交互','视觉','动效','美学','样式','css','排版','界面','design','creative','visual','prototype']},
  {id:'bot-commander',category:'bot',labelZh:'指挥官机甲',labelEn:'Commander Bot',accent:'#2563EB',roles:['lead'],backends:['cli','harness'],
    recipe:{kind:'bot',pal:11,bg:0,gear:3,visor:1,chassis:0},
    keywords:['指挥','调度','总控','机器人','机甲','bot','commander','orchestrator','captain','master','autopilot','agent']},
  {id:'bot-coder',category:'bot',labelZh:'编程机甲',labelEn:'Code Bot',accent:'#7C3AED',roles:['worker'],backends:['cli','harness'],
    recipe:{kind:'bot',pal:5,bg:3,gear:4,visor:2,chassis:1},
    keywords:['codex','claude','claude-code','devin','opencode','cursor','aider','windsurf','trae','copilot','codebuddy','workbuddy','编程','代码机器人','harness','cli','zcode','grok']},
  {id:'bot-inspector',category:'bot',labelZh:'巡检机器人',labelEn:'Inspector Bot',accent:'#D97706',roles:['reviewer'],backends:['cli','harness'],
    recipe:{kind:'bot',pal:2,bg:1,gear:0,visor:3,chassis:2},
    keywords:['巡检','质检','测试','检查','守护','门禁','inspector','sentinel','checker','lint','test','verify','audit-bot']},
  {id:'bot-quantum',category:'bot',labelZh:'量子算力核',labelEn:'Quantum Core',accent:'#0891B2',roles:['worker','lead'],backends:['cli','harness','api'],
    recipe:{kind:'bot',pal:6,bg:2,gear:2,visor:4,chassis:0},
    keywords:['deepseek','gemini','agy','antigravity','mimo','minimax','glm','qwen','算力','推理','核心','量子','quantum','neural','core','llm']},
  {id:'bot-scout',category:'bot',labelZh:'情报侦察机',labelEn:'Scout Bot',accent:'#10B981',roles:['worker'],backends:['cli','harness','api'],
    recipe:{kind:'bot',pal:3,bg:4,gear:1,visor:0,chassis:1},
    keywords:['搜索','采集','爬虫','情报','侦察','探索','抓取','检索','索引','scout','search','crawl','fetch','radar','index']},
  {id:'bot-assistant',category:'bot',labelZh:'通用智能体',labelEn:'Smart Bot',accent:'#6366F1',roles:['worker','lead','reviewer'],backends:['cli','harness','api'],
    recipe:{kind:'bot',pal:0,bg:2,gear:1,visor:0,chassis:2},
    keywords:['助手','机器人','智能体','自动','客服','助理','bot','assistant','helper','auto','copilot']}
];

var BY_ID = {};
CATALOG.forEach(function(item){ BY_ID[item.id] = item; });
var BOT_HINTS = ['机器人','bot','机甲','自动','cli','harness','agent','droid','auto','助手'];

function escHtml(s){
  return String(s==null?'':s).replace(/[&<>"']/g,function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
  });
}
function isZh(){ return typeof state==='undefined' || state.lang!=='en'; }
function trText(zh,en){ return isZh()?zh:en; }

function hashStr(s){
  var h=2166136261;
  s=String(s||'');
  for(var i=0;i<s.length;i++){ h^=s.charCodeAt(i); h=Math.imul(h,16777619); }
  return (h>>>0).toString(16).padStart(8,'0');
}

function seedBytes(seed){
  var h1=hashStr(seed+'|a'), h2=hashStr(seed+'|b'), h3=hashStr(seed+'|c');
  var full=h1+h2+h3, out=[];
  for(var i=0;i<full.length;i+=2) out.push(parseInt(full.slice(i,i+2),16)||0);
  return out;
}

function formatTokens(n){
  var v=Number(n)||0;
  if(v>=1048576) return (v/1048576).toFixed(v%1048576===0?0:1)+'M';
  if(v>=1024 && v%1024===0) return (v/1024)+'K';
  if(v>=1000) return (v/1000).toFixed(v%1000===0?0:1)+'K';
  return String(v);
}

function matchBest(profile){
  profile = profile || {};
  var nameL = String(profile.name||'').toLowerCase();
  var roleL = String(profile.role||'worker').toLowerCase();
  var backendL = String(profile.backend||'api').toLowerCase();
  var harnessL = String(profile.harness||'').toLowerCase();
  var capsL = (Array.isArray(profile.capabilities)?profile.capabilities:String(profile.capabilities||'').split(/[,，]/)).join(' ').toLowerCase();
  var attrsL = profile.attributes ? (typeof profile.attributes==='string'?profile.attributes:JSON.stringify(profile.attributes)).toLowerCase() : '';
  var promptL = String(profile.prompt||'').slice(0,1200).toLowerCase();
  var preferBot = backendL==='cli'||backendL==='harness'||BOT_HINTS.some(function(t){ return nameL.indexOf(t)>=0; });

  var best=null, bestScore=-1, bestHits=[];
  CATALOG.forEach(function(item){
    var score=0, hits=[];
    if(item.roles.indexOf(roleL)>=0) score += item.roles[0]===roleL ? 2.6 : 1.4;
    if(preferBot && item.category==='bot') score += 2.8;
    else if(!preferBot && item.category==='expert') score += 1.2;
    if(item.backends.indexOf(backendL)>=0) score += 0.6;
    item.keywords.forEach(function(kw){
      var kwL=kw.toLowerCase(), hit=false;
      if(nameL.indexOf(kwL)>=0){ score+=4.5; hit=true; }
      if(harnessL && harnessL.indexOf(kwL)>=0){ score+=5.0; hit=true; }
      if(capsL.indexOf(kwL)>=0){ score+=3.0; hit=true; }
      if(attrsL.indexOf(kwL)>=0){ score+=2.5; hit=true; }
      if(promptL.indexOf(kwL)>=0){ score+=1.1; hit=true; }
      if(hit && hits.length<3 && hits.indexOf(kw)<0) hits.push(kw);
    });
    if(score>bestScore){ bestScore=score; best=item; bestHits=hits; }
  });
  var chosen = best || BY_ID[preferBot?'bot-coder':(roleL==='lead'?'architect-lead':(roleL==='reviewer'?'security-guardian':'fullstack-engineer'))];
  var reason = bestHits.length
    ? trText('匹配关键词：','Matched: ') + bestHits.join(' / ')
    : trText('按'+(chosen.category==='bot'?'机器人':'专家')+'角色自动匹配','Auto-matched by '+(chosen.category==='bot'?'bot':'expert')+' role');
  return {
    id: chosen.id, mode: 'auto', category: chosen.category, style: chosen.category,
    label: chosen.labelZh, labelEn: chosen.labelEn, accent: chosen.accent,
    reason: reason, seed: hashStr([profile.name,profile.role,profile.backend,profile.harness].join('|'))
  };
}

function resolveAvatar(expert){
  if(expert && expert.avatar && expert.avatar.id && (BY_ID[expert.avatar.id] || expert.avatar.id==='generated')){
    return expert.avatar;
  }
  return matchBest(expert||{});
}

function renderBackdropMotif(idx, glow){
  var m = idx % 5;
  if(m===0) return '<circle cx="40" cy="42" r="28" fill="none" stroke="rgba(255,255,255,.16)" stroke-width="1.4" stroke-dasharray="6 5"/><circle cx="64" cy="18" r="3" fill="'+glow+'" opacity=".65"/><circle cx="15" cy="24" r="2" fill="#FFF" opacity=".45"/>';
  if(m===1) return '<circle cx="18" cy="18" r="14" fill="'+glow+'" opacity=".16"/><circle cx="65" cy="24" r="10" fill="#FFF" opacity=".11"/><circle cx="62" cy="60" r="12" fill="'+glow+'" opacity=".12"/>';
  if(m===2) return '<path d="M16 16l1.5 3.5L21 21l-3.5 1.5L16 26l-1.5-3.5L11 21l3.5-1.5Z" fill="#FFF" opacity=".55"/><path d="M63 14l1.1 2.4L66.5 17.5l-2.4 1.1L63 21l-1.1-2.4L59.5 17.5l2.4-1.1Z" fill="'+glow+'" opacity=".8"/><circle cx="58" cy="28" r="1.6" fill="#FFF" opacity=".5"/>';
  if(m===3) return '<path d="M-4 54L56 -4M18 84L84 18" stroke="rgba(255,255,255,.10)" stroke-width="10"/><circle cx="64" cy="17" r="2.2" fill="#FFF" opacity=".5"/>';
  return '<ellipse cx="40" cy="40" rx="32" ry="13" transform="rotate(-24 40 40)" fill="none" stroke="rgba(255,255,255,.18)" stroke-width="1.5"/><circle cx="66" cy="27" r="2.6" fill="'+glow+'" opacity=".85"/>';
}

function fmtNum(v){
  return String(Math.round(v*10)/10);
}

function polarPoint(cx,cy,r,deg){
  var rad=(deg-90)*Math.PI/180;
  return [cx+r*Math.cos(rad), cy+r*Math.sin(rad)];
}

function xy(p){ return fmtNum(p[0])+' '+fmtNum(p[1]); }

function polygonPoints(cx,cy,r,count,rot){
  var pts=[];
  for(var i=0;i<count;i++) pts.push(xy(polarPoint(cx,cy,r,rot+i*360/count)));
  return pts.join(' ');
}

function starPoints(cx,cy,outerR,innerR,count,rot){
  var pts=[];
  for(var i=0;i<count*2;i++){
    var rr=i%2?innerR:outerR;
    pts.push(xy(polarPoint(cx,cy,rr,rot+i*180/count)));
  }
  return pts.join(' ');
}

function petalPath(cx,cy,r,deg){
  var c1=polarPoint(cx,cy,r*.42,deg-30), c2=polarPoint(cx,cy,r*.88,deg-12), tip=polarPoint(cx,cy,r,deg);
  var c3=polarPoint(cx,cy,r*.88,deg+12), c4=polarPoint(cx,cy,r*.42,deg+30);
  return 'M'+xy([cx,cy])+' C'+xy(c1)+' '+xy(c2)+' '+xy(tip)+' C'+xy(c3)+' '+xy(c4)+' '+xy([cx,cy])+'Z';
}

function renderExpertMotif(rec, pal, uid){
  var motif=rec.motif%10, ornament=rec.ornament%5, rotation=rec.rotation%8, detail=rec.detail%4;
  var rot=rotation*7+detail*3, out='', i, j, a, count, p1, p2, p3, c, pts, nodes, lines, d, x, yv, amp;

  if(motif===0){
    var sats='';
    for(i=0;i<3;i++){
      a=rot+i*120; p1=polarPoint(40,40,29,a);
      sats+='<circle cx="'+fmtNum(p1[0])+'" cy="'+fmtNum(p1[1])+'" r="'+(i===0?3.4:2.4)+'" fill="'+(i===0?'#FFF':pal[2])+'" stroke="'+pal[5]+'" stroke-width="1.1"/>';
    }
    return '<g transform="rotate('+rot+' 40 40)">'
      +'<ellipse cx="40" cy="40" rx="29" ry="10.5" fill="none" stroke="url(#mav-line-'+uid+')" stroke-width="2.1" opacity=".9"/>'
      +'<ellipse cx="40" cy="40" rx="29" ry="10.5" transform="rotate(60 40 40)" fill="none" stroke="'+pal[2]+'" stroke-width="1.5" opacity=".68"/>'
      +'<ellipse cx="40" cy="40" rx="29" ry="10.5" transform="rotate(120 40 40)" fill="none" stroke="#FFF" stroke-width="1.1" opacity=".46"/>'
      +'<circle cx="40" cy="40" r="18" fill="rgba(255,255,255,.07)" stroke="rgba(255,255,255,.22)" stroke-width="1"/>'
      +sats
      +'<circle cx="40" cy="40" r="10" fill="url(#mav-core-'+uid+')" stroke="rgba(255,255,255,.7)" stroke-width="1.2"/>'
      +'<circle cx="36.5" cy="36" r="2.2" fill="#FFF" opacity=".82"/>'
      +'</g>';
  }

  if(motif===1){
    count=6+(ornament%3)*2;
    for(i=0;i<count;i++){
      a=rot+i*360/count;
      out+='<path d="'+petalPath(40,40,29+(detail%2)*2,a)+'" fill="'+(i%2?pal[4]:pal[5])+'" fill-opacity="'+(i%2?'.48':'.66')+'" stroke="rgba(255,255,255,.45)" stroke-width=".75"/>';
    }
    return '<g>'+out
      +'<circle cx="40" cy="40" r="14" fill="rgba(255,255,255,.10)" stroke="url(#mav-line-'+uid+')" stroke-width="1.8"/>'
      +'<polygon points="'+starPoints(40,40,10,4.2,5,rot+18)+'" fill="url(#mav-core-'+uid+')" stroke="#FFF" stroke-width=".9"/>'
      +'<circle cx="40" cy="40" r="2.3" fill="#FFF"/>'
      +'</g>';
  }

  if(motif===2){
    count=6; nodes=[];
    for(i=0;i<count;i++) nodes.push(polarPoint(40,40,28,rot+30+i*360/count));
    var facets='', spokes='';
    for(i=0;i<count;i++){
      p1=nodes[i]; p2=nodes[(i+1)%count];
      facets+='<path d="M40 40 L'+xy(p1)+' '+xy(p2)+'Z" fill="'+(i%2?pal[4]:pal[1])+'" fill-opacity="'+(i%2?'.42':'.28')+'"/>';
      spokes+='<path d="M40 40 L'+xy(p1)+'" stroke="rgba(255,255,255,.26)" stroke-width=".85"/>';
    }
    return '<g>'
      +'<polygon points="'+polygonPoints(40,40,28,6,rot+30)+'" fill="url(#mav-facet-'+uid+')" stroke="url(#mav-line-'+uid+')" stroke-width="2" stroke-linejoin="round"/>'
      +facets+spokes
      +'<polygon points="'+polygonPoints(40,40,13,4,rot+45)+'" fill="url(#mav-core-'+uid+')" stroke="#FFF" stroke-width="1.2"/>'
      +'<path d="M31 25L40 13l9 12" fill="none" stroke="#FFF" stroke-width="1.5" stroke-linecap="round" opacity=".66"/>'
      +'</g>';
  }

  if(motif===3){
    count=7; nodes=[]; lines='';
    for(i=0;i<count;i++) nodes.push(polarPoint(40,40,17+((i*5+detail*4)%11),rot+i*51));
    for(i=0;i<count;i++){
      p1=nodes[i]; p2=nodes[(i+1)%count];
      lines+='<path d="M'+xy(p1)+' L'+xy(p2)+'" stroke="url(#mav-line-'+uid+')" stroke-width="1.25" opacity=".62"/>';
      p3=nodes[(i+3)%count];
      if(i%2===0) lines+='<path d="M'+xy(p1)+' L'+xy(p3)+'" stroke="#FFF" stroke-width=".8" opacity=".24"/>';
    }
    out='';
    for(i=0;i<count;i++){
      p1=nodes[i];
      out+='<circle cx="'+fmtNum(p1[0])+'" cy="'+fmtNum(p1[1])+'" r="'+(i%3===0?3.1:2.2)+'" fill="'+(i%3===0?'#FFF':pal[2])+'" stroke="'+pal[5]+'" stroke-width=".9"/>';
    }
    return '<g>'
      +'<polygon points="'+polygonPoints(40,40,29,6,rot)+'" fill="none" stroke="rgba(255,255,255,.20)" stroke-width="1.2"/>'
      +lines+out
      +'<polygon points="'+starPoints(40,40,8,3.4,5,rot)+'" fill="url(#mav-core-'+uid+')" stroke="#FFF" stroke-width=".8"/>'
      +'</g>';
  }

  if(motif===4){
    var waves='';
    for(j=0;j<3;j++){
      amp=4+j*1.8; d='M14 '+fmtNum(40+(j-1)*7);
      for(x=18;x<=66;x+=4){
        yv=40+(j-1)*7+Math.sin((x+j*17+rot)/7.5)*amp;
        d+=' L'+x+' '+fmtNum(yv);
      }
      waves+='<path d="'+d+'" fill="none" stroke="'+(j===1?'url(#mav-line-'+uid+')':(j===0?pal[2]:'#FFF'))+'" stroke-width="'+(2.2-j*.35)+'" stroke-linecap="round" opacity="'+(0.9-j*.18)+'"/>';
    }
    return '<g>'
      +'<circle cx="40" cy="40" r="28" fill="none" stroke="rgba(255,255,255,.22)" stroke-width="1.2"/>'
      +'<circle cx="40" cy="40" r="21" fill="none" stroke="'+pal[2]+'" stroke-width="1" stroke-dasharray="4 5" opacity=".62"/>'
      +waves
      +'<circle cx="40" cy="40" r="8.5" fill="url(#mav-core-'+uid+')" stroke="#FFF" stroke-width="1.1"/>'
      +'<circle cx="59" cy="31" r="2.7" fill="#FFF"/><circle cx="22" cy="51" r="2.2" fill="'+pal[2]+'"/>'
      +'</g>';
  }

  if(motif===5){
    count=8;
    for(i=0;i<count;i++){
      a=rot+i*360/count;
      p1=polarPoint(40,40,8.5,a-18); p2=polarPoint(40,40,30,a); p3=polarPoint(40,40,8.5,a+18); c=polarPoint(40,40,20,a+24);
      out+='<path d="M'+xy(p1)+' L'+xy(p2)+' Q'+xy(c)+' '+xy(p3)+'Z" fill="'+(i%2?pal[4]:pal[1])+'" fill-opacity="'+(i%2?'.56':'.34')+'" stroke="rgba(255,255,255,.32)" stroke-width=".7"/>';
    }
    return '<g>'+out
      +'<circle cx="40" cy="40" r="26" fill="none" stroke="url(#mav-line-'+uid+')" stroke-width="1.7"/>'
      +'<circle cx="40" cy="40" r="11" fill="url(#mav-core-'+uid+')" stroke="#FFF" stroke-width="1.2"/>'
      +'<circle cx="40" cy="40" r="4" fill="#0F172A" opacity=".72"/>'
      +'</g>';
  }

  if(motif===6){
    count=5; nodes=[]; lines='';
    for(i=0;i<count;i++) nodes.push(polarPoint(40,40,28,rot+i*360/count));
    for(i=0;i<count;i++){
      p1=nodes[i]; p2=nodes[(i+2)%count];
      lines+='<path d="M'+xy(p1)+' L'+xy(p2)+'" stroke="url(#mav-line-'+uid+')" stroke-width="1.8" stroke-linecap="round" opacity=".82"/>';
    }
    out='';
    for(i=0;i<count;i++){
      a=rot+i*360/count; p1=polarPoint(40,40,31,a); p2=polarPoint(40,40,24,a);
      out+='<path d="M'+xy(p1)+' L'+xy(p2)+'" stroke="#FFF" stroke-width="'+(i%2?1.1:1.8)+'" stroke-linecap="round" opacity=".68"/>';
    }
    return '<g>'
      +'<circle cx="40" cy="40" r="29" fill="none" stroke="rgba(255,255,255,.18)" stroke-width="1.4" stroke-dasharray="7 5"/>'
      +lines+out
      +'<polygon points="'+polygonPoints(40,40,10,4,rot+45)+'" fill="url(#mav-core-'+uid+')" stroke="#FFF" stroke-width="1.1"/>'
      +'</g>';
  }

  if(motif===7){
    var tri1=polygonPoints(40,40,27,3,rot), tri2=polygonPoints(40,40,27,3,rot+60), hex=polygonPoints(40,40,21,6,rot+30);
    return '<g>'
      +'<circle cx="40" cy="40" r="29" fill="none" stroke="rgba(255,255,255,.18)" stroke-width="1.2"/>'
      +'<polygon points="'+tri1+'" fill="'+pal[4]+'" fill-opacity=".20" stroke="url(#mav-line-'+uid+')" stroke-width="1.8" stroke-linejoin="round"/>'
      +'<polygon points="'+tri2+'" fill="#FFF" fill-opacity=".08" stroke="#FFF" stroke-width="1.3" stroke-linejoin="round" opacity=".78"/>'
      +'<polygon points="'+hex+'" fill="none" stroke="'+pal[2]+'" stroke-width="1.5" opacity=".86"/>'
      +'<circle cx="40" cy="40" r="10" fill="url(#mav-core-'+uid+')" stroke="#FFF" stroke-width="1.1"/>'
      +'<circle cx="40" cy="40" r="3" fill="#FFF"/>'
      +'</g>';
  }

  if(motif===8){
    count=8; lines=''; out='';
    for(i=0;i<count;i++){
      a=rot+i*360/count; p1=polarPoint(40,40,11,a); p2=polarPoint(40,40,27,a);
      lines+='<path d="M'+xy(p1)+' L'+xy(p2)+'" stroke="'+(i%2?pal[2]:'#FFF')+'" stroke-width="'+(i%2?1.2:1.8)+'" stroke-linecap="round" opacity=".78"/>';
      out+='<circle cx="'+fmtNum(p2[0])+'" cy="'+fmtNum(p2[1])+'" r="'+(i%2?2.2:2.9)+'" fill="'+(i%2?pal[2]:'#FFF')+'"/>';
      if(i%2===0) out+='<rect x="34" y="9" width="12" height="7" rx="2" transform="rotate('+a+' 40 40)" fill="url(#mav-facet-'+uid+')" stroke="'+pal[2]+'" stroke-width=".9"/>';
    }
    return '<g>'
      +'<circle cx="40" cy="40" r="29" fill="none" stroke="url(#mav-line-'+uid+')" stroke-width="1.7" stroke-dasharray="9 4"/>'
      +lines+out
      +'<rect x="30" y="30" width="20" height="20" rx="5" transform="rotate('+rot+' 40 40)" fill="url(#mav-core-'+uid+')" stroke="#FFF" stroke-width="1.2"/>'
      +'<circle cx="40" cy="40" r="4" fill="#FFF"/>'
      +'</g>';
  }

  var ribbons='';
  for(i=0;i<5;i++){
    a=rot+i*72; p1=polarPoint(40,40,29,a); c=polarPoint(40,40,23,a+18); p2=polarPoint(40,40,14,a-24);
    ribbons+='<path d="M40 40 C'+xy(p2)+' '+xy(c)+' '+xy(p1)+'" fill="none" stroke="url(#mav-line-'+uid+')" stroke-width="'+(2.5-i*.18)+'" stroke-linecap="round" opacity=".78"/>'
      +'<circle cx="'+fmtNum(p1[0])+'" cy="'+fmtNum(p1[1])+'" r="'+(2.7-i*.16)+'" fill="'+(i%2?pal[2]:'#FFF')+'" opacity=".92"/>';
  }
  return '<g>'
    +'<polygon points="'+starPoints(40,40,28,12,5,rot)+'" fill="url(#mav-facet-'+uid+')" fill-opacity=".58" stroke="rgba(255,255,255,.34)" stroke-width="1"/>'
    +ribbons
    +'<polygon points="'+starPoints(40,40,10,4.2,5,rot+36)+'" fill="url(#mav-core-'+uid+')" stroke="#FFF" stroke-width="1"/>'
    +'</g>';
}

function renderExpertEmblem(rec, uid){
  var pal = PALETTES[rec.pal % PALETTES.length];
  var ex = {
    motif: rec.motif==null ? (rec.hair||0)%10 : rec.motif%10,
    ornament: rec.ornament==null ? (rec.acc||0)%5 : rec.ornament%5,
    rotation: rec.rotation==null ? (rec.hc||0)%8 : rec.rotation%8,
    detail: rec.detail==null ? (rec.expr||0)%4 : rec.detail%4
  };

  return '<defs>'
    +'<clipPath id="mav-cp-'+uid+'"><rect width="80" height="80" rx="22"/></clipPath>'
    +'<linearGradient id="mav-bg-'+uid+'" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="'+pal[0]+'"/><stop offset="100%" stop-color="'+pal[1]+'"/></linearGradient>'
    +'<radialGradient id="mav-gl-'+uid+'" cx="50%" cy="38%" r="54%"><stop offset="0%" stop-color="'+pal[2]+'" stop-opacity=".46"/><stop offset="100%" stop-color="'+pal[2]+'" stop-opacity="0"/></radialGradient>'
    +'<radialGradient id="mav-core-'+uid+'" cx="38%" cy="30%" r="72%"><stop offset="0%" stop-color="#FFF"/><stop offset="42%" stop-color="'+pal[2]+'"/><stop offset="100%" stop-color="'+pal[4]+'"/></radialGradient>'
    +'<linearGradient id="mav-line-'+uid+'" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#FFF"/><stop offset="52%" stop-color="'+pal[2]+'"/><stop offset="100%" stop-color="'+pal[5]+'"/></linearGradient>'
    +'<linearGradient id="mav-facet-'+uid+'" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="'+pal[5]+'"/><stop offset="54%" stop-color="'+pal[4]+'"/><stop offset="100%" stop-color="'+pal[3]+'"/></linearGradient>'
    +'</defs>'
    +'<g clip-path="url(#mav-cp-'+uid+')">'
    +'<rect width="80" height="80" fill="url(#mav-bg-'+uid+')"/>'
    +'<circle cx="40" cy="34" r="38" fill="url(#mav-gl-'+uid+')"/>'
    +renderBackdropMotif(rec.bg||0, pal[2])
    +'<circle cx="40" cy="40" r="30" fill="rgba(2,6,23,.18)" stroke="rgba(255,255,255,.17)" stroke-width="1"/>'
    +renderExpertMotif(ex, pal, uid)
    +'<path d="M0 22C0 10 10 0 22 0h36C44 12 24 22 0 28Z" fill="rgba(255,255,255,.15)"/>'
    +'</g>'
    +'<rect x=".75" y=".75" width="78.5" height="78.5" rx="21.25" fill="none" stroke="rgba(255,255,255,.28)" stroke-width="1.5"/>';
}

function renderBotPortrait(rec, uid){
  var pal = PALETTES[rec.pal % PALETTES.length];
  var gear = rec.gear % 5, visor = rec.visor % 5, chassis = rec.chassis % 3;

  var gearHtml = '';
  if(gear===0){
    gearHtml = '<path d="M28 19l-4-8M52 19l4-8" stroke="'+pal[2]+'" stroke-width="2.6" stroke-linecap="round"/><circle cx="24" cy="10" r="3" fill="#FFF"/><circle cx="56" cy="10" r="3" fill="'+pal[2]+'"/>';
  }else if(gear===1){
    gearHtml = '<path d="M22 25L18 11l12 8Z" fill="url(#mav-sh-'+uid+')" stroke="'+pal[2]+'" stroke-width="1.5" stroke-linejoin="round"/><path d="M58 25L62 11l-12 8Z" fill="url(#mav-sh-'+uid+')" stroke="'+pal[2]+'" stroke-width="1.5" stroke-linejoin="round"/>';
  }else if(gear===2){
    gearHtml = '<ellipse cx="40" cy="13" rx="15" ry="4" fill="none" stroke="'+pal[2]+'" stroke-width="2.4"/><ellipse cx="40" cy="13" rx="15" ry="4" fill="none" stroke="#FFF" stroke-width="1" opacity=".7"/>';
  }else if(gear===3){
    gearHtml = '<path d="M40 10l-12 10 12-3 12 3Z" fill="'+pal[2]+'" stroke="#FFF" stroke-width="1.1" stroke-linejoin="round"/>';
  }else{
    gearHtml = '<rect x="13" y="30" width="6.5" height="16" rx="3.2" fill="'+pal[4]+'" stroke="'+pal[2]+'" stroke-width="1.4"/><rect x="60.5" y="30" width="6.5" height="16" rx="3.2" fill="'+pal[4]+'" stroke="'+pal[2]+'" stroke-width="1.4"/><path d="M40 12v8" stroke="'+pal[2]+'" stroke-width="2.4" stroke-linecap="round"/><circle cx="40" cy="11" r="2.6" fill="#FFF"/>';
  }

  var body = '<path d="M15 82c2-14 11-22 25-22s23 8 25 22Z" fill="url(#mav-cl-'+uid+')" stroke="rgba(255,255,255,.24)" stroke-width="1.4"/>'
    +'<rect x="35" y="54" width="10" height="8" rx="3" fill="#0F172A"/>'
    +(chassis===0 ? '<polygon points="40,63 45,69 40,75 35,69" fill="'+pal[2]+'"/><circle cx="40" cy="69" r="2.2" fill="#FFF"/>'
      : chassis===1 ? '<rect x="31" y="66" width="18" height="6" rx="3" fill="#0F172A" stroke="'+pal[2]+'" stroke-width="1.3"/><circle cx="36" cy="69" r="1.7" fill="'+pal[2]+'"/><circle cx="44" cy="69" r="1.7" fill="#FFF"/>'
      : '<circle cx="40" cy="69" r="5" fill="#0F172A" stroke="'+pal[2]+'" stroke-width="1.8"/><circle cx="40" cy="69" r="2.2" fill="#FFF"/>');

  var head = '<rect x="18" y="20" width="44" height="36" rx="16" fill="url(#mav-sh-'+uid+')" stroke="rgba(255,255,255,.45)" stroke-width="1.6"/>'
    +'<path d="M25 23h30" stroke="#FFF" stroke-width="2.2" stroke-linecap="round" opacity=".5"/>'
    +'<rect x="23" y="27" width="34" height="22" rx="10" fill="#0B1120" stroke="'+pal[2]+'" stroke-width="1.4"/>'
    +'<path d="M26 30h14c-4 3-8 6-14 8Z" fill="rgba(255,255,255,.12)"/>';

  var eyes = '';
  if(visor===0){
    eyes = '<path d="M29 39c1.8-3.4 5.4-3.4 7.2 0M43.8 39c1.8-3.4 5.4-3.4 7.2 0" fill="none" stroke="'+pal[2]+'" stroke-width="3" stroke-linecap="round"/>'
      +'<path d="M36 44c2 1.8 6 1.8 8 0" fill="none" stroke="#FFF" stroke-width="2" stroke-linecap="round" opacity=".8"/>';
  }else if(visor===1){
    eyes = '<circle cx="33" cy="38" r="4.6" fill="'+pal[5]+'" opacity=".35"/><circle cx="33" cy="38" r="3" fill="'+pal[2]+'"/><circle cx="34" cy="37" r="1.1" fill="#FFF"/>'
      +'<circle cx="47" cy="38" r="4.6" fill="'+pal[5]+'" opacity=".35"/><circle cx="47" cy="38" r="3" fill="'+pal[2]+'"/><circle cx="48" cy="37" r="1.1" fill="#FFF"/>';
  }else if(visor===2){
    eyes = '<path d="M34 34.5L29.5 38L34 41.5M46 34.5L50.5 38L46 41.5M41.8 33.5L38.2 42.5" fill="none" stroke="'+pal[2]+'" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>';
  }else if(visor===3){
    eyes = '<circle cx="40" cy="38" r="7" fill="none" stroke="'+pal[2]+'" stroke-width="2"/><circle cx="40" cy="38" r="3.4" fill="#FFF"/><path d="M28 38h4M48 38h4" stroke="'+pal[5]+'" stroke-width="2" stroke-linecap="round"/>';
  }else{
    eyes = '<path d="M33 33.5l1.3 3.2L37.5 38l-3.2 1.3L33 42.5l-1.3-3.2L28.5 38l3.2-1.3Z" fill="'+pal[2]+'"/>'
      +'<path d="M47 33.5l1.3 3.2L51.5 38l-3.2 1.3L47 42.5l-1.3-3.2L42.5 38l3.2-1.3Z" fill="#FFF"/>';
  }

  return '<defs>'
    +'<clipPath id="mav-cp-'+uid+'"><rect width="80" height="80" rx="22"/></clipPath>'
    +'<linearGradient id="mav-bg-'+uid+'" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="'+pal[0]+'"/><stop offset="100%" stop-color="'+pal[1]+'"/></linearGradient>'
    +'<radialGradient id="mav-gl-'+uid+'" cx="50%" cy="40%" r="55%"><stop offset="0%" stop-color="'+pal[2]+'" stop-opacity=".44"/><stop offset="100%" stop-color="'+pal[2]+'" stop-opacity="0"/></radialGradient>'
    +'<linearGradient id="mav-sh-'+uid+'" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#F8FAFC"/><stop offset="58%" stop-color="#CBD5E1"/><stop offset="100%" stop-color="#94A3B8"/></linearGradient>'
    +'<linearGradient id="mav-cl-'+uid+'" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="'+pal[4]+'"/><stop offset="100%" stop-color="'+pal[3]+'"/></linearGradient>'
    +'</defs>'
    +'<g clip-path="url(#mav-cp-'+uid+')">'
    +'<rect width="80" height="80" fill="url(#mav-bg-'+uid+')"/>'
    +'<circle cx="40" cy="36" r="38" fill="url(#mav-gl-'+uid+')"/>'
    +renderBackdropMotif(rec.bg||0, pal[2])
    +gearHtml + body + head + eyes
    +'<path d="M0 22C0 10 10 0 22 0h36C44 12 24 22 0 28Z" fill="rgba(255,255,255,.15)"/>'
    +'</g>'
    +'<rect x=".75" y=".75" width="78.5" height="78.5" rx="21.25" fill="none" stroke="rgba(255,255,255,.28)" stroke-width="1.5"/>';
}

function recipeFromSeed(seed, kind){
  var b = seedBytes(seed||'allharness');
  return {
    kind: kind==='bot'?'bot':'expert',
    pal: b[0] % PALETTES.length,
    bg: b[1] % 5,
    motif: b[3] % 10,
    ornament: b[5] % 5,
    rotation: b[4] % 8,
    detail: b[7] % 4,
    gear: b[3] % 5,
    visor: b[4] % 5,
    chassis: b[5] % 3
  };
}

function renderSvg(avatar, expert, size){
  var sz = Number(size)||32;
  var av = (avatar && avatar.id) ? avatar : resolveAvatar(expert||{});
  var uid = ++svgSeq;
  var rec;
  if(av.id==='generated'){
    var kind = (av.style||av.category)==='bot' ? 'bot' : 'expert';
    rec = recipeFromSeed(av.seed || (expert&&expert.name) || 'agent', kind);
  }else{
    var item = BY_ID[av.id] || CATALOG[0];
    rec = item.recipe;
  }
  var inner = rec.kind==='bot' ? renderBotPortrait(rec, uid) : renderExpertEmblem(rec, uid);
  return '<svg class="mas-av-svg" viewBox="0 0 80 80" width="'+sz+'" height="'+sz+'" aria-hidden="true">'+inner+'</svg>';
}

function renderSidebarHtml(experts, editingId, filter, roleFn){
  filter = filter || {q:'', role:'all'};
  var q = String(filter.q||'').trim().toLowerCase();
  var rf = filter.role || 'all';
  var list = (experts||[]).filter(function(e){
    if(rf!=='all' && e.role!==rf) return false;
    if(!q) return true;
    var hay = [e.name, e.role, e.backend, e.harness, (e.capabilities||[]).join(' ')].join(' ').toLowerCase();
    return hay.indexOf(q)>=0;
  });
  var roles = [['all',trText('全部','All')],['lead',trText('主理人','Lead')],['worker',trText('执行','Worker')],['reviewer',trText('审计','Review')]];
  var controls = '<div class="mas-exp-filter">'
    +'<input id="mas-exp-search" class="mas-exp-search" type="search" value="'+escHtml(filter.q||'')+'" placeholder="'+escHtml(trText('搜索专家、标签或引擎…','Search experts, tags, engine…'))+'">'
    +'<div class="mas-exp-role-tabs">'+roles.map(function(r){
      return '<button type="button" class="mas-exp-rtab'+(rf===r[0]?' is-active':'')+'" data-mas="exp-filter-role" data-role="'+r[0]+'">'+escHtml(r[1])+'</button>';
    }).join('')+'</div></div>';
  var cards = list.length ? list.map(function(e){
    var av = resolveAvatar(e);
    var active = editingId && e.id===editingId;
    var outK = formatTokens(e.maxOutputTokens||DEFAULT_MAX_OUTPUT_TOKENS);
    var totK = formatTokens(e.maxTotalTokens||DEFAULT_MAX_TOTAL_TOKENS);
    return '<button type="button" class="mas-room mas-exp-card'+(active?' selected':'')+(e.archived?' is-archived':'')+'" data-mas="edit-expert" data-id="'+escHtml(e.id)+'">'
      +'<span class="mas-exp-card-av">'+renderSvg(av,e,38)+'</span>'
      +'<span class="mas-exp-card-body">'
      +'<strong>'+escHtml(e.name)+(e.archived?' <em>'+trText('已归档','Archived')+'</em>':'')+'</strong>'
      +'<span class="mas-exp-card-meta"><i class="mas-role-dot" data-role="'+escHtml(e.role)+'"></i>'+escHtml(roleFn(e.role)+' · '+(e.harness||e.backend))+'<b class="mas-exp-tok-mini">'+escHtml(outK+'/'+totK)+'</b></span>'
      +'<small>'+escHtml(e.enabled!==false?(e.capabilities||[]).slice(0,3).join(' · '):trText('已停用','Disabled'))+'</small>'
      +'</span></button>';
  }).join('') : '<div class="mas-empty">'+escHtml(trText('没有匹配的专家或机器人','No matching experts or bots'))+'</div>';
  return controls + '<div class="mas-exp-list">'+cards+'</div>';
}

function renderHeroHtml(e, av, pickerOpen, pickerCat, roleFn){
  var nameVal = e.name || trText('未命名专家 / 机器人','Untitled Expert / Bot');
  var roleVal = e.role || 'worker';
  var backendVal = e.backend || 'api';
  var outTok = Number(e.maxOutputTokens)||DEFAULT_MAX_OUTPUT_TOKENS;
  var totTok = Number(e.maxTotalTokens)||DEFAULT_MAX_TOTAL_TOKENS;
  var isAuto = !av || av.mode!=='manual';
  var curStyle = (av && (av.style||av.category))==='bot' ? 'bot' : 'expert';
  var labelText = av ? (isZh()?av.label:(av.labelEn||av.label)) : '';
  var reasonText = (av && av.reason) || '';
  var cat = pickerCat || 'all';
  var cats = [['all',trText('全部典藏 (16)','All (16)')],['expert',trText('抽象专家 (10)','Abstract (10)')],['bot',trText('赛博机甲 (6)','Mechas (6)')]];
  var gridItems = CATALOG.filter(function(item){ return cat==='all'||item.category===cat; }).map(function(item){
    var sel = av && av.id===item.id;
    return '<button type="button" class="mas-av-tile'+(sel?' is-selected':'')+'" data-mas="pick-avatar" data-avatar-id="'+item.id+'" title="'+escHtml(isZh()?item.labelZh:item.labelEn)+'">'
      +renderSvg({id:item.id},e,48)
      +'<span>'+escHtml(isZh()?item.labelZh:item.labelEn)+'</span></button>';
  }).join('');
  return '<section class="mas-hero-card" id="mas-hero-card" style="--av-accent:'+escHtml((av&&av.accent)||'#6366F1')+'">'
    +'<div class="mas-hero-main">'
    +'<div class="mas-hero-av" id="mas-hero-av">'+renderSvg(av,e,68)+'</div>'
    +'<div class="mas-hero-info">'
    +'<div class="mas-hero-title-row"><h4 id="mas-hero-name">'+escHtml(nameVal)+'</h4>'
    +'<span class="mas-hero-badge" id="mas-hero-role" data-role="'+escHtml(roleVal)+'">'+escHtml(roleFn(roleVal))+'</span>'
    +'<span class="mas-hero-badge is-sub" id="mas-hero-backend">'+escHtml(backendVal.toUpperCase())+'</span>'
    +'<span class="mas-hero-badge is-tok" id="mas-hero-tok">'+escHtml(trText('单次 ','Out ')+formatTokens(outTok)+' · '+trText('总限 ','Total ')+formatTokens(totTok))+'</span></div>'
    +'<div class="mas-hero-sub" id="mas-hero-avatar-note"><span class="mas-av-mode-pill'+(isAuto?' is-auto':'')+'">'+(isAuto?trText('✨ 智能匹配','✨ Auto-matched'):trText('专属精绘','Custom'))+'</span>'
    +'<strong>'+escHtml(labelText)+'</strong>'+(reasonText?'<span>'+escHtml(reasonText)+'</span>':'')+'</div>'
    +'<div class="mas-hero-actions">'
    +'<button type="button" class="btn sm primary" data-mas="gen-avatar-crest">'+escHtml(trText('✨ 随机精绘头像','✨ Generate emblem'))+'</button>'
    +'<button type="button" class="btn sm" data-mas="toggle-avatar-kind">'+escHtml(curStyle==='bot'?trText('切换为抽象徽章','Switch to expert'):trText('切换为赛博机甲','Switch to mecha'))+'</button>'
    +'<button type="button" class="btn sm" data-mas="toggle-avatar-picker">'+escHtml(pickerOpen?trText('收起形象库','Hide gallery'):trText('16款精选形象','Gallery (16)'))+'</button>'
    +'<button type="button" class="btn sm" data-mas="auto-avatar">'+escHtml(trText('智能匹配','Auto-match'))+'</button>'
    +(e.id?'<button type="button" class="btn sm" data-mas="clone-expert">'+escHtml(trText('复制为新专家','Duplicate'))+'</button>':'')
    +'</div></div></div>'
    +'<div class="mas-av-picker" id="mas-av-picker"'+(pickerOpen?'':' hidden')+'>'
    +'<div class="mas-av-picker-bar">'+cats.map(function(c){
      return '<button type="button" class="mas-exp-rtab'+(cat===c[0]?' is-active':'')+'" data-mas="avatar-cat" data-cat="'+c[0]+'">'+escHtml(c[1])+'</button>';
    }).join('')+'</div>'
    +'<div class="mas-av-grid">'+gridItems+'</div></div></section>';
}

function renderTokenSectionHtml(e){
  var outTok = Number(e.maxOutputTokens)||DEFAULT_MAX_OUTPUT_TOKENS;
  var totTok = Number(e.maxTotalTokens)||DEFAULT_MAX_TOTAL_TOKENS;
  var pct = totTok>0 ? Math.min(100, Math.max(1, (outTok/totTok)*100)) : 10;
  var outPresets = [[8192,'8K'],[16384,'16K'],[32768,'32K'],[50000,'50K '+trText('默认','Default')]];
  var totPresets = [[131072,'128K'],[262144,'256K'],[524288,'512K '+trText('默认','Default')],[1048576,'1M']];
  return '<div class="mas-wide mas-token-card">'
    +'<div class="mas-token-head"><strong>'+escHtml(trText('Token 限额与上下文预算','Token Limits & Context Budget'))+'</strong>'
    +'<span id="mas-token-summary" class="mas-token-summary">'+escHtml(trText('单次上限 ','Per-call ')+formatTokens(outTok)+' / '+trText('总限额 ','Total ')+formatTokens(totTok)+' ('+pct.toFixed(1)+'%)')+'</span></div>'
    +'<div class="mas-token-grid">'
    +'<label class="mas-field"><span>'+escHtml(trText('单次最大输出 token（默认 50K）','Max output tokens per call (default 50K)'))+'</span>'
    +'<input id="mas-output" type="number" value="'+outTok+'" min="256" max="50000" step="256" required>'
    +'<div class="mas-tok-chips">'+outPresets.map(function(p){
      return '<button type="button" class="mas-tok-chip'+(outTok===p[0]?' is-active':'')+'" data-mas="set-out-tok" data-val="'+p[0]+'">'+escHtml(p[1])+'</button>';
    }).join('')+'</div></label>'
    +'<label class="mas-field"><span>'+escHtml(trText('专家总 token 限制（默认 512K）','Total expert token limit (default 512K)'))+'</span>'
    +'<input id="mas-total-tokens" type="number" value="'+totTok+'" min="16384" max="2097152" step="4096" required>'
    +'<div class="mas-tok-chips">'+totPresets.map(function(p){
      return '<button type="button" class="mas-tok-chip'+(totTok===p[0]?' is-active':'')+'" data-mas="set-tot-tok" data-val="'+p[0]+'">'+escHtml(p[1])+'</button>';
    }).join('')+'</div></label></div>'
    +'<div class="mas-token-bar"><span id="mas-token-bar-fill" style="width:'+pct.toFixed(1)+'%"></span></div>'
    +'<small class="mas-field-note">'+escHtml(trText('单次输出上限最高 50K（50,000），专家累计上下文与输出总限制默认 512K（524,288）；超限时自动拦截保护，不静默截断。','Single-call output caps at 50K (50,000); total expert context + output defaults to 512K (524,288) with strict non-truncating guardrails.'))+'</small>'
    +'</div>';
}

function renderCapSuggestionsHtml(role){
  var byRole = {
    lead: ['需求澄清','任务拆解','DAG编排','多专家汇总','风险把控'],
    worker: ['深度代码审计','量化策略研究','性能调优','接口契约核查','自动化测试'],
    reviewer: ['防过拟合审计','未来函数排查','安全漏洞审查','甲方终验打假','证据链核验']
  };
  var tags = byRole[role] || byRole.worker;
  return '<div class="mas-cap-suggest"><span>'+escHtml(trText('快捷标签：','Quick tags:'))+'</span>'
    +tags.map(function(t){ return '<button type="button" class="mas-cap-chip" data-mas="add-cap" data-tag="'+escHtml(t)+'">+ '+escHtml(t)+'</button>'; }).join('')
    +'</div>';
}

function updateTokenVisuals(){
  var outEl = document.getElementById('mas-output');
  var totEl = document.getElementById('mas-total-tokens');
  if(!outEl || !totEl) return;
  var outTok = Number(outEl.value)||DEFAULT_MAX_OUTPUT_TOKENS;
  var totTok = Number(totEl.value)||DEFAULT_MAX_TOTAL_TOKENS;
  var pct = totTok>0 ? Math.min(100, Math.max(1, (outTok/totTok)*100)) : 10;
  var sum = document.getElementById('mas-token-summary');
  if(sum) sum.textContent = trText('单次上限 ','Per-call ')+formatTokens(outTok)+' / '+trText('总限额 ','Total ')+formatTokens(totTok)+' ('+pct.toFixed(1)+'%)';
  var fill = document.getElementById('mas-token-bar-fill');
  if(fill) fill.style.width = pct.toFixed(1)+'%';
  var heroTok = document.getElementById('mas-hero-tok');
  if(heroTok) heroTok.textContent = trText('单次 ','Out ')+formatTokens(outTok)+' · '+trText('总限 ','Total ')+formatTokens(totTok);
  document.querySelectorAll('[data-mas="set-out-tok"]').forEach(function(b){ b.classList.toggle('is-active', Number(b.dataset.val)===outTok); });
  document.querySelectorAll('[data-mas="set-tot-tok"]').forEach(function(b){ b.classList.toggle('is-active', Number(b.dataset.val)===totTok); });
}

function readFormProfile(){
  var v=function(id){ var n=document.getElementById(id); return n?n.value:''; };
  return {
    name: v('mas-name').trim(),
    role: v('mas-role') || 'worker',
    backend: v('mas-backend') || 'api',
    harness: v('mas-harness') || '',
    capabilities: v('mas-capabilities').split(/[,，]/).map(function(s){ return s.trim(); }).filter(Boolean),
    prompt: v('mas-prompt'),
    maxOutputTokens: Number(v('mas-output')) || DEFAULT_MAX_OUTPUT_TOKENS,
    maxTotalTokens: Number(v('mas-total-tokens')) || DEFAULT_MAX_TOTAL_TOKENS
  };
}

function refreshHeroNode(profile, avatarState, pickerOpen, pickerCat, roleFn, hasId){
  var card = document.getElementById('mas-hero-card');
  if(!card) return;
  var tmp = document.createElement('div');
  tmp.innerHTML = renderHeroHtml(Object.assign({}, profile, {id: hasId?'1':''}), avatarState, pickerOpen, pickerCat, roleFn);
  if(tmp.firstElementChild) card.replaceWith(tmp.firstElementChild);
}

function syncLive(ctx){
  var form = document.getElementById('mas-expert-form');
  if(!form) return;
  var p = readFormProfile();
  if(ctx.avatar && ctx.avatar.mode !== 'manual'){
    ctx.avatar = matchBest(p);
  }
  var nEl=document.getElementById('mas-hero-name');
  if(nEl) nEl.textContent = p.name || trText('未命名专家 / 机器人','Untitled Expert / Bot');
  var rEl=document.getElementById('mas-hero-role');
  if(rEl){ rEl.dataset.role=p.role; rEl.textContent=ctx.roleFn(p.role); }
  var bEl=document.getElementById('mas-hero-backend');
  if(bEl) bEl.textContent=(p.backend==='api'?'API':(p.harness||p.backend)).toUpperCase();
  var avEl=document.getElementById('mas-hero-av');
  if(avEl) avEl.innerHTML=renderSvg(ctx.avatar,p,68);
  var card=document.getElementById('mas-hero-card');
  if(card && ctx.avatar && ctx.avatar.accent) card.style.setProperty('--av-accent', ctx.avatar.accent);
  var noteEl=document.getElementById('mas-hero-avatar-note');
  if(noteEl && ctx.avatar){
    var isAuto = ctx.avatar.mode!=='manual';
    var lbl = isZh()?ctx.avatar.label:(ctx.avatar.labelEn||ctx.avatar.label);
    noteEl.innerHTML='<span class="mas-av-mode-pill'+(isAuto?' is-auto':'')+'">'+(isAuto?trText('✨ 智能匹配','✨ Auto-matched'):trText('专属精绘','Custom'))+'</span><strong>'+escHtml(lbl)+'</strong>'+(ctx.avatar.reason?'<span>'+escHtml(ctx.avatar.reason)+'</span>':'');
  }
  var pc=document.getElementById('mas-prompt-count');
  if(pc) pc.textContent = String(p.prompt.length) + ' / 8000';
  var cs=document.getElementById('mas-cap-suggest-wrap');
  if(cs && cs.dataset.role!==p.role){ cs.dataset.role=p.role; cs.innerHTML=renderCapSuggestionsHtml(p.role); }
  updateTokenVisuals();
}

function makeGeneratedAvatar(profile, forceStyle){
  var seed = hashStr((profile.name||'agent')+'|'+Date.now()+'|'+Math.random());
  var style = forceStyle || ((profile.backend==='cli'||profile.backend==='harness')?'bot':'expert');
  var rec = recipeFromSeed(seed, style);
  var pal = PALETTES[rec.pal % PALETTES.length];
  return {
    id: 'generated', mode: 'manual', category: style, style: style,
    label: style==='bot'?'赛博机甲精绘':'抽象徽章精绘',
    labelEn: style==='bot'?'Generated Mecha':'Generated Abstract',
    accent: pal[5], reason: trText('代码生成专属徽章','Procedurally generated abstract emblem'), seed: seed
  };
}

function handleAction(action, btn, ctx){
  if(action==='auto-avatar'){
    ctx.avatar = matchBest(readFormProfile());
    refreshHeroNode(readFormProfile(), ctx.avatar, ctx.pickerOpen, ctx.pickerCat, ctx.roleFn, !!(ctx.editing&&ctx.editing.id));
    if(ctx.toast) ctx.toast(trText('已智能匹配最佳形象：','Auto-matched avatar: ')+(isZh()?ctx.avatar.label:ctx.avatar.labelEn));
    return true;
  }
  if(action==='toggle-avatar-picker'){
    ctx.pickerOpen = !ctx.pickerOpen;
    refreshHeroNode(readFormProfile(), ctx.avatar, ctx.pickerOpen, ctx.pickerCat, ctx.roleFn, !!(ctx.editing&&ctx.editing.id));
    return true;
  }
  if(action==='avatar-cat'){
    ctx.pickerCat = btn.dataset.cat || 'all';
    ctx.pickerOpen = true;
    refreshHeroNode(readFormProfile(), ctx.avatar, ctx.pickerOpen, ctx.pickerCat, ctx.roleFn, !!(ctx.editing&&ctx.editing.id));
    return true;
  }
  if(action==='pick-avatar'){
    var item = BY_ID[btn.dataset.avatarId];
    if(item){
      var p = readFormProfile();
      ctx.avatar = {id:item.id,mode:'manual',category:item.category,style:item.category,label:item.labelZh,labelEn:item.labelEn,accent:item.accent,reason:trText('精选典藏徽章','Curated emblem'),seed:hashStr(p.name+'|'+item.id)};
      refreshHeroNode(p, ctx.avatar, ctx.pickerOpen, ctx.pickerCat, ctx.roleFn, !!(ctx.editing&&ctx.editing.id));
    }
    return true;
  }
  if(action==='gen-avatar-crest'){
    var gp = readFormProfile();
    var curStyle = (ctx.avatar && (ctx.avatar.style||ctx.avatar.category))==='bot' ? 'bot' : ((gp.backend==='cli'||gp.backend==='harness')?'bot':'expert');
    ctx.avatar = makeGeneratedAvatar(gp, curStyle);
    refreshHeroNode(gp, ctx.avatar, ctx.pickerOpen, ctx.pickerCat, ctx.roleFn, !!(ctx.editing&&ctx.editing.id));
    return true;
  }
  if(action==='toggle-avatar-kind'){
    var tp = readFormProfile();
    var nextStyle = (ctx.avatar && (ctx.avatar.style||ctx.avatar.category))==='bot' ? 'expert' : 'bot';
    ctx.avatar = makeGeneratedAvatar(tp, nextStyle);
    refreshHeroNode(tp, ctx.avatar, ctx.pickerOpen, ctx.pickerCat, ctx.roleFn, !!(ctx.editing&&ctx.editing.id));
    return true;
  }
  if(action==='set-out-tok'){
    var outEl=document.getElementById('mas-output'), totEl=document.getElementById('mas-total-tokens');
    if(outEl){ outEl.value=btn.dataset.val; if(totEl && Number(totEl.value)<Number(outEl.value)) totEl.value=outEl.value; updateTokenVisuals(); }
    return true;
  }
  if(action==='set-tot-tok'){
    var tEl=document.getElementById('mas-total-tokens'), oEl=document.getElementById('mas-output');
    if(tEl){ tEl.value=btn.dataset.val; if(oEl && Number(oEl.value)>Number(tEl.value)) oEl.value=tEl.value; updateTokenVisuals(); }
    return true;
  }
  if(action==='add-cap'){
    var capEl=document.getElementById('mas-capabilities'), tag=btn.dataset.tag||'';
    if(capEl && tag){
      var cur=capEl.value.split(/[,，]/).map(function(s){ return s.trim(); }).filter(Boolean);
      if(cur.indexOf(tag)<0){ cur.push(tag); capEl.value=cur.join(', '); syncLive(ctx); }
    }
    return true;
  }
  if(action==='exp-filter-role'){
    ctx.expFilter.role = btn.dataset.role || 'all';
    ctx.rerenderSidebar();
    return true;
  }
  if(action==='clone-expert'){
    var src = ctx.editing || {};
    var cloned = Object.assign({}, src, {id:'', version:0, name: (src.name||trText('专家','Expert')) + trText(' 副本',' Copy')});
    ctx.openForm(cloned);
    if(ctx.toast) ctx.toast(trText('已复制为新专家草稿，修改后点击保存','Duplicated as new draft — edit and save'));
    return true;
  }
  return false;
}

window.MasAvatars = {
  DEFAULT_MAX_OUTPUT_TOKENS: DEFAULT_MAX_OUTPUT_TOKENS,
  DEFAULT_MAX_TOTAL_TOKENS: DEFAULT_MAX_TOTAL_TOKENS,
  CATALOG: CATALOG,
  BY_ID: BY_ID,
  formatTokens: formatTokens,
  match: matchBest,
  resolve: resolveAvatar,
  renderSvg: renderSvg,
  renderSidebarHtml: renderSidebarHtml,
  renderHeroHtml: renderHeroHtml,
  renderTokenSectionHtml: renderTokenSectionHtml,
  renderCapSuggestionsHtml: renderCapSuggestionsHtml,
  updateTokenVisuals: updateTokenVisuals,
  syncLive: syncLive,
  handleAction: handleAction
};
})();
