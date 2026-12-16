const assert=require('node:assert/strict');
const {test}=require('node:test');
const {EventEmitter}=require('node:events');
const {categories,category,checkNetwork,networkWindows,pairedBaseline,requestLedger,validateTrials}=require('../.github/scripts/public-search-timing.cjs');

function receipt(arm='candidate'){
  const row={arm,profile:'desktop',fixture:'exact',cache:'cold',round:0,first:10,settled:30,observation_ms:150,
    marks:{start:20,first:30,end:50,origin:1000,witnesses:['criterion','stage'],identities:['자658주1'],lanesReady:true,lanes:{criteria:'ready',coverage:'ready',stage:'ready'}},
    requests:['index.html','search-index.json','coverage/phase1.json'].map((path,index)=>({
      path,complete:true,failed:false,status:200,wire:100,start:1000+index,end:1020+index,cached:false,
      type:index===0?'Document':'Fetch',samples:[[1003+index,50]],
    }))};
  row.windows=networkWindows(row);
  return row;
}

function baseline(row){
  return {cases:{'desktop/exact/cold':structuredClone(row.windows)}};
}

test('each default-search asset and optional request belongs to its own category',()=>{
  assert.equal(category('targets/names/97.json'),'drug-targets');
  assert.equal(category('targets/exact/abc.json'),'stage4b');
  assert.equal(category('coverage/phase1.json'),'core');
  assert.equal(category('coverage/stage5-sources.json'),'prohibited');
  assert.equal(category('mfds/blocks/0.json'),'mfds');
  assert.equal(category('semantic/model.onnx'),'prohibited');
});

test('the gate rejects independent count, byte and aggregate overruns',()=>{
  const row=receipt(),limit=baseline(row);
  for(const path of ['documents-index.json','search-lookup.json','third.js']){
    row.requests.push({...row.requests[2],path,wire:100000});
  }
  row.windows=networkWindows(row);
  assert.deepEqual(checkNetwork([row],limit).filter(x=>x.window==='first').map(x=>x.category),
    ['shell','lookup','documents','total']);
});

test('a zero, failed, incomplete or missing-result receipt cannot pass the network gate',()=>{
  const row=receipt(),limit=baseline(row);
  assert.deepEqual(checkNetwork([row],limit),[]);
  const zero=Object.fromEntries(Object.keys(categories).map(name=>[name,[0,0,0]]));
  assert.throws(()=>checkNetwork([{...row,requests:[],windows:{first:zero,settled:zero}}],limit));
  assert.throws(()=>checkNetwork([{...row,requests:[{...row.requests[0],failed:true},...row.requests.slice(1)]}],limit));
  assert.throws(()=>checkNetwork([{...row,marks:{...row.marks,witnesses:[]}}],limit));
  assert.throws(()=>checkNetwork([{...row,marks:{...row.marks,lanesReady:false}}],limit));
  assert.throws(()=>checkNetwork([{...row,requests:row.requests.slice(0,2)}],limit));
  assert.throws(()=>checkNetwork([],limit));
  delete row.windows.settled.shell;
  assert.throws(()=>checkNetwork([row],limit));
  assert.throws(()=>validateTrials([row,row],[{id:'exact'}],1,['candidate']));
});

test('byte windows charge full wire size for in-flight requests and paired caps use frozen maxima',()=>{
  const row=receipt('frozen');
  row.requests.push({...row.requests[1],path:'documents-index.json',start:1028,end:1040,samples:[[1029,20],[1038,90]]});
  row.windows=networkWindows(row);
  assert.deepEqual(row.windows.first.documents,[1,100,0]);
  assert.deepEqual(row.windows.settled.documents,[1,100,0]);
  const subsequent=structuredClone(row);
  subsequent.windows.settled.documents=[2,75,0];
  assert.deepEqual(pairedBaseline([row,subsequent]).cases['desktop/exact/cold'].settled.documents,[2,100,0]);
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
  Object.assign(row,{first:12,settled:23});
  assert.deepEqual(networkWindows(row).settled.shell,[1,251186,0]);
  row.marks.first=765;
  row.first=5;
  assert.deepEqual(networkWindows(row).first.shell,[1,251186,0]);
});


test('only intended lanes qualify and late optional traffic fails the gate',()=>{
  const row=receipt(),limit=baseline(row);
  const frozen={...row,arm:'frozen',fixture:'uncovered',marks:{...row.marks,witnesses:['empty']}};
  assert.doesNotThrow(()=>networkWindows(frozen));
  assert.throws(()=>networkWindows({...frozen,marks:{...frozen.marks,witnesses:['alternate']}}));
  const ingredient={...row,fixture:'ingredient',marks:{...row.marks,witnesses:['criterion'],lanes:{...row.marks.lanes,mfds:'ready'}}};
  assert.throws(()=>networkWindows(ingredient));
  row.requests.push({...row.requests[1],path:'coverage/graph/optional.json',start:1051,end:1060,samples:[[1052,25]]});
  assert.throws(()=>checkNetwork([row],limit));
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
