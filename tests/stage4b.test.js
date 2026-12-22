const {test}=require('node:test');
const assert=require('node:assert/strict');
const {createHash,webcrypto}=require('node:crypto');
const Stage4b=require('../drug_criteria/site/assets/stage4b-core.js');
const {parseQuery}=require('../drug_criteria/site/assets/search-core.js');
const {valid}=require('../drug_criteria/site/assets/coverage-date.js');
const normalization=require('./stage4b_normalization.json');

globalThis.crypto??=webcrypto;
const hash=value=>createHash('sha256').update(value).digest('hex');
const bucket=value=>hash(value).slice(0,2);
const exactBucket=value=>bucket(value)+Math.floor(parseInt(hash(value)[2],16)/8);
const browseBucket=value=>(parseInt(bucket(value),16)%64).toString(16).padStart(2,'0');

test('Python and browser read the same exact-key and inline date fixtures',()=>{
  for(const [raw,normalized,inline] of normalization){
    assert.equal(Stage4b.key(raw),normalized);
    const parsed=Stage4b.input(raw,'20261211');
    assert.deepEqual([parsed.query,parsed.day],inline||[raw.trim(),'20261211']);
  }
});

test('exact shards preserve terminal and deeper keys',async()=>{
  const entries={abc:['short'],abcd:['long'],tbq01090:['material']};
  const data={};
  for(const [key,value] of Object.entries(entries))
    (data[exactBucket(key)]??={})[key]=value;
  const site={read:async ([key])=>data[key]};
  const manifest={exact:Object.fromEntries(Object.keys(data).map(key=>[key,[key]]))};
  assert.deepEqual(await Stage4b.exactRows(site,manifest,'abc'),['short']);
  assert.deepEqual(await Stage4b.exactRows(site,manifest,'abcd'),['long']);
  assert.deepEqual(await Stage4b.exactRows(site,manifest,'TBQ01090'),['material']);
});

test('proof expires independently of the selected care date',()=>{
  assert.deepEqual(Stage4b.proof([['20210101','20210201','suspended','notice']],'20261211'),
    {state:'해당일 확인 불가',last:['20210131','급여중지','notice']});
  const states=Stage4b.resolveRows([
    {namespace:'3074384',state:'품명 관측',path:'targets/material.html?code=B0059403'},
    {namespace:'28658',spans:[],events:[['20270601',null,'suspension','notice']]}
  ],'20270601');
  assert.equal(states[0].path,'targets/material.html?code=B0059403&date=20270601');
  assert.equal(states[1].state,Stage4b.unknown);
  assert.equal(states[1].announcements[0][0],'20270601');
});

function catalogue(second,slots=[0,1],pages=[hash('a'),hash('b')]){
  const assets={
    directory:{cat:slots},
    pages,
    ['targets/browse-rows/'+hash('a')+'.json']:[['J4068000','SHOCKWAVE IVL CATHETER',[['20261201','20261208','fields']]]],
    ['targets/browse-rows/'+hash('b')+'.json']:[['C5031011','CATHETER B',[]]]
  };
  return {manifest:{windows:[['20261201','20261208']],browse:{
    all:{grams:{[browseBucket('cat')]:['directory']},pages:['pages']},dated:{}
  }},site:{read:async ([key])=>key.includes(hash('b'))&&second?second(assets[key]):assets[key]}};
}

test('December 11 runs all-name by default and distinguishes unknown from zero hits',async()=>{
  const {site,manifest}=catalogue();
  const day='20261211';
  const mode=Stage4b.mode(manifest.windows,day);
  assert.equal(mode,'all');
  assert.equal(Stage4b.mode(manifest.windows,day,'dated'),'dated');
  assert.equal(Stage4b.mode(manifest.windows,'20261207'),'dated');
  const context={query:'catheter',day,mode,filter:'',build:'current'};
  const counts=[];
  const result=await Stage4b.browse(site,manifest,context,()=>context,found=>counts.push(found.size));
  assert.deepEqual(counts,[1,2]);
  assert.equal(result.complete,true);
  assert.equal(result.rows[0].code,'J4068000');
  assert.ok(result.rows.every(row=>row.state===Stage4b.unknown));
  const dated={...context,mode:'dated'};
  assert.deepEqual(await Stage4b.browse(site,manifest,dated,()=>dated,()=>{}),{rows:[],gap:true,complete:true});
});

test('pending browse responses respect query, date, mode, filter and build changes',async()=>{
  for(const [field,value] of Object.entries({query:'cat',day:'20261207',mode:'dated',filter:'급여중지',build:'new'})){
    const original={query:'catheter',day:'20261211',mode:'all',filter:'',build:'current'};
    let current=original;
    const {site,manifest}=catalogue(posting=>{current={...current,[field]:value};return posting});
    const updates=[];
    const result=await Stage4b.browse(site,manifest,original,()=>current,found=>updates.push(found.size));
    assert.deepEqual(updates,[1]);
    assert.equal(result.complete,false);
  }
});

test('invalid continuation is rejected',async()=>{
  const context={query:'catheter',day:'20261211',mode:'all'};
  for(const {site,manifest} of [
    catalogue(null,[1,0]),catalogue(null,[0,2]),catalogue(null,[0,0]),
    catalogue(null,[0,1],[hash('a'),hash('a')]),catalogue(()=>null)
  ])await assert.rejects(Stage4b.browse(site,manifest,context,()=>context,()=>{}));
});

test('first catalogue response uses three requests after the manifest',async()=>{
  const {site,manifest}=catalogue();
  const read=site.read;
  const requests=[];
  site.read=ref=>{requests.push(ref[0]);return read(ref)};
  const context={query:'catheter',day:'20261211',mode:'all'};
  await Stage4b.browse(site,manifest,context,()=>context,(_,count)=>{
    if(count===1)assert.deepEqual(requests,['directory','pages','targets/browse-rows/'+hash('a')+'.json']);
  });
});

test('packed material detail reconstructs notice cells and field labels',()=>{
  const sources=[['2026-240',6,'digest','별지','https://www.mohw.go.kr/']];
  const payload=Stage4b.materialHistory([
    [['20261201','20261208','fields',[[6,3090,0]],0]],
    [['20270601',null,[],[['suspension',0]]]],[[0,25,8]]
  ],sources);
  assert.deepEqual(payload.history[0][3],{amount:[3090,0]});
  assert.deepEqual(payload.events[0][3],[['suspension',0]]);
  assert.deepEqual(payload.locations,[['2026-240',6,'digest','별지',25,8,'https://www.mohw.go.kr/']]);
});


test('compound exact lookup starts with at most three shards after the manifest',async()=>{
  const terms=['10100','20200','30300','40400','50500','60600'];
  const query=terms.join(' ');
  const paths=Object.fromEntries([query,...terms].map(code=>[exactBucket(code),[code]]));
  let requests=0;
  const site={read:async ([code])=>{
    requests++;
    return code===query?{}:{[code]:[{namespace:'15021028',label:code}]};
  }};
  const first=[];
  const rows=await Stage4b.resolve(site,{exact:paths},query,'20261211',{partial:matches=>{
    if(!first.length)first.push(requests,matches.length);
  }});
  assert.deepEqual(first,[3,2]);
  assert.deepEqual(rows.map(row=>row.label),terms);
});


test('compound tokens preserve material namespace and independent selective proof',async()=>{
  const exact={
    d0001010:[{namespace:'28658',scope:'item',label:'D0001010',code:'D0001010'}],
    '10100':['diagnosis','korean_medicine'].map(operation=>({namespace:'15021028',operation,label:'10100'})),
    '자658주1':[],
    v193:[{namespace:'36368',label:'V193'}],
    '250650':[{namespace:'43592',label:'250650',detail:['scope'],spans:[['20261201','20261209','selective','proof']]}],
    '250651':[{namespace:'43592',label:'250651'}]
  };
  const table={};
  for(const [key,rows] of Object.entries(exact))(table[exactBucket(key)]??={})[key]=rows;
  const site={read:async ([ref])=>ref==='scope'?[['scope','20261201','20261209',{copay_rate:[80,'located']}]]:table[ref]};
  const manifest={exact:Object.fromEntries(Object.keys(table).map(key=>[key,[key]])),fee_lookup:'https://example.invalid',
    compound_references:[[['자658주1','v193'],['250650','250651']]]};
  const overlap=await Stage4b.resolve(site,manifest,'D0001010 10100','20261212');
  assert.ok(overlap.some(row=>row.namespace==='28658'&&row.code==='D0001010'));
  assert.ok(!overlap.some(row=>row.namespace==='fee_lookup'&&row.label==='D0001010'));
  assert.deepEqual(overlap.filter(row=>row.label==='10100').map(row=>row.operation),['diagnosis','korean_medicine']);
  for(const input of ['V193 자658주1 선별급여와 산정특례','V193 자658주1 본인부담 20261212']){
    const {query,codes,day}=parseQuery(input,'20261212',valid);
    assert.deepEqual(codes,['v193','자658주1']);
    const rows=await Stage4b.resolve(site,manifest,query,day,{codes});
    assert.deepEqual(rows.filter(row=>row.namespace==='36368').map(row=>row.label),['V193']);
    assert.deepEqual(rows.filter(row=>row.namespace==='43592').map(row=>row.label),['250650','250651']);
    assert.equal(rows.find(row=>row.label==='250650').assignment_key,undefined);
    assert.deepEqual(rows.find(row=>row.label==='250650').field_locators,['located']);
    assert.equal(rows.find(row=>row.label==='250650').fields,undefined);
  }
});

test('broad pinned browse yields the first page before continuing through ordered waves',async()=>{
  const pages=Array.from({length:13},(_,i)=>hash(String(i)));
  const calls=[];
  const site={read:async ([path])=>{
    calls.push(path);
    if(path==='directory')return {cat:pages.map((_,index)=>index)};
    if(path==='pages')return pages;
    const index=pages.indexOf(path.split('/').at(-1).slice(0,-5));
    return [[String(index),'Catheter '+index,[]]];
  }};
  const context={query:'catheter',day:'20261212',mode:'all',filter:''};
  const manifest={windows:[],browse:{all:{grams:{[browseBucket('cat')]:['directory']},pages:['pages']}}};
  const draws=[];
  const result=await Stage4b.browse(site,manifest,context,()=>context,found=>draws.push([calls.length,found.size]));
  assert.deepEqual(draws,[[3,1],[7,5],[11,9],[15,13]]);
  assert.equal(result.rows.length,13);
});

test('an exact code whose proof ended is marked for the exact section without an assignment',async()=>{
  const row={namespace:'36368',label:'V193',scope:'x',spans:[['20261201','20261209','special','proof']]};
  const site={read:async()=>({v193:[row]})};
  const manifest={exact:{[exactBucket('v193')]:['s']},fee_lookup:'https://example.invalid'};
  const at=async day=>(await Stage4b.resolve(site,manifest,'V193',day))[0];
  const ended=await at('20261212'),proven=await at('20261205');
  assert.equal(ended.exact_code,true);assert.equal(ended.assignment_key,undefined);assert.equal(ended.fields,undefined);
  assert.equal(proven.exact_code,undefined);assert.ok(proven.assignment_key);
});

test('an ended procedure row is exact by billing code in any word order, not by classification number',async()=>{
  const row={namespace:'36723',operation:'diagnosis',label:'마16가(2)',code:'KA162',path:'targets/procedure.html',
    spans:[['20260101','20261209','witness',null]]};
  const site={read:async()=>({'마16가(2)':[row],ka162:[row]})};
  const manifest={exact:{[exactBucket('마16가(2)')]:['s'],[exactBucket('ka162')]:['s']},fee_lookup:'https://example.invalid'};
  for(const [query,exact] of [['마16가(2)',undefined],['KA162 마16가(2)',true],['마16가(2) KA162',true]]){
    const rows=await Stage4b.resolve(site,manifest,query,'20261222');
    assert.equal(rows.find(item=>item.namespace==='36723').exact_code,exact,query);
  }
});
