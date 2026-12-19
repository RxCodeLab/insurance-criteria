const test = require('node:test');
const assert = require('node:assert/strict');
const { page, settled, criterion, lookupFixture } = require('./search-ui-helpers.js');

test('a lazy annex link carries date and query before navigation', async () => {
  const record = {...criterion, role: 'annex', ordinal: 1, annex_path: 'criteria/annex-test.html#table'};
  const pin = {content: 'coverage/phase1.json', dataset: {}};
  const {document} = page('?q=Alpha&date=20260102', url =>
    url === 'documents-index.json' ? [record] : [], {
      pin, useDateController: true, fetch: () => new Promise(() => {}),
    });
  await settled();
  const section = document.getElementById('sec-docs');
  section.open = true;
  section.fire('toggle');
  const annex = section.children.find(child => child.className === 'notice').children[2];
  annex.open = true;
  annex.fire('toggle');
  const link = annex.children.at(-1);
  assert.equal(link.dataset.coverageLink, '');
  assert.equal(link.href, 'https://test.invalid/criteria/annex-test.html?date=20260102&q=Alpha#table');
});

test('completed document-only results open once per query and leave attachments closed', async () => {
  const record = { ...criterion, title: 'SGLT2 첨부', body: 'SGLT2 GLP1', role: 'annex', ordinal: 1 };
  let finishProducts;
  const products = new Promise(resolve => { finishProducts = resolve; });
  const { nodes, run, document } = page('?q=SGLT2', url => {
    if (url === 'documents-index.json') return [record];
    if (url.startsWith('mfds/grams/')) return products;
    return [];
  });
  const input = nodes.get('#q');
  input.focus();
  await settled();
  const section = document.getElementById('sec-docs');
  assert.ok(section && !section.open);
  assert.doesNotMatch(section.className, /documents-only/);
  finishProducts({ build: 'current', grams: {} });
  await settled();
  assert.equal(document.getElementById('sec-docs'), section);
  assert.equal(section.open, true);
  assert.equal(document.activeElement, input);
  assert.match(section.children[1].textContent, /급여기준·허가 품목은 없습니다/);
  assert.match(section.firstElementChild.textContent, /첨부자료 1건/);
  section.fire('toggle');
  const notice = section.children[2], attachment = notice.children[2];
  assert.equal(attachment.tagName, 'DETAILS');
  assert.ok(!attachment.open);
  assert.match(notice.children[1].firstElementChild.href, /admRulSeq=1$/);
  section.open = false;
  run('renderStatus(); render()');
  assert.equal(section.open, false);
  assert.equal(document.getElementById('sec-docs'), section);
  run("q.value='GLP1';q.fire('keydown',{key:'Enter'})");
  await settled();
  assert.equal(document.getElementById('sec-docs').open, true);
});

test('documents-only search requests permits while the document download runs', async () => {
  const {createHash}=require('node:crypto');
  const bytes=new TextEncoder().encode(JSON.stringify({schema_version:1,benefit_members:[],date_members:[]}));
  const coverage={
    pin:{content:'coverage/phase1.json',dataset:{sha256:createHash('sha256').update(bytes).digest('hex')}},
    fetch:async()=>({ok:true,arrayBuffer:async()=>bytes.buffer}),
    controller:{current:()=> '20261206',refreshLinks(){}},
  };
  const lookup=lookupFixture({...require('./fixtures/lookup_tiers.json').lookup,terms:{}});
  lookup.hold=true;
  let finishDocuments,finishPermits;
  const documentResponse=new Promise(resolve=>{finishDocuments=resolve;});
  const permit=new Promise(resolve=>{finishPermits=resolve;});
  const record={...criterion,title:'공식 문서',body:'SGLT2 관련 설명',role:'notice',ordinal:1};
  const {document,nodes,run}=page('',url=>{
    if(url==='documents-index.json')return documentResponse;
    return url.startsWith('mfds/grams/')?permit:[];
  },coverage,{filters:true,stage4b:{pinned:()=>({})},lookup});
  run("showStage4b=current=>{current.stage4bState='ready'}");
  await settled();
  const query=nodes.get('#q');
  query.value='SGLT2';
  query.fire('input');
  query.fire('keydown',{key:'Enter'});
  query.focus();
  const waitFor=async expression=>{
    const deadline=Date.now()+1000;
    while(!run(expression)&&Date.now()<deadline)await new Promise(resolve=>setTimeout(resolve,5));
    assert.ok(run(expression),expression);
  };
  await waitFor("data.documents.state==='loading'&&data.lookup.state==='loading'&&view.products.state==='loading'");
  finishDocuments([record]);
  await waitFor("data.documents.state==='ready'&&view.products.state==='loading'");
  let documents=document.getElementById('sec-docs');
  assert.ok(!documents.open);
  lookup.hold=false;
  lookup.release();
  await waitFor("data.lookup.state==='ready'");
  assert.equal(run("view.products.state"),'loading');
  assert.equal(run('countsComplete()'),false);
  assert.equal(documents.open,true);
  run('refreshDocuments()');
  documents=document.getElementById('sec-docs');
  assert.equal(documents.open,true);
  const notice=documents.children[1];
  assert.match(notice.children[1].firstElementChild.href,/admRulSeq=1$/);
  assert.match(notice.textContent,/SGLT2/);
  assert.ok(!notice.children[2].open);
  assert.doesNotMatch(documents.textContent,/허가 품목은 없습니다/);
  assert.equal(document.activeElement,query);
  documents.open=false;
  finishPermits({build:'current',grams:{}});
  await waitFor('countsComplete()');
  assert.equal(documents.open,false);
  assert.match(documents.children[1].textContent,/허가 품목은 없습니다/);
  assert.equal(documents.children[2],notice);
});

for(const outcome of ['stall','failure'])test(`permit search does not wait for documents that ${outcome==='stall'?'stall':'fail'}`,async()=>{
  const {createHash}=require('node:crypto');
  const bytes=new TextEncoder().encode(JSON.stringify({schema_version:1,benefit_members:[],date_members:[]}));
  const coverage={
    pin:{content:'coverage/phase1.json',dataset:{sha256:createHash('sha256').update(bytes).digest('hex')}},
    fetch:async()=>({ok:true,arrayBuffer:async()=>bytes.buffer}),
    controller:{current:()=> '20261206',refreshLinks(){}},
  };
  let rejectDocuments;
  const documents=new Promise((resolve,reject)=>{rejectDocuments=reject;});
  let permitStarted=0;
  const {nodes,run}=page('',url=>{
    if(url==='documents-index.json')return documents;
    if(url.startsWith('mfds/grams/')){
      permitStarted++;
      return {build:'current',grams:{}};
    }
    return [];
  },coverage,{filters:true,stage4b:{pinned:()=>({})}});
  run("showStage4b=current=>{current.stage4bState='ready'}");
  await settled();
  const query=nodes.get('#q');
  query.value='SGLT2';
  query.fire('input');
  query.fire('keydown',{key:'Enter'});
  const waitFor=async expression=>{
    const deadline=Date.now()+1000;
    while(!run(expression)&&Date.now()<deadline)await new Promise(resolve=>setTimeout(resolve,5));
    assert.ok(run(expression),expression);
  };
  await waitFor("data.documents.state==='loading'&&view.products.state==='ready'");
  assert.ok(permitStarted>0);
  const started=permitStarted;
  if(outcome==='failure')rejectDocuments(Error('fixture document failure'));
  await waitFor(outcome==='stall'?"data.documents.state==='loading'":"data.documents.state==='failed'");
  assert.equal(run("view.products.state"),'ready');
  assert.equal(permitStarted,started);
});

test('related documents stay closed when criteria results are present', async () => {
  const { document } = page('?q=20260101', url =>
    url === 'documents-index.json' || url === 'search-index.json' ? [criterion] : []);
  await settled();
  const docs = document.getElementById('sec-docs');
  assert.ok(docs);
  assert.ok(!docs.open);
  assert.doesNotMatch(docs.className, /documents-only/);
});

test('document headers identify duplicate files and show the matching text or metadata', () => {
  const { run } = page();
  const records = [
    { ...criterion, title: '일부개정고시.hwpx', body: '시작\n   Beta Gamma 끝', role: 'notice', ordinal: 1 },
    { ...criterion, title: '일부개정고시.hwpx', role: 'notice', ordinal: 2 },
    { ...criterion, title: '일부개정고시.hwpx', notice_number: '2026-2', sequence: '2', role: 'notice', ordinal: 1 },
    { ...criterion, title: '약제 고시 개정 주요내용.hwp', role: 'notice', ordinal: 3 },
  ];
  const container = run(`const container=el('div');
    appendDocuments(groupDocuments(${JSON.stringify(records)}),container,['beta gamma']);
    container`);
  const summaries = container.children.flatMap(notice => notice.children.slice(2).map(details => details.firstElementChild));
  const titles = summaries.map(summary => summary.firstElementChild.textContent);
  assert.equal(new Set(titles).size, 4);
  assert.equal(titles.filter(title => title.startsWith('일부개정고시')).length, 2);
  assert.equal(titles.filter(title => title.startsWith('개정 주요내용')).length, 1);
  assert.ok(summaries.every(summary => records.some(record => summary.children[1].textContent === record.title)));
  assert.ok(summaries.every(summary => summary.children[2].children.some(child => child.tagName === 'MARK'
    && child.textContent === 'Beta Gamma')));
  const indexed = JSON.stringify(records[0]);
  assert.match(run(`documentMatch(${indexed},['20260101']).textContent`), /시행일 2026-01-01 일치/);
  assert.match(run(`documentMatch(${indexed},['2026-1']).textContent`), /고시번호 제2026-1호 일치/);
  assert.match(run(`documentMatch(${indexed},['hwpx']).textContent`), /파일명 일치/);
});

test('supporting requests start when the core index bytes arrive, before the criteria are parsed',async()=>{
  const {createHash}=require('node:crypto');
  const bytes=new TextEncoder().encode(JSON.stringify({schema_version:1,benefit_members:[],date_members:[]}));
  const coverage={
    pin:{content:'coverage/phase1.json',dataset:{sha256:createHash('sha256').update(bytes).digest('hex')}},
    fetch:async()=>({ok:true,arrayBuffer:async()=>bytes.buffer}),
    controller:{current:()=> '20261206',refreshLinks(){}},
  };
  const {run}=page('?q=torsades',url=>url==='search-index.json'?new Promise(resolve=>setTimeout(()=>resolve([criterion]),5)):[],
    coverage,{filters:true,stage4b:{pinned:()=>({})}});
  run("var appliedWith=null;const applyFirst=applyCriteria;applyCriteria=()=>{appliedWith??=data.documents.state;applyFirst()}");
  run("showStage4b=current=>{current.stage4bState='ready'}");
  const deadline=Date.now()+1000;
  while(run("data.criteria.state")!=='ready'&&Date.now()<deadline)await new Promise(resolve=>setTimeout(resolve,2));
  assert.equal(run("data.criteria.state"),'ready');
  assert.equal(run("appliedWith"),'loading');
});

const phasedCoverage=()=>{
  const {createHash}=require('node:crypto');
  const bytes=new TextEncoder().encode(JSON.stringify({schema_version:1,benefit_members:[],date_members:[]}));
  return {pin:{content:'coverage/phase1.json',dataset:{sha256:createHash('sha256').update(bytes).digest('hex')}},
    fetch:async()=>({ok:true,arrayBuffer:async()=>bytes.buffer}),controller:{current:()=>'20261206',refreshLinks(){}}};
};
const mekcoolPermit={
  build:'current',item_seq:[199500497],item_name:['멕쿨주(메토클로프라미드염산염)'],content_group:[1],
  detail_version:['v1'],revision_count:[0],entp_name:[0],main_item_ingr:[0],main_item_ingr_eng:[0],
  permit_date:[0],withdrawn:[0],dicts:{entp_name:['제조사'],main_item_ingr:['메토클로프라미드염산염수화물'],
    main_item_ingr_eng:['Metoclopramide'],permit_date:['19950408'],withdrawn:['']},
};
const permutations=items=>items.length<2?[items]:items.flatMap((item,i)=>
  permutations([...items.slice(0,i),...items.slice(i+1)]).map(rest=>[item,...rest]));

test('whether documents open on their own does not depend on the order the sources arrive',async()=>{
  const outcomes=new Map();
  for(const order of permutations(['index','lookup','documents','permits'])){
    const lookup=lookupFixture({...require('./fixtures/lookup_tiers.json').lookup,terms:{}});
    lookup.hold=true;
    const gates={},held=name=>new Promise(resolve=>{gates[name]=resolve});
    const responses={index:held('index'),documents:held('documents'),permits:held('permits')};
    const record={...criterion,title:'공식 문서',body:'멕쿨 관련 설명',role:'notice',ordinal:1};
    const postings=Array.from({length:81},(_,i)=>i);
    const {run,document}=page(`?q=${encodeURIComponent('멕쿨')}`,url=>{
      if(url==='search-index.json')return responses.index;
      if(url==='documents-index.json')return responses.documents;
      if(url.startsWith('mfds/grams/'))return responses.permits;
      if(url.startsWith('mfds/search-index'))return mekcoolPermit;
      return [];
    },phasedCoverage(),{filters:true,stage4b:{pinned:()=>({})},lookup});
    run("showStage4b=current=>{current.stage4bState='ready'}");
    run('console').error=()=>{};
    const release={index:()=>gates.index([]),documents:()=>gates.documents([record]),
      permits:()=>gates.permits({build:'current',grams:{'멕쿨':postings}}),lookup:()=>{lookup.hold=false;lookup.release()}};
    for(const name of order){
      release[name]();
      for(let i=0;i<5;i++)await settled();
    }
    for(let i=0;i<400&&!run('countsComplete()');i++)await settled();
    assert.ok(run('countsComplete()'),order.join(','));
    assert.equal(run('view.products.state'),'ready',order.join(','));
    assert.ok(run('view.products.matches.length')>0,order.join(','));
    outcomes.set(order.join(','),document.getElementById('sec-docs')?.open);
  }
  assert.deepEqual([...new Set(outcomes.values())],[true],JSON.stringify([...outcomes]));
});

test('a permit term the query alone decides starts permits before HIRA products arrive, and others wait',async()=>{
  for(const [query,early] of [['캡슐',true],['타이레놀정',false]]){
    const products=lookupFixture({version:1,aliases:{},names:{},rows:[],links:{},criteria:{}});
    products.pin.content='search-products.json';
    products.hold=true;
    const {run,calls}=page(`?q=${encodeURIComponent(query)}`,url=>
      url==='search-index.json'?[]:url.startsWith('mfds/grams/')?{build:'current',grams:{}}:[],
      phasedCoverage(),{filters:true,stage4b:{pinned:()=>({})},products});
    run("showStage4b=current=>{current.stage4bState='ready'}");
    run('console').error=()=>{};
    for(let i=0;i<20;i++)await settled();
    assert.equal(run('data.hiraProducts.state'),'loading',query);
    const grams=()=>calls.filter(call=>call.url.startsWith('mfds/grams/')).length;
    assert.equal(grams()>0,early,query);
    const before=grams();
    products.hold=false;
    products.release();
    for(let i=0;i<400&&run("view.products.state")!=='ready';i++)await settled();
    assert.equal(run('view.products.state'),'ready',query);
    if(early)assert.equal(grams(),before,query);
    else assert.ok(grams()>0,query);
  }
});
