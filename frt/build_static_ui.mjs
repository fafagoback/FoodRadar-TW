// Precompile the existing utility classes and static icons before publishing.
import {readFile,writeFile,copyFile,mkdir} from 'node:fs/promises';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
const dir=path.resolve(process.argv[2]||'web');
const htmlPath=path.join(dir,'index.html');
let html=await readFile(htmlPath,'utf8');
const cdn=/<script src="https:\/\/cdn\.tailwindcss\.com"><\/script>\s*<script>\s*tailwind\.config\s*=\s*([\s\S]*?)\s*<\/script>/;
const m=html.match(cdn);
if(!m)throw Error('Tailwind configuration not found');
const tmp=path.join(dir,'.tailwind-build.cjs'),input=path.join(dir,'.tailwind-input.css');
const {unlink}=await import('node:fs/promises');
try{
 await writeFile(tmp,'module.exports = {...('+m[1].trim().replace(/;$/,'')+'),content:'+JSON.stringify([dir+'/**/*.{html,js,mjs}'])+'};');
 await writeFile(input,'@tailwind base;\n@tailwind components;\n@tailwind utilities;\n');
 execFileSync(process.execPath,[path.resolve('node_modules/tailwindcss/lib/cli.js'),'-c',tmp,'-i',input,'-o',path.join(dir,'utility.css'),'--minify'],{stdio:'inherit'});
}finally{
 await Promise.all([unlink(tmp).catch(()=>{}),unlink(input).catch(()=>{})]);
}
html=html.replace(cdn,'<link rel="stylesheet" href="utility.css">');
const matches=[...html.matchAll(/<i\b([^>]*\bdata-lucide="([^"]+)"[^>]*)>\s*<\/i>/g)];
for(const [whole,attrs,name] of matches){
 const canonical=name==='plus-circle'?'circle-plus':name;
 if(!/^[a-z0-9-]+$/.test(canonical))throw Error('Invalid icon '+name);
 const raw=await readFile(path.resolve('node_modules/lucide-static/icons/'+canonical+'.svg'),'utf8');
 const extra=attrs.replace(/\s*data-lucide="[^"]+"/,'').trim();
 const originalClass=extra.match(/\bclass="([^"]*)"/)?.[1]||'';
 const remaining=extra.replace(/\bclass="[^"]*"/,'').trim();
 const svg=raw.replace(/<svg\b[^>]*>/,tag=>{
   const noClass=tag.replace(/\sclass="[^"]*"/,'').replace(/>$/,'').replace(/\s+/g,' ').trim();
   const classAttr='class="'+['lucide','lucide-'+name,originalClass].filter(Boolean).join(' ').replace(/\s+/g,' ').trim()+'"';
   return [noClass,classAttr,remaining,'aria-hidden="true"'].filter(Boolean).join(' ')+'>';
 }).trim();
 html=html.replace(whole,svg);
}
const lucideTag=/<script defer src="https:\/\/unpkg\.com\/lucide@latest"><\/script>\s*/;
if(!lucideTag.test(html))throw Error('Lucide CDN script tag not found');
html=html.replace(lucideTag,'');
const chartTag=/<script defer src="https:\/\/cdn\.jsdelivr\.net\/npm\/chart\.js"><\/script>\s*/;
if(chartTag.test(html))html=html.replace(chartTag,'');

// Extract inline <style>, inline <script>, and static body DOM so published index.html stays a clean minimal shell.
const headMatch=html.match(/<head>([\s\S]*?)<\/head>/);
const bodyMatch=html.match(/<body([^>]*)>([\s\S]*?)<\/body>/);
if(!headMatch||!bodyMatch)throw Error('Expected <head> and <body> in index.html');
let headHtml=headMatch[1];
const bodyAttrs=bodyMatch[1];
let bodyHtml=bodyMatch[2];

// 1. Move inline <style> from <head> into style.css.
const inlineStyles=[];
headHtml=headHtml.replace(/<style>([\s\S]*?)<\/style>/g,(_,css)=>{inlineStyles.push(css.trim());return '';});
if(inlineStyles.length){
 const stylePath=path.join(dir,'style.css');
 const existingCss=await readFile(stylePath,'utf8');
 await writeFile(stylePath,existingCss.trimEnd()+'\n'+inlineStyles.join('\n')+'\n');
}

// 2. Move head version-check logic into app-entry.js while keeping the release placeholder in index.html.
const entryRe=/<script>([\s\S]*?window\.__APP_LOAD_TIME__\s*=\s*['"]__FOODRADAR_RELEASE__['"];?[\s\S]*?)<\/script>/;
const entryMatch=headHtml.match(entryRe);
if(!entryMatch)throw Error('Version check script not found in <head>');
const entryJs=entryMatch[1].replace(/window\.__APP_LOAD_TIME__\s*=\s*['"]__FOODRADAR_RELEASE__['"];?\s*/,'').trim();
await writeFile(path.join(dir,'app-entry.js'),entryJs+'\n');
headHtml=headHtml.replace(entryRe,'<script>window.__APP_LOAD_TIME__="__FOODRADAR_RELEASE__";</script>\n<script src="app-entry.js"></script>');

// 3. Split <body> into static UI markup (app-shell.js) and trailing scripts (app-boot.js + external scripts).
const configIdx=bodyHtml.indexOf('<script src="config.js"></script>');
if(configIdx<0)throw Error('config.js script tag not found in <body>');
const rawMarkup=bodyHtml.slice(0,configIdx).replace(/<!--[\s\S]*?-->/g,'').replace(/\r?\n[ \t]*/g,' ').trim();
if(/<script\b/i.test(rawMarkup))throw Error('Unexpected <script> inside static body markup');
if(/<svg[a-z]/i.test(rawMarkup)||/="[^"]*"[a-zA-Z]/.test(rawMarkup))throw Error('Malformed glued HTML/SVG attributes in static body markup');
await writeFile(path.join(dir,'app-shell.js'),'(function(){var r=document.getElementById("app");if(r)r.outerHTML='+JSON.stringify(rawMarkup)+';})();\n');

const tailHtml=bodyHtml.slice(configIdx).replace(/<!--[\s\S]*?-->/g,'');
const bootChunks=[];
let bootInserted=false;
const cleanTail=tailHtml.replace(/<script>([\s\S]*?)<\/script>/g,(_,code)=>{
 bootChunks.push(code.trim());
 if(!bootInserted){bootInserted=true;return '<script src="app-boot.js"></script>';}
 return '';
});
if(bootChunks.length){
 await writeFile(path.join(dir,'app-boot.js'),bootChunks.join('\n')+'\n');
}

const cleanHead=headHtml
 .replace(/<!--[\s\S]*?-->/g,'')
 .split('\n').map(l=>l.trim()).filter(Boolean).join('\n');
const cleanBodyScripts=cleanTail
 .split('\n').map(l=>l.trim()).filter(Boolean).join('\n');
const htmlTag=(html.match(/<html[^>]*>/)||['<html lang="zh-TW" class="light">'])[0];
const compactHtml=[
 '<!DOCTYPE html>',
 htmlTag,
 '<head>',
 cleanHead,
 '</head>',
 '<body'+bodyAttrs+'>',
 '<div id="app"></div>',
 '<script src="app-shell.js"></script>',
 cleanBodyScripts,
 '</body>',
 '</html>',
 ''
].join('\n');

await writeFile(htmlPath,compactHtml);
console.log('Compiled utility CSS, '+matches.length+' fixed icons, and externalized shell ('+compactHtml.split('\n').length+' lines in index.html)');
