(function(){
'use strict';
if(window.__abDensity)return;
var lastScale=0,lastTier='',scheduled=false;
function compute(){
  var doc=document.documentElement;
  // Playwright add_init_script 会早于 <html> 节点执行；真实 head 内联时节点已存在。这里宁可空转一轮，也不让首帧脚本报错。
  if(!doc)return;
  var w=window.innerWidth||1,h=window.innerHeight||1;
  // 为什么用平方根：按物理阅读尺寸校准而不是线性放大——1920≈1.05、2560×1440≈1.2、3840×2160≈1.5；
  // 永不缩到 1 以下，小屏用更紧的间距换信息密度，不牺牲文字可读性。浏览器缩放会缩小 innerWidth，因此用户缩放仍优先。
  var scale=Math.min(1.8,Math.sqrt(Math.max(1,w/1680)),Math.sqrt(Math.max(1,h/900)));
  scale=Math.round(scale*20)/20;
  var tier=w<720?'compact':(w<1280||h<760)?'snug':'regular';
  if(scale!==lastScale){
    doc.style.setProperty('--ui-scale',String(scale));
    if(scale>1)doc.setAttribute('data-ui-zoom','');else doc.removeAttribute('data-ui-zoom');
    lastScale=scale;
  }
  if(tier!==lastTier){
    doc.dataset.density=tier;
    lastTier=tier;
  }
}
function onResize(){
  if(scheduled)return;
  scheduled=true;
  window.requestAnimationFrame(function(){scheduled=false;compute();});
}
window.addEventListener('resize',onResize,{passive:true});
compute();
if(!document.documentElement){
  var timer=window.setInterval(function(){
    if(document.documentElement){window.clearInterval(timer);compute();}
  },0);
}
window.__abDensity={
  get scale(){return lastScale;},
  get tier(){return lastTier;},
  refresh:compute
};
})();
