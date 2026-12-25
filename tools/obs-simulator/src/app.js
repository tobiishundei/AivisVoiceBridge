import {DEFAULTS,DEMO,RANGES,normalized,exportSettings,COMMENTS,SONGS,EVENTS,visibleRows,emphasize,actualWidths} from './model.js';
const $=id=>document.getElementById(id);
let settings=normalized(DEMO),rows=[],activeId=null,running=true,serial=0,commentIndex=0,songIndex=-1,history=[];
let sourceWidth=480,sourceHeight=720;
const fields=new Map(), overlay=$('overlay');
const el=(tag,cls,text)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=text;return e;};
function section(title) {const s=el('div','section');s.append(el('h3','',title));$('settings-controls').append(s);return s;}
function range(parent,key,label,unit,description=''){
 const [min,max]=RANGES[key];
 const field=el('div','field'),head=el('div','field-head'),lab=el('label','',label),out=el('output');lab.htmlFor='range-'+key;head.append(lab,out);field.append(head);
 const row=el('div','range-line'),slider=el('input'),number=el('input');slider.id='range-'+key;slider.type='range';number.type='number';number.setAttribute('aria-label',label+'（数値）');
 for(const input of [slider,number]){input.min=min;input.max=max;input.step=1;input.addEventListener('input',()=>{if(input.value!==''&&(input===slider||input.validity.valid))change(key,Number(input.value));});input.addEventListener('change',()=>{if(input.value!=='')change(key,Number(input.value));else syncFields();});}
 row.append(slider,number);field.append(row);if(description)field.append(el('p','hint',description));parent.append(field);fields.set(key,{slider,number,out,unit});
}
function select(parent,key,label,options){
 const f=el('div','field'),lab=el('label','field-label',label),control=el('select');control.id='setting-'+key;lab.htmlFor=control.id;
 for(const [value,text] of options) {const option=el('option','',text);option.value=value;control.append(option);}
 control.addEventListener('change',()=>change(key,control.value));f.append(lab,control);parent.append(f);fields.set(key,{control});
}
function toggle(parent,key,label){
 const lab=el('label','switch'),control=el('input');control.type='checkbox';control.id='setting-'+key;lab.append(el('span','',label),control);control.addEventListener('change',()=>change(key,control.checked));parent.append(lab);fields.set(key,{control});
}
const general=section('カードデザイン');
select(general,'theme','テーマ',[['dark','ダーク'],['light','ライト']]);
range(general,'font_size','文字サイズ','px');
range(general,'opacity','カードの不透明度','%','背景は常に透明。カードの背景色のみを調整します。');
select(general,'highlight','読み上げ中の強調色',[['teal','ミント'],['blue','ブルー'],['amber','アンバー'],['pink','ピンク']]);
range(general,'max_comments','最大表示件数','件');
range(general,'duration','表示時間','秒','0は時間制限なし');
const widths=section('横幅と強調演出');
select(widths,'width_mode','表示方式',[['full','全幅表示（従来）'],['expand','横幅を広げて強調']]);
range(widths,'normal_width','通常時の幅','px');range(widths,'expanded_width','強調時の幅','px');
select(widths,'alignment','揃え方',[['left','左'],['right','右']]);
range(widths,'transition_ms','幅の変化時間','ms');
range(widths,'music_emphasis_seconds','楽曲の強調時間','秒');
range(widths,'alert_emphasis_seconds','通知の強調時間','秒');
const media=section('楽曲・通知のOBS表示');
toggle(media,'obs_enabled','楽曲カードを表示');toggle(media,'artwork_enabled','アルバムアートを表示');toggle(media,'display','配信イベントを表示');
media.append(el('p','hint','通知の実受信を有効にするにはAVB本体で設定してください。認証・投稿・音声設定はコピー対象外です。'));
const sections={width:widths,general,media};
function selectTab(key){for(const [name,panel] of Object.entries(sections)){panel.hidden=name!==key;const b=$('tab-'+name);b.classList.toggle('active',name===key);b.setAttribute('aria-pressed',String(name===key));}}
for(const name of Object.keys(sections))$('tab-'+name).onclick=()=>selectTab(name);
selectTab('width');
function syncFields(){for(const [key,item] of fields){
 if(item.control){if(item.control.type==='checkbox')item.control.checked=settings[key];else item.control.value=settings[key];}
 else {if(key==='expanded_width'){item.slider.min=settings.normal_width;item.number.min=settings.normal_width;}item.slider.value=settings[key];item.number.value=settings[key];item.out.textContent=settings[key]+' '+item.unit;}
 }$('json').value=JSON.stringify(exportSettings(settings),null,2);}
function change(key,value){
 settings=normalized({...settings,[key]:value});syncFields();render();
}
function addLog(msg){history.unshift({msg,time:new Date().toLocaleTimeString('ja-JP',{hour12:false})});history=history.slice(0,30);const target=$('log');target.replaceChildren(...history.map(h=>{const li=el('li');li.append(el('time','',h.time),document.createTextNode(h.msg));return li;}));}
function push(kind,data,created=Date.now()){const r={...data,id:'row-'+(++serial),kind,created};rows.push(r);if(rows.length>12){const removeIndex=rows.findIndex(r=>r.id!==activeId);rows.splice(removeIndex,1);}return r;}
function newComment(){if(!running)running=true;const r=push('comment',COMMENTS[commentIndex++%COMMENTS.length]);addLog('コメント追加: '+r.name);render();}
function sample(log=true){rows=[];activeId=null;running=true;commentIndex=0;songIndex=-1;const now=Date.now();
 push('comment',COMMENTS[commentIndex++],now);push('comment',COMMENTS[commentIndex++],now);
 if(settings.obs_enabled){songIndex=0;push('music',SONGS[0],now-16000);}
 if(settings.display)push('alert',{...EVENTS.follow,test:true},now-31000);
 const comment=push('comment',COMMENTS[commentIndex++],now);if(settings.width_mode==='expand')activeId=comment.id;
 if(log)addLog('サンプルを読み込み');render();
}
function expire(now){const length=rows.length;rows=rows.filter(r=>r.id===activeId||settings.duration===0||now-r.created<settings.duration*1000);return length!==rows.length;}
function setViewport(){
 const stage=$('stage'), scene=$('scene'), frame=$('frame');
 const maxW=stage.clientWidth-30,maxH=stage.clientHeight-55,scale=Math.max(.05,Math.min(1,maxW/sourceWidth,maxH/sourceHeight));
 scene.style.width=sourceWidth+'px';scene.style.height=sourceHeight+'px';scene.style.transform='scale('+scale+')';frame.style.width=sourceWidth*scale+'px';frame.style.height=sourceHeight*scale+'px';
 $('stage-info').textContent=sourceWidth+' × '+sourceHeight+' px  •  プレビュー '+Math.round(scale*100)+'%';
}
function syncCompare(){
 const [normal,expanded]=actualWidths(settings,sourceWidth),usable=sourceWidth-16;
 $('normal-bar').style.width=(normal/usable*100)+'%';$('expanded-bar').style.width=(expanded/usable*100)+'%';
 $('normal-value').textContent=normal+'px';$('expanded-value').textContent=expanded+'px';$('delta').textContent='＋'+(expanded-normal)+' px';$('width-summary').textContent=normal+' → '+expanded+'px';$('delta-summary').textContent='＋'+(expanded-normal)+'px';
 $('compare-note').textContent=settings.width_mode==='full'?'全幅表示では、カードはソース内の全幅を使用します。横幅強調モードで差を確認できます。':'指定: '+settings.normal_width+' → '+settings.expanded_width+' px ／ 実表示幅（ソースの余白16pxを除く）';
 $('width-warning').textContent=settings.width_mode==='expand'&&sourceWidth<settings.expanded_width+16?'推奨ソース幅：'+(settings.expanded_width+16)+'px以上。現在は表示領域内に縮小されます。':'';
}
function drawCard(row,card,playing,emph){
 const fresh=!card;
 if(fresh)card=el('article','obs-card');
 card.dataset.rowId=row.id;card.className='obs-card'+(row.kind==='music'?' obs-music':row.kind==='alert'?' obs-alert':'')+(playing?' active':'')+(emph&&row.kind!=='comment'?' emphasis':'')+(emph?' expanded':'');
 const sig=JSON.stringify([row,playing,settings.theme,settings.artwork_enabled]);
 if(card.dataset.signature!==sig){
 card.dataset.signature=sig;card.replaceChildren();
 if(row.kind==='music'){
 const title=el('div','obs-message obs-music-title',row.title),detail=el('div','obs-music-detail',row.artist+' — '+row.album),text=el('div','obs-music-text');text.append(title,detail);
 const body=el('div','obs-music-body');if(settings.artwork_enabled){const art=el('img','obs-music-art');art.alt='架空アルバムアート';art.src=albumArt(row.art).toDataURL('image/png');art.dataset.art=String(row.art);body.append(art);}body.append(text);card.append(el('div','obs-music-label','♪ Now Playing'),body);
 }else if(row.kind==='alert'){card.append(el('div','obs-alert-label',(row.test?'テスト通知 · ':'')+row.label),el('div','obs-message obs-alert-name',row.name),el('div','obs-message',row.text));}
 else {const head=el('div','obs-card-head'),name=el('span','obs-name',row.name);if(settings.theme==='dark')name.style.color=row.color;head.append(name);if(playing)head.append(el('span','obs-playing','読み上げ中'));card.append(head,el('div','obs-message',row.text));}
 }
 if(fresh&&emph){card.classList.remove('expanded');requestAnimationFrame(()=>requestAnimationFrame(()=>{if(card.isConnected&&(card.classList.contains('active')||card.classList.contains('emphasis')))card.classList.add('expanded');}));}
 return card;
}
function fitViewport(){while(overlay.children.length>1&&overlay.scrollHeight>overlay.clientHeight+1){const nonactive=[...overlay.children].filter(c=>!c.classList.contains('active'));const removed=nonactive.find(c=>!c.classList.contains('emphasis'))||nonactive[0];if(!removed)break;removed.remove();}}
let lastSignature='';
function render(force=true){
 const now=Date.now();expire(now);
 const shown=running?visibleRows(rows,activeId,settings,now):[];
 const signature=JSON.stringify([shown.map(r=>[r.id,emphasize(r,activeId,settings,now)]),settings,activeId,running,sourceWidth,sourceHeight]);
 if(!force&&signature===lastSignature)return;lastSignature=signature;
 overlay.dataset.theme=settings.theme;overlay.dataset.highlight=settings.highlight;overlay.dataset.widthMode=settings.width_mode;overlay.dataset.alignment=settings.alignment;
 const alpha=settings.opacity/100;
 const css={'--obs-font':settings.font_size+'px','--obs-alpha':alpha,'--obs-active-alpha':alpha===0?0:Math.min(1,alpha+.07),'--obs-normal-width':settings.normal_width+'px','--obs-expanded-width':settings.expanded_width+'px','--obs-width-transition':settings.transition_ms+'ms'};
 for(const [key,v] of Object.entries(css))overlay.style.setProperty(key,String(v));
 const existing=new Map([...overlay.children].map(c=>[c.dataset.rowId,c]));
 const wanted=shown.map(r=>drawCard(r,existing.get(r.id),r.id===activeId,emphasize(r,activeId,settings,now)));
 const keep=new Set(wanted);for(const old of [...overlay.children])if(!keep.has(old))old.remove();
 wanted.forEach((card,i)=>{if(overlay.children[i]!==card)overlay.insertBefore(card,overlay.children[i]||null);});
 const target=$('comment-select'),previous=target.value,comments=rows.filter(r=>r.kind==='comment');
 target.replaceChildren(...comments.map(r=>{const opt=el('option','',r.name+' — '+r.text.slice(0,22));opt.value=r.id;return opt;}));
 if(comments.some(r=>r.id===previous))target.value=previous;else target.value=activeId||comments.at(-1)?.id||'';
 target.disabled=!running||!comments.length;$('speak').disabled=!running||!comments.length;$('end').disabled=!activeId;
 $('preview-state').textContent=!running?'停止中':activeId?'読み上げ中':'待機中';$('preview-state').classList.toggle('active',!!activeId);
 $('current-song').textContent=songIndex<0?'選曲待ち':SONGS[songIndex].title+' — '+SONGS[songIndex].artist;
 $('song-hint').textContent=settings.obs_enabled?'楽曲強調 '+settings.music_emphasis_seconds+'秒、終了後は通常幅。':'楽曲表示が無効です。設定で有効にしてください。';
 $('event-hint').textContent=settings.display?'通知強調 '+settings.alert_emphasis_seconds+'秒、終了後は通常幅。':'イベント表示が無効です。';
 $('next-song').disabled=!running||!settings.obs_enabled;$('trigger-event').disabled=!running||!settings.display;
 $('stop').disabled=!running;$('clear').disabled=!rows.length;syncCompare();fitViewport();
}
$('background').addEventListener('change',()=>{const v=$('background').value;$('scene').className='scene '+(v==='scene'?'scene-color':v);});
for(const [id,min,max,key] of [['source-width',150,1920,'w'],['source-height',240,1080,'h']]){const input=$(id);input.addEventListener('input',()=>{if(!input.value)return;const v=Math.min(max,Math.max(min,Math.round(Number(input.value))));if(key==='w')sourceWidth=v;else sourceHeight=v;setViewport();render();});input.addEventListener('change',()=>input.value=key==='w'?sourceWidth:sourceHeight);}
$('add-comment').onclick=newComment;
$('speak').onclick=()=>{if(!$('comment-select').value)return;activeId=$('comment-select').value;addLog('読み上げ開始: '+rows.find(r=>r.id===activeId)?.name);render();};
$('end').onclick=()=>{if(!activeId)return;activeId=null;addLog('読み上げ終了');render();};
$('next-song').onclick=()=>{songIndex=(songIndex+1)%SONGS.length;push('music',SONGS[songIndex]);addLog('曲切替: '+SONGS[songIndex].title);render();};
$('trigger-event').onclick=()=>{const info=EVENTS[$('event-type').value];push('alert',{...info,test:true});addLog('テスト通知: '+info.label);render();};
$('clear').onclick=()=>{rows=[];activeId=null;addLog('表示を消去');render();};
$('stop').onclick=()=>{running=false;rows=[];activeId=null;addLog('停止・表示を消去');render();};
$('reload-sample').onclick=()=>sample();
$('demo').onclick=()=>{settings=normalized(DEMO);syncFields();sample();addLog('デモプリセットを適用');};
$('defaults').onclick=()=>{settings=normalized(DEFAULTS);syncFields();sample();addLog('AVB初期値を適用');};
$('show-json').onclick=()=>{const textarea=$('json');textarea.hidden=!textarea.hidden;$('show-json').textContent=textarea.hidden?'JSONを表示':'JSONを閉じる';};
async function copySettings(){const value=JSON.stringify(exportSettings(settings),null,2);try{await navigator.clipboard.writeText(value);$('copy-message').textContent='設定JSONをコピーしました。';}catch{const t=$('json');t.hidden=false;t.value=value;t.focus();t.select();$('show-json').textContent='JSONを閉じる';$('copy-message').textContent=document.execCommand('copy')?'設定JSONをコピーしました。':'選択されたJSONを手動でコピーしてください。';}const quick=$('quick-copy');quick.textContent=$('copy-message').textContent.includes('コピーしました')?'コピーしました':'JSONを表示しました';setTimeout(()=>quick.textContent='設定値をコピー',2200);}
$('copy').onclick=copySettings;$('quick-copy').onclick=copySettings;
overlay.addEventListener('transitionend',e=>{if(e.propertyName==='width')fitViewport();});
new ResizeObserver(()=>{setViewport();render();}).observe($('stage'));
syncFields();setViewport();sample(false);addLog('デモプリセットを読み込み');
setInterval(()=>render(false),150);
$('save-current').onclick=()=>exportPNG('current');
$('save-compare').onclick=()=>exportPNG('comparison');
$('download-html').onclick=()=>{
 // Use the clean embedded source captured before app initialization, not the
 // live DOM (which contains generated controls and current dummy state).
 saveBlob(new Blob([standaloneSource],{type:'text/html;charset=utf-8'}),'avb-obs-overlay-simulator.html');
};
