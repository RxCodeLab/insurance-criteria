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

for(const found of [true,false])test(`a search with a criterion downloads related documents only on request (${found?'found':'none found'})`,async()=>{
  const {createHash}=require('node:crypto');
  const bytes=new TextEncoder().encode(JSON.stringify({schema_version:1,sources:[],benefit_members:[]}));
  const coverage={pin:{content:'coverage/phase1.json',dataset:{sha256:createHash('sha256').update(bytes).digest('hex')}},
    fetch:async()=>({ok:true,arrayBuffer:async()=>bytes}),controller:{current:()=>'',refreshLinks(){}}};
  const criterion={key:'a',series:'mohw_drug',class_no:'142',title:'토르세미드 기준',body:'본문',action:'',sequence:'1:a',
    effective_date:'20260101',notice_number:'2026-1'};
  const article={key:'notice',role:'notice',title:'공식 문서',body:found?'토르세미드 설명':'다른 약 설명',sequence:'100',
    effective_date:'20260101',notice_number:'2026-1',ordinal:1};
  const {run,calls,document}=page('?q='+encodeURIComponent('토르세미드'),url=>url==='documents-index.json'?[article]:
    url==='search-index.json'?[criterion]:[],coverage,{filters:true,stage4b:{pinned:()=>({})}});
  run("showStage4b=current=>{current.stage4bState='ready'}");
  const settle=async check=>{for(let count=0;count<200&&!run(check);count++)await new Promise(resolve=>setTimeout(resolve,2));assert.ok(run(check),check)};
  const requested=()=>calls.filter(call=>call.url==='documents-index.json').length;
  await settle("Boolean(view.supporting&&view.documentsPending)");
  assert.equal(run('view.criteria.length'),1);
  assert.equal(requested(),0);
  assert.equal(run('searchLanes(view).documents'),false);
  let section=document.getElementById('sec-docs');
  assert.doesNotMatch(section.textContent,/\d건/);
  section.firstElementChild.focus();
  section.open=true;section.fire('toggle');
  await settle("data.documents.state==='ready'");
  section=document.getElementById('sec-docs');
  assert.equal(requested(),1);
  assert.equal(section.open,true);
  assert.equal(document.activeElement,section.firstElementChild);
  assert.match(section.textContent,found?/공식 문서/:/일치하는 문서가 없습니다/);
});

test('related documents can be chosen as a type before they are read, and a retry reads them again',async()=>{
  const {createHash}=require('node:crypto');
  const bytes=new TextEncoder().encode(JSON.stringify({schema_version:1,sources:[],benefit_members:[]}));
  const coverage={pin:{content:'coverage/phase1.json',dataset:{sha256:createHash('sha256').update(bytes).digest('hex')}},
    fetch:async()=>({ok:true,arrayBuffer:async()=>bytes}),controller:{current:()=>'',refreshLinks(){}}};
  const criterion={key:'a',series:'mohw_drug',class_no:'142',title:'토르세미드 기준',body:'본문',action:'',sequence:'1:a',
    effective_date:'20260101',notice_number:'2026-1'};
  let failing=true;
  const {run,calls,document}=page('?q='+encodeURIComponent('토르세미드'),url=>{
    if(url==='documents-index.json'&&failing)throw new Error('offline');
    return url==='search-index.json'?[criterion]:[];
  },coverage,{filters:true,stage4b:{pinned:()=>({})}});
  run("showStage4b=current=>{current.stage4bState='ready'}");
  const settle=async check=>{for(let count=0;count<200&&!run(check);count++)await new Promise(resolve=>setTimeout(resolve,2));assert.ok(run(check),check)};
  const requested=()=>calls.filter(call=>call.url==='documents-index.json').length;
  await settle("Boolean(view.supporting&&view.documentsPending)");
  run("activeFilters={type:criterionFacets(view.criteria[0][0]).type}");
  assert.equal(run('documentsUnread(view)'),true);
  run("activeFilters={}");
  const section=()=>document.getElementById('sec-docs');
  section().open=true;section().fire('toggle');
  await settle("data.documents.state==='failed'");
  assert.equal(section().open,true);
  assert.match(section().textContent,/불러오지 못했습니다/);
  assert.equal(run("sourceFailures().some(({id})=>id==='docs')"),true);
  run("activeFilters={type:criterionFacets(view.criteria[0][0]).type}");
  assert.equal(run("sourceFailures().some(({id})=>id==='docs')"),false);
  run("activeFilters={}");
  failing=false;
  run('retryDocuments()');
  assert.equal(document.activeElement,section().firstElementChild);
  await settle("data.documents.state==='ready'");
  assert.equal(section().open,true);
  assert.equal(document.activeElement,section().firstElementChild);
  assert.equal(requested(),2);
});

for(const mobile of [false,true])test('a filter list offers only what the other chosen filters leave on '+(mobile?'mobile':'desktop'),async()=>{
  const row=(key,extra)=>({key,class_no:'142',title:`토르세미드 ${key}`,body:'본문',action:'',sequence:`1:${key}`,
    effective_date:'20260101',notice_number:'2026-1',...extra});
  const rows=[row('drug',{series:'mohw_drug'}),row('guide',{series:'hira_guideline',class_header:'제9장 처치 및 수술료'})];
  const notice=row('notice',{role:'notice',ordinal:1});
  const {nodes}=page('?q='+encodeURIComponent('토르세미드'),url=>url==='search-index.json'?rows:url==='documents-index.json'?[notice]:[],{},{filters:true,mobile});
  await settled();
  const host=nodes.get('#search-filters');
  if(mobile)host.children[0].fire('click');
  const lists=()=>host.children[1].children[0].children.map(field=>field.children[1]);
  const offered=select=>[...select.children].map(option=>option.value).filter(Boolean);
  assert.ok(offered(lists()[1]).includes('관련 고시문 및 첨부자료'));
  assert.ok(offered(lists()[1]).includes('급여기준 · 심평원 심사지침'));
  lists()[0].value='약제';lists()[0].fire('change');
  assert.deepEqual(offered(lists()[1]).sort(),['급여기준 (전체)','급여기준 · 보건복지부 약제 고시']);
  assert.deepEqual(offered(lists()[0]).sort(),['약제','행위']);
});
