function updateScrollMargin(){
  const height=barInput.getBoundingClientRect().height;
  document.body.style.setProperty('--search-scroll-margin',`${height+12}px`);
}
function jump(label,id){
  const a=el('a',label,'jump-link');a.href=`#${id}`;
  a.addEventListener('click',event=>{
    event.preventDefault();const target=document.getElementById(id);if(!target)return;
    if(target.tagName==='DETAILS'&&!target.open){
      target.addEventListener('toggle',()=>{
        if(target.open&&document.activeElement===target.firstElementChild)target.scrollIntoView({block:'start'});
      },{once:true});
      target.open=true;
    }
    let ancestor=target.tagName==='SUMMARY'?target.parentElement:target;
    while((ancestor=ancestor.parentElement)){
      if(ancestor.tagName==='DETAILS')ancestor.open=true;
    }
    updateScrollMargin();
    const focused=target.tagName==='DETAILS'?target.firstElementChild:target;
    if(focused===target&&target.tagName!=='SUMMARY')target.tabIndex=-1;
    focused.focus({preventScroll:true});
    target.scrollIntoView({block:'start'});
  });
  return a;
}
function updateRows(container,rows,entries){
  const keys=new Set(entries.map(([key])=>key));
  for(const [key,node] of rows){
    if(keys.has(key))continue;
    node.remove();
    rows.delete(key);
  }
  entries.forEach(([key,create],index)=>{
    const node=rows.get(key)||create();
    if(container.children[index]!==node)container.insertBefore(node,container.children[index]||null);
    rows.set(key,node);
  });
}
const resultCountLabel=(label,n,unit)=>`${label} ${n.toLocaleString()}${unit} 보기`;
const documentsLabel='관련 고시문 및 첨부자료';
function setStatus(links=[],empty=false){
  updateRows(counts,countRows,links);
  const failures=sourceFailures();
  const criteriaFailure=failures.find(failure=>failure.id==='criteria');
  const allFailed=Boolean(view&&criteriaFailure)&&data.documents.state==='failed'&&hiraProductsSettled()&&
    !view.hiraRows?.length&&view.products.state!=='loading'&&view.products.state!=='ready';
  const top=allFailed?failures.filter(failure=>failure.id!=='coverage'):criteriaFailure?[criteriaFailure]:[];
  const local=failures.filter(failure=>!top.includes(failure));
  updateRows(status,statusRows,stateNotes(empty,local));
  const documentCount=view?.documents.length||0;
  updateRows(recovery,recoveryRows,top.length?[[`${top.map(failure=>failure.id+failure.message).join('|')}:${documentCount}:${view?.query}:${matchesFilters(documentFacets)}`,()=>{
    const panel=failurePanel(allFailed?'검색 자료를 불러오지 못했습니다':criteriaFailure.message,top);
    if(documentCount&&matchesFilters(documentFacets)){
      const link=jump(filterHost?documentsLabel:resultCountLabel(documentsLabel,documentCount,'건'),'sec-docs');
      link.className='jump-link recovery-documents';panel.append(link);
    }
    return panel;
  }]]:[]);
  updateRows(sectionRecovery,sectionRecoveryRows,local.map(failure=>[`${view?.query}:${failure.id}:${failure.message}`,()=>{
    const panel=failurePanel(failure.label,[failure]);
    panel.id=`recovery-${failure.id}`;
    return panel;
  }]));
}
function retryButton(label,retry){
  const button=el('button',`${label} 다시 불러오기`,'retry');button.type='button';
  button.addEventListener('click',retry);
  return button;
}
function retryNote(label,message,retry){
  const note=el('span',`${message} `);
  note.append(retryButton(label,retry));
  return note;
}
function failurePanel(title,failures){
  const panel=el('section',undefined,'search-failure');
  panel.append(el('h2',title));
  for(const {label,message,retry} of failures){
    const row=el('div',undefined,'failure-source');
    if(message!==title)row.append(el('p',message));
    row.append(retryButton(label,retry));
    panel.append(row);
  }
  return panel;
}
function sourceFailures(){
  const failures=[];
  if(data.criteria.state==='failed'||data.criteria.restFailed)failures.push({id:'criteria',label:'급여기준',
    message:data.criteria.state==='failed'?'급여기준을 불러오지 못했습니다':'나머지 급여기준을 불러오지 못했습니다',retry:slicePin?loadCore:loadCriteria});
  const current=view;
  if(current?.stage4bState==='failed')failures.push({id:'stage4b',label:'치료재료·행위·산정특례',
    message:'치료재료·행위·산정특례 자료를 불러오지 못했습니다.',retry:()=>{
      current.stage4b=null;showStage4b(current);
    }});
  if(['failed','stale'].includes(current?.products.state))failures.push({id:'mfds',label:'식약처 허가 품목',
    message:'식약처 허가 품목을 불러오지 못했습니다.'+(current.products.state==='stale'
      ?' 사이트가 갱신되었습니다. 계속 실패하면 새로고침해 주세요.':''),
    retry:()=>showProducts(current,mfdsSearchTerms([current.query]))});
  if(data.coverage.state==='failed')failures.push({id:'coverage',label:'수록 범위 자료',
    message:'수록 범위 자료를 불러오지 못했습니다.',retry:loadCoverage});
  if(current&&data.hiraProducts.state==='failed')failures.push({id:'hira-products',label:'약가기준 품목',
    message:'약가기준 품목을 불러오지 못했습니다.',retry:()=>loadHiraProducts(true)});
  if(current&&data.lookup.state==='failed')failures.push({id:'lookup',label:'유사 기준 자료',
    message:'유사 기준 자료를 불러오지 못했습니다.',retry:()=>loadLookup(true)});
  if(current&&data.documents.state==='failed'&&(!phasedSearch||searchLanes(current).documents))failures.push({id:'docs',label:'관련 문서 검색 자료',
    message:'관련 문서 검색 자료를 불러오지 못했습니다.',retry:retryDocuments});
  if(current&&cardLinksFailed)failures.push({id:'card-links',label:'약제 정보·허가사항 연결',
    message:'약제 정보와 허가사항 연결을 불러오지 못했습니다. 계속 실패하면 새로고침해 주세요.',retry:loadCardLinks});
  return failures;
}
function stateNotes(empty,localFailures){
  const notes=[];
  const message=(key,text)=>notes.push([key,()=>el('p',text)]);
  if(data.criteria.state==='loading'||data.criteria.partial&&!data.criteria.restFailed)message('criteria-loading','급여기준 검색 자료를 불러오는 중…');
  if(data.coverage.state==='loading')message('coverage-loading','수록 범위 자료를 불러오는 중…');
  if(view?.stage4bState==='pending')message('stage4b-loading','치료재료·행위·산정특례 자료를 불러오는 중…');
  if(view&&PRODUCT_NOTES[view.products.state])message(`products:${view.products.state}`,PRODUCT_NOTES[view.products.state]);
  if(view&&(data.documents.state==='loading'||data.documents.state==='idle'&&
      (!phasedSearch||searchLanes(view).documents)))message('documents-loading','관련 문서 검색 자료를 불러오는 중…');
  if(view&&data.hiraProducts.state==='loading')message('hira-products-loading','약가기준 품목을 불러오는 중…');
  if(view&&data.lookup.state==='loading')message('lookup-loading','유사 기준 자료를 불러오는 중…');
  const dated=view?activeDatedResponse:null,withheld=criteriaWithheld();
  if(withheld){
    message('dated-search-failed',withheld);
    empty=false;
  }
  for(const failure of localFailures){
    if(failure.id==='mfds'){
      notes.push(['failed:mfds',()=>{
        const note=el('p','식약처 허가 품목 검색 결과를 불러오지 못했습니다.');
        note.append(' ',jump('식약처 복구로 이동','recovery-mfds'));
        return note;
      }]);
    }else message(`failed:${failure.id}`,failure.message);
  }
  if(view?.stage4bState==='failed')notes.push(['stage4b-recovery',()=>{
    const note=el('p');note.append(jump('치료재료·행위·산정특례 복구로 이동','recovery-stage4b'));return note;
  }]);
  const words=view?offeredWords():[];
  if(words.length&&!empty)notes.push([`words:${view.words.key}`,()=>wordsNode(words)]);
  if(empty)notes.push([`empty:${view.query}:${words.length}:${data.coverage.state}:${JSON.stringify(activeFilters)}`,()=>{
    const empty=el('section',undefined,'empty'),scopeValues=Object.values(activeFilters);
    const edit=el('button',scopeValues.length?'필터 해제':'검색어 수정','retry');
    edit.type='button';edit.addEventListener('click',()=>{
      if(scopeValues.length){removeFilters(Object.keys(activeFilters));q.focus()}
      else{q.focus();q.select()}
    });
    const source=el('p',undefined,'empty-official-source');
    source.append(officialDrugNoticeLink(),' 또는 ',officialHiraCriteriaLink(),'에서 급여기준을 확인하세요.');
    if(coveragePin){
      const scope=el('a','수록 범위');scope.href='coverage/index.html';scope.dataset.coverageLink='';
      coverageDates?.carry?.(scope);
      source.prepend(scope,' · ');
    }
    if(words.length)empty.append(el('h2','이 문구와 일치하는 결과 없음'),wordsNode(words));
    else if(scopeValues.length)empty.append(el('h2',`${scopeValues.join(' · ')}에서 일치 결과 0건`),source,el('p','여기에 없다고 해서 비급여라는 뜻은 아닙니다.'),edit);
    else{
      const note=el('p');
      note.append('기준명, 성분명, 제품명, 보험코드, 고시번호 또는 ',el('span','YYYY-MM-DD','nowrap'),' 형식의 시행일로 다시 검색해 보세요.');
      empty.append(el('h2',data.coverage.state==='failed'?'현재 불러온 검색 자료에서 일치 결과 없음':
        coveragePin?'검색 결과 0건 · 수록 자료에서 찾지 못했습니다':'일치 결과 0건'),
        note,source,el('p','여기에 없다고 해서 비급여라는 뜻은 아닙니다.'),edit);
    }
    return empty;
  }]);
  if(['uncovered','partial'].includes(dated?.state)){
    const line=SearchCore.responseEmptyLine(dated.empty,data.coverage.responseView.response_spec,
      data.coverage.responseView.response_feeds);
    message(`dated-search-${dated.state}`,line);
  }
  return notes;
}
let shownSearch=location.search;
const syncUrl=()=>{
  if(!coveragePin&&!filterHost){
    history.replaceState(null,'',queryTerms().length?`?q=${encodeURIComponent(committedQuery.trim())}`:location.pathname);
    shownSearch=location.search;
    return;
  }
  const url=new URL(location.href);
  if(queryTerms().length)url.searchParams.set('q',committedQuery.trim());else url.searchParams.delete('q');
  if(filterHost){
    const filters=controlsFilters();
    for(const key of Object.keys(filterFields)){
      if(filters[key])url.searchParams.set(key,filters[key]);else url.searchParams.delete(key);
    }
    const owned=Object.keys(ownedFilters);
    if(owned.length)url.searchParams.set('qf',owned.join(','));else url.searchParams.delete('qf');
  }
  history.replaceState(null,'',url);
  shownSearch=location.search;
  coverageDates?.refreshLinks();
};
let renderTimer=null;const scheduleRender=()=>{clearTimeout(renderTimer);renderTimer=setTimeout(render,150)};
const searchCoreReady=()=>data.criteria.state!=='loading'&&(!data.criteria.partial||data.criteria.restFailed)&&(!coveragePin||['ready','failed'].includes(data.coverage.state));
function searchLanes(current){
  const parsed=current.queryShapeCache??=SearchCore.parseQuery(current.query);
  const oncology=Boolean(activeFilters.cancer||activeFilters.line||parsed.filters.cancer);
  const procedure=/^[가-힣]\d{1,4}(?:[가-힣0-9-]|\([가-힣0-9]+\))*$/.test(parsed.literal);
  return {oncology,products:!oncology&&!procedure&&matchesFilters(productFacets),
    documents:!oncology&&matchesFilters(documentFacets)&&needsDocuments(current)&&!documentsDeferred(current),stage:!oncology};
}
function scheduleSearchSources(current){
  if(!phasedSearch||current!==view)return;
  const lanes=searchLanes(current);
  if(!lanes.stage||current.supporting||current.queryShapeCache.codes.length)showStage4b(current);
  if(productQuery(current.query)[1]&&!lanes.oncology&&!hiraProductsSettled()){
    loadHiraProducts();
    return;
  }
  if(current.supportingScheduled||!searchCoreReady())return;
  current.supportingScheduled=true;
  setTimeout(()=>{
    if(current!==view)return;
    current.supporting=true;
    startSupportingSearch(current);
    // Nothing may be left to load, and then nothing else would draw the finished counts.
    renderStatus();
  },0);
}
function startSupportingSearch(current){
  if(!phasedSearch||!current?.supporting||current!==view)return;
  const lanes=searchLanes(current);
  const direct=current.criteria.some(group=>group.tier!=='semantic');
  showStage4b(current);
  if(!lanes.oncology){
    showTargets(current);
    loadHiraProducts();
  }else if(!direct&&data.hiraProducts.state==='idle')loadHiraProducts();
  ensureDocuments();
  loadLookup();
  startPermitSearch(current,lanes);
}
function startPermitSearch(current,lanes){
  if(!lanes.products||current.products.state!=='deferred'||
     (!hiraProductsSettled()&&!/^[a-z0-9]+$/i.test(current.query)))return;
  const terms=mfdsSearchTerms([current.query]);
  if(terms.length)showProducts(current,terms);
  else{
    current.products={state:current.query.length<2?'short':'none'};
    renderStatus();
  }
}
function render(){
  const terms=queryTerms();
  if(view&&view.query===terms.join(' ')){
    if(view.products.state==='failed')showProducts(view,mfdsSearchTerms(terms));
    return;
  }
  root.replaceChildren();intro.hidden=terms.length>0;view=null;
  if(terms.length)loadCardLinks();
  dropSlices();
  data.hiraProducts={state:'idle',value:null};
  const layout=terms.length?'has-results':'';
  if(document.body.className!==layout)document.body.className=layout;
  document.title=terms.length?`${committedQuery.trim()} - ${pageTitle}`:pageTitle;
  if(!terms.length){
    updateFilters?.();
    setStatus();
    return;
  }
  const products=phasedSearch?[]:mfdsSearchTerms(terms);
  const productState=phasedSearch?'deferred':products.length?'loading':terms.some(term=>Array.from(term).length<2)?'short':'none';
  const effective=effectiveSearchTerms(terms);
  view={query:terms.join(' '),criteria:filteredCriteria(terms),
        products:{state:productState},stage4bState:stage4bSite&&CoverageDate.valid(coverageDates?.current())?'pending':'idle',documentTerms:effective.join(' '),documents:matching(data.documents.rows,documentWords(terms))};
  if(view.criteria.length||matchedProcedure())root.append(criteriaNode(view.criteria));
  view.documentsSection=documentsNode(view.documents,documentWords(terms));
  if(view.documentsSection)root.append(view.documentsSection);
  startCore(view);
  if(phasedSearch){
    renderStatus();
    scheduleSearchSources(view);
    return;
  }
  if(products.length)showProducts(view,products);
  else renderStatus();
  showTargets(view);
  showStage4b(view);
  ensureDocuments();
  if(data.lookup.state==='idle')loadLookup();
  if(data.hiraProducts.state==='idle')loadHiraProducts();
}
function renderStatus(){
  coverageDates?.refreshCurrentLead?.();
  updateFilters?.();
  placeHiraProducts();
  const showProductsSection=matchesFilters(productFacets);
  const showDocumentsSection=matchesFilters(documentFacets);
  const productsSection=document.getElementById('sec-mfds');
  if(productsSection)productsSection.hidden=!showProductsSection;
  if(view.documentsSection)view.documentsSection.hidden=!showDocumentsSection;
  const productCount=showProductsSection&&view.products.state==='ready'?view.products.matches.length:0;
  const complete=phasedSearch?countsComplete():
    data.criteria.state==='ready'&&data.documents.state==='ready'&&lookupSettled()&&hiraProductsSettled()&&['ready','short','none'].includes(view.products.state);
  const hiraCount=matchesFilters(hiraFacets)?view.hiraRows?.length||0:0;
  const documentCount=showDocumentsSection?view.documents.length:0;
  const coveragePending=coveragePin&&['idle','loading'].includes(data.coverage.state);
  const provisional=coveragePin&&data.coverage.state!=='ready';
  const hasCounts=!filterHost||countsComplete();
  if(filterHost&&view.criteriaList&&!view.criteriaList.more.hidden){
    const left=view.criteria.length-view.criteriaList.visible;
    view.criteriaList.more.textContent=hasCounts?`남은 급여기준 ${left.toLocaleString()}개 더 보기`:'급여기준 더 보기';
  }
  const title=view.documentsSection?.firstElementChild?.firstElementChild?.firstElementChild;
  if(filterHost&&title)title.textContent=hasCounts&&!view.documentsPending
    ?`${documentsLabel} ${documentCount.toLocaleString()}건`:documentsLabel;
  const heading=document.getElementById('sec-criteria')?.firstElementChild;
  if(heading?.tagName==='H2'){
    const label=criteriaCount(view.criteria);
    if(heading.textContent!==label)heading.textContent=label;
  }
  const {count:direct,similar}=criterionTotals(view.criteria);
  const stageMatches=view.stage4bCounts||[];
  const stageSettled=!view.stage4bState||['idle','ready'].includes(view.stage4bState);
  const documentsOnly=stageSettled&&!stageMatches.length&&!provisional&&documentCount&&!view.criteria.length&&
    !productCount&&!hiraCount&&(complete||phasedSearch&&lookupSettled());
  const count=(n,label,unit,id,destinationLabel)=>{
    if(!n)return null;
    const shortcut=documentsOnly&&id==='sec-docs';
    const text=!hasCounts?label:destinationLabel||(shortcut?'고시 목록으로 이동':`${label} ${n.toLocaleString()}${unit}`);
    const link=countRows.get(id)||jump(text,id);
    if(link.textContent!==text)link.textContent=text;
    link.className=shortcut?'jump-link documents-shortcut':'jump-link';
    return [id,()=>link];
  };
  const {productName,productSummaryCount}=view.products;
  const productLabel=productName&&productSummaryCount===1?'허가 정보':null;
  const hiraLink=count(hiraCount,'약가','개','sec-hira-products',view.hiraShown?`약가 ${view.hiraShown.toLocaleString()}개`:'약가');
  const links=[
    direct?count(direct,'급여기준','개','sec-criteria',provisional?criteriaCount(view.criteria.filter(items=>items.tier!=='semantic')):null):null,
    count(similar,direct?'유사 기준':`${nearWord(view.criteria)}급여기준`,'개',direct&&view.criteriaList?.note?.parentElement?'similar-criteria':'sec-criteria'),
    ...stageMatches.map(([id,title,n])=>count(n,title,'건',id)),
    showDrugTargets()&&document.getElementById('sec-targets')?count(1,'약제 정보','개','sec-targets','약제 정보'):null,
    hiraLink,
    !direct&&hiraCount&&document.getElementById('product-criterion')?count(1,'급여기준','개','product-criterion'):null,
    count(productCount,'허가','개',productName?'mfds-product':'sec-mfds',productLabel),
    data.criteria.state!=='failed'&&count(documentCount||Number(view.documentsPending&&matchesFilters(documentFacets)),'고시·첨부','건','sec-docs',view.documentsPending?'고시·첨부':null),
  ].filter(Boolean);
  if(links.length>1){
    const sections=[...root.children],positions=new Map();
    for(const [id] of links){
      let target=document.getElementById(id);
      while(target?.parentElement&&target.parentElement!==root)target=target.parentElement;
      const order=sections.indexOf(target);
      positions.set(id,order<0?sections.length:order);
    }
    links.sort(([a],[b])=>positions.get(a)-positions.get(b));
  }
  const empty=stageSettled&&complete&&!coveragePending&&!links.length&&!document.getElementById('sec-stage4b-scope');
  setStatus(links,empty);
  updateDocumentScope(documentsOnly&&!Object.keys(activeFilters).length,complete);
}
