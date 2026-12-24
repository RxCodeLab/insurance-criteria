function renderedHiraProductCode(text){
  return text?.match(/^보험코드 ([0-9]{9}|[A-Z][0-9]{8}|[0-9]{8}[A-Z])(?=\s|$)/i)?.[1]||null;
}

function renderedHiraCriterion(card){
  return card.querySelector('a[href^="criteria/"]');
}

async function capturePublicSearch(fixture){
  const plain=value=>value?.replace(/\s+/g,' ').trim()||'';
  const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const elapsed=()=>performance.now()-start;
  const base=new URL('.',location.href);
  const href=node=>{
    if(!node)return null;
    const url=new URL(node.href,base);
    return url.origin===base.origin&&url.pathname.startsWith(base.pathname)
      ?url.pathname.slice(base.pathname.length)+url.search+url.hash:url.href;
  };
  function expandPages(selector){
    for(let button=document.querySelector(selector);button&&!button.hidden;button=document.querySelector(selector))button.click();
  }
  function route(node){
    const link=node.querySelector('a[href]');
    return {namespace:node.dataset.namespace,state:node.dataset.state,item_id:node.dataset.targetId||null,
      member_id:node.dataset.member||null,assignment_key:JSON.parse(node.dataset.assignment||'null'),
      evidence:JSON.parse(node.dataset.proof||'null'),label:node.dataset.routeLabel||plain(link?.textContent||node.firstChild?.textContent),
      path:link?.getAttribute('href')||null};
  }
  function member(node){
    const link=node.querySelector('.revision-source > a'),state=node.querySelector('.coverage-state');
    const booklet=node.querySelector('.revision-source > a[href*="/ebooksc/"][href*="#page="]');
    const period=state?.dataset;
    return {id:node.dataset.memberId,target:node.dataset.targetId,state:period?.status||plain(state?.textContent)||'해당일 확인 불가',
      effective:node.dataset.effective,title:node.dataset.memberTitle,url:link?.href||null,notice:node.dataset.edition,
      link_only:node.dataset.linkOnly==='true',proof:JSON.parse(link?.dataset.proof||'[]'),
      booklet_url:booklet?.href||null,notice_period:node.dataset.targetId?.startsWith('hira_onc:')&&period?.kind?
        {kind:period.kind,valid_from:period.start,valid_to:period.end,earlier_unknown:period.earlierUnknown==='true',
          intervals:JSON.parse(period.intervals||'[]')}:null,
      claims:[...node.querySelectorAll('.reviewed-claims li[data-claim]')].map(item=>JSON.parse(item.dataset.claim))};
  }
  const before=new URL(location.href);
  for(const key of ['mode','area','type','line','cancer','in_force','qf'])before.searchParams.delete(key);
  if(fixture.material_mode!=='auto')before.searchParams.set('mode',fixture.material_mode);
  history.replaceState(null,'',before);
  coverageDates.select(fixture.care_date);
  manualFilters={...fixture.filters};ownedFilters={};ownedQuery='';
  activeFilters={...fixture.filters};
  q.value=fixture.query;
  const start=performance.now();
  commitInput();
  render();
  updateCriteria();
  let first=null;
  while(!countsComplete()||view?.stage4bState!=='ready'||typeof responsePin!=='undefined'&&responsePin&&datedStatus()==='loading'||
        targetPin&&!searchLanes(view).oncology&&view.targetState!=='ready'){
    if(first===null&&document.querySelector('#sec-stage4b-exact li,#sec-criteria article:not([data-tier=semantic])'))first=elapsed();
    if(elapsed()>15000)throw new Error('검색 완료 지연');
    await pause(12);
  }
  const settled=elapsed();
  if(first===null)first=settled;
  expandPages('#sec-criteria > button.more');
  if(view.documentsPending)document.querySelector('#sec-docs').firstElementChild.click();
  while(view.documentsPending||data.documents.state==='loading'){
    if(elapsed()>15000)throw new Error('관련 문서 읽기 지연');
    await pause(12);
  }
  if(searchLanes(view).documents&&data.documents.state==='failed')throw new Error('관련 문서 읽기 실패');
  const documentsNode=document.querySelector('#sec-docs:not([hidden])');
  if(documentsNode)revealDetails(documentsNode);
  const hiraNodes=[...document.querySelectorAll('#sec-hira-products:not([hidden]) details,#sec-hira-other:not([hidden]) details')];
  for(const fold of hiraNodes)revealDetails(fold);
  expandPages('#sec-mfds:not([hidden]) > button.more:not([hidden])');
  for(const group of document.querySelectorAll('#sec-mfds:not([hidden]) .ingredient-list details.product')){
    revealDetails(group);
    const members=group.querySelector('.group-members');
    if(members){
      revealDetails(members);
      for(const more=members.querySelector('button.more');more&&!more.hidden;)more.click();
    }
  }
  const groups=await Promise.all([...document.querySelectorAll('#sec-criteria > article.criterion')].map(async node=>{
    for(const older of node.querySelectorAll('details.older'))revealDetails(older);
    const evidence=[...node.querySelectorAll('.criterion-revision > details')]
      .filter(detail=>plain(detail.firstElementChild?.textContent)==='확인된 산정 근거');
    await Promise.all(evidence.map(revealDetails));
    if(evidence.some(detail=>detail.dataset.claimLoad==='failed'))throw new Error('산정 근거 읽기 실패');
    const members=[...node.querySelectorAll('.criterion-revision')].map(member);
    return {tier:node.dataset.tier,representative:members.find(item=>item.id===node.dataset.representative),
      matched:members.find(item=>item.id===node.dataset.matched),match:node.dataset.matchType||(node.dataset.tier==='semantic'?'유사 기준':''),
      members,heading_badge:Boolean(node.querySelector('h3 .match-tier')),summary:plain(node.querySelector('.evidence-summary')?.firstChild?.textContent),
      path:href(node.querySelector('h3 a'))};
  }));
  const routes=[...document.querySelectorAll('#results > section > ul.target-matches > li[data-namespace]')].map(route);
  const scopeNode=document.querySelector('#sec-stage4b-scope');
  const scope=scopeNode?{dependency:scopeNode.dataset.dependency,state:scopeNode.dataset.state,
    source_id:scopeNode.dataset.sourceId,url:scopeNode.querySelector('a')?.href}:null;
  const dose=productQuery(view.query)[1];
  const links=[...document.querySelectorAll('#results .target-matches a[href*="#revision-"]')].map(link=>link.href);
  return {build_id:data.coverage.build,date:coverageDates.current(),groups,routes,scope,scope_text:plain(scope?.source_id==='38049'?root.innerText:scopeNode?.innerText),links,first,settled,
    alternate_links:[...document.querySelectorAll('#sec-stage4b-alternates a[href]')].map(href),
    drug_target_actions:[...document.querySelectorAll('#sec-targets [data-drug-target]')].map(link=>[link.dataset.drugTarget,href(link)]),
    filters:{...activeFilters},complete:true,
    permits:[...document.querySelectorAll('#sec-mfds:not([hidden]) [data-listing-permit]')].map(link=>
      [link.dataset.listingPermit,link.dataset.listingDose,href(link)]).sort((a,b)=>a[0].localeCompare(b[0])),
    permit_strengths:[...document.querySelectorAll('#sec-mfds:not([hidden]) #mfds-product [data-permit-id]')].map(node=>
      [node.dataset.permitId,node.dataset.permitStrength,node.querySelector('[data-permit-official]')?.href||null,node.dataset.strengthMatch]),
    hira_products:[...document.querySelectorAll('#sec-hira-products:not([hidden]) .hira-product-row,#sec-hira-other:not([hidden]) .hira-product-row')].map(node=>{
      const code=renderedHiraProductCode(node.querySelector('.meta')?.textContent);
      const name=node.querySelector('h4')?.textContent||node.closest('article').querySelector('h3').textContent;
      return [code,Boolean(dose&&SearchCore.productDoseMatches(name,dose)),href(renderedHiraCriterion(node))];
    }),
    documents:[...document.querySelectorAll('#sec-docs:not([hidden]) [data-document-role]')].map(node=>
      [node.dataset.documentSequence,node.dataset.documentRole,Number(node.dataset.documentOrdinal),
       plain(node.querySelector('.document-filename')?.textContent),href(node.closest('.notice').querySelector('.revision-source a'))]),
    section_order:[...root.children].filter(node=>!node.hidden&&(node.id!=='sec-docs'||view.documents.length)).map(node=>node.id),
    jumps:[...counts.querySelectorAll('a[href]')].map(link=>link.getAttribute('href'))};
}
