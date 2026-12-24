const assert=require('node:assert/strict');
const {test}=require('node:test');
const {EventEmitter}=require('node:events');
const {mkdir,mkdtemp,writeFile,rm}=require('node:fs/promises');
const {join}=require('node:path');
const {tmpdir}=require('node:os');
const {gzipSync}=require('node:zlib');
const {category,checkNetwork,legacySearchReference,navigationTimes,networkWindows,requestLedger,responseWire,validateTrials,verifyWires}=require('../.github/scripts/public-search-timing.cjs');

function receipt(arm='candidate'){
  const row={arm,profile:'desktop',fixture:'exact',cache:'cold',round:0,first:30,settled:50,observation_ms:150,
    marks:{start:20,first:30,end:50,origin:1000,witnesses:['criterion','stage'],identities:['자658주1'],lanesReady:true,lanes:{criteria:'ready',coverage:'ready',stage:'ready'}},
    requests:['index.html','search-index.json','coverage/phase1.json'].map((path,index)=>({
      path,url:`http://localhost/${path}`,complete:true,failed:false,status:200,wire:100,start:1000+index,end:1020+index,cached:false,
      type:index===0?'Document':'Fetch',samples:[[1003+index,50]],
    }))};
  row.windows=networkWindows(row);
  return row;
}

test('timings count from navigation start, so a late driver start mark does not change them',()=>{
  const early=receipt(),late=receipt();
  late.marks={...late.marks,start:28};
  assert.deepEqual(navigationTimes(late.marks),navigationTimes(early.marks));
  assert.deepEqual(navigationTimes(late.marks),{first:30,settled:50});
  assert.deepEqual(networkWindows(late),networkWindows(early));
  assert.throws(()=>networkWindows({...late,first:late.marks.first-late.marks.start,settled:late.marks.end-late.marks.start}));
});

test('each default-search asset and optional request belongs to its own category',()=>{
  assert.equal(category('targets/names/97.json'),'drug-targets');
  assert.equal(category('targets/exact/abc.json'),'stage4b');
  assert.equal(category('mfds/labels/cards.json'),'drug-targets');
  assert.equal(category('mfds/labels/index.json'),'prohibited');
  assert.equal(category('coverage/phase1.json'),'core');
  assert.equal(category('search-slices/pairs/7.json'),'core');
  assert.equal(category('search-slices/other.json'),'prohibited');
  assert.equal(category('coverage/stage5-sources.json'),'prohibited');
  assert.equal(category('coverage/source-editions.json'),'prohibited');
  assert.equal(category('coverage/release-receipt.json'),'prohibited');
  assert.equal(category('mfds/blocks/0.json'),'mfds');
  assert.equal(category('semantic/model.onnx'),'prohibited');
});

test('compact and old source manifests identify publication references',async()=>{
  const root=await mkdtemp(join(tmpdir(),'public-search-reference-marker-'));
  try{
    const coverage=join(root,'coverage');
    assert.equal(await legacySearchReference(root),true);
    await mkdir(coverage);
    for(const name of ['source-editions.json','stage5-sources.json']){
      const path=join(coverage,name);
      await writeFile(path,'{}');
      assert.equal(await legacySearchReference(root),false);
      await rm(path);
    }
    assert.equal(await legacySearchReference(root),true);
  }finally{
    await rm(root,{recursive:true,force:true});
  }
});

test('the same current resources can grow without consuming yesterday’s byte budget',()=>{
  const candidate=receipt(),reference=receipt('reference');
  for(const row of [candidate,reference]){
    for(const request of row.requests)request.wire*=4;
    row.requests.push({...row.requests[1],path:'mfds/blocks/350.json',url:'http://localhost/mfds/blocks/350.json'});
  }
  assert.deepEqual(checkNetwork([candidate,reference]),[]);
  reference.requests[1].url+='?v=123456789abc';
  candidate.requests[1].url+='?v=0123456789ab';
  assert.deepEqual(checkNetwork([candidate,reference]),[]);
  for(const length of [32,64]){
    candidate.requests[1].url=candidate.requests[1].url.replace(/v=.*/,`v=${'a'.repeat(length)}`);
    assert.deepEqual(checkNetwork([candidate,reference]),[]);
  }
  candidate.requests[1].wire+=28;
  assert.equal(checkNetwork([candidate,reference]).filter(x=>x.window==='observed'&&x.resource!=='total').length,1);
  const failure=checkNetwork([candidate,reference]).find(x=>x.window==='observed'&&x.resource!=='total');
  assert.deepEqual(failure.resource,['search-index.json','v=']);
  assert.deepEqual([failure.counts,failure.bound],[[1,1,428],[1,1,400]]);
});

test('a new asset, repeat request, or cache miss fails at the same data and viewport',()=>{
  const reference=receipt('reference'),candidate=receipt();
  candidate.requests[2]={...candidate.requests[2],path:'search-lookup.json',url:'http://localhost/search-lookup.json'};
  const [added]=checkNetwork([candidate,reference]).filter(row=>row.window==='observed');
  assert.deepEqual(added.resource,['search-lookup.json','']);
  assert.deepEqual(added.bound,[0,0,0]);
  candidate.requests[2]=structuredClone(reference.requests[2]);
  candidate.requests.push({...candidate.requests[1],cached:true});
  assert.equal(checkNetwork([candidate,reference]).filter(row=>row.window==='observed').length,2);
  candidate.requests.pop();
  reference.requests[1].cached=true;
  const cacheMiss=checkNetwork([candidate,reference]).find(x=>x.window==='observed'&&x.resource!=='total');
  assert.deepEqual([cacheMiss.counts,cacheMiss.bound],[[1,1,100],[1,0,0]]);
  assert.throws(()=>checkNetwork([candidate]));
});

test('reviewed growth covers the measured path, scope and total only once',()=>{
  const reference=receipt('reference'),candidate=receipt();
  const request=(path,wire)=>({...candidate.requests[1],path,url:'http://localhost/'+path,wire,
    start:1031,end:1049,samples:[]});
  const approved={
    'index.html':{requests:0,bytes:20},
    'targets/exact/':{requests:1,bytes:50},
    total:{requests:1,bytes:70},
  };
  reference.requests.push(request('targets/exact/before.json',100));
  candidate.requests[0].wire+=20;
  candidate.requests.push(request('targets/exact/after.json',100),request('targets/exact/other.json',50));
  assert.ok(checkNetwork([candidate,reference]).length);
  assert.deepEqual(checkNetwork([candidate,reference],approved),[]);
  candidate.requests.at(-1).wire++;
  assert.deepEqual(checkNetwork([candidate,reference],approved).map(failure=>failure.resource),
    [['targets/exact/',null],'total']);
  candidate.requests.at(-1).wire--;
  candidate.requests.at(-1).cached=true;
  candidate.requests.push({...request('targets/exact/extra.json',20),cached:true});
  assert.ok(checkNetwork([candidate,reference],approved).some(failure=>
    failure.resource[0]==='targets/exact/'&&failure.counts[0]>failure.bound[0]));
  candidate.requests.pop();
  candidate.requests.push(request('targets/routes/new.json',1));
  assert.ok(checkNetwork([candidate,reference],approved).some(failure=>
    failure.resource[0]==='targets/routes/new.json'));
});

test('moving the document download before the first result fails despite identical observed totals',()=>{
  const reference=receipt('reference'),candidate=receipt();
  const request={...reference.requests[1],path:'documents-index.json',
    url:'http://localhost/documents-index.json',wire:1200000,end:1049};
  reference.requests.push({...request,start:1031});
  candidate.requests.push({...request,start:1029});
  const failures=checkNetwork([candidate,reference]);
  assert.ok(failures.every(row=>row.window==='first'));
  assert.deepEqual(failures.map(row=>row.resource),['documents','total']);
  assert.deepEqual(failures[0].counts,[1,1,1200000]);
});

test('product manifest pin noise may grow 256 B before the first result, never a request',()=>{
  const product=(path,wire,start)=>({path,url:`http://localhost/${path}`,complete:true,failed:false,status:200,
    wire,start,end:start+5,cached:false,type:'Fetch',samples:[[start+2,wire]]});
  const reference=receipt('reference');
  reference.requests.push(product('search-products.json',54665,1010));
  const first=candidate=>checkNetwork([candidate,reference]).filter(row=>row.window==='first');
  for(const [growth,extra,failing] of [[200,false,[]],[300,false,['hira-products']],[0,true,['hira-products']]]){
    const candidate=receipt();
    candidate.requests.push(product('search-products.json',54665+growth,1010));
    if(extra)candidate.requests.push(product('search-products/names/1.json',1,1012));
    assert.deepEqual(first(candidate).map(row=>row.resource),failing,`growth ${growth}, extra request ${extra}`);
  }
});

test('verification binds the receipt transfer size to the compressed current file',async()=>{
  const root=await mkdtemp(join(tmpdir(),'public-search-wire-'));
  try{
    const path='search-index.json',bytes=Buffer.from(JSON.stringify(Array.from({length:90},(_,i)=>({id:i}))));
    const wire=responseWire(path,gzipSync(bytes,{level:9}).length);
    await writeFile(join(root,path),bytes);
    const rows=[{arm:'candidate',requests:[{path,wire,cached:false}]}];
    await verifyWires(rows,{candidate:root});
    rows[0].requests[0].wire--;
    await assert.rejects(()=>verifyWires(rows,{candidate:root}));
  }finally{
    await rm(root,{recursive:true});
  }
});

test('a longer shard encoding fails with unchanged data and unchanged requests',async()=>{
  const scratch=await mkdtemp(join(tmpdir(),'public-search-encoding-'));
  try{
    const candidate=receipt(),reference=receipt('reference');
    const roots={candidate:join(scratch,'candidate'),reference:join(scratch,'reference')};
    const path='search-products.json',rows=[candidate,reference];
    const entries=[['example',[1,2,3]]];
    for(const row of rows){
      const field=row.arm==='candidate'?'renamedProductNameLookupEntries':'queries';
      const body=Buffer.from(JSON.stringify({[field]:entries}));
      await mkdir(roots[row.arm]);
      await writeFile(join(roots[row.arm],path),body);
      row.requests=[{path,url:`http://localhost/${path}`,cached:false,
        wire:responseWire(path,gzipSync(body,{level:9}).length)}];
    }
    await verifyWires(rows,roots);
    const failure=checkNetwork(rows).find(x=>x.window==='observed'&&x.resource!=='total');
    assert.deepEqual(failure.resource,[path,'']);
    assert.deepEqual(failure.counts.slice(0,2),failure.bound.slice(0,2));
    assert.ok(failure.counts[2]>failure.bound[2]);
  }finally{
    await rm(scratch,{recursive:true});
  }
});

test('a zero, failed, incomplete or missing-result receipt cannot pass the network gate',()=>{
  const row=receipt();
  assert.doesNotThrow(()=>networkWindows(row));
  assert.throws(()=>networkWindows({...row,requests:[]}));
  assert.throws(()=>networkWindows({...row,requests:[{...row.requests[0],failed:true},...row.requests.slice(1)]}));
  assert.throws(()=>networkWindows({...row,marks:{...row.marks,witnesses:[]}}));
  assert.throws(()=>networkWindows({...row,marks:{...row.marks,lanesReady:false}}));
  assert.throws(()=>networkWindows({...row,requests:row.requests.slice(0,2)}));
  assert.throws(()=>validateTrials([], [{id:'exact'}],1,['candidate','reference']));
  assert.throws(()=>validateTrials([row,row],[{id:'exact'}],1,['candidate']));
  assert.throws(()=>validateTrials([{...row,windows:{first:{},settled:{}}}],[{id:'exact'}],1,['candidate']));
});

test('diagnostic byte windows charge full wire for in-flight requests',()=>{
  const row=receipt('frozen');
  row.requests.push({...row.requests[1],path:'documents-index.json',start:1028,end:1040,samples:[[1029,20],[1038,90]]});
  row.windows=networkWindows(row);
  assert.deepEqual(row.windows.first.documents,[1,100,0]);
  assert.deepEqual(row.windows.settled.documents,[1,100,0]);
});

test('headless Chromium can emit header-only byte samples after Document loadingFinished',async()=>{
  const cdp=new EventEmitter(),ledger=requestLedger(cdp);
  cdp.emit('Network.requestWillBeSent',{requestId:'document',request:{url:'http://localhost/'},wallTime:1.760244,
    timestamp:0.760244,type:'Document'});
  cdp.emit('Network.responseReceived',{requestId:'document',timestamp:0.769005,
    response:{status:200,encodedDataLength:169}});
  cdp.emit('Network.loadingFinished',{requestId:'document',timestamp:0.769775,encodedDataLength:251186});
  cdp.emit('Network.dataReceived',{requestId:'document',timestamp:0.773141,dataLength:125000,encodedDataLength:0});
  cdp.emit('Network.dataReceived',{requestId:'document',timestamp:0.779213,dataLength:126017,encodedDataLength:0});

  const [request]=await ledger.complete();
  const rounded=ms=>Math.round(ms*1000)/1000;
  assert.equal(rounded(request.start),1760.244);
  assert.equal(rounded(request.end),1769.775);
  assert.deepEqual(request.samples.map(([time,bytes])=>[rounded(time),bytes]),
    [[1769.005,169],[1773.141,169],[1779.213,169]]);
  assert.equal(request.bytes,251186);

  const row=receipt();
  row.requests[0]={...request,path:'index.html',wire:request.bytes};
  row.marks={...row.marks,start:760,first:772,end:783};
  Object.assign(row,{first:772,settled:783});
  assert.deepEqual(networkWindows(row).settled.shell,[1,251186,0]);
  row.marks.first=765;
  row.first=765;
  assert.deepEqual(networkWindows(row).first.shell,[1,251186,0]);
});


test('only intended lanes qualify and late optional traffic fails the gate',()=>{
  const row=receipt();
  const frozen={...row,arm:'frozen',fixture:'uncovered',marks:{...row.marks,witnesses:['empty']}};
  assert.doesNotThrow(()=>networkWindows(frozen));
  assert.throws(()=>networkWindows({...frozen,marks:{...frozen.marks,witnesses:['alternate']}}));
  const ingredient={...row,fixture:'ingredient',marks:{...row.marks,witnesses:['criterion'],lanes:{...row.marks.lanes,mfds:'ready'}}};
  assert.throws(()=>networkWindows(ingredient));
  row.requests.push({...row.requests[1],path:'coverage/graph/optional.json',start:1051,end:1060,samples:[[1052,25]]});
  assert.throws(()=>networkWindows(row));
  row.requests.at(-1).start=1025;
  assert.throws(()=>networkWindows(row));
  row.requests.at(-1).path='semantic/forbidden.js';
  assert.throws(()=>networkWindows(row));
  assert.throws(()=>networkWindows({...receipt(),observation_ms:149}));
  assert.throws(()=>networkWindows({...receipt(),marks:{...receipt().marks,identities:['자658-2']}}));
  const passive=receipt();
  passive.requests.push({...passive.requests[1],path:'favicon.ico',start:1051,end:1060,samples:[[1052,25]]});
  assert.doesNotThrow(()=>networkWindows(passive));
  passive.requests.at(-1).path='anything.js';
  assert.throws(()=>networkWindows(passive));
});


test('the ledger observes an actual post-terminal window after an already quiet page',async()=>{
  const cdp=new EventEmitter(),ledger=requestLedger(cdp);
  await new Promise(resolve=>setTimeout(resolve,155));
  const start=performance.now();
  const observed=ledger.complete();
  setTimeout(()=>{
    cdp.emit('Network.requestWillBeSent',{requestId:'late',request:{url:'http://localhost/anything.js'},
      wallTime:2,timestamp:1,type:'Script'});
    cdp.emit('Network.responseReceived',{requestId:'late',timestamp:1.01,response:{status:200,encodedDataLength:75}});
    cdp.emit('Network.loadingFinished',{requestId:'late',timestamp:1.02,encodedDataLength:100});
  },25);
  assert.deepEqual((await observed).map(row=>row.url),['http://localhost/anything.js']);
  assert.ok(performance.now()-start>=150);
});
