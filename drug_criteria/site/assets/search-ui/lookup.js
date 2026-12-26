const lookupPin=document.querySelector('meta[name="search-lookup"]');
let hostedCandidates=null,hostedGate=null,hostedSession=0;
const responsePin=document.querySelector('meta[name="search-response"]');
let activeDatedResponse=null,datedStates=null,datedRows=null,datedIndex=null,datedPainted=null;
function criteriaWithheld(){
  return view&&activeDatedResponse?.state==='failed'?'진료일 검색 자료를 확인할 수 없어 급여기준 결과를 표시하지 않습니다.':null;
}
function invalidateDatedResponse(){
  activeDatedResponse=null;
}
function hashCriteria(bytes){
  if(!responsePin)return;
  datedIndex={bytes,hex:null};
  return crypto.subtle.digest('SHA-256',bytes).then(hash=>{
    if(datedIndex?.bytes!==bytes)return;
    datedIndex.hex=Array.from(new Uint8Array(hash),byte=>byte.toString(16).padStart(2,'0')).join('');
  }).catch(error=>{
    if(datedIndex?.bytes!==bytes)return;
    datedIndex.hex='';
    console.error(error);
  }).then(()=>{
    if(view&&data.criteria.state==='ready'&&datedPainted!==datedStatus())updateCriteria();
  });
}
function datedStatus(){
  const sources=[data.coverage.state,data.criteria.state];
  if(sources.includes('failed'))return 'failed';
  if(sources.some(state=>state!=='ready'))return 'loading';
  const coverage=data.coverage.responseView,raw=data.criteria.raw,runs=coverage?.response_feed_runs;
  if(!coverage||!Object.hasOwn(coverage,'response_feeds')||!coverage.response_spec||!SearchCore.validFeedRuns(runs)||
      !/^[a-f0-9]{64}$/.test(coverage.response_index_sha256??'')||!Array.isArray(raw)||
      runs.reduce((total,[,count])=>total+count,0)!==raw.length)return 'failed';
  if(data.criteria.partial)return 'ready';
  if(!data.criteria.responseBytes||datedIndex?.bytes!==data.criteria.responseBytes)return 'failed';
  if(datedIndex.hex===null)return 'loading';
  return datedIndex.hex===coverage.response_index_sha256?'ready':'failed';
}
function repaintDatedStates(){
  const status=responsePin?datedStatus():null;
  if(status===datedPainted)return;
  const resolved=(status==='ready')!==(datedPainted==='ready');
  datedPainted=status;
  if(resolved&&coverageDates)for(const element of document.querySelectorAll('[data-coverage-state]'))coverageDates.paintState(element);
}
function datedLane(day){
  const filters=JSON.stringify(activeFilters),rows=data.criteria.rows;
  if(datedStates?.day!==day||datedStates.rows!==rows||datedStates.filters!==filters){
    const coverage=data.coverage.responseView,spec=coverage.response_spec;
    const origins=SearchCore.responseFeedOrigins(coverage.response_feed_runs,spec.filters.criterion_feeds);
    const allowed=Object.keys(activeFilters).length?(record,index)=>matchesFilters(criterionFacets(rows[index])):null;
    const reader=SearchCore.datedStateReader(data.criteria.raw,origins,coverage,spec,CoverageDate,day);
    if(datedRows?.rows!==rows)datedRows={rows,indexes:new Map(rows.map((row,index)=>[row,index]))};
    const {indexes}=datedRows;
    let empty=null;
    datedStates={day,rows,filters,state:row=>indexes.has(row)?reader.state(indexes.get(row)):undefined,
      get empty(){return empty??=reader.empty(allowed)}};
  }
  return datedStates;
}
function datedEntry(record,day){
  const uncovered=data.coverage.responseView?.response_spec?.date_adapter?.uncovered_member_state??'해당일 확인 불가';
  if(!CoverageDate.valid(day)||datedStatus()!=='ready')return {state:uncovered,label:uncovered,stands:false};
  return datedLane(day).state(record)??{state:uncovered,label:uncovered,stands:false};
}
function datedState(record,day){
  return datedEntry(record,day).state;
}
function datedCriteria(){
  if(!responsePin)return null;
  const status=datedStatus();
  if(status==='failed'||status==='ready'&&!CoverageDate.valid(coverageDates?.current?.())){
    activeDatedResponse={state:'failed'};
    return [];
  }
  return null;
}
function settleDatedCriteria(groups){
  if(!responsePin)return groups;
  if(datedStatus()!=='ready'){
    activeDatedResponse=null;
    return groups;
  }
  const {empty}=datedLane(coverageDates.current());
  activeDatedResponse={state:groups.length?'answered':empty.state,empty,groups,totals:criterionTotals(groups)};
  return groups;
}
function hostedRequest(){
  const lookup=data.lookup.value;
  return {query:view?.query,date:coverageDates?.current?.()??lookup?.as_of??null,
    filters:{...activeFilters,state:coverageDates?.inForceOnly?.()?['시행 중']:[]},
    mode:'default',build:data.coverage.build??lookup?.index_sha256??null,session:String(hostedSession)};
}
function invalidateHostedCandidates(){
  hostedCandidates=null;
  hostedGate?.invalidate();
}
function beginHostedCandidates(){
  if(!view)return null;
  if(!hostedGate){
    hostedGate=SearchCore.responseRequestGate();
    hostedSession++;
  }
  hostedCandidates=null;
  return hostedGate.submit(hostedRequest());
}
function criterionRecordsOf(key){
  return (data.criteria.byKey.get(key)||[]).filter(record=>matchesFilters(criterionFacets(record)));
}
function criteriaCandidates(terms,typed){
  const candidates=lookupCandidates(data.lookup.value,terms,data.criteria.codes,typed);
  const hosted=hostedCandidates?.request.query===terms.join(' ')&&
    hostedGate.accepts(hostedCandidates.request,hostedRequest())?hostedCandidates.keys:[];
  return {...candidates,semantic:[...candidates.semantic,...hosted]};
}
function receiveHostedCandidates(request,keys){
  if(!view||!hostedGate?.accepts(request,hostedRequest())||!Array.isArray(keys))return false;
  hostedCandidates={request,keys:keys.filter(key=>typeof key==='string')};
  updateCriteria();
  return true;
}
const lookupSettled=()=>!lookupPin||['ready','failed'].includes(data.lookup.state);
let lookupTimeout=15000;
class LookupMismatch extends Error{}
async function fetchPinned(pin,check,cache){
  const controller=new AbortController();
  let timer;
  const expired=new Promise((_,reject)=>{timer=setTimeout(()=>{
    controller.abort();
    reject(new Error('유사 기준 자료 응답 시간이 초과되었습니다.'));
  },lookupTimeout)});
  const read=async()=>{
    const options={signal:controller.signal};
    if(cache)options.cache=cache;
    const url=`${pin.content}?v=${pin.dataset.version||pin.dataset.sha256}`,response=await (!cache&&askedEarly(url)||fetch(url,options));
    if(!response.ok)throw new Error(`HTTP ${response.status}`);
    const bytes=await response.arrayBuffer();
    const hash=await crypto.subtle.digest('SHA-256',bytes);
    const hex=Array.from(new Uint8Array(hash),byte=>byte.toString(16).padStart(2,'0')).join('');
    // The product route list keeps the first 128 bits of each hash.
    if(pin.dataset.sha256.length<32||!hex.startsWith(pin.dataset.sha256))throw new LookupMismatch('유사 기준 자료의 버전이 다릅니다.');
    const text=new TextDecoder('utf-8',{fatal:true}).decode(bytes);
    return check(JSON.parse(text),text);
  };
  try{
    return await Promise.race([read(),expired]);
  }finally{
    clearTimeout(timer);
  }
}
async function loadPinned(pin,check,reload){
  try{
    return await fetchPinned(pin,check,reload?'reload':undefined);
  }catch(error){
    if(reload||!(error instanceof LookupMismatch))throw error;
    return fetchPinned(pin,check,'reload');
  }
}
let lookupLoad=null;
function loadLookup(reload=false){
  if(lookupPin&&!['loading','ready'].includes(data.lookup.state))lookupLoad=readLookup(reload);
  return lookupLoad;
}
async function readLookup(reload){
  data.lookup.state='loading';
  if(view)renderStatus();
  try{
    const lookup=await loadPinned(lookupPin,checkedLookup,reload);
    data.lookup.value=lookup;
    data.lookup.state='ready';
  }catch(error){
    data.lookup.state='failed';
    console.error(error);
  }
  if(!view)return;
  if(data.lookup.state==='ready'&&data.criteria.state==='ready'){
    if(data.documents.state==='ready'&&view.documentTerms!==effectiveSearchTerms([view.query]).join(' '))refreshDocuments();
    updateCriteria();
  }
  else if(responsePin&&data.criteria.state==='ready')updateCriteria();
  else renderStatus();
}
