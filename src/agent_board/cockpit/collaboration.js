(function(){
'use strict';
var CACHE_KEY='allharness.mas.cache.v1', ROOM_KEY='allharness.mas.roomId', INSPECTOR_KEY='allharness.mas.inspectorCollapsed.v1', STICKY_KEY='allharness.mas.stickyMentions.v1', PAGE_SIZE=40;
function readStickyMap(){try{var raw=localStorage.getItem(STICKY_KEY);return raw?JSON.parse(raw):{};}catch(e){return {};}}
function saveStickyForRoom(rid,ids){
  if(!rid) return;
  stickyMentionIds=Array.isArray(ids)?ids.slice():[];
  try{var m=readStickyMap();if(stickyMentionIds.length)m[rid]=stickyMentionIds;else delete m[rid];localStorage.setItem(STICKY_KEY,JSON.stringify(m));}catch(e){}
}
function hydrateStickyMentions(room,msgs){
  if(!room) return;
  var roster=mentionRoster().map(function(e){return e.id;});
  var saved=readStickyMap()[room.id];
  if(Array.isArray(saved)){
    stickyMentionIds=saved.filter(function(id){return roster.indexOf(id)>=0&&id!==room.leadId;});
    return;
  }
  for(var i=(msgs||[]).length-1;i>=0;i--){
    if(msgs[i].sender==='user'){
      var mIds=msgs[i].mentionIds||(msgs[i].mentionId?[msgs[i].mentionId]:[]);
      stickyMentionIds=mIds.filter(function(id){return roster.indexOf(id)>=0&&id!==room.leadId;});
      return;
    }
  }
  stickyMentionIds=[];
}
function readCache(){try{var raw=localStorage.getItem(CACHE_KEY);return raw?JSON.parse(raw):null;}catch(e){return null;}}
function writeCache(){try{localStorage.setItem(CACHE_KEY,JSON.stringify({experts:data.experts||[],rooms:data.rooms||[],projects:data.projects||[],permissionModes:data.permissionModes||[]}));}catch(e){}}
function saveRoomId(id){try{if(id)localStorage.setItem(ROOM_KEY,id);else localStorage.removeItem(ROOM_KEY);}catch(e){}}
function storedRoomId(){try{return localStorage.getItem(ROOM_KEY)||'';}catch(e){return '';}}
function inspectorCollapsed(){try{var stored=localStorage.getItem(INSPECTOR_KEY);if(stored!==null)return stored==='1';}catch(e){}return inspectorMemoryCollapsed;}
function saveInspectorCollapsed(collapsed){inspectorMemoryCollapsed=collapsed;try{localStorage.setItem(INSPECTOR_KEY,collapsed?'1':'0');}catch(e){}}
function inspectorToggleLabel(collapsed){return collapsed?tr('展开工作空间','Expand workspace'):tr('收起工作空间','Collapse workspace');}
function inspectorToggleHtml(collapsed){return masIcon(collapsed?'panelLeft':'panelRight');}
function syncInspectorCollapse(){
  var collapsed=inspectorCollapsed(), workspace=el('mas-workspace'), inspectorNode=el('mas-inspector'), toggle=el('mas-inspector-toggle');
  var messagesRoot=el('mas-messages'), anchor=null, wasNearBottom=false;
  if(messagesRoot&&messagesRoot.firstElementChild){
    anchor=captureMessageAnchor(messagesRoot);
    wasNearBottom=!userScrolledUp||(messagesRoot.scrollHeight-messagesRoot.scrollTop-messagesRoot.clientHeight<80);
  }
  if(workspace) workspace.classList.toggle('is-inspector-collapsed',collapsed);
  if(inspectorNode) inspectorNode.hidden=collapsed;
  if(toggle){var lbl=inspectorToggleLabel(collapsed);toggle.setAttribute('aria-expanded',collapsed?'false':'true');toggle.innerHTML=inspectorToggleHtml(collapsed);toggle.title=lbl;toggle.setAttribute('aria-label',lbl);}
  if(messagesRoot&&anchor){
    if(wasNearBottom) scrollMessagesToBottom(false);
    else if(messageProjection) restorePrependScroll(messagesRoot,messageProjection,anchor);
  }
}
var cached=readCache();
var data=cached&&typeof cached==='object'?{experts:cached.experts||[],rooms:cached.rooms||[],projects:cached.projects||[],providers:[],harnesses:[],permissionModes:cached.permissionModes||[]}:{experts:[],rooms:[],projects:[],providers:[],harnesses:[]};
var roomId=storedRoomId(), detail=null, tab='rooms', editing=null, busy=false, inspectorMemoryCollapsed=false, cursor=0, oldestSeq=0, hasMoreOlder=false, includeArchived=false, selectedRunId='', selectedRunDetail=null, runsList=[], runsHasMore=false, runsOffset=0, messages=[], retryId='', retryPayload='', editingMsgSeq=0, stickyMentionIds=[], userScrolledUp=false, forceScrollBottom=false, programmaticScrollUntil=0, modelCache={}, modelLoading={}, attrSource='form', mentionMenuIndex=0, optionsLoaded=false, optionsPromise=null, projectsRev=0, projectsPromise=null, projectUpdating=false, lastInspectorSig='', lastMessagesSig='', pollTicks=0, messageProjection=null, catalogGeneration=0, roomEpoch=0, roomStreamVersion=0, roomRequests={}, olderRequests={}, expFilter={q:'',role:'all'}, avatarCtx={avatar:null,pickerOpen:false,pickerCat:'all'};
function tr(zh,en){ return typeof state!=='undefined' && state.lang==='en' ? en : zh; }
function el(id){ return document.getElementById(id); }
function h(s){ return String(s==null?'':s).replace(/[&<>"']/g,function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]; }); }
function expertById(id){ return data.experts.find(function(e){ return e.id===id; })||null; }
function name(id){ var x=expertById(id); return x ? x.name : id; }
function projectById(key){
  if(!key) return null;
  var hit=(data.projects||[]).find(function(p){ return p&&p.key===key; });
  if(hit) return hit;
  return (detail&&detail.boundProject&&detail.boundProject.key===key)?detail.boundProject:null;
}
function mergeProjects(list,replace){
  var map={};
  if(!replace)(data.projects||[]).forEach(function(p){ if(p&&p.key) map[p.key]=p; });
  (list||[]).forEach(function(p){ if(p&&p.key) map[p.key]=Object.assign({},map[p.key]||{},p); });
  if(replace&&detail&&detail.boundProject&&detail.boundProject.key&&!map[detail.boundProject.key]){
    map[detail.boundProject.key]=detail.boundProject;
  }
  data.projects=Object.keys(map).map(function(k){ return map[k]; });
  projectsRev++; writeCache();
}
function projectOptionPairs(currentId){
  var pairs=[['',tr('不绑定 · 默认分区讨论','Unbound · zone discussion')]].concat((data.projects||[]).map(function(p){ return [p.key,(p.label||p.key)+' · '+p.key]; }));
  if(currentId&&!pairs.some(function(x){ return x[0]===currentId; })){
    var bp=projectById(currentId);
    pairs.push([currentId,bp?((bp.label||bp.key)+' · '+bp.key):(currentId+' ('+tr('不可用','Unavailable')+')')]);
  }
  return pairs;
}
function projectOptionsHtml(currentId){
  return projectOptionPairs(currentId).map(function(x){ return option(x[0],x[1],x[0]===(currentId||'')); }).join('');
}
function projectPathNote(projectId){
  if(!projectId) return tr('不绑定项目：采用分区讨论模式，不限制本地仓库目录。','Unbound: zone discussion without a local repository directory.');
  var p=projectById(projectId);
  if(p&&p.available===false) return tr('项目目录不可用：','Project folder unavailable: ')+(p.rootPath||projectId);
  if(p&&p.rootPath) return tr('工作目录：','Working directory: ')+p.rootPath;
  return tr('项目已不在可用列表中，请重新选择或导入文件夹。','Project is unavailable; choose another or import a folder.');
}
function expertHue(id){
  var s=String(id||''), hash=0;
  for(var i=0;i<s.length;i++) hash=(hash*31+s.charCodeAt(i))&0x7fffffff;
  return hash%4;
}
function masIcon(kind){
  var paths={
    mas:'<circle cx="8" cy="3.5" r="1.8"/><circle cx="3.5" cy="11.5" r="1.8"/><circle cx="12.5" cy="11.5" r="1.8"/><path d="M7.1 5.1 4.4 9.9M8.9 5.1l2.7 4.8M5.3 11.5h5.4"/>',
    rooms:'<path d="M2.5 4.2A1.7 1.7 0 0 1 4.2 2.5h7.6a1.7 1.7 0 0 1 1.7 1.7v5a1.7 1.7 0 0 1-1.7 1.7H6.8L3.6 13.4V10.9a1.7 1.7 0 0 1-1.1-1.7Z"/>',
    experts:'<circle cx="6.2" cy="5.5" r="2.2"/><path d="M2.2 13.2a4 4 0 0 1 8 0"/><circle cx="11.8" cy="6.2" r="1.7"/><path d="M11 10.2a3.2 3.2 0 0 1 3 3"/>',
    refresh:'<path d="M13.2 7.5a5.2 5.2 0 1 1-1.4-3.6"/><path d="M13.5 2.4v2.8h-2.8"/>',
    room:'<path d="M4.8 2.5v11M11.2 2.5v11M2.5 5.8h11M2.5 10.2h11"/>',
    sliders:'<path d="M2.5 4.5h11M2.5 11.5h11M5.5 2.8v3.4M10.5 9.8v3.4"/>',
    at:'<circle cx="8" cy="8" r="2.6"/><path d="M10.6 8v1.2a1.8 1.8 0 0 0 3.4.8 5.8 5.8 0 1 0-2.1 3.7"/>',
    send:'<path d="M13.8 2.4 7.1 9.1M13.8 2.4l-4 11.2-2.7-4.5-4.5-2.7Z"/>',
    workspace:'<path d="M8 2.2 13.5 5.2 8 8.2 2.5 5.2Z"/><path d="m2.5 8.1 5.5 3 5.5-3M2.5 11l5.5 3 5.5-3"/>',
    shield:'<path d="M8 2.2 12.8 4v3.8c0 3-2 5.1-4.8 6-2.8-.9-4.8-3-4.8-6V4Z"/>',
    user:'<circle cx="8" cy="5.4" r="2.3"/><path d="M3.2 13.5a4.8 4.8 0 0 1 9.6 0"/>',
    bot:'<rect x="3.2" y="4.2" width="9.6" height="8" rx="2.4"/><path d="M8 2.2v2M6 8h.01M10 8h.01M5.8 10.2h4.4"/>',
    copy:'<rect x="5" y="5" width="8.5" height="8.5" rx="1.7"/><path d="M3.5 10.5H3a1.5 1.5 0 0 1-1.5-1.5V3A1.5 1.5 0 0 1 3 1.5h6A1.5 1.5 0 0 1 10.5 3v.5"/>',
    check:'<path d="M3.2 8.4 6.5 11.7 12.8 4.5"/>',
    resend:'<path d="M2.6 7.8a5.4 5.4 0 1 1 1.4 3.7"/><path d="M2.4 4.2v3.6h3.6"/>',
    edit:'<path d="M10.8 2.6 13.4 5.2 5.4 13.2H2.8v-2.6Z"/>',
    toInput:'<path d="M8 12.5V3.5M4.5 7 8 3.5 11.5 7"/><path d="M3 13.5h10"/>',
    clock:'<circle cx="8" cy="8" r="5.6"/><path d="M8 4.8V8l2.2 1.4"/>',
    stop:'<rect x="4.2" y="4.2" width="7.6" height="7.6" rx="1.4"/>',
    arrowDown:'<path d="M8 3v9.5M4.2 8.8 8 12.6l3.8-3.8"/>',
    plus:'<path d="M8 3v10M3 8h10"/>',
    archive:'<rect x="2.2" y="3" width="11.6" height="3" rx="1"/><path d="M3.4 6v6.2a1.2 1.2 0 0 0 1.2 1.2h6.8a1.2 1.2 0 0 0 1.2-1.2V6M6.5 9.2h3"/>',
    info:'<circle cx="8" cy="8" r="5.8"/><path d="M8 7.2v3.6M8 5.1h.01"/>',
    panelRight:'<rect x="2.2" y="2.8" width="11.6" height="10.4" rx="1.8"/><path d="M9.8 2.8v10.4"/>',
    panelLeft:'<rect x="2.2" y="2.8" width="11.6" height="10.4" rx="1.8"/><path d="M6.2 2.8v10.4"/>',
    brain:'<path d="M6.2 3.2a2.2 2.2 0 0 0-2.2 2.2c0 .5.1.9.4 1.3a2.1 2.1 0 0 0-.2 3.4 2.1 2.1 0 0 0 2 2.7h1.2V3.2Z"/><path d="M9.8 3.2a2.2 2.2 0 0 1 2.2 2.2c0 .5-.1.9-.4 1.3a2.1 2.1 0 0 1 .2 3.4 2.1 2.1 0 0 1-2 2.7H8.6V3.2Z"/>',
    list:'<path d="M5.5 4.2h7.8M5.5 8h7.8M5.5 11.8h7.8M2.8 4.2h.01M2.8 8h.01M2.8 11.8h.01"/>',
    sync:'<path d="M8.7 1.8 3.8 8.6h3.3l-1 5.6 5.1-7.2H7.8z"/>',
    folder:'<path d="M2.2 4.5A1.3 1.3 0 0 1 3.5 3.2h3l1.3 1.5h4.7a1.3 1.3 0 0 1 1.3 1.3v6.2a1.3 1.3 0 0 1-1.3 1.3h-9a1.3 1.3 0 0 1-1.3-1.3Z"/>'
  }[kind]||'';
  return '<svg viewBox="0 0 16 16" aria-hidden="true" focusable="false" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round">'+paths+'</svg>';
}
function iconBtn(action,iconName,title,extra){
  return '<button type="button" class="btn sm mas-icon-btn" data-mas="'+action+'" title="'+h(title)+'" aria-label="'+h(title)+'" '+(extra||'')+'>'+masIcon(iconName)+'</button>';
}
function infoTip(text){
  return '<span class="mas-info-ico" tabindex="0" title="'+h(text)+'" aria-label="'+h(text)+'">'+masIcon('info')+'</span>';
}
function formatDuration(sec){
  var s=Math.max(0,Number(sec)||0);
  if(s<1) return s.toFixed(1)+'s';
  if(s<60) return (s<10?s.toFixed(1):Math.round(s))+'s';
  var m=Math.floor(s/60), r=Math.round(s%60);
  return m+'m'+(r?' '+r+'s':'');
}
function formatTokens(n){
  var v=Number(n)||0;
  return v>=1000?(v/1000).toFixed(1).replace(/\.0$/,'')+'k':String(v);
}
function copyToClipboard(str){
  var val=String(str||'');
  if(navigator.clipboard&&navigator.clipboard.writeText){
    return navigator.clipboard.writeText(val).catch(function(){
      var ta=document.createElement('textarea');
      ta.value=val;ta.style.position='fixed';ta.style.opacity='0';
      document.body.appendChild(ta);ta.select();
      try{document.execCommand('copy');}finally{ta.remove();}
    });
  }
  var ta=document.createElement('textarea');
  ta.value=val;ta.style.position='fixed';ta.style.opacity='0';
  document.body.appendChild(ta);ta.select();
  try{document.execCommand('copy');}finally{ta.remove();}
  return Promise.resolve();
}
function flashCopied(btn){
  if(!btn) return;
  btn.classList.add('copied');
  var svg=btn.querySelector('svg'), prevSvg=svg?svg.outerHTML:'';
  if(svg) svg.outerHTML=masIcon('check');
  clearTimeout(btn._copyTimer);
  btn._copyTimer=setTimeout(function(){
    btn.classList.remove('copied');
    var cur=btn.querySelector('svg');
    if(cur&&prevSvg) cur.outerHTML=prevSvg;
  },1400);
}
function computeProcessDuration(items){
  var sum=0, hasDur=false;
  (items||[]).forEach(function(it){
    if(it&&it.durationSec>0){sum+=Number(it.durationSec);hasDur=true;}
  });
  if(hasDur) return sum;
  if(items&&items.length>=2){
    return Math.max(0,(Number(items[items.length-1].createdAt)||0)-(Number(items[0].createdAt)||0));
  }
  return 0;
}
function computeRunThinkingSec(run){
  if(!run) return 0;
  var calls=run.calls||{}, sum=0, hasCallDur=false;
  Object.keys(calls).forEach(function(k){
    var d=calls[k]&&calls[k].durationSec;
    if(d>0){sum+=Number(d);hasCallDur=true;}
  });
  if(hasCallDur) return sum;
  return Number(run.activeSeconds)||0;
}
function findMessageBySeq(seq){
  var n=Number(seq)||0;
  for(var i=messages.length-1;i>=0;i--){
    if(Number(messages[i].seq)===n) return messages[i];
  }
  return null;
}
function findPrecedingUserSeq(seq){
  var n=Number(seq)||0;
  for(var i=messages.length-1;i>=0;i--){
    if(Number(messages[i].seq)<=n&&messages[i].sender==='user') return Number(messages[i].seq);
  }
  return 0;
}
function avatarInnerHtml(expert,who,kind){
  if(expert){ if(window.MasAvatars) return MasAvatars.renderSvg(expert.avatar,expert,30); var key=expert.harness||(expert.backend==='api'?expert.provider:''); return (key&&typeof harnessIconTileHtml==='function')?harnessIconTileHtml(key,'',expert.name):(expert.role==='reviewer'?masIcon('shield'):h((who||expert.name||'?').trim().charAt(0))); }
  return kind==='user'?masIcon('user'):h((who||'A').trim().charAt(0));
}
function button(action,label,extra,iconName){ return '<button type="button" class="btn sm" data-mas="'+action+'" '+(extra||'')+'>'+(iconName?'<span class="mas-btn-ico" aria-hidden="true">'+masIcon(iconName)+'</span>':'')+'<span>'+h(label)+'</span></button>'; }
function role(r){ return {lead:tr('主理人','Lead'),worker:tr('执行专家','Worker'),reviewer:tr('独立审计','Reviewer')}[r]||r; }
function roleCoverage(){
  var enabled=data.experts.filter(function(e){ return e.enabled!==false; });
  var missing=[];
  ['lead','worker','reviewer'].forEach(function(r){
    if(!enabled.some(function(e){ return e.role===r; })) missing.push(role(r));
  });
  return {enabled:enabled,missing:missing};
}
function status(s){ return {queued:tr('已排队','Queued'),running:tr('执行中','Running'),awaiting_approval:tr('等待调用审批','Approval required'),awaiting_user:tr('等待你回复','Your reply required'),interrupted:tr('执行已中断','Interrupted'),failed:tr('执行失败','Failed'),rejected:tr('审计驳回','Review rejected'),awaiting_acceptance:tr('等待人工验收','Acceptance required'),completed:tr('已验收','Accepted'),cancelled:tr('已取消','Cancelled')}[s]||s; }
function empty(s){ return '<div class="mas-empty">'+h(s)+'</div>'; }
function field(label,id,value,type,extra){ return '<label class="mas-field">'+h(label)+'<input id="'+id+'" type="'+(type||'text')+'" value="'+h(value)+'" '+(extra||'')+'></label>'; }
function area(label,id,value,extra){ return '<label class="mas-field mas-wide">'+h(label)+'<textarea id="'+id+'" '+(extra||'')+'>'+h(value)+'</textarea></label>'; }
function option(id,label,selected){ return '<option value="'+h(id)+'"'+(selected?' selected':'')+'>'+h(label)+'</option>'; }
function select(label,id,values,value,extra){ return '<label class="mas-field">'+h(label)+'<select id="'+id+'"'+(extra?' '+extra:'')+'>'+values.map(function(x){ return option(x[0],x[1],x[0]===value); }).join('')+'</select></label>'; }
function fail(error){ var node=el('mas-error'); if(node){ node.hidden=false; node.textContent=String(error); } }
function clearError(){ if(el('mas-error')) el('mas-error').hidden=true; }
function request(route,payload,timeoutMs){
  var req=payload===undefined ? fetchJson('/_board/api/collaboration'+route,{headers:headers()},timeoutMs||12000) : postBoard('collaboration'+route,payload,timeoutMs||15000);
  return req.then(function(res){ if(!res.ok){ var e=new Error((res.body&&res.body.error)||res.error||tr('请求失败','Request failed')); e.status=res.status; throw e; } return res.body; });
}
function gatewayCompressionConfig(){
  var s=(typeof gwGetSettings==='function')?gwGetSettings():{};
  var pid=(typeof cmpState!=='undefined'&&cmpState.selectedProviderId)?cmpState.selectedProviderId:'';
  var backend=s.pinnedBackend||'auto';
  if(s.chatCompressBackend==='instant'&&backend==='auto') backend='instant';
  return {backend:backend,providerId:pid,cliHarness:s.pinnedCliHarness||'',mode:s.compressMode||'balanced'};
}
function mentionRoster(){
  if(!detail) return [];
  return detail.room.members.map(function(id){return data.experts.find(function(e){return e.id===id;});})
    .filter(function(e){return e&&e.enabled!==false&&(e.id===detail.room.leadId||e.id===detail.room.reviewerId||e.role==='worker');});
}
function mentionWorkers(){
  if(!detail) return [];
  return mentionRoster().filter(function(e){return e.role==='worker';});
}
function mentionOccurrences(value){
  var roster=mentionRoster().slice().sort(function(a,b){return b.name.length-a.name.length;}), found=[];
  for(var i=0;i<value.length;i++){
    if(value[i]!=='@') continue;
    var match=roster.find(function(e){
      var end=i+e.name.length+1, next=value[end]||'';
      return value.slice(i,end)==='@'+e.name && (!next||/[\s,，。!！?？、;；:：)\]}]/.test(next));
    });
    if(match){found.push({id:match.id,start:i,end:i+match.name.length+1});i+=match.name.length;}
  }
  return found;
}
function selectedMentionIds(){
  var roster=mentionRoster().map(function(e){return e.id;});
  var input=el('mas-composer');
  var typed=input?mentionOccurrences(input.value).map(function(item){return item.id;}):[];
  var merged=stickyMentionIds.filter(function(id){return roster.indexOf(id)>=0;}).concat(typed);
  return Array.from(new Set(merged));
}
function mentionQuery(){
  var input=el('mas-composer'); if(!input) return null;
  var end=input.selectionStart, before=input.value.slice(0,end), start=before.lastIndexOf('@');
  if(start<0||end-start>61) return null;
  var query=before.slice(start+1);
  if(/[\n\r@]/.test(query)||/\s$/.test(query)) return null;
  if(mentionOccurrences(input.value).some(function(item){return item.start===start&&end>=item.end;})) return null;
  return {start:start,end:end,text:query.trim().toLocaleLowerCase()};
}
function mentionBackend(e){
  return e.backend==='api' ? 'API' : (e.harness||e.backend||'CLI').toUpperCase();
}
function renderMentionSelection(){
  var root=el('mas-mention-selection'); if(!root||!detail) return;
  var waiting=detail.runs[0]&&detail.runs[0].status==='awaiting_user', ids=selectedMentionIds();
  var lead=detail.room.leadId, roster=mentionRoster(), selected=ids.map(function(id){return roster.find(function(e){return e.id===id;});}).filter(Boolean);
  if(!selected.length||ids.length===1&&ids[0]===lead){
    root.textContent=waiting?tr('回复群主 · 点 @ 补充专家','Reply to lead · @ specialist'):tr('群主直接回复 · 点 @ 指定成员并发','Lead replies directly · @ members to dispatch');
  }else{
    root.innerHTML=selected.map(function(e){return '<span class="mas-mention-tag">@'+h(e.name)+'<button type="button" data-mas="mention-remove" data-id="'+h(e.id)+'" aria-label="'+h(tr('移除 ','Remove ')+e.name)+'">×</button></span>';}).join('')
      +(selected.length>=2?'<button type="button" class="mas-mention-clear" data-mas="mention-clear" title="'+h(tr('清除全部 @，恢复群主直接回复','Clear all @ mentions'))+'">'+h(tr('清空','Clear'))+'</button>':'');
  }
  var sendButton=el('mas-send');
  if(sendButton){
    var acc=detail.runs[0]&&detail.runs[0].status==='awaiting_acceptance';
    var sendTitle=waiting?tr('发送回复 (Ctrl+Enter)','Send reply (Ctrl+Enter)'):(acc?tr('继续下轮并自动结清上轮 (Ctrl+Enter)','Next turn & auto-accept (Ctrl+Enter)'):tr('发布任务 (Ctrl+Enter)','Publish task (Ctrl+Enter)'));
    sendButton.title=sendTitle;
    sendButton.setAttribute('aria-label',sendTitle);
  }
}
function hideMentionMenu(){
  var menu=el('mas-mention-menu'), input=el('mas-composer');
  if(menu){menu.hidden=true;menu.innerHTML='';}
  if(input){input.setAttribute('aria-expanded','false');input.removeAttribute('aria-activedescendant');}
}
function renderMentionMenu(force){
  var menu=el('mas-mention-menu'), input=el('mas-composer'); if(!menu||!input||!detail) return;
  var query=mentionQuery();
  if(!query&&!force){hideMentionMenu();return;}
  var term=query?query.text:'', workers=mentionWorkers(), maxTasks=(detail.room&&detail.room.maxTasks)||6;
  var matches=mentionRoster().filter(function(e){
    return !term||[e.name,role(e.role),mentionBackend(e)].concat(e.capabilities||[]).join(' ').toLocaleLowerCase().indexOf(term)>=0;
  });
  var items=[];
  if(workers.length>=2&&(!term||'全体专家allworkers'.indexOf(term)>=0)){
    items.push({all:true,id:'__all_workers__',name:tr('全体执行专家','All specialists'),count:Math.min(workers.length,maxTasks)});
  }
  matches.forEach(function(e){items.push({all:false,expert:e});});
  if(!items.length){menu.innerHTML='<div class="mas-mention-empty">'+h(tr('没有匹配的群成员','No matching room members'))+'</div>';menu.hidden=false;input.setAttribute('aria-expanded','true');input.removeAttribute('aria-activedescendant');return;}
  mentionMenuIndex=Math.min(mentionMenuIndex,items.length-1);
  menu.innerHTML=items.map(function(item,index){
    var active=index===mentionMenuIndex;
    if(item.all){
      return '<button type="button" role="option" id="mas-mention-option-'+index+'" class="mas-mention-option mas-mention-all'+(active?' active':'')+'" aria-selected="'+active+'" data-mas="mention-pick" data-id="__all_workers__"><span><span class="mas-person-avatar" aria-hidden="true">'+masIcon('experts')+'</span><strong>@'+h(item.name)+'</strong><small>'+h(tr('一键并发调度 ','Dispatch ')+item.count+tr(' 位专家',' specialists'))+'</small></span><span class="mas-mention-skill">'+h(tr('多视角协同','Multi-angle'))+'</span></button>';
    }
    var e=item.expert, selected=selectedMentionIds().indexOf(e.id)>=0;
    return '<button type="button" role="option" id="mas-mention-option-'+index+'" class="mas-mention-option'+(active?' active':'')+'" aria-selected="'+active+'" data-mas="mention-pick" data-id="'+h(e.id)+'"><span><span class="mas-person-avatar" aria-hidden="true">'+avatarInnerHtml(e,e.name,'expert')+'</span><strong>@'+h(e.name)+'</strong><small>'+h(role(e.role)+' · '+mentionBackend(e))+'</small></span><span class="mas-mention-skill">'+h((e.capabilities||[]).join(' · '))+(selected?' · '+h(tr('已提及','Mentioned')):'')+'</span></button>';
  }).join('');
  menu.hidden=false;input.setAttribute('aria-expanded','true');input.setAttribute('aria-activedescendant','mas-mention-option-'+mentionMenuIndex);
}
function removeMentionIds(ids){
  saveStickyForRoom(roomId,stickyMentionIds.filter(function(id){return ids.indexOf(id)<0;}));
  var input=el('mas-composer'); if(!input) return;
  var value=input.value, caret=input.selectionStart;
  mentionOccurrences(value).filter(function(item){return ids.indexOf(item.id)>=0;}).reverse().forEach(function(item){
    var end=item.end+(value[item.end]===' '?1:0);
    value=value.slice(0,item.start)+value.slice(end);
    if(item.start<caret) caret=Math.max(item.start,caret-(end-item.start));
  });
  input.value=value;input.setSelectionRange(caret,caret);
}
function insertMentionById(id){
  var input=el('mas-composer'), expert=mentionRoster().find(function(e){return e.id===id;}); if(!input||!expert) return;
  if(selectedMentionIds().indexOf(id)<0){
    saveStickyForRoom(roomId,stickyMentionIds.concat([id]));
  }
  input.focus();
  renderMentionSelection();
}
function pickMention(id){
  var input=el('mas-composer'); if(!input) return;
  var query=mentionQuery();
  if(query){
    input.value=input.value.slice(0,query.start)+input.value.slice(query.end);
    input.setSelectionRange(query.start,query.start);
  }
  if(id==='__all_workers__'){
    var maxTasks=(detail.room&&detail.room.maxTasks)||6, existing=selectedMentionIds();
    var add=mentionWorkers().filter(function(w){return existing.indexOf(w.id)<0;}).slice(0,Math.max(0,maxTasks-existing.filter(function(x){return x!==detail.room.leadId&&x!==detail.room.reviewerId;}).length));
    if(add.length) saveStickyForRoom(roomId,stickyMentionIds.concat(add.map(function(w){return w.id;})));
    input.focus();
    mentionMenuIndex=0;hideMentionMenu();renderMentionSelection();return;
  }
  var expert=mentionRoster().find(function(e){return e.id===id;}); if(!expert) return;
  if(selectedMentionIds().indexOf(id)<0){
    saveStickyForRoom(roomId,stickyMentionIds.concat([id]));
  }
  input.focus();
  mentionMenuIndex=0;hideMentionMenu();renderMentionSelection();
}
function onMentionKeyDown(event){
  if(event.target.id==='mas-edit-ta'){
    if((event.ctrlKey||event.metaKey)&&event.key==='Enter'){
      event.preventDefault();
      var sub=document.querySelector('[data-mas="edit-submit"]'); if(sub&&!busy) sub.click();
      return;
    }
    if(event.key==='Escape'){
      event.preventDefault();
      editingMsgSeq=0;renderMessages();
      return;
    }
    return;
  }
  if(event.target.id!=='mas-composer') return;
  if((event.ctrlKey||event.metaKey)&&event.key==='Enter'){
    event.preventDefault();
    var btn=el('mas-send'); if(btn&&!busy) btn.click();
    return;
  }
  if(el('mas-mention-menu').hidden) return;
  var options=el('mas-mention-menu').querySelectorAll('[data-mas="mention-pick"]');
  if(event.key==='Escape'){event.preventDefault();hideMentionMenu();return;}
  if(!options.length) return;
  if(event.key==='ArrowDown'||event.key==='ArrowUp'){
    event.preventDefault();mentionMenuIndex=(mentionMenuIndex+(event.key==='ArrowDown'?1:-1)+options.length)%options.length;
    renderMentionMenu(true);el('mas-mention-option-'+mentionMenuIndex).scrollIntoView({block:'nearest'});
  }else if(event.key==='Enter'||event.key==='Tab'){
    event.preventDefault();pickMention(options[mentionMenuIndex].dataset.id);
  }
}
function renderLoading(){
  var root=el('mas-workspace'); if(!root) return;
  root.innerHTML='<aside class="mas-sidebar"><div class="mas-section-head"><h3>'+tr('任务群聊','Task rooms')+'</h3></div><div class="mas-room-list">'+empty(tr('正在读取任务群聊…','Loading task rooms…'))+'</div></aside>'
    +'<main id="mas-conversation" class="mas-conversation">'+empty(tr('正在加载群聊状态…','Loading room status…'))+'</main>'
    +'<aside id="mas-inspector" class="mas-inspector">'+empty(tr('执行计划和审计证据将在这里展示','Plans and review evidence appear here'))+'</aside>';
}
function paintFast(){
  if(!roomId&&data.rooms.length){ roomId=data.rooms[0].id; saveRoomId(roomId); }
  else if(roomId&&data.rooms.length&&!data.rooms.some(function(r){return r.id===roomId;})){ roomId=data.rooms[0].id; saveRoomId(roomId); }
  if(!data.rooms.length&&!detail&&tab!=='experts'){renderLoading();return;}
  render();
  if(tab!=='rooms') return;
  if(roomId&&detail){conversation();lastMessagesSig='';renderMessages();lastInspectorSig='';inspector();}
  else if(roomId&&el('mas-conversation')) el('mas-conversation').innerHTML=empty(tr('正在加载群聊状态…','Loading room status…'));
}
function syncTabButtons(){
  var r=document.querySelector('[data-mas="rooms"]'), e=document.querySelector('[data-mas="experts"]');
  if(r) r.classList.toggle('is-active',tab==='rooms');
  if(e) e.classList.toggle('is-active',tab==='experts');
}
function mount(){
  var root=el('mas-root'); if(!root) return;
  if(!el('mas-workspace')) root.innerHTML='<div class="mas-top"><div class="mas-head"><div class="mas-head-id"><span class="mas-head-mark" aria-hidden="true">'+masIcon('mas')+'</span><div><div class="mas-eyebrow">MULTI-AGENT · ORCHESTRATION</div><h2>'+tr('多Agent协作','Multi-Agent Collaboration')+infoTip(tr('主理人编排 · 专家执行 · 独立审计 · 由你验收（需求澄清 · 权限明示 · 闭环验收）','Lead orchestration · specialist execution · independent review · your acceptance'))+'</h2><p class="mas-sub">'+tr('主理人编排 · 专家执行 · 独立审计 · 由你验收','Lead orchestration · specialist execution · independent review · your acceptance')+'</p></div></div></div>'
    +'<div class="mas-toolbar"><div class="mas-seg" role="tablist">'+button('rooms',tr('任务群聊','Task rooms'),'','rooms')+button('experts',tr('专家与机器人','Experts & bots'),'','experts')+'</div>'+iconBtn('refresh','refresh',tr('刷新群聊与专家','Refresh'))+'</div></div>'
    +'<div id="mas-error" class="mas-error" role="alert" hidden></div><div id="mas-workspace" class="mas-workspace"></div>';
  syncTabButtons();
  if(window.masCtxInit) masCtxInit({getRoomId:function(){return roomId;},getRoomProjectId:function(){return detail&&detail.room&&detail.room.projectId||'';},expandInspector:function(){if(inspectorCollapsed()){saveInspectorCollapsed(false);syncInspectorCollapse();}},syncApprovalPin:function(){var lr=detail&&detail.runs&&detail.runs[0];if(window.masCtxSyncApprovalPin)masCtxSyncApprovalPin(el('mas-inspector'),lr,!!(selectedRunId&&selectedRunDetail&&lr&&selectedRunDetail.id!==lr.id));},findMessageBySeq:findMessageBySeq,findRunById:function(id){return (selectedRunDetail&&selectedRunDetail.id===id?selectedRunDetail:null)||(detail&&detail.runs&&detail.runs.find(function(x){return x.id===id;}))||null;},openModal:openModal,request:request,toast:toast,fail:fail,refreshInspector:function(){lastInspectorSig='';inspector();},shrinkResend:function(){var lr=detail&&detail.runs&&detail.runs[0];var useq=findPrecedingUserSeq(messages.length?messages[messages.length-1].seq:0);if(!lr||!useq)return;var refs=(lr.contextRefs||[]).slice(0,3).map(function(r){return Object.assign({},r,{useCompressed:true});});request('/resend',{roomId:roomId,messageSeq:useq,contextRefs:refs,reviewMode:lr.reviewMode||'review',compressionConfig:gatewayCompressionConfig()}).then(function(){editingMsgSeq=0;cursor=0;oldestSeq=0;hasMoreOlder=false;messages=[];messageProjection=null;lastMessagesSig='';lastInspectorSig='';toast(tr('已缩容并重新发送','Shrunk & resent'));return loadRoom(true);}).catch(fail);}});
  root.onclick=onClick;
  root.onchange=onChange;
  root.oninput=onInput;
  root.onkeydown=onMentionKeyDown;
  if(tab==='rooms'&&el('mas-messages')){
    forceScrollBottom=true;
    requestAnimationFrame(function(){scrollMessagesToBottom(false);});
  }
  paintFast();
  load();
  ensureProjects(true);
}
function autoResizeComposer(ta){
  if(!ta) return;
  ta.style.height='auto';
  ta.style.height=Math.min(220,Math.max(44,ta.scrollHeight))+'px';
}
function onInput(event){
  if(event.target.id==='mas-composer' && detail){
    autoResizeComposer(event.target);
    mentionMenuIndex=0;renderMentionSelection();renderMentionMenu(false);
  }
  if(event.target.closest && event.target.closest('#mas-attr-editor')){
    attrSource='form';
    try{ syncAttrJson(); showAttrError(''); }catch(err){ showAttrError(err.message||err); }
  }
  if(event.target.id==='mas-exp-search'){ expFilter.q=event.target.value||''; renderExpertSidebarBody(); return; }
  if(window.MasAvatars && event.target.closest && event.target.closest('#mas-expert-form')) MasAvatars.syncLive(avatarCtx);
  if(event.target.id==='mas-attributes'){
    attrSource='json';
    try{ var parsed=parseAttrJson(); renderAttrEditor(attrRowsFromObject(parsed)); showAttrError(''); }catch(err){ showAttrError(err.message||err); }
  }
}
function onChange(event){
  if(window.masCtxHandleChange && window.masCtxHandleChange(event)) return;
  var tid=event.target&&event.target.id;
  if(tid==='mas-head-project'||tid==='mas-quick-project'){
    quickBindProject(event.target.value);
    return;
  }
  if(tid==='mas-project'){
    var pNote=el('mas-project-path-preview');
    if(pNote) pNote.textContent=projectPathNote(event.target.value);
  }
  if(tid==='mas-lead'||tid==='mas-reviewer'){
    var mid=event.target.value;
    if(mid){
      var mcb=document.querySelector('#mas-room-form input[name="mas-member"][value="'+mid.replace(/"/g,'\\"')+'"]');
      if(mcb) mcb.checked=true;
    }
  }
  if(['mas-backend','mas-harness','mas-provider'].indexOf(tid)>=0){
    if(event.target.id!=='mas-provider' && editing) editing.model='';
    var modelChoice=el('mas-model-choice'), modelCustom=el('mas-model-custom');
    if(modelChoice) delete modelChoice.dataset.touched;
    if(modelCustom) modelCustom.value='';
    renderBindings();
  }
  if(event.target.id==='mas-model-choice'){
    event.target.dataset.touched='1';
    var custom=el('mas-model-custom');
    if(custom){ custom.hidden=event.target.value!=='__custom'; if(event.target.value!=='__custom') custom.value=''; }
  }
  if(event.target.classList && event.target.classList.contains('mas-attr-type')){
    var row=event.target.closest('.mas-attr-row'), rows=collectAttrRows(), index=Number(row&&row.dataset.index);
    if(rows[index]){ rows[index].type=event.target.value; renderAttrEditor(rows); }
    try{ syncAttrJson(); showAttrError(''); }catch(err){ showAttrError(err.message||err); }
  }
  if(['mas-role','mas-backend','mas-harness','mas-provider','mas-output','mas-total-tokens'].indexOf(tid)>=0 && window.MasAvatars && el('mas-expert-form')) MasAvatars.syncLive(avatarCtx);
  if(event.target.id==='mas-attributes'){
    attrSource='json';
    try{ renderAttrEditor(attrRowsFromObject(parseAttrJson())); showAttrError(''); }catch(err){ showAttrError(err.message||err); }
  }
}
function syncRoomFormOptions(){
  if(!el('mas-room-form')) return;
  var ps=el('mas-project');
  if(ps){
    var curProj=ps.value;
    ps.innerHTML=projectOptionsHtml(curProj);
    ps.value=curProj;
    var pNote=el('mas-project-path-preview');
    if(pNote) pNote.textContent=projectPathNote(ps.value);
  }
  var gs=el('mas-room-gen-provider');
  if(gs){
    var curProv=gs.value;
    var pOpts=(data.providers||[]).map(function(p){ return [p.id,(p.name||p.id)+' / '+p.model]; });
    var pairs=pOpts.length?pOpts:[['',tr('暂无已启用 API 模型','No enabled API model')]];
    gs.innerHTML=pairs.map(function(x){ return option(x[0],x[1],x[0]===curProv); }).join('');
    if(curProv&&pairs.some(function(x){return x[0]===curProv;})) gs.value=curProv;
  }
}
function activeGlobalProj(){ return typeof gpGetProject==='function'?gpGetProject():''; }
function visibleRooms(){ var gp=activeGlobalProj(), all=data.rooms||[]; return gp?all.filter(function(r){ return (r.projectId||'')===gp; }):all; }
function syncProjectSelectors(){
  var gp=activeGlobalProj(), pid=gp||((detail&&detail.room&&detail.room.projectId)||'');
  var hp=el('mas-head-project');
  if(hp){
    hp.innerHTML=projectOptionsHtml(pid); hp.value=pid; hp.classList.toggle('pinned',!!pid);
    if(typeof gpApplyLockState==='function') gpApplyLockState(hp,{value:pid,baseDisabled:!!projectUpdating,unlockedTitle:pid?projectPathNote(pid):tr('快捷绑定本地项目（切换即生效）','Quick bind project (applies immediately)')});
    else hp.disabled=!!(projectUpdating||gp);
  }
  var listNode=el('mas-workspace')?document.querySelector('.mas-room-list'):null;
  if(listNode) listNode.innerHTML=renderRoomListHtml();
  if(el('mas-room-form')) syncRoomFormOptions();
  else if(detail&&detail.room){ lastInspectorSig=''; inspector(); }
}
function ensureProjects(force){
  if(projectsPromise&&!force) return projectsPromise;
  projectsPromise=fetchJson('/_board/api/projects',{headers:headers()},10000).then(function(res){
    if(res&&res.ok&&res.body&&Array.isArray(res.body.items)){
      mergeProjects(res.body.items,true);
      syncProjectSelectors();
    }
    return data.projects;
  }).catch(function(){ return data.projects; }).finally(function(){ projectsPromise=null; });
  return projectsPromise;
}
function quickBindProject(nextProjectId){
  if(!detail||!detail.room||projectUpdating||activeGlobalProj()) return Promise.resolve();
  var prevId=detail.room.projectId||'';
  if((nextProjectId||'')===prevId){ syncProjectSelectors(); return Promise.resolve(); }
  var targetRoom=detail.room.id, targetEpoch=roomEpoch;
  projectUpdating=true;
  syncProjectSelectors();
  return request('/room/project',{roomId:targetRoom,projectId:nextProjectId||'',version:detail.room.version}).then(function(res){
    if(targetRoom!==roomId||targetEpoch!==roomEpoch) return;
    detail.room=res.room;
    var bp=nextProjectId?projectById(nextProjectId):null;
    detail.boundProject=bp;
    data.rooms=(data.rooms||[]).map(function(r){ return r.id===res.room.id?res.room:r; });
    writeCache();
    var r0=detail.runs&&detail.runs[0];
    var hasActive=r0&&['queued','running','awaiting_approval','awaiting_user'].indexOf(r0.status)>=0;
    var label=bp?(bp.label||bp.key):nextProjectId;
    toast(nextProjectId
      ?(tr('已绑定项目：','Bound project: ')+label+(hasActive?tr('（进行中任务沿用原快照，下轮生效）',' (active run keeps snapshot; applies next turn)'):''))
      :tr('已解除项目绑定（恢复默认分区讨论）','Project unbound (zone discussion)'));
  }).catch(function(err){
    fail(err);
  }).finally(function(){
    projectUpdating=false;
    syncProjectSelectors();
  });
}
function ensureOptions(force){
  if(optionsLoaded&&!force) return Promise.resolve(data);
  if(optionsPromise&&!force) return optionsPromise;
  optionsPromise=request('/options').then(function(res){
    mergeProjects(res.projects||[],true);
    data.providers=res.providers||[];
    data.harnesses=res.harnesses||[];
    data.permissionModes=res.permissionModes||data.permissionModes||[];
    optionsLoaded=true;
    writeCache();
    syncProjectSelectors();
    return data;
  }).finally(function(){ optionsPromise=null; });
  return optionsPromise;
}
function renderRoomListHtml(){
  var coverage=roleCoverage(), emptyText=tr('先保存主理人、执行专家与审计者，再创建任务群。','Save a lead, worker and reviewer, then create a room.');
  if(coverage.enabled.length && coverage.missing.length){
    emptyText=tr('已有 '+coverage.enabled.length+' 位启用专家；还缺 '+coverage.missing.join('、')+'。到「专家与机器人」补齐后再建群。','Have '+coverage.enabled.length+' enabled experts; missing '+coverage.missing.join(', ')+'. Create them in Experts & bots first.');
  }else if(coverage.enabled.length){
    emptyText=tr('专家已就绪。点击「建群」创建第一个任务群。','Experts are ready. Use New room to create the first task room.');
  }
  var rooms=visibleRooms();
  return rooms.length ? rooms.map(function(r){
    var p=r.projectId?projectById(r.projectId):null;
    var pBadge=r.projectId?'<span class="mas-room-proj" title="'+h((p&&p.rootPath)||r.projectId)+'">'+h((p&&(p.label||p.key))||r.projectId)+'</span>':'';
    return '<button type="button" class="mas-room '+(r.id===roomId?'selected':'')+(r.archived?' is-archived':'')+'" data-mas="open-room" data-id="'+h(r.id)+'"><span class="mas-room-title"><span class="mas-room-ico" aria-hidden="true">'+masIcon('room')+'</span><strong>'+h(r.name)+(r.archived?' <em>'+tr('已归档','Archived')+'</em>':'')+'</strong></span><span>'+h(tr('群主：','Lead: ')+name(r.leadId))+'</span><small class="mas-room-meta"><span>'+r.members.length+' '+tr('位成员','members')+'</span>'+pBadge+'</small></button>';
  }).join('') : empty(emptyText);
}
function load(){
  clearError();
  var generation=++catalogGeneration;
  var qs='?lite=1&limit='+PAGE_SIZE+(roomId?'&roomId='+encodeURIComponent(roomId):'')+(includeArchived?'&includeArchived=1':'');
  return request(qs).then(function(res){
    if(generation!==catalogGeneration) return;
    var prevProviders=data.providers||[], prevHarnesses=data.harnesses||[];
    data.experts=res.experts||[];
    data.rooms=res.rooms||[];
    data.permissionModes=res.permissionModes||data.permissionModes||[];
    if(optionsLoaded){
      data.providers=prevProviders;
      data.harnesses=prevHarnesses;
    }
    if(res.projects&&res.projects.length) mergeProjects(res.projects,false);
    var vRooms=visibleRooms();
    if((!roomId || !vRooms.some(function(r){return r.id===roomId;}))){
      roomId=vRooms.length?vRooms[0].id:''; if(!roomId) detail=null;
      roomEpoch++; messageProjection=null;
    }
    saveRoomId(roomId);
    writeCache();
    if(tab==='experts'){
      render();
      ensureOptions(false).then(function(){ if(tab==='experts'&&el('mas-editor')) expertForm(editing||{}); }).catch(fail);
      return;
    }
    var listNode=el('mas-workspace')&&el('mas-conversation')?document.querySelector('.mas-room-list'):null;
    if(listNode && detail && detail.room && detail.room.id===roomId && el('mas-messages')){
      listNode.innerHTML=renderRoomListHtml();
      if(res.activeRoom && res.activeRoom.room && res.activeRoom.room.id===roomId){
        var tailMessages=res.activeRoom.messages||[], firstTail=tailMessages[0];
        if(cursor&&firstTail&&cursor<firstTail.seq) loadRoom(false);
        else applyRoomDetail(res.activeRoom,false,'after');
      }
      return;
    }
    render();
    if(res.activeRoom && res.activeRoom.room && res.activeRoom.room.id===roomId){
      applyRoomDetail(res.activeRoom,true,'tail');
    }else if(tab==='rooms'&&roomId){
      loadRoom(true);
    }
  }).catch(function(err){ if(generation===catalogGeneration) fail(err); });
}
function render(){
  syncTabButtons();
  var root=el('mas-workspace'); if(!root) return;
  if(tab==='experts'){ renderExperts(root); return; }
  lastInspectorSig='';
  root.innerHTML='<aside class="mas-sidebar"><div class="mas-section-head"><h3>'+tr('任务群聊','Task rooms')+'</h3><div class="mas-head-actions">'+iconBtn('toggle-archived','archive',includeArchived?tr('隐藏已归档','Hide archived'):tr('显示已归档','Show archived'),includeArchived?'class="btn sm mas-icon-btn is-active"':'')+iconBtn('new-room','plus',tr('新建任务群聊','New task room'))+'</div></div><div class="mas-room-list">'
    +renderRoomListHtml()
    +'</div></aside><main id="mas-conversation" class="mas-conversation">'+empty(tr('选择或创建群聊','Select or create a room'))+'</main><aside id="mas-inspector" class="mas-inspector">'+empty(tr('执行计划和审计证据将在这里展示','Plans and review evidence appear here'))+'</aside>';
  syncInspectorCollapse();
}
function renderExpertSidebarBody(){
  var body=el('mas-exp-sidebar-body'); if(!body) return;
  if(window.MasAvatars){ var f=document.activeElement&&document.activeElement.id==='mas-exp-search', p=f?document.activeElement.selectionStart:0; body.innerHTML=MasAvatars.renderSidebarHtml(data.experts,editing&&editing.id,expFilter,role); if(f){ var s=el('mas-exp-search'); if(s){ s.focus(); s.setSelectionRange(p,p); } } return; }
  body.innerHTML=data.experts.map(function(e){ return '<button type="button" class="mas-room'+(e.archived?' is-archived':'')+'" data-mas="edit-expert" data-id="'+h(e.id)+'"><strong>'+h(e.name)+(e.archived?' <em>'+tr('已归档','Archived')+'</em>':'')+'</strong><span>'+h(role(e.role)+' · '+e.backend+' · '+(e.permissionMode||'read-only'))+'</span><small>'+h(e.enabled!==false?e.capabilities.join(' / '):tr('已停用','Disabled'))+'</small></button>'; }).join('');
}
function renderExperts(root){
  root.innerHTML='<aside class="mas-sidebar"><div class="mas-section-head"><h3>'+tr('专家库','Expert library')+'</h3><div class="mas-head-actions">'+iconBtn('sync-harnesses','sync',tr('一键导入本机所有可用 CLI/Harness 为执行专家','Import all available local CLI/Harnesses'))+iconBtn('toggle-archived','archive',includeArchived?tr('隐藏已归档','Hide archived'):tr('显示已归档','Show archived'),includeArchived?'class="btn sm mas-icon-btn is-active"':'')+iconBtn('new-expert','plus',tr('新增专家或机器人','New expert or bot'))+'</div></div><div id="mas-exp-sidebar-body"></div></aside><main class="mas-editor" id="mas-editor"></main>';
  renderExpertSidebarBody(); expertForm(editing||{});
}
function permissionOptions(e){
  var value=e.permissionMode||(e.id?'read-only':'bypass');
  var modes=[
    ['bypass',tr('Bypass','Bypass'),tr('跳过 CLI 审批/沙箱 · 默认，危险','Skip CLI approvals/sandbox · default, dangerous')],
    ['read-write',tr('读写工作区','Read-write workspace'),tr('映射到当前客户端最高写入档','Maps to the client’s highest write tier')],
    ['read-only',tr('只读研究','Read-only research'),tr('最安全的分析与审查模式','Safest mode for analysis and review')],
    ['default',tr('客户端默认','Client default'),tr('沿用该 CLI/harness 的原始权限策略','Use the CLI/harness native policy')]
  ];
  var current=modes.find(function(x){ return x[0]===value; })||modes[0];
  return '<div class="mas-field mas-permission-field"><span class="mas-field-label">'+h(tr('执行权限','Execution permission'))+'</span>'
    +'<select id="mas-permission" class="mas-sr" tabindex="-1" aria-hidden="true">'
    +modes.map(function(x){ return option(x[0],x[1],x[0]===value); }).join('')+'</select>'
    +'<div class="mas-perm-segmented" role="radiogroup" aria-label="'+h(tr('执行权限','Execution permission'))+'">'
    +modes.map(function(x){
      var selected=x[0]===value;
      return '<button type="button" role="radio" class="mas-perm-choice'+(selected?' selected':'')+'" data-perm-choice="'+h(x[0])+'" data-label="'+h(x[1])+'" data-desc="'+h(x[2])+'" aria-checked="'+(selected?'true':'false')+'">'
        +'<span class="mas-perm-dot" aria-hidden="true"></span><span>'+h(x[1])+'</span></button>';
    }).join('')+'</div><div class="mas-perm-detail"><strong>'+h(current[1])+'</strong><span>'+h(current[2])+'</span></div></div>';
}
function syncPermissionChoices(value){
  var input=el('mas-permission'), selectedButton=null;
  if(input) input.value=value;
  document.querySelectorAll('[data-perm-choice]').forEach(function(btn){
    var selected=btn.dataset.permChoice===value;
    if(selected) selectedButton=btn;
    btn.classList.toggle('selected',selected);
    btn.setAttribute('aria-checked',selected?'true':'false');
  });
  var detail=document.querySelector('.mas-perm-detail');
  if(detail&&selectedButton){
    detail.querySelector('strong').textContent=selectedButton.dataset.label||'';
    detail.querySelector('span').textContent=selectedButton.dataset.desc||'';
  }
}
function expertForm(e){
  editing=e; attrSource='form'; avatarCtx={avatar:window.MasAvatars?MasAvatars.resolve(e):null,pickerOpen:false,pickerCat:'all',roleFn:role,editing:e,expFilter:expFilter,toast:toast,rerenderSidebar:renderExpertSidebarBody,openForm:expertForm}; renderExpertSidebarBody();
  var modelOptions=data.providers.map(function(p){ return [p.id,(p.name||p.id)+' / '+p.model]; });
  var harnessOptions=data.harnesses.map(function(x){ return [x.id,(x.label||x.id)+' · '+(x.kind||'cli')+(x.effectiveModel?' / '+x.effectiveModel:'')]; });
  if(!harnessOptions.length) harnessOptions=[['',tr('未检测到已安装 CLI/harness','No installed CLI/harness detected')]];
  var presetChips=[
    ['quant-reviewer','reviewer',tr('量化回测审计','Quant Backtest Auditor'),tr('设计一位量化回测防过拟合审计专家：严格审查成本后净期望、未来函数与数据泄漏、样本内外切分、Purged K-Fold/DSR 统计显著性、滑点与涨跌停可成交性，缺少实测复算证据必须 REJECT。','Design a quantitative backtest anti-overfitting auditor focusing on net expectancy after costs, look-ahead leakage, OOS validation, DSR, and execution realism.')],
    ['quant-worker','worker',tr('量化策略研究','Quant Researcher'),tr('设计一位量化策略研究专家：擅长因子挖掘、信号组合、门禁选股与成本敏感性分析，输出必须区分实测/日志/推断，附带明确样本区间与回测参数。','Design a quantitative strategy researcher focusing on factor research, cost sensitivity, and reproducible evidence.')],
    ['fullstack-code','worker',tr('全栈代码专家','Full-Stack Code Expert'),tr('设计一位全栈架构与代码评审专家：精通 Spring Boot 3.4 / Java 17 与 Vue 3，重点审查分层边界、并发锁、SQL 性能、XSS/注入安全、前后端契约与回归测试，所有结论必须附带精确文件路径与行号。','Design a full-stack Spring Boot + Vue 3 code expert focusing on architecture, concurrency, security, and exact file:line citations.')],
    ['arch-lead','lead',tr('技术主理人','Tech Lead'),tr('设计一位多 Agent 专家团主理人：擅长需求工程、消除关键歧义、按互不重叠范围拆解 DAG 任务、统筹异构专家意见并输出带证据等级的最终交付方案。','Design a multi-agent Tech Lead skilled at clarifying ambiguity, decomposing DAG tasks, and synthesizing verified deliverables.')],
    ['client-reviewer','reviewer',tr('甲方终验专家','Client Acceptance Reviewer'),tr('设计一位挑剔的甲方终验专家：从真实业务闭环、一线操作员决策可读性、交互五态（加载/空/错误/成功/禁用）与前后端体感性能出发打假，坚决驳回花拳绣腿与未闭环交付。','Design a strict client acceptance reviewer focusing on business closure, decision clarity, UI states, and perceived performance.')]
  ];
  var genBox='<details class="mas-prompt-gen"'+(e.id?'':' open')+'><summary><strong>'+h(tr('AI 一键生成专业领域提示词','AI Domain Prompt Generator'))+'</strong><span>'+h(tr('描述目标专家角色或点选预设，调用 API 自动生成专业提示词与能力标签','Describe the specialist or pick a preset to generate prompt & capabilities via API'))+'</span></summary>'
    +'<div class="mas-gen-presets">'+presetChips.map(function(p){ return '<button type="button" class="btn sm mas-preset-chip" data-mas="gen-preset" data-role="'+h(p[1])+'" data-req="'+h(p[3])+'">'+h(p[2])+'</button>'; }).join('')+'</div>'
    +'<div class="mas-gen-grid">'+select(tr('生成用 API 模型','Generator API model'),'mas-gen-provider',modelOptions.length?modelOptions:[['',tr('暂无已启用 API 模型','No enabled API model')]],e.providerId||((modelOptions[0]||[])[0]))
    +'<label class="mas-field mas-wide">'+h(tr('专家领域与职责需求','Domain & responsibility requirements'))+'<textarea id="mas-gen-req" rows="2" maxlength="4000" placeholder="'+h(tr('例如：量化回测防过拟合审计专家，重点核查未来函数、成本后净期望与样本外证据……','e.g., Quant backtest auditor focusing on leakage, net expectancy after cost, and OOS evidence…'))+'"></textarea></label></div>'
    +'<div class="mas-gen-foot">'+button('gen-prompt',tr('生成专业提示词','Generate prompt'),'id="mas-gen-btn" class="btn sm primary"')+'<small id="mas-gen-status" class="mas-field-note"></small></div></details>';
  el('mas-editor').innerHTML='<div class="mas-editor-head"><h3>'+tr(e.id?'编辑专家':'创建专家或机器人',e.id?'Edit expert':'Create expert or bot')+'</h3>'+infoTip(tr('API 凭据只在设置中保存；CLI/harness 只显示已安装且具备受控对话能力的客户端；模型按需探测；危险权限需逐次人工批准。','API credentials stay in Settings. Only installed chat-capable CLI/harness clients appear. Models probe on demand; dangerous permissions require per-call approval.'))+'</div>'
    +(window.MasAvatars?MasAvatars.renderHeroHtml(e,avatarCtx.avatar,avatarCtx.pickerOpen,avatarCtx.pickerCat,role):'')+genBox
    +'<form id="mas-expert-form" class="mas-form">'+field(tr('名称','Name'),'mas-name',e.name||'','text','required maxlength="60"')
    +select(tr('角色','Role'),'mas-role',[['lead',tr('主理人','Lead')],['worker',tr('执行专家','Worker')],['reviewer',tr('独立审计者','Reviewer')]],e.role||'worker')
    +select(tr('接入方式','Backend'),'mas-backend',[['api','API'],['cli','CLI'],['harness','Harness']],e.backend||'api')
    +select(tr('API 模型配置','API provider'),'mas-provider',modelOptions,e.providerId||((modelOptions[0]||[])[0]))
    +select('CLI / Harness','mas-harness',harnessOptions,e.harness||(harnessOptions[0]||[])[0])
    +permissionOptions(e)
    +'<label class="mas-field">'+h(tr('模型（智能探测）','Model (smart discovery)'))+'<select id="mas-model-choice"></select><input id="mas-model-custom" type="text" maxlength="160" hidden placeholder="'+h(tr('输入自定义模型 ID','Enter a custom model ID'))+'"><small id="mas-model-note" class="mas-field-note"></small></label>'
    +'<div class="mas-field">'+h(tr('能力标签（逗号分隔）','Capabilities (comma separated)'))+'<input id="mas-capabilities" type="text" value="'+h((e.capabilities||[]).join(', '))+'" required><div id="mas-cap-suggest-wrap" data-role="'+h(e.role||'worker')+'">'+(window.MasAvatars?MasAvatars.renderCapSuggestionsHtml(e.role||'worker'):'')+'</div></div>'
    +(window.MasAvatars?MasAvatars.renderTokenSectionHtml(e):field(tr('每次最大输出 token','Max output tokens per call'),'mas-output',e.maxOutputTokens||50000,'number','min="256" max="50000" required'))
    +'<label class="mas-field mas-wide"><span class="mas-prompt-meta"><strong>'+h(tr('角色提示词','Role prompt'))+'</strong><span id="mas-prompt-count">'+String((e.prompt||'').length)+' / 8000</span></span><textarea id="mas-prompt" required rows="7" maxlength="8000">'+h(e.prompt||'')+'</textarea></label>'
    +'<div class="mas-wide"><span class="mas-attr-title">'+h(tr('自定义属性（图形化，不得含凭据）','Custom attributes (visual editor, no credentials)'))+'</span><div id="mas-attr-editor" class="mas-attr-editor"></div><div class="mas-attr-actions">'+button('attr-add',tr('添加属性','Add attribute'))+'</div><details class="mas-attr-json"><summary>'+h(tr('高级：直接编辑 JSON','Advanced: edit JSON directly'))+'</summary><textarea id="mas-attributes" rows="5" maxlength="4000">'+h(JSON.stringify(e.attributes||{},null,2))+'</textarea><small>'+h(tr('JSON 修改会同步回图形化编辑器；保存前会校验格式。','JSON changes sync back to the visual editor and are validated before saving.'))+'</small></details><p id="mas-attr-error" class="mas-attr-error" hidden></p></div>'
    +'<label class="mas-check"><input type="checkbox" id="mas-enabled" '+(e.enabled!==false?'checked':'')+'>'+tr('启用此专家','Enable this expert')+'</label>'
    +'<div class="mas-wide mas-actions">'+button('save-expert',tr('保存专家','Save expert'),'class="btn primary"')+(e.id?button('archive-expert',e.archived?tr('恢复专家','Unarchive expert'):tr('归档专家','Archive expert'),'data-id="'+h(e.id)+'" data-archived="'+(e.archived?'0':'1')+'"'):'')+'</div></form>';
  renderAttrEditor(attrRowsFromObject(e.attributes||{}));
  renderBindings();
}
function generateExpertPrompt(){
  var req=el('mas-gen-req')?el('mas-gen-req').value.trim():'';
  if(!req) throw new Error(tr('请先填写专家领域与职责需求','Please enter domain & responsibility requirements'));
  var statusEl=el('mas-gen-status');
  var btn=el('mas-gen-btn');
  if(btn) btn.disabled=true;
  if(statusEl) statusEl.textContent=tr('正在调用 API 生成专业提示词…','Generating specialist prompt via API…');
  return request('/expert/generate-prompt',{
    providerId:el('mas-gen-provider')?el('mas-gen-provider').value:'',
    role:el('mas-role')?el('mas-role').value:'worker',
    name:el('mas-name')?el('mas-name').value.trim():'',
    requirement:req
  },180000).then(function(res){
    var g=res.generated||{};
    if(g.name&&el('mas-name')) el('mas-name').value=g.name;
    if(g.role&&el('mas-role')) el('mas-role').value=g.role;
    if(Array.isArray(g.capabilities)&&el('mas-capabilities')) el('mas-capabilities').value=g.capabilities.join(', ');
    if(g.prompt&&el('mas-prompt')) el('mas-prompt').value=g.prompt;
    if(g.attributes&&typeof g.attributes==='object'){ renderAttrEditor(attrRowsFromObject(g.attributes)); syncAttrJson(); }
    if(g.avatar) avatarCtx.avatar=g.avatar;
    if(window.MasAvatars) MasAvatars.syncLive(avatarCtx);
    if(btn) btn.disabled=false;
    if(statusEl) statusEl.textContent=tr('已生成，可微调后点击保存','Generated — review and save');
    toast(tr('专业提示词已生成','Specialist prompt generated'));
  }).catch(function(err){
    if(btn) btn.disabled=false;
    if(statusEl) statusEl.textContent='';
    throw err;
  });
}
function renderBindings(){
  if(!el('mas-backend')) return;
  var api=el('mas-backend').value==='api';
  el('mas-provider').disabled=!api;
  el('mas-harness').disabled=api;
  el('mas-permission').disabled=api;
  document.querySelectorAll('[data-perm-choice]').forEach(function(btn){ btn.disabled=api; });
  renderModelOptions();
  if(!api) loadExpertModels(el('mas-harness').value,false);
}
function loadExpertModels(harness,refresh){
  if(!harness||modelLoading[harness]) return;
  if(modelCache[harness]&&!refresh){ renderModelOptions(); return; }
  modelLoading[harness]=true; renderModelOptions();
  postBoard('harnesses/models',{harness:harness,cwd:'',refresh:!!refresh},20000).then(function(res){
    modelCache[harness]=res.ok&&res.body?res.body:{models:[],error:(res.body&&res.body.error)||tr('模型探测失败','Model discovery failed')};
  }).catch(function(err){ modelCache[harness]={models:[],error:String(err)}; }).finally(function(){
    delete modelLoading[harness];
    if(el('mas-harness')&&el('mas-harness').value===harness) renderModelOptions();
  });
}
function renderModelOptions(){
  var choice=el('mas-model-choice'); if(!choice) return;
  var custom=el('mas-model-custom'), note=el('mas-model-note'), backend=el('mas-backend').value;
  var touched=choice.dataset.touched==='1', selected=touched?choice.value:(editing&&editing.model||'');
  var values=[], source='', error='', harness=el('mas-harness')?el('mas-harness').value:'';
  if(backend==='api'){
    data.providers.forEach(function(p){ if(p.model&&values.indexOf(p.model)<0) values.push(p.model); });
    source=tr('API 默认沿用上方配置模型；此处仅用于覆盖。','API uses the provider model by default; this only overrides it.');
  }else{
    var rec=modelCache[harness];
    (rec&&rec.models||[]).forEach(function(m){ if(m&&m.id&&values.indexOf(m.id)<0) values.push(m.id); });
    error=rec&&(rec.error||rec.modelCatalogSource==='probeFailed')?(rec.error||tr('模型探测失败','Model discovery failed')):'';
    source=modelLoading[harness]?tr('正在探测该 CLI 可用模型…','Discovering models for this CLI…'):(error?error:(values.length?tr('已加载 ','Loaded ')+values.length+tr(' 个可用模型。',' models.'):tr('未探测到模型；可留空继承或选择自定义。','No models discovered; inherit or use a custom ID.')));
  }
  var isCustom=selected==='__custom'||(selected&&values.indexOf(selected)<0);
  var html='<option value="">'+h(tr('继承接入配置 / 客户端默认','Inherit connector / client default'))+'</option>'+values.map(function(x){return '<option value="'+h(x)+'">'+h(x)+'</option>';}).join('')+'<option value="__custom">'+h(tr('自定义模型 ID…','Custom model ID…'))+'</option>';
  choice.innerHTML=html;
  choice.value=isCustom?'__custom':selected;
  if(custom){ custom.hidden=!isCustom; custom.value=isCustom&&selected!=='__custom'?selected:(choice.value==='__custom'?custom.value:''); }
  if(note) note.textContent=source;
}
function selectedModel(){
  var choice=el('mas-model-choice'); if(!choice) return '';
  return choice.value==='__custom'?(el('mas-model-custom').value||'').trim():choice.value;
}
function attrType(value){
  if(typeof value==='boolean') return 'boolean';
  if(typeof value==='number') return 'number';
  if(typeof value==='string') return 'string';
  return 'json';
}
function attrRowsFromObject(attrs){
  return Object.keys(attrs||{}).map(function(key){ var value=attrs[key], type=attrType(value); return {key:key,type:type,value:type==='json'?JSON.stringify(value):String(value)}; });
}
function attrValueControl(row,index){
  if(row.type==='boolean') return '<select class="mas-attr-value"><option value="true"'+(row.value==='true'?' selected':'')+'>true</option><option value="false"'+(row.value==='false'?' selected':'')+'>false</option></select>';
  if(row.type==='json') return '<textarea class="mas-attr-value" rows="2" maxlength="1800" placeholder="{…}">'+h(row.value)+'</textarea>';
  return '<input class="mas-attr-value" type="text" maxlength="1800" value="'+h(row.value)+'" placeholder="'+(row.type==='number'?'123':tr('属性值','Value'))+'">';
}
function renderAttrEditor(rows){
  var root=el('mas-attr-editor'); if(!root) return;
  root.innerHTML=(rows||[]).map(function(row,index){ return '<div class="mas-attr-row" data-index="'+index+'"><input class="mas-attr-key" type="text" maxlength="80" value="'+h(row.key)+'" placeholder="'+h(tr('属性名','Key'))+'"><select class="mas-attr-type"><option value="string"'+(row.type==='string'?' selected':'')+'>'+tr('文本','Text')+'</option><option value="number"'+(row.type==='number'?' selected':'')+'>'+tr('数字','Number')+'</option><option value="boolean"'+(row.type==='boolean'?' selected':'')+'>'+tr('布尔','Boolean')+'</option><option value="json"'+(row.type==='json'?' selected':'')+'>JSON</option></select><div class="mas-attr-value-wrap">'+attrValueControl(row,index)+'</div>'+button('attr-remove',tr('删除','Remove'),'data-index="'+index+'"')+'</div>'; }).join('')||'<div class="mas-attr-empty">'+h(tr('暂无属性。可添加擅长框架、语气、输出格式、质量门槛等。','No attributes yet. Add frameworks, tone, output format or quality gates.'))+'</div>';
}
function collectAttrRows(){
  return Array.from(document.querySelectorAll('#mas-attr-editor .mas-attr-row')).map(function(row){ return {key:row.querySelector('.mas-attr-key').value.trim(),type:row.querySelector('.mas-attr-type').value,value:row.querySelector('.mas-attr-value').value}; });
}
function rowsToAttributes(rows,strict){
  if(rows.length>30) throw new Error(tr('属性最多 30 项','At most 30 attributes'));
  var out={};
  rows.forEach(function(row){
    if(!row.key&&!strict&&!row.value) return;
    if(!row.key) throw new Error(tr('属性名不能为空','Attribute key is required'));
    if(row.key==='__proto__'||row.key==='constructor'||row.key==='prototype') throw new Error(tr('属性名不安全','Unsafe attribute key'));
    if(Object.prototype.hasOwnProperty.call(out,row.key)) throw new Error(tr('属性名不能重复：','Duplicate attribute key: ')+row.key);
    if(row.type==='number'){
      var number=Number(row.value);
      if(!Number.isFinite(number)) throw new Error(row.key+tr(' 必须是有效数字',' must be a valid number'));
      out[row.key]=number;
    }else if(row.type==='boolean') out[row.key]=row.value==='true';
    else if(row.type==='json'){
      try{ out[row.key]=JSON.parse(row.value||'null'); }catch(err){ throw new Error(row.key+tr(' 的 JSON 无效',' has invalid JSON')); }
    }else out[row.key]=row.value;
  });
  return out;
}
function parseAttrJson(){
  var parsed=JSON.parse(el('mas-attributes').value||'{}');
  if(!parsed||typeof parsed!=='object'||Array.isArray(parsed)) throw new Error(tr('属性 JSON 必须是对象','Attributes JSON must be an object'));
  return parsed;
}
function collectAttributes(){
  return attrSource==='json'?parseAttrJson():rowsToAttributes(collectAttrRows(),true);
}
function syncAttrJson(){
  el('mas-attributes').value=JSON.stringify(rowsToAttributes(collectAttrRows(),false),null,2);
}
function showAttrError(message){
  var node=el('mas-attr-error'); if(!node) return;
  node.hidden=!message; node.textContent=message||'';
}
function saveExpert(){
  var form=el('mas-expert-form'); if(!form.reportValidity()) return Promise.resolve();
  var attrs; try{ attrs=collectAttributes(); }catch(e){ showAttrError(e.message||e); throw e; }
  return request('/expert',{id:editing.id||'',version:editing.version||0,name:el('mas-name').value,role:el('mas-role').value,
    backend:el('mas-backend').value,providerId:el('mas-provider').value,harness:el('mas-harness').value,model:selectedModel(),permissionMode:el('mas-permission').value,
    capabilities:el('mas-capabilities').value.split(/[,，]/).map(function(s){return s.trim();}).filter(Boolean),prompt:el('mas-prompt').value,
    attributes:attrs,avatar:avatarCtx.avatar||undefined,maxOutputTokens:Number(el('mas-output').value)||50000,maxTotalTokens:Number(el('mas-total-tokens')?el('mas-total-tokens').value:524288)||524288,enabled:el('mas-enabled').checked}).then(function(res){ editing=res.expert; load(); toast(tr('专家已保存','Expert saved')); });
}
function roomForm(room){
  room=room||{}; editing=room;
  var root=el('mas-conversation'), coverage=roleCoverage(), enabled=coverage.enabled;
  if(!root) return;
  var leadOptions=enabled.filter(function(e){return e.role==='lead';}).map(function(e){return [e.id,e.name];});
  var reviewerOptions=enabled.filter(function(e){return e.role==='reviewer';}).map(function(e){return [e.id,e.name];});
  if(!leadOptions.length) leadOptions=[['',tr('暂无已启用的主理人 — 请先到「专家与机器人」创建','No enabled lead — create one in Experts & bots first')]];
  if(!reviewerOptions.length) reviewerOptions=[['',tr('暂无已启用的审计者 — 请先到「专家与机器人」创建','No enabled reviewer — create one in Experts & bots first')]];
  var leadId=room.leadId||(leadOptions[0]||[])[0]||'';
  var reviewerId=room.reviewerId||(reviewerOptions[0]||[])[0]||'';
  var checkedSet={};
  if(room.id){
    (room.members||[]).forEach(function(id){ checkedSet[id]=true; });
  }else{
    if(leadId) checkedSet[leadId]=true;
    if(reviewerId) checkedSet[reviewerId]=true;
    enabled.forEach(function(e){ if(e.role==='worker') checkedSet[e.id]=true; });
  }
  var missingNote=coverage.missing.length?'<p class="mas-note mas-wide">'+h(tr('当前还缺：','Missing: '))+h(coverage.missing.join(tr('、',', ')))+h(tr('。建群至少需要主理人、执行专家和独立审计者各一位。','. A room needs at least one lead, one worker and one reviewer.'))+' '+button('experts',tr('去创建专家','Create experts'))+'</p>':'';
  var gp=activeGlobalProj(), boundProj=gp||(room.projectId||'');
  var projectOptions=projectOptionPairs(boundProj);
  var providerOptions=(data.providers||[]).map(function(p){ return [p.id,(p.name||p.id)+' / '+p.model]; });
  var leadExpert=expertById(leadId);
  var defaultGenProvider=(leadExpert&&leadExpert.backend==='api'&&leadExpert.providerId&&providerOptions.some(function(p){return p[0]===leadExpert.providerId;}))?leadExpert.providerId:((providerOptions[0]||[])[0]||'');
  var roomPresets=[
    ['quant',tr('量化策略研究','Quant Research'),tr('量化策略与回测研究群：强制以成本后净期望为核心目标，严查未来函数/数据泄漏、样本外稳健性、滑点与涨跌停可成交性；缺少可复算脚本与实测数据时不得放行。','Quant strategy research room: enforce net expectancy after cost, check look-ahead leakage, OOS robustness, slippage and tradability; reject without reproducible evidence.')],
    ['code',tr('全栈代码评审','Full-Stack Code Review'),tr('全栈工程与代码评审群：强制分层边界（Controller→Service→Repository）、并发锁与事务安全、前后端契约一致、精确文件:行号引用，以及单测/回归命令实测。','Full-stack engineering review room: enforce layered boundaries, concurrency safety, API contract consistency, exact file:line citations, and real test runs.')],
    ['client',tr('甲方终验打假','Client Acceptance'),tr('甲方终验与业务打假群：从真实业务闭环、一线操作员决策可读性、页面五态（加载/空/错误/成功/禁用）与体感性能出发，坚决驳回花拳绣腿与未闭环方案。','Strict client acceptance room: verify business closure, operator readability, 5 UI states, and perceived performance; reject cosmetic-only deliverables.')],
    ['research',tr('深度调研决策','Deep Research & Decision'),tr('深度调研与架构决策群：先做需求工程消除关键歧义，多专家分角度取证交叉验证，结论必须标注证据等级（实测/日志/推断/猜测）并显式列出未验证假设与剩余风险。','Deep research & decision room: clarify ambiguity first, cross-verify across specialists, grade all evidence levels, and disclose unverified assumptions and risks.')]
  ];
  var roomGenBox='<details class="mas-prompt-gen mas-wide"'+(room.instructions?'':' open')+'><summary><strong>'+h(tr('AI 一键生成调度约束与任务标准','AI Constraints Generator'))+'</strong><span>'+h(tr('结合群成员角色、绑定项目与场景重点，调用 API 自动生成可直接落地的群约束','Generate actionable scheduling constraints via API from room members, project & requirements'))+'</span></summary>'
    +'<div class="mas-gen-presets">'+roomPresets.map(function(p){ return '<button type="button" class="btn sm mas-preset-chip" data-mas="room-gen-preset" data-req="'+h(p[2])+'">'+h(p[1])+'</button>'; }).join('')+'</div>'
    +'<div class="mas-gen-grid">'+select(tr('生成用 API 模型','Generator API model'),'mas-room-gen-provider',providerOptions.length?providerOptions:[['',tr('暂无已启用 API 模型','No enabled API model')]],defaultGenProvider)
    +'<label class="mas-field mas-wide">'+h(tr('约束重点与业务场景（可留空，默认结合群名与所选成员自动生成）','Constraint focus & scenario (optional — auto-inferred from room & members)'))+'<textarea id="mas-room-gen-req" rows="2" maxlength="4000" placeholder="'+h(tr('例如：重点控制量化过拟合、禁止主理人/审计者自审、所有结论必须附带代码行号或实测命令…','e.g., Focus on anti-overfitting, forbid self-review, require file:line or command evidence…'))+'"></textarea></label></div>'
    +'<div class="mas-gen-foot">'+button('gen-room-instructions',tr('API 生成约束','Generate constraints via API'),'id="mas-room-gen-btn" class="btn sm primary"')+'<small id="mas-room-gen-status" class="mas-field-note"></small></div></details>';
  root.innerHTML='<div class="mas-room-editor"><h3>'+tr(room.id?'编辑群聊':'创建任务群聊',room.id?'Edit room':'Create task room')+'</h3><form id="mas-room-form" class="mas-form">'
    +missingNote
    +field(tr('群名称','Room name'),'mas-room-name',room.name||'','text','required maxlength="80"')
    +'<div class="mas-project-field">'+select(tr('绑定项目文件夹','Bound project folder'),'mas-project',projectOptions,boundProj,gp?'disabled data-global-locked="1" title="'+h(gpLockTitle(gp))+'"':'')+button('project-browse',tr('选择文件夹','Choose folder'),(gp?'disabled data-global-locked="1" title="'+h(gpLockTitle(gp))+'"':'title="'+h(tr('绑定后，CLI 专家在该项目目录执行，群内任务使用项目上下文。','CLI specialists work from this folder and share its project context.'))+'"'))+'<small id="mas-project-path-preview" class="mas-field-note">'+h(projectPathNote(boundProj))+'</small></div>'
    +select(tr('群主 / 超级主理人','Room lead'),'mas-lead',leadOptions,leadId,'required')
    +select(tr('独立审计者','Independent reviewer'),'mas-reviewer',reviewerOptions,reviewerId,'required')
    +'<fieldset class="mas-wide"><legend class="mas-legend-row"><span>'+tr('邀请专家（含主理人与审计者）','Invite members (including lead and reviewer)')+'</span>'+button('check-all-workers',tr('全选可用成员','Select all'),'title="'+h(tr('一键勾选全部已启用成员（含本机 Harness）','Select all enabled members'))+'"')+'</legend><div class="mas-members">'
    +enabled.map(function(e){return '<label class="mas-check"><input type="checkbox" name="mas-member" value="'+h(e.id)+'" '+(checkedSet[e.id]?'checked':'')+'>'+h(e.name)+' <span>'+h(role(e.role))+'</span></label>';}).join('')+'</div></fieldset>'
    +roomGenBox
    +area(tr('调度约束与任务标准','Scheduling constraints & acceptance policy'),'mas-instructions',room.instructions||'','rows="4" maxlength="4000"')
    +'<details class="mas-wide mas-advanced"><summary>'+h(tr('高级调度与预算参数（通常保持默认即可）','Advanced scheduling & budget settings (defaults work well)'))+'</summary><div class="mas-advanced-grid">'
    +field(tr('保守 token 总预算','Conservative total token budget'),'mas-budget',room.tokenBudget||524288,'number','min="10000" max="2097152" required')
    +field(tr('累计执行时间上限（秒）','Active time limit (seconds)'),'mas-timeout',room.timeoutSec||900,'number','min="60" max="3600" required')
    +field(tr('计划任务上限','Maximum plan tasks'),'mas-task-limit',room.maxTasks||6,'number','min="1" max="8" required')
    +field(tr('成员互问(@)上限','Peer @ Q&A limit'),'mas-peer-limit',room.maxPeerExchanges!=null?room.maxPeerExchanges:4,'number','min="0" max="8" required')
    +field(tr('自动返工上限','Max repair rounds'),'mas-repair-limit',room.maxRepairRounds||1,'number','min="1" max="3" required')
    +'</div></details>'
    +'<div class="mas-wide mas-actions">'+button('save-room',tr('保存群聊','Save room'),'class="btn primary"')+(room.id?button('archive-room',room.archived?tr('恢复群聊','Unarchive room'):tr('归档群聊','Archive room'),'data-id="'+h(room.id)+'" data-archived="'+(room.archived?'0':'1')+'"'):'')+button('close-room-form',tr('取消编辑','Cancel editing'))+'</div></form></div>';
}
function generateRoomInstructions(){
  var btn=el('mas-room-gen-btn'), statusEl=el('mas-room-gen-status');
  var members=Array.from(document.querySelectorAll('input[name="mas-member"]:checked')).map(function(n){return n.value;});
  var roomName=el('mas-room-name')?el('mas-room-name').value.trim():'';
  var req=el('mas-room-gen-req')?el('mas-room-gen-req').value.trim():'';
  var existing=el('mas-instructions')?el('mas-instructions').value.trim():'';
  if(!req&&!roomName&&!existing&&!members.length) throw new Error(tr('请先填写群名称、选择群成员或输入约束重点','Enter a room name, select members, or describe constraint focus first'));
  if(btn) btn.disabled=true;
  if(statusEl) statusEl.textContent=tr('正在调用 API 生成调度约束…','Generating scheduling constraints via API…');
  return request('/room/generate-instructions',{
    mode:'room',
    providerId:el('mas-room-gen-provider')?el('mas-room-gen-provider').value:'',
    roomId:(editing&&editing.id)||'',
    roomName:roomName,
    projectId:el('mas-project')?el('mas-project').value:'',
    leadId:el('mas-lead')?el('mas-lead').value:'',
    memberIds:members,
    existing:existing,
    requirement:req
  },180000).then(function(res){
    var g=res.generated||{};
    if(g.instructions&&el('mas-instructions')) el('mas-instructions').value=g.instructions;
    if(g.suggestedRoomName&&el('mas-room-name')&&!el('mas-room-name').value.trim()) el('mas-room-name').value=g.suggestedRoomName;
    if(btn) btn.disabled=false;
    if(statusEl) statusEl.textContent=tr('已生成，可微调后点击保存群聊','Generated — review and save room');
    toast(tr('调度约束已生成','Scheduling constraints generated'));
  }).catch(function(err){
    if(btn) btn.disabled=false;
    if(statusEl) statusEl.textContent='';
    throw err;
  });
}
function saveRoom(){
  if(!el('mas-room-form').reportValidity()) return Promise.resolve();
  return request('/room',{id:editing.id||'',version:editing.version||0,name:el('mas-room-name').value,
    members:Array.from(document.querySelectorAll('input[name="mas-member"]:checked')).map(function(n){return n.value;}),
    leadId:el('mas-lead').value,reviewerId:el('mas-reviewer').value,projectId:activeGlobalProj()||el('mas-project').value,instructions:el('mas-instructions').value,
    tokenBudget:Number(el('mas-budget').value),timeoutSec:Number(el('mas-timeout').value),maxTasks:Number(el('mas-task-limit').value),
    maxPeerExchanges:Number(el('mas-peer-limit').value),maxRepairRounds:Number(el('mas-repair-limit').value),continuousMode:true
  }).then(function(res){
    roomEpoch++; editing=null; roomId=res.room.id; cursor=0; messages=[]; detail=null;
    messageProjection=null; lastInspectorSig=''; lastMessagesSig='';
    load(); toast(tr('群聊已保存','Room saved'));
  });
}
function browseProject(bindImmediately){
  if(typeof openFolderPicker!=='function') throw new Error(tr('文件夹选择器不可用','Folder picker is unavailable'));
  openFolderPicker('',{mode:'project',onPick:function(path){
    var label=path.split(/[\\/]/).filter(Boolean).pop()||path;
    postBoard('projects/import',{path:path,label:label,actor:operator()}).then(function(res){
      var body=res.body||{};
      if(!res.ok||!body.ok||!body.project) throw new Error(body.error||tr('无法导入项目','Could not import project'));
      var project=body.project;
      mergeProjects([project],false);
      if(typeof refreshHub==='function') refreshHub(false);
      if(typeof refreshCore==='function') refreshCore(true);
      if(bindImmediately){
        quickBindProject(project.key);
        return;
      }
      var selectNode=el('mas-project');
      if(selectNode){
        selectNode.innerHTML=projectOptionsHtml(project.key);
        selectNode.value=project.key;
        var pNote=el('mas-project-path-preview');
        if(pNote) pNote.textContent=projectPathNote(project.key);
      }
      toast(tr('已导入项目文件夹，保存群聊后生效','Project folder imported — save room to apply'));
    }).catch(fail);
  }});
}
function applyRoomDetail(res,reset,mode){
  if(!res||!res.room) return;
  if(res.boundProject&&res.boundProject.key) mergeProjects([res.boundProject],false);
  if(reset){cursor=0;oldestSeq=0;hasMoreOlder=false;messages=[];lastInspectorSig='';lastMessagesSig='';selectedRunId='';selectedRunDetail=null;runsList=[];runsHasMore=false;runsOffset=0;messageProjection=null;}
  if(mode!=='older') detail=res;
  var incoming=res.messages||[];
  if(mode==='older'){
    var existing={}; messages.forEach(function(m){existing[m.seq]=true;});
    var prepend=incoming.filter(function(m){return !existing[m.seq];});
    messages=prepend.concat(messages);
    if(messages.length){
      oldestSeq=messages[0].seq;
      cursor=Math.max(cursor,messages[messages.length-1].seq);
    }
    hasMoreOlder=!!res.hasMore;
  }else{
    incoming.forEach(function(m){
      if(m.seq>cursor){messages.push(m);cursor=m.seq;}
      if(!oldestSeq||m.seq<oldestSeq) oldestSeq=m.seq;
    });
    if(reset) hasMoreOlder=!!res.hasMore;
  }
  if(mode!=='older'){
    if(!selectedRunId || reset){
      runsList=(res.runs||[]).slice();
      runsHasMore=!!res.runsHasMore;
      runsOffset=runsList.length;
    }else if(res.runs && res.runs.length && runsList.length){
      if(runsList[0]&&runsList[0].id===res.runs[0].id) runsList[0]=res.runs[0];
      else if(!runsList.some(function(x){return x.id===res.runs[0].id;})) runsList.unshift(res.runs[0]);
    }
  }
  if(reset) hydrateStickyMentions(res.room,messages);
  if(reset) conversation();
  var more=el('mas-more'); if(more) more.hidden=!hasMoreOlder;
  renderMessages(mode==='older'?'older':(reset?'reset':'append'));
  inspector();
  renderMentionSelection();
  updateComposerBar();
  syncMemoryPill();
}
function loadRoom(reset){
  if(!roomId||tab!=='rooms') return Promise.resolve();
  var requested=roomId, epoch=roomEpoch, kind=reset?'reset':'after', requestKey=requested+'|'+kind+'|'+epoch;
  if(roomRequests[requestKey]||(!reset&&roomRequests[requested+'|reset|'+epoch])) return Promise.resolve();
  if(reset) roomStreamVersion++;
  var stream=roomStreamVersion;
  roomRequests[requestKey]=true;
  var qs='/room?id='+encodeURIComponent(requested)+(reset?'&tail=1&limit='+PAGE_SIZE:'&after='+cursor)+(includeArchived?'&includeArchived=1':'');
  return request(qs).then(function(res){
    if(requested!==roomId||epoch!==roomEpoch||stream!==roomStreamVersion) return;
    applyRoomDetail(res,reset,reset?'tail':'after');
  }).catch(function(err){
    if(requested===roomId&&epoch===roomEpoch&&stream===roomStreamVersion) fail(err);
  }).finally(function(){delete roomRequests[requestKey];});
}
function loadOlderMessages(){
  if(!roomId||!oldestSeq||!hasMoreOlder) return Promise.resolve();
  var requested=roomId, epoch=roomEpoch, stream=roomStreamVersion, requestKey=requested+'|'+epoch;
  if(olderRequests[requestKey]) return Promise.resolve();
  olderRequests[requestKey]=true;
  var buttonNode=el('mas-more'), beforeSeq=oldestSeq;
  if(buttonNode) buttonNode.disabled=true;
  return request('/room?id='+encodeURIComponent(requested)+'&before='+beforeSeq+'&limit='+PAGE_SIZE+(includeArchived?'&includeArchived=1':'')).then(function(res){
    if(requested!==roomId||epoch!==roomEpoch||stream!==roomStreamVersion) return;
    applyRoomDetail(res,false,'older');
  }).catch(function(err){
    if(requested===roomId&&epoch===roomEpoch&&stream===roomStreamVersion) fail(err);
  }).finally(function(){
    delete olderRequests[requestKey];
    if(buttonNode&&buttonNode.isConnected&&requested===roomId&&epoch===roomEpoch&&stream===roomStreamVersion) buttonNode.disabled=false;
  });
}
function loadMoreRuns(){
  if(!roomId||!runsHasMore) return Promise.resolve();
  return request('/runs?roomId='+encodeURIComponent(roomId)+'&offset='+runsOffset+'&limit=20'+(includeArchived?'&includeArchived=1':'')).then(function(res){
    var items=res.items||[];
    var seen={}; runsList.forEach(function(r){seen[r.id]=true;});
    items.forEach(function(r){if(!seen[r.id])runsList.push(r);});
    runsOffset+=items.length;
    runsHasMore=!!res.hasMore;
    lastInspectorSig='';
    inspector();
  });
}
function selectHistoryRun(runId){
  if(!runId){selectedRunId='';selectedRunDetail=null;lastInspectorSig='';inspector();return Promise.resolve();}
  if(detail&&detail.runs&&detail.runs[0]&&detail.runs[0].id===runId){
    selectedRunId='';selectedRunDetail=null;lastInspectorSig='';inspector();return Promise.resolve();
  }
  return request('/run?id='+encodeURIComponent(runId)).then(function(res){
    selectedRunId=runId;
    selectedRunDetail=res.run||null;
    lastInspectorSig='';
    inspector();
  });
}
function archiveItem(kind,id,archived){
  return request('/archive',{kind:kind,id:id,archived:archived}).then(function(){
    if(kind==='room'&&archived&&roomId===id){roomId='';detail=null;saveRoomId('');roomEpoch++;messageProjection=null;}
    if(kind==='expert'&&archived&&editing&&editing.id===id){editing=null;}
    if(kind==='run'&&selectedRunId===id){selectedRunId='';selectedRunDetail=null;}
    toast(archived?tr('已归档','Archived'):tr('已恢复','Unarchived'));
    return load();
  });
}
function memoryPillLabel(){
  var mem=(detail&&detail.memory)||{};
  var count=(mem.coreFacts?mem.coreFacts.length:0)+(mem.decisions?mem.decisions.length:0);
  return count>0?String(count):'';
}
function memoryPillTitle(){
  var mem=(detail&&detail.memory)||{}, comp=(detail&&detail.compressor)||{};
  var count=(mem.coreFacts?mem.coreFacts.length:0)+(mem.decisions?mem.decisions.length:0);
  var model=mem.compressionModel||comp.model||'structural';
  return tr('群聊长期记忆引擎','Long-term room memory')+' · '+model+(count>0?' · '+count+tr(' 条',' items'):'');
}
function syncMemoryPill(){
  var pill=el('mas-mem-pill');
  if(!pill) return;
  var lbl=memoryPillLabel();
  pill.innerHTML='<span class="mas-btn-ico" aria-hidden="true">'+masIcon('brain')+'</span>'+(lbl?'<span class="mas-mem-count">'+h(lbl)+'</span>':'');
  pill.title=memoryPillTitle();
}
function renderRichBubbleText(body){
  var raw=String(body||'');
  var html=(typeof cgRenderMarkdown==='function')?cgRenderMarkdown(raw,false):h(raw);
  if(!detail) return html;
  var roster=mentionRoster().slice().sort(function(a,b){return b.name.length-a.name.length;});
  if(!roster.length) return html;
  var parts=html.split(/(<[^>]+>)/g), inCode=0;
  return parts.map(function(part){
    if(!part) return '';
    if(part.charAt(0)==='<'){
      if(/^<(?:code|pre)\b/i.test(part)) inCode++;
      else if(/^<\/(?:code|pre)>/i.test(part)) inCode=Math.max(0,inCode-1);
      return part;
    }
    if(inCode>0||part.indexOf('@')<0) return part;
    var out=part;
    roster.forEach(function(exp){
      var token='@'+h(exp.name);
      if(out.indexOf(token)<0) return;
      out=out.split(token).join('<button type="button" class="mas-at-chip" data-mas="mention-quick" data-id="'+h(exp.id)+'" title="'+h(tr('点击 @ '+exp.name,'Click to @ '+exp.name))+'">'+token+'</button>');
    });
    return out;
  }).join('');
}
function updateRunTimerPill(){
  var pill=el('mas-run-timer'); if(!pill||!detail) return;
  var r=detail.runs&&detail.runs[0];
  if(!r){ pill.hidden=true; return; }
  var running=['queued','running','awaiting_approval'].indexOf(r.status)>=0;
  var totalSec=computeRunThinkingSec(r);
  if(running){
    var sinceMs=Math.round(((r.turnStartedAt||r.createdAt)||Date.now()/1000)*1000);
    var baseSec=Math.max(0,Number(r.activeSeconds)||0);
    var liveSec=baseSec+Math.max(0,(Date.now()-sinceMs)/1000);
    pill.hidden=false;
    pill.className='mas-run-timer is-live';
    pill.innerHTML='<span class="mas-status-dot" aria-hidden="true"></span><span data-live-since="'+sinceMs+'" data-live-base="'+baseSec.toFixed(1)+'" data-live-prefix="'+h(tr('思考中 ','Thinking '))+'">'+h(tr('思考中 ','Thinking ')+formatDuration(liveSec))+'</span>';
    return;
  }
  if(totalSec>0){
    var callsCount=Object.keys(r.calls||{}).length;
    pill.hidden=false;
    pill.className='mas-run-timer';
    pill.title=tr('累计思考耗时（含各专家与主理人调用）：','Total thinking time across calls: ')+formatDuration(totalSec)+(callsCount?' · '+callsCount+tr(' 次调用',' calls'):'');
    pill.innerHTML='<span class="mas-btn-ico" aria-hidden="true">'+masIcon('clock')+'</span><span>'+h(tr('总体思考 ','Total ')+formatDuration(totalSec))+'</span>';
    return;
  }
  pill.hidden=true;
}
function updateComposerBar(){
  var bar=el('mas-continue-bar'), failBar=el('mas-failed-bar'), stopBtn=el('mas-stop-btn');
  if(!detail) return;
  var run=(detail.runs||[])[0], acc=!!(run&&run.status==='awaiting_acceptance');
  var isFailed=!!(run&&(run.status==='failed'||run.status==='interrupted'));
  var isRunning=!!(run&&['queued','running','awaiting_approval'].indexOf(run.status)>=0);
  if(bar) bar.hidden=!acc;
  if(failBar){
    failBar.hidden=!isFailed;
    var errSpan=failBar.querySelector('.mas-failed-msg');
    if(errSpan&&isFailed) errSpan.textContent=tr('上轮执行失败：','Last run failed: ')+shortText(run.error||tr('任务中断','Interrupted'),84);
    if(window.masCtxSyncTimeoutBtn) masCtxSyncTimeoutBtn(failBar,isFailed?run:null);
  }
  if(stopBtn) stopBtn.hidden=!isRunning;
  var btn=el('mas-send');
  if(btn){
    var sendTitle=run&&run.status==='awaiting_user'?tr('发送回复 (Ctrl+Enter)','Send reply (Ctrl+Enter)'):(acc?tr('继续下轮并自动结清上轮 (Ctrl+Enter)','Next turn & auto-accept (Ctrl+Enter)'):tr('发布任务 (Ctrl+Enter)','Publish task (Ctrl+Enter)'));
    btn.title=sendTitle;
    btn.setAttribute('aria-label',sendTitle);
  }
  var tip=el('mas-compose-tip');
  if(tip){
    var tipText=run&&run.status==='awaiting_user'
      ?tr('可直接回复群主，也可 @ 一位或多位专家先补充证据；结果交回群主判断，审计仍保持独立。','Reply to the lead or @ specialists for evidence. Their results return to the lead; review stays independent.')
      :tr('不提及成员时由群主智能调度；专家间支持主动 @ 互问核验；多轮对话自动压缩沉淀记忆。（Ctrl+Enter 发送）','Auto-routed by lead; specialists can @ each other proactively; memory distills across turns. (Ctrl+Enter to send)');
    tip.title=tipText;
    tip.setAttribute('aria-label',tipText);
  }
  updateRunTimerPill();
}
function compressRoomMemory(){
  if(!roomId) return Promise.resolve();
  return request('/memory/compress',{roomId:roomId,compressionConfig:gatewayCompressionConfig()},120000).then(function(res){
    var r=res.result||{};
    if(detail){ detail.memory=r.memory||detail.memory; detail.compressor=r.compressor||detail.compressor; }
    syncMemoryPill();
    lastInspectorSig=''; inspector();
    toast(tr('已完成群聊记忆压缩提炼','Room memory compressed'));
    return loadRoom(false);
  });
}
function openMemoryModal(){
  if(!roomId) return Promise.resolve();
  return request('/memory?roomId='+encodeURIComponent(roomId)).then(function(res){
    var mem=res.memory||{}, comp=res.compressor||{}, fid=mem.fidelity||{};
    var listHtml=function(arr,emptyLabel){
      return (arr&&arr.length)?'<ul class="mas-mem-list">'+arr.map(function(x){return '<li>'+h(x)+'</li>';}).join('')+'</ul>':'<p class="mas-note">'+h(emptyLabel)+'</p>';
    };
    var body='<div class="mas-mem-modal">'
      +'<div class="mas-mem-meta"><span>'+h(tr('压缩模型：','Compressor: ')+(mem.compressionModel||comp.model||'structural'))+' ('+h(mem.compressionBackend||comp.backend||'local')+')</span>'
      +(mem.rawChars?'<span>'+h(mem.rawChars+'→'+mem.compressedChars+tr('字',' chars')+' (-'+mem.reductionPct+'%)')+'</span>':'')
      +(fid&&fid.status?'<span class="mas-fid-pill" data-fid="'+h(fid.status)+'">'+h(tr('保真度 ','Fidelity ')+fid.score+' ('+fid.status+')')+'</span>':'')
      +'</div>'
      +(mem.fallbackReason?'<p class="mas-note">'+h(tr('回退说明：','Fallback: ')+mem.fallbackReason)+'</p>':'')
      +'<h4>'+h(tr('核心共识摘要','Core summary'))+'</h4><div class="mas-mem-box">'+(mem.summary?h(mem.summary):h(tr('暂无提炼摘要，点击下方按钮立即提炼。','No summary yet. Click Compress now.')))+'</div>'
      +'<div class="mas-mem-cols"><div><h4>'+h(tr('已验证事实','Verified facts'))+'</h4>'+listHtml(mem.coreFacts,tr('暂无','None'))+'</div>'
      +'<div><h4>'+h(tr('已确认决策','Confirmed decisions'))+'</h4>'+listHtml(mem.decisions,tr('暂无','None'))+'</div></div>'
      +'<div class="mas-mem-cols"><div><h4>'+h(tr('未决问题','Open questions'))+'</h4>'+listHtml(mem.openQuestions,tr('暂无','None'))+'</div>'
      +'<div><h4>'+h(tr('剩余风险','Residual risks'))+'</h4>'+listHtml(mem.risks,tr('暂无','None'))+'</div></div>'
      +'<label class="mas-field mas-wide"><span class="mas-field-head"><span>'+h(tr('置顶硬约束 / 用户偏好（永不丢失）','Pinned constraints / user preferences (never dropped)'))+'</span><button type="button" class="btn sm" id="mas-mem-gen-pinned-btn">'+h(tr('AI 生成置顶约束','AI generate'))+'</button></span>'
      +'<textarea id="mas-mem-pinned" rows="3" maxlength="1500">'+h(mem.pinnedNotes||'')+'</textarea></label>'
      +'<div class="mas-actions"><button type="button" class="btn sm primary" id="mas-mem-compress-btn">'+h(tr('立即用压缩模型提炼','Distill with compressor'))+'</button>'
      +'<button type="button" class="btn sm" id="mas-mem-reset-btn">'+h(tr('清空重置记忆','Reset memory'))+'</button></div>'
      +'</div>';
    openModal(tr('长效群聊记忆引擎','Long-Term Room Memory Engine'),body,function(close){
      var pinned=el('mas-mem-pinned')?el('mas-mem-pinned').value:'';
      el('m-ok').disabled=true;
      request('/memory/update',{roomId:roomId,pinnedNotes:pinned}).then(function(r){
        if(detail&&r.result&&r.result.memory) detail.memory=r.result.memory;
        syncMemoryPill();
        lastInspectorSig=''; inspector();
        close(); toast(tr('已保存置顶记忆','Pinned memory saved'));
      }).catch(function(err){ fail(err); if(el('m-ok')) el('m-ok').disabled=false; });
      return false;
    },tr('保存置顶约束','Save pinned notes'));
    setTimeout(function(){
      var cmpBtn=el('mas-mem-compress-btn'), rstBtn=el('mas-mem-reset-btn'), genPinBtn=el('mas-mem-gen-pinned-btn');
      if(cmpBtn) cmpBtn.onclick=function(){
        cmpBtn.disabled=true; cmpBtn.textContent=tr('正在提炼…','Distilling…');
        compressRoomMemory().then(function(){ openMemoryModal(); }).catch(function(err){ cmpBtn.disabled=false; fail(err); });
      };
      if(genPinBtn) genPinBtn.onclick=function(){
        var curPinned=el('mas-mem-pinned')?el('mas-mem-pinned').value:'';
        genPinBtn.disabled=true; genPinBtn.textContent=tr('生成中…','Generating…');
        request('/room/generate-instructions',{mode:'pinned',roomId:roomId,existing:curPinned},180000).then(function(r){
          var g=r.generated||{};
          if(g.pinnedNotes&&el('mas-mem-pinned')) el('mas-mem-pinned').value=g.pinnedNotes;
          genPinBtn.disabled=false; genPinBtn.textContent=tr('AI 生成置顶约束','AI generate');
          toast(tr('置顶硬约束已生成','Pinned constraints generated'));
        }).catch(function(err){
          genPinBtn.disabled=false; genPinBtn.textContent=tr('AI 生成置顶约束','AI generate');
          fail(err);
        });
      };
      if(rstBtn) rstBtn.onclick=function(){
        rstBtn.disabled=true;
        request('/memory/update',{roomId:roomId,reset:true}).then(function(r){
          if(detail&&r.result&&r.result.memory) detail.memory=r.result.memory;
          syncMemoryPill();
          lastInspectorSig=''; inspector(); openMemoryModal();
        }).catch(function(err){ rstBtn.disabled=false; fail(err); });
      };
    },20);
  });
}
function conversation(){
  var room=detail.room, run=(detail.runs||[])[0], waiting=run&&run.status==='awaiting_user', acc=run&&run.status==='awaiting_acceptance';
  var memCount=memoryPillLabel();
  var gp=activeGlobalProj(), headProjectSelect='<select id="mas-head-project" class="cg-project-picker mas-head-project'+(room.projectId?' pinned':'')+'" aria-label="'+h(tr('绑定项目','Bind project'))+'" title="'+h(gp?gpLockTitle(gp):(room.projectId?projectPathNote(room.projectId):tr('快捷绑定本地项目（切换即生效）','Quick bind project (applies immediately)')))+'"'+((projectUpdating||gp)?' disabled':'')+(gp?' data-global-locked="1"':'')+'>'+projectOptionsHtml(room.projectId||'')+'</select>';
  var composeTipText=waiting
    ?tr('可直接回复群主，也可 @ 一位或多位专家先补充证据；结果交回群主判断，审计仍保持独立。','Reply to the lead or @ specialists for evidence. Their results return to the lead; review stays independent.')
    :tr('不提及成员时由群主智能调度；专家间支持主动 @ 互问核验；多轮对话自动压缩沉淀记忆。（Ctrl+Enter 发送）','Auto-routed by lead; specialists can @ each other proactively; memory distills across turns. (Ctrl+Enter to send)');
  el('mas-conversation').innerHTML='<div class="mas-chat-head"><div class="mas-chat-head-left"><span class="mas-chat-room-badge" aria-hidden="true">'+masIcon('rooms')+'</span><div><h3>'+h(room.name)+'</h3><p>'+h(tr('主理人：','Lead: ')+name(room.leadId)+' · '+tr('独立审计：','Reviewer: ')+name(room.reviewerId))+'</p></div></div><div class="mas-head-actions">'+headProjectSelect+'<span id="mas-run-timer" class="mas-run-timer" hidden></span><button type="button" class="btn sm mas-icon-btn mas-inspector-toggle" id="mas-inspector-toggle" data-mas="toggle-inspector" aria-controls="mas-inspector" aria-expanded="true" title="'+h(inspectorToggleLabel(inspectorCollapsed()))+'">'+inspectorToggleHtml(inspectorCollapsed())+'</button><button type="button" class="btn sm mas-mem-pill" id="mas-mem-pill" data-mas="open-memory" title="'+h(memoryPillTitle())+'"><span class="mas-btn-ico" aria-hidden="true">'+masIcon('brain')+'</span>'+(memCount?'<span class="mas-mem-count">'+h(memCount)+'</span>':'')+'</button>'+iconBtn('edit-room','sliders',tr('成员与约束设置','Members & policy settings'))+'</div></div>'
    +'<button class="btn sm mas-more-btn" type="button" data-mas="more-older" id="mas-more" hidden>'+tr('加载更早历史消息','Load older messages')+'</button>'
    +'<div id="mas-messages" class="mas-messages" role="log" aria-label="'+tr('群聊记录','Room messages')+'"></div>'
    +'<nav id="mas-qnav" class="mas-qnav" aria-label="'+h(tr('问题导航','Question navigator'))+'" hidden></nav>'
    +'<button type="button" id="mas-scroll-bottom" class="mas-scroll-bottom" data-mas="scroll-bottom" title="'+h(tr('回到底部','Jump to latest'))+'" aria-label="'+h(tr('回到底部','Jump to latest'))+'" hidden>'+masIcon('arrowDown')+'</button>'
    +'<div id="mas-continue-bar" class="mas-continue-bar" '+(acc?'':'hidden')+'><span>'+h(tr('上一轮已交付 · 发送消息将自动结清并开始下轮','Previous turn delivered · sending continues cleanly'))+'</span><div class="mas-continue-actions">'+button('accept',tr('✓ 验收','✓ Accept'))+iconBtn('compress-memory','brain',tr('提炼群聊记忆','Distill memory'))+'</div></div>'
    +'<div id="mas-failed-bar" class="mas-failed-bar" hidden><span class="mas-failed-msg"></span><div class="mas-continue-actions">'+button('resend-latest',tr('回退重发','Rollback & resend'),'class="btn sm primary"','resend')+button('resume-direct',tr('继续','Resume'))+iconBtn('cancel','stop',tr('取消任务','Cancel run'))+'</div></div>'
    +'<form class="mas-composer" id="mas-send-form"><div id="mas-attach-bar" class="cg-attach-bar mas-attach-bar" hidden></div><div class="mas-mention-bar"><button type="button" class="btn sm mas-mention-trigger mas-icon-btn" id="mas-mention-open" data-mas="mention-open" title="'+h(tr('选择 @ 专家或 @全体执行专家','Mention @ specialist or @All'))+'" aria-label="'+h(tr('选择 @ 专家','Mention specialist'))+'">'+masIcon('at')+'</button><button type="button" class="btn sm mas-mention-trigger" data-mas-ctx="open-picker" title="'+h(tr('引用 Harness 上下文或任务板任务','Cite Harness context or board task'))+'">'+h(tr('+ 引用上下文','+ Cite'))+'</button><div class="mas-mention-selection" id="mas-mention-selection" aria-live="polite"></div></div>'
    +'<div id="mas-mention-menu" class="mas-mention-menu" role="listbox" aria-label="'+tr('选择群成员','Choose room member')+'" hidden></div>'
    +'<label class="mas-sr" for="mas-composer">'+tr('任务要求','Task requirements')+'</label><textarea id="mas-composer" maxlength="12000" rows="2" aria-controls="mas-mention-menu" aria-expanded="false" aria-autocomplete="list" placeholder="'+(waiting?tr('回复主理人澄清问题；可补充约束、验收标准或反例（Ctrl+Enter 发送）…','Reply to the lead; add constraints or criteria (Ctrl+Enter)…'):tr('输入任务目标、数据来源、验收标准；输入 @ 选择专家（Ctrl+Enter 发送）…','Describe objective & criteria; type @ for specialists (Ctrl+Enter)…'))+'"></textarea>'
    +'<div class="mas-compose-foot"><span id="mas-compose-tip" class="mas-info-ico" tabindex="0" title="'+h(composeTipText)+'" aria-label="'+h(composeTipText)+'">'+masIcon('info')+'</span><div class="mas-compose-btns">'+iconBtn('stop-run','stop',tr('停止当前执行','Stop running task'),'id="mas-stop-btn" class="btn sm mas-icon-btn mas-stop-btn" hidden')+'<button type="button" class="btn sm mas-icon-send" data-mas="send" id="mas-send" title="'+h(tr('发布任务 (Ctrl+Enter)','Publish task (Ctrl+Enter)'))+'" aria-label="'+h(tr('发布任务','Publish task'))+'">'+masIcon('send')+'</button></div></div></form>';
  el('mas-send-form').onsubmit=function(e){e.preventDefault();};
  var msgBox=el('mas-messages');
  if(msgBox) msgBox.onscroll=function(){
    var dist=msgBox.scrollHeight-msgBox.scrollTop-msgBox.clientHeight;
    if(Date.now()>programmaticScrollUntil){
      if(dist>60) userScrolledUp=true;
      else if(dist<36) userScrolledUp=false;
    }
    syncScrollBottomBtn();
    syncQuestionNavActive();
  };
  renderMentionSelection();updateComposerBar();syncInspectorCollapse();
  if(window.masCtxOnConversationRendered) masCtxOnConversationRendered(roomId);
}
function messageOptions(m){
  if(!Array.isArray(m.options)||!m.options.length) return '';
  return '<div class="mas-options">'+m.options.map(function(o){ return '<button type="button" class="mas-option" data-mas="choose-option" data-text="'+h(o.label)+'"><strong>'+h(o.label)+'</strong>'+(o.description?'<span>'+h(o.description)+'</span>':'')+'</button>'; }).join('')+'</div>';
}
function shortText(s,n){
  s=String(s||'').replace(/\s+/g,' ').trim();
  return s.length>n?s.slice(0,n-1)+'…':s;
}
function senderTitle(m){
  return m.sender==='user'?tr('你','You'):m.sender==='system'?tr('调度器','Scheduler'):m.sender==='operator'?tr('人工验收','Human acceptance'):name(m.sender);
}
function stepTitle(step){
  var s=String(step||''), fixed={clarify:tr('需求澄清','Clarify'),'clarify-reply':tr('澄清回复','Clarification reply'),'lead-reply':tr('群主回复','Lead reply'),consult:tr('专家咨询','Expert consult'),dispatch:tr('调度派发','Dispatch'),plan:tr('任务拆解','Plan'),review:tr('独立审计','Review'),repair:tr('定向返工','Repair'),error:tr('错误','Error'),synthesize:tr('综合交付','Synthesis'),'peer-ask':tr('成员互问','Peer @ ask'),'peer-reply':tr('@回复','Peer reply'),'peer-refine':tr('吸收修订','Refined'),memory:tr('记忆提炼','Memory'),'auto-accept':tr('自动结清','Auto-accept')}[s];
  if(fixed) return fixed;
  // 带轮次/任务编号的步骤键给出可读标签，避免把 clarify-consult:1:2 这类内部键直接显示给用户。
  var cut=s.indexOf(':'), prefix=cut>=0?s.slice(0,cut):'';
  if(prefix==='clarify-consult') return tr('专家咨询 ','Expert consult ')+s.slice(cut+1);
  if(prefix==='task') return tr('执行任务 ','Task ')+s.slice(cut+1);
  if(prefix==='repair') return tr('定向返工 ','Repair ')+s.slice(cut+1);
  if(prefix==='review') return tr('复审 ','Re-review ')+s.slice(cut+1);
  return s;
}
function foldChevron(){
  return '<svg class="mas-chev" viewBox="0 0 12 12" aria-hidden="true"><path d="M4 2.2 8 6l-4 3.8"/></svg>';
}
function splitThoughtText(text){
  var body=String(text||''), thoughts=[];
  body=body.replace(/<(?:think|thinking|reasoning)>([\s\S]*?)<\/(?:think|thinking|reasoning)>/gi,function(match,inner){
    if(inner.trim()) thoughts.push(inner.trim());
    return '\n';
  });
  for(var round=0;round<3;round++){
    var match=body.match(/(^|\n)\s*(?:#{1,4}\s*)?(思考过程|推理过程|分析过程|Thinking Process|Thinking|Reasoning)\s*[:：]?\s*\n([\s\S]*?)(?=\n\s*(?:#{1,4}\s*)?(结论|答案|正式回答|结果|证据|建议|Final Answer|Final|Answer|Conclusion)\s*[:：]?\s*\n|$)/i);
    if(!match||!match[3]||match[3].trim().length<20) break;
    var stripped=(body.slice(0,match.index)+(match[1]||'')+body.slice(match.index+match[0].length)).trim();
    if(!stripped) break;
    thoughts.push(match[3].trim());
    body=stripped;
  }
  return {body:body.trim(),thoughts:thoughts};
}
function thoughtFoldHtml(text,key,seq,idx){
  var copyBtn=seq?'<button type="button" class="mas-thought-copy is-icon" data-mas="copy-thought" data-seq="'+h(seq)+'" data-idx="'+h(idx)+'" onclick="event.stopPropagation()" title="'+h(tr('复制思考过程','Copy thinking'))+'" aria-label="'+h(tr('复制思考过程','Copy thinking'))+'">'+masIcon('copy')+'</button>':'';
  return '<details class="mas-thought-fold" data-fold-key="'+h(key)+'"><summary><span class="mas-thought-ico" aria-hidden="true"><svg viewBox="0 0 16 16"><path d="M8 2.2 9.3 5.7 12.8 7 9.3 8.3 8 11.8 6.7 8.3 3.2 7 6.7 5.7z"/></svg></span><span class="mas-fold-label">'+h(tr('思考过程','Thinking'))+'</span><span class="mas-fold-preview">'+h(shortText(text,48))+'</span>'+copyBtn+foldChevron()+'</summary><div class="mas-thought-body">'+h(text)+'</div></details>';
}
function isProcessMessage(m){
  return m.sender==='system'&&m.step!=='error'&&(!!m.agentId||!!m.step||/^(开始|完成|Start|Done)\s/.test(String(m.text||'')));
}
function processEntryHtml(m){
  var label=m.step?stepTitle(m.step):'';
  var dur=m.durationSec>0?'<span class="mas-entry-dur">'+h(formatDuration(m.durationSec))+'</span>':'';
  return '<div class="mas-process-entry"><time>'+h(new Date(m.createdAt*1000).toLocaleTimeString())+'</time><div>'+(label||dur?'<div class="mas-process-entry-head">'+(label?'<strong>'+h(label)+'</strong>':'')+dur+'</div>':'')+'<p>'+h(m.text)+'</p></div></div>';
}
function processFoldHtml(items,agentKey){
  var latest=items[items.length-1]||{}, foldKey=(agentKey?'agent-':'process-')+items[0].seq;
  var dur=computeProcessDuration(items);
  var timePill=dur>0?'<span class="mas-time-pill">'+h(tr('思考 ','Thought ')+formatDuration(dur))+'</span>':'';
  return '<div class="mas-process-wrap"><details class="mas-process-fold" data-fold-key="'+h(foldKey)+'" data-lazy-process="1"><summary><span class="mas-process-ico" aria-hidden="true"><svg viewBox="0 0 16 16"><path d="M8.7 1.8 3.8 8.6h3.3l-1 5.6 5.1-7.2H7.8z"/></svg></span><span class="mas-fold-label">'+h(tr('执行过程','Process'))+'</span><span class="mas-process-count">'+items.length+h(tr(' 条',' events'))+'</span>'+timePill+'<span class="mas-fold-preview">'+h(shortText(latest.text,48))+'</span>'+foldChevron()+'</summary><div class="mas-process-body"></div></details></div>';
}
function agentProcessFoldHtml(items,extra){
  var latest=items[items.length-1]||{}, count=items.length+(extra||0);
  var dur=computeProcessDuration(items);
  var timePill=dur>0?'<span class="mas-time-pill">'+h(tr('思考 ','Thought ')+formatDuration(dur))+'</span>':'';
  return '<details class="mas-process-fold mas-agent-fold" data-fold-key="agent-'+h(items[0].seq)+'" data-lazy-process="1"><summary><span class="mas-process-ico" aria-hidden="true"><svg viewBox="0 0 16 16"><path d="M8.7 1.8 3.8 8.6h3.3l-1 5.6 5.1-7.2H7.8z"/></svg></span><span class="mas-fold-label">'+h(tr('思考与执行过程','Thinking & process'))+'</span><span class="mas-process-count">'+count+h(tr(' 条',' events'))+'</span>'+timePill+'<span class="mas-fold-preview">'+h(shortText(latest.text,38))+'</span>'+foldChevron()+'</summary><div class="mas-process-body"></div></details>';
}
function pendingBubbleHtml(agentId,items){
  var exp=expertById(agentId), who=exp?exp.name:name(agentId), roleKey=exp?exp.role:'worker', hue=expertHue(agentId);
  var latestRun=detail&&detail.runs&&detail.runs[0];
  var liveStart=(latestRun&&latestRun.inFlight&&latestRun.inFlight.at)||(items&&items[0]&&items[0].createdAt)||(Date.now()/1000);
  var sinceMs=Math.round(liveStart*1000), elapsed=Math.max(0,(Date.now()-sinceMs)/1000);
  var body=(items&&items.length?agentProcessFoldHtml(items):'')+'<div class="mas-bubble-text mas-pending">'+h(tr('正在执行，思考与工具调用会持续折叠在这里……','Running — thinking and tool calls fold here…'))+'</div>';
  return '<article class="mas-message mas-expert" data-role="'+h(roleKey)+'" data-hue="'+hue+'"><div class="mas-avatar" aria-hidden="true">'+avatarInnerHtml(exp,who,'expert')+'<span class="mas-avatar-dot"></span></div><div class="mas-msg-main"><header><strong>'+h(who)+'</strong>'+(exp?'<span class="mas-role-pill">'+h(role(exp.role))+'</span>':'')+'<span class="mas-step-pill">'+h(tr('执行中','Running'))+'</span><span class="mas-time-pill is-live" data-live-since="'+sinceMs+'" data-live-prefix="'+h(tr('已思考 ','Thinking '))+'">'+h(tr('已思考 ','Thinking ')+formatDuration(elapsed))+'</span></header><div class="mas-bubble">'+body+'</div></div></article>';
}
function actBtn(action,iconName,label,title,cls,attrs){
  return '<button type="button" class="mas-act-btn'+(cls?' '+cls:'')+'" data-mas="'+action+'" title="'+h(title||label)+'" aria-label="'+h(title||label)+'"'+(attrs?' '+attrs:'')+'>'+masIcon(iconName)+'<span>'+h(label)+'</span></button>';
}
function iconActBtn(action,iconName,title,cls,attrs){
  return '<button type="button" class="mas-act-btn is-icon'+(cls?' '+cls:'')+'" data-mas="'+action+'" title="'+h(title)+'" aria-label="'+h(title)+'"'+(attrs?' '+attrs:'')+'>'+masIcon(iconName)+'</button>';
}
function messageHtml(m,procEntries,ctx){
  ctx=ctx||{};
  var kind=m.sender==='user'?'user':m.sender==='operator'?'operator':m.sender==='system'?'system':'expert';
  var procCount=procEntries?procEntries.length:0;
  var lang=typeof state!=='undefined'?state.lang:'';
  var textLen=String(m.text||'').length;
  var ctxSig=[ctx.isEditing?1:0,ctx.isLastUserFailed?1:0,ctx.isLatestError?1:0,ctx.hasPrevUser?1:0].join(':');
  if(!procCount&&m._msgHtml&&m._msgLang===lang&&m._msgLen===textLen&&m._msgCtx===ctxSig) return m._msgHtml;
  var exp=kind==='expert'?expertById(m.sender):null;
  var who=senderTitle(m), step=m.step?stepTitle(m.step):'', stamp=new Date(m.createdAt*1000).toLocaleTimeString();
  var seqAttr='data-seq="'+h(m.seq)+'"';
  if(kind==='user'&&ctx.isEditing){
    var editHtml='<article class="mas-message mas-user"><div class="mas-avatar" aria-hidden="true">'+avatarInnerHtml(null,who,'user')+'</div><div class="mas-msg-main"><header><strong>'+h(who)+'</strong>'+(step?'<span class="mas-step-pill">'+h(step)+'</span>':'')+'<time>'+h(stamp)+'</time></header>'
      +'<div class="mas-edit-box"><textarea class="mas-edit-ta" id="mas-edit-ta" maxlength="12000">'+h(m.text||'')+'</textarea>'
      +'<div class="mas-edit-bar"><span class="mas-edit-hint">'+h(tr('将回退此消息之后的对话并重新发送（Ctrl+Enter 发送 · Esc 取消）','Rolls back later turns and resends (Ctrl+Enter · Esc)'))+'</span>'
      +'<div class="mas-edit-acts">'+actBtn('edit-cancel','stop',tr('取消','Cancel'),tr('取消编辑','Cancel'))+actBtn('edit-submit','resend',tr('回退并重发','Rollback & resend'),tr('回退并重新发送','Rollback & resend'),'primary',seqAttr)+'</div></div></div></div></article>';
    return editHtml;
  }
  var split=m._split||(m._split=splitThoughtText(m.text)), key='thought-'+(m.seq||0)+'-';
  var folds=split.thoughts.map(function(t,index){return thoughtFoldHtml(t,key+index,m.seq,index);}).join('');
  var proc=kind==='expert'&&procCount?agentProcessFoldHtml(procEntries,split.thoughts.length):'';
  var richBody=split.body?'<div class="mas-bubble-text mas-md">'+renderRichBubbleText(split.body)+'</div>':'';
  var peerTag='';
  if(m.step==='peer-ask'&&m.toAgentId) peerTag='<span class="mas-peer-pill">→ @'+h(name(m.toAgentId))+'</span>';
  else if(m.step==='peer-reply'&&m.replyToAgentId) peerTag='<span class="mas-peer-pill">↩ @'+h(name(m.replyToAgentId))+'</span>';
  var durSec=m.durationSec>0?Number(m.durationSec):(procCount?computeProcessDuration(procEntries):0);
  var durPill=(kind==='expert'&&durSec>0)?'<span class="mas-time-pill">'+h(tr('思考 ','Thought ')+formatDuration(durSec))+'</span>':'';
  var tokPill=(kind==='expert'&&m.usage&&m.usage.totalTokens>0)?'<span class="mas-tok-pill">'+h(formatTokens(m.usage.totalTokens)+' tok')+'</span>':'';
  var sentCtx=(kind==='user'&&window.masCtxSentCardHtml)?masCtxSentCardHtml(m):'';
  var content=sentCtx+proc+folds+richBody+messageOptions(m);
  var rolePill=exp?'<span class="mas-role-pill">'+h(role(exp.role))+'</span>':'';
  var atQuick=(exp&&exp.enabled!==false)?'<button type="button" class="mas-msg-at-btn" data-mas="mention-quick" data-id="'+h(exp.id)+'" title="'+h(tr('点击 @ '+exp.name,'Mention @'+exp.name))+'">@</button>':'';
  var head='<header><strong>'+h(who)+'</strong>'+rolePill+(step?'<span class="mas-step-pill">'+h(step)+'</span>':'')+peerTag+durPill+tokPill+atQuick+'<time>'+h(stamp)+'</time></header>';
  var foot='';
  if(kind==='user'){
    var statusBadge=ctx.isLastUserFailed?'<span class="mas-msg-status err">'+h(tr('未完成 · 可回退重发','Failed · rollback & resend'))+'</span>':'';
    foot='<div class="mas-msg-foot">'+statusBadge
      +iconActBtn('edit-msg','edit',tr('编辑并回退重发','Edit, rollback & resend'),'',seqAttr)
      +iconActBtn('resend-msg','resend',tr('回退到此消息并重发','Rollback & resend'),'',seqAttr)
      +iconActBtn('fill-input','toInput',tr('填入输入框','Put into input'),'',seqAttr)
      +iconActBtn('copy-msg','copy',tr('复制输入内容','Copy input'),'',seqAttr)
      +'</div>';
  }else if(kind==='expert'){
    foot='<div class="mas-msg-foot">'
      +iconActBtn('copy-msg','copy',tr('复制输出内容','Copy output'),'',seqAttr)
      +iconActBtn('fill-input','toInput',tr('引用到输入框','Insert into input'),'',seqAttr)
      +(ctx.hasPrevUser?iconActBtn('regen-msg','resend',tr('回退并重新生成','Rollback & regenerate'),'',seqAttr):'')
      +'</div>';
  }else if(kind==='system'&&m.step==='error'){
    foot='<div class="mas-msg-foot">'
      +(ctx.hasPrevUser?actBtn('regen-msg','resend',tr('回退重发','Rollback & resend'),tr('回退到上一条用户消息并重新发送','Rollback to previous user prompt & resend'),'primary',seqAttr):'')
      +(ctx.isLatestError?actBtn('resume-direct','send',tr('继续','Resume'),tr('保留已完成步骤并继续','Resume from checkpoint')):'')
      +iconActBtn('copy-msg','copy',tr('复制错误信息','Copy error'),'',seqAttr)
      +'</div>';
  }
  var out;
  if(kind==='system'){
    out='<article class="mas-message mas-system"><div class="mas-system-card'+(m.step==='error'?' is-error':'')+'">'+head+'<div class="mas-system-text">'+content+'</div>'+foot+'</div></article>';
  }else{
    var roleAttr=exp?' data-role="'+h(exp.role)+'" data-hue="'+expertHue(m.sender)+'"':'';
    var stepAttr=m.step?' data-step="'+h(m.step)+'"':'';
    out='<article class="mas-message mas-'+kind+'"'+roleAttr+stepAttr+'><div class="mas-avatar" aria-hidden="true">'+avatarInnerHtml(exp,who,kind)+(exp?'<span class="mas-avatar-dot"></span>':'')+'</div><div class="mas-msg-main">'+head+'<div class="mas-bubble">'+content+'</div>'+foot+'</div></article>';
  }
  if(!procCount){m._msgHtml=out;m._msgLang=lang;m._msgLen=textLen;m._msgCtx=ctxSig;}
  return out;
}
function newMessageProjection(root){
  return {root:root,room:roomId,lang:typeof state!=='undefined'?state.lang:'',processed:0,baseRows:[],agentOrder:[],agentGroups:{},generic:null,rows:[],rowByKey:{},foldOpen:{},running:false,liveAgent:''};
}
function rowSnapshot(row){
  var ctx=row.type==='message'?rowMessageCtx(row.message):null;
  var ctxKey=ctx?[ctx.isEditing?1:0,ctx.isLastUserFailed?1:0,ctx.isLatestError?1:0,ctx.hasPrevUser?1:0].join(':'):'';
  return {type:row.type,firstSeq:row.firstSeq,lastSeq:row.lastSeq,count:row.count,agentId:row.agentId||'',ctxKey:ctxKey};
}
function sameRowSnapshot(row,snap){
  var next=rowSnapshot(row);
  return !!snap&&snap.type===next.type&&snap.firstSeq===next.firstSeq&&snap.lastSeq===next.lastSeq&&snap.count===next.count&&snap.agentId===next.agentId&&snap.ctxKey===next.ctxKey;
}
function mutateProcessRow(row){
  var items=row.items;
  row.firstSeq=items[0]?items[0].seq:0;
  row.lastSeq=items.length?items[items.length-1].seq:row.firstSeq;
  row.count=items.length;
}
function makeGenericRow(){
  return {type:'process',key:'',items:[],firstSeq:0,lastSeq:0,count:0,length:0};
}
function ensureGenericRow(st,m){
  if(!st.generic){
    st.generic=makeGenericRow();
    st.generic.key='processrow-'+m.seq;
    st.baseRows.push(st.generic);
  }
  st.generic.items.push(m);
  mutateProcessRow(st.generic);
}
function updateAgentTailRow(group,running,liveAgent){
  if(!group.row) group.row={key:'agenttail-'+group.items[0].seq,items:group.items,agentId:group.agentId};
  group.row.type=(running&&group.agentId===liveAgent)?'pending':'agentfold';
  mutateProcessRow(group.row);
}
function ensureAgentGroup(st,m,running,liveAgent){
  var id=m.agentId, group=st.agentGroups[id];
  if(!group){
    group=st.agentGroups[id]={agentId:id,items:[],row:null};
    if(st.agentOrder.indexOf(id)<0) st.agentOrder.push(id);
  }
  group.items.push(m);
  updateAgentTailRow(group,running,liveAgent);
}
function consumeAgentGroup(st,agentId){
  var group=st.agentGroups[agentId];
  if(!group) return null;
  delete st.agentGroups[agentId];
  return group.items;
}
function makeMessageRow(m,procItems){
  var items=procItems||[];
  return {type:'message',key:'msg-'+m.seq,message:m,items:items,firstSeq:m.seq,lastSeq:m.seq,count:items.length};
}
function resetProjectionScan(st){
  st.processed=0;st.baseRows=[];st.agentOrder=[];st.agentGroups={};st.generic=null;
}
function scanProjectionMessages(st,start){
  var changed=false;
  for(var i=start;i<messages.length;i++){
    var m=messages[i];
    if(isProcessMessage(m)){
      if(m.agentId) ensureAgentGroup(st,m,st.running,st.liveAgent);
      else ensureGenericRow(st,m);
      changed=true;
      continue;
    }
    st.generic=null;
    var procItems=consumeAgentGroup(st,m.sender);
    st.baseRows.push(makeMessageRow(m,procItems));
    changed=true;
  }
  st.processed=messages.length;
  st.agentOrder.forEach(function(id){
    var group=st.agentGroups[id];
    if(!group) return;
    var before=group.row&&group.row.type;
    updateAgentTailRow(group,st.running,st.liveAgent);
    if(group.row.type!==before) changed=true;
  });
  return changed;
}
function activeTailRows(st){
  return st.agentOrder.map(function(id){return st.agentGroups[id]&&st.agentGroups[id].row;}).filter(Boolean);
}
function projectionRows(st){
  return st.baseRows.concat(activeTailRows(st));
}
function rowMessageCtx(m){
  if(!m) return {};
  var latestRun=detail&&(detail.runs||[])[0];
  var isFailed=!!(latestRun&&(latestRun.status==='failed'||latestRun.status==='interrupted'));
  var lastUserSeq=0, lastErrorSeq=0, hasPrevUser=false;
  for(var i=messages.length-1;i>=0;i--){
    var it=messages[i];
    if(!lastErrorSeq&&it.sender==='system'&&it.step==='error') lastErrorSeq=Number(it.seq)||0;
    if(!lastUserSeq&&it.sender==='user') lastUserSeq=Number(it.seq)||0;
    if(Number(it.seq)<Number(m.seq)&&it.sender==='user'){hasPrevUser=true;}
    if(lastUserSeq&&lastErrorSeq&&hasPrevUser) break;
  }
  return {
    isEditing:!!(editingMsgSeq&&Number(m.seq)===Number(editingMsgSeq)),
    isLastUserFailed:!!(isFailed&&lastUserSeq&&Number(m.seq)===lastUserSeq),
    isLatestError:!!(isFailed&&lastErrorSeq&&Number(m.seq)===lastErrorSeq),
    hasPrevUser:hasPrevUser
  };
}
function rowHtml(row){
  if(row.type==='message') return messageHtml(row.message,row.items.length?row.items:null,rowMessageCtx(row.message));
  if(row.type==='process') return processFoldHtml(row.items);
  if(row.type==='agentfold') return processFoldHtml(row.items,true);
  return pendingBubbleHtml(row.agentId,row.items);
}
function fillLazyFold(details){
  if(!details||details.dataset.lazyProcess!=='1') return;
  var items=details._masProcessItems||[];
  var body=details.querySelector('.mas-process-body');
  if(body&&items.length){
    body.innerHTML=items.map(processEntryHtml).join('');
    delete details.dataset.lazyProcess;
  }
}
function prepareRowFolds(st,node,row){
  if(!node||!node.querySelectorAll) return;
  if(row&&row.items&&row.items.length){
    node.querySelectorAll('details[data-lazy-process]').forEach(function(details){details._masProcessItems=row.items;});
  }
  node.querySelectorAll('details[data-fold-key]').forEach(function(details){
    var key=details.dataset.foldKey||'';
    if(st.foldOpen[key]){
      fillLazyFold(details);
      details.open=true;
    }
  });
}
function onMessageToggle(event){
  var details=event.target;
  if(!details||!details.matches||!details.matches('details[data-fold-key]')) return;
  var st=messageProjection;
  if(!st) return;
  var key=details.dataset.foldKey||'';
  if(details.open){st.foldOpen[key]=true;fillLazyFold(details);}
  else delete st.foldOpen[key];
}
function bindMessageToggle(root){
  if(root._masToggleBound) return;
  root.addEventListener('toggle',onMessageToggle,true);
  root._masToggleBound=true;
}
function createRowNode(st,row){
  if(row.node&&row.node.querySelectorAll){
    row.node.querySelectorAll('details[data-fold-key]').forEach(function(details){
      var key=details.dataset.foldKey||'';
      if(details.open) st.foldOpen[key]=true;
      else delete st.foldOpen[key];
    });
  }
  var template=document.createElement('template');
  template.innerHTML=rowHtml(row).trim();
  var node=template.content.firstElementChild;
  if(!node) return null;
  node.dataset.masRowKey=row.key;
  prepareRowFolds(st,node,row);
  if(row.node&&row.node.parentNode) row.node.parentNode.replaceChild(node,row.node);
  row.node=node;
  row.rendered=rowSnapshot(row);
  return node;
}
function materializeMessageRows(st,rows,oldRows){
  var oldByKey={},nodes=[];
  (oldRows||[]).forEach(function(row){oldByKey[row.key]=row;});
  rows.forEach(function(row){
    var previous=oldByKey[row.key];
    if(previous){row.node=previous.node;row.rendered=previous.rendered;}
    if(!row.node||!sameRowSnapshot(row,row.rendered)) createRowNode(st,row);
    if(row.node) nodes.push(row.node);
  });
  return nodes;
}
function reconcileMessageRows(st,root,rows){
  var nodes=materializeMessageRows(st,rows,st.rows||[]);
  var wanted={};
  rows.forEach(function(row){wanted[row.key]=true;});
  Array.prototype.slice.call(root.children).forEach(function(child){
    var key=child.dataset?child.dataset.masRowKey:'';
    if(!key||!wanted[key]) child.remove();
  });
  var child=root.firstElementChild;
  nodes.forEach(function(node){
    if(child===node){child=child.nextElementSibling;return;}
    root.insertBefore(node,child);
  });
  st.rows=rows;
  st.rowByKey={};
  rows.forEach(function(row){st.rowByKey[row.key]=row;});
}
function reconcileMessageRowsSuffix(st,root,rows,start){
  var oldRows=st.rows||[], oldSegment=oldRows.slice(start);
  if(!oldRows.length) root.replaceChildren();
  var nodes=materializeMessageRows(st,rows,oldSegment);
  oldSegment.forEach(function(row){
    if(row.node&&row.node.isConnected&&nodes.indexOf(row.node)<0) row.node.remove();
  });
  var predecessor=start>0?oldRows[start-1]:null;
  var child=predecessor&&predecessor.node?predecessor.node.nextElementSibling:root.firstElementChild;
  nodes.forEach(function(node){
    if(child===node){child=child.nextElementSibling;return;}
    root.insertBefore(node,child);
  });
  if(!st.rowByKey) st.rowByKey={};
  oldSegment.forEach(function(row){delete st.rowByKey[row.key];});
  st.rows=oldRows;
  st.rows.length=start;
  rows.forEach(function(row){
    st.rows.push(row);
    st.rowByKey[row.key]=row;
  });
}
function captureMessageAnchor(root){
  var top=root.scrollTop, rootRect=root.getBoundingClientRect();
  for(var i=0;i<root.children.length;i++){
    var child=root.children[i], key=child.dataset?child.dataset.masRowKey:'';
    if(!key) continue;
    var rect=child.getBoundingClientRect();
    if(rect.bottom>rootRect.top&&rect.top<rootRect.bottom) return {key:key,delta:rect.top-rootRect.top,scrollTop:top,height:root.scrollHeight};
  }
  return {key:'',delta:0,scrollTop:top,height:root.scrollHeight};
}
function restorePrependScroll(root,st,anchor){
  var row=anchor.key&&st.rowByKey[anchor.key], target;
  if(row&&row.node&&row.node.isConnected){
    var delta=row.node.getBoundingClientRect().top-root.getBoundingClientRect().top;
    target=root.scrollTop+delta-anchor.delta;
  }else{
    target=anchor.scrollTop+(root.scrollHeight-anchor.height);
  }
  root.scrollTop=Math.max(0,target);
}
function syncScrollBottomBtn(){
  var box=el('mas-messages'), sb=el('mas-scroll-bottom');
  if(!box||!sb) return;
  var dist=box.scrollHeight-box.scrollTop-box.clientHeight;
  sb.hidden=dist<=100;
}
function scrollMessagesToBottom(smooth){
  var box=el('mas-messages'); if(!box) return;
  userScrolledUp=false;forceScrollBottom=false;
  programmaticScrollUntil=Date.now()+450;
  if(smooth&&box.scrollTo){
    box.scrollTo({top:box.scrollHeight,behavior:'smooth'});
  }else{
    box.scrollTop=box.scrollHeight;
    requestAnimationFrame(function(){
      if(box.isConnected&&!userScrolledUp){
        programmaticScrollUntil=Date.now()+250;
        box.scrollTop=box.scrollHeight;
        syncScrollBottomBtn();
        syncQuestionNavActive();
      }
    });
  }
  syncScrollBottomBtn();
  syncQuestionNavActive();
}
function syncQuestionNavActive(){
  var nav=el('mas-qnav'), box=el('mas-messages');
  if(!nav||!box||nav.hidden) return;
  var ticks=nav.querySelectorAll('.mas-qnav-tick');
  if(!ticks.length) return;
  var activeSeq='', boxRect=box.getBoundingClientRect();
  var nearEnd=(box.scrollHeight-box.scrollTop-box.clientHeight)<=36;
  if(nearEnd){
    activeSeq=ticks[ticks.length-1].dataset.seq||'';
  }else{
    var anchorY=boxRect.top+boxRect.height*0.32, bestDist=Infinity;
    ticks.forEach(function(tk){
      var row=box.querySelector('[data-mas-row-key="msg-'+tk.dataset.seq+'"]');
      if(!row) return;
      var d=Math.abs(row.getBoundingClientRect().top-anchorY);
      if(d<bestDist){bestDist=d;activeSeq=tk.dataset.seq||'';}
    });
  }
  nav.querySelectorAll('[data-seq]').forEach(function(node){
    node.classList.toggle('is-active',!!activeSeq&&node.dataset.seq===activeSeq);
  });
}
function renderQuestionNav(){
  var nav=el('mas-qnav'); if(!nav) return;
  var uItems=[];
  for(var i=0;i<messages.length;i++){
    var m=messages[i];
    if(m.sender!=='user') continue;
    var hasErr=false;
    for(var j=i+1;j<messages.length;j++){
      if(messages[j].sender==='user') break;
      if(messages[j].sender==='system'&&messages[j].step==='error'){hasErr=true;break;}
    }
    uItems.push({msg:m,hasErr:hasErr,idx:uItems.length+1});
  }
  if(!uItems.length){nav.hidden=true;nav.innerHTML='';return;}
  nav.hidden=false;
  var railHtml='<div class="mas-qnav-rail">'+uItems.map(function(it){
    var m=it.msg, tip='Q'+it.idx+': '+shortText(m.text,64);
    return '<button type="button" class="mas-qnav-tick'+(it.hasErr?' is-error':'')+'" data-mas="jump-msg" data-seq="'+h(m.seq)+'" title="'+h(tip)+'" aria-label="'+h(tip)+'"></button>';
  }).join('')+'</div>';
  var panelHtml='<div class="mas-qnav-panel"><div class="mas-qnav-head">'+masIcon('list')+'<span>'+h(tr('问题导航','Questions'))+'</span><em>'+uItems.length+'</em></div><div class="mas-qnav-list">'+uItems.map(function(it){
    var m=it.msg, stamp=new Date(m.createdAt*1000).toLocaleTimeString();
    return '<button type="button" class="mas-qnav-item'+(it.hasErr?' is-error':'')+'" data-mas="jump-msg" data-seq="'+h(m.seq)+'" title="'+h(shortText(m.text,120))+'"><span class="mas-qnav-q">Q'+it.idx+'</span><span class="mas-qnav-txt">'+h(shortText(m.text,42))+'</span><time>'+h(stamp)+'</time></button>';
  }).join('')+'</div></div>';
  nav.innerHTML=railHtml+panelHtml;
  syncQuestionNavActive();
}
function renderMessages(mode){
  var root=el('mas-messages'); if(!root) return;
  bindMessageToggle(root);
  var latestRun=detail&&(detail.runs||[])[0], liveAgent=latestRun&&latestRun.inFlight?latestRun.inFlight.expertId:'';
  var running=latestRun&&['queued','running','awaiting_approval'].indexOf(latestRun.status)>=0;
  var lastMsg=messages.length?messages[messages.length-1]:null;
  var lang=typeof state!=='undefined'?state.lang:'';
  var sig=[roomId,lang,messages.length,lastMsg?lastMsg.seq:0,lastMsg?String(lastMsg.text||'').length:0,running?1:0,liveAgent,latestRun?latestRun.id:'',latestRun?latestRun.status:'',editingMsgSeq].join('|');
  if(sig===lastMessagesSig&&root.firstElementChild){
    if(forceScrollBottom) scrollMessagesToBottom(false);
    return;
  }
  var shouldScrollBottom=(mode==='reset')||forceScrollBottom||!userScrolledUp;
  var fresh=!messageProjection||messageProjection.root!==root||messageProjection.room!==roomId||messageProjection.lang!==lang;
  var st=fresh?newMessageProjection(root):messageProjection;
  messageProjection=st;
  st.running=!!running;st.liveAgent=liveAgent||'';
  var anchor=mode==='older'?captureMessageAnchor(root):null;
  var fullRebuild=mode==='older'||fresh||messages.length<st.processed;
  var changed=false;
  if(fullRebuild){
    resetProjectionScan(st);
    changed=scanProjectionMessages(st,0);
  }else{
    var oldBaseLength=st.baseRows.length;
    changed=scanProjectionMessages(st,st.processed);
    if(changed||!st.rows.length){
      var start=Math.max(0,oldBaseLength-1);
      var suffix=st.baseRows.slice(start).concat(activeTailRows(st));
      reconcileMessageRowsSuffix(st,root,suffix,start);
    }
  }
  if(fullRebuild){
    var rows=projectionRows(st);
    if(!rows.length){
      root.innerHTML=empty(tr('向群主发布第一个任务。它会先澄清关键歧义；简单任务直接派发，复杂任务先设计执行计划。','Publish a task to the lead. It clarifies ambiguity first, dispatches simple work directly, and designs complex work before execution.'));
      st.rows=[];st.rowByKey={};
    }else if(changed||!st.rows.length){
      reconcileMessageRows(st,root,rows);
    }
  }
  lastMessagesSig=sig;
  renderQuestionNav();
  if(mode==='older'&&anchor){
    restorePrependScroll(root,st,anchor);
    syncScrollBottomBtn();
    syncQuestionNavActive();
  }else if(shouldScrollBottom){
    scrollMessagesToBottom(false);
  }else{
    syncScrollBottomBtn();
    syncQuestionNavActive();
  }
}
function clarificationHtml(r){
  var rounds=(r&&r.clarification&&r.clarification.rounds)||[];
  if(!rounds.length) return '';
  return '<h4>'+tr('需求澄清与专家咨询','Clarification & expert consult')+'</h4><div class="mas-consult">'+rounds.map(function(item,index){
    var consulted=Object.keys(item.consultations||{});
    return '<div class="mas-consult-round"><div class="mas-consult-head"><strong>'+h(tr('第 ','Round ')+(index+1)+tr(' 轮',''))+'</strong>'+(consulted.length?'<span>'+h(consulted.map(name).join(' · '))+'</span>':'')+'</div>'
      +'<p class="mas-consult-q">'+h(item.question||'')+'</p>'
      +(item.answer?'<p class="mas-consult-a">'+h(item.answer)+'</p>':'<p class="mas-note">'+h(tr('等待你的回复','Awaiting your reply'))+'</p>')
      +consulted.map(function(id){return '<details class="mas-consult-item"><summary>'+h(name(id)+tr('：咨询结论',': evidence'))+'</summary><pre class="mas-json">'+h(String(item.consultations[id]||''))+'</pre></details>';}).join('')
      +'</div>';
  }).join('')+'</div>';
}
function phaseBarHtml(r){
  var phases=[['clarify',tr('澄清','Clarify')],['execute',tr('执行/互问','Execute')],['review',tr('审计','Review')],['acceptance',tr('交付','Deliver')]];
  var cur=r.phase||'clarify';
  if(cur==='repair') cur='review';
  if(cur==='synthesize') cur='acceptance';
  var idx=phases.findIndex(function(p){return p[0]===cur;});
  if(idx<0) idx=0;
  return '<div class="mas-phase-bar">'+phases.map(function(p,i){
    var cls=i<idx?'done':(i===idx?'active':'');
    return '<span class="mas-phase-step '+cls+'">'+h(p[1])+'</span>';
  }).join('')+'</div>';
}
function reviewHtml(rev,run){try{return window.masCtxReviewHtml?window.masCtxReviewHtml(rev,run):'';}catch(e){return '<div class="mas-review-card"><p class="mas-note">'+h(tr('评审结论渲染失败：','Review render failed: ')+(e&&e.message||e))+'</p></div>';}}
function peerExchangesHtml(exchanges){
  if(!Array.isArray(exchanges)||!exchanges.length) return '';
  return '<h4>'+tr('成员互问 (@)','Peer @ Q&A')+' ('+exchanges.length+')</h4><div class="mas-peer-list">'
    +exchanges.map(function(ex){
      return '<div class="mas-peer-item"><strong>@'+h(ex.fromName||'')+' → @'+h(ex.toName||'')+'</strong>'
        +(ex.blocking?' <span class="mas-peer-blk">'+h(tr('阻塞','Blocking'))+'</span>':'')
        +'<p>'+h(shortText(ex.question,140))+'</p></div>';
    }).join('')+'</div>';
}
function inspector(){
  var root=el('mas-inspector'); if(!root||!detail||root.hidden) return;
  var pane=window.masCtxEnsureInspectorShell?masCtxEnsureInspectorShell(root,detail.room.id):root;
  var room=detail.room, project=room.projectId?projectById(room.projectId):null;
  var latest=detail.runs&&detail.runs[0];
  var r=(selectedRunId&&selectedRunDetail&&selectedRunDetail.id===selectedRunId)?selectedRunDetail:latest;
  var isHistorical=!!(r&&latest&&r.id!==latest.id);
  if(window.masCtxSyncApprovalPin) masCtxSyncApprovalPin(root,r,isHistorical);
  var secNode=pane.querySelector('[data-mas-active-sec]');
  if(secNode&&r) secNode.textContent=Math.ceil(r.activeSeconds||0)+' / '+(r.room?r.room.timeoutSec:0);
  var runProject=r&&r.project;
  var mem=detail.memory||{}, comp=detail.compressor||{};
  var sig=JSON.stringify([
    room.id,room.version,room.projectId,project?project.rootPath:'',project?project.available:'',projectsRev,projectUpdating?1:0,
    room.members,r?r.id:'',r?r.status:'',r?r.phase:'',
    r?r.reservedTokens:0,r?r.repairRound:0,r?r.error:'',r?!!r.archived:false,
    r&&r.inFlight?r.inFlight.key:'',r&&r.pendingApproval?r.pendingApproval.key:'',
    r&&r.tasks?r.tasks.length:0,r&&r.results?Object.keys(r.results).length:0,
    r&&r.peerExchanges?r.peerExchanges.length:0,
    r&&r.calls?Object.keys(r.calls).length:0,r&&r.review?1:0,r&&r.writeBacks?Object.keys(r.writeBacks).length:0,
    mem.version||0,mem.updatedAt||0,comp.model||'',
    (r&&r.clarification&&r.clarification.rounds||[]).map(function(x){return [x.answer?1:0,Object.keys(x.consultations||{}).map(function(k){return k+':'+String(x.consultations[k]||'').length;}).join(',')];}),
    runsList.length,runsHasMore,selectedRunId,typeof state!=='undefined'?state.lang:''
  ]);
  if(sig===lastInspectorSig && pane.firstElementChild) return;
  lastInspectorSig=sig;
  var memberList=room.members.map(function(id){return data.experts.find(function(e){return e.id===id;});}).filter(Boolean);
  memberList.sort(function(a,b){var priority={lead:0,worker:1,reviewer:2};return (priority[a.role]||0)-(priority[b.role]||0);});
  var factCount=(mem.coreFacts?mem.coreFacts.length:0), decCount=(mem.decisions?mem.decisions.length:0);
  var memCard='<div class="mas-mem-card"><div class="mas-mem-card-top"><span>'+h(tr('长效记忆引擎','LONG-TERM MEMORY'))+'</span>'
    +(mem.fidelity&&mem.fidelity.status?'<span class="mas-fid-pill" data-fid="'+h(mem.fidelity.status)+'">'+h(mem.fidelity.score+'%')+'</span>':'')
    +'</div><p class="mas-mem-card-stat">'+h(tr('模型：','Model: ')+(mem.compressionModel||comp.model||'structural'))+' · '+h(factCount+tr(' 事实 / ',' facts / ')+decCount+tr(' 决策',' decisions'))+'</p>'
    +'<div class="mas-mem-card-btns">'+button('open-memory',tr('查看/编辑','Inspect'))+button('compress-memory',tr('立即提炼','Distill'))+'</div></div>';
  var gp=activeGlobalProj(), projectCard='<div class="mas-project-card"><span class="mas-context-label">'+tr('绑定项目','BOUND PROJECT')+'</span>'
    +'<div class="mas-quick-project-row"><select id="mas-quick-project" aria-label="'+h(tr('绑定项目','Bind project'))+'"'+((projectUpdating||gp)?' disabled':'')+(gp?' data-global-locked="1" title="'+h(gpLockTitle(gp))+'"':'')+'>'+projectOptionsHtml(room.projectId||'')+'</select>'
    +iconBtn('quick-project-browse','folder',gp?gpLockTitle(gp):tr('选择本地项目文件夹并绑定','Choose local project folder & bind'),(projectUpdating||gp)?'disabled':'')+'</div>'
    +(project&&project.rootPath?'<code title="'+h(project.rootPath)+'">'+h(project.rootPath)+'</code>':'<small>'+h(room.projectId?tr('项目已不在可用列表中，请重新选择','Project is unavailable — choose another'):tr('选择已注册项目或点击右侧文件夹图标导入绑定','Pick a project or click the folder icon to import & bind'))+'</small>')
    +(project&&project.available===false?'<small class="mas-run-path">'+h(tr('该目录当前不可用，请重新选择或解除绑定','This folder is currently unavailable; re-pick or unbind'))+'</small>':'')
    +(runProject&&runProject.rootPath&&(!project||runProject.rootPath!==project.rootPath)?'<small class="mas-run-path">'+h(tr('当前任务使用：','This run uses: ')+runProject.rootPath)+'</small>':'')+'</div>';
  var context='<section class="mas-context"><div class="mas-context-top"><span><span class="mas-btn-ico" aria-hidden="true">'+masIcon('workspace')+'</span>'+tr('工作空间','WORKSPACE')+'</span>'+button('edit-room',tr('编辑','Edit'))+'</div>'
    +projectCard
    +memCard
    +'<div class="mas-member-head"><h3>'+tr('群成员 (点击@)','Room members')+'</h3><span>'+memberList.length+'</span></div>'
    +'<div class="mas-roster">'+memberList.map(function(e){
      var canAt=e.enabled!==false;
      return '<div class="mas-person'+(canAt?' is-clickable':'')+'" data-role="'+h(e.role)+'" data-hue="'+expertHue(e.id)+'"'+(canAt?' data-mas="mention-quick" data-id="'+h(e.id)+'" title="'+h(tr('点击在输入框 @ '+e.name,'Click to @'+e.name))+'"':'')+'><div class="mas-person-avatar" aria-hidden="true">'+avatarInnerHtml(e,e.name,'expert')+'</div><div class="mas-person-copy"><strong>'+h(e.name)+'</strong><small>'+h(role(e.role)+' · '+mentionBackend(e))+'</small></div>'+(e.enabled===false?'<span class="mas-person-off">'+tr('停用','Off')+'</span>':'')+'</div>';
    }).join('')+'</div></section>';
  if(!r){pane.innerHTML=context+'<section class="mas-inspector-run">'+empty(tr('暂无执行记录。发布任务后，这里会显示执行和审计证据。','No runs yet. Execution and review evidence appear here after publishing.'))+'</section>';return;}
  var pending=r.pendingApproval, tasks=r.tasks||[], results=r.results||{}, calls=r.calls||{};
  var canArchiveRun=['queued','running','awaiting_approval','awaiting_user'].indexOf(r.status)<0;
  var historyItems=(runsList.length?runsList:(detail.runs||[])).map(function(x){
    var activeItem=(r&&x.id===r.id);
    return '<button type="button" class="mas-run-hist'+(activeItem?' selected':'')+(x.archived?' is-archived':'')+'" data-mas="select-run" data-id="'+h(x.id)+'">'
      +'<strong>'+h(new Date(x.createdAt*1000).toLocaleString())+' · '+h(status(x.status))+(x.archived?' ['+tr('已归档','Archived')+']':'')+'</strong>'
      +(x.objective?'<span>'+h(shortText(x.objective,44))+'</span>':'')+'</button>';
  }).join('');
  pane.innerHTML=context+'<section class="mas-inspector-run"><h3>'+tr('执行与审计','Execution & review')+'</h3>'
    +(isHistorical?'<div class="mas-hist-banner"><span>'+tr('正在查看历史任务','Viewing historical run')+'</span>'+button('select-run',tr('返回最新','Back to latest'),'data-id=""')+'</div>':'')
    +'<span class="mas-status" data-status="'+h(r.status)+'"><span class="mas-status-dot" aria-hidden="true"></span>'+h(status(r.status))+(r.archived?' · '+tr('已归档','Archived'):'')+'</span>'
    +phaseBarHtml(r)
    +'<dl class="mas-facts"><dt>'+tr('保守预留 token（非账单）','Reserved tokens (not billing)')+'</dt><dd>'+(r.reservedTokens||0).toLocaleString()+' / '+(r.room?r.room.tokenBudget:0).toLocaleString()+'</dd><dt>'+tr('总体思考时间','Total thinking time')+'</dt><dd>'+h(formatDuration(computeRunThinkingSec(r)))+'</dd><dt>'+tr('累计执行秒数','Active seconds')+'</dt><dd data-mas-active-sec="1">'+Math.ceil(r.activeSeconds||0)+' / '+(r.room?r.room.timeoutSec:0)+'</dd><dt>'+tr('证据等级','Evidence level')+'</dt><dd>'+h(r.evidenceLevel||'exploration')+'</dd><dt>'+tr('返工轮次','Repair rounds')+'</dt><dd>'+(r.repairRound||0)+' / '+(r.room&&r.room.maxRepairRounds?r.room.maxRepairRounds:1)+'</dd></dl>'
    +(r.error?'<p class="mas-error">'+h(r.error)+'</p>':'')
    +(r.status==='awaiting_user'&&!isHistorical?'<p class="mas-note">'+h(tr('主理人正在等待你的澄清回复；用户等待时间不计入执行秒数。','The lead is waiting for your clarification; user think time does not consume active seconds.'))+'</p>':'')
    +(r.inFlight?'<p class="mas-note">'+h(tr('在途调用：','In-flight call: ')+stepTitle(r.inFlight.key))+(r.inFlight.chatId?' · Chat #'+r.inFlight.chatId:'')+(r.inFlight.permission?' · '+h(r.inFlight.permission):'')+'</p>':'')
    +(pending&&!isHistorical?'<div class="mas-approval"><h4>'+h(tr('本次调用需要你批准','Approve this specific call'))+'</h4><p>'+h(name(pending.expertId)+' / '+stepTitle(pending.step))+'</p><p>'+h(pending.warning)+'</p>'+button('approve',tr('批准本次调用','Approve this call'))+'</div>':'')
    +'<div class="mas-actions">'+(!isHistorical&&['failed','interrupted'].indexOf(r.status)>=0?button('resume',tr('核查后继续','Resume after inspection')):'')
    +(!isHistorical&&r.status==='awaiting_acceptance'?button('accept',tr('填写人工验收记录','Record acceptance')):'')
    +(!isHistorical&&['completed','cancelled','rejected'].indexOf(r.status)<0?button('cancel',tr('取消任务','Cancel run')):'')
    +(canArchiveRun?button('archive-run',r.archived?tr('恢复任务','Unarchive run'):tr('归档任务','Archive run'),'data-id="'+h(r.id)+'" data-archived="'+(r.archived?'0':'1')+'"'):'')+'</div>'
    +'<h4>'+tr('任务依赖','Task dependencies')+'</h4>'+(tasks.length?tasks.map(function(t){return '<div class="mas-task"><strong>'+h(t.id+' · '+name(t.expertId))+'</strong><p>'+h(t.instruction)+'</p><small>'+h(tr('依赖：','Depends on: ')+(t.dependsOn.join(', ')||'—'))+'</small><p>'+h(tr('验收：','Acceptance: ')+t.acceptance)+'</p><span>'+h(results[t.id]?tr('产出已保存','Output saved'):tr('等待执行','Pending'))+'</span></div>';}).join(''):empty(tr('等待主理人完成澄清或生成计划','Waiting for clarification or a plan')))
    +peerExchangesHtml(r.peerExchanges)
    +clarificationHtml(r)
    +(r.acceptance?'<h4>'+tr('人工验收记录','Human acceptance')+'</h4><p class="mas-note">'+h(r.acceptance.note||'')+'</p>':'')
    +reviewHtml(r.review,r)
    +'<details'+(isHistorical?' open':'')+'><summary>'+tr('调用证据与历史','Call evidence & history')+' ('+runsList.length+(runsHasMore?'+':'')+')</summary>'+Object.keys(calls).map(function(k){var c=calls[k];return '<p>'+h(k+' · '+name(c.expertId)+(c.permission?' · '+c.permission:''))+'</p><code class="mas-hash">'+h(c.fingerprint)+'</code>';}).join('')+'<p>'+h(tr('已保存的不确定调用：','Uncertain calls retained: ')+(r.uncertainCalls||[]).length)+'</p>'
    +'<div class="mas-run-hist-list">'+historyItems+'</div>'+(runsHasMore?button('more-runs',tr('加载更多历史任务','Load more historical runs')):'')+'</details></section>';
}
function send(){
  var composer=el('mas-composer'), latest=detail.runs&&detail.runs[0], prep={cancel:false,ctx:{contextRefs:[],reviewMode:'normal',signature:''},autoAccept:!!(latest&&latest.status==='awaiting_acceptance')};
  try{ if(window.masCtxPrepareSend) prep=masCtxPrepareSend(roomId,composer,latest); }catch(e){}
  if(prep.cancel) return prep.error?Promise.reject(new Error(prep.error)):Promise.resolve();
  var ctx=prep.ctx||{contextRefs:[],reviewMode:'normal',signature:''};
  if(!String((composer&&composer.value)||'').trim()&&!(ctx.contextRefs&&ctx.contextRefs.length)){if(composer)composer.focus();return Promise.reject(new Error(tr('请输入任务要求','Enter task requirements')));}
  autoResizeComposer(composer);
  var autoAccept=prep.autoAccept, ids=selectedMentionIds();
  if(ids.filter(function(id){return id!==detail.room.leadId&&id!==detail.room.reviewerId;}).length>detail.room.maxTasks) throw new Error(tr('提及的专家超过本群任务上限。','Mentioned specialists exceed this room’s task limit.'));
  var compCfg=gatewayCompressionConfig(), fingerprint=JSON.stringify([roomId,composer.value,ids,autoAccept,ctx.signature,compCfg]);
  if(fingerprint!==retryPayload){retryId='';retryPayload=fingerprint;}
  retryId=retryId||((window.crypto&&crypto.randomUUID)?crypto.randomUUID():Date.now().toString(36)+Math.random().toString(36).slice(2));
  var targetRoom=roomId, targetEpoch=roomEpoch, sentText=composer.value;
  saveStickyForRoom(targetRoom,ids.filter(function(id){return id!==detail.room.leadId;}));
  userScrolledUp=false;forceScrollBottom=true;
  return request('/send',{roomId:targetRoom,requestId:retryId,text:sentText,mentionIds:ids,autoAcceptPrevious:autoAccept,contextRefs:ctx.contextRefs,reviewMode:ctx.reviewMode,compressionConfig:compCfg}).then(function(){
    retryId='';retryPayload='';if(window.masCtxClearRoomAttachments)masCtxClearRoomAttachments(targetRoom);
    if(targetRoom!==roomId||targetEpoch!==roomEpoch) return;
    if(composer.isConnected&&composer.value===sentText){composer.value='';autoResizeComposer(composer);}
    hideMentionMenu();renderMentionSelection();return loadRoom(false);
  }).catch(function(err){
    if(err&&err.status===409){retryId='';retryPayload='';throw new Error(tr('引用上下文或请求已变更，已重新生成发送编号，请再点一次发送。','Context changed; request ID reset, please click Send again.'));}
    throw err;
  });
}
function rollbackAndResend(userSeq,editedText){
  var seq=Number(userSeq)||0;
  if(!roomId||!seq) return Promise.resolve();
  var payload={roomId:roomId,messageSeq:seq,compressionConfig:gatewayCompressionConfig()};
  if(editedText!==undefined){
    var trimmed=String(editedText||'').trim();
    if(!trimmed) throw new Error(tr('消息内容不能为空','Message cannot be empty'));
    payload.text=trimmed;
  }
  var targetRoom=roomId, targetEpoch=roomEpoch;
  userScrolledUp=false;forceScrollBottom=true;
  return request('/resend',payload).then(function(){
    if(targetRoom!==roomId||targetEpoch!==roomEpoch) return;
    editingMsgSeq=0;cursor=0;oldestSeq=0;hasMoreOlder=false;messages=[];messageProjection=null;lastMessagesSig='';lastInspectorSig='';
    toast(tr('已回退并重新发送','Rolled back & resent'));
    return loadRoom(true);
  });
}
function control(action){
  var r=detail&&detail.runs[0]; if(!r) return Promise.resolve();
  var descriptions={accept:tr('请填写实际核验证据与剩余风险。模型审计不能代替实测。','Record verified evidence and remaining risks. Model review is not a substitute for testing.'),cancel:tr('取消此任务？在途 API 请求可能已计费。','Cancel this run? In-flight API requests may already be billed.'),resume:tr('请检查在途调用和失败原因。继续可能重试未确认调用并产生额外费用，预算不会重置。','Inspect in-flight calls and failures. Resuming may retry unconfirmed calls and incur cost. Budgets do not reset.'),approve:r.pendingApproval&&r.pendingApproval.warning};
  openModal(tr('确认任务操作','Confirm run action'),'<p>'+h(descriptions[action]||'')+'</p>'+(action==='accept'?area(tr('验收证据与剩余风险','Acceptance evidence & remaining risks'),'mas-acceptance','','rows="5" maxlength="2000" required'):''),function(close){
    var note=action==='accept'?el('mas-acceptance').value.trim():'';
    if(action==='accept'&&!note){el('mas-acceptance').focus();return false;}
    el('m-ok').disabled=true;
    var targetRoom=roomId, targetEpoch=roomEpoch;
    request('/control',{runId:r.id,action:action,approvalId:r.pendingApproval&&r.pendingApproval.id,note:note}).then(function(){close();if(targetRoom===roomId&&targetEpoch===roomEpoch)return loadRoom(false);}).catch(function(err){if(targetRoom===roomId&&targetEpoch===roomEpoch)fail(err);if(el('m-ok'))el('m-ok').disabled=false;});
    return false;
  },tr('确认','Confirm'));
  return Promise.resolve();
}
function onClick(event){
  if(window.masCtxHandleClick && window.masCtxHandleClick(event)) return;
  var copyCode=event.target.closest('[data-cg-copy-code]');
  if(copyCode){
    var wrap=copyCode.closest('.cg-code-wrap'), pre=wrap&&wrap.querySelector('pre code, pre');
    if(pre){
      copyToClipboard(pre.textContent||'').then(function(){
        var prev=copyCode.textContent;
        copyCode.textContent=tr('已复制','Copied');
        setTimeout(function(){if(copyCode.isConnected)copyCode.textContent=prev;},1400);
      });
    }
    return;
  }
  var perm=event.target.closest('[data-perm-choice]');
  if(perm){
    if(!perm.disabled) syncPermissionChoices(perm.dataset.permChoice);
    return;
  }
  var b=event.target.closest('[data-mas]');
  if(!b){if(el('mas-mention-menu')&&!event.target.closest('#mas-composer')&&!event.target.closest('#mas-mention-menu'))hideMentionMenu();return;}
  if(busy) return;
  var action=b.dataset.mas; clearError();
  if(window.MasAvatars && MasAvatars.handleAction(action,b,avatarCtx)) return;
  if(action==='toggle-inspector'){
    var collapsed=!inspectorCollapsed();
    saveInspectorCollapsed(collapsed);
    syncInspectorCollapse();
    if(!collapsed){lastInspectorSig='';inspector();}
    return;
  }
  if(action==='mention-open'){
    var input=el('mas-composer'); if(!input) return;
    var start=input.selectionStart, end=input.selectionEnd, before=input.value.slice(0,start);
    if(!mentionQuery()||el('mas-mention-menu').hidden){
      var prefix=before&& !/[\s(（，,]/.test(before.slice(-1))?' ':'';
      input.value=before+prefix+'@'+input.value.slice(end);
      input.setSelectionRange(start+prefix.length+1,start+prefix.length+1);
    }
    input.focus();mentionMenuIndex=0;renderMentionMenu(true);renderMentionSelection();return;
  }
  if(action==='mention-pick'){pickMention(b.dataset.id);return;}
  if(action==='mention-remove'){removeMentionIds([b.dataset.id]);renderMentionSelection();hideMentionMenu();el('mas-composer').focus();return;}
  if(action==='mention-clear'){saveStickyForRoom(roomId,[]);renderMentionSelection();el('mas-composer').focus();return;}
  if(action==='mention-quick'){insertMentionById(b.dataset.id);return;}
  if(action==='check-all-workers'){document.querySelectorAll('#mas-room-form input[name="mas-member"]').forEach(function(cb){cb.checked=true;});return;}

  if(action==='rooms'||action==='experts'){
    tab=action;editing=null;roomEpoch++;render();
    if(tab==='rooms'&&detail&&detail.room&&el('mas-conversation')){
      userScrolledUp=false;forceScrollBottom=true;
      conversation();renderMessages('reset');inspector();syncInspectorCollapse();
    }
    if(tab==='experts')ensureOptions(false).then(function(){if(tab==='experts'&&el('mas-editor'))expertForm(editing||{});}).catch(fail);
    else load();
    return;
  }
  if(action==='refresh'){optionsLoaded=false;ensureProjects(true);load();return;}
  if(action==='new-expert'){expertForm({});ensureOptions(false).then(function(){if(tab==='experts'&&el('mas-editor'))expertForm(editing||{});}).catch(fail);return;}
  if(action==='edit-expert'){var exp=data.experts.find(function(e){return e.id===b.dataset.id;});expertForm(exp);ensureOptions(false).then(function(){if(tab==='experts'&&el('mas-editor')&&editing&&exp&&editing.id===exp.id)expertForm(exp);}).catch(fail);return;}
  if(action==='new-room'){var hadOptsNew=optionsLoaded;roomForm({});ensureProjects(true);if(!hadOptsNew)ensureOptions(false).then(function(){if(tab==='rooms'&&el('mas-room-form'))syncRoomFormOptions();}).catch(fail);return;}
  if(action==='project-browse'){try{browseProject(false);}catch(err){fail(err);}return;}
  if(action==='quick-project-browse'){try{browseProject(true);}catch(err){fail(err);}return;}
  if(action==='edit-room'){if(!detail||!detail.room)return;var hadOptsEdit=optionsLoaded;roomForm(detail.room);ensureProjects(true);if(!hadOptsEdit)ensureOptions(false).then(function(){if(tab==='rooms'&&el('mas-room-form'))syncRoomFormOptions();}).catch(fail);return;}
  if(action==='close-room-form'){editing=null;userScrolledUp=false;forceScrollBottom=true;if(detail&&detail.room){conversation();renderMessages('reset');inspector();syncInspectorCollapse();}else{render();}return;}
  if(action==='open-room'){
    roomEpoch++;catalogGeneration++;
    roomId=b.dataset.id;saveRoomId(roomId);detail=null;selectedRunId='';selectedRunDetail=null;
    cursor=0;oldestSeq=0;hasMoreOlder=false;messages=[];messageProjection=null;lastMessagesSig='';lastInspectorSig='';userScrolledUp=false;forceScrollBottom=true;
    render();if(window.masCtxOnRoomChange) masCtxOnRoomChange(roomId);
    if(el('mas-conversation')) el('mas-conversation').innerHTML=empty(tr('正在加载群聊状态…','Loading room status…'));
    loadRoom(true);
    return;
  }
  if(action==='more-older'){loadOlderMessages();return;}
  if(action==='scroll-bottom'){scrollMessagesToBottom(true);return;}
  if(action==='jump-msg'){
    var jBox=el('mas-messages'), jSeq=String(b.dataset.seq||'');
    if(jBox&&jSeq){
      var jRow=jBox.querySelector('[data-mas-row-key="msg-'+jSeq+'"]');
      if(jRow){
        userScrolledUp=true;
        programmaticScrollUntil=Date.now()+650;
        jRow.scrollIntoView({behavior:'smooth',block:'start'});
        jRow.classList.remove('mas-jump-highlight');
        void jRow.offsetWidth;
        jRow.classList.add('mas-jump-highlight');
        setTimeout(function(){if(jRow.isConnected)jRow.classList.remove('mas-jump-highlight');},1400);
        setTimeout(function(){syncScrollBottomBtn();syncQuestionNavActive();},350);
      }
    }
    return;
  }
  if(action==='copy-msg'){
    var cm=findMessageBySeq(b.dataset.seq);
    if(cm){
      var split=cm._split||splitThoughtText(cm.text);
      copyToClipboard(split.body||cm.text||'').then(function(){flashCopied(b);toast(tr('已复制到剪贴板','Copied to clipboard'));});
    }
    return;
  }
  if(action==='copy-thought'){
    var tm=findMessageBySeq(b.dataset.seq), idx=Number(b.dataset.idx)||0;
    if(tm){
      var tSplit=tm._split||splitThoughtText(tm.text), tVal=(tSplit.thoughts||[])[idx]||'';
      if(tVal) copyToClipboard(tVal).then(function(){flashCopied(b);toast(tr('已复制思考过程','Thinking copied'));});
    }
    return;
  }
  if(action==='fill-input'){
    var fm=findMessageBySeq(b.dataset.seq), comp=el('mas-composer');
    if(fm&&comp){
      var fSplit=fm._split||splitThoughtText(fm.text);
      comp.value=fSplit.body||fm.text||'';
      autoResizeComposer(comp);comp.focus();
      toast(tr('已填入输入框','Inserted into input'));
    }
    return;
  }
  if(action==='edit-msg'){
    editingMsgSeq=Number(b.dataset.seq)||0;
    renderMessages();
    var ta=el('mas-edit-ta');
    if(ta){ta.focus();ta.setSelectionRange(ta.value.length,ta.value.length);}
    return;
  }
  if(action==='edit-cancel'){
    editingMsgSeq=0;renderMessages();return;
  }
  if(action==='toggle-archived'){includeArchived=!includeArchived;load();return;}
  if(action==='gen-preset'){
    if(el('mas-role')&&b.dataset.role) el('mas-role').value=b.dataset.role;
    if(el('mas-gen-req')&&b.dataset.req) el('mas-gen-req').value=b.dataset.req;
    if(window.MasAvatars&&el('mas-expert-form')){ if(avatarCtx.avatar) avatarCtx.avatar.mode='auto'; MasAvatars.syncLive(avatarCtx); }
    return;
  }
  if(action==='room-gen-preset'){
    if(el('mas-room-gen-req')&&b.dataset.req) el('mas-room-gen-req').value=b.dataset.req;
    return;
  }
  if(action==='attr-add'||action==='attr-remove'){
    var rows=collectAttrRows();
    if(action==='attr-add') rows.push({key:'',type:'string',value:''}); else rows.splice(Number(b.dataset.index),1);
    renderAttrEditor(rows); attrSource='form';
    try{ syncAttrJson(); showAttrError(''); }catch(err){ showAttrError(err.message||err); }
    return;
  }
  busy=true;b.disabled=true;
  Promise.resolve().then(function(){
    if(action==='sync-harnesses') return request('/experts/sync-harnesses',{}).then(function(res){
      var s=res.sync||{}, n=(s.created||[]).length;
      toast(n?tr('已导入 '+n+' 个本机 Harness 专家','Imported '+n+' local harness experts'):tr('本机可用 Harness 均已导入','All available local harnesses already imported'));
      return load();
    });
    if(action==='save-expert') return saveExpert();
    if(action==='gen-prompt') return generateExpertPrompt();
    if(action==='gen-room-instructions') return generateRoomInstructions();
    if(action==='save-room') return saveRoom();
    if(action==='archive-expert') return archiveItem('expert',b.dataset.id,b.dataset.archived==='1');
    if(action==='archive-room') return archiveItem('room',b.dataset.id,b.dataset.archived==='1');
    if(action==='archive-run') return archiveItem('run',b.dataset.id,b.dataset.archived==='1');
    if(action==='open-memory') return openMemoryModal();
    if(action==='compress-memory') return compressRoomMemory();
    if(action==='more-runs') return loadMoreRuns();
    if(action==='select-run') return selectHistoryRun(b.dataset.id||'');
    if(action==='send') return send();
    if(action==='edit-submit'){var eta=el('mas-edit-ta');return rollbackAndResend(b.dataset.seq,eta?eta.value:'');}
    if(action==='resend-msg') return rollbackAndResend(b.dataset.seq);
    if(action==='regen-msg'){var useq=findPrecedingUserSeq(b.dataset.seq);if(!useq)throw new Error(tr('未找到对应的用户提问，无法回退重发','No preceding user message found'));return rollbackAndResend(useq);}
    if(action==='resend-latest'){var lastU=findPrecedingUserSeq(messages.length?messages[messages.length-1].seq:0);if(!lastU)throw new Error(tr('没有可重发的用户消息','No user message to resend'));return rollbackAndResend(lastU);}
    if(action==='resume-direct'){var lr=detail&&detail.runs&&detail.runs[0];if(!lr)return undefined;return request('/control',{runId:lr.id,action:'resume'}).then(function(){return loadRoom(false);});}
    if(action==='stop-run'){var sr=detail&&detail.runs&&detail.runs[0];if(!sr)return undefined;return request('/control',{runId:sr.id,action:'cancel'}).then(function(){toast(tr('已发送停止请求','Stop requested'));return loadRoom(false);});}
    if(action==='choose-option'){
      if(!el('mas-composer')||!detail) return undefined;
      el('mas-composer').value=b.dataset.text||'';
      hideMentionMenu();renderMentionSelection();
      return send();
    }
    if(['approve','resume','accept','cancel'].indexOf(action)>=0) return control(action);
  }).catch(fail).finally(function(){busy=false;if(b.isConnected)b.disabled=false;});
}
window.addEventListener('cockpit:viewchange',function(e){if(e.detail.view==='collaboration')mount();});
window.addEventListener('cockpit:projectchange',function(){
  if(!el('mas-root')) return;
  var vRooms=visibleRooms();
  if(!vRooms.some(function(r){ return r.id===roomId; })){ roomId=vRooms.length?vRooms[0].id:''; detail=null; roomEpoch++; messageProjection=null; }
  lastInspectorSig=''; lastMessagesSig='';
  if(el('mas-workspace')){ syncProjectSelectors(); if(roomId) loadRoom(true); else render(); }
});
setInterval(function(){
  if(typeof state==='undefined'||state.view!=='collaboration'||document.hidden||tab!=='rooms'||!detail||el('mas-room-form')) return;
  pollTicks=(pollTicks+1)%4;
  var r=detail.runs&&detail.runs[0];
  var active=r&&['queued','running','awaiting_approval'].indexOf(r.status)>=0;
  if(active||pollTicks===0) loadRoom(false);
},3000);
setInterval(function(){
  if(typeof state==='undefined'||state.view!=='collaboration'||document.hidden||tab!=='rooms') return;
  var conv=el('mas-conversation'); if(!conv) return;
  conv.querySelectorAll('[data-live-since]').forEach(function(node){
    var since=Number(node.dataset.liveSince)||0;
    if(!since) return;
    var base=Number(node.dataset.liveBase)||0;
    var sec=base+Math.max(0,(Date.now()-since)/1000);
    node.textContent=(node.dataset.livePrefix||'')+formatDuration(sec);
  });
},1000);
})();
