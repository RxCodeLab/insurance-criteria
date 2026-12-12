const {readFile}=require('node:fs/promises');
const {join}=require('node:path');
const {webcrypto}=require('node:crypto');
const Stage4b=require('../drug_criteria/site/assets/stage4b-core.js');

globalThis.crypto??=webcrypto;
const root=process.argv[2];
let requests=0;
globalThis.fetch=async url=>{
  requests++;
  const buffer=await readFile(join(root,url.split('?')[0]));
  return {ok:true,arrayBuffer:async()=>buffer.buffer.slice(buffer.byteOffset,buffer.byteOffset+buffer.byteLength)};
};

async function check(){
  const home=await readFile(join(root,'index.html'),'utf8');
  const [,sha256]=home.match(/content="targets\/stage4b.json" data-sha256="([a-f0-9]{64})"/);
  const site=Stage4b.pinned('',{content:'targets/stage4b.json',dataset:{sha256}});
  const manifest=await site.manifest();
  const ordered=(await Stage4b.resolve(site,manifest,'S0435 10100','20221101'))
    .map(row=>[row.namespace,row.operation,row.code||row.label,row.path]);
  const selective={};
  for(const [code,day] of [['250081','20240501'],['250081','20241201'],['250010','20230101'],['259999','20230101']]){
    const rows=await Stage4b.resolve(site,manifest,code+' 10100',day);
    const selection=rows.find(row=>row.namespace==='43592')?.selective;
    if(selection)selective[code+' '+day]=selection;
  }
  const browse=[],first=[],waves=[];
  for(const day of ['20261211','20261212']){
    // Use a fresh browser cache for each selected day.
    const client=Stage4b.pinned('',{content:'targets/stage4b.json',dataset:{sha256}});
    const context={query:'catheter',mode:'all',day,filter:''};
    const before=requests;
    let count=0;
    const result=await Stage4b.browse(client,manifest,context,()=>context,()=>{
      if(count++===0)first.push(requests-before);
    });
    if(!result.complete||result.rows.some(row=>!Stage4b.nameKey(row.name).includes('catheter')))
      throw new Error('Incomplete or invalid browse replay');
    waves.push(count);
    browse.push(result.rows.length);
  }
  process.stdout.write(JSON.stringify({ordered,selective,browse,first,waves}));
}

check().catch(error=>{
  console.error(error);
  process.exitCode=1;
});
