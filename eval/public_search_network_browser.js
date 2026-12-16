function measurePublicSearch(fixture){
  const pause=duration=>new Promise(resolve=>setTimeout(resolve,duration));
  const witnesses=()=>Object.entries({
    criterion:'#sec-criteria article:not([data-tier=semantic])', exact:'#sec-stage4b-exact li',
    hira:'#sec-hira-products:not([hidden]) .hira-product-row', mfds:'#sec-mfds:not([hidden])',
    stage:'#sec-stage4b-procedure li,#sec-stage4b-material li', material:'#sec-stage4b-material li',
    alternate:'#sec-stage4b-alternates a[href*="targets/material.html"]', scope:'#sec-stage4b-scope', empty:'.empty',
    documents_only:'#sec-docs.documents-only:not([hidden])',
    requested_strength:'#mfds-product [data-strength-match="exact"]',
    all_material:'#sec-stage4b-alternates a[href*="targets/material.html"][href*="mode=all"]',
  }).filter(([,selector])=>document.querySelector(selector)).map(([name])=>name);
  const identities=()=>{
    const text=(selector,pattern)=>[...document.querySelectorAll(selector)].some(node=>pattern.test(node.textContent));
    const route=(selector,page,params)=>[...document.querySelectorAll(selector)].some(node=>{
      const url=new URL(node.href,location.href);
      return url.origin===location.origin&&url.pathname.endsWith('/'+page)&&
        Object.entries(params).every(([key,value])=>url.searchParams.get(key)===value);
    });
    const criteria='#sec-criteria article:not([data-tier=semantic]) h3';
    const stages='#sec-stage4b-exact a,#sec-stage4b-material a,#sec-stage4b-procedure a';
    const scope=document.querySelector('#sec-stage4b-scope');
    switch(fixture.id){
      case 'ingredient':
        return text(criteria,/edoxaban/i)&&text('#sec-mfds h3',/에독사반/) ? ['edoxaban'] : [];
      case 'strength':{
        const ids=[];
        if(text('#sec-hira-products .hira-product-row',/보험코드 680900190\b/))ids.push('680900190');
        const permit=document.querySelector('#mfds-product [data-permit-id="201506004"][data-permit-strength="mg:15"][data-strength-match="exact"] a[data-permit-official]');
        if(permit?.href==='https://nedrug.mfds.go.kr/pbp/CCBBB01/getItemDetail?itemSeq=201506004')ids.push('201506004:mg:15');
        return ids;
      }
      case 'exact':
        return text(criteria,/자658주1/)&&route(stages,'procedure.html',{code:'자658주1',date:fixture.day})?['자658주1']:[];
      case 'collision':{
        const ids=[];
        if(route(stages,'material-class.html',{code:'250140',date:fixture.day}))ids.push('28658:250140');
        if(route('#sec-stage4b-exact a','selective-material.html',{code:'250140',date:fixture.day}))ids.push('43592:250140');
        return ids;
      }
      case 'material_gap':{
        const selector='#sec-stage4b-alternates a[href]';
        const match={q:'catheter',date:fixture.day};
        if(route(selector,'material.html',{...match,mode:'all'}))return ['catheter','catheter:all'];
        return route(selector,'material.html',match)?['catheter']:[];
      }
      case 'oncology':
        return text(criteria,/carboplatin/i)&&activeFilters.cancer==='소세포폐암'&&activeFilters.line==='1차'?['carboplatin:소세포폐암:1차']:[];
      case 'uncovered':
        return scope?.dataset.sourceId==='38049'&&scope.dataset.state==='미수록'&&
          scope.querySelector('a')?.href==='https://www.law.go.kr/admRulInfoP.do?admRulSeq=2100000268180'?['38049:미수록:2100000268180']:[];
      case 'documents_only':{
        const documents=document.querySelector('#sec-docs.documents-only');
        if(documents&&typeof revealDetails==='function')revealDetails(documents);
        return text('#sec-docs .document-match',/torsades/i)?['torsades']:[];
      }
      case 'broad_mfds':
        return text('#sec-mfds .ingredient-list h4',/캡슐/)?['캡슐']:[];
      default:
        return [];
    }
  };
  const lanesReady=()=>{
    if(!view||['lookup','hiraProducts','documents','mfds'].some(key=>data[key]?.state==='failed'))return false;
    if(typeof phasedSearch!=='undefined'&&phasedSearch&&!searchLanes(view).oncology&&targetPin)
      return view.targetState==='ready';
    return true;
  };
  const terminal=()=>view&&data.criteria.state==='ready'&&data.coverage.state==='ready'&&countsComplete()&&
    view.stage4bState==='ready'&&lanesReady();
  const laneStates=()=>({criteria:data.criteria.state,coverage:data.coverage.state,lookup:data.lookup.state,
    documents:data.documents.state,hira:data.hiraProducts.state,mfds:view.products.state,stage:view.stage4bState,
    targets:view.targetState||'legacy'});
  const result=()=>view?.criteria.some(group=>group.tier!=='semantic')&&document.querySelector('#sec-criteria article.criterion')||
    document.querySelector('#sec-stage4b-exact li,#sec-stage4b-procedure li,#sec-stage4b-material li,#sec-stage4b-scope')||
    fixture.id==='strength'&&document.querySelector('#sec-hira-products:not([hidden]) .hira-product-row')||
    fixture.id==='broad_mfds'&&document.querySelector('#sec-mfds:not([hidden])')||
    fixture.id==='documents_only'&&document.querySelector('#sec-docs.documents-only:not([hidden])');
  const address=new URL(location.href);
  for(const key of ['mode','area','type','line','cancer','in_force','qf'])address.searchParams.delete(key);
  if(fixture.mode!=='auto')address.searchParams.set('mode',fixture.mode);
  history.replaceState(null,'',address);
  coverageDates.select(fixture.day);
  if(typeof manualFilters!=='undefined'){manualFilters={...fixture.filters};ownedFilters={};ownedQuery='';}
  activeFilters={...fixture.filters};
  q.value=fixture.query;
  const start=performance.now();
  let first=null;
  const capture=()=>{if(first===null&&result())first=performance.now()};
  const observer=new MutationObserver(capture);
  observer.observe(root,{subtree:true,childList:true});
  commitInput();
  render();
  updateCriteria();
  capture();
  return (async()=>{
    try{
      while(!terminal()){
        if(performance.now()-start>25000)throw new Error('검색 완료 지연');
        await pause(12);
      }
      const end=performance.now();
      return {start,first:first??end,end,origin:performance.timeOrigin,width:innerWidth,height:innerHeight,witnesses:witnesses(),identities:identities(),lanesReady:lanesReady(),lanes:laneStates()};
    }finally{
      observer.disconnect();
    }
  })();
}
