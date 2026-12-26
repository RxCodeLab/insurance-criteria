// Direct matches from small files, shown until the full criteria index is in place.
const slicePin=document.querySelector('meta[name="search-slices"]');
const sliceFiles=new Map();
// One limit for the whole early step, so a stalled small file cannot hold back the full index.
let sliceWait=3000,finderWait=5000;
let answering=false,coreStarted=false,coreArrived=false,fullCoverage=null;
function sliceFile(path){
  const {build}=slicePin.dataset;
  if(!sliceFiles.has(path))sliceFiles.set(path,getJson(`${slicePin.content}${path}?v=${build}`).then(file=>{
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
  Object.assign(data.criteria,emptyCriteria(),{partial:false,state:'loading'});
  if(fullCoverage)useCoverage(fullCoverage);
  else Object.assign(data.coverage,{state:'loading',members:null,responseView:null});
}
function showSlices(current){
  return current.sliceStep=readSlices(current);
}
const plainDay=()=>!Object.keys(activeFilters).length&&!coverageDates?.inForceOnly?.()&&CoverageDate.valid(coverageDates?.current?.())?coverageDates.current():'';
// The rows depend on the day and the filters too, because a broad word reads only the criteria that lead on a day.
const sliceKey=({key})=>JSON.stringify([key,plainDay(),activeFilters]);
async function readSlices(current){
  const meaning=searchMeaning([current.query]),{terms,brand,typed}=meaning,key=sliceKey(meaning),day=plainDay();
  if(current.slices===key)return;
  current.slices=key;
  // "대장암 1차" is all filter: its criteria are the ones filed under the cancer.
  const chapter=activeFilters.cancer?.split(' /')[0];
  const found=await SearchCore.criterionSlices(terms.length||!chapter?[...terms,...typed?[typed]:[]]:[chapter],brand?.[0]||'',sliceFile,
    terms.length&&day?{typed,day}:null);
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
function refreshSlices(){
  if(!coreArrived&&view.slices&&view.slices!==sliceKey(searchMeaning([view.query])))showSlices(view).catch(console.error);
}
// No criterion holds the query: show the similar ones. Under a filter the ones left out decide, so the full index answers.
async function showSimilar(current){
  if(!data.lookup.value||current!==view||Object.keys(activeFilters).length||coverageDates?.inForceOnly?.())return;
  // Procedure names from this data can change the meaning, and then the direct matches come first.
  await showSlices(current);
  if(current!==view||current.criteria.length)return;
  const meaning=searchMeaning([current.query]);
  if(meaning.brand||meaning.terms.length!==1)return;
  const found=await SearchCore.similarSlices(data.lookup.value,[meaning.terms[0],meaning.reading].filter(Boolean),meaning.spoken,sliceFile);
  if(meaning.key===searchMeaning([current.query]).key)showFound(current,found,meaning,true);
}
// What the finder ranks best for the typed words, whatever the wording. With the full index in place it only sets the order.
async function readFinder(current){
  // A small file that never arrives must not leave the page waiting.
  const late=new Promise((_,reject)=>setTimeout(reject,finderWait,new Error('찾기 파일 응답 시간이 초과되었습니다.')));
  const found=await Promise.race([SearchCore.foundSlices(SearchCore.finderPhrase(current.query),sliceFile),late]).catch(error=>{console.error(error);return {keys:[],raw:[]}});
  current.found=found.keys;
  if(current===view&&coreArrived)updateCriteria();
  return found;
}
// The full index is large and slow to read on a phone, so it gives the product names and the similar criteria one
// second between them.
async function earlyResults(current,names,finding){
  await showSlices(current);
  if(current.criteria.length||current!==view)return;
  // Under a filter the ones left out decide, so the full index answers.
  if(!Object.keys(activeFilters).length&&!coverageDates?.inForceOnly?.()){
    // A product name that is recognized puts the criteria of its ingredient first.
    const [found]=await Promise.all([finding,Promise.race([names?.then(()=>current.sliceStep),new Promise(resolve=>setTimeout(resolve,500))])]);
    if(current!==view||current.criteria.length)return;
    showFound(current,found,searchMeaning([current.query]),true);
    if(current.criteria.length)return;
  }
  // A single syllable has no small files, whatever the product names say.
  if(Array.from(SearchCore.compactName(current.query)).length<2)return;
  const lookup=loadLookup(),second=new Promise(resolve=>setTimeout(resolve,1000,true));
  if(await Promise.race([names?.then(()=>current.sliceStep),second])===true)return;
  if(current.criteria.length||current!==view)return;
  await Promise.race([lookup?.then(()=>showSimilar(current)),second]);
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
  const names=oncology&&!(literal&&Object.keys(filters).length)?null:loadHiraProducts();
  await Promise.race([earlyResults(current,names,finding).catch(console.error),new Promise(resolve=>setTimeout(resolve,sliceWait))]);
  answering=coreStarted=false;
  await loadCore();
}
async function loadCore(){
  if(coreStarted)return;
  coreStarted=true;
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
    fetchCriteria().then(async loaded=>{await hashCriteria(loaded.bytes);return loaded}),
    fetchCoverage().then(loaded=>{
      // Code results need only the dates, so they do not wait for the criteria.
      fullCoverage=loaded;
      if(!data.criteria.partial){
        useCoverage(loaded);
        if(view){renderStatus();scheduleSearchSources(view)}else setStatus();
      }
      return loaded;
    }),
  ]);
  coreArrived=true;
  dropSlices();
  if(coverage.status==='fulfilled')useCoverage(coverage.value);
  else{data.coverage.state='failed';console.error(coverage.reason)}
  if(criteria.status==='fulfilled'){useCriteria(criteria.value);applyCriteria()}
  else{data.criteria.state='failed';console.error(criteria.reason);updateCriteria()}
  ensureDocuments();
}
