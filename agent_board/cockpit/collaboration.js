(function(){
'use strict';
var CACHE_KEY='allharness.mas.cache.v1', ROOM_KEY='allharness.mas.roomId', INSPECTOR_KEY='allharness.mas.inspectorCollapsed.v1', STICKY_KEY='allharness.mas.stickyMentions.v1', PAGE_SIZE=100, OLDER_PAGE_SIZE=200, INITIAL_RENDER_ROWS=14;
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
var roomId=storedRoomId(), detail=null, tab='rooms', editing=null, busy=false, inspectorMemoryCollapsed=false, cursor=0, oldestSeq=0, hasMoreOlder=false, hasMoreNewer=false, includeArchived=false, selectedRunId='', selectedRunDetail=null, runsList=[], runsHasMore=false, runsOffset=0, messages=[], retryId='', retryPayload='', editingMsgSeq=0, stickyMentionIds=[], userScrolledUp=false, forceScrollBottom=false, programmaticScrollUntil=0, pinBottomUntil=0, modelCache={}, modelLoading={}, attrSource='form', mentionMenuIndex=0, optionsLoaded=false, optionsPromise=null, projectsRev=0, projectsPromise=null, projectUpdating=false, lastInspectorSig='', lastMessagesSig='', pollTicks=0, messageProjection=null, catalogGeneration=0, roomEpoch=0, roomStreamVersion=0, roomRequests={}, olderRequests={}, expFilter={q:'',role:'all',page:1}, avatarCtx={avatar:null,pickerOpen:false,pickerCat:'all'}, fileAttachmentsByRoom={}, catalogRev=0, roomRev=0, roomUnreadAnchorSeq=0, scrollRaf=0, expertMap=Object.create(null), _msgCtxMeta={lastUserSeq:0,lastErrorSeq:0,firstUserSeq:0};
var MAS_FILE_MAX=12*1024*1024, MAS_IMG_MAX_DIM=2048, MAS_IMG_RAW_MAX=1536*1024, MAS_FILE_LIMIT=8;
function masRoomFiles(rid){
  var k=rid||roomId||'__default__';
  if(!fileAttachmentsByRoom[k]) fileAttachmentsByRoom[k]=[];
  return fileAttachmentsByRoom[k];
}
function masFileSizeLabel(n){ var v=Math.max(0,Number(n)||0); if(v<1024) return v+'B'; if(v<1024*1024) return (v/1024).toFixed(1).replace(/\.0$/,'')+'KB'; return (v/(1024*1024)).toFixed(2).replace(/\.?0+$/,'')+'MB'; }
function masReadBlobAsDataURL(blob){ return new Promise(function(res,rej){ var fr=new FileReader(); fr.onload=function(){ res(String(fr.result||'')); }; fr.onerror=function(){ rej(new Error(tr('读取文件失败','Failed to read file'))); }; fr.readAsDataURL(blob); }); }
function masCompressImage(file){
  return new Promise(function(res){
    if(!/^image\//.test(file.type||'')||file.size<=MAS_IMG_RAW_MAX){ res(file); return; }
    var url=URL.createObjectURL(file), img=new Image();
    var done=function(blob){ URL.revokeObjectURL(url); res(blob||file); };
    img.onload=function(){
      var w=img.naturalWidth||img.width, h=img.naturalHeight||img.height;
      var scale=Math.min(1,MAS_IMG_MAX_DIM/Math.max(w,h,1));
      if(scale>=1&&file.type==='image/png'){ done(file); return; }
      var cw=Math.max(1,Math.round(w*scale)), ch=Math.max(1,Math.round(h*scale));
      var cv=document.createElement('canvas'); cv.width=cw; cv.height=ch;
      var ctx=cv.getContext('2d');
      if(!ctx){ done(file); return; }
      ctx.drawImage(img,0,0,cw,ch);
      cv.toBlob(function(b){
        if(b&&b.size<file.size) done(new File([b],(file.name||'image').replace(/\.[a-z0-9]+$/i,'')+'.png',{type:'image/png'}));
        else done(file);
      },'image/png');
    };
    img.onerror=function(){ done(file); };
    img.src=url;
  });
}
function masUploadFileBlob(file){
  return masReadBlobAsDataURL(file).then(function(dataUrl){
    var b64=dataUrl.slice(dataUrl.indexOf(',')+1);
    return postBoard('chat/upload',{chatId:0,name:file.name||'attachment',mime:file.type||'',data:b64},60000);
  }).then(function(res){
    if(!res.ok||!res.body||!res.body.ok) throw new Error((res.body&&res.body.error)||res.error||tr('附件上传失败','Upload failed'));
    return res.body.attachment;
  });
}
function masAddFiles(list){
  var files=Array.prototype.slice.call(list||[]);
  if(!files.length||!roomId) return;
  var targetRoom=roomId, pending=masRoomFiles(targetRoom);
  if(pending.length+files.length>MAS_FILE_LIMIT){
    toast(tr('单条消息最多附带 '+MAS_FILE_LIMIT+' 个文件','Up to '+MAS_FILE_LIMIT+' files per message'));
    files=files.slice(0,Math.max(0,MAS_FILE_LIMIT-pending.length));
  }
  files.forEach(function(f){
    var isImg=/^image\//.test(f.type||'');
    if(f.size>MAS_FILE_MAX&&!isImg){ fail(new Error((f.name||'')+' '+tr('超过 12MB 上限','exceeds 12MB limit'))); return; }
    var stub={id:'',name:f.name||(isImg?'pasted-image.png':'file'),mime:f.type||'',kind:isImg?'image':'file',size:f.size||0,uploading:true,previewUrl:isImg?URL.createObjectURL(f):''};
    pending.push(stub);
    masRenderFileBar();
    masCompressImage(f).then(function(blob){
      if(blob.size>MAS_FILE_MAX) throw new Error(tr('压缩后仍超过 12MB 上限','Still exceeds 12MB after compression'));
      stub.size=blob.size;
      return masUploadFileBlob(blob);
    }).then(function(att){
      stub.id=att.id; stub.mime=att.mime||stub.mime; stub.kind=att.kind||stub.kind;
      stub.size=att.size; stub.sha256=att.sha256||''; stub.uploading=false;
      if(targetRoom===roomId) masRenderFileBar();
    }).catch(function(err){
      var idx=pending.indexOf(stub); if(idx>=0) pending.splice(idx,1);
      if(stub.previewUrl) URL.revokeObjectURL(stub.previewUrl);
      fail(new Error((stub.name||'')+'：'+((err&&err.message)||tr('上传失败','Upload failed'))));
      if(targetRoom===roomId) masRenderFileBar();
    });
  });
}
function masRemoveFile(index){ var list=masRoomFiles(roomId), idx=Number(index); if(idx<0||idx>=list.length) return; var removed=list.splice(idx,1)[0]; if(removed&&removed.previewUrl) URL.revokeObjectURL(removed.previewUrl); masRenderFileBar(); }
function masClearRoomFiles(rid){ var list=masRoomFiles(rid||roomId); list.forEach(function(a){ if(a&&a.previewUrl) URL.revokeObjectURL(a.previewUrl); }); fileAttachmentsByRoom[rid||roomId||'__default__']=[]; if(!rid||rid===roomId) masRenderFileBar(); }
function masRenderFileBar(){
  var btn=el('mas-file-btn'), lbl=el('mas-file-btn-label'), bar=el('mas-file-bar');
  var items=masRoomFiles(roomId);
  if(btn) btn.classList.toggle('is-active',items.length>0);
  if(lbl) lbl.textContent=items.length?tr('附件 ('+items.length+')','Files ('+items.length+')'):tr('图片/文档','Attach');
  if(!bar) return;
  if(!items.length){ bar.hidden=true; bar.innerHTML=''; return; }
  bar.hidden=false;
  bar.innerHTML=items.map(function(a,i){
    var thumb=a.previewUrl
      ?'<img class="mas-file-thumb" src="'+h(a.previewUrl)+'" alt="">'
      :'<span class="mas-file-ico" aria-hidden="true">'+masIcon('file')+'</span>';
    return '<span class="mas-file-chip'+(a.uploading?' is-uploading':'')+'">'+thumb
      +'<span class="mas-file-meta"><strong title="'+h(a.name)+'">'+h(a.name)+'</strong><small>'+(a.uploading?h(tr('上传中…','Uploading…')):h(masFileSizeLabel(a.size)))+'</small></span>'
      +'<button type="button" class="mas-file-rm" data-mas="file-remove" data-index="'+i+'" title="'+h(tr('移除附件','Remove attachment'))+'"'+(a.uploading?' disabled':'')+'>×</button></span>';
  }).join('');
}
function masFileAttachmentsHtml(atts){
  if(!Array.isArray(atts)||!atts.length) return '';
  return '<div class="mas-msg-files">'+atts.map(function(a){
    var url='/_board/api/chat/file?id='+encodeURIComponent(a.id||'');
    if(a.kind==='image'){
      return '<a class="mas-msg-img-link" href="'+h(url)+'" target="_blank" rel="noopener" title="'+h(a.name||'')+'"><img src="'+h(url)+'" alt="'+h(a.name||'')+'" loading="lazy"></a>';
    }
    return '<a class="mas-msg-doc-chip" href="'+h(url)+'" target="_blank" rel="noopener" title="'+h(a.name||'')+'">'+masIcon('file')+'<span>'+h(shortText(a.name||'',32))+'</span><small>'+h(masFileSizeLabel(a.size))+'</small></a>';
  }).join('')+'</div>';
}
function tr(zh,en){ return typeof state!=='undefined' && state.lang==='en' ? en : zh; }
function el(id){ return document.getElementById(id); }
function h(s){ return String(s==null?'':s).replace(/[&<>"']/g,function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]; }); }
function rebuildExpertMap(){ expertMap=Object.create(null); (data.experts||[]).forEach(function(e){ if(e&&e.id) expertMap[e.id]=e; }); expertMap._built=true; }
function expertById(id){ if(!id) return null; if(!expertMap._built) rebuildExpertMap(); return expertMap[id]||((detail&&detail.runs&&detail.runs[0]&&detail.runs[0].teamBrief&&detail.runs[0].teamBrief[id])||null); }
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
    folder:'<path d="M2.2 4.5A1.3 1.3 0 0 1 3.5 3.2h3l1.3 1.5h4.7a1.3 1.3 0 0 1 1.3 1.3v6.2a1.3 1.3 0 0 1-1.3 1.3h-9a1.3 1.3 0 0 1-1.3-1.3Z"/>',
    paperclip:'<path d="M11.5 7.5 7.9 11.1a2.6 2.6 0 0 1-3.7-3.7l4.5-4.5a1.75 1.75 0 0 1 2.5 2.5l-4.4 4.4a.9.9 0 0 1-1.3-1.3l4-4"/>',
    file:'<path d="M4.2 2.2h4.8l3.2 3.2v8.4a1.2 1.2 0 0 1-1.2 1.2H4.2A1.2 1.2 0 0 1 3 13.8V3.4a1.2 1.2 0 0 1 1.2-1.2Z"/><path d="M8.8 2.2v3.4h3.4"/>',
    compress:'<path d="M3 6h10M3 10h10M8 2v4M6 4l2 2 2-2M8 14v-4M6 12l2-2 2 2"/>',
    bolt:'<path d="M9.2 1.8 3.6 8.8h4l-1 5.4 5.8-7.2h-4Z"/>',
    globe:'<circle cx="8" cy="8" r="5.8"/><path d="M2.5 8h11M8 2.2c1.8 1.8 2.6 3.7 2.6 5.8S9.8 12 8 13.8M8 2.2C6.2 4 5.4 5.9 5.4 8s.8 4 2.6 5.8"/>',
    flask:'<path d="M6.2 2.4h3.6M6.8 2.4v3.4L3.4 12.2a1.2 1.2 0 0 0 1.1 1.6h7a1.2 1.2 0 0 0 1.1-1.6L9.2 5.8V2.4"/>',
    clean:'<path d="M3 4.5h10M6.2 4.5V3a.8.8 0 0 1 .8-.8h2a.8.8 0 0 1 .8.8v1.5M4.5 4.5l.6 8.2a1.2 1.2 0 0 0 1.2 1.1h3.4a1.2 1.2 0 0 0 1.2-1.1l.6-8.2M6.8 7.2v3.8M9.2 7.2v3.8"/>'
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
function isNetErr(err){ return !!(err&&(err.status===0||/failed to fetch|networkerror|load failed|timeout|abort/i.test(String(err.message||err)))); }
function fail(error){ var node=el('mas-error'); if(node){ node.hidden=false; node.textContent=isNetErr(error)?tr('网络连接中断，正在重新连接…','Connection interrupted, reconnecting…'):((error&&error.message)?error.message:String(error)); } }
function clearError(){ if(el('mas-error')) el('mas-error').hidden=true; }
function request(route,payload,timeoutMs){
  var run=function(){ return payload===undefined ? fetchJson('/_board/api/collaboration'+route,{headers:headers()},timeoutMs||12000) : postBoard('collaboration'+route,payload,timeoutMs||15000); };
  var handle=function(res,canRetry){
    if(res&&res.ok){ clearError(); return res.body; }
    if(canRetry&&payload===undefined&&(!res||res.status===0)) return new Promise(function(r){setTimeout(r,700);}).then(run).then(function(r2){return handle(r2,false);});
    var e=new Error((res&&res.body&&res.body.error)||(res&&res.error)||tr('请求失败','Request failed')); e.status=res?res.status:0; throw e;
  };
  return run().then(function(res){ return handle(res,true); });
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
    var sendTitle=waiting?tr('发送回复 (Enter 发送 · Ctrl+Enter 换行)','Send reply (Enter · Ctrl+Enter newline)'):(acc?tr('继续下轮并自动结清上轮 (Enter 发送 · Ctrl+Enter 换行)','Next turn & auto-accept (Enter · Ctrl+Enter newline)'):tr('发布任务 (Enter 发送 · Ctrl+Enter 换行)','Publish task (Enter · Ctrl+Enter newline)'));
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
function insertTextareaNewline(ta){
  var s=ta.selectionStart||0, e=ta.selectionEnd||0, v=ta.value||'';
  ta.value=v.slice(0,s)+'\n'+v.slice(e); ta.setSelectionRange(s+1,s+1); autoResizeComposer(ta);
}
function onMentionKeyDown(event){
  if(event.isComposing||event.keyCode===229) return;
  if(event.target.id==='mas-edit-ta'){
    if(event.key==='Escape'){ event.preventDefault(); editingMsgSeq=0; renderMessages(); return; }
    if(event.key==='Enter'){
      if(event.ctrlKey||event.metaKey||event.altKey){ event.preventDefault(); insertTextareaNewline(event.target); return; }
      if(event.shiftKey) return;
      event.preventDefault();
      var sub=document.querySelector('[data-mas="edit-submit"]'); if(sub&&!busy) sub.click();
    }
    return;
  }
  if(event.target.id!=='mas-composer') return;
  var menu=el('mas-mention-menu'), menuOpen=!!(menu&&!menu.hidden), options=menuOpen?menu.querySelectorAll('[data-mas="mention-pick"]'):[];
  if(menuOpen&&event.key==='Escape'){ event.preventDefault(); hideMentionMenu(); return; }
  if(menuOpen&&options.length&&(event.key==='ArrowDown'||event.key==='ArrowUp')){
    event.preventDefault(); mentionMenuIndex=(mentionMenuIndex+(event.key==='ArrowDown'?1:-1)+options.length)%options.length;
    renderMentionMenu(true); el('mas-mention-option-'+mentionMenuIndex).scrollIntoView({block:'nearest'}); return;
  }
  if(menuOpen&&options.length&&(event.key==='Tab'||(event.key==='Enter'&&!event.ctrlKey&&!event.metaKey&&!event.shiftKey&&!event.altKey))){
    event.preventDefault(); pickMention(options[mentionMenuIndex].dataset.id); return;
  }
  if(event.key==='Enter'){
    if(event.ctrlKey||event.metaKey||event.altKey){ event.preventDefault(); hideMentionMenu(); insertTextareaNewline(event.target); return; }
    if(event.shiftKey){ hideMentionMenu(); setTimeout(function(){autoResizeComposer(event.target);},0); return; }
    event.preventDefault(); hideMentionMenu();
    var btn=el('mas-send'); if(btn&&!busy) btn.click();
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
  if(!detail&&roomId&&tab==='rooms'&&window.__masFastHelpers){
    var cd=window.__masFastHelpers.readRoomCache(roomId);
    if(cd){ detail=cd;var cSeq0=roomClearedSeq(cd),rawM=cd.messages||[];messages=cSeq0>0?rawM.filter(function(m){return Number(m&&m.seq||0)>=cSeq0;}):rawM.slice();cursor=messages.length?messages[messages.length-1].seq:0;oldestSeq=messages.length?messages[0].seq:0;hasMoreOlder=!!cd.hasMore||(messages.length<rawM.length);runsList=(cd.runs||[]).slice();runsHasMore=!!cd.runsHasMore;runsOffset=runsList.length;hydrateStickyMentions(cd.room,messages); }
  }
  if(!data.rooms.length&&!detail&&tab!=='experts'){renderLoading();return;}
  render();
  if(tab!=='rooms') return;
  if(roomId&&detail){conversation();var m0=el('mas-more');if(m0)m0.hidden=!hasMoreOlder;lastMessagesSig='';renderMessages('reset');lastInspectorSig='';inspector();}
  else if(roomId&&el('mas-conversation')) el('mas-conversation').innerHTML=empty(tr('正在加载群聊状态…','Loading room status…'));
}
function syncTabButtons(){
  var r=document.querySelector('[data-mas="rooms"]'), e=document.querySelector('[data-mas="experts"]');
  if(r) r.classList.toggle('is-active',tab==='rooms');
  if(e) e.classList.toggle('is-active',tab==='experts');
}
function mount(){
  var root=el('mas-root'); if(!root) return;
  if(!el('mas-workspace')) root.innerHTML='<div class="mas-top"><div class="mas-head"><div class="mas-head-id"><span class="mas-head-mark" aria-hidden="true">'+masIcon('mas')+'</span><div class="mas-head-title-row"><h2>'+tr('多Agent协作','Multi-Agent Collaboration')+'</h2>'+infoTip(tr('主理人编排 · 专家执行 · 独立审计 · 由你验收（支持网关中断断点续跑、图片/文档附件与上下文引用）','Lead orchestration · specialist execution · independent review · your acceptance'))+'</div></div></div>'
    +'<div class="mas-toolbar"><div class="mas-seg" role="tablist">'+button('rooms',tr('任务群聊','Task rooms'),'','rooms')+button('experts',tr('专家与机器人','Experts & bots'),'','experts')+'</div>'+iconBtn('refresh','refresh',tr('刷新群聊与专家','Refresh'))+'</div></div>'
    +'<div id="mas-error" class="mas-error" role="alert" hidden></div><div id="mas-workspace" class="mas-workspace"></div>';
  syncTabButtons();
  if(window.masCtxInit) masCtxInit({getRoomId:function(){return roomId;},getRoomProjectId:function(){return detail&&detail.room&&detail.room.projectId||'';},expandInspector:function(){if(inspectorCollapsed()){saveInspectorCollapsed(false);syncInspectorCollapse();}},syncApprovalPin:function(){var lr=detail&&detail.runs&&detail.runs[0];if(window.masCtxSyncApprovalPin)masCtxSyncApprovalPin(el('mas-inspector'),lr,!!(selectedRunId&&selectedRunDetail&&lr&&selectedRunDetail.id!==lr.id));},findMessageBySeq:findMessageBySeq,findRunById:function(id){return (selectedRunDetail&&selectedRunDetail.id===id?selectedRunDetail:null)||(detail&&detail.runs&&detail.runs.find(function(x){return x.id===id;}))||null;},openModal:openModal,request:request,toast:toast,fail:fail,refreshInspector:function(){lastInspectorSig='';inspector();},shrinkResend:function(){var lr=detail&&detail.runs&&detail.runs[0];var useq=findPrecedingUserSeq(messages.length?messages[messages.length-1].seq:0);if(!lr||!useq)return;var refs=(lr.contextRefs||[]).slice(0,3).map(function(r){return Object.assign({},r,{useCompressed:true});});request('/resend',{roomId:roomId,messageSeq:useq,contextRefs:refs,reviewMode:lr.reviewMode||'review',compressionConfig:gatewayCompressionConfig()}).then(function(){editingMsgSeq=0;cursor=0;oldestSeq=0;hasMoreOlder=false;messages=[];messageProjection=null;lastMessagesSig='';lastInspectorSig='';toast(tr('已缩容并重新发送','Shrunk & resent'));return loadRoom(true);}).catch(fail);}});
  root.onclick=onClick;
  root.onchange=onChange;
  root.oninput=onInput;
  root.onkeydown=onMentionKeyDown;
  if(window.MasHistory) MasHistory.bindActivityTracking(root,function(){return roomId;},checkIdleHistoryHide);
  if(tab==='rooms'){ userScrolledUp=false;forceScrollBottom=true;pinBottomUntil=Date.now()+1200; }
  if(!data.projects.length&&typeof state!=='undefined'&&Array.isArray(state.projectCatalog)&&state.projectCatalog.length) mergeProjects(state.projectCatalog,false);
  paintFast(); load();
  if(!data.projects.length) ensureProjects(false);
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
  if(event.target.id==='mas-exp-search'){ expFilter.q=event.target.value||''; expFilter.page=1; renderExpertSidebarBody(); return; }
  if(window.MasAvatars && event.target.closest && event.target.closest('#mas-expert-form')) MasAvatars.syncLive(avatarCtx);
  if(event.target.id==='mas-attributes'){
    attrSource='json';
    try{ var parsed=parseAttrJson(); renderAttrEditor(attrRowsFromObject(parsed)); showAttrError(''); }catch(err){ showAttrError(err.message||err); }
  }
}
function onChange(event){
  if(window.masCtxHandleChange && window.masCtxHandleChange(event)) return;
  var tid=event.target&&event.target.id;
  if(tid==='mas-file-input'){
    if(event.target.files&&event.target.files.length) masAddFiles(event.target.files);
    event.target.value='';
    return;
  }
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
  syncRoomListUi();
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
function isViewingActiveBottom(){ if(typeof state==='undefined'||state.view!=='collaboration'||document.hidden||tab!=='rooms'||userScrolledUp) return false; var b=el('mas-messages'); return !b||(b.scrollHeight-b.scrollTop-b.clientHeight)<80; }
function roomListCtx(){ return {roomId:roomId,expertById:expertById,name:name,role:role,status:status,projectById:projectById,masIcon:masIcon,projectsRev:projectsRev,lang:typeof state!=='undefined'?state.lang:''}; }
function roomEmptyHtml(){ var c=roleCoverage(), t=tr('先保存主理人、执行专家与审计者，再创建任务群。','Save a lead, worker and reviewer, then create a room.'); if(c.enabled.length&&c.missing.length) t=tr('已有 '+c.enabled.length+' 位启用专家；还缺 '+c.missing.join('、')+'。到「专家与机器人」补齐后再建群。','Have '+c.enabled.length+' enabled experts; missing '+c.missing.join(', ')+'. Create them in Experts & bots first.'); else if(c.enabled.length) t=tr('专家已就绪。点击「建群」创建第一个任务群。','Experts are ready. Use New room to create the first task room.'); return empty(t); }
function renderRoomListHtml(){ var rooms=visibleRooms(), ctx=roomListCtx(); if(!rooms.length) return roomEmptyHtml(); if(window.__masFastHelpers&&window.__masFastHelpers.renderRoomCardHtml) return rooms.map(function(r){ return window.__masFastHelpers.renderRoomCardHtml(r,ctx); }).join(''); return rooms.map(function(r){ var p=r.projectId?projectById(r.projectId):null, pBadge=r.projectId?'<span class="mas-room-proj" title="'+h((p&&p.rootPath)||r.projectId)+'">'+h((p&&(p.label||p.key))||r.projectId)+'</span>':''; return '<button type="button" class="mas-room '+(r.id===roomId?'selected':'')+(r.archived?' is-archived':'')+'" data-mas="open-room" data-id="'+h(r.id)+'"><span class="mas-room-title"><span class="mas-room-ico" aria-hidden="true">'+masIcon('room')+'</span><strong>'+h(r.name)+(r.archived?' <em>'+tr('已归档','Archived')+'</em>':'')+'</strong></span><span>'+h(tr('群主：','Lead: ')+name(r.leadId))+'</span><small class="mas-room-meta"><span>'+r.members.length+' '+tr('位成员','members')+'</span>'+pBadge+'</small></button>'; }).join(''); }
function syncRoomListUi(){ var total=window.MasUnread?MasUnread.syncNavBadge(data.rooms):0, mrBtn=el('mas-mark-all-read'); if(mrBtn) mrBtn.hidden=!(total>0); var archBtn=el('mas-workspace')?el('mas-workspace').querySelector('[data-mas="toggle-archived"]'):null; if(archBtn){ archBtn.classList.toggle('is-active',!!includeArchived); var archTip=includeArchived?tr('隐藏回收站 / 已归档群聊','Hide trash / archived rooms'):tr('回收站 · 显示已删除/归档群聊（可找回）','Trash · Show deleted/archived rooms'); archBtn.title=archTip; archBtn.setAttribute('aria-label',archTip); } var listNode=el('mas-workspace')?document.querySelector('.mas-room-list'):null; if(listNode){ if(window.__masFastHelpers&&window.__masFastHelpers.patchRoomList) window.__masFastHelpers.patchRoomList(listNode,visibleRooms(),roomEmptyHtml(),roomListCtx()); else listNode.innerHTML=renderRoomListHtml(); if(window.MasRoomMenu&&MasRoomMenu.afterRoomListSync) MasRoomMenu.afterRoomListSync(listNode,includeArchived); } }
function markCurrentRoomReadIfAtBottom(){ if(!roomId||!window.MasUnread||!isViewingActiveBottom()) return; if(MasUnread.markRead(roomId,messages.length?messages[messages.length-1].seq:cursor)){ syncRoomListUi(); syncScrollBottomBtn(); } }
function load(){
  clearError();
  var generation=++catalogGeneration;
  var canShort=catalogRev>0&&tab==='rooms'&&detail&&detail.room&&detail.room.id===roomId&&!detail._fromCache;
  var qs='?lite=1&limit='+PAGE_SIZE+(roomId?'&roomId='+encodeURIComponent(roomId):'')+(includeArchived?'&includeArchived=1':'')+(canShort?'&sinceRev='+catalogRev:'');
  return request(qs).then(function(res){
    if(generation!==catalogGeneration) return;
    if(res&&res.unchanged){ if(res.catalogRev) catalogRev=Number(res.catalogRev)||catalogRev; syncRoomListUi(); return; }
    if(res.catalogRev) catalogRev=Number(res.catalogRev)||0;
    var prevProviders=data.providers||[], prevHarnesses=data.harnesses||[];
    data.experts=res.experts||[]; expertMap._built=false;
    data.rooms=res.rooms||[];
    data.permissionModes=res.permissionModes||data.permissionModes||[];
    if(res.roomSummaries&&window.MasUnread) MasUnread.seedSummaries(res.roomSummaries,roomId,isViewingActiveBottom());
    if(res.activeCompactions&&window.MasCompaction&&MasCompaction.hydrateActiveJobs) MasCompaction.hydrateActiveJobs(res.activeCompactions);
    if(res.activeLiveRooms&&window.__abSetActiveLiveRooms) window.__abSetActiveLiveRooms(res.activeLiveRooms);
    if(window.MasCapabilities&&MasCapabilities.seedFromCatalog) MasCapabilities.seedFromCatalog(res);
    if(optionsLoaded){ data.providers=prevProviders; data.harnesses=prevHarnesses; }
    if(res.projects&&res.projects.length) mergeProjects(res.projects,false);
    var vRooms=visibleRooms();
    if((!roomId || !vRooms.some(function(r){return r.id===roomId;}))){
      roomId=vRooms.length?vRooms[0].id:''; if(!roomId) detail=null;
      roomEpoch++; roomRev=0; roomUnreadAnchorSeq=0; messageProjection=null;
    }
    saveRoomId(roomId); writeCache(); syncRoomListUi();
    if(tab==='experts'){
      render();
      ensureOptions(false).then(function(){ if(tab==='experts'&&el('mas-editor')) expertForm(editing||{}); }).catch(fail);
      return;
    }
    var listNode=el('mas-workspace')&&el('mas-conversation')?document.querySelector('.mas-room-list'):null;
    if(listNode && detail && detail.room && detail.room.id===roomId && el('mas-messages')){
      if(res.activeRoom && res.activeRoom.room && res.activeRoom.room.id===roomId){
        var tailMessages=res.activeRoom.messages||[], firstTail=tailMessages[0], lastTail=tailMessages[tailMessages.length-1];
        if(detail._fromCache){
          var cachedLast=messages.length?messages[messages.length-1]:null;
          var sameTail=!!(cachedLast&&lastTail&&cachedLast.seq===lastTail.seq&&String(cachedLast.text||'').length===String(lastTail.text||'').length);
          var srvCleared=roomClearedSeq(res.activeRoom), cacheStaleByClear=(srvCleared>0&&(oldestSeq<srvCleared||roomClearedSeq(detail)!==srvCleared));
          if(sameTail&&!cacheStaleByClear&&(!window.MasHistory||MasHistory.isRecentlyActive(roomId))){
            detail=res.activeRoom;runsList=(res.activeRoom.runs||[]).slice();runsHasMore=!!res.activeRoom.runsHasMore;runsOffset=runsList.length;
            hasMoreOlder=!!res.activeRoom.hasMore;var moreN=el('mas-more');if(moreN)moreN.hidden=!hasMoreOlder;
            lastInspectorSig='';inspector();updateComposerBar();syncMemoryPill();syncContextMeter();syncRoomListUi();
            if(window.MasTaskBanner) MasTaskBanner.sync(detail,{roomId:roomId,messages:messages,qNavCtx:qNavCtx,request:request,loadRoom:loadRoom,name:name,status:status,masIcon:masIcon,fail:fail});
          }else{ applyRoomDetail(res.activeRoom,true,'tail'); }
        }else if(cursor&&firstTail&&cursor<firstTail.seq){ loadRoom(false); }
        else applyRoomDetail(res.activeRoom,false,'after');
      }
      return;
    }
    render();
    if(res.activeRoom&&res.activeRoom.room&&res.activeRoom.room.id===roomId) applyRoomDetail(res.activeRoom,true,'tail');
    else if(tab==='rooms'&&roomId) loadRoom(true);
  }).catch(function(err){ if(generation===catalogGeneration) fail(err); });
}
function render(){
  syncTabButtons();
  if(window.MasCapabilities&&MasCapabilities.ensureToolbarButton) MasCapabilities.ensureToolbarButton();
  var root=el('mas-workspace'); if(!root) return;
  if(tab==='experts'){ if(window.abDialogFsExit) window.abDialogFsExit('collaboration'); renderExperts(root); return; }
  lastInspectorSig='';
  var hasUnr=!!(window.MasUnread&&MasUnread.totalUnread(data.rooms)>0);
  root.innerHTML='<aside class="mas-sidebar"><div class="mas-section-head"><h3>'+tr('任务群聊','Task rooms')+'</h3><div class="mas-head-actions">'+iconBtn('mark-all-read','check',tr('全部标为已读','Mark all read'),'id="mas-mark-all-read"'+(hasUnr?'':' hidden'))+iconBtn('preset-quant','bolt',tr('一键组建科研量化四专家群','One-click Quant 4-Expert Team'))+iconBtn('toggle-archived','archive',includeArchived?tr('隐藏回收站 / 已归档群聊','Hide trash / archived rooms'):tr('回收站 · 显示已删除/归档群聊（可找回）','Trash · Show deleted/archived rooms'),includeArchived?'class="btn sm mas-icon-btn is-active"':'')+iconBtn('new-room','plus',tr('新建任务群聊','New task room'))+'</div></div><div class="mas-room-list">'
    +renderRoomListHtml()
    +'</div></aside><main id="mas-conversation" class="mas-conversation">'+empty(tr('选择或创建群聊','Select or create a room'))+'</main><aside id="mas-inspector" class="mas-inspector">'+empty(tr('执行计划和审计证据将在这里展示','Plans and review evidence appear here'))+'</aside>';
  syncInspectorCollapse();
  if(window.MasRoomMenu&&MasRoomMenu.afterRoomListSync){ var rl=document.querySelector('.mas-room-list'); if(rl) MasRoomMenu.afterRoomListSync(rl,includeArchived); }
}
function renderExpertSidebarBody(){
  var body=el('mas-exp-sidebar-body'); if(!body) return;
  if(window.MasAvatars){ var f=document.activeElement&&document.activeElement.id==='mas-exp-search', p=f?document.activeElement.selectionStart:0; body.innerHTML=MasAvatars.renderSidebarHtml(data.experts,editing&&editing.id,expFilter,role); if(MasAvatars.scheduleSidebarAutoFit) MasAvatars.scheduleSidebarAutoFit(renderExpertSidebarBody); if(f){ var s=el('mas-exp-search'); if(s){ s.focus(); s.setSelectionRange(p,p); } } return; }
  body.innerHTML=data.experts.map(function(e){ return '<button type="button" class="mas-room'+(e.archived?' is-archived':'')+'" data-mas="edit-expert" data-id="'+h(e.id)+'"><strong>'+h(e.name)+(e.archived?' <em>'+tr('已归档','Archived')+'</em>':'')+'</strong><span>'+h(role(e.role)+' · '+e.backend+' · '+(e.permissionMode||'read-only'))+'</span><small>'+h(e.enabled!==false?e.capabilities.join(' / '):tr('已停用','Disabled'))+'</small></button>'; }).join('');
}
function renderExperts(root){
  root.innerHTML='<aside class="mas-sidebar"><div class="mas-section-head"><h3>'+tr('专家库','Expert library')+'</h3><div class="mas-head-actions">'+iconBtn('sync-harnesses','sync',tr('一键导入本机所有可用 CLI/Harness 为执行专家','Import all available local CLI/Harnesses'))+iconBtn('toggle-archived','archive',includeArchived?tr('隐藏已归档','Hide archived'):tr('显示已归档','Show archived'),includeArchived?'class="btn sm mas-icon-btn is-active"':'')+iconBtn('new-expert','plus',tr('新增专家或机器人','New expert or bot'))+'</div></div><div id="mas-exp-sidebar-body"></div></aside><main class="mas-editor" id="mas-editor"></main>';
  renderExpertSidebarBody(); expertForm(editing||{});
}
function permissionOptions(e){
  return window.MasExpertsHelper ? window.MasExpertsHelper.permissionOptions(e) : '';
}
function syncPermissionChoices(value){
  if(window.MasExpertsHelper) window.MasExpertsHelper.syncPermissionChoices(value);
}
function expertForm(e){
  editing=e; attrSource='form'; avatarCtx={avatar:window.MasAvatars?MasAvatars.resolve(e):null,pickerOpen:false,pickerCat:'all',roleFn:role,editing:e,expFilter:expFilter,toast:toast,rerenderSidebar:renderExpertSidebarBody,openForm:expertForm}; renderExpertSidebarBody();
  var modelOptions=data.providers.map(function(p){ return [p.id,(p.name||p.id)+' / '+p.model]; });
  var harnessOptions=data.harnesses.map(function(x){ return [x.id,(x.label||x.id)+' · '+(x.kind||'cli')+(x.effectiveModel?' / '+x.effectiveModel:'')]; });
  if(!harnessOptions.length) harnessOptions=[['',tr('未检测到已安装 CLI/harness','No installed CLI/harness detected')]];
  var presetChips=(window.masPresetData?window.masPresetData().experts:[]);
  var genBox='<details class="mas-prompt-gen"'+(e.id?'':' open')+'><summary><strong>'+h(tr('AI 一键生成专业领域提示词','AI Domain Prompt Generator'))+'</strong><span>'+h(tr('描述目标专家角色或点选预设，调用 API 自动生成专业提示词与能力标签','Describe the specialist or pick a preset to generate prompt & capabilities via API'))+'</span></summary>'
    +'<div class="mas-gen-presets">'+presetChips.map(function(p){ return '<button type="button" class="btn sm mas-preset-chip" data-mas="gen-preset" data-role="'+h(p[1])+'" data-req="'+h(p[3])+'">'+h(p[2])+'</button>'; }).join('')+'</div>'
    +'<div class="mas-gen-grid">'+select(tr('生成用 API 模型','Generator API model'),'mas-gen-provider',modelOptions.length?modelOptions:[['',tr('暂无已启用 API 模型','No enabled API model')]],e.providerId||((modelOptions[0]||[])[0]))
    +'<label class="mas-field mas-wide">'+h(tr('专家领域与职责需求','Domain & responsibility requirements'))+'<textarea id="mas-gen-req" rows="2" maxlength="4000" placeholder="'+h(tr('例如：量化回测防过拟合审计专家，重点核查未来函数、成本后净期望与样本外证据……','e.g., Quant backtest auditor focusing on leakage, net expectancy after cost, and OOS evidence…'))+'"></textarea></label></div>'
    +'<div class="mas-gen-foot">'+button('gen-prompt',tr('生成专业提示词','Generate prompt'),'id="mas-gen-btn" class="btn sm primary"')+'<small id="mas-gen-status" class="mas-field-note"></small></div></details>';
  el('mas-editor').innerHTML='<div class="mas-editor-head"><h3>'+tr(e.id?'编辑专家':'创建专家或机器人',e.id?'Edit expert':'Create expert or bot')+'</h3>'+infoTip(tr('API 凭据只在设置中保存；CLI/harness 只显示已安装且具备受控对话能力的客户端；模型按需探测；危险权限需逐次人工批准。','API credentials stay in Settings. Only installed chat-capable CLI/harness clients appear. Models probe on demand; dangerous permissions require per-call approval.'))+'</div>'
    +(window.MasAvatars?MasAvatars.renderHeroHtml(e,avatarCtx.avatar,avatarCtx.pickerOpen,avatarCtx.pickerCat,role):'')+genBox
    +'<form id="mas-expert-form" class="mas-form">'
    +'<section class="mas-wide mas-form-section"><div class="mas-section-bar"><strong>'+h(tr('基础身份与执行引擎','Identity & Execution Engine'))+'</strong><span>'+h(tr('角色分工、接入方式、模型覆盖与权限档位','Role, connector, model override & permission tier'))+'</span></div><div class="mas-section-grid">'
    +field(tr('名称','Name'),'mas-name',e.name||'','text','required maxlength="60"')
    +select(tr('角色','Role'),'mas-role',[['lead',tr('主理人','Lead')],['worker',tr('执行专家','Worker')],['reviewer',tr('独立审计者','Reviewer')]],e.role||'worker')
    +select(tr('接入方式','Backend'),'mas-backend',[['api','API'],['cli','CLI'],['harness','Harness']],e.backend||'api')
    +'<label class="mas-field">'+h(tr('模型（智能探测）','Model (smart discovery)'))+'<select id="mas-model-choice"></select><input id="mas-model-custom" type="text" maxlength="160" hidden placeholder="'+h(tr('输入自定义模型 ID','Enter a custom model ID'))+'"><small id="mas-model-note" class="mas-field-note"></small></label>'
    +select(tr('API 模型配置','API provider'),'mas-provider',modelOptions,e.providerId||((modelOptions[0]||[])[0]))
    +select('CLI / Harness','mas-harness',harnessOptions,e.harness||(harnessOptions[0]||[])[0])
    +permissionOptions(e)
    +'<div class="mas-field mas-wide">'+h(tr('能力标签（逗号分隔）','Capabilities (comma separated)'))+'<input id="mas-capabilities" type="text" value="'+h((e.capabilities||[]).join(', '))+'" required><div id="mas-cap-suggest-wrap" data-role="'+h(e.role||'worker')+'">'+(window.MasAvatars?MasAvatars.renderCapSuggestionsHtml(e.role||'worker'):'')+'</div></div></div></section>'
    +(window.MasAvatars?MasAvatars.renderTokenSectionHtml(e):field(tr('每次最大输出 token','Max output tokens per call'),'mas-output',e.maxOutputTokens||50000,'number','min="256" max="50000" required'))
    +'<section class="mas-wide mas-form-section"><div class="mas-section-bar"><strong>'+h(tr('提示词与扩展属性','Role Prompt & Custom Attributes'))+'</strong><span>'+h(tr('定义专家思考框架、校验标准与结构化扩展参数','Specialist prompt instructions & structured parameters'))+'</span></div><div class="mas-section-grid">'
    +'<label class="mas-field mas-wide"><span class="mas-prompt-meta"><strong>'+h(tr('角色提示词','Role prompt'))+'</strong><span id="mas-prompt-count">'+String((e.prompt||'').length)+' / 8000</span></span><textarea id="mas-prompt" required rows="7" maxlength="8000">'+h(e.prompt||'')+'</textarea></label>'
    +'<div class="mas-wide mas-attr-block"><span class="mas-attr-title">'+h(tr('自定义属性（图形化，不得含凭据）','Custom attributes (visual editor, no credentials)'))+'</span><div id="mas-attr-editor" class="mas-attr-editor"></div><div class="mas-attr-actions">'+button('attr-add',tr('添加属性','Add attribute'))+'</div><details class="mas-attr-json"><summary>'+h(tr('高级：直接编辑 JSON','Advanced: edit JSON directly'))+'</summary><textarea id="mas-attributes" rows="5" maxlength="4000">'+h(JSON.stringify(e.attributes||{},null,2))+'</textarea><small>'+h(tr('JSON 修改会同步回图形化编辑器；保存前会校验格式。','JSON changes sync back to the visual editor and are validated before saving.'))+'</small></details><p id="mas-attr-error" class="mas-attr-error" hidden></p></div></div></section>'
    +'<div class="mas-wide mas-form-footer"><label class="mas-check mas-enable-switch"><input type="checkbox" id="mas-enabled" '+(e.enabled!==false?'checked':'')+'><span>'+tr('启用此专家','Enable this expert')+'</span></label><div class="mas-actions">'+(e.id?button('archive-expert',e.archived?tr('恢复专家','Unarchive expert'):tr('归档专家','Archive expert'),'data-id="'+h(e.id)+'" data-archived="'+(e.archived?'0':'1')+'"'):'')+'<button type="button" class="btn primary" data-mas="save-expert"><span>'+h(tr('保存专家','Save expert'))+'</span></button></div></div></form>';
  renderAttrEditor(attrRowsFromObject(e.attributes||{}));
  renderBindings();
  if(window.MasSupernova) MasSupernova.enhanceExpertForm(e);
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
function attrRowsFromObject(attrs){ return window.MasExpertsHelper ? window.MasExpertsHelper.attrRowsFromObject(attrs) : []; }
function renderAttrEditor(rows){ if(window.MasExpertsHelper) window.MasExpertsHelper.renderAttrEditor(rows, button); }
function collectAttrRows(){ return window.MasExpertsHelper ? window.MasExpertsHelper.collectAttrRows() : []; }
function rowsToAttributes(rows,strict){ return window.MasExpertsHelper ? window.MasExpertsHelper.rowsToAttributes(rows, strict) : {}; }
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
  var leadId=room.leadId||(window.MasSupernova?MasSupernova.defaultLeadId(enabled,(leadOptions[0]||[])[0]):((leadOptions[0]||[])[0]))||'';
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
  var roomPresets=(window.masPresetData?window.masPresetData().rooms:[]);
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
    +enabled.map(function(e){return '<label class="mas-check mas-member-pick" data-role="'+h(e.role||'worker')+'"><input type="checkbox" name="mas-member" value="'+h(e.id)+'" '+(checkedSet[e.id]?'checked':'')+'><span class="mas-member-pick-av" aria-hidden="true">'+avatarInnerHtml(e,e.name,'expert')+'</span><span class="mas-member-pick-copy"><strong>'+h(e.name)+'</strong><span>'+h(role(e.role))+'</span></span></label>';}).join('')+'</div></fieldset>'
    +roomGenBox
    +area(tr('调度约束与任务标准','Scheduling constraints & acceptance policy'),'mas-instructions',room.instructions||'','rows="4" maxlength="4000"')
    +'<details class="mas-wide mas-advanced"><summary>'+h(tr('高级调度与预算参数（通常保持默认即可）','Advanced scheduling & budget settings (defaults work well)'))+'</summary><div class="mas-advanced-grid">'
    +field(tr('保守 token 总预算','Conservative total token budget'),'mas-budget',room.tokenBudget||524288,'number','min="10000" max="2097152" required')
    +field(tr('累计执行时间上限（秒）','Active time limit (seconds)'),'mas-timeout',room.timeoutSec||900,'number','min="60" max="3600" required')
    +field(tr('计划任务上限','Maximum plan tasks'),'mas-task-limit',room.maxTasks||6,'number','min="1" max="16" required')
    +field(tr('成员互问(@)上限','Peer @ Q&A limit'),'mas-peer-limit',room.maxPeerExchanges!=null?room.maxPeerExchanges:4,'number','min="0" max="12" required')
    +field(tr('自动返工上限','Max repair rounds'),'mas-repair-limit',room.maxRepairRounds||1,'number','min="1" max="5" required')+(window.MasLease?MasLease.roomFieldsHtml(room):'')+(window.MasCompaction?MasCompaction.roomFieldsHtml(room):'')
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
  return request('/room',Object.assign({id:editing.id||'',version:editing.version||0,name:el('mas-room-name').value,
    members:Array.from(document.querySelectorAll('input[name="mas-member"]:checked')).map(function(n){return n.value;}),
    leadId:el('mas-lead').value,reviewerId:el('mas-reviewer').value,projectId:activeGlobalProj()||el('mas-project').value,instructions:el('mas-instructions').value,
    tokenBudget:Number(el('mas-budget').value),timeoutSec:Number(el('mas-timeout').value),maxTasks:Number(el('mas-task-limit').value),
    maxPeerExchanges:Number(el('mas-peer-limit').value),maxRepairRounds:Number(el('mas-repair-limit').value),continuousMode:true
  },window.MasLease?MasLease.readRoomFields():{},window.MasCompaction?MasCompaction.readRoomFields():{})).then(function(res){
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
function roomClearedSeq(d){ return Number((d&&d.contextStats&&d.contextStats.contextClearedUpToSeq)||(d&&d.memory&&d.memory.contextClearedUpToSeq)||0); }
function isRunClearedByContext(run,d){
  if(!run) return false;
  if(['queued','running','awaiting_approval'].indexOf(String(run.status||''))>=0) return false;
  var cs=roomClearedSeq(d), ca=Number((d&&d.memory&&d.memory.contextClearedAt)||0);
  if(cs<=0) return false;
  return Number(run.contextClearedSeq||0)>=cs||(ca>0&&Number(run.updatedAt||0)<=ca+1.5);
}
function applyRoomDetail(res,reset,mode){
  if(!res||res.unchanged||!res.room) return;
  if(res.roomRev&&!res._fromCache) roomRev=Number(res.roomRev)||roomRev;
  if(res.catalogRev&&!res._fromCache) catalogRev=Math.max(catalogRev,Number(res.catalogRev)||0);
  if(res.roomSummary&&window.MasUnread&&!res._fromCache){
    if(reset&&!roomUnreadAnchorSeq){ var ui0=MasUnread.unreadInfo(res.room.id); if(ui0.firstUnreadSeq>0) roomUnreadAnchorSeq=ui0.firstUnreadSeq; }
    MasUnread.updateSingleSummary(res.room.id,res.roomSummary,isViewingActiveBottom());
    if(reset&&isViewingActiveBottom()) MasUnread.markRead(res.room.id,res.roomSummary.lastSeq||0);
  }
  if(res.boundProject&&res.boundProject.key) mergeProjects([res.boundProject],false);
  if(reset){cursor=0;oldestSeq=0;hasMoreOlder=false;hasMoreNewer=false;messages=[];lastInspectorSig='';lastMessagesSig='';selectedRunId='';selectedRunDetail=null;runsList=[];runsHasMore=false;runsOffset=0;messageProjection=null;}
  var incoming=res.messages||[], needTopUp=false;
  if(reset&&mode==='tail'&&!res._fromCache&&window.MasHistory){ var prep=MasHistory.prepareTailLoad(res.room.id,incoming,!!res.hasMore,undefined,roomClearedSeq(res)); incoming=prep.messages; res=Object.assign({},res,{hasMore:prep.hasMoreOlder}); needTopUp=!!prep.needTopUp; }
  else if(mode==='around'&&window.MasHistory){ MasHistory.clearOlderBuffer(res.room.id); }
  if(mode!=='older'&&mode!=='newer') detail=res;
  if(mode==='around'){
    messages=incoming.slice();
    oldestSeq=messages.length?messages[0].seq:0;
    cursor=messages.length?messages[messages.length-1].seq:0;
    hasMoreOlder=!!res.hasMore; hasMoreNewer=!!res.hasNewer;
    messageProjection=null; lastMessagesSig=''; userScrolledUp=true; forceScrollBottom=false; pinBottomUntil=0; programmaticScrollUntil=Math.max(programmaticScrollUntil,Date.now()+1200);
  }else if(mode==='older'){
    var existing={}; messages.forEach(function(m){existing[m.seq]=true;});
    var prepend=incoming.filter(function(m){return !existing[m.seq];});
    messages=prepend.concat(messages);
    if(messages.length){ oldestSeq=messages[0].seq; cursor=Math.max(cursor,messages[messages.length-1].seq); }
    hasMoreOlder=!!res.hasMore;
  }else{
    incoming.forEach(function(m){ if(m.seq>cursor){messages.push(m);cursor=m.seq;} if(!oldestSeq||m.seq<oldestSeq) oldestSeq=m.seq; });
    if(reset){ hasMoreOlder=!!res.hasMore; hasMoreNewer=!!res.hasNewer; }
    else if(mode==='newer'){ hasMoreNewer=incoming.length>=60; }
  }
  if(mode!=='older'&&mode!=='newer'){
    if(!selectedRunId||reset){ runsList=(res.runs||[]).slice(); runsHasMore=!!res.runsHasMore; runsOffset=runsList.length; }
    else if(res.runs&&res.runs.length&&runsList.length){
      if(runsList[0]&&runsList[0].id===res.runs[0].id) runsList[0]=res.runs[0];
      else if(!runsList.some(function(x){return x.id===res.runs[0].id;})) runsList.unshift(res.runs[0]);
    }
  }
  if(reset){ hydrateStickyMentions(res.room,messages); conversation(); }
  if(res.compactionProgress&&window.MasCompaction&&MasCompaction.hydrateProgress) MasCompaction.hydrateProgress(res.compactionProgress);
  var more=el('mas-more'); if(more) more.hidden=!hasMoreOlder;
  if(window.__abHydrateCollabLiveLanes&&!res._fromCache&&!hasMoreNewer) window.__abHydrateCollabLiveLanes(res.room.id,res.liveLanes,res.runs&&res.runs[0],res.activeRuns);
  if(window.__abClearCollabLiveLanes&&!res._fromCache&&(!res.liveLanes||!res.liveLanes.length)&&(!res.activeRuns||!res.activeRuns.length)&&res.runs&&res.runs[0]&&['completed','failed','rejected','cancelled','awaiting_acceptance','awaiting_user'].indexOf(res.runs[0].status)>=0) window.__abClearCollabLiveLanes();
  renderMessages(mode==='older'?'older':(mode==='around'?'around':(reset?'reset':'append')));
  inspector();renderMentionSelection();updateComposerBar();syncMemoryPill();syncContextMeter();syncRoomListUi();if(window.MasTaskBanner) MasTaskBanner.sync(detail,{roomId:roomId,messages:messages,qNavCtx:qNavCtx,request:request,loadRoom:loadRoom,name:name,status:status,masIcon:masIcon,fail:fail});
  if(!hasMoreNewer&&mode!=='older'&&mode!=='around'&&detail&&!detail._fromCache&&window.__masFastHelpers) window.__masFastHelpers.writeRoomCache(detail,messages);
  else if(mode==='older'&&!hasMoreNewer&&detail&&!detail._fromCache&&window.__masFastHelpers&&window.__masFastHelpers.updateFullRoomMessages) window.__masFastHelpers.updateFullRoomMessages(res.room.id,detail,messages,hasMoreOlder);
  if(needTopUp) topUpInitialVisible(res.room.id,roomEpoch,roomStreamVersion);
}
function loadRoom(reset){
  if(!roomId||tab!=='rooms') return Promise.resolve();
  if(!reset&&hasMoreNewer) return Promise.resolve();
  var requested=roomId, epoch=roomEpoch, kind=reset?'reset':'after', requestKey=requested+'|'+kind+'|'+epoch;
  if(roomRequests[requestKey]||(!reset&&roomRequests[requested+'|reset|'+epoch])) return Promise.resolve();
  if(reset){ roomStreamVersion++; roomRev=0; }
  var stream=roomStreamVersion;
  roomRequests[requestKey]=true;
  var qs='/room?id='+encodeURIComponent(requested)+(reset?'&tail=1&limit='+PAGE_SIZE:'&after='+cursor+(roomRev>0?'&sinceRev='+roomRev:''))+(includeArchived?'&includeArchived=1':'');
  return request(qs).then(function(res){
    if(requested!==roomId||epoch!==roomEpoch||stream!==roomStreamVersion) return;
    if(!reset&&hasMoreNewer) return;
    if(res&&res.unchanged){ if(res.roomRev) roomRev=Number(res.roomRev)||roomRev; return; }
    applyRoomDetail(res,reset,reset?'tail':'after');
  }).catch(function(err){
    if(requested===roomId&&epoch===roomEpoch&&stream===roomStreamVersion&&(reset||!isNetErr(err))) fail(err);
  }).finally(function(){delete roomRequests[requestKey];});
}
function topUpInitialVisible(rid,ep,stVer){ if(!window.MasHistory||!MasHistory.ensureInitialVisibleCount) return; MasHistory.ensureInitialVisibleCount({roomId:rid,messages:messages,oldestSeq:oldestSeq,hasMoreOlder:hasMoreOlder,includeArchived:includeArchived,request:request,isStale:function(){return rid!==roomId||ep!==roomEpoch||stVer!==roomStreamVersion;}}).then(function(b){ if(b&&b.messages&&b.messages.length&&rid===roomId&&ep===roomEpoch&&stVer===roomStreamVersion) applyRoomDetail({room:detail.room,messages:b.messages,hasMore:b.hasMore},false,'older'); }).catch(function(){}); }
function loadOlderMessages(){
  if(!roomId||!oldestSeq||!hasMoreOlder) return Promise.resolve();
  var requested=roomId, epoch=roomEpoch, stream=roomStreamVersion, requestKey=requested+'|'+epoch;
  if(olderRequests[requestKey]) return Promise.resolve();
  olderRequests[requestKey]=true;
  if(window.MasHistory) MasHistory.touchRoom(requested);
  var buttonNode=el('mas-more'), beforeSeq=oldestSeq;
  if(buttonNode){ buttonNode.disabled=true; buttonNode.classList.add('is-loading'); buttonNode.textContent=tr('正在加载更早历史…','Loading older messages…'); }
  var p=(window.MasHistory&&MasHistory.fetchOlderBatch)?MasHistory.fetchOlderBatch({roomId:requested,oldestSeq:beforeSeq,hasMoreOlder:hasMoreOlder,includeArchived:includeArchived,request:request,isStale:function(){return requested!==roomId||epoch!==roomEpoch||stream!==roomStreamVersion;}}).then(function(b){ if(!b||requested!==roomId||epoch!==roomEpoch||stream!==roomStreamVersion) return; applyRoomDetail({room:detail.room,messages:b.messages,hasMore:b.hasMore},false,'older'); }):request('/room?id='+encodeURIComponent(requested)+'&before='+beforeSeq+'&limit='+OLDER_PAGE_SIZE+(includeArchived?'&includeArchived=1':'')).then(function(res){ if(requested!==roomId||epoch!==roomEpoch||stream!==roomStreamVersion) return; applyRoomDetail(res,false,'older'); });
  return p.catch(function(err){ if(requested===roomId&&epoch===roomEpoch&&stream===roomStreamVersion) fail(err); }).finally(function(){ delete olderRequests[requestKey]; if(buttonNode&&buttonNode.isConnected&&requested===roomId&&epoch===roomEpoch&&stream===roomStreamVersion){ buttonNode.disabled=false; buttonNode.classList.remove('is-loading'); buttonNode.textContent=tr('加载更早历史消息','Load older messages'); } });
}
function loadNewerMessages(){
  if(!roomId||!cursor||!hasMoreNewer||olderRequests[roomId+'|new']) return Promise.resolve();
  var requested=roomId, epoch=roomEpoch, stream=roomStreamVersion;
  olderRequests[requested+'|new']=true;
  return request('/room?id='+encodeURIComponent(requested)+'&after='+cursor+'&limit=60'+(includeArchived?'&includeArchived=1':'')).then(function(res){
    if(requested!==roomId||epoch!==roomEpoch||stream!==roomStreamVersion) return;
    applyRoomDetail(res,false,'newer');
  }).finally(function(){ delete olderRequests[requested+'|new']; });
}
function loadAroundSeq(targetSeq){
  if(!roomId||!targetSeq) return Promise.resolve();
  roomStreamVersion++; userScrolledUp=true; forceScrollBottom=false; pinBottomUntil=0; programmaticScrollUntil=Math.max(programmaticScrollUntil,Date.now()+1500);
  var requested=roomId, epoch=roomEpoch, stream=roomStreamVersion;
  return request('/room?id='+encodeURIComponent(requested)+'&around='+encodeURIComponent(targetSeq)+'&limit=60'+(includeArchived?'&includeArchived=1':'')).then(function(res){
    if(requested!==roomId||epoch!==roomEpoch||stream!==roomStreamVersion) return;
    applyRoomDetail(res,false,'around');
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
  if(detail&&detail.runs&&detail.runs[0]&&detail.runs[0].id===runId&&!isRunClearedByContext(detail.runs[0],detail)){
    selectedRunId='';selectedRunDetail=null;lastInspectorSig='';inspector();return Promise.resolve();
  }
  return request('/run?id='+encodeURIComponent(runId)).then(function(res){
    selectedRunId=runId;
    selectedRunDetail=res.run||null;
    lastInspectorSig='';
    inspector();
  });
}
function archiveItem(kind,id,archived,opts){
  opts=opts||{};
  return request('/archive',{kind:kind,id:id,archived:archived}).then(function(){
    if(kind==='room'&&archived&&roomId===id){roomId='';detail=null;saveRoomId('');roomEpoch++;roomRev=0;messageProjection=null;}
    if(kind==='room'&&!archived&&opts.openAfter){roomId=id;detail=null;saveRoomId(id);roomEpoch++;roomRev=0;cursor=0;messages=[];messageProjection=null;lastInspectorSig='';lastMessagesSig='';userScrolledUp=false;forceScrollBottom=true;}
    if(kind==='expert'&&archived&&editing&&editing.id===id){editing=null;}
    if(kind==='run'&&selectedRunId===id){selectedRunId='';selectedRunDetail=null;}
    catalogRev=0;
    if(!opts.silentToast) toast(archived?tr('已归档','Archived'):tr('已恢复','Unarchived'));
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
function computeContextMeterStats(){
  var room=(detail&&detail.room)||{}, run=(detail&&detail.runs&&detail.runs[0])||null;
  var srv=(detail&&detail.contextStats)||{};
  var budget=Math.max(4096,Number(srv.tokenBudget||room.tokenBudget||524288));
  var msgCount=Number(srv.messageCount||0), dialogChars=Number(srv.dialogChars||0), estTokens=Number(srv.estTokens||0);
  if(!srv.messageCount&&messages&&messages.length){
    var c=0, ch=0;
    messages.forEach(function(m){ if(m&&m.sender!=='system'){ c++; ch+=String(m.text||'').length; } });
    msgCount=c; dialogChars=ch; estTokens=Math.round(ch*0.48);
  }
  var runTokens=Number(srv.runTokens!=null?srv.runTokens:((run&&run.reservedTokens)||0));
  var activeTokens=Math.max(estTokens,runTokens);
  var usagePct=srv.usagePct!=null?Number(srv.usagePct):Math.min(100,Math.round((activeTokens/budget)*1000)/10);
  return {
    messageCount:msgCount,
    dialogChars:dialogChars,
    estTokens:estTokens,
    runTokens:runTokens,
    activeTokens:activeTokens,
    tokenBudget:budget,
    usagePct:usagePct,
    kbProjectKey:String(srv.kbProjectKey||room.projectId||'_global'),
    compactionEpoch:Number(srv.compactionEpoch!=null?srv.compactionEpoch:((run&&run.compactionEpoch)||0))
  };
}
function contextMeterInnerHtml(st){
  var pct=Math.min(100,Math.max(0,Number(st.usagePct)||0));
  var level=pct>=85?'danger':(pct>=70?'warn':'ok');
  var tokStr=formatTokens(st.activeTokens)+'/'+formatTokens(st.tokenBudget);
  return '<span class="mas-ctx-stat" data-level="'+level+'"><span class="mas-ctx-num">'+h(tokStr)+'</span><span class="mas-ctx-pct">'+h(Math.round(pct)+'%')+'</span></span>'
    +'<span class="mas-ctx-bar"><i style="width:'+Math.min(100,Math.max(st.activeTokens>0?4:0,pct))+'%"></i></span>';
}
function contextMeterTitle(st){
  return tr('当前群聊上下文长度：','Current room context: ')
    +st.activeTokens.toLocaleString()+' / '+st.tokenBudget.toLocaleString()+' tok ('+st.usagePct+'%) · '
    +st.messageCount+tr(' 条对话 · ',' msgs · ')+st.dialogChars.toLocaleString()+tr(' 字',' chars')
    +(st.compactionEpoch>0?' · E'+st.compactionEpoch:'')
    +' · '+tr('绑定知识库：','Bound KB: ')+st.kbProjectKey;
}
function syncContextMeter(){
  var meter=el('mas-ctx-meter'), group=el('mas-ctx-group');
  if(!meter||!detail) return;
  if((window.MasCompaction&&MasCompaction.isCompacting&&MasCompaction.isCompacting(roomId))||(group&&group.getAttribute('data-compact-done')==='1')){ MasCompaction.syncTopMeterForRoom(roomId); return; }
  var st=computeContextMeterStats();
  var pct=Math.min(100,Math.max(0,Number(st.usagePct)||0));
  var level=pct>=85?'danger':(pct>=70?'warn':'ok');
  meter.innerHTML=contextMeterInnerHtml(st);
  meter.title=contextMeterTitle(st);
  if(group) group.setAttribute('data-level',level);
}
function cleanMemText(raw){
  var s=String(raw||'').trim();
  if(!s) return '';
  var stripped=s;
  if(/^```/.test(stripped)) stripped=stripped.replace(/^```(?:json)?\s*/i,'').replace(/```\s*$/,'').trim();
  if(stripped.charAt(0)==='{'&&/"summary"\s*:/.test(stripped.slice(0,160))){
    try{
      var obj=JSON.parse(stripped);
      if(obj&&typeof obj.summary==='string'&&obj.summary.trim()) return obj.summary.trim();
    }catch(e){
      var m=stripped.match(/"summary"\s*:\s*"((?:\\.|[^"\\])*)(?:"|$)/);
      if(m&&m[1]) return m[1].replace(/\\n/g,'\n').replace(/\\"/g,'"').replace(/\\\\/g,'\\').trim();
    }
  }
  return s;
}
function renderRichBubbleText(body){
  var raw=String(body||'');
  var html=(typeof cgRenderMarkdown==='function')?cgRenderMarkdown(raw,false):h(raw);
  if(window.masEnhanceRichHtml) html=window.masEnhanceRichHtml(html);
  if(!detail||raw.indexOf('@')<0) return html;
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
  if(window.MasConcurrent&&MasConcurrent.updateTimerPill(pill,detail,{formatDuration:formatDuration})) return;
  var r=detail.runs&&detail.runs[0];
  if(!r||isRunClearedByContext(r,detail)){ pill.hidden=true; return; }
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
  var run=(detail.runs||[])[0];
  if(isRunClearedByContext(run,detail)) run=null;
  var acc=!!(run&&run.status==='awaiting_acceptance');
  var isFailed=!!(run&&(run.status==='failed'||run.status==='interrupted'||run.status==='rejected'));
  var isRunning=!!(run&&['queued','running','awaiting_approval'].indexOf(run.status)>=0);
  if(bar) bar.hidden=!acc;
  if(failBar){
    if(window.MasRecovery){ MasRecovery.syncFailedBar(failBar,isFailed?run:null,detail); }
    else{
      failBar.hidden=!isFailed;
      var isInterrupted=!!(run&&run.status==='interrupted');
      failBar.classList.toggle('is-interrupted',isInterrupted);
      var errSpan=failBar.querySelector('.mas-failed-msg');
      if(errSpan&&isFailed){ var doneCalls=Object.keys(run.calls||{}).length; errSpan.textContent=isInterrupted?(tr('执行已中断','Interrupted')+(doneCalls?tr('（已保留 '+doneCalls+' 步产出）',' ('+doneCalls+' steps kept)'):'')+'：'+shortText(run.error||tr('网关已重启，可从断点继续','Gateway restarted; resume from checkpoint'),84)):(tr('上轮执行失败：','Last run failed: ')+shortText(run.error||tr('任务中断','Interrupted'),84)); }
      var resumeBtn=failBar.querySelector('[data-mas="resume-direct"]'), resendBtn=failBar.querySelector('[data-mas="resend-latest"]');
      if(resumeBtn){ resumeBtn.classList.toggle('primary',isInterrupted); var lblSpan=resumeBtn.querySelector('span:last-child'); if(lblSpan) lblSpan.textContent=isInterrupted?tr('从断点继续','Resume checkpoint'):tr('重跑本步','Retry step'); }
      if(resendBtn) resendBtn.classList.toggle('primary',!isInterrupted);
    }
    if(window.masCtxSyncTimeoutBtn) masCtxSyncTimeoutBtn(failBar,isFailed?run:null);
    if(window.MasLease) MasLease.syncFailedBar(failBar,isFailed?run:null);if(window.MasCompaction) MasCompaction.syncFailedBar(failBar,isFailed?run:null);
  }
  if(stopBtn) stopBtn.hidden=!isRunning;
  var btn=el('mas-send');
  if(btn){
    var sendTitle=run&&run.status==='awaiting_user'?tr('发送回复 (Enter 发送 · Ctrl+Enter 换行)','Send reply (Enter · Ctrl+Enter newline)'):(acc?tr('继续下轮并自动结清上轮 (Enter 发送 · Ctrl+Enter 换行)','Next turn & auto-accept (Enter · Ctrl+Enter newline)'):tr('发布任务 (Enter 发送 · Ctrl+Enter 换行)','Publish task (Enter · Ctrl+Enter newline)'));
    btn.title=sendTitle;
    btn.setAttribute('aria-label',sendTitle);
  }
  if(window.MasConcurrent) MasConcurrent.syncComposer(detail,{stopBtn:stopBtn,sendBtn:btn});
  if(window.MasRecovery&&MasRecovery.syncComposer) MasRecovery.syncComposer(roomId,detail,request,fail);
  var tip=el('mas-compose-tip');
  if(tip){
    var tipText=run&&run.status==='awaiting_user'
      ?tr('可直接回复群主，也可 @ 一位或多位专家先补充证据；结果交回群主判断，审计仍保持独立。（Enter 发送，Ctrl+Enter 换行）','Reply to the lead or @ specialists for evidence. Their results return to the lead; review stays independent. (Enter to send, Ctrl+Enter for newline)')
      :tr('不提及成员时由群主智能调度；专家间支持主动 @ 互问核验；多轮对话自动压缩沉淀记忆。（Enter 发送，Ctrl+Enter 换行）','Auto-routed by lead; specialists can @ each other proactively; memory distills across turns. (Enter to send, Ctrl+Enter for newline)');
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
  if(!roomId || !window.masOpenMemoryModal) return Promise.resolve();
  return window.masOpenMemoryModal({
    roomId:roomId, detail:detail, request:request, openModal:openModal,
    computeContextMeterStats:computeContextMeterStats, cleanMemText:cleanMemText,
    formatTokens:formatTokens, syncMemoryPill:syncMemoryPill,
    refreshInspector:function(){ lastInspectorSig=''; inspector(); },
    compressRoomMemory:compressRoomMemory, fail:fail, toast:toast,
    openCompactModal:function(){
      var cr=detail&&detail.runs&&detail.runs[0];
      if(window.MasCompaction) MasCompaction.openCompactModal(cr,roomId,request,gatewayCompressionConfig,function(){return loadRoom(false);},fail,computeContextMeterStats());
    }
  });
}
function headerRosterInnerHtml(room,run){
  if(!room||!window.MasAvatars||!MasAvatars.renderHeaderStackHtml) return '';
  var members=(room.members||[]).map(expertById).filter(Boolean).sort(function(a,b){return ({lead:0,worker:1,reviewer:2}[a.role]||1)-({lead:0,worker:1,reviewer:2}[b.role]||1);});
  var live=window.__abGetCollabLiveExperts?window.__abGetCollabLiveExperts(room.id):Object.create(null);
  if(run&&run.inFlight&&run.inFlight.expertId&&['queued','running','awaiting_approval'].indexOf(run.status)>=0) live[run.inFlight.expertId]=true;
  return MasAvatars.renderHeaderStackHtml(members,live,role);
}
function conversation(){
  var room=detail.room, run=(detail.runs||[])[0], waiting=run&&run.status==='awaiting_user', acc=run&&run.status==='awaiting_acceptance';
  var memCount=memoryPillLabel();
  var gp=activeGlobalProj(), headProjectSelect='<select id="mas-head-project" class="cg-project-picker mas-head-project'+(room.projectId?' pinned':'')+'" aria-label="'+h(tr('绑定项目','Bind project'))+'" title="'+h(gp?gpLockTitle(gp):(room.projectId?projectPathNote(room.projectId):tr('快捷绑定本地项目（切换即生效）','Quick bind project (applies immediately)')))+'"'+((projectUpdating||gp)?' disabled':'')+(gp?' data-global-locked="1"':'')+'>'+projectOptionsHtml(room.projectId||'')+'</select>';
  var composeTipText=waiting
    ?tr('可直接回复群主，也可 @ 一位或多位专家先补充证据；结果交回群主判断，审计仍保持独立。（Enter 发送，Ctrl+Enter 换行）','Reply to the lead or @ specialists for evidence. Their results return to the lead; review stays independent. (Enter to send, Ctrl+Enter for newline)')
    :tr('不提及成员时由群主智能调度；专家间支持主动 @ 互问核验；多轮对话自动压缩沉淀记忆。（Enter 发送，Ctrl+Enter 换行）','Auto-routed by lead; specialists can @ each other proactively; memory distills across turns. (Enter to send, Ctrl+Enter for newline)');
  var ctxSt=computeContextMeterStats(), ctxLvl=ctxSt.usagePct>=85?'danger':(ctxSt.usagePct>=70?'warn':'ok');
  var ctxMeterHtml='<div class="mas-ctx-group" id="mas-ctx-group" data-level="'+ctxLvl+'"><span id="mas-ctx-meter" class="mas-ctx-meter" role="button" tabindex="0" data-mas="compact-meter" title="'+h(contextMeterTitle(ctxSt)+' · '+tr('点击查看进度或自定义压缩档位','Click for progress or custom compaction'))+'">'+contextMeterInnerHtml(ctxSt)+'</span><button type="button" class="mas-ctx-compact-btn" id="mas-ctx-compact-btn" data-mas="compact-quick" title="'+h(tr('一键后台无损压缩当前群聊（不打断前端操作；原文自动归档至知识库）','Quick background lossless compact (non-blocking; raw archived to KB)'))+'" aria-label="'+h(tr('一键后台压缩当前群聊上下文','Quick background compact room context'))+'">'+masIcon('compress')+'</button><button type="button" class="mas-ctx-clear-btn" id="mas-ctx-clear-btn" data-mas="context-clear-modal" title="'+h(tr('归档并清空或直接清空当前上下文','Archive & clear or directly clear current context'))+'" aria-label="'+h(tr('清空当前上下文','Clear current context'))+'">'+masIcon('clean')+'</button></div>';
  el('mas-conversation').innerHTML='<div class="mas-chat-head"><div class="mas-chat-head-left"><span class="mas-chat-room-badge" aria-hidden="true">'+masIcon('rooms')+'</span><div class="mas-chat-head-copy"><h3>'+h(room.name)+'</h3><p>'+h(tr('主理人：','Lead: ')+name(room.leadId)+' · '+tr('独立审计：','Reviewer: ')+name(room.reviewerId))+'</p></div><div class="mas-head-roster-host" id="mas-head-roster-host">'+headerRosterInnerHtml(room,run)+'</div></div><div class="mas-head-actions">'+headProjectSelect+'<span id="mas-run-timer" class="mas-run-timer" hidden></span>'+ctxMeterHtml+'<button type="button" class="btn sm mas-icon-btn mas-inspector-toggle" id="mas-inspector-toggle" data-mas="toggle-inspector" aria-controls="mas-inspector" aria-expanded="true" title="'+h(inspectorToggleLabel(inspectorCollapsed()))+'">'+inspectorToggleHtml(inspectorCollapsed())+'</button><button type="button" class="btn sm mas-mem-pill" id="mas-mem-pill" data-mas="open-memory" title="'+h(memoryPillTitle())+'"><span class="mas-btn-ico" aria-hidden="true">'+masIcon('brain')+'</span>'+(memCount?'<span class="mas-mem-count">'+h(memCount)+'</span>':'')+'</button>'+iconBtn('edit-room','sliders',tr('成员与约束设置','Members & policy settings'))+'<button type="button" class="btn sm mas-icon-btn" id="mas-toggle-fullscreen" data-dialog-fs-toggle="collaboration" aria-pressed="false" title="'+h(tr('浏览器区域全屏','Viewport fullscreen'))+'" aria-label="'+h(tr('浏览器区域全屏','Viewport fullscreen'))+'"></button></div></div>'
    +'<div id="mas-task-banner" class="mas-task-banner" hidden></div>'
    +'<button class="btn sm mas-more-btn" type="button" data-mas="more-older" id="mas-more" hidden>'+tr('加载更早历史消息','Load older messages')+'</button>'
    +'<div class="mas-messages-stage"><div id="mas-messages" class="mas-messages" role="log" aria-label="'+tr('群聊记录','Room messages')+'"></div>'
    +'<nav id="mas-qnav" class="mas-qnav" aria-label="'+h(tr('问题导航','Question navigator'))+'" hidden></nav>'
    +'<button type="button" id="mas-scroll-bottom" class="mas-scroll-bottom" data-mas="scroll-bottom" title="'+h(tr('回到底部','Jump to latest'))+'" aria-label="'+h(tr('回到底部','Jump to latest'))+'" hidden>'+masIcon('arrowDown')+'</button></div>'
    +'<div id="mas-continue-bar" class="mas-continue-bar" '+(acc?'':'hidden')+'><span>'+h(tr('上一轮已交付 · 发送消息将自动结清并开始下轮','Previous turn delivered · sending continues cleanly'))+'</span><div class="mas-continue-actions">'+button('accept',tr('✓ 验收','✓ Accept'))+iconBtn('compress-memory','brain',tr('提炼群聊记忆','Distill memory'))+'</div></div>'
    +'<div id="mas-failed-bar" class="mas-failed-bar" hidden><span class="mas-failed-msg"></span><div class="mas-continue-actions">'+button('resend-latest',tr('回退重发','Rollback & resend'),'class="btn sm primary"','resend')+button('resume-direct',tr('继续','Resume'))+iconBtn('cancel','stop',tr('取消任务','Cancel run'))+'</div></div>'
    +'<form class="mas-composer" id="mas-send-form"><div id="mas-attach-bar" class="cg-attach-bar mas-attach-bar" hidden></div><div id="mas-file-bar" class="mas-file-bar" hidden></div><input type="file" id="mas-file-input" hidden multiple accept="image/*,.pdf,.txt,.md,.markdown,.json,.csv,.tsv,.yaml,.yml,.xml,.html,.htm,.css,.js,.ts,.tsx,.jsx,.vue,.py,.java,.go,.rs,.c,.cpp,.h,.hpp,.sh,.bat,.ps1,.sql,.log,.conf,.ini,.env,.toml,.docx,.xlsx,.pptx,.zip"><div class="mas-mention-bar"><button type="button" class="btn sm mas-mention-trigger mas-icon-btn" id="mas-mention-open" data-mas="mention-open" title="'+h(tr('选择 @ 专家或 @全体执行专家','Mention @ specialist or @All'))+'" aria-label="'+h(tr('选择 @ 专家','Mention specialist'))+'">'+masIcon('at')+'</button><button type="button" class="btn sm mas-mention-trigger mas-file-btn" id="mas-file-btn" data-mas="file-pick" title="'+h(tr('上传图片或文档（支持粘贴截图、拖拽文件；支持 PNG/JPG/PDF/DOCX/XLSX/代码/日志等）','Attach images or documents (paste screenshots or drag & drop)'))+'"><span class="mas-btn-ico" aria-hidden="true">'+masIcon('paperclip')+'</span><span id="mas-file-btn-label">'+h(tr('图片/文档','Attach'))+'</span></button><button type="button" class="btn sm mas-mention-trigger" data-mas-ctx="open-picker" title="'+h(tr('引用 Harness 上下文或任务板任务','Cite Harness context or board task'))+'">'+h(tr('+ 引用上下文','+ Cite'))+'</button><button type="button" class="btn sm mas-mention-trigger'+(localStorage.getItem('allharness.mas.web.'+roomId)==='1'?' is-active':'')+'" id="mas-web-toggle" data-mas="toggle-web-research" aria-pressed="'+(localStorage.getItem('allharness.mas.web.'+roomId)==='1'?'true':'false')+'" title="'+h(tr('开启后自动联网检索最新论文、新闻与公开资料注入专家上下文','Auto federated web search before dispatch'))+'"><span class="mas-web-dot" aria-hidden="true"></span><span class="mas-btn-ico" aria-hidden="true">'+masIcon('globe')+'</span><span>'+h(tr('联网取证','Web'))+'</span><span class="mas-web-badge">'+(localStorage.getItem('allharness.mas.web.'+roomId)==='1'?h(tr('已开','ON')):h(tr('未开','OFF')))+'</span></button><div class="mas-mention-selection" id="mas-mention-selection" aria-live="polite"></div></div>'
    +'<div id="mas-mention-menu" class="mas-mention-menu" role="listbox" aria-label="'+tr('选择群成员','Choose room member')+'" hidden></div>'
    +'<label class="mas-sr" for="mas-composer">'+tr('任务要求','Task requirements')+'</label><textarea id="mas-composer" maxlength="12000" rows="2" aria-controls="mas-mention-menu" aria-expanded="false" aria-autocomplete="list" placeholder="'+(waiting?tr('回复主理人澄清问题；支持粘贴截图/拖拽文档（Enter 发送，Ctrl+Enter 换行）…','Reply to the lead; paste screenshots or drop files (Enter to send, Ctrl+Enter for newline)…'):tr('输入任务目标、数据来源、验收标准；支持粘贴截图/拖拽文档，输入 @ 选择专家（Enter 发送，Ctrl+Enter 换行）…','Describe objective & criteria; paste/drop images & docs, type @ for specialists (Enter to send, Ctrl+Enter for newline)…'))+'"></textarea>'
    +'<div class="mas-compose-foot"><span id="mas-compose-tip" class="mas-info-ico" tabindex="0" title="'+h(composeTipText)+'" aria-label="'+h(composeTipText)+'">'+masIcon('info')+'</span><div class="mas-compose-btns">'+iconBtn('stop-run','stop',tr('停止当前执行','Stop running task'),'id="mas-stop-btn" class="btn sm mas-icon-btn mas-stop-btn" hidden')+'<button type="button" class="btn sm mas-icon-send" data-mas="send" id="mas-send" title="'+h(tr('发布任务 (Enter 发送 · Ctrl+Enter 换行)','Publish task (Enter · Ctrl+Enter newline)'))+'" aria-label="'+h(tr('发布任务','Publish task'))+'">'+masIcon('send')+'</button></div></div></form>';
  var formNode=el('mas-send-form'), compNode=el('mas-composer');
  formNode.onsubmit=function(e){e.preventDefault();};
  if(compNode){
    compNode.onpaste=function(e){
      var dt=e.clipboardData; if(!dt) return;
      var imgs=[];
      if(dt.files&&dt.files.length){
        Array.prototype.forEach.call(dt.files,function(f){ if(f) imgs.push(f); });
      }else if(dt.items&&dt.items.length){
        Array.prototype.forEach.call(dt.items,function(it){ if(it&&it.kind==='file'){ var f=it.getAsFile(); if(f) imgs.push(f); } });
      }
      if(imgs.length){ e.preventDefault(); masAddFiles(imgs); }
    };
  }
  formNode.ondragover=function(e){
    if(e.dataTransfer&&Array.prototype.indexOf.call(e.dataTransfer.types||[],'Files')>=0){
      e.preventDefault(); formNode.classList.add('is-dragover');
    }
  };
  formNode.ondragleave=function(e){
    if(e.target===formNode||!formNode.contains(e.relatedTarget)) formNode.classList.remove('is-dragover');
  };
  formNode.ondrop=function(e){
    formNode.classList.remove('is-dragover');
    if(e.dataTransfer&&e.dataTransfer.files&&e.dataTransfer.files.length){
      e.preventDefault(); masAddFiles(e.dataTransfer.files);
    }
  };
  var msgBox=el('mas-messages');
  if(msgBox){
    if(!msgBox._masScrollBound){
      msgBox._masScrollBound=true;
      msgBox.addEventListener('scroll',function(){
        var dist=msgBox.scrollHeight-msgBox.scrollTop-msgBox.clientHeight;
        if(Date.now()>programmaticScrollUntil){ if(dist>60){userScrolledUp=true;pinBottomUntil=0;} else if(dist<36) userScrolledUp=false; }
        if(scrollRaf) return;
        scrollRaf=requestAnimationFrame(function(){ scrollRaf=0; syncScrollBottomBtn(); syncQuestionNavActive(); if(!userScrolledUp) markCurrentRoomReadIfAtBottom(); });
      },{passive:true});
    }
    if(window.__masFastHelpers) window.__masFastHelpers.attachScrollStabilizer(msgBox,function(){ return !userScrolledUp&&(Date.now()<pinBottomUntil||(msgBox.scrollHeight-msgBox.scrollTop-msgBox.clientHeight)<160); },function(){ userScrolledUp=true;pinBottomUntil=0; },function(){ programmaticScrollUntil=Math.max(programmaticScrollUntil,Date.now()+260);msgBox.scrollTop=msgBox.scrollHeight;syncScrollBottomBtn();syncQuestionNavActive(); });
    if(window.MasQNav&&MasQNav.attachAutoLoad) MasQNav.attachAutoLoad(msgBox,{hasMoreOlder:function(){return hasMoreOlder;},canLoadOlder:function(){return !!hasMoreOlder&&!!oldestSeq;},isLoadingOlder:function(){return !!(roomId&&olderRequests[roomId+'|'+roomEpoch]);},loadOlder:loadOlderMessages,canLoadNewer:function(){return !!hasMoreNewer&&!!cursor;},loadNewer:loadNewerMessages,isProgrammatic:function(){return Date.now()<programmaticScrollUntil;},onUserActivity:function(){if(window.MasHistory&&roomId)MasHistory.touchRoom(roomId);}});
  }
  renderMentionSelection();masRenderFileBar();updateComposerBar();syncInspectorCollapse();if(window.abDialogFsSync) window.abDialogFsSync();
  if(window.MasCompaction&&MasCompaction.syncTopMeterForRoom) MasCompaction.syncTopMeterForRoom(roomId);
  if(window.masCtxOnConversationRendered) masCtxOnConversationRendered(roomId);if(window.MasWebResearch) MasWebResearch.mount(roomId);
  if(window.MasCapabilities&&MasCapabilities.ensureRoomMcpPicker) MasCapabilities.ensureRoomMcpPicker(room);
  if(window.MasSupernova) MasSupernova.enhanceConversationHeader(room);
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
  var s=String(step||''), fixed={clarify:tr('需求澄清','Clarify'),'clarify-reply':tr('澄清回复','Clarification reply'),'lead-reply':tr('群主回复','Lead reply'),consult:tr('专家咨询','Expert consult'),dispatch:tr('调度派发','Dispatch'),plan:tr('任务拆解','Plan'),review:tr('独立审计','Review'),repair:tr('定向返工','Repair'),error:tr('错误','Error'),pivot:tr('自动换思路','Strategy pivot'),fallback:tr('自动切备选引擎','Auto fallback'),handoff:tr('阶段交棒','Step handoff'),verify:tr('实测验证','Verified'),replan:tr('动态重规划','Dynamic replan'),fork:tr('换专家分叉','Step fork'),skill:tr('技能沉淀','Skill learned'),synthesize:tr('综合交付','Synthesis'),'peer-ask':tr('成员互问','Peer @ ask'),'peer-reply':tr('@回复','Peer reply'),'peer-refine':tr('吸收修订','Refined'),memory:tr('记忆提炼','Memory'),compact:tr('智能压缩','Compaction'),'context-clear':tr('清空上下文','Context cleared'),'auto-accept':tr('自动结清','Auto-accept'),resume:tr('断点恢复','Resumed'),lease:tr('租约续期','Lease extended'),tool:tr('工具调用','Tool call'),thinking:tr('思考推理','Thinking'),'cli-plan':tr('执行计划','Plan'),'quant-gate':tr('量化门禁','Quant gate'),'web-search':tr('联网取证','Web search')}[s];
  if(fixed) return fixed;
  // 带轮次/任务编号的步骤键给出可读标签，避免把 clarify-consult:1:2 这类内部键直接显示给用户。
  var cut=s.indexOf(':'), prefix=cut>=0?s.slice(0,cut):'';
  if(prefix==='clarify') return tr('需求澄清 #','Clarify #')+s.slice(cut+1).replace(':retry',tr(' (重试)',' (retry)'));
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
  return m.sender==='system'&&m.step!=='error'&&m.step!=='compact'&&m.step!=='context-clear'&&(!!m.agentId||!!m.step||/^(开始|完成|Start|Done)\s/.test(String(m.text||'')));
}
function processEntryHtml(m){
  var label=m.step?stepTitle(m.step):'', dur=m.durationSec>0?'<span class="mas-entry-dur">'+h(formatDuration(m.durationSec))+'</span>':'', stepAttr=m.step?' data-step="'+h(m.step)+'"':'';
  return '<div class="mas-process-entry"'+stepAttr+'><time>'+h(new Date(m.createdAt*1000).toLocaleTimeString())+'</time><div>'+(label||dur?'<div class="mas-process-entry-head">'+(label?'<strong>'+h(label)+'</strong>':'')+dur+'</div>':'')+'<p>'+h(m.text)+'</p></div></div>';
}
function masViewCtx(){
  return {computeProcessDuration:computeProcessDuration,formatDuration:formatDuration,shortText:shortText,foldChevron:foldChevron,expertById:expertById,name:name,role:role,expertHue:expertHue,avatarInnerHtml:avatarInnerHtml,masIcon:masIcon,senderTitle:senderTitle,stepTitle:stepTitle,splitThoughtText:splitThoughtText,thoughtFoldHtml:thoughtFoldHtml,renderRichBubbleText:renderRichBubbleText,formatTokens:formatTokens,masFileAttachmentsHtml:masFileAttachmentsHtml,messageOptions:messageOptions,detail:detail};
}
function processFoldHtml(items,agentKey){return window.masMsgViews?window.masMsgViews.processFoldHtml(items,agentKey,masViewCtx()):'';}
function pendingBubbleHtml(agentId,items,runId){return window.masMsgViews?window.masMsgViews.pendingBubbleHtml(agentId,items,masViewCtx(),runId):'';}
function messageHtml(m,procEntries,ctx){return window.masMsgViews?window.masMsgViews.messageHtml(m,procEntries,ctx,masViewCtx()):'';}
function newMessageProjection(root){
  return {root:root,room:roomId,lang:typeof state!=='undefined'?state.lang:'',processed:0,baseRows:[],agentOrder:[],agentGroups:{},generic:null,rows:[],rowByKey:{},foldOpen:{},running:false,liveAgent:'',livePairs:{},activeRunMap:{}};
}
function rowSnapshot(row){
  var ctx=row.type==='message'?rowMessageCtx(row.message):null;
  var latestRun=detail&&detail.runs&&detail.runs[0], actSt=window.MasConcurrent?MasConcurrent.collectActiveRunState(detail):null;
  var pair=(row.type==='pending'&&row.runId&&actSt&&actSt.livePairs)?actSt.livePairs[row.runId+':'+row.agentId]:null;
  var progKey=pair?String(pair.progress||''):((row.type==='pending'&&latestRun&&latestRun.inFlight&&latestRun.inFlight.expertId===row.agentId)?String(latestRun.inFlight.progress||''):'');
  var ctxKey=ctx?[ctx.isEditing?1:0,ctx.isLastUserFailed?1:0,ctx.isLatestError?1:0,ctx.hasPrevUser?1:0,ctx.isUnreadStart?1:0].join(':'):progKey;
  return {type:row.type,firstSeq:row.firstSeq,lastSeq:row.lastSeq,count:row.count,agentId:row.agentId||'',runId:row.runId||'',ctxKey:ctxKey};
}
function sameRowSnapshot(row,snap){
  var next=rowSnapshot(row);
  return !!snap&&snap.type===next.type&&snap.firstSeq===next.firstSeq&&snap.lastSeq===next.lastSeq&&snap.count===next.count&&snap.agentId===next.agentId&&snap.runId===next.runId&&snap.ctxKey===next.ctxKey;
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
function updateAgentTailRow(group,running,liveAgents,livePairs){
  if(!group.row) group.row={key:'agenttail-'+group.items[0].seq,items:group.items,agentId:group.agentId,runId:group.runId||''};
  group.row.type=(window.MasConcurrent&&MasConcurrent.isGroupLive)?(MasConcurrent.isGroupLive(group,running,liveAgents,livePairs)?'pending':'agentfold'):((running&&liveAgents&&liveAgents[group.agentId])?'pending':'agentfold');
  mutateProcessRow(group.row);
}
function isGroupCompleted(g){var l=g&&g.items&&g.items[g.items.length-1];return !!(l&&/^(完成|Done)\s/.test(String(l.text||'')));}
function flushAgentGroup(st,key){
  var g=st.agentGroups[key]; if(!g) return;
  delete st.agentGroups[key];
  st.baseRows.push({type:'agentfold',key:'agenttail-'+g.items[0].seq,items:g.items,agentId:g.agentId,runId:g.runId||'',firstSeq:g.items[0].seq,lastSeq:g.items[g.items.length-1].seq,count:g.items.length});
}
function ensureAgentGroup(st,m,running,liveAgent,livePairs){
  var id=m.agentId, rid=m.runId||'', gk=(window.MasConcurrent&&MasConcurrent.agentGroupKey)?MasConcurrent.agentGroupKey(rid,id):(rid?(rid+':'+id):id), group=st.agentGroups[gk];
  if(group&&isGroupCompleted(group)&&/^(开始|Start)\s/.test(String(m.text||''))){flushAgentGroup(st,gk);group=null;}
  if(!group){group=st.agentGroups[gk]={key:gk,runId:rid,agentId:id,items:[],row:null};if(st.agentOrder.indexOf(gk)<0)st.agentOrder.push(gk);}
  group.items.push(m);
  updateAgentTailRow(group,running,liveAgent,livePairs);
}
function consumeAgentGroup(st,agentId,runId){
  var gk=(window.MasConcurrent&&MasConcurrent.agentGroupKey)?MasConcurrent.agentGroupKey(runId,agentId):(runId?(runId+':'+agentId):agentId), group=st.agentGroups[gk];
  if(!group&&runId){ gk=agentId; group=st.agentGroups[gk]; }
  if(!group) return null;
  delete st.agentGroups[gk];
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
      if(m.agentId) ensureAgentGroup(st,m,st.running,st.liveAgent,st.livePairs);
      else ensureGenericRow(st,m);
      changed=true;
      continue;
    }
    st.generic=null;
    if(m.sender==='user'){st.agentOrder.slice().forEach(function(gk){var g=st.agentGroups[gk];if(g&&(!window.MasConcurrent||!MasConcurrent.shouldFlushGroupOnUser||MasConcurrent.shouldFlushGroupOnUser(g,m,st.activeRunMap)))flushAgentGroup(st,gk);});}
    else{st.agentOrder.slice().forEach(function(gk){var g=st.agentGroups[gk];if(g&&(g.agentId!==m.sender||(m.runId&&g.runId&&g.runId!==m.runId))&&isGroupCompleted(g))flushAgentGroup(st,gk);});}
    var procItems=consumeAgentGroup(st,m.sender,m.runId);
    st.baseRows.push(makeMessageRow(m,procItems));
    changed=true;
  }
  st.processed=messages.length;
  st.agentOrder.forEach(function(gk){
    var group=st.agentGroups[gk];
    if(!group) return;
    var before=group.row&&group.row.type;
    updateAgentTailRow(group,st.running,st.liveAgent,st.livePairs);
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
  var lr=detail&&(detail.runs||[])[0], sq=Number(m.seq)||0, cSeq=roomClearedSeq(detail);
  var isFailed=!!(lr&&!isRunClearedByContext(lr,detail)&&(lr.status==='failed'||lr.status==='interrupted'||lr.status==='rejected')&&!(cSeq>0&&sq<=cSeq));
  return {isEditing:!!(editingMsgSeq&&sq===Number(editingMsgSeq)),isLastUserFailed:!!(isFailed&&_msgCtxMeta.lastUserSeq&&sq===_msgCtxMeta.lastUserSeq),isLatestError:!!(isFailed&&_msgCtxMeta.lastErrorSeq&&sq===_msgCtxMeta.lastErrorSeq),hasPrevUser:!!(_msgCtxMeta.firstUserSeq&&_msgCtxMeta.firstUserSeq<sq),isUnreadStart:!!(roomUnreadAnchorSeq>0&&sq===roomUnreadAnchorSeq)};
}
function rowHtml(row){
  if(row.type==='message') return messageHtml(row.message,row.items.length?row.items:null,rowMessageCtx(row.message));
  if(row.type==='process') return processFoldHtml(row.items);
  if(row.type==='agentfold') return processFoldHtml(row.items,true);
  return pendingBubbleHtml(row.agentId,row.items,row.runId);
}
function fillLazyFold(details,st){
  if(!details||details.dataset.lazyProcess!=='1') return;
  var items=details._masProcessItems||[], extra=details._masExtraThoughts||[];
  var body=details.querySelector('.mas-process-body');
  if(body&&(items.length||extra.length)){
    body.innerHTML=(window.masMsgViews&&window.masMsgViews.renderProcessBody)?window.masMsgViews.renderProcessBody(items,extra,masViewCtx()):items.map(processEntryHtml).join('');
    delete details.dataset.lazyProcess;
    if(st&&st.foldOpen) body.querySelectorAll('details[data-fold-key]').forEach(function(sub){if(st.foldOpen[sub.dataset.foldKey||''])sub.open=true;});
  }
}
function prepareRowFolds(st,node,row){
  if(!node||!node.querySelectorAll) return;
  var extra=(row&&row.message)?(row.message._split||(row.message._split=splitThoughtText(row.message.text))).thoughts:[];
  if(row&&((row.items&&row.items.length)||(extra&&extra.length))){
    node.querySelectorAll('details[data-lazy-process]').forEach(function(details){details._masProcessItems=row.items||[];details._masExtraThoughts=extra||[];});
  }
  node.querySelectorAll('details[data-fold-key]').forEach(function(details){
    var key=details.dataset.foldKey||'';
    if(st.foldOpen[key]){
      fillLazyFold(details,st);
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
  if(details.open){st.foldOpen[key]=true;fillLazyFold(details,st);}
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
  if(window.MasConcurrent) MasConcurrent.decorateRowNode(node,row);
  if(row.type==='pending'&&window.__abHasLiveExpert&&window.__abHasLiveExpert(row.agentId,roomId,row.runId)) node.hidden=true;
  if(row.type==='message'&&roomUnreadAnchorSeq>0&&Number(row.message.seq)===roomUnreadAnchorSeq){
    node.classList.add('has-unread-divider');
    var uDiv=document.createElement('div'); uDiv.className='mas-unread-divider'; uDiv.setAttribute('role','separator'); uDiv.innerHTML='<span>'+h(tr('NEW · 以下为最新未读消息','NEW · Unread messages'))+'</span>';
    node.insertBefore(uDiv,node.firstChild);
  }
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
    if(child.id==='mas-live-lanes') return;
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
  if(!oldRows.length) Array.prototype.slice.call(root.children).forEach(function(ch){ if(ch.id!=='mas-live-lanes') ch.remove(); });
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
  programmaticScrollUntil=Math.max(programmaticScrollUntil,Date.now()+260); root.scrollTop=Math.max(0,target);
}
function syncScrollBottomBtn(){
  var box=el('mas-messages'), sb=el('mas-scroll-bottom');
  if(!box||!sb) return;
  var dist=box.scrollHeight-box.scrollTop-box.clientHeight, unread=(roomId&&window.MasUnread)?MasUnread.unreadInfo(roomId).count:0;
  var show=!!(hasMoreNewer||dist>100||unread>0);
  if(sb.hidden===show) sb.hidden=!show;
  if(show){
    var showBadge=userScrolledUp&&unread>0, sig=showBadge?('u:'+unread):'plain';
    if(sb.dataset.sbSig!==sig){ sb.dataset.sbSig=sig; sb.classList.toggle('has-unread',showBadge); sb.innerHTML=showBadge?('<span class="mas-sb-unread">'+h((unread>99?'99+':unread)+tr(' 条新消息',' new'))+'</span>'+masIcon('arrowDown')):masIcon('arrowDown'); }
  }
}
function scrollMessagesToBottom(smooth){
  if(hasMoreNewer){ hasMoreNewer=false; userScrolledUp=false; forceScrollBottom=true; loadRoom(true); return; }
  var box=el('mas-messages'); if(!box) return;
  userScrolledUp=false;forceScrollBottom=false;pinBottomUntil=Date.now()+1200;programmaticScrollUntil=Date.now()+650;
  var perf=document.documentElement.dataset.perf||'full', dist=box.scrollHeight-box.scrollTop-box.clientHeight;
  if(smooth&&perf==='full'&&dist<box.clientHeight*1.5&&box.scrollTo){
    box.scrollTo({top:box.scrollHeight,behavior:'smooth'});
  }else{
    box.scrollTop=box.scrollHeight;
    var tries=0;
    (function settle(){
      requestAnimationFrame(function(){
        if(box.isConnected&&!userScrolledUp&&box.scrollHeight-box.scrollTop-box.clientHeight>2&&tries++<3){
          programmaticScrollUntil=Date.now()+400;box.scrollTop=box.scrollHeight;settle();
        }else{
          syncScrollBottomBtn();syncQuestionNavActive();
        }
      });
    })();
  }
  markCurrentRoomReadIfAtBottom(); syncScrollBottomBtn(); syncQuestionNavActive();
}
function qNavCtx(){
  var cSeq=roomClearedSeq(detail), qIdx=(detail&&Array.isArray(detail.questionIndex))?detail.questionIndex:[];
  if(cSeq>0&&oldestSeq>=cSeq) qIdx=qIdx.filter(function(q){ return q&&Number(q.seq||0)>cSeq; });
  return {detail:detail,questionIndex:qIdx,messages:messages,shortText:shortText,masIcon:masIcon,hasMoreNewer:hasMoreNewer,loadAroundSeq:loadAroundSeq,getCtx:qNavCtx,onError:fail,flushHead:function(b){if(messageProjection&&messageProjection.pendingHeadRows&&messageProjection.pendingHeadRows.length&&window.__masFastHelpers)window.__masFastHelpers.flushHeadRows(messageProjection,b,headBackfillOps(b));},beforeJump:function(){userScrolledUp=true;forceScrollBottom=false;pinBottomUntil=0;programmaticScrollUntil=Math.max(programmaticScrollUntil,Date.now()+1200);},afterJump:syncScrollBottomBtn};
}
function syncQuestionNavActive(){ if(window.MasQNav) MasQNav.syncActive(qNavCtx()); }
function renderQuestionNav(){ if(window.MasQNav) MasQNav.render(qNavCtx()); }
function headBackfillOps(root){
  return {
    createRowNode:createRowNode,captureAnchor:captureMessageAnchor,restoreScroll:restorePrependScroll,
    isCurrent:function(s){return s===messageProjection;},isUserScrolledUp:function(){return userScrolledUp;},
    snapBottom:function(){programmaticScrollUntil=Math.max(programmaticScrollUntil,Date.now()+260);root.scrollTop=root.scrollHeight;syncScrollBottomBtn();syncQuestionNavActive();}
  };
}
function renderMessages(mode){
  var root=el('mas-messages'); if(!root) return;
  if(window.MasRecovery&&Array.isArray(messages)) messages=MasRecovery.dedupErrorMessages(messages);
  bindMessageToggle(root);
  var latestRun=detail&&(detail.runs||[])[0], actSt=window.MasConcurrent?MasConcurrent.collectActiveRunState(detail):null, liveAgents=actSt?actSt.liveAgents:Object.create(null);
  if(!actSt){ if(latestRun&&latestRun.inFlight&&latestRun.inFlight.expertId) liveAgents[latestRun.inFlight.expertId]=true; if(latestRun&&latestRun.inFlightMap) Object.keys(latestRun.inFlightMap).forEach(function(ik){ var it=latestRun.inFlightMap[ik]; if(it&&it.expertId) liveAgents[it.expertId]=true; }); }
  var liveAgent=Object.keys((actSt&&Object.keys(actSt.livePairs||{}).length)?actSt.livePairs:liveAgents).sort().join(',');
  var running=actSt?actSt.running:(latestRun&&['queued','running','awaiting_approval'].indexOf(latestRun.status)>=0);
  var lastMsg=messages.length?messages[messages.length-1]:null, lang=typeof state!=='undefined'?state.lang:'';
  var lu=0, le=0, fu=0;
  for(var mi=0;mi<messages.length;mi++){ var mt=messages[mi], ms=Number(mt.seq)||0; if(mt.sender==='user'){ if(!fu) fu=ms; lu=ms; } else if(mt.sender==='system'&&mt.step==='error') le=ms; }
  _msgCtxMeta={lastUserSeq:lu,lastErrorSeq:le,firstUserSeq:fu};
  var sig=[roomId,lang,messages.length,lastMsg?lastMsg.seq:0,lastMsg?String(lastMsg.text||'').length:0,running?1:0,liveAgent,latestRun?latestRun.id:'',latestRun?latestRun.status:'',roomClearedSeq(detail),editingMsgSeq,roomUnreadAnchorSeq].join('|');
  if(sig===lastMessagesSig&&root.firstElementChild){ if(forceScrollBottom) scrollMessagesToBottom(false); return; }
  var shouldScrollBottom=(mode==='reset')||forceScrollBottom||!userScrolledUp;
  var fresh=!messageProjection||messageProjection.root!==root||messageProjection.room!==roomId||messageProjection.lang!==lang;
  var st=fresh?newMessageProjection(root):messageProjection;
  messageProjection=st; st.running=!!running; st.liveAgent=liveAgents; st.livePairs=(actSt&&actSt.livePairs)||Object.create(null); st.activeRunMap=(actSt&&actSt.activeRunMap)||Object.create(null);
  if(mode==='older'&&window.__masFastHelpers&&st.pendingHeadRows&&st.pendingHeadRows.length) window.__masFastHelpers.flushHeadRows(st,root,headBackfillOps(root));
  var anchor=mode==='older'?captureMessageAnchor(root):null;
  var fullRebuild=mode==='older'||fresh||messages.length<st.processed, changed=false, hasDeferredHead=false;
  if(fullRebuild){
    resetProjectionScan(st); st.pendingHeadRows=[];
    changed=scanProjectionMessages(st,0);
    var rows=projectionRows(st);
    if(!rows.length){
      if(!root.querySelector('#mas-live-lanes')) root.innerHTML=empty(tr('向群主发布第一个任务。它会先澄清关键歧义；简单任务直接派发，复杂任务先设计执行计划。','Publish a task to the lead. It clarifies ambiguity first, dispatches simple work directly, and designs complex work before execution.'));
      st.rows=[];st.rowByKey={};
    }else if(changed||!st.rows.length){
      if(mode!=='older'&&mode!=='around'&&rows.length>INITIAL_RENDER_ROWS&&window.__masFastHelpers){
        st.pendingHeadRows=rows.slice(0,rows.length-INITIAL_RENDER_ROWS);
        reconcileMessageRows(st,root,rows.slice(rows.length-INITIAL_RENDER_ROWS));
        hasDeferredHead=true;
      }else{ reconcileMessageRows(st,root,rows); }
    }
  }else{
    if(window.__masFastHelpers&&st.pendingHeadRows&&st.pendingHeadRows.length) window.__masFastHelpers.flushHeadRows(st,root,headBackfillOps(root));
    var oldBaseLength=st.baseRows.length;
    changed=scanProjectionMessages(st,st.processed);
    if(changed||!st.rows.length){
      var start=Math.max(0,oldBaseLength-1), suffix=st.baseRows.slice(start).concat(activeTailRows(st));
      reconcileMessageRowsSuffix(st,root,suffix,start);
    }
  }
  lastMessagesSig=sig; renderQuestionNav();
  if(window.__abSyncPendingHidden) window.__abSyncPendingHidden();
  if(window.MasConcurrent) MasConcurrent.afterRenderMessages(root,detail,messages,{mode:mode,shouldScrollBottom:shouldScrollBottom,scrollBottom:scrollMessagesToBottom});
  if(mode==='older'&&anchor){ restorePrependScroll(root,st,anchor); syncScrollBottomBtn(); syncQuestionNavActive(); }
  else if(shouldScrollBottom){ scrollMessagesToBottom(false); }
  else{ syncScrollBottomBtn(); syncQuestionNavActive(); }
  if(hasDeferredHead&&window.__masFastHelpers) window.__masFastHelpers.scheduleHeadBackfill(st,root,headBackfillOps(root));
}
function clarificationHtml(r){
  var rounds=(r&&r.clarification&&r.clarification.rounds)||[];
  if(!rounds.length) return '';
  return '<h4>'+tr('需求澄清与专家咨询','Clarification & expert consult')+'</h4><div class="mas-consult">'+rounds.map(function(item,index){
    var consulted=Object.keys(item.consultations||{});
    return '<div class="mas-consult-round"><div class="mas-consult-head"><strong>'+h(tr('第 ','Round ')+(index+1)+tr(' 轮',''))+'</strong>'+(consulted.length?'<span>'+h(consulted.map(name).join(' · '))+'</span>':'')+'</div><p class="mas-consult-q">'+h(item.question||'')+'</p>'+(item.answer?'<p class="mas-consult-a">'+h(item.answer)+'</p>':'<p class="mas-note">'+h(tr('等待你的回复','Awaiting your reply'))+'</p>')+consulted.map(function(id){return '<details class="mas-consult-item"><summary>'+h(name(id)+tr('：咨询结论',': evidence'))+'</summary><pre class="mas-json">'+h(String(item.consultations[id]||''))+'</pre></details>';}).join('')+'</div>';
  }).join('')+'</div>';
}
function phaseBarHtml(r){
  var phases=[['clarify',tr('澄清','Clarify')],['execute',tr('执行/互问','Execute')],['review',tr('审计','Review')],['acceptance',tr('交付','Deliver')]];
  var cur=r.phase||'clarify';if(cur==='repair')cur='review';if(cur==='synthesize')cur='acceptance';
  var idx=phases.findIndex(function(p){return p[0]===cur;});if(idx<0)idx=0;
  return '<div class="mas-phase-bar">'+phases.map(function(p,i){return '<span class="mas-phase-step '+(i<idx?'done':(i===idx?'active':''))+'">'+h(p[1])+'</span>';}).join('')+'</div>';
}
function reviewHtml(rev,run){try{return window.masCtxReviewHtml?window.masCtxReviewHtml(rev,run):'';}catch(e){return '<div class="mas-review-card"><p class="mas-note">'+h(tr('评审结论渲染失败：','Review render failed: ')+(e&&e.message||e))+'</p></div>';}}
function peerExchangesHtml(exchanges){
  if(!Array.isArray(exchanges)||!exchanges.length) return '';
  return '<h4>'+tr('成员互问 (@)','Peer @ Q&A')+' ('+exchanges.length+')</h4><div class="mas-peer-list">'+exchanges.map(function(ex){return '<div class="mas-peer-item"><strong>@'+h(ex.fromName||'')+' → @'+h(ex.toName||'')+'</strong>'+(ex.blocking?' <span class="mas-peer-blk">'+h(tr('阻塞','Blocking'))+'</span>':'')+'<p>'+h(shortText(ex.question,140))+'</p></div>';}).join('')+'</div>';
}
function inspector(){
  var hrHost=el('mas-head-roster-host');
  if(hrHost&&detail&&detail.room) hrHost.innerHTML=headerRosterInnerHtml(detail.room,detail.runs&&detail.runs[0]);
  var root=el('mas-inspector'); if(!root||!detail||root.hidden) return;
  var pane=window.masCtxEnsureInspectorShell?masCtxEnsureInspectorShell(root,detail.room.id):root;
  var room=detail.room, project=room.projectId?projectById(room.projectId):null;
  var latest=detail.runs&&detail.runs[0];
  var r=(selectedRunId&&selectedRunDetail&&selectedRunDetail.id===selectedRunId)?selectedRunDetail:latest;
  var isHistorical=!!(r&&latest&&r.id!==latest.id), isClearedCurrent=!selectedRunId&&isRunClearedByContext(r,detail);
  if(window.masCtxSyncApprovalPin) masCtxSyncApprovalPin(root,r,isHistorical);
  var secNode=pane.querySelector('[data-mas-active-sec]');
  if(secNode&&r) secNode.textContent=window.MasLease?MasLease.leaseSummary(r):(Math.ceil(r.activeSeconds||0)+' / '+(r.room?r.room.timeoutSec:0));
  var runProject=r&&r.project;
  var mem=detail.memory||{}, comp=detail.compressor||{};
  var sig=JSON.stringify([
    room.id,room.version,room.projectId,project?project.rootPath:'',project?project.available:'',projectsRev,projectUpdating?1:0,
    room.members,r?r.id:'',r?r.status:'',r?r.phase:'',
    r?r.reservedTokens:0,r?r.repairRound:0,r?r.error:'',r?!!r.archived:false,r&&r.room?r.room.timeoutSec:0,r?r.autoExtendCount||0:0,r?r.manualExtendCount||0:0,r?r.compactionEpoch||0:0,r?r.autoCompactCount||0:0,r?r.manualCompactCount||0:0,r?!!r.needsManualCompact:false,
    r&&r.inFlight?r.inFlight.key:'',r&&r.pendingApproval?r.pendingApproval.key:'',
    r&&r.tasks?r.tasks.length:0,r&&r.results?Object.keys(r.results).length:0,
    r&&r.peerExchanges?r.peerExchanges.length:0,
    r&&r.calls?Object.keys(r.calls).length:0,r&&r.review?1:0,r&&r.writeBacks?Object.keys(r.writeBacks).length:0,
    mem.version||0,mem.updatedAt||0,mem.contextClearedUpToSeq||0,isClearedCurrent?1:0,comp.model||'',
    (r&&r.clarification&&r.clarification.rounds||[]).map(function(x){return [x.answer?1:0,Object.keys(x.consultations||{}).map(function(k){return k+':'+String(x.consultations[k]||'').length;}).join(',')];}),
    runsList.length,runsHasMore,selectedRunId,typeof state!=='undefined'?state.lang:''
  ]);
  if(sig===lastInspectorSig && pane.firstElementChild) return;
  lastInspectorSig=sig;
  var memberList=room.members.map(expertById).filter(Boolean);
  memberList.sort(function(a,b){var priority={lead:0,worker:1,reviewer:2};return (priority[a.role]||0)-(priority[b.role]||0);});
  if(window.masRenderInspectorBody){
    pane.innerHTML=window.masRenderInspectorBody({
      room:room,mem:mem,comp:comp,r:isClearedCurrent?null:r,isClearedCurrent:isClearedCurrent,project:project,runProject:runProject,gp:activeGlobalProj(),
      isHistorical:isHistorical,runsList:runsList,runsHasMore:runsHasMore,detailRuns:detail.runs||[],activeRuns:detail.activeRuns||[],
      memberList:memberList,projectUpdating:projectUpdating,button:button,iconBtn:iconBtn,masIcon:masIcon,
      empty:empty,status:status,phaseBarHtml:phaseBarHtml,formatDuration:formatDuration,
      computeRunThinkingSec:computeRunThinkingSec,stepTitle:stepTitle,name:name,peerExchangesHtml:peerExchangesHtml,
      clarificationHtml:clarificationHtml,reviewHtml:reviewHtml,shortText:shortText,avatarInnerHtml:avatarInnerHtml,
      expertHue:expertHue,role:role,mentionBackend:mentionBackend,projectOptionsHtml:projectOptionsHtml,
      gpLockTitle:gpLockTitle
    });
    if(window.MasDagUi&&MasDagUi.enhanceInspectorDom){
      MasDagUi.enhanceInspectorDom(pane,{room:room,r:r,project:project,name:name,status:status,request:request,loadRoom:loadRoom,toast:toast,fail:fail});
    }
  }
}
function send(){
  var composer=el('mas-composer'), latest=detail.runs&&detail.runs[0], prep={cancel:false,ctx:{contextRefs:[],reviewMode:'normal',signature:''},autoAccept:!!(latest&&latest.status==='awaiting_acceptance')};
  var pendingFiles=masRoomFiles(roomId);
  if(pendingFiles.some(function(a){ return a&&a.uploading; })){
    return Promise.reject(new Error(tr('附件正在上传中，请稍候完成后再发送','Attachments are still uploading, please wait')));
  }
  var readyFiles=pendingFiles.filter(function(a){ return a&&a.id; }).map(function(a){
    return {id:a.id,name:a.name,mime:a.mime,kind:a.kind,size:a.size,sha256:a.sha256||''};
  });
  try{ if(window.masCtxPrepareSend) prep=masCtxPrepareSend(roomId,composer,latest); }catch(e){}
  if(prep.cancel&&!readyFiles.length) return prep.error?Promise.reject(new Error(prep.error)):Promise.resolve();
  var ctx=prep.ctx||{contextRefs:[],reviewMode:'normal',signature:''};
  if(!String((composer&&composer.value)||'').trim()&&!(ctx.contextRefs&&ctx.contextRefs.length)&&!readyFiles.length){if(composer)composer.focus();return Promise.reject(new Error(tr('请输入任务要求或添加图片/文档附件','Enter task requirements or attach files')));}
  autoResizeComposer(composer);
  var autoAccept=prep.autoAccept, ids=selectedMentionIds();
  if(ids.filter(function(id){return id!==detail.room.leadId&&id!==detail.room.reviewerId;}).length>detail.room.maxTasks) throw new Error(tr('提及的专家超过本群任务上限。','Mentioned specialists exceed this room’s task limit.'));
  var compCfg=gatewayCompressionConfig(), filesSig=readyFiles.map(function(a){return a.id;}).join(','), webFlag=!!(el('mas-web-toggle')&&el('mas-web-toggle').classList.contains('is-active')), lhFlag=!!(window.MasRecovery&&MasRecovery.isLongHorizon(roomId,detail)), fingerprint=JSON.stringify([roomId,composer.value,ids,autoAccept,ctx.signature,filesSig,compCfg,webFlag,lhFlag]);
  if(fingerprint!==retryPayload){retryId='';retryPayload=fingerprint;}
  retryId=retryId||((window.crypto&&crypto.randomUUID)?crypto.randomUUID():Date.now().toString(36)+Math.random().toString(36).slice(2));
  var targetRoom=roomId, targetEpoch=roomEpoch, sentText=composer.value;
  saveStickyForRoom(targetRoom,ids.filter(function(id){return id!==detail.room.leadId;}));
  userScrolledUp=false;forceScrollBottom=true;
  var webBtn=el('mas-web-toggle'), webEnabled=!!(webBtn&&webBtn.classList.contains('is-active')), concSend=!!(window.MasConcurrent&&MasConcurrent.shouldSendConcurrent(detail)), accList=(window.MasConcurrent&&MasConcurrent.collectActiveRunState(detail).pendingAcceptanceRuns)||[];
  if(!concSend&&accList.length) autoAccept=true;
  var sendPayload={roomId:targetRoom,requestId:retryId,text:sentText,mentionIds:ids,autoAcceptPrevious:autoAccept,concurrent:concSend,contextRefs:ctx.contextRefs,reviewMode:ctx.reviewMode,fileAttachments:readyFiles,webResearch:webEnabled,compressionConfig:compCfg};
  if(lhFlag) sendPayload.longHorizon=true;
  return request('/send',sendPayload).then(function(){
    retryId='';retryPayload='';if(window.masCtxClearRoomAttachments)masCtxClearRoomAttachments(targetRoom);
    masClearRoomFiles(targetRoom);
    if(targetRoom!==roomId||targetEpoch!==roomEpoch) return;
    if(composer.isConnected&&composer.value===sentText){composer.value='';autoResizeComposer(composer);}
    hideMentionMenu();renderMentionSelection();return loadRoom(false);
  }).catch(function(err){
    if(err&&err.status===409&&/请求编号|上下文/.test(String(err.message||''))){retryId='';retryPayload='';throw new Error(tr('引用上下文或请求已变更，已重新生成发送编号，请再点一次发送。','Context changed; request ID reset, please click Send again.'));}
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
function control(action,targetRunId){
  var actStC=window.MasConcurrent?MasConcurrent.collectActiveRunState(detail):null;
  var r=targetRunId?((actStC&&actStC.pendingAcceptanceRuns||[]).concat(detail&&detail.runs||[]).find(function(x){return x&&x.id===targetRunId;})):((action==='accept'&&actStC&&actStC.pendingAcceptanceRuns&&actStC.pendingAcceptanceRuns[0])||(detail&&detail.runs&&detail.runs[0])); if(!r) return Promise.resolve();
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
  if(copyCode){var wrap=copyCode.closest('.cg-code-wrap'),pre=wrap&&wrap.querySelector('pre code, pre');if(pre)copyToClipboard(pre.textContent||'').then(function(){var prev=copyCode.textContent;copyCode.textContent=tr('已复制','Copied');setTimeout(function(){if(copyCode.isConnected)copyCode.textContent=prev;},1400);});return;}
  var perm=event.target.closest('[data-perm-choice]');
  if(perm){if(!perm.disabled)syncPermissionChoices(perm.dataset.permChoice);return;}
  var b=event.target.closest('[data-mas]');
  if(!b){if(el('mas-mention-menu')&&!event.target.closest('#mas-composer')&&!event.target.closest('#mas-mention-menu'))hideMentionMenu();return;}
  var action=b.dataset.mas; clearError();
  if(window.MasConcurrent&&MasConcurrent.handleClick(action,b,{roomId:roomId,detail:detail,openModal:openModal,selectedMentionIds:selectedMentionIds,gatewayCompressionConfig:gatewayCompressionConfig,selectHistoryRun:selectHistoryRun,request:request,loadRoom:loadRoom,toast:toast,fail:fail})) return;
  if(action==='toggle-web-research'){if(window.MasWebResearch){MasWebResearch.toggle(b,roomId);}else{var on=b.classList.toggle('is-active');b.setAttribute('aria-pressed',on?'true':'false');try{localStorage.setItem('allharness.mas.web.'+roomId,on?'1':'0');}catch(e){}}return;}
  if(action==='compact-quick'&&window.MasCompaction&&MasCompaction.startQuickCompaction){MasCompaction.startQuickCompaction(detail&&detail.runs&&detail.runs[0],roomId,request,gatewayCompressionConfig,function(){return loadRoom(false);},fail,computeContextMeterStats());return;}
  if(action==='compact-meter'&&window.MasCompaction&&MasCompaction.handleMeterClick){MasCompaction.handleMeterClick(detail&&detail.runs&&detail.runs[0],roomId,request,gatewayCompressionConfig,function(){return loadRoom(false);},fail,computeContextMeterStats());return;}
  if(action==='compact-modal'&&window.MasCompaction){MasCompaction.openCompactModal(detail&&detail.runs&&detail.runs[0],roomId,request,gatewayCompressionConfig,function(){return loadRoom(false);},fail,computeContextMeterStats());return;}
  if(action==='compress-memory'&&window.MasCompaction&&MasCompaction.startBackgroundMemoryDistill){MasCompaction.startBackgroundMemoryDistill(roomId,request,gatewayCompressionConfig,function(){return loadRoom(false);},fail);return;}
  if(busy) return;
  if(window.MasAvatars && MasAvatars.handleAction(action,b,avatarCtx)) return;
  if(action==='toggle-inspector'){var collapsed=!inspectorCollapsed();saveInspectorCollapsed(collapsed);syncInspectorCollapse();if(!collapsed){lastInspectorSig='';inspector();}return;}
  if(action==='mention-open'){
    var input=el('mas-composer'); if(!input) return;
    var start=input.selectionStart, end=input.selectionEnd, before=input.value.slice(0,start);
    if(!mentionQuery()||el('mas-mention-menu').hidden){var prefix=before&&!/[\s(（，,]/.test(before.slice(-1))?' ':'';input.value=before+prefix+'@'+input.value.slice(end);input.setSelectionRange(start+prefix.length+1,start+prefix.length+1);}
    input.focus();mentionMenuIndex=0;renderMentionMenu(true);renderMentionSelection();return;
  }
  if(action==='mention-pick'){pickMention(b.dataset.id);return;}
  if(action==='mention-remove'){removeMentionIds([b.dataset.id]);renderMentionSelection();hideMentionMenu();el('mas-composer').focus();return;}
  if(action==='mention-clear'){saveStickyForRoom(roomId,[]);renderMentionSelection();el('mas-composer').focus();return;}
  if(action==='mention-quick'){insertMentionById(b.dataset.id);return;}
  if(action==='file-pick'){var fi=el('mas-file-input');if(fi)fi.click();return;}
  if(action==='file-remove'){masRemoveFile(b.dataset.index);return;}
  if(action==='check-all-workers'){document.querySelectorAll('#mas-room-form input[name="mas-member"]').forEach(function(cb){cb.checked=true;});return;}
  if(action==='rooms'||action==='experts'){
    tab=action;editing=null;roomEpoch++;render();
    if(tab==='rooms'&&detail&&detail.room&&el('mas-conversation')){userScrolledUp=false;forceScrollBottom=true;conversation();renderMessages('reset');inspector();syncInspectorCollapse();}
    if(tab==='experts')ensureOptions(false).then(function(){if(tab==='experts'&&el('mas-editor'))expertForm(editing||{});}).catch(fail);
    else load();
    return;
  }
  if(action==='refresh'){optionsLoaded=false;ensureProjects(true);load();return;}
  if(action==='new-expert'){expertForm({});ensureOptions(false).then(function(){if(tab==='experts'&&el('mas-editor'))expertForm(editing||{});}).catch(fail);return;}
  if(action==='edit-expert'){var exp=data.experts.find(function(e){return e.id===b.dataset.id;});expertForm(exp);ensureOptions(false).then(function(){if(tab==='experts'&&el('mas-editor')&&editing&&exp&&editing.id===exp.id)expertForm(exp);}).catch(fail);return;}
  if(action==='new-room'){var hadOptsNew=optionsLoaded;roomForm({});ensureProjects(true);if(!hadOptsNew)ensureOptions(false).then(function(){if(tab==='rooms'&&el('mas-room-form'))syncRoomFormOptions();}).catch(fail);return;}
  if(action==='project-browse'||action==='quick-project-browse'){try{browseProject(action==='quick-project-browse');}catch(err){fail(err);}return;}
  if(action==='edit-room'){if(!detail||!detail.room)return;var hadOptsEdit=optionsLoaded;roomForm(detail.room);ensureProjects(true);if(!hadOptsEdit)ensureOptions(false).then(function(){if(tab==='rooms'&&el('mas-room-form'))syncRoomFormOptions();}).catch(fail);return;}
  if(action==='close-room-form'){editing=null;userScrolledUp=false;forceScrollBottom=true;if(detail&&detail.room){conversation();renderMessages('reset');inspector();syncInspectorCollapse();}else{render();}return;}
  if(action==='mark-all-read'){if(window.MasUnread){MasUnread.markAllRead(data.rooms);roomUnreadAnchorSeq=0;syncRoomListUi();syncScrollBottomBtn();renderMessages();toast(tr('已全部标为已读','All marked as read'));}return;}
  if(action==='open-room'){
    var nextId=b.dataset.id; if(!nextId) return;
    if(nextId===roomId&&detail&&detail.room&&detail.room.id===nextId&&!el('mas-room-form')){ if(window.MasHistory) MasHistory.touchRoom(nextId); scrollMessagesToBottom(true); return; }
    var recentActive=!!(window.MasHistory&&MasHistory.isRecentlyActive(nextId));
    roomEpoch++;roomId=nextId;roomRev=0;editing=null;saveRoomId(roomId);selectedRunId='';selectedRunDetail=null;
    roomUnreadAnchorSeq=window.MasUnread?MasUnread.unreadInfo(roomId).firstUnreadSeq:0;
    if(window.MasUnread) MasUnread.markRead(roomId,0);
    cursor=0;oldestSeq=0;hasMoreOlder=false;messages=[];messageProjection=null;lastMessagesSig='';lastInspectorSig='';userScrolledUp=false;forceScrollBottom=true;
    if(window.__abClearCollabLiveLanes) window.__abClearCollabLiveLanes();
    if(window.MasConcurrent) MasConcurrent.onRoomSwitch(roomId);
    if(window.masCtxOnRoomChange) masCtxOnRoomChange(roomId);
    syncRoomListUi();
    var cachedRoom=recentActive&&window.__masFastHelpers?(window.__masFastHelpers.readFullRoomCache?window.__masFastHelpers.readFullRoomCache(roomId):window.__masFastHelpers.readRoomCache(roomId)):null;
    if(recentActive&&cachedRoom&&cachedRoom.room&&cachedRoom.room.id===roomId&&Array.isArray(cachedRoom.messages)&&cachedRoom.messages.length){ applyRoomDetail(cachedRoom,true,'restore-active'); if(detail) detail._fromCache=false; if(window.MasHistory) MasHistory.touchRoom(roomId); loadRoom(false); return; }
    if(!recentActive&&window.__masFastHelpers&&window.__masFastHelpers.evictFullRoomCache) window.__masFastHelpers.evictFullRoomCache(roomId);
    detail=null; if(el('mas-conversation')) el('mas-conversation').innerHTML=empty(tr('正在加载群聊状态…','Loading room status…'));
    if(window.MasHistory) MasHistory.touchRoom(roomId);
    loadRoom(true);return;
  }
  if(action==='more-older'){loadOlderMessages();return;}
  if(action==='scroll-bottom'){scrollMessagesToBottom(true);return;}
  if(window.MasQNav&&MasQNav.handleAction&&MasQNav.handleAction(action,b,qNavCtx())) return;
  if(action==='copy-msg'){var cm=findMessageBySeq(b.dataset.seq);if(cm){var sp=cm._split||splitThoughtText(cm.text);copyToClipboard(sp.body||cm.text||'').then(function(){flashCopied(b);toast(tr('已复制到剪贴板','Copied to clipboard'));});}return;}
  if(action==='copy-thought'){var tm=findMessageBySeq(b.dataset.seq),idx=Number(b.dataset.idx)||0;if(tm){var ts=tm._split||splitThoughtText(tm.text),tv=(ts.thoughts||[])[idx]||'';if(tv)copyToClipboard(tv).then(function(){flashCopied(b);toast(tr('已复制思考过程','Thinking copied'));});}return;}
  if(action==='copy-sub-thought'){var sub=b.closest('.mas-sub-thought'),tb=sub&&sub.querySelector('.mas-thought-body');if(tb)copyToClipboard(tb.textContent||'').then(function(){flashCopied(b);toast(tr('已复制思考过程','Thinking copied'));});return;}
  if(action==='fill-input'){var fm=findMessageBySeq(b.dataset.seq),comp=el('mas-composer');if(fm&&comp){var fs=fm._split||splitThoughtText(fm.text);comp.value=fs.body||fm.text||'';autoResizeComposer(comp);comp.focus();toast(tr('已填入输入框','Inserted into input'));}return;}
  if(action==='edit-msg'){editingMsgSeq=Number(b.dataset.seq)||0;renderMessages();var ta=el('mas-edit-ta');if(ta){ta.focus();ta.setSelectionRange(ta.value.length,ta.value.length);}return;}
  if(action==='edit-cancel'){editingMsgSeq=0;renderMessages();return;}
  if(action==='toggle-archived'){includeArchived=!includeArchived;catalogRev=0;load();return;}
  if(window.MasRoomMenu&&MasRoomMenu.handleAction&&MasRoomMenu.handleAction(action,b)) return;
  if(action==='gen-preset'){if(el('mas-role')&&b.dataset.role)el('mas-role').value=b.dataset.role;if(el('mas-gen-req')&&b.dataset.req)el('mas-gen-req').value=b.dataset.req;if(window.MasAvatars&&el('mas-expert-form')){if(avatarCtx.avatar)avatarCtx.avatar.mode='auto';MasAvatars.syncLive(avatarCtx);}return;}
  if(action==='room-gen-preset'){if(el('mas-room-gen-req')&&b.dataset.req)el('mas-room-gen-req').value=b.dataset.req;return;}
  if(action==='attr-add'||action==='attr-remove'){var rows=collectAttrRows();if(action==='attr-add')rows.push({key:'',type:'string',value:''});else rows.splice(Number(b.dataset.index),1);renderAttrEditor(rows);attrSource='form';try{syncAttrJson();showAttrError('');}catch(err){showAttrError(err.message||err);}return;}
  busy=true;b.disabled=true;
  Promise.resolve().then(function(){
    if(action==='sync-harnesses') return request('/experts/sync-harnesses',{}).then(function(res){
      var s=res.sync||{}, n=(s.created||[]).length;
      if(n) expFilter.page=1;
      toast(n?tr('已导入 '+n+' 个本机 Harness 专家','Imported '+n+' local harness experts'):tr('本机可用 Harness 均已导入','All available local harnesses already imported'));
      return load();
    });
    if(action==='preset-quant') return (window.masCreateQuantTeamPreset ? window.masCreateQuantTeamPreset(function(d){
      if(d.room&&d.room.id) roomId=d.room.id;
      toast(tr('已一键组建科研量化四专家群','Quant 4-Expert Team created'));
      return load();
    }) : Promise.resolve());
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
    if(action==='regen-msg'){var useq=findPrecedingUserSeq(b.dataset.seq);if(!useq)throw new Error(tr('未找到对应的用户提问，无法回退重发','No preceding user message found'));var keptR=window.MasRecovery?MasRecovery.keptStepsCount(detail&&detail.runs&&detail.runs[0]):0;if(window.MasRecovery&&!MasRecovery.confirmDestructiveResend('regen:'+useq,b,keptR))return undefined;return rollbackAndResend(useq);}
    if(action==='resend-latest'){var lastU=findPrecedingUserSeq(messages.length?messages[messages.length-1].seq:0);if(!lastU)throw new Error(tr('没有可重发的用户消息','No user message to resend'));var keptL=window.MasRecovery?MasRecovery.keptStepsCount(detail&&detail.runs&&detail.runs[0]):0;if(window.MasRecovery&&!MasRecovery.confirmDestructiveResend('latest:'+lastU,b,keptL))return undefined;return rollbackAndResend(lastU);}
    if(action==='resume-with-hint'){var hr=detail&&detail.runs&&detail.runs[0];if(!hr||!window.MasRecovery)return undefined;return MasRecovery.openHintModal(hr,request,function(){return loadRoom(false);},fail);}
    if(action==='fork-step-modal'){var fr=detail&&detail.runs&&detail.runs[0];if(!fr||!window.MasRecovery)return undefined;return MasRecovery.openForkModal(fr,detail,(data&&data.experts)||[],request,function(){return loadRoom(false);},fail);}
    if(action==='resume-direct'){var lr=detail&&detail.runs&&detail.runs[0];if(!lr)return undefined;if(b.dataset.compactResume||(window.MasCompaction&&MasCompaction.isBudgetExhausted(lr)))return MasCompaction.compactAndResumeDirect(lr,request,gatewayCompressionConfig,function(){return loadRoom(false);});var p={runId:lr.id,action:'resume'};if(b.dataset.extendSec||(window.MasLease&&MasLease.isBudgetExhausted(lr)))p.extendTimeoutSec=Number(b.dataset.extendSec)||900;return request('/control',p).then(function(){return loadRoom(false);});}
    if(action==='compact-modal'){var cr=detail&&detail.runs&&detail.runs[0];if(!window.MasCompaction)return undefined;return MasCompaction.openCompactModal(cr,roomId,request,gatewayCompressionConfig,function(){return loadRoom(false);},fail,computeContextMeterStats());}
    if(action==='extend-lease'){var er=detail&&detail.runs&&detail.runs[0];if(!er||!window.MasLease)return undefined;return MasLease.openExtendModal(er,request,function(){return loadRoom(false);},fail);}
    if(action==='stop-run'){var sr=(window.MasConcurrent&&MasConcurrent.collectActiveRunState(detail).runningRuns[0])||(detail&&detail.runs&&detail.runs[0]);if(!sr)return undefined;return request('/control',{runId:sr.id,action:'cancel'}).then(function(){toast(tr('已发送停止请求','Stop requested'));return loadRoom(false);});}
    if(action==='choose-option'){ if(!el('mas-composer')||!detail) return undefined; el('mas-composer').value=b.dataset.text||''; hideMentionMenu(); renderMentionSelection(); return send(); }
    if(['approve','resume','accept','cancel'].indexOf(action)>=0) return control(action,b.dataset.runId||'');
  }).catch(fail).finally(function(){busy=false;if(b.isConnected)b.disabled=false;});
}
window.__abGetCollabExpertMeta=function(){return masViewCtx();};window.__masRefreshInspector=function(){lastInspectorSig='';inspector();};window.__masSyncContextMeter=syncContextMeter;
window.__masGetRoomMcp=function(rid){return (detail&&detail.room&&detail.room.id===rid)?detail.room:((data.rooms||[]).find(function(x){return x.id===rid;})||null);};
window.__abMarkCollabScroll=function(ms,cp){if(cp){pinBottomUntil=0;return;}programmaticScrollUntil=Math.max(programmaticScrollUntil,Date.now()+(ms||300));};
window.__abIsCollabUserScrolledUp=function(){return !!(userScrolledUp||Date.now()<programmaticScrollUntil||(window.MasQNav&&MasQNav.isJumping&&MasQNav.isJumping()));};
window.__masTriggerIncrementalLoad=function(){ if(typeof state!=='undefined'&&state.view==='collaboration'&&tab==='rooms'&&roomId) loadRoom(false); };
window.__abConcSettleCheck=function(){ if(window.MasConcurrent&&detail&&el('mas-messages')) MasConcurrent.afterRenderMessages(el('mas-messages'),detail,messages,{shouldScrollBottom:!userScrolledUp,scrollBottom:scrollMessagesToBottom}); };
window.__masOnRoomDelta=function(ev){ if(ev&&String(ev.roomId)===String(roomId)){ clearError(); if(window.MasTaskBanner&&MasTaskBanner.onDelta) MasTaskBanner.onDelta(ev); } if(window.MasUnread&&MasUnread.onDelta(ev,roomId,isViewingActiveBottom())){ syncRoomListUi(); if(ev&&String(ev.roomId)===String(roomId)) syncScrollBottomBtn(); } };
window.__masSyncLiveHeaderAvatars=function(rid){ syncRoomListUi(); if(detail&&detail.room&&(!rid||String(rid)===String(detail.room.id))){ var hHost=el('mas-head-roster-host'); if(hHost) hHost.innerHTML=headerRosterInnerHtml(detail.room,detail.runs&&detail.runs[0]); } if(window.MasTaskBanner&&MasTaskBanner.syncLive) MasTaskBanner.syncLive(rid); };
window.addEventListener('cockpit:viewchange',function(e){if(e.detail.view==='collaboration')mount();});
window.addEventListener('cockpit:projectchange',function(){ if(!el('mas-root')) return; var vRooms=visibleRooms(); if(!vRooms.some(function(r){ return r.id===roomId; })){ roomId=vRooms.length?vRooms[0].id:''; detail=null; roomEpoch++; roomRev=0; messageProjection=null; } lastInspectorSig=''; lastMessagesSig=''; if(el('mas-workspace')){ syncProjectSelectors(); if(roomId) loadRoom(true); else render(); } });
window.addEventListener('cockpit:projects-updated',function(){ ensureProjects(true); });
setTimeout(function(){ if(typeof state!=='undefined'&&state.view!=='collaboration'&&window.MasUnread) request('/summaries').then(function(r){ if(r&&r.roomSummaries){ MasUnread.seedSummaries(r.roomSummaries,'',false); MasUnread.syncNavBadge((r.rooms&&r.rooms.length)?r.rooms:data.rooms); } }).catch(function(){}); },750);
function checkIdleHistoryHide(){ if(!window.MasHistory||!MasHistory.checkIdleAutoHide) return false; return MasHistory.checkIdleAutoHide({getRoomId:function(){return roomId;},getTab:function(){return tab;},getDetail:function(){return detail;},getMessages:function(){return messages;},isEditing:function(){return !!editingMsgSeq;},hasMoreOlder:function(){return hasMoreOlder;},hasMoreNewer:function(){return hasMoreNewer;},isUserScrolledUp:function(){return userScrolledUp;},reloadLatestSilent:function(){hasMoreNewer=false;userScrolledUp=false;forceScrollBottom=true;loadRoom(true);},applySilentCollapse:function(tailMsgs,moreOlder){messages=tailMsgs.slice();oldestSeq=messages.length?messages[0].seq:0;cursor=messages.length?messages[messages.length-1].seq:0;hasMoreOlder=!!moreOlder;lastMessagesSig='';userScrolledUp=false;forceScrollBottom=true;var mb=el('mas-more');if(mb)mb.hidden=!hasMoreOlder;renderMessages('reset');},snapLatestSilent:function(){scrollMessagesToBottom(false);}}); } window.__masCheckIdleHistoryHide=checkIdleHistoryHide;
function _masPollTick(){
  if(typeof state==='undefined'||state.view!=='collaboration'||document.hidden||tab!=='rooms'||!detail||el('mas-room-form')) return;
  pollTicks=(pollTicks+1)%60;
  if(pollTicks%10===0) checkIdleHistoryHide();
  var r=detail.runs&&detail.runs[0], active=(window.MasConcurrent&&MasConcurrent.hasActiveRuns(detail))||(r&&['queued','running','awaiting_approval'].indexOf(r.status)>=0), sseOk=state.sseState==='sse';
  if(active?(pollTicks%(sseOk?5:1)===0):(pollTicks%(sseOk?15:4)===0)) loadRoom(false);
}
if(typeof window.abSchedulePeriodic==='function') window.abSchedulePeriodic('mas-room-poll', _masPollTick, 3000);
else setInterval(_masPollTick, 3000);
setInterval(function(){
  if(typeof state==='undefined'||state.view!=='collaboration'||document.hidden||tab!=='rooms'||!detail) return;
  var r=detail.runs&&detail.runs[0], active=(window.MasConcurrent&&MasConcurrent.hasActiveRuns(detail))||(r&&['queued','running','awaiting_approval'].indexOf(r.status)>=0);
  if(!active&&!el('mas-live-lanes')) return;
  var conv=el('mas-conversation'); if(!conv) return;
  conv.querySelectorAll('[data-live-since]').forEach(function(node){
    var since=Number(node.dataset.liveSince)||0;
    if(!since) return;
    node.textContent=(node.dataset.livePrefix||'')+formatDuration((Number(node.dataset.liveBase)||0)+Math.max(0,(Date.now()-since)/1000));
  });
},1000);
window.__masRoomActions={
  getRooms:function(){return data.rooms||[];},
  getRoomId:function(){return roomId;},
  getDetail:function(){return detail;},
  getContextStats:function(){return computeContextMeterStats();},
  loadRoom:function(force){roomRev=0;if(force){userScrolledUp=false;forceScrollBottom=true;lastInspectorSig='';lastMessagesSig='';if(window.MasHistory&&MasHistory.clearOlderBuffer)MasHistory.clearOlderBuffer(roomId);}return loadRoom(force);},
  clearError:clearError,
  isIncludeArchived:function(){return !!includeArchived;},
  projectById:projectById,
  name:name,
  request:request,
  toast:toast,
  fail:fail,
  reloadCatalog:function(){catalogRev=0;return load();},
  selectAndReload:function(nextId){
    roomEpoch++;editing=null;roomId=nextId;roomRev=0;cursor=0;oldestSeq=0;hasMoreOlder=false;hasMoreNewer=false;
    messages=[];detail=null;messageProjection=null;lastInspectorSig='';lastMessagesSig='';userScrolledUp=false;forceScrollBottom=true;
    saveRoomId(nextId);catalogRev=0;
    return load();
  },
  archiveRoom:function(id,archived,opts){return archiveItem('room',id,archived,opts);},
  setIncludeArchived:function(v){includeArchived=!!v;catalogRev=0;return load();}
};
})();
