const test = require('node:test');
const assert = require('node:assert/strict');
const { page, settled, lookupFixture, criterion } = require('./search-ui-helpers.js');
const fixture = require('./fixtures/drug_target_lookup.json');

function targetFixture() {
  const shard = lookupFixture(fixture.shards['653']);
  const index = lookupFixture({...fixture.index, shards: {'653': shard.pin.dataset.sha256}});
  index.pin.content = 'targets/index.json';
  return {
    pin: index.pin,
    fetch: (url, options) => url.split('?')[0] === 'targets/codes/653.json' ? shard.fetch(url, options) : index.fetch(url, options),
  };
}

async function waitFor(run, condition) {
  for (let i = 0; i < 400; i++) {
    if (run(condition)) return;
    await settled();
  }
  throw Error(`not reached: ${condition}`);
}

const commit = (run, query) => run(`q.value=${JSON.stringify(query)};commitInput();render()`);

test('a product code query shows its drug target with the link to the target page', async () => {
  const { run, nodes, calls } = page('', url => url === 'search-index.json' ? [{...criterion, title: 'Pregabalin'}] : [], {},
                                     { targets: targetFixture() });
  await settled();
  assert.equal(calls.filter(call => call.url.startsWith('targets/')).length, 0);
  commit(run, '653004940');
  await waitFor(run, "Boolean(document.getElementById('sec-targets'))&&data.criteria.state==='ready'");
  await waitFor(run, "data.documents.state==='ready'");
  const section = nodes.get('#results').children.find(node => node.id === 'sec-targets');
  assert.ok(section, 'target section stays after later result passes');
  const item = section.children[1].children[0];
  assert.match(item.textContent, /Pregabalin.*성분 약가기준 보험코드 일치: 653004940/);
  const link = item.children.at(-1).children[0];
  assert.equal(link.textContent, 'Pregabalin 약제 정보 보기');
  assert.equal(link.href, 'targets/drug/pregabalin.html');
  assert.deepEqual(calls.filter(call => call.url.startsWith('targets/')).map(call => call.url.split('?')[0]),
                   ['targets/index.json', 'targets/codes/653.json']);
});

test('a name query uses the index alone and an unknown code shows no target section', async () => {
  const { run, nodes, calls } = page('', () => [], {}, { targets: targetFixture() });
  await settled();
  commit(run, '프레가발린');
  await waitFor(run, "Boolean(document.getElementById('sec-targets'))");
  assert.equal(calls.filter(call => call.url.startsWith('targets/codes/')).length, 0);
  commit(run, '999999999');
  for (let i = 0; i < 50; i++) await settled();
  assert.equal(nodes.get('#results').children.find(node => node.id === 'sec-targets'), undefined);
});

test('a brand query shows the target of its leading product card above the products', async () => {
  const products = lookupFixture({
    version: 1, aliases: {'리가린': 'pregabalin'}, names: {'리가린': ['653004940']},
    rows: [['653004940', '리가린캡슐75mg_(75mg/1캡슐)', '제조사', '222801ACH', '급여', '500', '20260101', '전문', '캡슐', 'pregabalin']],
    links: {}, criteria: {},
  });
  products.pin.content = 'search-products.json';
  const { run, nodes } = page('', () => [], {}, { targets: targetFixture(), products });
  await settled();
  commit(run, '리가린');
  await waitFor(run, "Boolean(document.getElementById('sec-targets'))&&Boolean(document.getElementById('sec-hira-products'))");
  for (let i = 0; i < 20; i++) await settled();
  const children = nodes.get('#results').children;
  const section = children.find(node => node.id === 'sec-targets');
  assert.match(section.children[1].children[0].textContent, /Pregabalin.*품목 일치: 리가린캡슐75mg/);
  assert.ok(children.indexOf(section) < children.findIndex(node => node.id === 'sec-hira-products'));
});

test('a procedure scope keeps the drug target out of results and keeps the empty message',async()=>{
  const payload=JSON.parse(JSON.stringify(require('./fixtures/drug_target_lookup.json').index));
  payload.names.edoxaban=['pregabalin'];
  const index=lookupFixture(payload);
  index.pin.content='targets/index.json';
  const {run,nodes,document}=page('?q=edoxaban&date=20261206&area=%ED%96%89%EC%9C%84',()=>[],{},
    {filters:true,targets:{pin:index.pin,fetch:index.fetch}});
  await waitFor(run,"Boolean(view)&&view.targetState==='ready'&&data.documents.state==='ready'");
  run("view.products={state:'ready',matches:[]};renderStatus()");
  assert.equal(document.getElementById('sec-targets'),null);
  assert.ok(nodes.get('#result-counts').children.every(node=>node.href!=='#sec-targets'));
  assert.match(nodes.get('#status').textContent,/행위에서 일치 결과 0건.*필터 해제/);
  commit(run,'pregabalin');
  await waitFor(run,"Boolean(view)&&view.query==='pregabalin'&&view.targetState==='ready'");
  run("view.products={state:'ready',matches:[]};renderStatus()");
  assert.equal(run('activeFilters.area'),'행위');
  assert.equal(document.getElementById('sec-targets'),null);
  assert.ok(nodes.get('#result-counts').children.every(node=>node.href!=='#sec-targets'));
  assert.match(nodes.get('#status').textContent,/행위에서 일치 결과 0건.*필터 해제/);
  const empty=nodes.get('#status').children.find(node=>node.className==='empty');
  empty.children.find(node=>node.textContent==='필터 해제').fire('click');
  assert.equal(run('location.searchParams.get("area")'),null);
  assert.equal(run('location.searchParams.get("date")'),'20261206');
  assert.equal(run('q.value'),'pregabalin');

});

test('the criteria-only type keeps the drug target and its jump',async()=>{
  const {run,nodes,document}=page('?q=pregabalin&date=20261206&type='+encodeURIComponent('급여기준 (전체)'),
    ()=>[],{},{filters:true,targets:targetFixture()});
  await waitFor(run,"view.targetState==='ready'&&Boolean(document.getElementById('sec-targets'))");
  assert.match(document.getElementById('sec-targets').textContent,/Pregabalin/);
  assert.ok(nodes.get('#result-counts').children.some(node=>node.href==='#sec-targets'));
});


test('Nexium injection keeps the drug target without claiming a tablet match',async()=>{
  const shard=lookupFixture({'650700070':[['약가기준 보험코드','넥시움정20밀리그람','esomeprazole']]});
  const servedIndex=lookupFixture({version:1,targets:{esomeprazole:['targets/drug/esomeprazole.html','Esomeprazole','성분']},
    names:{},shards:{650:shard.pin.dataset.sha256}});
  servedIndex.pin.content='targets/index.json';
  const serve=servedIndex.fetch;
  servedIndex.fetch=(url,options)=>url.startsWith('targets/codes/650.json')?shard.fetch(url,options):serve(url,options);
  const products=lookupFixture({version:1,aliases:{'넥시움주':'esomeprazole'},names:{'넥시움주':['650700070']},
    rows:[['650700070','넥시움정20밀리그람','','111501ATB','급여','717','20261101','전문','정','esomeprazole']],
    links:{},criteria:{}});
  products.pin.content='search-products.json';
  const {run,nodes}=page('?q='+encodeURIComponent('넥시움주 20mg')+'&date=20261206',()=>[],{},
    {products,targets:servedIndex});
  await waitFor(run,"Boolean(document.getElementById('sec-targets'))");
  const item=nodes.get('#results').children.find(node=>node.id==='sec-targets');
  assert.match(item.textContent,/Esomeprazole/);
  assert.doesNotMatch(item.textContent,/품목 일치|넥시움정20/);
});


test('650000180 puts the criterion jump inside the price section order',async()=>{
  const code='650000180';
  const shard=lookupFixture({[code]:[['약가기준 보험코드','품목','drug']]});
  const targets=lookupFixture({version:1,targets:{drug:['targets/drug/drug.html','성분','성분']},
    names:{},shards:{650:shard.pin.dataset.sha256}});
  targets.pin.content='targets/index.json';
  const serve=targets.fetch;
  targets.fetch=(url,options)=>url.startsWith('targets/codes/650.json')?shard.fetch(url,options):serve(url,options);
  const products=lookupFixture({version:1,aliases:{},names:{},
    rows:[[code,'품목정','','111501ATB','급여','717','20261101','전문','정','성분']],
    links:{[code]:['criterion','ingredient_title_or_alias']},criteria:{criterion:['급여기준','criteria/a.html']}});
  products.pin.content='search-products.json';
  const {run,nodes}=page('?q='+code+'&date=20261206',()=>[],{},{targets,products});
  await waitFor(run,"Boolean(document.getElementById('product-criterion'))&&Boolean(document.getElementById('sec-targets'))");
  assert.deepEqual(nodes.get('#result-counts').children.map(link=>link.href),
    ['#sec-targets','#sec-hira-products','#product-criterion']);
});

test('two price groups share one criterion jump, which leaves when a filter hides them',async()=>{
  const row=(code,name,group)=>[code,name,'',group,'급여','717','20261101','전문','정',group];
  const products=lookupFixture({version:1,aliases:{'검증품목':'x'},names:{'검증품목':['650000180','650000181','650000182'],'지난품목':['650000183']},
    rows:[row('650000180','검증품목정1','G1'),row('650000181','검증품목정2','G1'),row('650000182','검증품목캡슐','G2'),
      ...['650000183','650000184'].map(code=>[code,'지난품목정'+code,'','G3','삭제','717','20261101','전문','정','G3'])],
    links:{'650000180':['a','x'],'650000181':['a','x'],'650000182':['b','x'],'650000183':['b','x'],'650000184':['b','x']},
    criteria:{a:['가','criteria/a.html'],b:['나','criteria/b.html']}});
  products.pin.content='search-products.json';
  const {run,nodes}=page('?q='+encodeURIComponent('검증품목')+'&date=20261206',()=>[],{},{products});
  await waitFor(run,"Boolean(document.getElementById('product-criterion'))");
  const marked=node=>(node.id==='product-criterion')+[...(node.children||[])].reduce((sum,child)=>sum+marked(child),0);
  const jumps=()=>nodes.get('#result-counts').children.map(link=>link.href);
  assert.equal(marked(nodes.get('#results')),1);
  assert.ok(jumps().includes('#product-criterion'));
  run("activeFilters.type='급여기준';placeHiraProducts();renderStatus()");
  assert.equal(run('matchesFilters(hiraFacets)'),false);
  assert.ok(!jumps().includes('#product-criterion'));
  run("delete activeFilters.type;placeHiraProducts();renderStatus()");
  assert.ok(jumps().includes('#product-criterion'));
  assert.equal(marked(run("hiraIngredientCard(['G3',data.hiraProducts.value.rows.filter(row=>row[3]==='G3')],data.hiraProducts.value,Infinity)")),0);
});

test('a criterion listed after the code rows arrived leaves them and the other rows stay untouched', async () => {
  const rows = [['criterion', 'r1'], ['3074384', '']].map(([namespace, member_id], i) =>
    ({namespace, area: '치료재료', state: '시행 중', label: 'Alpha ' + i, member_id, item_id: 'i' + i}));
  const {run, nodes, document} = page('?q=alpha', () => [], {controller: {
    current: () => '20261223', inForceOnly: () => false, paintState() {}, refreshLinks() {}}}, {stage4b: {}});
  const results = nodes.get('#results'), find = document.getElementById;
  document.getElementById = id => results.children.find(node => node.id === id) || find(id);
  await settled();
  const list = () => results.children.find(node => node.id === 'sec-stage4b-material')?.children[1].children || [];
  run(`searchLanes=()=>({stage:true});stage4bSite.manifest=async()=>({});var ranked=[];
    filteredCriteria=()=>ranked;criteriaNode=()=>el('section');
    Stage4b.resolve=async(...[,,,,{partial}])=>{const rows=${JSON.stringify(rows)};partial(rows);throw new Error('second part')};
    placeRows=()=>{view.stage4b=null;return showStage4b(view)}`);
  await run('placeRows')();
  const [criterionRow, product] = list();
  assert.equal(run('view.stage4bState'), 'failed');
  run("ranked=[[{sequence:'mohw:r1'}]];updateCriteria()");
  assert.equal(list().length, 1);
  assert.equal(list()[0], product);
  assert.equal(run('view.stage4bState'), 'failed');
  assert.equal(run("view.stage4bCounts.map(entry=>entry[2]).join()"), '1');
  run('ranked=[];updateCriteria()');
  assert.deepEqual([...list()], [criterionRow, product]);
});
