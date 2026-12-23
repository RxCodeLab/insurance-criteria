// Direct matches from small files, shown until the full criteria index is in place.
const slicePin=document.querySelector('meta[name="search-slices"]');
const sliceFiles=new Map();
let coreStarted=false;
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
  Object.assign(data.criteria,{partial:false,state:'loading',rows:null,raw:null});
  Object.assign(data.coverage,{state:'loading',members:null,responseView:null});
}
async function showSlices(current){
  const terms=effectiveSearchTerms([current.query]);
  const brand=brandQuery(data.hiraProducts.value,current.query)?.[0]||'';
  const key=JSON.stringify([terms,brand]);
  if(current.slices===key)return;
  current.slices=key;
  const found=await SearchCore.criterionSlices(terms,brand,sliceFile);
  if(current!==view||!found?.raw.length)return;
  data.criteria.partial=true;
  data.criteria.raw=found.raw;
  useCoverage(found.view);
  applyCriteria();
  if(current.criteria.length)return;
  dropSlices();
  updateCriteria();
}
async function startCore(current){
  if(!slicePin||coreStarted)return;
  coreStarted=true;
  data.criteria.state=data.coverage.state='loading';
  try{
    const products=searchLanes(current).oncology?null:loadHiraProducts();
    await showSlices(current);
    await products;
    if(current===view&&data.hiraProducts.value)await showSlices(current);
  }catch(error){
    console.error(error);
  }
  coreStarted=false;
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
    fetchCriteria().then(async loaded=>{await hashCriteria(loaded.bytes);return loaded}),fetchCoverage(),
  ]);
  dropSlices();
  if(coverage.status==='fulfilled')useCoverage(coverage.value);
  else{data.coverage.state='failed';console.error(coverage.reason)}
  if(criteria.status==='fulfilled'){useCriteria(criteria.value);applyCriteria()}
  else{data.criteria.state='failed';console.error(criteria.reason);updateCriteria()}
  ensureDocuments();
}
