// Direct matches from small files, shown until the full criteria index is in place.
const slicePin=document.querySelector('meta[name="search-slices"]');
const sliceFiles=new Map();
// One limit for the whole early step, so a stalled small file cannot hold back the full index.
let sliceWait=3000;
let answering=false,coreStarted=false,coreArrived=false,fullCoverage=null;
function sliceFile(path){
  const {build}=slicePin.dataset;
  if(!sliceFiles.has(path))sliceFiles.set(path,getJson(`${slicePin.content}${path}?v=${build}`).then(file=>{
    if(file.build!==build)throw new Error(`criteria data build ${file.build}`);
    return file;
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
async function readSlices(current){
  const meaning=searchMeaning([current.query]),{terms,brand,key}=meaning;
  if(current.slices===key)return;
  current.slices=key;
  const found=await SearchCore.criterionSlices(terms,brand?.[0]||'',sliceFile);
  if(coreArrived||current!==view||current.slices!==key||!found?.raw.length)return;
  Object.assign(data.criteria,{partial:true,raw:found.raw,meaning});
  useCoverage(found.view);
  applyCriteria();
  if(current.criteria.length)return;
  dropSlices();
  updateCriteria();
}
// Product names can change what a query means. The rows on screen keep answering the meaning they were fetched
// for until the rows for the new one arrive.
function refreshSlices(){
  if(!coreArrived&&view.slices&&view.slices!==searchMeaning([view.query]).key)showSlices(view).catch(console.error);
}
// The full index is large and slow to read on a phone, so it gives the product names up to a second.
async function earlyResults(current,names){
  await showSlices(current);
  if(current.criteria.length||current!==view)return;
  // A single syllable has no small files, whatever the product names say.
  if(Array.from(SearchCore.compactName(current.query)).length<2)return;
  await Promise.race([names?.then(()=>current.sliceStep),new Promise(resolve=>setTimeout(resolve,1000))]);
}
async function startCore(current){
  // A query typed over another one still gets its small files while the full index has not been asked for.
  if(answering){await showSlices(current).catch(console.error);return}
  if(!slicePin||coreStarted)return;
  answering=true;
  coreStarted=true;
  data.criteria.state=data.coverage.state='loading';
  const names=searchLanes(current).oncology?null:loadHiraProducts();
  await Promise.race([earlyResults(current,names).catch(console.error),new Promise(resolve=>setTimeout(resolve,sliceWait))]);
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
