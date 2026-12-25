// Confirmed against AVB main, v1.11.1: config.json.example, OBS setup guide,
// _obs_card_script.html and _obs_card_style.html, 2026-12-25.
export const DEFAULTS = Object.freeze({
 max_comments:6,duration:120,font_size:21,opacity:90,theme:'dark',highlight:'teal',
 width_mode:'full',normal_width:300,expanded_width:350,alignment:'left',
 transition_ms:250,music_emphasis_seconds:4,alert_emphasis_seconds:6,
 obs_enabled:false,artwork_enabled:false,display:true
});
export const DEMO = Object.freeze({...DEFAULTS,width_mode:'expand',obs_enabled:true,artwork_enabled:true});
export const RANGES = {
 max_comments:[1,12],duration:[0,600],font_size:[16,40],opacity:[0,100],
 normal_width:[150,1200],expanded_width:[150,1200],transition_ms:[0,1000],
 music_emphasis_seconds:[1,15],alert_emphasis_seconds:[1,30]
};
const OPTIONS = {theme:['dark','light'],highlight:['teal','blue','amber','pink'],width_mode:['full','expand'],alignment:['left','right']};
export function normalized(input={}){
 const result={...DEFAULTS};
 for (const [key,[min,max]] of Object.entries(RANGES)) {
  const v=Number(input[key]); if(input[key]!==undefined && input[key]!=='' && Number.isFinite(v)) result[key]=Math.min(max,Math.max(min,Math.round(v)));
 }
 for(const [key,options] of Object.entries(OPTIONS)) if(options.includes(input[key])) result[key]=input[key];
 for(const key of ['obs_enabled','artwork_enabled','display']) if(typeof input[key]==='boolean') result[key]=input[key];
 result.expanded_width=Math.max(result.normal_width,result.expanded_width);
 return result;
}
export function exportSettings(input){
 const s=normalized(input);
 const {obs_enabled,artwork_enabled,display,...obs_overlay}=s;
 return {obs_overlay,music:{obs_enabled,artwork_enabled},alerts:{display}};
}
export const COMMENTS=[
 {name:'blue_note',text:'こんばんは！今日もよろしくお願いします。',color:'#a5b4fc'},
 {name:'linux_penguin',text:'読み上げと表示が同期していていいですね！',color:'#67e8f9'},
 {name:'coffee_time',text:'この配信、ゆっくり楽しみたいです。',color:'#fdba74'},
 {name:'jazz_listener',text:'いい雰囲気ですね。作業のお供にしています。',color:'#c4b5fd'},
 {name:'mint_leaf',text:'初見です！こんばんは 👋',color:'#86efac'},
 {name:'pixel_cat',text:'配信お疲れさまです！',color:'#f9a8d4'}
];
export const SONGS=[
 {title:'Midnight Walk',artist:'The Lantern Trio',album:'Quiet Streets',art:0},
 {title:'Morning Light',artist:'Harbor Quartet',album:'Blue Horizon',art:1},
 {title:'After the Rain',artist:'Moss & Keys',album:'Small Hours',art:2},
 {title:'Evening Sketch',artist:'Amber Junction',album:'City Notes',art:3}
];
export const EVENTS={
 follow:{label:'フォロー',name:'new_listener',text:'フォローありがとうございます！'},
 subscribe:{label:'サブスク',name:'coffee_time',text:'サブスクありがとうございます！'},
 gift:{label:'ギフト',name:'jazz_listener',text:'5件のギフトありがとうございます！'},
 raid:{label:'レイド',name:'friendly_stream',text:'12人のレイドありがとうございます！'},
 bits:{label:'Bits',name:'linux_penguin',text:'100 Bits ありがとうございます！'}
};
export function visibleRows(rows, activeId, s, now=Date.now()){
 const alive=rows.filter(r=>r.id===activeId||s.duration===0||now-r.created<s.duration*1000).filter(r=>r.kind==='music'?s.obs_enabled:r.kind==='alert'?s.display:true);
 const last=alive.slice(-s.max_comments), active=alive.find(r=>r.id===activeId);
 if(active&&!last.includes(active)) return [active,...(s.max_comments>1?last.slice(-(s.max_comments-1)):[])];
 return last;
}
export function emphasize(row,activeId,s,now=Date.now()){
 if(row.id===activeId)return true;
 if(row.kind==='music')return now-row.created<s.music_emphasis_seconds*1000;
 if(row.kind==='alert')return now-row.created<s.alert_emphasis_seconds*1000;
 return false;
}
export function actualWidths(s,sourceWidth){
 const available=Math.max(0,sourceWidth-16);
 return s.width_mode==='full'?[available,available]:[Math.min(s.normal_width,available),Math.min(s.expanded_width,available)];
}
