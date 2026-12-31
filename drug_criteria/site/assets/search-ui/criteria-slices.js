// Direct matches from small files, shown until the full criteria index is in place.
const slicePin=document.querySelector('meta[name="search-slices"]');
const sliceFiles=new Map();
// One limit for the whole early step, so a stalled small file cannot hold back the full index.
let sliceWait=3000,finderWait=5000;
let answering=false,coreStarted=false,coreArrived=false,fullCoverage=null;
// How long a small file may stay silent before it is asked for again.
let askAgain=1000;
// Of many small files one can fail or get stuck on its way, and all of them are needed. The first answer counts.
// The second request leaves the browser's cache aside, where it would wait for the first one.
function getSmall(url){
  return new Promise((resolve,reject)=>{
    let second;
    const again=()=>{clearTimeout(timer);return second||=getJson(url,{cache:'no-store'})};
    const timer=setTimeout(()=>again().then(resolve,()=>{}),askAgain);
    getJson(url).then(file=>{clearTimeout(timer);resolve(file)},()=>again().then(resolve,reject));
  });
}
function sliceFile(path){
  const {build}=slicePin.dataset;
  if(!sliceFiles.has(path))sliceFiles.set(path,getSmall(`${slicePin.content}${path}?v=${build}`).then(file=>{
    if(file.build!==build)throw new Error(`criteria data build ${file.build}`);
    return file;
  }).catch(error=>{
    // The next query asks again.
    sliceFiles.delete(path);
    throw error;
  }));
  return sliceFiles.get(path);
}
function dropSlices(){
  if(!data.criteria.partial)return;
  const {restFailed,meaning}=data.criteria;
  Object.assign(data.criteria,emptyCriteria(),{partial:false,state:restFailed?'failed':'loading'});
  if(fullCoverage)useCoverage(fullCoverage);
  else Object.assign(data.coverage,{state:restFailed&&meaning.brand?'failed':'loading',members:null,responseView:null});
}
function showSlices(current){
  return current.sliceStep=readSlices(current);
}
const plainDay=()=>!Object.keys(activeFilters).length&&!coverageDates?.inForceOnly?.()&&CoverageDate.valid(coverageDates?.current?.())?coverageDates.current():'';
// The rows depend on the day and the filters too, because a broad word reads only the criteria that lead on a day.
const sliceKey=({key})=>JSON.stringify([key,plainDay(),activeFilters]);
function slicesFor({terms,brand,typed}){
  // "대장암 1차" is all filter: its criteria are the ones filed under the cancer.
  const chapter=activeFilters.cancer?.split(' /')[0],day=plainDay();
  return SearchCore.criterionSlices(terms.length||!chapter?[...terms,...typed?[typed]:[]]:[chapter],brand?.[0]||'',sliceFile,
    terms.length&&day?{typed,day,brand}:null);
}
async function readSlices(current){
  const meaning=searchMeaning([current.query]),key=sliceKey(meaning);
  if(current.slices===key)return;
  current.slices=key;
  const found=await slicesFor(meaning);
  if(current.slices===key)showFound(current,found,meaning);
}
function showFound(current,found,meaning,complete){
  if(coreArrived||current!==view||!found?.raw.length)return;
  if(complete)current.whole=[found,meaning];
  Object.assign(data.criteria,{partial:true,raw:found.raw,meaning});
  useCoverage(found.view);
  applyCriteria();
  const [lead]=current.criteria;
  // The related-criteria data can still find a title in force, so an ended title found by its words waits for it.
  // Among a few criteria the nearest word means nothing, so only complete rows may be merely similar.
  if(lead&&(complete||lead.tier!=='semantic'&&(lead.matchType!==SearchCore.TITLE_WORDS||stands(lead.representative))))return;
  if(current.whole&&!complete)return showFound(current,...current.whole,true);
  dropSlices();
  updateCriteria();
}
// Product names can change what a query means. The rows on screen keep answering the meaning they were fetched
// for until the rows for the new one arrive.
// Once a product is confirmed, the rows and titles on screen answer as its own at once: what was merely similar goes.
function refreshSlices(){
  if(coreArrived||!view.slices)return;
  const meaning=searchMeaning([view.query]),{criteria}=data;
  if(view.slices===sliceKey(meaning))return;
  if(meaning.brand){
    const titles=document.getElementById('sec-titles');
    if(titles?.similar)titles.remove();
    if(view.whole)view.whole[1]=meaning;
    if(criteria.partial&&!criteria.meaning.brand){
      criteria.meaning=meaning;
      if(!rankedCriteria(queryTerms()).length)dropSlices();
    }
  }
  showSlices(view).catch(console.error);
}
// What the finder ranks best for the typed words, whatever the wording: null when it could not be read.
// With the full index in place it only sets the order.
async function readFinder(current){
  // A small file that never arrives must not leave the page waiting.
  const late=new Promise((_,reject)=>setTimeout(reject,finderWait,new Error('찾기 파일 응답 시간이 초과되었습니다.')));
  const found=await Promise.race([SearchCore.foundSlices(SearchCore.finderPhrase(current.query),sliceFile,searchMeaning([current.query]).terms[0]),late]).catch(error=>{console.error(error);return {keys:null,raw:[]}});
  Object.assign(current,{scored:found.scored,wordRules:found.words,places:found.places});
  current.found=found.keys;
  if(current===view&&coreArrived)updateCriteria();
  return found;
}
// What the finder ranks best among the criteria that pass the filters. It numbers the criteria by series, class and key.
function foundAmong({found,scored,places},shown){
  // With part of the index the places are not known yet.
  if(!scored||data.criteria.partial)return new Map(found.filter(key=>shown.has(key)).map(key=>[key,places?.get(key)]));
  const order=([key,[{series='',class_no}]])=>[series,class_no,key];
  const keys=[...data.criteria.byKey].map(order).sort((a,b)=>SearchCore.compareKeys(a,b)).map(([,,key])=>key);
  return new Map(SearchCore.finderRanked(scored,position=>shown.has(keys[position])).map(position=>[keys[position],position]));
}
// A product name puts the criteria of its ingredient first, and beside them what is merely similar is another drug.
let namesWait=1500;
const namesRead=names=>Promise.race([names,new Promise(resolve=>setTimeout(resolve,namesWait))]);
// The titles that will lead, with their links, while the texts are on their way. The cards take their place.
async function showTitles(current){
  const day=plainDay();
  if(!day)return;
  const {terms,brand,typed}=searchMeaning([current.query]);
  const titles=await SearchCore.firstTitles([...terms,...typed?[typed]:[]],SearchCore.finderPhrase(current.query),{typed,day,brand},sliceFile);
  if(current!==view||coreArrived||current.criteria.length||!titles.length||day!==plainDay()||titles.similar&&searchMeaning([current.query]).brand)return;
  const links=[],section=el('section',undefined,'block criteria');section.id='sec-titles';section.dataset.day=day;section.similar=titles.similar;
  section.append(el('h2',titles.similar?'관련 급여기준':'급여기준'),...titles.map(([title,position],index)=>{
    const article=el('article',undefined,'criterion'),heading=el('h3'),link=el('a',title);
    links.push([link,position]);
    heading.append(link);article.append(heading);
    if(!index)article.append(el('p','시행일과 본문을 불러오는 중…','meta titles-wait'));
    return article;
  }));
  root.prepend(section);
  // The addresses are a file of their own, so that a title need not wait for them.
  const {pages}=await sliceFile('pages.json');
  for(const [link,position] of links){
    const path=pages[position];
    link.href=typeof path==='string'?`criteria/${path}.html`:criterionPath({key:path[0]});
    link.dataset.coverageLink='';coverageDates?.carry?.(link);
  }
}
async function earlyResults(current,names,finding){
  // Most queries name no product: their files are asked for while the names are read.
  slicesFor(searchMeaning([current.query])).catch(()=>{});
  await namesRead(names);
  if(current!==view)return;
  showTitles(current).catch(console.error);
  await showSlices(current);
  if(current.criteria.length||current!==view)return;
  // Under a filter the ones left out decide, so the full index answers.
  if(!Object.keys(activeFilters).length&&!coverageDates?.inForceOnly?.()){
    const found=await finding;
    if(current!==view||current.criteria.length)return;
    showFound(current,found,searchMeaning([current.query]),true);
  }
}
async function startCore(current){
  const finding=slicePin&&readFinder(current);
  // A query typed over another one still gets its small files while the full index has not been asked for.
  if(answering){await showSlices(current).catch(console.error);return}
  if(!slicePin||coreStarted)return;
  answering=true;
  coreStarted=true;
  data.criteria.state=data.coverage.state='loading';
  const {oncology}=searchLanes(current),{literal,filters}=current.queryShapeCache;
  const names=oncology&&!(literal&&Object.keys(filters).length)?null:new Promise(resolve=>loadHiraProducts(false,()=>{
    resolve();
    if(searchMeaning([current.query]).brand)updateCriteria();
  }).then(resolve,resolve));
  await Promise.race([earlyResults(current,names,finding).catch(console.error),new Promise(resolve=>setTimeout(resolve,sliceWait))]);
  answering=coreStarted=false;
  await loadCore();
}
// A phone that changes networks drops what it was downloading.
const twice=load=>load().catch(()=>new Promise(resolve=>setTimeout(resolve,askAgain)).then(load));
async function loadCore(){
  if(coreStarted)return;
  coreStarted=true;
  data.criteria.restFailed=false;
  if(!slicePin){
    const criteria=loadCriteria();
    if(coveragePin)loadCoverage();
    await criteria;
    ensureDocuments();
    return;
  }
  if(!data.criteria.partial)data.criteria.state=data.coverage.state='loading';
  if(view)renderStatus();else setStatus();
  const [criteria,coverage]=await Promise.allSettled([
    twice(fetchCriteria).then(async loaded=>{await hashCriteria(loaded.bytes);return loaded}),
    twice(fetchCoverage).then(loaded=>{
      // Code results need only the dates, so they do not wait for the criteria.
      fullCoverage=loaded;
      if(!data.criteria.partial){
        useCoverage(loaded);
        if(view){renderStatus();scheduleSearchSources(view)}else setStatus();
      }
      return loaded;
    }),
  ]);
  const failed=[criteria,coverage].find(({status})=>status==='rejected');
  if(failed&&(criteria===failed||data.criteria.partial)){
    // The rows on screen stay. The next search, or the button, asks for the rest again.
    console.error(failed.reason);
    coreStarted=false;
    data.criteria.restFailed=true;
    if(data.criteria.partial&&view?.criteria.length)data.criteria.state='ready';
    else{
      dropSlices();
      data.criteria.state='failed';
      if(coverage===failed||coverage.status==='rejected')data.coverage.state='failed';
    }
    updateCriteria();
    ensureDocuments();
    return;
  }
  coreArrived=true;
  dropSlices();
  if(coverage.status==='fulfilled')useCoverage(coverage.value);
  else{data.coverage.state='failed';console.error(coverage.reason)}
  useCriteria(criteria.value);
  applyCriteria();
  ensureDocuments();
}
