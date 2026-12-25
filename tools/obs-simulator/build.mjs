import {readFileSync,writeFileSync,mkdirSync,unlinkSync,existsSync} from 'node:fs';
import {dirname,join,resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
const root=dirname(fileURLToPath(import.meta.url));
const read=name=>readFileSync(join(root,'src',name),'utf8');
const args=process.argv.slice(2),check=args.includes('--check'),outputIndex=args.indexOf('--output');
const output=outputIndex!==-1?resolve(root,args[outputIndex+1]):join(root,'index.html');
const html=read('index.html'),license=readFileSync(join(root,'LICENSE'),'utf8').trim();
const css=read('style.css'),model=read('model.js').replace(/^export\s+/gm,'');
const app=read('app.js').replace(/^import\s+\{[^\n]+\}\s+from\s+['"][^'"]+['"];\s*\n/,'');
const png=read('png.js');
// Construct a self-contained, self-reproducing HTML. Downloading it never
// serializes the live DOM, so browser extensions or current state cannot leak
// into the file. The embedded shell and original script reconstruct exact bytes.
const marker='<!--AVB_INLINE_SCRIPT-->';
const shell=html.replace('<!DOCTYPE html>',()=> '<!DOCTYPE html>\n<!--\n'+license+'\n-->')
 .replace('<link rel="stylesheet" href="style.css">',()=>'<style>'+css+'</style>')
 .replace('<script type="module" src="app.js"></script>',()=>marker);
const encodedShell=JSON.stringify(shell).replace(/</g,'\\u003c');
const script='\nconst standaloneShell='+encodedShell+';\n'
 +`const standaloneSource=standaloneShell.replace("<!--AVB_INLINE_SCRIPT-->",()=>'<script id="avb-main">'+document.currentScript.textContent+'</'+'script>');\n`
 +model+'\n'+png+'\n'+app+'\n';
if(script.toLowerCase().includes('</script>'))throw new Error('Unescaped closing script tag');
const result=shell.replace(marker,()=>'<script id="avb-main">'+script+'</script>');
if(!result.includes('function exportPNG')||result.includes('type="module"')||result.includes('src="app.js"')||result.includes('href="style.css"'))throw new Error('bundling failed');
if(check){if(!existsSync(output)||readFileSync(output,'utf8')!==result)throw new Error('Generated HTML differs: run node build.mjs');console.log('Standalone HTML verified: '+Buffer.byteLength(result)+' bytes');}
else {mkdirSync(dirname(output),{recursive:true});writeFileSync(output,result);console.log('Standalone HTML: '+Buffer.byteLength(result)+' bytes');}
if(!check&&output===join(root,'dist','index.html'))for(const name of ['app.js','model.js','style.css']){try{unlinkSync(join(root,'dist',name));}catch(err){if(err.code!=='ENOENT')throw err;}}
