// Browser-local PNG rendering from the displayed card geometry. No screenshots,
// third-party libraries, remote images, external fonts, or network access.
const artCache=new Map();
function albumArt(index){
 const i=(Number(index)||0)%4;if(artCache.has(i))return artCache.get(i);
 const c=document.createElement('canvas');c.width=c.height=240;const x=c.getContext('2d');
 const rect=(color,l,t,w,h)=>{x.fillStyle=color;x.fillRect(l,t,w,h);};
 const circle=(color,cx,cy,r)=>{x.fillStyle=color;x.beginPath();x.arc(cx,cy,r,0,Math.PI*2);x.fill();};
 if(i===0){
  rect('#29263b',0,0,240,240);circle('#101727',120,120,99);circle('#77718a',120,120,96);circle('#22273a',120,120,92);
  for(let r=35;r<90;r+=9){x.strokeStyle='#434454';x.lineWidth=1.2;x.beginPath();x.arc(120,120,r,0,Math.PI*2);x.stroke();}
  circle('#b6a1be',120,120,29);circle('#212332',120,120,9);circle('#d3bd9d',120,120,4);
 }else if(i===1){
  rect('#e8c9a0',0,0,240,240);circle('#ffe6ae',155,66,34);
  for(const [color,points] of [['#567e96',[[0,123],[120,76],[240,137],[240,240],[0,240]]],['#224664',[[0,163],[75,133],[163,174],[240,129],[240,240],[0,240]]],['#142e4a',[[0,211],[128,156],[240,208],[240,240],[0,240]]]]){x.fillStyle=color;x.beginPath();points.forEach(([a,b],n)=>n?x.lineTo(a,b):x.moveTo(a,b));x.closePath();x.fill();}
 }else if(i===2){
  const g=x.createLinearGradient(0,0,240,240);g.addColorStop(0,'#1b4b39');g.addColorStop(.55,'#73a97b');g.addColorStop(1,'#183e40');x.fillStyle=g;x.fillRect(0,0,240,240);
  circle('#b4e0a3',76,65,34);x.lineWidth=4;x.strokeStyle='#dae6c2';for(let a=0;a<8;a++){x.beginPath();x.moveTo(18+a*30,240);x.lineTo(115+a*10,112);x.stroke();}
 }else{
  rect('#23384d',0,0,240,240);x.save();x.translate(120,120);x.rotate(-Math.PI/4);for(let a=-320;a<320;a+=47){rect('#e0a969',a,-320,13,650);rect('#82513d',a+14,-320,17,650);}x.restore();
 }
 x.strokeStyle='#e5ddc95c';x.lineWidth=4;x.strokeRect(8,8,224,224);artCache.set(i,c);return c;
}
function canvas(w,h){const c=document.createElement('canvas');c.width=Math.max(1,Math.ceil(w));c.height=Math.max(1,Math.ceil(h));return c;}
function frameGeometry(container){
 const bounds=container.getBoundingClientRect();
 const sx=bounds.width/container.offsetWidth||1,sy=bounds.height/container.offsetHeight||1;
 return node=>{const r=node.getBoundingClientRect();return {x:(r.left-bounds.left)/sx,y:(r.top-bounds.top)/sy,w:r.width/sx,h:r.height/sy};};
}
function rounded(ctx,x,y,w,h,r){
 const radius=Math.min(Math.max(0,r),w/2,h/2);
 ctx.beginPath();if(ctx.roundRect)ctx.roundRect(x,y,w,h,radius);
 else {ctx.moveTo(x+radius,y);ctx.arcTo(x+w,y,x+w,y+h,radius);ctx.arcTo(x+w,y+h,x,y+h,radius);ctx.arcTo(x,y+h,x,y,radius);ctx.arcTo(x,y,x+w,y,radius);ctx.closePath();}
}
function drawTextNode(ctx,node,geo){
 const style=getComputedStyle(node),bounds=geo(node);
 if(bounds.w<=0||bounds.h<=0||!node.textContent)return;
 ctx.save();ctx.beginPath();ctx.rect(bounds.x,bounds.y,bounds.w,bounds.h);ctx.clip();
 ctx.fillStyle=style.color;ctx.globalAlpha=Number(style.opacity)||0;
 ctx.font=[style.fontStyle,style.fontWeight,style.fontSize,style.fontFamily].join(' ');ctx.textBaseline='top';
 // DOM line breaks are authoritative, including Japanese line breaking.
 const text=node.firstChild;if(!text||text.nodeType!==Node.TEXT_NODE){ctx.restore();return;}
 const raw=text.textContent,lines=[];
 const segments=typeof Intl.Segmenter==='function'?[...new Intl.Segmenter('ja',{granularity:'grapheme'}).segment(raw)].map(s=>[s.segment,s.index]):(()=>{let offset=0;return [...raw].map(s=>{const a=[s,offset];offset+=s.length;return a;});})();
 const origin=node.getBoundingClientRect(),sx=origin.width/bounds.w||1,sy=origin.height/bounds.h||1;
 const range=document.createRange();
 for(const [part,index] of segments){
  if(part==='\n')continue;range.setStart(text,index);range.setEnd(text,index+part.length);const r=range.getBoundingClientRect();
  if(!r.height)continue;const y=bounds.y+(r.top-origin.top)/sy,px=bounds.x+(r.left-origin.left)/sx;
  const last=lines.at(-1);if(last&&Math.abs(last.y-y)<1){last.text+=part;}else lines.push({text:part,x:px,y});
 }
 const visible=lines.filter(l=>l.y<bounds.y+bounds.h-1&&l.y>=bounds.y-parseFloat(style.fontSize)*.5);
 const isTruncated=visible.length<lines.length||node.scrollWidth>node.clientWidth+1;
 visible.forEach((line,i)=>{
  let t=line.text;const maxWidth=bounds.x+bounds.w-line.x;
  if(i===visible.length-1&&isTruncated&&(style.textOverflow==='ellipsis'||style.webkitLineClamp!=='none')){
    const chars=[...t];while(chars.length&&ctx.measureText(chars.join('')+'…').width>maxWidth)chars.pop();t=chars.join('')+'…';
  }
  // Canvas and DOM glyph rectangles both use CSS pixels; baseline may vary slightly by browser/font.
  ctx.fillText(t,line.x,line.y+Math.max(0,parseFloat(style.fontSize)*.04));
 });
 range.detach?.();ctx.restore();
}
function paintCard(ctx,card,geo){
 const r=geo(card),style=getComputedStyle(card),radius=parseFloat(style.borderTopLeftRadius)||0;
 const bw=parseFloat(style.borderTopWidth)||1,lw=parseFloat(style.borderLeftWidth)||4;
 ctx.save();
 // Rounded clipping, tinted backdrop and edge follow the OBS CSS exactly in logical pixels.
 ctx.shadowColor='rgba(0,0,0,.25)';ctx.shadowBlur=14;ctx.shadowOffsetY=3;ctx.fillStyle=style.backgroundColor;
 rounded(ctx,r.x,r.y,r.w,r.h,radius);ctx.fill();ctx.shadowColor='transparent';
 ctx.strokeStyle=style.borderTopColor;ctx.lineWidth=bw;rounded(ctx,r.x+bw/2,r.y+bw/2,r.w-bw,r.h-bw,Math.max(0,radius-bw/2));ctx.stroke();
 rounded(ctx,r.x,r.y,r.w,r.h,radius);ctx.clip();
 ctx.fillStyle=style.borderLeftColor;ctx.fillRect(r.x,r.y,lw,r.h);
 for(const image of card.querySelectorAll('.obs-music-art')){
   const p=geo(image);ctx.save();rounded(ctx,p.x,p.y,p.w,p.h,5);ctx.clip();ctx.drawImage(albumArt(Number(image.dataset.art)),p.x,p.y,p.w,p.h);ctx.restore();
 }
 for(const node of card.querySelectorAll('.obs-name,.obs-playing,.obs-message,.obs-music-label,.obs-music-detail,.obs-alert-label'))drawTextNode(ctx,node,geo);
 ctx.restore();
}
function currentPNG(){
 const out=canvas(sourceWidth,sourceHeight),ctx=out.getContext('2d'),geo=frameGeometry(overlay);
 for(const card of overlay.querySelectorAll('.obs-card'))paintCard(ctx,card,geo);
 return out;
}
function temporaryCard(row,playing){
 const root=overlay.cloneNode(false);root.removeAttribute('id');root.removeAttribute('role');root.setAttribute('aria-hidden','true');
 Object.assign(root.style,{position:'fixed',inset:'auto',left:'-20000px',top:'0px',width:sourceWidth+'px',height:'auto',maxHeight:'none',visibility:'hidden'});
 const card=drawCard(row,null,playing,playing);card.style.transition='none';card.style.marginTop='0';if(playing)card.classList.add('expanded');
 root.append(card);document.body.append(root);return {root,card};
}
function paintBackground(ctx,x,y,w,h,mode){
 if(mode==='checker'){ctx.fillStyle='#485665';ctx.fillRect(x,y,w,h);ctx.fillStyle='#647282';const size=16;for(let a=0;a<w;a+=size)for(let b=0;b<h;b+=size)if((a/size+b/size)%2===0)ctx.fillRect(x+a,y+b,Math.min(size,w-a),Math.min(size,h-b));}
 else if(mode==='dark'||mode==='light'){ctx.fillStyle=mode==='dark'?'#242c37':'#e4e9e9';ctx.fillRect(x,y,w,h);}
 else {const g=ctx.createLinearGradient(x,y,x+w,y+h);g.addColorStop(0,'#142e41');g.addColorStop(.4,'#38596d');g.addColorStop(.7,'#7c5567');g.addColorStop(1,'#b18a65');ctx.fillStyle=g;ctx.fillRect(x,y,w,h);}
}
function comparisonPNG(){
 const selected=rows.find(r=>r.id===$('comment-select').value&&r.kind==='comment');
 const row=selected||{...COMMENTS[0],id:'comparison-sample',kind:'comment',created:Date.now()};
 const normal=temporaryCard(row,false),expanded=temporaryCard(row,true);
 try{
  const entries=[normal,expanded].map(({root,card})=>({root,card,geometry:frameGeometry(root),width:card.getBoundingClientRect().width,height:card.getBoundingClientRect().height}));
  const [normalWidth,expandedWidth]=actualWidths(settings,sourceWidth);
  const pad=28,gap=16,cell=Math.max(normalWidth,expandedWidth,260)+24,cardH=Math.max(...entries.map(e=>e.height)),cellH=cardH+36;
  const out=canvas(pad*2+gap+cell*2,120+cellH+pad),ctx=out.getContext('2d');
  ctx.fillStyle='#101924';ctx.fillRect(0,0,out.width,out.height);
  ctx.textBaseline='top';ctx.font='700 20px system-ui,sans-serif';ctx.fillStyle='#eef4fb';ctx.fillText('AVB OBS · 読み上げ表示の比較',pad,20);
  ctx.font='13px system-ui,sans-serif';ctx.fillStyle='#a7b4c6';ctx.fillText('通常・強調時の実表示幅（OBSソース '+sourceWidth+'px）',pad,52);
  ctx.font='700 15px system-ui,sans-serif';
  for(const [i,entry] of entries.entries()){
   const x=pad+i*(cell+gap),y=110,measured=i?expandedWidth:normalWidth;
   ctx.fillStyle=i?'#64e4c5':'#eef4fb';ctx.fillText((i?'強調時':'通常時')+'  '+measured+'px'+(i?'（＋'+(expandedWidth-normalWidth)+'px）':''),x,86);
   ctx.save();ctx.beginPath();ctx.rect(x,y,cell,cellH);ctx.clip();
   paintBackground(ctx,x,y,cell,cellH,$('background').value);
   const cardRect=entry.geometry(entry.card);
   const targetX=x+(settings.alignment==='right'&&settings.width_mode==='expand'?cell-12-cardRect.w:12),targetY=y+18;
   const translated=node=>{const r=entry.geometry(node);return {...r,x:r.x-cardRect.x+targetX,y:r.y-cardRect.y+targetY};};
   paintCard(ctx,entry.card,translated);ctx.restore();
  }
  return out;
 }finally{normal.root.remove();expanded.root.remove();}
}
function saveBlob(blob,name){
 const url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download=name;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);
}
function pngStatus(message,error=false){const e=$('png-message');e.textContent=message;e.classList.toggle('png-error',error);}
async function exportPNG(kind){
 const button=kind==='current'?$('save-current'):$('save-compare');button.disabled=true;
 try{
  if(kind==='current'&&!overlay.querySelector('.obs-card')){pngStatus('表示されているカードがありません。先にサンプルを読み込んでください。',true);return;}
  const png=kind==='current'?currentPNG():comparisonPNG();
  const blob=await new Promise(resolve=>png.toBlob(resolve,'image/png'));if(!blob)throw new Error('PNG generation failed');
  const name='avb-obs-'+(kind==='current'?'overlay':'comparison')+'-'+png.width+'x'+png.height+'.png';saveBlob(blob,name);
  pngStatus(name+' を生成しました（'+png.width+' × '+png.height+' px）。');
 }catch(err){console.error('PNG generation:',err);pngStatus('PNGを生成できませんでした。別のブラウザーでお試しください。',true);}
 finally{button.disabled=false;}
}
