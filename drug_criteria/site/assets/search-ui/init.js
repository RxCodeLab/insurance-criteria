const {codeKey,targetShard,targetMatches,queryShape,productQuery,compactName,hiraProductRoute,hiraProductGroups,productQueryKey,criteriaPhrase,brandQuery,titleNamesBrand,phraseIn,productsFirst,checkedProducts,hiraProductResults,TIER_LABELS,SIMILAR_NOTE,lookupCandidates,criterionCodePostings,checkedLookup,MFDS_GROUP_LIMIT,CRITERIA_LIMIT,TRUNCATED,dateLabel,criterionNoticeHeading,searchableCriterion,distinctClassHeader,byNewest,groupsBy,groupCriteria,buildMfdsIndex,matchMfds,materializeMfds,indicationGroups,baseProductRows,productTerms,productResults,searchTerms,groupRepresentative,shortProductName,numberedLines}=SearchCore;
const q=document.querySelector('#q'),bar=document.querySelector('.bar'),counts=document.querySelector('#result-counts'),status=document.querySelector('#status'),root=document.querySelector('#results'),intro=document.querySelector('#intro');
const recovery=document.querySelector('#search-recovery'),sectionRecovery=document.querySelector('#section-recovery'),catalogStats=document.querySelector('#catalog-stats');
const barInput=q.parentElement;
const coveragePin=document.querySelector('meta[name="coverage-phase1"]');
const phasedSearch=Boolean(coveragePin&&stage4bSite);
const everydayMeta=document.querySelector('meta[name="everyday-names"]'),everydayWords=JSON.parse(everydayMeta?.content||'{}');
const writtenWords=(everydayMeta?.dataset?.written||'').split(' ');
const newestNotices=JSON.parse(document.querySelector('meta[name="newest-notices"]')?.content||'{}');
const coverageDates=typeof coverageDate==='undefined'?null:coverageDate;
const stickyObserver=new ResizeObserver(updateScrollMargin);
stickyObserver.observe(barInput,{box:'border-box'});
updateScrollMargin();
const pageTitle=document.title;
const countRows=new Map(),statusRows=new Map(),recoveryRows=new Map(),sectionRecoveryRows=new Map();
if(status.firstElementChild)statusRows.set('criteria-loading',status.firstElementChild);
const data={hiraProducts:{state:'idle',value:null},coverage:{state:'idle',members:null},lookup:{state:'idle',value:null},criteria:{rows:null,latest:new Map(),revisionsOf:new Map(),byKey:new Map(),state:'loading'},mfds:{full:null,promise:null,state:'idle'},documents:{rows:null,state:'idle'}};
let view=null;
const filterHost=document.querySelector('#search-filters');
let manualFilters=filterHost?filtersFromUrl():{};
let ownedFilters={},ownedQuery='';
const ownedFromUrl=(new URLSearchParams(location.search).get('qf')||'').split(',');
for(const key of ['cancer','line'])if(ownedFromUrl.includes(key)&&manualFilters[key]){
  ownedFilters[key]=manualFilters[key];delete manualFilters[key];
}
let activeFilters={...manualFilters,...ownedFilters};
const updateFilters=filterHost?createFilters(filterHost):null;
const initialQuery=new URLSearchParams(location.search).get('q');
if(initialQuery!==null){q.value=initialQuery;ownedQuery=SearchCore.parseQuery(q.value).literal||SearchCore.parseQuery(q.value).query;}
let committedQuery=q.value,composing=false;
const controlsFilters=()=>({...manualFilters,...ownedFilters});
function applyQuery(explicit){
  invalidateHostedCandidates();
  invalidateDatedResponse();
  const parsed=SearchCore.parseQuery(q.value,coverageDates?.current?.(),coverageDates?.select?CoverageDate.valid:undefined);
  const inline=Object.keys(parsed.filters).length>0;
  const key=parsed.literal||parsed.query;
  if(ownedQuery!==key)ownedFilters={};
  if(explicit&&inline){ownedFilters={...parsed.filters};ownedQuery=key;}
  committedQuery=explicit&&inline&&parsed.literal?parsed.literal:parsed.inline?parsed.query:q.value;
  activeFilters={...manualFilters,...ownedFilters,...parsed.filters};
  if(explicit&&(inline||parsed.inline))q.value=committedQuery;
  if(parsed.inline)coverageDates?.select(parsed.day);
  syncUrl();
}
function commitInput(){applyQuery(true)}
function removeFilters(keys){
  for(const key of keys){delete ownedFilters[key];delete manualFilters[key];}
  const parsed=SearchCore.parseQuery(q.value);
  if(keys.some(key=>key in parsed.filters))q.value=SearchCore.removeQueryFilters(q.value,keys);
  ownedQuery=SearchCore.parseQuery(q.value).literal||SearchCore.parseQuery(q.value).query;
  applyQuery(false);
  updateCriteria();
}
const mfdsFiles=new Map();
const productQueries=new Map();
if(initialQuery!==null&&coverageDates?.select)commitInput();
if(queryTerms().length)render();
else if(initialQuery!==null)syncUrl();
if(responsePin)coverageDates?.resolveStates?.((element,day)=>datedBadges.has(element)&&datedStatus()==='ready'?datedEntry(datedBadges.get(element),day):undefined);
coverageDates?.onChange?.(day=>{
  shownSearch=location.search;
  invalidateHostedCandidates();
  invalidateDatedResponse();
  if(view){updateHiraPriceDates(day);updateCriteria()}
});
if(slicePin)showCatalogSize(slicePin.dataset.revisions);
// A page opened on a query starts with the slices; the home page loads the full index while the reader types.
if(!slicePin||!view)loadCore();
// Back from a page: the link that was followed returns to its place on the screen, as results arrive above it.
const sameLinks=href=>[...document.querySelectorAll('a[href]')].filter(link=>link.getAttribute('href')===href);
addEventListener('click',event=>{
  const link=event.target.closest?.('a[href]'),card=link?.closest('article,section'),href=link?.getAttribute('href');
  if(!link||link.target==='_blank'||href[0]==='#')return;
  try{
    if(card)sessionStorage.setItem('left-at',JSON.stringify([location.search,href,card.getBoundingClientRect().top,sameLinks(href).indexOf(link)]));
    else sessionStorage.removeItem('left-at');
  }catch{}
});
if(globalThis.performance?.getEntriesByType?.('navigation')[0]?.type==='back_forward'){
  let place;
  try{place=JSON.parse(sessionStorage.getItem('left-at'))}catch{}
  if(place?.[0]===location.search){
    const follow=new ResizeObserver(()=>{
      const card=sameLinks(place[1])[place[3]]?.closest('article,section');
      if(!card)return;
      history.scrollRestoration='manual';
      scrollBy(0,card.getBoundingClientRect().top-place[2]);
    });
    follow.observe(document.body);
    // The reader's own movement ends it.
    for(const type of ['wheel','touchstart','pointerdown','keydown'])addEventListener(type,()=>{follow.disconnect();history.scrollRestoration='auto'},{once:true,passive:true});
  }
}
// Back after a cancer button: the address says what to show, including the date and the query.
addEventListener('popstate',()=>{if(location.search!==shownSearch)location.reload()});
const handleInput=()=>{applyQuery(false);scheduleRender()};
counts.addEventListener('focusin',event=>{
  if(event.target.matches(':focus-visible'))event.target.scrollIntoView({block:'nearest',inline:'nearest'});
});
q.addEventListener('compositionstart',()=>{composing=true;clearTimeout(renderTimer)});
q.addEventListener('compositionend',()=>{composing=false;handleInput()});
q.addEventListener('input',event=>{if(!composing&&!event.isComposing)handleInput()});
q.addEventListener('keydown',event=>{
  if(event.key!=='Enter'||composing||event.isComposing||event.keyCode===229)return;
  clearTimeout(renderTimer);
  if(committedQuery!==q.value||Object.keys(SearchCore.parseQuery(q.value).filters).length)commitInput();
  updateCriteria();
  if(matchMedia('(pointer:coarse)').matches)q.blur();
});
if(!queryTerms().length&&matchMedia('(pointer:fine)').matches)q.focus();
intro.addEventListener('click',event=>{
  const button=event.target.closest('button[data-q]');if(!button)return;
  q.value=button.dataset.q;commitInput();render();
  if(event.detail===0&&intro.hidden)q.focus();
});
