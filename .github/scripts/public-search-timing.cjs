const {createHash}=require('node:crypto');
const {access,lstat,readFile,readdir,writeFile}=require('node:fs/promises');
const {createServer}=require('node:http');
const {resolve,relative,sep}=require('node:path');
const {parseArgs}=require('node:util');
const {promisify}=require('node:util');
const {gzip}=require('node:zlib');

const root=resolve(__dirname,'../..');
const tasksFile=resolve(root,'eval/public_search_network_tasks.json');
const driverFile=resolve(root,'eval/public_search_network_browser.js');
const baselineFile=resolve(root,'eval/public_search_network_baseline.json');
const zip=promisify(gzip);
const terminalObservationMs=150;
const passiveShell=new Set(['favicon.ico','favicon-32.png','apple-touch-icon.png']);
const pause=duration=>new Promise(done=>setTimeout(done,duration));
const hash=bytes=>createHash('sha256').update(bytes).digest('hex');
const frozenTree='b0d62717ba7eb1c1a529311c5f84a077c11c5e030fa221c3cf9b93d9d65211f8';
const timingBasis='navigation';
const navigationTimes=marks=>({first:marks.first,settled:marks.end});
const types={html:'text/html; charset=utf-8',json:'application/json',js:'text/javascript; charset=utf-8',
  css:'text/css; charset=utf-8',png:'image/png',ico:'image/x-icon',xml:'application/xml'};
const profiles=[
  {id:'desktop',width:1280,height:900,mobile:false,cpu:1,throughput:-1,latency:0},
  {id:'mobile',width:390,height:844,mobile:true,cpu:4,throughput:25e6/8,latency:40},
];
const categories=['shell','core','lookup','documents','drug-targets','hira-products','mfds','stage4b',
  'graph','prohibited','total'];
const siteLimit=700000000;
const lookupLimit=400000;

function responseHeaders(path,length){
  return {'Content-Type':types[path.split('.').at(-1)]||'application/octet-stream',
    'Content-Encoding':'gzip','Content-Length':length,'Cache-Control':'public, max-age=86400','Connection':'keep-alive'};
}

function responseWire(path,length){
  const fields=Object.entries(responseHeaders(path,length)).map(([key,value])=>`${key}: ${value}\r\n`).join('');
  return length+Buffer.byteLength(`HTTP/1.1 200 OK\r\n${fields}\r\n`);
}

function category(path){
  if(path==='index.html'||/\.(?:css|js|png|ico|woff2?)$/.test(path)&&!path.includes('/'))return 'shell';
  if(path==='search-index.json'||path==='coverage/phase1.json'||/^search-slices\/(?:scope|keys|(?:pairs|blocks)\/[0-9]+)\.json$/.test(path))return 'core';
  if(path==='search-lookup.json'||path.startsWith('search-lookup/'))return 'lookup';
  if(path==='documents-index.json')return 'documents';
  if(path==='targets/index.json'||path==='mfds/labels/cards.json'||/^targets\/(?:codes|names)\//.test(path))return 'drug-targets';
  if(path==='search-products.json'||path.startsWith('search-products/'))return 'hira-products';
  if(/^mfds\/(?:search-index\.json|grams\/|blocks\/)/.test(path))return 'mfds';
  if(/^targets\/(?:stage4b\.json|(?:exact|selective|browse-directory|browse-pages|browse-rows|class-members|material-history|procedure-statistics|routes)\/)/.test(path))return 'stage4b';
  if(path.startsWith('coverage/graph/'))return 'graph';
  return 'prohibited';
}

function assetPath(raw,origin,prefix){
  const address=new URL(raw);
  if(address.origin!==origin||!address.pathname.startsWith(prefix))return null;
  return decodeURIComponent(address.pathname.slice(prefix.length))||'index.html';
}

async function treeIdentity(directory){
  if(!(await lstat(directory)).isDirectory())throw Error('게시 디렉터리가 올바르지 않습니다.');
  const paths=[];
  async function walk(folder){
    for(const entry of await readdir(folder,{withFileTypes:true})){
      const path=resolve(folder,entry.name);
      if(entry.isDirectory())await walk(path);
      else if(entry.isFile())paths.push(relative(directory,path).split(sep).join('/'));
      else throw Error('게시 파일 목록에 허용되지 않은 경로가 있습니다.');
    }
  }
  await walk(directory);
  paths.sort((a,b)=>Buffer.compare(Buffer.from(a),Buffer.from(b)));
  const digest=createHash('sha256');
  let bytes=0;
  for(const path of paths){
    const raw=await readFile(resolve(directory,path));
    bytes+=raw.length;
    digest.update(`${hash(raw)}  ${path}\n`);
  }
  return {digest:digest.digest('hex'),bytes};
}

async function startServer(roots,{port=0,shaping=false,diagnostics=false}={}){
  const cached=new Map();
  const wire=new Map();
  const observed=[];
  let transferAvailable=0;
  function file(directory,path){
    const key=resolve(directory,path);
    if(!key.startsWith(directory+sep))throw Error('경로가 올바르지 않습니다.');
    if(!cached.has(key)){
      if(cached.size>=512)cached.delete(cached.keys().next().value);
      cached.set(key,readFile(key).then(raw=>zip(raw,{level:9})));
    }
    return cached.get(key);
  }
  const common=['index.html','search-index.json','coverage/phase1.json','documents-index.json',
    'search-lookup.json','search-products.json','targets/index.json','targets/stage4b.json'];
  await Promise.all(Object.values(roots).flatMap(directory=>common.map(path=>file(directory,path))));
  const server=createServer(async(req,res)=>{
    const address=new URL(req.url,'http://localhost');
    if(diagnostics&&address.pathname==='/__qa-traffic'){
      const prefix=address.searchParams.get('prefix');
      res.writeHead(200,{'Content-Type':'application/json','Cache-Control':'no-store'});
      res.end(JSON.stringify(observed.filter(entry=>prefix&&entry.path.startsWith(prefix))));
      return;
    }
    const [arm,trial,...parts]=decodeURIComponent(address.pathname).split('/').slice(1);
    const path=parts.join('/')||'index.html';
    if(!Object.hasOwn(roots,arm)||!trial){res.writeHead(404).end();return}
    const entry={path:address.pathname,start:Date.now(),complete:false,bytes:0,status:0};
    if(diagnostics)observed.push(entry);
    res.on('finish',()=>{entry.complete=true;entry.status=res.statusCode});
    res.on('close',()=>{if(!entry.complete)entry.status=-1});
    try{
      const data=await file(roots[arm],path);
      if(shaping&&trial.includes('-mobile-')){
        await pause(40);
        transferAvailable=Math.max(Date.now(),transferAvailable)+data.length/(25e6/8000);
        await pause(Math.max(0,transferAvailable-Date.now()));
      }
      if(res.destroyed)return;
      res.sendDate=false;
      res.writeHead(200,responseHeaders(path,data.length));
      const bytes=Buffer.byteLength(res._header)+data.length;
      entry.bytes=bytes;
      wire.set(address.pathname,bytes);
      res.end(data);
    }catch(error){
      if(!res.destroyed)res.writeHead(error.code==='ENOENT'?404:500).end();
    }
  });
  await new Promise((done,fail)=>{server.once('error',fail);server.listen(port,'127.0.0.1',done)});
  return {server,wire,url:`http://127.0.0.1:${server.address().port}`};
}

function requestLedger(cdp){
  const requests=new Map();
  const redirects=[];
  let changed=Date.now();
  cdp.on('Network.requestWillBeSent',event=>{
    if(event.redirectResponse){
      const previous=requests.get(event.requestId);
      redirects.push({...previous,complete:true,failed:true});
    }
    requests.set(event.requestId,{url:event.request.url,start:event.wallTime*1000,clock:event.timestamp,type:event.type,
      bytes:0,complete:false,cached:false,samples:[]});
    changed=Date.now();
  });
  const eventTime=(request,event)=>request.start+(event.timestamp-request.clock)*1000;
  cdp.on('Network.requestServedFromCache',event=>{
    const request=requests.get(event.requestId);
    if(request)request.cached=true;
  });
  cdp.on('Network.responseReceived',event=>{
    const request=requests.get(event.requestId);
    if(!request)return;
    request.cached||=Boolean(event.response.fromDiskCache);
    request.status=event.response.status;
    request.samples.push([eventTime(request,event),event.response.encodedDataLength]);
  });
  cdp.on('Network.dataReceived',event=>{
    const request=requests.get(event.requestId);
    if(!request)return;
    const previous=request.samples.at(-1)?.[1]??0;
    request.samples.push([eventTime(request,event),previous+event.encodedDataLength]);
  });
  function finished(event,failed){
    const request=requests.get(event.requestId);
    if(!request)return;
    request.complete=true;
    request.end=eventTime(request,event);
    request.failed=failed;
    if(!failed)request.bytes=event.encodedDataLength;
    changed=Date.now();
  }
  cdp.on('Network.loadingFinished',event=>finished(event,false));
  cdp.on('Network.loadingFailed',event=>finished(event,true));
  return {
    clear(){requests.clear();redirects.length=0;changed=Date.now()},
    async complete(){
      const terminal=performance.now(),deadline=Date.now()+9000;
      while(performance.now()-terminal<terminalObservationMs||Date.now()-changed<120||[...requests.values()].some(request=>!request.complete)){
        if(Date.now()>deadline)throw Error('완료되지 않은 요청이 남았습니다.');
        await pause(30);
      }
      return [...redirects,...requests.values()];
    },
  };
}

function tally(requests,deadline){
  const result=Object.fromEntries(categories.map(key=>[key,[0,0,0]]));
  for(const request of requests){
    if(request.start>deadline)continue;
    const name=request.path===null?'prohibited':category(request.path);
    const bytes=request.cached?0:request.wire;
    for(const key of [name,'total']){
      result[key][request.cached?2:0]++;
      result[key][1]+=bytes;
    }
  }
  return result;
}

const extraPairedFixtures=[
  {id:'broad_mfds',query:'캡슐',day:'20261206',filters:{type:'식약처 허가 품목'},mode:'auto'},
  {id:'documents_only',query:'torsades',day:'20261206',filters:{},mode:'auto'},
];
const commonWitnesses={
  ingredient:['criterion','hira','mfds'],strength:['hira','mfds'],exact:['criterion','stage'],
  material_gap:['criterion','alternate'],oncology:['criterion'],no_match:['empty'],
  broad_mfds:['mfds'],documents_only:['documents_only'],
};
const witnessNames={
  frozen:{...commonWitnesses,collision:['criterion','material','stage'],uncovered:['empty']},
  candidate:{...commonWitnesses,strength:['hira','mfds','requested_strength'],collision:['exact','material'],
    material_gap:['criterion','all_material'],uncovered:['scope']},
};

const commonIdentities={
  ingredient:['edoxaban'],strength:['680900190'],exact:['자658주1'],
  collision:['28658:250140'],material_gap:['catheter'],oncology:['carboplatin:소세포폐암:1차'],
  no_match:[],broad_mfds:['캡슐'],documents_only:['torsades'],
};
const fixtureIdentities={
  frozen:{...commonIdentities,uncovered:[]},
  candidate:{...commonIdentities,strength:['680900190','201506004:mg:15'],collision:['28658:250140','43592:250140'],
    material_gap:['catheter:all'],uncovered:['38049:미수록:2100000268180']},
};

function networkWindows(row,legacyReference=false){
  const {requests,marks}=row;
  const role=row.arm==='reference'?(legacyReference?'frozen':'candidate'):row.arm;
  if(!Array.isArray(requests)||!requests.length||!marks||
     ![marks.start,marks.first,marks.end,marks.origin].every(Number.isFinite)||
     marks.start<0||marks.start>marks.first||marks.first>marks.end||
     row.first!==navigationTimes(marks).first||row.settled!==navigationTimes(marks).settled||
     !Number.isFinite(row.observation_ms)||row.observation_ms<terminalObservationMs||
     !Array.isArray(marks.identities)||!fixtureIdentities[role]?.[row.fixture]?.every(id=>marks.identities.includes(id))||
     !witnessNames[role]?.[row.fixture]?.every(name=>marks.witnesses?.includes(name))||marks.lanesReady!==true)
    throw Error('첫 결과나 완료 영수증을 확인할 수 없습니다.');
  const lanes=marks.lanes;
  if(!lanes||lanes.criteria!=='ready'||lanes.coverage!=='ready'||lanes.stage!=='ready'||
     Object.values(lanes).some(state=>state==='failed')||
     (['ingredient','strength','broad_mfds'].includes(row.fixture)&&lanes.mfds!=='ready'))
    throw Error('검색 영역의 완료 상태를 확인할 수 없습니다.');
  const deadline=marks.origin+marks.end;
  if(requests.some(request=>request.start>deadline&&(!passiveShell.has(request.path))))
    throw Error('검색 완료 뒤 기본 검색 외의 요청을 관측했습니다.');
  for(const request of requests){
    const {path,status,complete,failed,wire,samples,start,end,type}=request;
    if(!complete||failed||status!==200||type===undefined||!Number.isFinite(start)||!Number.isFinite(end)||
       end<start||!Number.isSafeInteger(wire)||wire<=0||typeof request.cached!=='boolean'||
       !Array.isArray(samples)||samples.some(([time,bytes],index)=>!Number.isFinite(time)||time<start||
        index>0&&time<samples[index-1][0]||!Number.isSafeInteger(bytes)||bytes<0)||
       path!==null&&(typeof path!=='string'||!path||path.split('/').includes('..')))
      throw Error('검색 요청의 완료 또는 전송량을 확인할 수 없습니다.');
  }
  const done=(name,type)=>requests.some(request=>request.path===name&&request.end<=deadline&&
    (!type||request.type===type)&&(!request.cached||row.cache==='warm'));
  if(!done('index.html','Document')||row.cache==='cold'&&
     (!done('search-index.json')||!done('coverage/phase1.json')))
    throw Error('페이지와 필수 색인의 성공 응답이 없습니다.');
  const windows={first:tally(requests,marks.origin+marks.first),settled:tally(requests,deadline)};
  const [graphRequests,graphBytes,graphCached]=windows.settled.graph;
  if(windows.first.graph.some(Boolean)||graphRequests+graphCached>2||graphBytes>48*1024||
      windows.settled.prohibited.some(Boolean))
    throw Error('기본 검색에서 허용하지 않는 자료를 요청했습니다.');
  return windows;
}

function validateTrials(rows,fixtures,rounds,arms,legacyReference=false){
  const missing=new Set();
  for(const arm of arms)for(const {id:profile} of profiles)for(const {id:fixture} of fixtures)
    for(let round=0;round<rounds;round++)for(const cache of ['cold','warm'])
      missing.add([arm,profile,fixture,round,cache].join('/'));
  for(const row of rows){
    if(!missing.delete([row.arm,row.profile,row.fixture,row.round,row.cache].join('/')))
      throw Error('중복되거나 허용되지 않은 네트워크 평가 사례입니다.');
    const expected=networkWindows(row,legacyReference);
    if(JSON.stringify(expected)!==JSON.stringify(row.windows))
      throw Error('네트워크 요청과 집계 결과가 다릅니다.');
  }
  if(missing.size)throw Error('네트워크 평가 사례가 누락되었습니다.');
}

async function trial(browser,server,arm,profile,fixture,round,driver,{networkOnly,unthrottled,legacyReference}){
  const context=await browser.newContext({viewport:{width:profile.width,height:profile.height},
    isMobile:profile.mobile,hasTouch:profile.mobile,serviceWorkers:'block'});
  try{
    const page=await context.newPage();
    const cdp=await context.newCDPSession(page);
    const ledger=requestLedger(cdp);
    await cdp.send('Network.enable');
    if(!networkOnly){
      await cdp.send('Emulation.setCPUThrottlingRate',{rate:unthrottled?1:profile.cpu});
      await cdp.send('Network.emulateNetworkConditions',{offline:false,latency:profile.latency,
        downloadThroughput:profile.throughput,uploadThroughput:profile.throughput});
    }
    const prefix=`/${arm}/case-${profile.id}-${fixture.id}-${round}/`;
    const rows=[];
    for(const cache of ['cold','warm']){
      ledger.clear();
      await page.goto(server.url+prefix,{waitUntil:'domcontentloaded'});
      await page.addScriptTag({content:driver});
      let marks;
      try{
        marks=await page.evaluate(fixture=>measurePublicSearch(fixture),fixture);
      }catch(error){
        const states=await page.evaluate(()=>typeof data==='undefined'?{}:{
          criteria:data.criteria.state,coverage:data.coverage.state,lookup:data.lookup.state,
          documents:data.documents.state,hira:data.hiraProducts.state,mfds:view?.products.state,
          stage:view?.stage4bState,targets:view?.targetState
        }).catch(()=>({}));
        throw Error(`${arm}/${profile.id}/${fixture.id}/${cache}/${round}: ${error.message} ${JSON.stringify(states)}`);
      }
      if(marks.width!==profile.width||marks.height!==profile.height)throw Error('검색 평가 뷰포트가 다릅니다.');
      const afterTerminal=performance.now();
      const finished=await ledger.complete();
      const observation_ms=performance.now()-afterTerminal;
      const requests=finished.filter(request=>/^https?:/.test(request.url)).map(request=>{
        const path=assetPath(request.url,server.url,prefix);
        const wire=path&&server.wire.get(new URL(request.url).pathname)||request.bytes;
        return {...request,path,wire};
      });
      const row={arm,profile:profile.id,fixture:fixture.id,cache,round,marks,requests,observation_ms,
        ...navigationTimes(marks)};
      rows.push({...row,windows:networkWindows(row,legacyReference)});
    }
    return rows;
  }finally{
    await context.close();
  }
}

const caseKey=row=>[row.profile,row.fixture,row.cache].join('/');

function resourceKey(request){
  const query=new URL(request.url).searchParams;
  const versions=query.getAll('v');
  if(versions.length===1&&/^(?:[a-f0-9]{12}|[a-f0-9]{32}|[a-f0-9]{64})$/.test(versions[0]))query.set('v','');
  query.sort();
  return JSON.stringify([request.path,query.toString()]);
}

function requestCounts(row,deltas){
  const counts=new Map();
  const scopes=Object.keys(deltas).filter(name=>name!=='total');
  for(const request of row.requests){
    const group=scopes.find(name=>name===request.path||name.endsWith('/')&&request.path?.startsWith(name));
    const resource=group?JSON.stringify([group,null]):resourceKey(request);
    const value=counts.get(resource)??[0,0,0];
    value[0]++;
    if(!request.cached){
      value[1]++;
      value[2]+=request.wire;
    }
    counts.set(resource,value);
  }
  counts.set('total',row.requests.reduce((total,request)=>[
    total[0]+1,total[1]+Number(!request.cached),total[2]+(request.cached?0:request.wire)
  ],[0,0,0]));
  return counts;
}

// The lookup carries the index fingerprint, so its compressed size moves by a few bytes whenever the index changes.
const firstAllowance={
  lookup:[0,64],
  shell:[1,16*1024],core:[1,64*1024],'drug-targets':[1,24*1024],'hira-products':[0,256],stage4b:[1,16*1024],
  total:[2,96*1024],
};
function firstCounts(row){
  const first=tally(row.requests,row.marks.origin+row.marks.first);
  return new Map(Object.entries(first).map(([name,[misses,bytes,hits]])=>[name,[misses+hits,misses,bytes]]));
}

function resourceLimits(rows,count){
  const limits=new Map();
  for(const row of rows){
    const key=caseKey(row);
    const resources=limits.get(key)??new Map();
    for(const [resource,counts] of count(row)){
      const previous=resources.get(resource)??[0,0,0];
      resources.set(resource,counts.map((value,index)=>Math.max(value,previous[index])));
    }
    limits.set(key,resources);
  }
  return limits;
}

function checkNetwork(rows,deltas={}){
  const reference=rows.filter(row=>row.arm==='reference');
  const baseline=resourceLimits(reference,row=>requestCounts(row,deltas));
  const firstBaseline=resourceLimits(reference,firstCounts);
  const candidates=rows.filter(row=>row.arm==='candidate');
  if(!candidates.length||!baseline.size)throw Error('후보와 동일 자료 기준의 네트워크 관측이 필요합니다.');
  const seen=new Set();
  const failures=[];
  for(const row of candidates){
    const key=caseKey(row);
    const limits=baseline.get(key);
    if(!limits)throw Error('동일 자료 기준 네트워크 사례가 누락되었습니다.');
    seen.add(key);
    for(const [resource,counts] of requestCounts(row,deltas)){
      const recorded=limits.get(resource)??[0,0,0];
      const path=resource==='total'?resource:JSON.parse(resource);
      const scope=path==='total'?path:path[1]===null?path[0]:null;
      const approval=scope&&Object.hasOwn(deltas,scope)?deltas[scope]:{requests:0,bytes:0};
      const bound=[recorded[0]+approval.requests,recorded[1]+approval.requests,recorded[2]+approval.bytes];
      if(counts.some((value,index)=>value>bound[index]))
        failures.push({key,window:'observed',resource:path,counts,bound});
    }
    for(const [resource,counts] of firstCounts(row)){
      const maxima=firstBaseline.get(key).get(resource);
      const [requests,bytes]=firstAllowance[resource]||[0,0];
      const bound=[maxima[0]+requests,maxima[1]+requests,maxima[2]+bytes];
      if(counts.some((value,index)=>value>bound[index]))
        failures.push({key,window:'first',resource,counts,bound});
    }
  }
  if(seen.size!==baseline.size)throw Error('후보 네트워크 사례가 누락되었습니다.');
  return failures;
}

async function verifyWires(rows,roots){
  const sizes=new Map();
  for(const row of rows)for(const request of row.requests){
    if(request.cached)continue;
    const path=resolve(roots[row.arm],request.path);
    if(!path.startsWith(roots[row.arm]+sep))throw Error('검색 응답 파일 경로가 올바르지 않습니다.');
    if(!sizes.has(path)){
      const data=await zip(await readFile(path),{level:9});
      sizes.set(path,responseWire(request.path,data.length));
    }
    if(request.wire!==sizes.get(path))throw Error('검색 요청의 전송량이 게시 파일과 다릅니다.');
  }
}

function compareTiming(rows){
  function stats(values){
    const ordered=values.toSorted((a,b)=>a-b);
    const middle=Math.floor(ordered.length/2);
    const median=ordered.length%2?ordered[middle]:(ordered[middle-1]+ordered[middle])/2;
    return {p50:median,p95:ordered[Math.ceil(ordered.length*.95)-1]};
  }
  const result=[];
  for(const {id:profile} of profiles)for(const cache of ['cold','warm']){
    for(const field of ['first','settled']){
      const arm=name=>stats(rows.filter(row=>row.arm===name&&row.profile===profile&&row.cache===cache).map(row=>row[field]));
      const current=arm('frozen'),candidate=arm('candidate');
      const maxDelta=Math.max(50,current.p95*.1);
      result.push({profile,cache,field,current,candidate,maxDelta,pass:candidate.p95-current.p95<=maxDelta});
    }
  }
  return result;
}

async function legacySearchReference(root){
  for(const marker of ['coverage/source-editions.json','coverage/stage5-sources.json']){
    try{
      await access(resolve(root,marker));
      return false;
    }catch(error){
      if(error.code!=='ENOENT')throw error;
    }
  }
  return true;
}

async function main(){
  const {values}=parseArgs({options:{frozen:{type:'string'},reference:{type:'string'},candidate:{type:'string'},
    output:{type:'string'},'reference-revision':{type:'string'},'candidate-revision':{type:'string'},
    'reference-decision':{type:'string'},rounds:{type:'string',default:'2'},'network-only':{type:'boolean'},
    unthrottled:{type:'boolean'},serve:{type:'boolean'},verify:{type:'boolean'},port:{type:'string',default:'0'}}});
  const roots=Object.fromEntries(['frozen','reference','candidate'].filter(key=>values[key]).map(key=>[key,resolve(values[key])]));
  const networkOnly=values['network-only']||values.verify;
  if(!roots.candidate)throw Error('후보 경로를 확인하세요.');
  if(values.serve){
    const server=await startServer(roots,{port:Number(values.port),shaping:!networkOnly,diagnostics:true});
    process.stdout.write(server.url+'\n');return;
  }
  if(networkOnly?(!roots.reference||roots.frozen||roots.reference===roots.candidate):(!roots.frozen||roots.reference))
    throw Error('동일 자료 기준과 고정 시간 기준 경로를 구분해서 지정하세요.');
  const revision=values['reference-revision']??null;
  if(networkOnly?!/^[a-f0-9]{40}$/.test(revision):revision!==null)throw Error('비교한 이전 코드 커밋을 확인하세요.');
  const selection=values['reference-decision'];
  const candidateRevision=values['candidate-revision'];
  const decisionBytes=selection&&await readFile(selection);
  const decision=decisionBytes?JSON.parse(decisionBytes):null;
  if(selection&&(!networkOnly||!/^[a-f0-9]{40}$/.test(candidateRevision)||decision?.candidate!==candidateRevision||
     decision.revision!==revision||decision.override!==null||decision.growth&&decision.growth.reference!==revision))
    throw Error('네트워크 승인 결정이 현재 비교 커밋과 다릅니다.');
  const decisionDigest=decisionBytes?hash(decisionBytes):null;
  const deltas=decision?.growth?.deltas??{};
  if(!values.output)throw Error('영수증 경로가 필요합니다.');
  const rounds=Number(values.rounds);
  if(!Number.isSafeInteger(rounds)||rounds<1||rounds>20)throw Error('반복 횟수가 올바르지 않습니다.');
  const [taskBytes,driver,baselineBytes]=await Promise.all([readFile(tasksFile),readFile(driverFile,'utf8'),
    readFile(baselineFile)]);
  const baseline=JSON.parse(baselineBytes);
  const baselineDigest=hash(baselineBytes);
  const driverDigest=hash(driver);
  const harnessDigest=hash(await readFile(__filename));
  if(baseline.version!==3||baseline.driver_sha256!==driverDigest||baseline.tasks_sha256!==hash(taskBytes))
    throw Error('네트워크 평가 입력 지문이 다릅니다.');
  const legacyReference=networkOnly&&await legacySearchReference(roots.reference);
  const digests={};
  for(const [name,path] of Object.entries(roots)){
    const {digest,bytes}=await treeIdentity(path);
    digests[name]=digest;
    if(name==='candidate'&&bytes>siteLimit)throw Error('게시 파일 전체 크기가 한도를 초과합니다.');
  }
  if(digests.frozen&&digests.frozen!==frozenTree)throw Error('고정 기준 게시 산출물의 지문이 다릅니다.');
  if(networkOnly){
    const date=async site=>JSON.parse(await readFile(resolve(site,'coverage/phase1.json'))).as_of;
    const [control,published]=await Promise.all([date(roots.reference),date(roots.candidate)]);
    if(!/^\d{8}$/.test(control)||published!==control)throw Error('동일 자료 기준의 게시일이 후보와 다릅니다.');
  }
  const lookup=(await zip(await readFile(resolve(roots.candidate,'search-lookup.json')),{level:9})).length;
  const fixedFixtures=JSON.parse(taskBytes);
  const fixtures=networkOnly?fixedFixtures:[...fixedFixtures,...extraPairedFixtures];
  if(values.verify){
    const receipt=JSON.parse(await readFile(values.output));
    validateTrials(receipt.rows,fixtures,rounds,Object.keys(roots),legacyReference);
    if(receipt.version!==5||receipt.timing_basis!==timingBasis||!receipt.success||receipt.mode!=='network-only'||receipt.network.length||
       receipt.digests.candidate!==digests.candidate||receipt.digests.reference!==digests.reference||
       receipt.reference_revision!==revision||receipt.reference_decision_sha256!==decisionDigest||
       receipt.legacy_reference!==legacyReference||receipt.compression!==process.versions.zlib||
       receipt.baseline_sha256!==baselineDigest||receipt.driver_sha256!==driverDigest||
       receipt.harness_sha256!==harnessDigest||receipt.lookup!==lookup||lookup>lookupLimit||
       checkNetwork(receipt.rows,deltas).length)throw Error('게시할 네트워크 평가 영수증이 다릅니다.');
    await verifyWires(receipt.rows,roots);
    return;
  }
  const {chromium}=require('playwright');
  const server=await startServer(roots);
  const options=process.env.STAGE5_CHROMIUM?{executablePath:process.env.STAGE5_CHROMIUM}:{};
  let browser;
  try{
    browser=await chromium.launch(options);
    const rows=[];
    const observationWallMs=Object.fromEntries(Object.keys(roots).map(arm=>[arm,0]));
    for(const profile of profiles)for(let round=0;round<rounds;round++)for(const [index,fixture] of fixtures.entries()){
      const arms=Object.keys(roots);
      if((index+round)%2)arms.reverse();
      for(const arm of arms){
        const started=performance.now();
        rows.push(...await trial(browser,server,arm,profile,fixture,round,driver,
          {networkOnly,unthrottled:values.unthrottled,legacyReference}));
        observationWallMs[arm]+=performance.now()-started;
      }
    }
    validateTrials(rows,fixtures,rounds,Object.keys(roots),legacyReference);
    if(networkOnly)await verifyWires(rows,roots);
    const network=networkOnly?checkNetwork(rows,deltas):[];
    const timings=networkOnly?[]:compareTiming(rows);
    const success=network.length===0&&lookup<=lookupLimit&&timings.every(row=>row.pass);
    const receipt={version:5,timing_basis:timingBasis,digests,browser:browser.version(),compression:process.versions.zlib,profiles,
      mode:networkOnly?'network-only':values.unthrottled?'unthrottled':'paired',
      reference_revision:revision,reference_decision_sha256:decisionDigest,legacy_reference:legacyReference,
      baseline_sha256:baselineDigest,driver_sha256:driverDigest,harness_sha256:harnessDigest,
      lookup,timings,network,rows,success,observation_wall_ms:observationWallMs};
    await writeFile(values.output,JSON.stringify(receipt,null,2)+'\n');
    const report={success,timings,network_failures:network.length,lookup};
    if(network.length)report.network_problems=network.slice(0,12).map(({key,window,resource,counts,bound})=>
      ({key,window,path:Array.isArray(resource)?resource[0]:resource,counts,bound}));
    process.stdout.write(JSON.stringify(report)+'\n');
    if(!success)process.exitCode=1;
  }finally{
    if(browser)await browser.close();
    server.server.closeAllConnections();
    await new Promise(done=>server.server.close(done));
  }
}

module.exports={assetPath,category,checkNetwork,legacySearchReference,navigationTimes,networkWindows,requestLedger,
  responseWire,startServer,validateTrials,verifyWires};
if(require.main===module)main().catch(error=>{
  process.stderr.write(error.message+'\n');
  process.exitCode=1;
});
