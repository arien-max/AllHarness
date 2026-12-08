/* AllHarness Multi-Agent Collaboration · Abstract Expert Emblems, Cyber Mecha Avatars, Smart Matching & Refined Editor UI */
(function(){
'use strict';

var DEFAULT_MAX_OUTPUT_TOKENS = 50000;
var DEFAULT_MAX_TOTAL_TOKENS = 524288;
var svgSeq = 0;

var PALETTES = [
  ['#0F1035','#4338CA','#C7D2FE','#1E1B4B','#6366F1','#818CF8'],
  ['#082F49','#0284C7','#BAE6FD','#0F172A','#0EA5E9','#38BDF8'],
  ['#3B1502','#D97706','#FDE68A','#1C1917','#F59E0B','#FBBF24'],
  ['#043D2E','#059669','#A7F3D0','#0F172A','#10B981','#34D399'],
  ['#430417','#E11D48','#FECDD3','#1F2937','#F43F5E','#FB7185'],
  ['#260C58','#7C3AED','#DDD6FE','#1E1B4B','#8B5CF6','#A78BFA'],
  ['#0D3B4C','#0891B2','#A5F3FC','#0F172A','#06B6D4','#22D3EE'],
  ['#3A1104','#EA580C','#FED7AA','#1C1917','#F97316','#FB923C'],
  ['#4A1272','#C026D3','#F5D0FE','#1E1B4B','#D946EF','#E879F9'],
  ['#0B1221','#334155','#BFDBFE','#1E293B','#3B82F6','#60A5FA'],
  ['#0B3B39','#0D9488','#99F6E4','#0F172A','#14B8A6','#2DD4BF'],
  ['#0F1E4A','#2563EB','#DBEAFE','#0F172A','#3B82F6','#93C5FD']
];

var CATALOG = [
  {id:'supernova-core',category:'expert',labelZh:'超新星主理人',labelEn:'Supernova Core',accent:'#A855F7',roles:['lead'],backends:['api','cli','harness'],
    recipe:{kind:'expert',pal:5,bg:2,motif:2,ornament:1,rotation:0,detail:1},
    keywords:['supernova','超新星','默认主理人','上帝视角','超级助手','自进化']},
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
  var motif=rec.motif%10, ornament=rec.ornament%5, rotation=rec.rotation%360, detail=rec.detail%4;
  var rot=(rotation*7+detail*3)%360, out='', i, j, a, count, p1, p2, p3, c, nodes, lines, d, x, yv, amp;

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
    rotation: rec.rotation==null ? (rec.hc||0)%360 : rec.rotation%360,
    detail: rec.detail==null ? (rec.expr||0)%4 : rec.detail%4
  };

  return '<defs>'
    +'<clipPath id="mav-cp-'+uid+'"><rect width="80" height="80" rx="22"/></clipPath>'
    +'<linearGradient id="mav-bg-'+uid+'" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="'+pal[0]+'"/><stop offset="56%" stop-color="'+pal[3]+'"/><stop offset="100%" stop-color="'+pal[1]+'"/></linearGradient>'
    +'<radialGradient id="mav-gl-'+uid+'" cx="50%" cy="34%" r="58%"><stop offset="0%" stop-color="'+pal[2]+'" stop-opacity=".52"/><stop offset="60%" stop-color="'+pal[5]+'" stop-opacity=".14"/><stop offset="100%" stop-color="'+pal[2]+'" stop-opacity="0"/></radialGradient>'
    +'<radialGradient id="mav-core-'+uid+'" cx="36%" cy="28%" r="74%"><stop offset="0%" stop-color="#FFF"/><stop offset="38%" stop-color="'+pal[2]+'"/><stop offset="100%" stop-color="'+pal[4]+'"/></radialGradient>'
    +'<linearGradient id="mav-line-'+uid+'" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#FFF"/><stop offset="50%" stop-color="'+pal[2]+'"/><stop offset="100%" stop-color="'+pal[5]+'"/></linearGradient>'
    +'<linearGradient id="mav-facet-'+uid+'" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="'+pal[5]+'"/><stop offset="52%" stop-color="'+pal[4]+'"/><stop offset="100%" stop-color="'+pal[3]+'"/></linearGradient>'
    +'</defs>'
    +'<g clip-path="url(#mav-cp-'+uid+')">'
    +'<rect width="80" height="80" fill="url(#mav-bg-'+uid+')"/>'
    +'<circle cx="40" cy="34" r="39" fill="url(#mav-gl-'+uid+')"/>'
    +renderBackdropMotif(rec.bg||0, pal[2])
    +'<circle cx="40" cy="40" r="32.5" fill="none" stroke="rgba(255,255,255,.11)" stroke-width=".9" stroke-dasharray="2 4"/>'
    +'<circle cx="40" cy="40" r="30" fill="rgba(2,6,23,.22)" stroke="rgba(255,255,255,.20)" stroke-width="1"/>'
    +renderExpertMotif(ex, pal, uid)
    +'<path d="M0 22C0 10 10 0 22 0h38C45 11 24 21 0 27Z" fill="rgba(255,255,255,.16)"/>'
    +'</g>'
    +'<rect x="1.5" y="1.5" width="77" height="77" rx="20.5" fill="none" stroke="rgba(255,255,255,.16)" stroke-width=".8"/>'
    +'<rect x=".75" y=".75" width="78.5" height="78.5" rx="21.25" fill="none" stroke="rgba(255,255,255,.32)" stroke-width="1.4"/>';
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

  var head = '<rect x="14.5" y="31" width="4" height="14" rx="2" fill="'+pal[5]+'" opacity=".75"/>'
    +'<rect x="61.5" y="31" width="4" height="14" rx="2" fill="'+pal[5]+'" opacity=".75"/>'
    +'<rect x="18" y="20" width="44" height="36" rx="16" fill="url(#mav-sh-'+uid+')" stroke="rgba(255,255,255,.52)" stroke-width="1.6"/>'
    +'<path d="M24 23h32" stroke="#FFF" stroke-width="2.4" stroke-linecap="round" opacity=".56"/>'
    +'<rect x="23" y="27" width="34" height="22" rx="10" fill="#070B17" stroke="'+pal[2]+'" stroke-width="1.5"/>'
    +'<rect x="24.5" y="28.5" width="31" height="19" rx="8.5" fill="none" stroke="rgba(255,255,255,.12)" stroke-width=".8"/>'
    +'<path d="M26 29.5h15c-4.5 3.2-9 6.5-15 8.5Z" fill="rgba(255,255,255,.15)"/>';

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
    +'<linearGradient id="mav-bg-'+uid+'" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="'+pal[0]+'"/><stop offset="58%" stop-color="'+pal[3]+'"/><stop offset="100%" stop-color="'+pal[1]+'"/></linearGradient>'
    +'<radialGradient id="mav-gl-'+uid+'" cx="50%" cy="38%" r="58%"><stop offset="0%" stop-color="'+pal[2]+'" stop-opacity=".50"/><stop offset="100%" stop-color="'+pal[2]+'" stop-opacity="0"/></radialGradient>'
    +'<linearGradient id="mav-sh-'+uid+'" x1="0" y1="0" x2=".3" y2="1"><stop offset="0%" stop-color="#FFFFFF"/><stop offset="52%" stop-color="#CBD5E1"/><stop offset="100%" stop-color="#64748B"/></linearGradient>'
    +'<linearGradient id="mav-cl-'+uid+'" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="'+pal[4]+'"/><stop offset="100%" stop-color="'+pal[3]+'"/></linearGradient>'
    +'</defs>'
    +'<g clip-path="url(#mav-cp-'+uid+')">'
    +'<rect width="80" height="80" fill="url(#mav-bg-'+uid+')"/>'
    +'<circle cx="40" cy="36" r="38" fill="url(#mav-gl-'+uid+')"/>'
    +renderBackdropMotif(rec.bg||0, pal[2])
    +gearHtml + body + head + eyes
    +'<path d="M0 22C0 10 10 0 22 0h38C45 11 24 21 0 27Z" fill="rgba(255,255,255,.16)"/>'
    +'</g>'
    +'<rect x="1.5" y="1.5" width="77" height="77" rx="20.5" fill="none" stroke="rgba(255,255,255,.14)" stroke-width=".8"/>'
    +'<rect x=".75" y=".75" width="78.5" height="78.5" rx="21.25" fill="none" stroke="rgba(255,255,255,.32)" stroke-width="1.4"/>';
}

function recipeFromSeed(seed, kind){
  var b = seedBytes(seed||'allharness');
  return {
    kind: kind==='bot'?'bot':'expert',
    pal: b[0] % PALETTES.length,
    bg: b[1] % 5,
    motif: b[3] % 10,
    ornament: b[5] % 5,
    rotation: (b[4]*37) % 360,
    detail: b[7] % 4,
    gear: b[3] % 5,
    visor: b[4] % 5,
    chassis: b[5] % 3
  };
}

var _svgCache = new Map();
var _spriteSymbols = Object.create(null);

function ensureSpriteDefs(){
  if(typeof document === 'undefined' || !document.body) return null;
  var defs = document.getElementById('mas-av-sprite-defs');
  if(defs && defs.isConnected) return defs;
  _spriteSymbols = Object.create(null);
  var host = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  host.setAttribute('id', 'mas-av-sprite');
  host.setAttribute('aria-hidden', 'true');
  host.setAttribute('width', '0');
  host.setAttribute('height', '0');
  host.setAttribute('style', 'position:fixed;width:0;height:0;overflow:hidden;pointer-events:none;opacity:0;left:-9999px;top:-9999px');
  defs = document.createElementNS('http://www.w3.org/2000/svg', 'defs');
  defs.setAttribute('id', 'mas-av-sprite-defs');
  host.appendChild(defs);
  document.body.appendChild(host);
  return defs;
}

function renderSvg(avatar, expert, size){
  var sz = Number(size)||32;
  var av = (avatar && avatar.id) ? avatar : resolveAvatar(expert||{});
  var seedVal = av.seed || (expert&&expert.name) || 'agent';
  var recipeKey = (av.id||'') + '|' + (av.style||av.category||'') + '|' + (av.id==='generated' ? seedVal : '');
  var symId = 's' + hashStr(recipeKey);
  var rec;
  if(av.id==='generated'){
    var kind = (av.style||av.category)==='bot' ? 'bot' : 'expert';
    rec = recipeFromSeed(seedVal, kind);
  }else{
    var item = BY_ID[av.id] || CATALOG[0];
    rec = item.recipe;
  }
  var defs = ensureSpriteDefs();
  if(defs){
    if(!_spriteSymbols[symId]){
      if(Object.keys(_spriteSymbols).length > 320){
        defs.innerHTML = '';
        _spriteSymbols = Object.create(null);
      }
      var spriteInner = rec.kind==='bot' ? renderBotPortrait(rec, symId) : renderExpertEmblem(rec, symId);
      var tmpSvg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
      tmpSvg.innerHTML = '<g id="mav-g-'+symId+'">'+spriteInner+'</g>';
      if(tmpSvg.firstChild) defs.appendChild(tmpSvg.firstChild);
      _spriteSymbols[symId] = true;
    }
    return '<svg class="mas-av-svg" viewBox="0 0 80 80" width="'+sz+'" height="'+sz+'" aria-hidden="true"><use href="#mav-g-'+symId+'"/></svg>';
  }
  var uid = 'u' + (++svgSeq);
  var inner = rec.kind==='bot' ? renderBotPortrait(rec, uid) : renderExpertEmblem(rec, uid);
  return '<svg class="mas-av-svg" viewBox="0 0 80 80" width="'+sz+'" height="'+sz+'" aria-hidden="true">'+inner+'</svg>';
}

function sortMembersByRole(members){
  var pri = {lead:0, worker:1, reviewer:2};
  return (members||[]).filter(Boolean).slice().sort(function(a, b){
    return ((pri[a.role]!=null?pri[a.role]:1) - (pri[b.role]!=null?pri[b.role]:1));
  });
}

function renderRoomClusterHtml(members, opts){
  opts = opts || {};
  var ordered = sortMembersByRole(members);
  var tiles = ordered.slice(0, 4);
  var cnt = tiles.length;
  var tileSz = cnt <= 1 ? 30 : 16;
  var cls = 'mas-room-cluster' + (opts.running ? ' is-running' : '') + (opts.unread > 0 ? ' has-unread' : '');
  var inner = cnt ? tiles.map(function(e){
    return '<span class="mas-cluster-cell" data-role="'+escHtml(e.role||'worker')+'">'+renderSvg(e.avatar, e, tileSz)+'</span>';
  }).join('') : '<span class="mas-cluster-fallback">#</span>';
  var dot = opts.unread > 0 ? '<span class="mas-cluster-unread-dot" aria-hidden="true"></span>' : (opts.running ? '<span class="mas-cluster-live-dot" aria-hidden="true"></span>' : '');
  return '<span class="'+cls+'" data-count="'+Math.min(4, Math.max(1, cnt))+'" aria-hidden="true">'+inner+dot+'</span>';
}

function renderRoomStripHtml(members, activeMap, roleFn){
  var ordered = sortMembersByRole(members);
  if(!ordered.length) return '';
  var shown = ordered.slice(0, 4);
  var extra = Math.max(0, ordered.length - shown.length);
  var tipAll = ordered.map(function(e){ return (e.name||'') + (roleFn ? ' ('+roleFn(e.role)+')' : ''); }).join(' · ');
  return '<span class="mas-room-av-strip" title="'+escHtml(tipAll)+'">'+shown.map(function(e){
    var live = !!(activeMap && activeMap[e.id]);
    return '<span class="mas-mini-av'+(live?' is-live':'')+'" data-role="'+escHtml(e.role||'worker')+'">'+renderSvg(e.avatar, e, 18)+'</span>';
  }).join('')+(extra > 0 ? '<span class="mas-mini-av is-more">+'+extra+'</span>' : '')+'</span>';
}

function renderHeaderStackHtml(members, activeMap, roleFn){
  var ordered = sortMembersByRole(members);
  if(!ordered.length) return '';
  var shown = ordered.slice(0, 6);
  var extra = Math.max(0, ordered.length - shown.length);
  return '<div class="mas-head-roster" role="group" aria-label="'+escHtml(trText('群成员快捷提及','Room members quick mention'))+'">'+shown.map(function(e){
    var live = !!(activeMap && activeMap[e.id]);
    var rLbl = roleFn ? roleFn(e.role) : (e.role||'');
    var canAt = e.enabled !== false;
    var tip = (e.name||'') + (rLbl ? ' · '+rLbl : '') + (live ? trText(' · 正在执行',' · Active') : '') + (canAt ? trText('（点击 @ 提及）',' (Click to @)') : '');
    return '<button type="button" class="mas-head-av'+(live?' is-live':'')+'" data-role="'+escHtml(e.role||'worker')+'"'+(canAt?' data-mas="mention-quick" data-id="'+escHtml(e.id)+'"':' disabled')+' title="'+escHtml(tip)+'" aria-label="'+escHtml(tip)+'">'+renderSvg(e.avatar, e, 24)+'<span class="mas-head-av-ring" aria-hidden="true"></span></button>';
  }).join('')+(extra > 0 ? '<button type="button" class="mas-head-av is-more" data-mas="edit-room" title="'+escHtml(trText('查看全部 '+ordered.length+' 位群成员','View all '+ordered.length+' members'))+'">+'+extra+'</button>' : '')+'</div>';
}

var EXP_CARD_H = 94, EXP_CARD_GAP = 7, EXP_LIST_PAD = 16;
var _sidebarFitTimer = 0, _sidebarFitRerender = null, _lastSidebarPageSize = 5, _resizeBound = false, _cachedAvailH = 0, _sidebarRo = null;

function sortExpertsNewestFirst(experts){
  return (experts || []).slice().sort(function(a, b){
    var sa = (a && (a.systemDefault || a.supernova)) ? 1 : 0;
    var sb = (b && (b.systemDefault || b.supernova)) ? 1 : 0;
    if(sb !== sa) return sb - sa;
    var ca = Number((a && (a.createdAt || a.updatedAt)) || 0);
    var cb = Number((b && (b.createdAt || b.updatedAt)) || 0);
    if(cb !== ca) return cb - ca;
    var ua = Number((a && a.updatedAt) || 0);
    var ub = Number((b && b.updatedAt) || 0);
    if(ub !== ua) return ub - ua;
    return String((b && b.id) || '').localeCompare(String((a && a.id) || ''));
  });
}

function measureAvailHeight(){
  var listEl = document.querySelector('#mas-exp-sidebar-body .mas-exp-list');
  var bodyEl = document.getElementById('mas-exp-sidebar-body');
  var wsEl = document.getElementById('mas-workspace');
  if(listEl && listEl.clientHeight > 120) return listEl.clientHeight;
  if(bodyEl && bodyEl.clientHeight > 180) return bodyEl.clientHeight - 122;
  if(wsEl && wsEl.clientHeight > 280) return wsEl.clientHeight - 170;
  return Math.max(380, ((typeof window !== 'undefined' && window.innerHeight) || 860) - 280);
}

function computeSidebarPageSize(){
  if(typeof window !== 'undefined' && window.innerWidth <= 700) return 4;
  var avail = _cachedAvailH > 120 ? _cachedAvailH : Math.max(380, ((typeof window !== 'undefined' && window.innerHeight) || 860) - 280);
  var count = Math.floor((avail - EXP_LIST_PAD + EXP_CARD_GAP) / (EXP_CARD_H + EXP_CARD_GAP));
  return Math.max(4, Math.min(10, count || 5));
}

function buildPageItems(page, totalPages){
  if(totalPages <= 5){
    var arr = [];
    for(var i = 1; i <= totalPages; i++) arr.push(i);
    return arr;
  }
  if(page <= 2) return [1, 2, 3, '...', totalPages];
  if(page >= totalPages - 1) return [1, '...', totalPages - 2, totalPages - 1, totalPages];
  return [1, '...', page, '...', totalPages];
}

function scheduleSidebarAutoFit(rerenderFn){
  if(typeof rerenderFn === 'function') _sidebarFitRerender = rerenderFn;
  if(typeof requestAnimationFrame === 'function'){
    requestAnimationFrame(function(){
      var body = document.getElementById('mas-exp-sidebar-body');
      if(!body) return;
      _cachedAvailH = measureAvailHeight();
      if(typeof ResizeObserver === 'function' && !_sidebarRo){
        _sidebarRo = new ResizeObserver(function(){
          if(!document.getElementById('mas-exp-sidebar-body')) return;
          _cachedAvailH = measureAvailHeight();
          var nextSize = computeSidebarPageSize();
          if(nextSize !== _lastSidebarPageSize && typeof _sidebarFitRerender === 'function') _sidebarFitRerender();
        });
        _sidebarRo.observe(body);
      }
      var nextSize = computeSidebarPageSize();
      if(nextSize !== _lastSidebarPageSize && typeof _sidebarFitRerender === 'function'){
        _sidebarFitRerender();
      }
    });
  }
  if(!_resizeBound && typeof window !== 'undefined'){
    _resizeBound = true;
    window.addEventListener('resize', function(){
      if(!document.getElementById('mas-exp-sidebar-body')) return;
      clearTimeout(_sidebarFitTimer);
      _sidebarFitTimer = setTimeout(function(){
        if(!document.getElementById('mas-exp-sidebar-body')) return;
        _cachedAvailH = measureAvailHeight();
        var nextSize = computeSidebarPageSize();
        if(nextSize !== _lastSidebarPageSize && typeof _sidebarFitRerender === 'function'){
          _sidebarFitRerender();
        }
      }, 120);
    });
  }
}

function renderSidebarHtml(experts, editingId, filter, roleFn){
  filter = filter || {q:'', role:'all', page:1};
  var q = String(filter.q||'').trim().toLowerCase();
  var rf = filter.role || 'all';
  var sorted = sortExpertsNewestFirst(experts);
  var searched = sorted.filter(function(e){
    if(!q) return true;
    var hay = [e.name, e.role, e.backend, e.harness, (e.capabilities||[]).join(' ')].join(' ').toLowerCase();
    return hay.indexOf(q)>=0;
  });
  var counts = {all: searched.length, lead: 0, worker: 0, reviewer: 0};
  searched.forEach(function(e){ if(counts[e.role] != null) counts[e.role]++; });
  var list = rf==='all' ? searched : searched.filter(function(e){ return e.role===rf; });
  var pageSize = computeSidebarPageSize();
  _lastSidebarPageSize = pageSize;
  var total = list.length;
  var totalPages = Math.max(1, Math.ceil(total / pageSize));
  var page = Math.max(1, Math.min(totalPages, Number(filter.page) || 1));
  filter.page = page;
  var pageSlice = list.slice((page - 1) * pageSize, page * pageSize);
  var roles = [['all',trText('全部','All')],['lead',trText('主理人','Lead')],['worker',trText('执行','Worker')],['reviewer',trText('审计','Review')]];
  var controls = '<div class="mas-exp-filter">'
    +'<input id="mas-exp-search" class="mas-exp-search" type="search" value="'+escHtml(filter.q||'')+'" placeholder="'+escHtml(trText('搜索专家、标签或引擎…','Search experts, tags, engine…'))+'">'
    +'<div class="mas-exp-role-tabs">'+roles.map(function(r){
      return '<button type="button" class="mas-exp-rtab'+(rf===r[0]?' is-active':'')+'" data-mas="exp-filter-role" data-role="'+r[0]+'">'+escHtml(r[1])+'<em>'+counts[r[0]]+'</em></button>';
    }).join('')+'</div></div>';
  var cards = pageSlice.length ? pageSlice.map(function(e){
    var av = resolveAvatar(e);
    var active = editingId && e.id===editingId;
    var outK = formatTokens(e.maxOutputTokens||DEFAULT_MAX_OUTPUT_TOKENS);
    var totK = formatTokens(e.maxTotalTokens||DEFAULT_MAX_TOTAL_TOKENS);
    var perm = e.permissionMode || 'bypass';
    var permLbl = perm==='bypass' ? 'MAX' : (perm==='read-write' ? 'RW' : (perm==='read-only' ? 'RO' : 'DEF'));
    var mcpOn = !e.mcpConfig || e.mcpConfig.enabled!==false;
    var skOn = !e.skillsConfig || e.skillsConfig.enabled!==false;
    var engineTxt = roleFn(e.role)+' · '+(e.harness||e.backend);
    var capsFull = e.enabled!==false ? ((e.capabilities||[]).join(' · ') || trText('暂无能力标签','No capabilities')) : trText('已停用','Disabled');
    var isSn = !!(e.systemDefault || e.supernova);
    var flagHtml = isSn ? '<em class="mas-exp-card-flag mas-sn-pill">✦ '+escHtml(trText('默认','Default'))+'</em>' : (e.archived ? '<em class="mas-exp-card-flag">'+escHtml(trText('归档','Arch'))+'</em>' : (e.enabled===false ? '<em class="mas-exp-card-flag">'+escHtml(trText('停用','Off'))+'</em>' : ''));
    return '<button type="button" class="mas-room mas-exp-card'+(active?' selected':'')+(e.archived?' is-archived':'')+(isSn?' is-supernova':'')+'" data-mas="edit-expert" data-id="'+escHtml(e.id)+'">'
      +'<span class="mas-exp-card-av">'+renderSvg(av,e,40)+'</span>'
      +'<span class="mas-exp-card-body">'
      +'<span class="mas-exp-card-top"><strong title="'+escHtml(e.name)+'">'+escHtml(e.name)+'</strong>'+flagHtml+'</span>'
      +'<span class="mas-exp-card-meta"><i class="mas-role-dot" data-role="'+escHtml(e.role)+'"></i><span class="mas-exp-role-txt" title="'+escHtml(engineTxt)+'">'+escHtml(engineTxt)+'</span><b class="mas-exp-tok-mini">'+escHtml(outK+'/'+totK)+'</b></span>'
      +'<span class="mas-cap-badge-row"><span class="mas-perm-mini'+(perm==='bypass'?' is-max':'')+'">'+escHtml(permLbl)+'</span>'+(mcpOn?'<span class="mas-perm-mini is-mcp">MCP</span>':'')+(skOn?'<span class="mas-perm-mini is-sk">Skills</span>':'')+'</span>'
      +'<small class="mas-exp-card-caps" title="'+escHtml(capsFull)+'">'+escHtml(capsFull)+'</small>'
      +'</span></button>';
  }).join('') : '<div class="mas-empty">'+escHtml(trText('没有匹配的专家或机器人','No matching experts or bots'))+'</div>';
  var infoText = (q || rf!=='all')
    ? trText('匹配 '+total+'/'+sorted.length,'Match '+total+'/'+sorted.length)
    : trText('共 '+total+' 位','Total '+total);
  var pagerRight = '';
  if(totalPages > 1){
    var pItems = buildPageItems(page, totalPages);
    pagerRight = '<div class="mas-exp-pager-nav" aria-label="'+escHtml(trText('专家分页','Expert pagination'))+'">'
      +'<button type="button" class="mas-exp-pg-btn" data-mas="exp-page" data-page="'+(page-1)+'"'+(page<=1?' disabled':'')+' aria-label="'+escHtml(trText('上一页','Previous page'))+'">‹</button>'
      +pItems.map(function(it){
        if(it==='...') return '<span class="mas-exp-pg-dots">…</span>';
        return '<button type="button" class="mas-exp-pg-btn'+(it===page?' is-active':'')+'" data-mas="exp-page" data-page="'+it+'">'+it+'</button>';
      }).join('')
      +'<button type="button" class="mas-exp-pg-btn" data-mas="exp-page" data-page="'+(page+1)+'"'+(page>=totalPages?' disabled':'')+' aria-label="'+escHtml(trText('下一页','Next page'))+'">›</button>'
      +'</div>';
  } else {
    pagerRight = '<span class="mas-exp-sort-hint" title="'+escHtml(trText('按创建时间倒序排列，最新创建的专家在最上方','Sorted newest created first'))+'">'+escHtml(trText('最新创建在前','Newest first'))+'</span>';
  }
  var pager = '<div class="mas-exp-pager" data-page="'+page+'" data-total-pages="'+totalPages+'" data-page-size="'+pageSize+'"><span class="mas-exp-pager-info">'+escHtml(infoText)+'</span>'+pagerRight+'</div>';
  return controls + '<div class="mas-exp-list">'+cards+'</div>' + pager;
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
  var gridItems = pickerOpen ? CATALOG.filter(function(item){ return cat==='all'||item.category===cat; }).map(function(item){
    var sel = av && av.id===item.id;
    return '<button type="button" class="mas-av-tile'+(sel?' is-selected':'')+'" data-mas="pick-avatar" data-avatar-id="'+item.id+'" title="'+escHtml(isZh()?item.labelZh:item.labelEn)+'">'
      +renderSvg({id:item.id},e,48)
      +'<span>'+escHtml(isZh()?item.labelZh:item.labelEn)+'</span></button>';
  }).join('') : '';
  return '<section class="mas-hero-card" id="mas-hero-card" style="--av-accent:'+escHtml((av&&av.accent)||'#6366F1')+'">'
    +'<div class="mas-hero-main">'
    +'<div class="mas-hero-av" id="mas-hero-av">'+renderSvg(av,e,68)+'</div>'
    +'<div class="mas-hero-info">'
    +'<div class="mas-hero-title-row"><h4 id="mas-hero-name">'+escHtml(nameVal)+'</h4>'
    +'<span class="mas-hero-badge" id="mas-hero-role" data-role="'+escHtml(roleVal)+'">'+escHtml(roleFn(roleVal))+'</span>'
    +'<span class="mas-hero-badge is-sub" id="mas-hero-backend">'+escHtml(backendVal.toUpperCase())+'</span>'
    +'<span class="mas-hero-badge is-tok" id="mas-hero-tok">'+escHtml(trText('单次 ','Out ')+formatTokens(outTok)+' · '+trText('总限 ','Total ')+formatTokens(totTok))+'</span></div>'
    +'<div class="mas-hero-sub" id="mas-hero-avatar-note"><span class="mas-av-mode-pill'+(isAuto?' is-auto':'')+'">'+(isAuto?((window.uiIcon?window.uiIcon('sparkles'):'')+escHtml(trText('智能匹配','Auto-matched'))):escHtml(trText('专属精绘','Custom')))+'</span>'
    +'<strong>'+escHtml(labelText)+'</strong>'+(reasonText?'<span>'+escHtml(reasonText)+'</span>':'')+'</div>'
    +'<div class="mas-hero-actions">'
    +'<button type="button" class="btn sm primary" data-mas="gen-avatar-crest">'+(window.uiIcon?window.uiIcon('sparkles'):'')+escHtml(trText('随机精绘头像','Generate emblem'))+'</button>'
    +'<button type="button" class="btn sm" data-mas="toggle-avatar-kind">'+escHtml(curStyle==='bot'?trText('切换为抽象徽章','Switch to abstract'):trText('切换为赛博机甲','Switch to mecha'))+'</button>'
    +'<button type="button" class="btn sm" data-mas="toggle-avatar-picker">'+escHtml(pickerOpen?trText('收起形象库','Hide gallery'):trText('16款精选形象','Gallery (16)'))+'</button>'
    +'<button type="button" class="btn sm" data-mas="auto-avatar">'+escHtml(trText('智能匹配','Auto-match'))+'</button>'
    +(e.id?'<button type="button" class="btn sm" data-mas="clone-expert">'+escHtml(trText('复制为新专家','Duplicate'))+'</button>':'')
    +'</div></div></div>'
    +'<div class="mas-av-picker" id="mas-av-picker"'+(pickerOpen?'':' hidden')+'>'
    +(pickerOpen ? ('<div class="mas-av-picker-bar">'+cats.map(function(c){
      return '<button type="button" class="mas-exp-rtab'+(cat===c[0]?' is-active':'')+'" data-mas="avatar-cat" data-cat="'+c[0]+'">'+escHtml(c[1])+'</button>';
    }).join('')+'</div><div class="mas-av-grid">'+gridItems+'</div>') : '')
    +'</div></section>';
}

function unlockApiPermissionControls(){
  var form = document.getElementById('mas-expert-form');
  if(!form) return;
  var sel = document.getElementById('mas-permission');
  if(sel) sel.disabled = false;
  form.querySelectorAll('[data-perm-choice]').forEach(function(btn){
    btn.disabled = false;
    if(btn.dataset.permChoice === 'bypass'){
      btn.dataset.desc = trText('最高全权执行：MCP 全工具读写 + 网关全部 Skills + Shell/Python + 免审批','Full power: MCP R/W + all Gateway Skills + Shell/Python + auto-approve');
    } else if(btn.dataset.permChoice === 'read-write'){
      btn.dataset.desc = trText('工作区读写：可编辑项目代码、运行测试、调用 MCP 与全部 Skills','Workspace R/W: edit project files, run tests, use MCP & all Skills');
    }
  });
}

function renderExpertCapabilitiesHtml(e){
  var mcp = (e && e.mcpConfig) || {};
  var sk = (e && e.skillsConfig) || {};
  var tp = (e && e.toolPolicy) || {};
  var perm = (e && e.permissionMode) || 'bypass';
  var mcpOn = mcp.enabled !== false;
  var gwMcpOn = mcp.useGatewayMcp !== false;
  var extWriteOn = mcp.externalWriteAllowed !== false;
  var skOn = sk.enabled !== false;
  var skScope = sk.scope || 'all';
  var skScriptsOn = sk.allowScripts !== false;
  var autoOn = tp.autoApprove != null ? !!tp.autoApprove : (perm === 'bypass');
  var writeOn = tp.allowProjectWrite !== false;
  var shellOn = tp.allowShell !== false;
  var pyOn = tp.allowPython !== false;
  var webOn = tp.allowWeb !== false;
  var kbOn = tp.allowKbWrite !== false;
  var prof = mcp.toolsetProfile || 'all';
  var rounds = Number(tp.maxToolRounds || 16);
  var srvIds = Array.isArray(mcp.serverIds) ? mcp.serverIds : ['*'];
  var allExt = srvIds.indexOf('*') >= 0;
  var extServers = (window.MasCapabilities && MasCapabilities.state && MasCapabilities.state.servers || []).filter(function(s){ return !s.builtin; });
  var extHtml = extServers.length
    ? extServers.map(function(s){
        var chk = allExt || srvIds.indexOf(s.id) >= 0;
        return '<label class="mas-cap-srv-chip"><input type="checkbox" name="mas-exp-mcp-srv" value="'+escHtml(s.id)+'"'+(chk?' checked':'')+(allExt?' disabled':'')+'>'+escHtml(s.name||s.id)+' ('+escHtml(s.transport||'http')+')</label>';
      }).join('')
    : '<small class="mas-field-note">'+escHtml(trText('已默认直连网关内置 119 个 MCP 工具；可点击右上角「添加外部 MCP」接入更多服务','Gateway built-in 119 MCP tools attached; click Add External MCP for more'))+'</small>';
  return '<div class="mas-wide mas-cap-card" id="mas-exp-cap-card">'
    +'<div class="mas-cap-head"><strong>'+(window.uiIcon?window.uiIcon('plug'):'')+' '+escHtml(trText('MCP · 网关全部 Skills · 成员最大权限配置','MCP · All Gateway Skills · Member Permissions'))+'</strong>'
    +'<div class="mas-cap-head-acts">'
    +'<button type="button" class="btn sm primary" data-mas="exp-max-perms">'+(window.uiIcon?window.uiIcon('bolt'):'')+escHtml(trText('一键拉满此成员权限','Max this member'))+'</button>'
    +'<button type="button" class="btn sm" data-mas-cap="open-hub" data-tab="mcp">'+escHtml(trText('添加/管理外部 MCP','Manage MCP'))+'</button>'
    +'<button type="button" class="btn sm" data-mas-cap="open-hub" data-tab="skills">'+escHtml(trText('浏览网关全部 Skills','Browse all Skills'))+'</button>'
    +'</div></div>'
    +'<div class="mas-cap-toggles">'
    +'<label class="mas-cap-toggle"><input type="checkbox" id="mas-exp-mcp-en"'+(mcpOn?' checked':'')+'><span>'+escHtml(trText('启用 MCP 工具能力','Enable MCP tools'))+'</span></label>'
    +'<label class="mas-cap-toggle"><input type="checkbox" id="mas-exp-mcp-gw"'+(gwMcpOn?' checked':'')+'><span>'+escHtml(trText('挂载网关内置 MCP (119)','Gateway MCP (119)'))+'</span></label>'
    +'<label class="mas-cap-toggle"><input type="checkbox" id="mas-exp-sk-en"'+(skOn?' checked':'')+'><span>'+escHtml(trText('调用网关全部 Skills','All Gateway Skills'))+'</span></label>'
    +'<label class="mas-cap-toggle"><input type="checkbox" id="mas-exp-sk-scripts"'+(skScriptsOn?' checked':'')+'><span>'+escHtml(trText('允许运行 Skill 脚本','Run Skill scripts'))+'</span></label>'
    +'<label class="mas-cap-toggle"><input type="checkbox" id="mas-exp-tp-auto"'+(autoOn?' checked':'')+'><span>'+escHtml(trText('免弹窗自动放行审批','Auto-approve'))+'</span></label>'
    +'<label class="mas-cap-toggle"><input type="checkbox" id="mas-exp-tp-write"'+(writeOn?' checked':'')+'><span>'+escHtml(trText('绑定项目工作区全读写','Workspace full R/W'))+'</span></label>'
    +'<label class="mas-cap-toggle"><input type="checkbox" id="mas-exp-tp-shell"'+(shellOn?' checked':'')+'><span>'+escHtml(trText('允许执行 Shell 命令','Allow Shell'))+'</span></label>'
    +'<label class="mas-cap-toggle"><input type="checkbox" id="mas-exp-tp-py"'+(pyOn?' checked':'')+'><span>'+escHtml(trText('允许运行 Python 脚本','Allow Python'))+'</span></label>'
    +'<label class="mas-cap-toggle"><input type="checkbox" id="mas-exp-tp-web"'+(webOn?' checked':'')+'><span>'+escHtml(trText('允许联网检索/抓页','Allow Web'))+'</span></label>'
    +'<label class="mas-cap-toggle"><input type="checkbox" id="mas-exp-tp-kb"'+(kbOn?' checked':'')+'><span>'+escHtml(trText('允许写入知识库','Allow KB write'))+'</span></label>'
    +'<label class="mas-cap-toggle"><input type="checkbox" id="mas-exp-mcp-extw"'+(extWriteOn?' checked':'')+'><span>'+escHtml(trText('允许外部 MCP 写入','External MCP write'))+'</span></label>'
    +'</div>'
    +'<div class="mas-cap-grid">'
    +'<label class="mas-field"><span>'+escHtml(trText('网关 MCP 工具集档位','Gateway MCP toolset profile'))+'</span><select id="mas-exp-mcp-prof">'
    +'<option value="all"'+(prof==='all'?' selected':'')+'>'+escHtml(trText('全量工具 (all · 全部 119 工具)','All tools (all · 119)'))+'</option>'
    +'<option value="dev"'+(prof==='dev'?' selected':'')+'>'+escHtml(trText('开发全能 (dev)','Developer (dev)'))+'</option>'
    +'<option value="readonly"'+(prof==='readonly'?' selected':'')+'>'+escHtml(trText('仅只读核查 (readonly)','Read-only (readonly)'))+'</option>'
    +'</select></label>'
    +'<label class="mas-field"><span>'+escHtml(trText('网关 Skills 范围','Gateway Skills scope'))+'</span><select id="mas-exp-sk-scope">'
    +'<option value="all"'+(skScope==='all'?' selected':'')+'>'+escHtml(trText('网关注册的全部 Skills（推荐）','All registered Gateway Skills'))+'</option>'
    +'<option value="shared"'+(skScope==='shared'?' selected':'')+'>'+escHtml(trText('仅已共享 Skills','Shared only'))+'</option>'
    +'<option value="selected"'+(skScope==='selected'?' selected':'')+'>'+escHtml(trText('仅下方置顶 Skills','Pinned only'))+'</option>'
    +'</select></label>'
    +'<label class="mas-field"><span>'+escHtml(trText('单次发言最大工具调用轮次','Max tool rounds per turn'))+'</span><input id="mas-exp-tp-rounds" type="number" min="1" max="32" value="'+escHtml(rounds)+'"></label>'
    +'<label class="mas-field"><span>'+escHtml(trText('置顶必用 Skills（逗号分隔名称/ID，可选）','Pinned Skills (comma-separated, optional)'))+'</span><input id="mas-exp-sk-pinned" type="text" value="'+escHtml((sk.pinnedSkills||[]).join(', '))+'" placeholder="'+escHtml(trText('留空则按任务自动检索全部 Skills','Empty = auto-match all Skills'))+'"></label>'
    +'</div>'
    +'<div class="mas-cap-srv-pills">'
    +'<label class="mas-cap-srv-chip is-builtin"><input type="checkbox" id="mas-exp-mcp-all-ext"'+(allExt?' checked':'')+'><span>'+escHtml(trText('自动挂载全部已启用外部 MCP (*)','Auto-attach all enabled external MCPs (*)'))+'</span></label>'
    +extHtml
    +'</div></div>';
}

function readExpertCapabilities(){
  var chk = function(id, def){ var n = document.getElementById(id); return n ? !!n.checked : def; };
  var val = function(id, def){ var n = document.getElementById(id); return n ? n.value : def; };
  var allExt = chk('mas-exp-mcp-all-ext', true);
  var srvIds = allExt ? ['*'] : Array.from(document.querySelectorAll('input[name="mas-exp-mcp-srv"]:checked')).map(function(n){ return n.value; });
  var pinned = String(val('mas-exp-sk-pinned', '')||'').split(/[,，\n]+/).map(function(s){ return s.trim(); }).filter(Boolean);
  return {
    mcpConfig: {
      enabled: chk('mas-exp-mcp-en', true),
      useGatewayMcp: chk('mas-exp-mcp-gw', true),
      serverIds: srvIds,
      toolsetProfile: val('mas-exp-mcp-prof', 'all'),
      externalWriteAllowed: chk('mas-exp-mcp-extw', true)
    },
    skillsConfig: {
      enabled: chk('mas-exp-sk-en', true),
      scope: val('mas-exp-sk-scope', 'all'),
      pinnedSkills: pinned,
      allowScripts: chk('mas-exp-sk-scripts', true)
    },
    toolPolicy: {
      autoApprove: chk('mas-exp-tp-auto', true),
      allowProjectWrite: chk('mas-exp-tp-write', true),
      allowShell: chk('mas-exp-tp-shell', true),
      allowPython: chk('mas-exp-tp-py', true),
      allowWeb: chk('mas-exp-tp-web', true),
      allowKbWrite: chk('mas-exp-tp-kb', true),
      maxToolRounds: Math.max(1, Math.min(32, Number(val('mas-exp-tp-rounds', 16)) || 16))
    }
  };
}

function renderTokenSectionHtml(e){
  setTimeout(unlockApiPermissionControls, 0);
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
    +'<input id="mas-output" type="number" value="'+outTok+'" min="256" max="50000" step="1" required>'
    +'<div class="mas-tok-chips">'+outPresets.map(function(p){
      return '<button type="button" class="mas-tok-chip'+(outTok===p[0]?' is-active':'')+'" data-mas="set-out-tok" data-val="'+p[0]+'">'+escHtml(p[1])+'</button>';
    }).join('')+'</div></label>'
    +'<label class="mas-field"><span>'+escHtml(trText('专家总 token 限制（默认 512K）','Total expert token limit (default 512K)'))+'</span>'
    +'<input id="mas-total-tokens" type="number" value="'+totTok+'" min="16384" max="2097152" step="1" required>'
    +'<div class="mas-tok-chips">'+totPresets.map(function(p){
      return '<button type="button" class="mas-tok-chip'+(totTok===p[0]?' is-active':'')+'" data-mas="set-tot-tok" data-val="'+p[0]+'">'+escHtml(p[1])+'</button>';
    }).join('')+'</div></label></div>'
    +'<div class="mas-token-bar"><span id="mas-token-bar-fill" style="width:'+pct.toFixed(1)+'%"></span></div>'
    +'<small class="mas-field-note">'+escHtml(trText('单次输出上限最高 50K（50,000），专家累计上下文与输出总限制默认 512K（524,288）；超限时自动拦截保护，不静默截断。','Single-call output caps at 50K (50,000); total expert context + output defaults to 512K (524,288) with strict non-truncating guardrails.'))+'</small>'
    +'</div>'
    +renderExpertCapabilitiesHtml(e);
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

var _syncLiveTimer = 0;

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
  var avSig = ctx.avatar ? [ctx.avatar.id, ctx.avatar.seed, ctx.avatar.accent, ctx.avatar.style||ctx.avatar.category].join('|') : '';
  if(avEl && avEl.dataset.avSig !== avSig){ avEl.dataset.avSig = avSig; avEl.innerHTML=renderSvg(ctx.avatar,p,68); }
  var card=document.getElementById('mas-hero-card');
  if(card && ctx.avatar && ctx.avatar.accent) card.style.setProperty('--av-accent', ctx.avatar.accent);
  var noteEl=document.getElementById('mas-hero-avatar-note');
  if(noteEl && ctx.avatar && noteEl.dataset.noteSig !== (avSig+'|'+ctx.avatar.mode+'|'+(ctx.avatar.reason||''))){
    noteEl.dataset.noteSig = avSig+'|'+ctx.avatar.mode+'|'+(ctx.avatar.reason||'');
    var isAuto = ctx.avatar.mode!=='manual';
    var lbl = isZh()?ctx.avatar.label:(ctx.avatar.labelEn||ctx.avatar.label);
    noteEl.innerHTML='<span class="mas-av-mode-pill'+(isAuto?' is-auto':'')+'">'+(isAuto?((window.uiIcon?window.uiIcon('sparkles'):'')+escHtml(trText('智能匹配','Auto-matched'))):escHtml(trText('专属精绘','Custom')))+'</span><strong>'+escHtml(lbl)+'</strong>'+(ctx.avatar.reason?'<span>'+escHtml(ctx.avatar.reason)+'</span>':'');
  }
  var pc=document.getElementById('mas-prompt-count');
  if(pc) pc.textContent = String(p.prompt.length) + ' / 8000';
  var cs=document.getElementById('mas-cap-suggest-wrap');
  if(cs && cs.dataset.role!==p.role){ cs.dataset.role=p.role; cs.innerHTML=renderCapSuggestionsHtml(p.role); }
  unlockApiPermissionControls();
  updateTokenVisuals();
}

function syncLiveDebounced(ctx, waitMs){
  clearTimeout(_syncLiveTimer);
  _syncLiveTimer = setTimeout(function(){ syncLive(ctx); }, waitMs || 110);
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
  if(action==='open-personal-avatar'){
    openPersonalAvatarModal();
    return true;
  }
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
    ctx.expFilter.page = 1;
    ctx.rerenderSidebar();
    return true;
  }
  if(action==='exp-page'){
    if(btn.disabled) return true;
    ctx.expFilter.page = Math.max(1, Number(btn.dataset.page) || 1);
    ctx.rerenderSidebar();
    var listNode = document.querySelector('#mas-exp-sidebar-body .mas-exp-list');
    if(listNode) listNode.scrollTop = 0;
    return true;
  }
  if(action==='exp-max-perms'){
    unlockApiPermissionControls();
    var pBtn = document.querySelector('#mas-expert-form [data-perm-choice="bypass"]');
    if(pBtn) pBtn.click();
    var pSel = document.getElementById('mas-permission');
    if(pSel) pSel.value = 'bypass';
    ['mas-exp-mcp-en','mas-exp-mcp-gw','mas-exp-sk-en','mas-exp-sk-scripts','mas-exp-tp-auto','mas-exp-tp-write','mas-exp-tp-shell','mas-exp-tp-py','mas-exp-tp-web','mas-exp-tp-kb','mas-exp-mcp-extw','mas-exp-mcp-all-ext'].forEach(function(id){
      var n = document.getElementById(id); if(n) n.checked = true;
    });
    var pr = document.getElementById('mas-exp-mcp-prof'); if(pr) pr.value = 'all';
    var sc = document.getElementById('mas-exp-sk-scope'); if(sc) sc.value = 'all';
    var rd = document.getElementById('mas-exp-tp-rounds'); if(rd) rd.value = '24';
    document.querySelectorAll('input[name="mas-exp-mcp-srv"]').forEach(function(cb){ cb.checked = true; cb.disabled = true; });
    if(ctx.toast) ctx.toast(trText('已应用最高权限预设，点击「保存专家」生效','Max member permissions applied — click Save expert'));
    return true;
  }
  if(action==='save-expert'){
    var form = document.getElementById('mas-expert-form');
    if(!form || !form.reportValidity()) return true;
    var attrRaw = (document.getElementById('mas-attributes')||{}).value || '{}';
    var attrsObj = {};
    try{
      attrsObj = JSON.parse(attrRaw);
      if(!attrsObj || typeof attrsObj!=='object' || Array.isArray(attrsObj)) throw new Error(trText('属性 JSON 必须是对象','Attributes JSON must be an object'));
    }catch(err){
      var ae = document.getElementById('mas-attr-error');
      if(ae){ ae.hidden = false; ae.textContent = err.message || String(err); }
      return true;
    }
    var choice = document.getElementById('mas-model-choice');
    var customModel = document.getElementById('mas-model-custom');
    var selModel = choice ? (choice.value==='__custom' ? String((customModel&&customModel.value)||'').trim() : choice.value) : '';
    var ed = ctx.editing || {};
    var caps = readExpertCapabilities();
    var payload = Object.assign({
      id: ed.id || '',
      version: ed.version || 0,
      name: (document.getElementById('mas-name')||{}).value || '',
      role: (document.getElementById('mas-role')||{}).value || 'worker',
      backend: (document.getElementById('mas-backend')||{}).value || 'api',
      providerId: (document.getElementById('mas-provider')||{}).value || '',
      harness: (document.getElementById('mas-harness')||{}).value || '',
      model: selModel,
      permissionMode: (document.getElementById('mas-permission')||{}).value || 'bypass',
      capabilities: String((document.getElementById('mas-capabilities')||{}).value || '').split(/[,，]/).map(function(s){ return s.trim(); }).filter(Boolean),
      prompt: (document.getElementById('mas-prompt')||{}).value || '',
      attributes: attrsObj,
      avatar: ctx.avatar || undefined,
      maxOutputTokens: Number((document.getElementById('mas-output')||{}).value) || DEFAULT_MAX_OUTPUT_TOKENS,
      maxTotalTokens: Number((document.getElementById('mas-total-tokens')||{}).value) || DEFAULT_MAX_TOTAL_TOKENS,
      enabled: !!(document.getElementById('mas-enabled') && document.getElementById('mas-enabled').checked)
    }, caps);
    var hd = typeof window.headers==='function' ? window.headers() : {'Content-Type':'application/json'};
    btn.disabled = true;
    var reqP = typeof window.fetchJson==='function'
      ? window.fetchJson('/_board/api/collaboration/expert', {method:'POST', headers:hd, body:JSON.stringify(payload)}, 25000)
      : fetch('/_board/api/collaboration/expert', {method:'POST', headers:hd, body:JSON.stringify(payload)}).then(function(r){ return r.json().catch(function(){return {};}).then(function(b){ return {ok:r.ok,status:r.status,body:b}; }); });
    reqP.then(function(res){
      if(!res || !res.ok || !res.body || res.body.ok===false) throw new Error((res&&res.body&&res.body.error)||trText('保存专家失败','Failed to save expert'));
      var saved = res.body.expert;
      var wasNew = !ed.id;
      ctx.editing = saved;
      if(wasNew && ctx.expFilter){
        ctx.expFilter.page = 1;
        if(ctx.expFilter.role && ctx.expFilter.role !== 'all' && saved && saved.role && ctx.expFilter.role !== saved.role){
          ctx.expFilter.role = 'all';
        }
      }
      if(typeof ctx.openForm==='function') ctx.openForm(saved);
      if(ctx.toast) ctx.toast(trText('专家配置（含 MCP/Skills/权限）已保存','Expert saved with MCP/Skills/Permissions'));
      var refBtn = document.querySelector('#mas-root [data-mas="refresh"]');
      if(refBtn) refBtn.click();
    }).catch(function(err){
      var errEl = document.getElementById('mas-error');
      if(errEl){ errEl.hidden = false; errEl.textContent = err.message || String(err); }
    }).finally(function(){ if(btn.isConnected) btn.disabled = false; });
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

document.addEventListener('change', function(e){
  if(e.target && e.target.id==='mas-exp-mcp-all-ext'){
    var allOn = !!e.target.checked;
    document.querySelectorAll('input[name="mas-exp-mcp-srv"]').forEach(function(cb){ cb.disabled = allOn; if(allOn) cb.checked = true; });
  }
  if(e.target && e.target.id==='mas-backend'){
    setTimeout(unlockApiPermissionControls, 0);
  }
});

/* ── 网关个人（你 / Operator）高定头像系统 ── */
var PERSONAL_STORAGE_KEY = 'allharness.mas.personalAvatar.v1';
var PERSONAL_VERSION = 1;
var PERSONAL_FRAMES = [
  {id:'aurora', labelZh:'极光星环', labelEn:'Aurora Halo'},
  {id:'gold', labelZh:'鎏金殿堂', labelEn:'Sovereign Gold'},
  {id:'cyber', labelZh:'赛博光棱', labelEn:'Cyber Prism'},
  {id:'glass', labelZh:'极简琉璃', labelEn:'Minimal Glass'}
];
var PERSONAL_CATALOG = [
  {id:'commander-aurora', labelZh:'星穹主理', labelEn:'Aurora Commander', accent:'#38BDF8', descZh:'午夜星渊 · 八芒棱晶罗盘', descEn:'Midnight obsidian & 8-point prism'},
  {id:'sovereign-gold', labelZh:'金曦执政', labelEn:'Sovereign Gold', accent:'#F59E0B', descZh:'黑曜鎏金 · 皇家冠徽刻度', descEn:'Obsidian & champagne gold crest'},
  {id:'obsidian-prism', labelZh:'黑曜棱镜', labelEn:'Obsidian Prism', accent:'#818CF8', descZh:'钛黑折射 · 冰川棱镜瞄准', descEn:'Brushed titanium & glacier prism'},
  {id:'emerald-compass', labelZh:'翠玉罗盘', labelEn:'Emerald Compass', accent:'#10B981', descZh:'孔雀翡翠 · 精密星盘指针', descEn:'Peacock emerald & astrolabe'},
  {id:'crimson-strategist', labelZh:'绯焰策士', labelEn:'Crimson Strategist', accent:'#F43F5E', descZh:'红宝石绒 · 玫瑰金盾星徽', descEn:'Ruby velvet & rose-gold shield'},
  {id:'amethyst-architect', labelZh:'紫晶造物', labelEn:'Amethyst Architect', accent:'#A855F7', descZh:'皇家紫晶 · 透视超立方体', descEn:'Royal amethyst & hypercube'},
  {id:'cyber-operator', labelZh:'赛博领航', labelEn:'Cyber Operator', accent:'#06B6D4', descZh:'极简机能 · 全息光学头盔', descEn:'Holographic HUD tactical helm'},
  {id:'minimal-monogram', labelZh:'高定徽印', labelEn:'Bespoke Monogram', accent:'#6366F1', descZh:'双环火漆 · 专属定制徽印', descEn:'Wax seal & custom monogram'}
];
var PERSONAL_BY_ID = {};
PERSONAL_CATALOG.forEach(function(item){ PERSONAL_BY_ID[item.id] = item; });

function defaultPersonalProfile(){
  return {presetId:'commander-aurora', mode:'preset', seed:'commander', displayName:'', monogram:'', frame:'aurora', imageDataUrl:''};
}

function getPersonalProfile(){
  var def = defaultPersonalProfile();
  try{
    var raw = typeof localStorage !== 'undefined' ? localStorage.getItem(PERSONAL_STORAGE_KEY) : '';
    if(!raw) return def;
    var parsed = JSON.parse(raw);
    if(!parsed || typeof parsed !== 'object') return def;
    var out = Object.assign({}, def, parsed);
    if(!PERSONAL_BY_ID[out.presetId]) out.presetId = def.presetId;
    if(['preset','generated','image'].indexOf(out.mode) < 0) out.mode = 'preset';
    if(['aurora','gold','cyber','glass'].indexOf(out.frame) < 0) out.frame = 'aurora';
    out.displayName = String(out.displayName || '').slice(0, 24);
    out.monogram = String(out.monogram || '').slice(0, 3);
    out.imageDataUrl = typeof out.imageDataUrl === 'string' && out.imageDataUrl.indexOf('data:image/') === 0 ? out.imageDataUrl : '';
    return out;
  }catch(e){ return def; }
}

function savePersonalProfile(patch){
  var next = Object.assign(getPersonalProfile(), patch || {});
  PERSONAL_VERSION++;
  try{ if(typeof localStorage !== 'undefined') localStorage.setItem(PERSONAL_STORAGE_KEY, JSON.stringify(next)); }catch(e){}
  if(typeof window !== 'undefined' && typeof window.__masInvalidateUserMsgCache === 'function'){
    try{ window.__masInvalidateUserMsgCache(PERSONAL_VERSION); }catch(e){}
  }
  refreshPersonalAvatarsInDom();
  return next;
}

function renderPersonalEmblemInner(presetId, monogramTxt, uid){
  var p = presetId || 'commander-aurora';
  if(p === 'sovereign-gold'){
    return '<defs><clipPath id="mav-cp-'+uid+'"><rect width="80" height="80" rx="22"/></clipPath>'
      +'<linearGradient id="mav-bg-'+uid+'" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#18120B"/><stop offset="55%" stop-color="#2B1D0A"/><stop offset="100%" stop-color="#0C0A09"/></linearGradient>'
      +'<radialGradient id="mav-gl-'+uid+'" cx="50%" cy="35%" r="58%"><stop offset="0%" stop-color="#FBBF24" stop-opacity=".44"/><stop offset="100%" stop-color="#F59E0B" stop-opacity="0"/></radialGradient>'
      +'<linearGradient id="mav-au-'+uid+'" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#FEF3C7"/><stop offset="48%" stop-color="#FBBF24"/><stop offset="100%" stop-color="#B45309"/></linearGradient></defs>'
      +'<g clip-path="url(#mav-cp-'+uid+')">'
      +'<rect width="80" height="80" fill="url(#mav-bg-'+uid+')"/>'
      +'<circle cx="40" cy="36" r="38" fill="url(#mav-gl-'+uid+')"/>'
      +'<circle cx="40" cy="40" r="30" fill="none" stroke="url(#mav-au-'+uid+')" stroke-width="1" stroke-dasharray="2 3.5" opacity=".55"/>'
      +'<circle cx="40" cy="40" r="24" fill="rgba(251,191,36,.06)" stroke="rgba(254,243,199,.22)" stroke-width="1"/>'
      +'<path d="M21 51L26 28L34 38L40 22L46 38L54 28L59 51Z" fill="url(#mav-au-'+uid+')" stroke="#FEF3C7" stroke-width="1.1" stroke-linejoin="round"/>'
      +'<rect x="22" y="53" width="36" height="4.5" rx="2.2" fill="url(#mav-au-'+uid+')" opacity=".9"/>'
      +'<circle cx="40" cy="19" r="2.3" fill="#FEF3C7"/><circle cx="25" cy="24" r="1.6" fill="#FDE68A"/><circle cx="55" cy="24" r="1.6" fill="#FDE68A"/>'
      +'<path d="M0 22C0 10 10 0 22 0h38C45 11 24 21 0 27Z" fill="rgba(255,255,255,.13)"/></g>'
      +'<rect x=".75" y=".75" width="78.5" height="78.5" rx="21.25" fill="none" stroke="rgba(251,191,36,.42)" stroke-width="1.4"/>';
  }
  if(p === 'obsidian-prism'){
    return '<defs><clipPath id="mav-cp-'+uid+'"><rect width="80" height="80" rx="22"/></clipPath>'
      +'<linearGradient id="mav-bg-'+uid+'" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#090D16"/><stop offset="55%" stop-color="#1E293B"/><stop offset="100%" stop-color="#0F172A"/></linearGradient>'
      +'<radialGradient id="mav-gl-'+uid+'" cx="46%" cy="32%" r="58%"><stop offset="0%" stop-color="#A5B4FC" stop-opacity=".46"/><stop offset="100%" stop-color="#6366F1" stop-opacity="0"/></radialGradient>'
      +'<linearGradient id="mav-pr-'+uid+'" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#F8FAFC"/><stop offset="45%" stop-color="#93C5FD"/><stop offset="100%" stop-color="#6366F1"/></linearGradient></defs>'
      +'<g clip-path="url(#mav-cp-'+uid+')">'
      +'<rect width="80" height="80" fill="url(#mav-bg-'+uid+')"/>'
      +'<circle cx="40" cy="34" r="38" fill="url(#mav-gl-'+uid+')"/>'
      +'<path d="M14 22h8M14 22v8M66 22h-8M66 22v8M14 58h8M14 58v-8M66 58h-8M66 58v-8" stroke="rgba(148,163,184,.35)" stroke-width="1.2" stroke-linecap="round"/>'
      +'<polygon points="40,14 61,40 40,66 19,40" fill="url(#mav-pr-'+uid+')" fill-opacity=".22" stroke="url(#mav-pr-'+uid+')" stroke-width="1.7" stroke-linejoin="round"/>'
      +'<polygon points="40,14 61,40 40,40" fill="#FFF" fill-opacity=".28"/>'
      +'<polygon points="40,14 19,40 40,40" fill="#818CF8" fill-opacity=".30"/>'
      +'<polygon points="40,40 61,40 40,66" fill="#38BDF8" fill-opacity=".22"/>'
      +'<circle cx="40" cy="40" r="4.5" fill="#FFF"/><path d="M0 22C0 10 10 0 22 0h38C45 11 24 21 0 27Z" fill="rgba(255,255,255,.15)"/></g>'
      +'<rect x=".75" y=".75" width="78.5" height="78.5" rx="21.25" fill="none" stroke="rgba(165,180,252,.36)" stroke-width="1.4"/>';
  }
  if(p === 'emerald-compass'){
    return '<defs><clipPath id="mav-cp-'+uid+'"><rect width="80" height="80" rx="22"/></clipPath>'
      +'<linearGradient id="mav-bg-'+uid+'" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#022C22"/><stop offset="56%" stop-color="#064E3B"/><stop offset="100%" stop-color="#0F172A"/></linearGradient>'
      +'<radialGradient id="mav-gl-'+uid+'" cx="50%" cy="38%" r="58%"><stop offset="0%" stop-color="#34D399" stop-opacity=".48"/><stop offset="100%" stop-color="#10B981" stop-opacity="0"/></radialGradient>'
      +'<linearGradient id="mav-em-'+uid+'" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#ECFDF5"/><stop offset="50%" stop-color="#6EE7B7"/><stop offset="100%" stop-color="#059669"/></linearGradient></defs>'
      +'<g clip-path="url(#mav-cp-'+uid+')">'
      +'<rect width="80" height="80" fill="url(#mav-bg-'+uid+')"/>'
      +'<circle cx="40" cy="36" r="38" fill="url(#mav-gl-'+uid+')"/>'
      +'<circle cx="40" cy="40" r="28" fill="none" stroke="rgba(110,231,183,.32)" stroke-width="1.2" stroke-dasharray="5 4"/>'
      +'<circle cx="40" cy="40" r="20" fill="rgba(6,78,59,.45)" stroke="rgba(255,255,255,.22)" stroke-width="1"/>'
      +'<polygon points="40,13 45,35 67,40 45,45 40,67 35,45 13,40 35,35" fill="url(#mav-em-'+uid+')" stroke="#ECFDF5" stroke-width=".9" stroke-linejoin="round"/>'
      +'<circle cx="40" cy="40" r="5" fill="#022C22" stroke="#ECFDF5" stroke-width="1.5"/>'
      +'<circle cx="40" cy="40" r="2" fill="#6EE7B7"/><path d="M0 22C0 10 10 0 22 0h38C45 11 24 21 0 27Z" fill="rgba(255,255,255,.15)"/></g>'
      +'<rect x=".75" y=".75" width="78.5" height="78.5" rx="21.25" fill="none" stroke="rgba(110,231,183,.36)" stroke-width="1.4"/>';
  }
  if(p === 'crimson-strategist'){
    return '<defs><clipPath id="mav-cp-'+uid+'"><rect width="80" height="80" rx="22"/></clipPath>'
      +'<linearGradient id="mav-bg-'+uid+'" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#3B0415"/><stop offset="58%" stop-color="#6B0B27"/><stop offset="100%" stop-color="#180A14"/></linearGradient>'
      +'<radialGradient id="mav-gl-'+uid+'" cx="50%" cy="35%" r="58%"><stop offset="0%" stop-color="#FB7185" stop-opacity=".50"/><stop offset="100%" stop-color="#E11D48" stop-opacity="0"/></radialGradient>'
      +'<linearGradient id="mav-rg-'+uid+'" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#FFF1F2"/><stop offset="50%" stop-color="#FDA4AF"/><stop offset="100%" stop-color="#E11D48"/></linearGradient></defs>'
      +'<g clip-path="url(#mav-cp-'+uid+')">'
      +'<rect width="80" height="80" fill="url(#mav-bg-'+uid+')"/>'
      +'<circle cx="40" cy="36" r="38" fill="url(#mav-gl-'+uid+')"/>'
      +'<path d="M40 15L60 24v16c0 13-8.5 21.5-20 26-11.5-4.5-20-13-20-26V24Z" fill="rgba(244,63,94,.22)" stroke="url(#mav-rg-'+uid+')" stroke-width="1.7" stroke-linejoin="round"/>'
      +'<polygon points="40,25 44.5,35.5 55.5,40 44.5,44.5 40,55 35.5,44.5 24.5,40 35.5,35.5" fill="url(#mav-rg-'+uid+')" stroke="#FFF" stroke-width=".8"/>'
      +'<circle cx="40" cy="40" r="3.2" fill="#3B0415"/><path d="M0 22C0 10 10 0 22 0h38C45 11 24 21 0 27Z" fill="rgba(255,255,255,.15)"/></g>'
      +'<rect x=".75" y=".75" width="78.5" height="78.5" rx="21.25" fill="none" stroke="rgba(253,164,175,.36)" stroke-width="1.4"/>';
  }
  if(p === 'amethyst-architect'){
    return '<defs><clipPath id="mav-cp-'+uid+'"><rect width="80" height="80" rx="22"/></clipPath>'
      +'<linearGradient id="mav-bg-'+uid+'" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#1E0836"/><stop offset="56%" stop-color="#3B0764"/><stop offset="100%" stop-color="#111827"/></linearGradient>'
      +'<radialGradient id="mav-gl-'+uid+'" cx="50%" cy="34%" r="58%"><stop offset="0%" stop-color="#E879F9" stop-opacity=".46"/><stop offset="100%" stop-color="#9333EA" stop-opacity="0"/></radialGradient>'
      +'<linearGradient id="mav-am-'+uid+'" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#FAF5FF"/><stop offset="52%" stop-color="#D8B4FE"/><stop offset="100%" stop-color="#9333EA"/></linearGradient></defs>'
      +'<g clip-path="url(#mav-cp-'+uid+')">'
      +'<rect width="80" height="80" fill="url(#mav-bg-'+uid+')"/>'
      +'<circle cx="40" cy="36" r="38" fill="url(#mav-gl-'+uid+')"/>'
      +'<polygon points="40,14 62,27 62,53 40,66 18,53 18,27" fill="rgba(168,85,247,.16)" stroke="url(#mav-am-'+uid+')" stroke-width="1.6" stroke-linejoin="round"/>'
      +'<path d="M40 14v26M18 27l22 13M62 27L40 40M40 40v26" stroke="rgba(233,213,255,.55)" stroke-width="1.2"/>'
      +'<polygon points="40,26 51,33 51,47 40,54 29,47 29,33" fill="url(#mav-am-'+uid+')" fill-opacity=".35" stroke="#FAF5FF" stroke-width="1.1"/>'
      +'<circle cx="40" cy="40" r="4" fill="#FFF"/><path d="M0 22C0 10 10 0 22 0h38C45 11 24 21 0 27Z" fill="rgba(255,255,255,.15)"/></g>'
      +'<rect x=".75" y=".75" width="78.5" height="78.5" rx="21.25" fill="none" stroke="rgba(216,180,254,.36)" stroke-width="1.4"/>';
  }
  if(p === 'cyber-operator'){
    return '<defs><clipPath id="mav-cp-'+uid+'"><rect width="80" height="80" rx="22"/></clipPath>'
      +'<linearGradient id="mav-bg-'+uid+'" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#061626"/><stop offset="56%" stop-color="#0C4A6E"/><stop offset="100%" stop-color="#090D16"/></linearGradient>'
      +'<radialGradient id="mav-gl-'+uid+'" cx="50%" cy="36%" r="58%"><stop offset="0%" stop-color="#22D3EE" stop-opacity=".50"/><stop offset="100%" stop-color="#0891B2" stop-opacity="0"/></radialGradient>'
      +'<linearGradient id="mav-cy-'+uid+'" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#F8FAFC"/><stop offset="55%" stop-color="#CBD5E1"/><stop offset="100%" stop-color="#64748B"/></linearGradient></defs>'
      +'<g clip-path="url(#mav-cp-'+uid+')">'
      +'<rect width="80" height="80" fill="url(#mav-bg-'+uid+')"/>'
      +'<circle cx="40" cy="36" r="38" fill="url(#mav-gl-'+uid+')"/>'
      +'<ellipse cx="40" cy="40" rx="31" ry="12" transform="rotate(-22 40 40)" fill="none" stroke="rgba(34,211,238,.28)" stroke-width="1.2"/>'
      +'<path d="M16 82c2-14 11-22 24-22s22 8 24 22Z" fill="#0F172A" stroke="#22D3EE" stroke-width="1.4"/>'
      +'<path d="M34 62l6 6 6-6" fill="none" stroke="#67E8F9" stroke-width="1.8" stroke-linecap="round"/>'
      +'<rect x="20" y="19" width="40" height="36" rx="17" fill="url(#mav-cy-'+uid+')" stroke="#FFF" stroke-width="1.4"/>'
      +'<path d="M24 31c0-3 2.5-5 5.5-5h21c3 0 5.5 2 5.5 5v6c0 5-4 9-9 9H33c-5 0-9-4-9-9Z" fill="#070C18" stroke="#22D3EE" stroke-width="1.5"/>'
      +'<path d="M29 35.5h8.5M42.5 35.5H51" stroke="#67E8F9" stroke-width="2.6" stroke-linecap="round"/>'
      +'<path d="M27 29.5h13c-3 2.5-7 5-13 6.5Z" fill="rgba(255,255,255,.16)"/>'
      +'<path d="M0 22C0 10 10 0 22 0h38C45 11 24 21 0 27Z" fill="rgba(255,255,255,.15)"/></g>'
      +'<rect x=".75" y=".75" width="78.5" height="78.5" rx="21.25" fill="none" stroke="rgba(103,232,249,.40)" stroke-width="1.4"/>';
  }
  if(p === 'minimal-monogram'){
    var txt = escHtml((monogramTxt || '').trim() || trText('我','ME'));
    var fSize = txt.length >= 3 ? 21 : (txt.length === 2 ? 24 : 29);
    return '<defs><clipPath id="mav-cp-'+uid+'"><rect width="80" height="80" rx="22"/></clipPath>'
      +'<linearGradient id="mav-bg-'+uid+'" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#1E1B4B"/><stop offset="54%" stop-color="#312E81"/><stop offset="100%" stop-color="#0F172A"/></linearGradient>'
      +'<radialGradient id="mav-gl-'+uid+'" cx="50%" cy="32%" r="60%"><stop offset="0%" stop-color="#A5B4FC" stop-opacity=".46"/><stop offset="100%" stop-color="#4F46E5" stop-opacity="0"/></radialGradient></defs>'
      +'<g clip-path="url(#mav-cp-'+uid+')">'
      +'<rect width="80" height="80" fill="url(#mav-bg-'+uid+')"/>'
      +'<circle cx="40" cy="36" r="38" fill="url(#mav-gl-'+uid+')"/>'
      +'<circle cx="40" cy="40" r="29" fill="rgba(15,23,42,.26)" stroke="rgba(199,210,254,.36)" stroke-width="1.3"/>'
      +'<circle cx="40" cy="40" r="24" fill="none" stroke="rgba(165,180,252,.24)" stroke-width=".9" stroke-dasharray="3 3"/>'
      +'<text x="40" y="42" text-anchor="middle" dominant-baseline="central" fill="#F8FAFC" font-family="Inter,PingFang SC,Microsoft YaHei,sans-serif" font-weight="800" font-size="'+fSize+'" letter-spacing="-0.03em">'+txt+'</text>'
      +'<path d="M0 22C0 10 10 0 22 0h38C45 11 24 21 0 27Z" fill="rgba(255,255,255,.15)"/></g>'
      +'<rect x=".75" y=".75" width="78.5" height="78.5" rx="21.25" fill="none" stroke="rgba(199,210,254,.36)" stroke-width="1.4"/>';
  }
  // 默认：commander-aurora（星穹主理）
  return '<defs><clipPath id="mav-cp-'+uid+'"><rect width="80" height="80" rx="22"/></clipPath>'
    +'<linearGradient id="mav-bg-'+uid+'" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#090E24"/><stop offset="52%" stop-color="#1E1B4B"/><stop offset="100%" stop-color="#0C4A6E"/></linearGradient>'
    +'<radialGradient id="mav-gl-'+uid+'" cx="50%" cy="34%" r="60%"><stop offset="0%" stop-color="#38BDF8" stop-opacity=".50"/><stop offset="58%" stop-color="#818CF8" stop-opacity=".22"/><stop offset="100%" stop-color="#0EA5E9" stop-opacity="0"/></radialGradient>'
    +'<linearGradient id="mav-ar-'+uid+'" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#F8FAFC"/><stop offset="48%" stop-color="#7DD3FC"/><stop offset="100%" stop-color="#C084FC"/></linearGradient></defs>'
    +'<g clip-path="url(#mav-cp-'+uid+')">'
    +'<rect width="80" height="80" fill="url(#mav-bg-'+uid+')"/>'
    +'<circle cx="40" cy="36" r="39" fill="url(#mav-gl-'+uid+')"/>'
    +'<circle cx="40" cy="40" r="30.5" fill="none" stroke="url(#mav-ar-'+uid+')" stroke-width="1.1" stroke-dasharray="5 3.5" opacity=".62"/>'
    +'<ellipse cx="40" cy="40" rx="32" ry="11.5" transform="rotate(-24 40 40)" fill="none" stroke="rgba(125,211,252,.34)" stroke-width="1.2"/>'
    +'<polygon points="40,12 45.5,33.5 67,40 45.5,46.5 40,68 34.5,46.5 13,40 34.5,33.5" fill="url(#mav-ar-'+uid+')" fill-opacity=".86" stroke="#FFF" stroke-width=".9" stroke-linejoin="round"/>'
    +'<polygon points="40,22 44,36 58,40 44,44 40,58 36,44 22,40 36,36" fill="#0F172A" fill-opacity=".42"/>'
    +'<circle cx="40" cy="40" r="5.5" fill="#FFF" stroke="#38BDF8" stroke-width="1.4"/>'
    +'<circle cx="62" cy="18" r="2" fill="#7DD3FC"/><circle cx="19" cy="60" r="1.7" fill="#C084FC"/>'
    +'<path d="M0 22C0 10 10 0 22 0h38C45 11 24 21 0 27Z" fill="rgba(255,255,255,.16)"/></g>'
    +'<rect x="1.5" y="1.5" width="77" height="77" rx="20.5" fill="none" stroke="rgba(255,255,255,.16)" stroke-width=".8"/>'
    +'<rect x=".75" y=".75" width="78.5" height="78.5" rx="21.25" fill="none" stroke="rgba(125,211,252,.42)" stroke-width="1.4"/>';
}

function renderUserSvg(size, overrideProfile){
  var sz = Number(size) || 30;
  var p = overrideProfile ? Object.assign(getPersonalProfile(), overrideProfile) : getPersonalProfile();
  var frameCls = 'mas-av-frame-' + (p.frame || 'aurora');
  if(p.mode === 'image' && p.imageDataUrl){
    return '<span class="mas-user-av-wrap '+frameCls+'" style="width:'+sz+'px;height:'+sz+'px"><img class="mas-av-svg mas-user-av-img" src="'+escHtml(p.imageDataUrl)+'" width="'+sz+'" height="'+sz+'" alt="" decoding="async"></span>';
  }
  if(p.mode === 'generated'){
    var genSvg = renderSvg({id:'generated', mode:'manual', category:'expert', style:'expert', seed: p.seed || 'commander'}, {name: p.displayName || 'Me'}, sz);
    return '<span class="mas-user-av-wrap '+frameCls+'" style="width:'+sz+'px;height:'+sz+'px">'+genSvg+'</span>';
  }
  var mKey = p.presetId === 'minimal-monogram' ? (p.monogram || (isZh()?'我':'ME')) : '';
  var symId = 'u_' + hashStr(p.presetId + '|' + mKey);
  var defs = ensureSpriteDefs();
  if(defs){
    if(!_spriteSymbols[symId]){
      var inner = renderPersonalEmblemInner(p.presetId, mKey, symId);
      var tmpSvg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
      tmpSvg.innerHTML = '<g id="mav-g-'+symId+'">'+inner+'</g>';
      if(tmpSvg.firstChild) defs.appendChild(tmpSvg.firstChild);
      _spriteSymbols[symId] = true;
    }
    return '<span class="mas-user-av-wrap '+frameCls+'" style="width:'+sz+'px;height:'+sz+'px"><svg class="mas-av-svg" viewBox="0 0 80 80" width="'+sz+'" height="'+sz+'" aria-hidden="true"><use href="#mav-g-'+symId+'"/></svg></span>';
  }
  var uid = 'pu' + (++svgSeq);
  return '<span class="mas-user-av-wrap '+frameCls+'" style="width:'+sz+'px;height:'+sz+'px"><svg class="mas-av-svg" viewBox="0 0 80 80" width="'+sz+'" height="'+sz+'" aria-hidden="true">'+renderPersonalEmblemInner(p.presetId, mKey, uid)+'</svg></span>';
}

function getUserDisplayName(fallback){
  var p = getPersonalProfile();
  return (p.displayName && p.displayName.trim()) ? p.displayName.trim() : (fallback || trText('你','You'));
}

function ensurePersonalToolbarPill(){
  if(typeof document === 'undefined') return;
  var toolbar = document.querySelector('#mas-root .mas-toolbar');
  if(!toolbar) return;
  var p = getPersonalProfile();
  var label = getUserDisplayName(trText('个人形象','My Avatar'));
  var btn = document.getElementById('mas-self-avatar-btn');
  var sig = [p.presetId, p.mode, p.seed, p.frame, p.monogram, p.displayName, p.imageDataUrl ? p.imageDataUrl.length : 0, isZh()?1:0].join('|');
  if(!btn){
    btn = document.createElement('button');
    btn.type = 'button';
    btn.id = 'mas-self-avatar-btn';
    btn.className = 'mas-self-pill';
    btn.setAttribute('data-mas', 'open-personal-avatar');
    btn.title = trText('定制网关个人头像、光环与昵称','Customize your personal avatar, halo & display name');
    var ref = toolbar.querySelector('[data-mas="refresh"]');
    if(ref) toolbar.insertBefore(btn, ref);
    else toolbar.appendChild(btn);
  }
  if(btn.dataset.selfSig === sig) return;
  btn.dataset.selfSig = sig;
  btn.innerHTML = '<span class="mas-self-pill-av" aria-hidden="true">'+renderUserSvg(22, p)+'</span><span class="mas-self-pill-name">'+escHtml(label)+'</span>';
}

function refreshPersonalAvatarsInDom(){
  ensurePersonalToolbarPill();
  var html30 = renderUserSvg(30);
  var display = getUserDisplayName(trText('你','You'));
  document.querySelectorAll('#mas-messages .mas-message.mas-user').forEach(function(row){
    var av = row.querySelector('.mas-avatar');
    if(av){ av.classList.add('is-svg'); av.innerHTML = html30; }
    var strong = row.querySelector('.mas-msg-main > header > strong');
    if(strong) strong.textContent = display;
  });
}

function cropImageFileToDataUrl(file, onDone, onErr){
  if(!file || typeof FileReader === 'undefined') return;
  var reader = new FileReader();
  reader.onerror = function(){ if(onErr) onErr(trText('读取图片失败','Failed to read image')); };
  reader.onload = function(){
    var img = new Image();
    img.onerror = function(){ if(onErr) onErr(trText('无效图片格式','Invalid image file')); };
    img.onload = function(){
      try{
        var canvas = document.createElement('canvas');
        canvas.width = 160; canvas.height = 160;
        var ctx2d = canvas.getContext('2d');
        var side = Math.min(img.naturalWidth || img.width, img.naturalHeight || img.height);
        var sx = Math.max(0, Math.floor(((img.naturalWidth || img.width) - side) / 2));
        var sy = Math.max(0, Math.floor(((img.naturalHeight || img.height) - side) / 2));
        ctx2d.imageSmoothingEnabled = true;
        ctx2d.imageSmoothingQuality = 'high';
        ctx2d.drawImage(img, sx, sy, side, side, 0, 0, 160, 160);
        var dataUrl = canvas.toDataURL('image/webp', 0.86);
        if(dataUrl.length > 52000 || dataUrl.indexOf('data:image/webp') !== 0){
          dataUrl = canvas.toDataURL('image/jpeg', 0.82);
        }
        if(dataUrl.length > 64000){
          dataUrl = canvas.toDataURL('image/jpeg', 0.65);
        }
        if(onDone) onDone(dataUrl);
      }catch(err){ if(onErr) onErr(String(err && err.message || err)); }
    };
    img.src = String(reader.result || '');
  };
  reader.readAsDataURL(file);
}

function openPersonalAvatarModal(){
  if(typeof window.openModal !== 'function') return;
  var draft = getPersonalProfile();
  var modal = window.openModal(trText('网关个人头像工坊','Personal Avatar Studio'), '<div id="mas-self-studio" class="mas-self-studio"></div>', {wide:true});
  var bodyEl = modal || document.getElementById('mas-self-studio');
  var host = bodyEl && bodyEl.id === 'mas-self-studio' ? bodyEl : document.getElementById('mas-self-studio');
  if(!host) return;

  function renderStudio(){
    var curLabel = draft.mode === 'image' ? trText('自定义照片','Custom photo')
      : (draft.mode === 'generated' ? trText('专属随机精绘','Generated crest')
        : (PERSONAL_BY_ID[draft.presetId] ? (isZh()?PERSONAL_BY_ID[draft.presetId].labelZh:PERSONAL_BY_ID[draft.presetId].labelEn) : ''));
    var previewName = (draft.displayName && draft.displayName.trim()) ? draft.displayName.trim() : trText('你','You');
    var gridHtml = PERSONAL_CATALOG.map(function(item){
      var sel = draft.mode === 'preset' && draft.presetId === item.id;
      return '<button type="button" class="mas-self-tile'+(sel?' is-selected':'')+'" data-self-act="pick-preset" data-preset="'+item.id+'">'
        +'<span class="mas-self-tile-av">'+renderUserSvg(48, {mode:'preset', presetId:item.id, frame:draft.frame, monogram:draft.monogram})+'</span>'
        +'<strong>'+escHtml(isZh()?item.labelZh:item.labelEn)+'</strong>'
        +'<small>'+escHtml(isZh()?item.descZh:item.descEn)+'</small>'
        +'</button>';
    }).join('');
    var frameHtml = PERSONAL_FRAMES.map(function(f){
      return '<button type="button" class="mas-exp-rtab'+(draft.frame===f.id?' is-active':'')+'" data-self-act="pick-frame" data-frame="'+f.id+'">'+escHtml(isZh()?f.labelZh:f.labelEn)+'</button>';
    }).join('');

    host.innerHTML =
      '<div class="mas-self-stage">'
      +  '<div class="mas-self-hero">'
      +    '<div class="mas-self-hero-av">'+renderUserSvg(76, draft)+'</div>'
      +    '<div class="mas-self-hero-copy">'
      +      '<h4>'+escHtml(previewName)+'</h4>'
      +      '<p>'+escHtml(curLabel)+' · '+escHtml(trText('即时生效于所有多Agent群聊与顶栏胶囊','Applies instantly across all rooms & toolbar'))+'</p>'
      +      '<div class="mas-self-hero-acts">'
      +        '<button type="button" class="btn sm primary" data-self-act="gen-random">'+(window.uiIcon?window.uiIcon('sparkles'):'')+escHtml(trText('随机精绘徽章','Random emblem'))+'</button>'
      +        '<label class="btn sm mas-self-upload-btn">'+escHtml(trText('上传本地图片','Upload image'))+'<input type="file" id="mas-self-file" accept="image/*" hidden></label>'
      +        '<button type="button" class="btn sm" data-self-act="reset-default">'+escHtml(trText('恢复默认','Reset'))+'</button>'
      +      '</div>'
      +    '</div>'
      +  '</div>'
      +  '<div class="mas-self-bubble-preview" aria-hidden="true">'
      +    '<span class="mas-self-bp-label">'+escHtml(trText('群聊实时效果','Chat preview'))+'</span>'
      +    '<div class="mas-self-bp-row">'
      +      '<div class="mas-avatar is-svg">'+renderUserSvg(30, draft)+'</div>'
      +      '<div class="mas-self-bp-msg"><strong>'+escHtml(previewName)+'</strong><p>'+escHtml(trText('@主理人 请按成本后净期望口径核验策略信号','@Lead Verify signal by post-cost net expectancy'))+'</p></div>'
      +    '</div>'
      +  '</div>'
      +'</div>'
      +'<div class="mas-self-controls">'
      +  '<label class="mas-field">'+escHtml(trText('我的群聊昵称（留空显示“你”）','Display name (blank = You)'))+'<input id="mas-self-name" type="text" maxlength="24" value="'+escHtml(draft.displayName||'')+'" placeholder="'+escHtml(trText('例如：指挥官 / Alex','e.g. Commander / Alex'))+'"></label>'
      +  '<label class="mas-field">'+escHtml(trText('高定徽印字（1–2字）','Monogram (1–2 chars)'))+'<input id="mas-self-mono" type="text" maxlength="3" value="'+escHtml(draft.monogram||'')+'" placeholder="'+escHtml(trText('我 / A','ME / A'))+'"></label>'
      +  '<div class="mas-self-frame-box"><span>'+escHtml(trText('边框光环','Frame halo'))+'</span><div class="mas-self-frames">'+frameHtml+'</div></div>'
      +'</div>'
      +'<div class="mas-self-sec-title">'+escHtml(trText('8 款典藏个人头像（点击即用）','8 Curated Personal Avatars'))+'</div>'
      +'<div class="mas-self-grid">'+gridHtml+'</div>'
      +'<div class="mas-self-foot"><span id="mas-self-err" class="mas-self-err" hidden></span><div class="mas-self-foot-btns"><button type="button" class="btn sm primary" data-self-act="save-close">'+escHtml(trText('保存并立即应用','Save & apply'))+'</button></div></div>';
  }

  host.onclick = function(ev){
    var b = ev.target && ev.target.closest ? ev.target.closest('[data-self-act]') : null;
    if(!b) return;
    var act = b.dataset.selfAct;
    if(act === 'pick-preset'){
      draft.mode = 'preset'; draft.presetId = b.dataset.preset || 'commander-aurora';
      savePersonalProfile(draft); renderStudio();
    }else if(act === 'pick-frame'){
      draft.frame = b.dataset.frame || 'aurora';
      savePersonalProfile(draft); renderStudio();
    }else if(act === 'gen-random'){
      draft.mode = 'generated';
      draft.seed = hashStr('personal|' + Date.now() + '|' + Math.random());
      savePersonalProfile(draft); renderStudio();
    }else if(act === 'reset-default'){
      draft = defaultPersonalProfile();
      savePersonalProfile(draft); renderStudio();
    }else if(act === 'save-close'){
      var nInp = document.getElementById('mas-self-name'), mInp = document.getElementById('mas-self-mono');
      if(nInp) draft.displayName = nInp.value.trim();
      if(mInp) draft.monogram = mInp.value.trim();
      savePersonalProfile(draft);
      if(typeof window.closeModal === 'function') window.closeModal();
      else {
        var clsBtn = document.querySelector('.modal-backdrop [data-modal-close], .modal-close');
        if(clsBtn) clsBtn.click();
      }
      if(typeof window.toast === 'function') window.toast(trText('个人头像与身份设置已生效','Personal avatar updated'));
    }
  };
  host.oninput = function(ev){
    if(ev.target && ev.target.id === 'mas-self-name'){
      draft.displayName = ev.target.value;
      var h4 = host.querySelector('.mas-self-hero-copy h4'), bp = host.querySelector('.mas-self-bp-msg strong');
      var txt = draft.displayName.trim() || trText('你','You');
      if(h4) h4.textContent = txt;
      if(bp) bp.textContent = txt;
    }else if(ev.target && ev.target.id === 'mas-self-mono'){
      draft.monogram = ev.target.value;
      if(draft.mode === 'preset' && draft.presetId === 'minimal-monogram'){
        var av1 = host.querySelector('.mas-self-hero-av'), av2 = host.querySelector('.mas-self-bp-row .mas-avatar');
        if(av1) av1.innerHTML = renderUserSvg(76, draft);
        if(av2) av2.innerHTML = renderUserSvg(30, draft);
      }
    }
  };
  host.onchange = function(ev){
    if(ev.target && ev.target.id === 'mas-self-file' && ev.target.files && ev.target.files[0]){
      cropImageFileToDataUrl(ev.target.files[0], function(dataUrl){
        draft.mode = 'image'; draft.imageDataUrl = dataUrl;
        savePersonalProfile(draft); renderStudio();
      }, function(errMsg){
        var er = document.getElementById('mas-self-err');
        if(er){ er.hidden = false; er.textContent = errMsg; }
      });
    }
  };
  renderStudio();
}

if(typeof document !== 'undefined'){
  document.addEventListener('click', function(ev){
    var b = ev.target && ev.target.closest ? ev.target.closest('[data-mas="open-personal-avatar"]') : null;
    if(b){ ev.stopPropagation(); openPersonalAvatarModal(); }
  });
}

window.MasPersonalAvatar = {
  CATALOG: PERSONAL_CATALOG,
  FRAMES: PERSONAL_FRAMES,
  getProfile: getPersonalProfile,
  saveProfile: savePersonalProfile,
  version: function(){ return PERSONAL_VERSION; },
  renderUserSvg: renderUserSvg,
  getDisplayName: getUserDisplayName,
  ensureToolbarPill: ensurePersonalToolbarPill,
  refreshDom: refreshPersonalAvatarsInDom,
  openModal: openPersonalAvatarModal
};

window.MasAvatars = {
  DEFAULT_MAX_OUTPUT_TOKENS: DEFAULT_MAX_OUTPUT_TOKENS,
  DEFAULT_MAX_TOTAL_TOKENS: DEFAULT_MAX_TOTAL_TOKENS,
  CATALOG: CATALOG,
  PERSONAL_CATALOG: PERSONAL_CATALOG,
  BY_ID: BY_ID,
  formatTokens: formatTokens,
  match: matchBest,
  resolve: resolveAvatar,
  renderSvg: renderSvg,
  renderUserSvg: renderUserSvg,
  getPersonalProfile: getPersonalProfile,
  savePersonalProfile: savePersonalProfile,
  personalVersion: function(){ return PERSONAL_VERSION; },
  getUserDisplayName: getUserDisplayName,
  ensurePersonalToolbarPill: ensurePersonalToolbarPill,
  refreshPersonalAvatarsInDom: refreshPersonalAvatarsInDom,
  openPersonalAvatarModal: openPersonalAvatarModal,
  renderRoomClusterHtml: renderRoomClusterHtml,
  renderRoomStripHtml: renderRoomStripHtml,
  renderHeaderStackHtml: renderHeaderStackHtml,
  renderSidebarHtml: renderSidebarHtml,
  scheduleSidebarAutoFit: scheduleSidebarAutoFit,
  sortExpertsNewestFirst: sortExpertsNewestFirst,
  computeSidebarPageSize: computeSidebarPageSize,
  renderHeroHtml: renderHeroHtml,
  renderTokenSectionHtml: renderTokenSectionHtml,
  renderCapSuggestionsHtml: renderCapSuggestionsHtml,
  updateTokenVisuals: updateTokenVisuals,
  syncLive: syncLive,
  syncLiveDebounced: syncLiveDebounced,
  handleAction: handleAction
};
})();
