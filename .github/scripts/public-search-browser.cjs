const fs=require('node:fs');
const {chromium}=require('playwright');

async function captureMaterialBrowse(page, site){
  const receipts=[];
  for(const [day,mode] of [['20210115','dated'],['20261211','all']]){
    const target=new URL('targets/material.html',site);
    target.search=new URLSearchParams({q:'catheter',date:day,mode});
    await page.goto(target.href);
    await page.waitForSelector('[data-browse-state="ready"]');
    receipts.push(await page.evaluate(({mode,day})=>{
      const section=document.querySelector('[data-browse-state="ready"]'),more=section.querySelector('#material-more');
      let displays=1;
      while(!more.hidden){more.click();displays++;}
      const rows=[...section.querySelectorAll('.stage4b-list > li')].map(node=>{
        const d=node.dataset,link=node.querySelector('a[href]'),url=new URL(link.href);
        return [d.browseCode,d.browseName,d.browseState,JSON.parse(d.browseProof),JSON.parse(d.browseLast),
          link.textContent,node.querySelector('.meta').textContent,url.pathname.split('/').at(-1)+url.search+url.hash];
      });
      return {mode,pages:Number(section.dataset.browsePages),displays,complete:more.hidden&&
        document.querySelector('#material-mode').value===mode&&coverageDate.current()===day,rows};
    },{mode,day}));
  }
  return receipts;
}

async function main(){
  const [url,output,option,queries]=process.argv.slice(2);
  const fixtures=option==='--queries'?JSON.parse(fs.readFileSync(queries,'utf8')):fs.readFileSync('eval/public_search_v2.jsonl','utf8').trim().split('\n').map(line=>JSON.parse(line));
  const adapter=fs.readFileSync('eval/public_search_browser.js','utf8');
  const chromiumOptions=process.env.STAGE5_CHROMIUM?{executablePath:process.env.STAGE5_CHROMIUM}:{};
  const browser=await chromium.launch(chromiumOptions);
  try{
    const page=await browser.newPage({viewport:{width:1280,height:900}});
    const navigation=await browser.newPage({viewport:{width:1280,height:900}});
    await page.route('**/mfds/items/**',route=>route.fulfill({json:{}}));
    if(queries)await page.route('**/search-lookup.json*',async route=>{
      await new Promise(resolve=>setTimeout(resolve,500));
      await route.continue();
    });
    await page.goto(url);
    await page.addScriptTag({content:adapter});
    const receipts={};
    for(const row of fixtures){
      try{
        if(queries)await page.locator('#in-force-only').setChecked(Boolean(row.in_force));
        receipts[row.id]=await page.evaluate(fixture=>capturePublicSearch(fixture),row);
        if(queries)receipts[row.id].procedure=await page.evaluate(()=>{
          if(data.lookup.state!=='ready')throw Error('조회 자료 미완료');
          const section=document.getElementById('sec-criteria');
          const note=section?.procedureNote;
          if(note&&(!note.checkVisibility()||section.querySelector('h2')?.nextElementSibling!==note))
            throw Error('영문 행위명 표시 위치 오류');
          return note?.textContent??null;
        });
        if(row.id==='A133')receipts[row.id].material_browse=await captureMaterialBrowse(navigation,url);
        const movement=row.assertions.find(assertion=>assertion.kind==='navigation');
        const first=receipts[row.id].groups[0];
        if(movement&&first?.path){
          await navigation.goto(new URL(first.path,url).href);
          const link=navigation.locator(`[data-succession] a[href$="${movement.fragment}"]`).first();
          // Editions of one criterion share a page. Only a criterion that moved has a link to follow.
          if(await link.count())await link.click();
          else await navigation.evaluate(fragment=>{location.hash=fragment},movement.fragment);
          await navigation.waitForURL(destination=>destination.hash===movement.fragment);
          receipts[row.id].navigation=await navigation.evaluate(({fragment,date})=>{
            const anchor=document.querySelector(fragment);
            const retained=coverageDate.current();
            coverageDate.select(date==='20191031'?'20191101':'20191031');
            return {anchor:Boolean(anchor),hash:location.hash,date:retained,
              after_state:anchor?.closest('[data-criterion-edition]')?.querySelector('[data-status]')?.dataset.status};
          },{fragment:movement.fragment,date:row.care_date});
        }
      }catch(error){
        receipts[row.id]={error:error.name};
      }
    }
    fs.writeFileSync(output,JSON.stringify(receipts));
  }finally{
    await browser.close();
  }
}
main().catch(error=>{
  process.stderr.write(error.name+'\n');
  process.exitCode=1;
});
