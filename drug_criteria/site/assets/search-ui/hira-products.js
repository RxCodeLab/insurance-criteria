const hiraProductPin=document.querySelector('meta[name="search-products"]');
const hiraProductsSettled=()=>!hiraProductPin||['ready','failed'].includes(data.hiraProducts.state);
const hiraFiles=new Map();
function hiraFile(pin,reload){
  const key=pin.content;
  if(reload||!hiraFiles.has(key))remember(hiraFiles,key,loadPinned(pin,value=>value,reload),64);
  return hiraFiles.get(key);
}
async function hiraQuery(phrase,reload,nameOnly=false,onName){
  const route=hiraProductRoute(phrase);
  if(!route)return null;
  const manifest=await hiraFile(hiraProductPin,reload);
  if(manifest?.version===1)return checkedProducts(manifest);
  if(manifest?.version!==2||!manifest.routes)throw Error('약가기준 품목 형식을 확인할 수 없습니다.');
  // The address carries the version of the list, so that early.js can ask for a file of names before the list has arrived.
  const read=(name,sha256)=>hiraFile({content:`search-products/${name}.json`,dataset:{sha256,version:hiraProductPin.dataset.sha256}},reload);
  const readRoute=name=>manifest.routes[name]?read(name,manifest.routes[name]):null;
  if(route.startsWith('codes/')){
    const shard=nameOnly?null:await readRoute(route);
    return shard?checkedProducts({version:1,aliases:{},names:{},...shard}):null;
  }
  const [key]=productQuery(phrase);
  const exact=compactName(phrase),exactRoute=SearchCore.hiraNameRoute(exact);
  // The keys of misspelled ingredients stand apart from the names (ingredient_keys.SOUNDS_LIKE).
  const sound='~'+SearchCore.soundKey(key),soundRoute=sound==='~'?'':SearchCore.hiraNameRoute(sound);
  // The files that may be needed next are asked for together, so that a phone waits once.
  for(const name of [route,soundRoute])if(name)readRoute(name)?.catch(()=>{});
  let shard=await readRoute(exactRoute),selected=exact;
  if(!Object.hasOwn(shard?.queries||{},exact)){
    if(route!==exactRoute)shard=await readRoute(route);
    selected=key;
  }
  if(!Object.hasOwn(shard?.queries||{},selected)){
    selected=sound;
    if(!soundRoute)return null;
    shard=await readRoute(soundRoute);
  }
  if(!Object.hasOwn(shard?.queries||{},selected))return null;
  const [canonical,base,group,codes,ordinary,name,classes]=shard.queries[selected];
  // 스타틴 is a brand, but beside a cancer it is the word that criteria write.
  if(nameOnly)return ordinary?'':canonical;
  if(group)onName?.(checkedProducts({version:1,aliases:{[key]:canonical,[base]:canonical},names:{[key]:codes,[base]:codes},rows:[],links:{},criteria:{},
    known:classes&&[name,classes]}));
  const data=group?await read(`groups/${group}`,group):{rows:[],links:{},criteria:{}};
  const wanted=new Set(codes);
  return checkedProducts({version:1,aliases:{[key]:canonical,[base]:canonical},names:{[key]:codes,[base]:codes},
    rows:[...data.rows,...shard.rows.filter(row=>wanted.has(row[0]))],
    links:{...data.links,...shard.links},criteria:{...data.criteria,...shard.criteria},
    permits:{...data.permits,...shard.permits}});
}
// A cancer type or line typed in the query is a filter, not part of the product's name.
function productNamed(query){
  const {literal,filters}=SearchCore.parseQuery(query);
  return Object.keys(filters).length?literal:query;
}
async function namedDrugs(query,reload,onName){
  const {literal}=SearchCore.parseQuery(query),named=productNamed(query);
  const index=named?await hiraQuery(named,reload,false,onName):null;
  if(index)return index;
  const words=SearchCore.besideCancer(everydayWords,literal);
  const names=await Promise.all(words.map(word=>hiraQuery(word,reload,true)));
  const drugs=new Map(words.flatMap((word,at)=>names[at]?[[word,names[at]]]:[]));
  return drugs.size?{version:1,aliases:{},names:{},rows:[],links:{},criteria:{},drugs,literal}:null;
}
// onName is told as soon as the name is read, before its products.
async function loadHiraProducts(reload=false,onName){
  if(!hiraProductPin||!view||['loading','ready'].includes(data.hiraProducts.state))return;
  const current=view;
  data.hiraProducts.state='loading';
  renderStatus();
  try{
    const index=await namedDrugs(current.query,reload,known=>{
      if(current!==view)return;
      data.hiraProducts.value=known;
      onName?.();
    });
    if(current!==view)return;
    data.hiraProducts={state:'ready',value:index};
  }catch(error){
    if(current!==view)return;
    data.hiraProducts.state='failed';
    console.error(error);
  }
  showHiraProducts();
  if(!phasedSearch||view.supporting&&!searchLanes(view).oncology)showTargets(view);
  const mfdsTerms=mfdsSearchTerms([view.query]);
  if(!phasedSearch&&mfdsTerms.length&&view.products.terms&&view.products.terms!==mfdsTerms.join(' '))showProducts(view,mfdsTerms);
  if(data.documents.state==='ready'&&view.documentTerms!==effectiveSearchTerms([view.query]).join(' '))refreshDocuments();
  updateCriteria();
}
function hiraCriterion(index,code){
  const criterion=index.criteria[index.links[code]?.[0]];
  return criterion&&/^criteria\/[a-zA-Z0-9%._~-]+\.html$/.test(criterion[1])?criterion:null;
}
let jumpFree=false;
function hiraCriterionLine(criterion,count){
  const line=el('p','급여기준 '),link=el('a',criterion[0]);
  link.href=criterion[1];line.append(link);
  if(count)line.append(` (품목 ${count.toLocaleString()}개에 연결)`);
  if(jumpFree){jumpFree=false;line.id='product-criterion';line.tabIndex=-1;}
  return line;
}
function hiraProductRow(row,index,titled=true,shared){
  const [code,name,manufacturer,,coverage,price,effective,prescription,unit]=row;
  const card=el('li',undefined,'hira-product-row');
  card.dataset.productCode=code;
  if(titled)card.append(el('h4',name));
  const displayPrice=/^[0-9]+$/.test(price)?Number(price).toLocaleString('ko-KR'):price;
  const amount=price?`${displayPrice}원${unit?` / ${unit}`:''}`:'자료 없음';
  const applied=/^[0-9]{8}$/.test(effective)?dateLabel(effective):effective;
  const parts=[`보험코드 ${code}`,`급여구분 ${coverage||'자료 없음'}`,
    `상한금액 ${amount}${applied?` (적용일 ${applied})`:''}`];
  if(prescription)parts.push(`전문/일반 ${prescription}`);
  if(manufacturer)parts.push(`업체 ${manufacturer}`);
  const criterion=hiraCriterion(index,code);
  if(criterion&&shared){
    const link=el('a','급여기준');
    link.href=criterion[1];
    link.setAttribute('aria-label',`${name} 급여기준`);
    parts.push(link);
  }
  const meta=facts(parts);
  if(/^[0-9]{8}$/.test(effective)){
    const note=el('span','선택 진료일 약가 확인 불가');
    const day=coverageDates?.current();
    note.hidden=!day||day>=effective;
    if(view)(view.hiraPriceDates??=[]).push([note,effective]);
    meta.append(' ',note);
  }
  card.append(meta);
  if(criterion&&!shared)card.append(hiraCriterionLine(criterion));
  const permit=index.permits?.[code];
  if(typeof permit==='string'&&/^[0-9]{9}$/.test(permit)){
    const label='식약처 허가 원문';
    const link=el('a',label,'hira-permit-source');
    link.href=SearchCore.MFDS_DETAIL_URL+permit;
    link.setAttribute('aria-label',`${name} ${label}`);
    const line=el('p');line.append(link);card.append(line);
  }
  return card;
}
function hiraIngredientCard([ingredient,rows],index,limit=3){
  const card=el('article',undefined,'hira-product');
  const label=rows[0][9]||(ingredient.includes(':')&&ingredient.split(':')[1])||`주성분코드 ${rows[0][3]||ingredient}`;
  card.append(el('h3',rows.length===1?rows[0][1]:label));
  if(rows.length>1)card.append(el('p',`약가기준 품목 ${rows.length.toLocaleString()}개`,'meta'));
  const linked=rows.map(row=>hiraCriterion(index,row[0])).filter(Boolean);
  const shared=linked.length>1&&linked.every(item=>item[1]===linked[0][1])&&linked[0];
  if(shared)card.append(hiraCriterionLine(shared,linked.length<rows.length?linked.length:0));
  const previewList=el('ul');
  for(const row of rows.slice(0,limit))previewList.append(hiraProductRow(row,index,rows.length>1,shared));
  card.append(previewList);
  if(rows.length>limit){
    const summary=el('summary',`나머지 ${(rows.length-limit).toLocaleString()}개 품목 보기`);
    card.append(lazyDetails(summary,details=>{
      const remainder=el('ul');
      for(const row of rows.slice(limit))remainder.append(hiraProductRow(row,index,true,shared));
      details.append(remainder);
    }));
  }
  return card;
}
function showHiraProducts(){
  const index=data.hiraProducts.value;
  view.hiraRows=hiraProductResults(index,view.query);
  if(!view.hiraRows.length)return;
  const [requested,dose]=productQuery(view.query),code=codeKey(view.query),form=SearchCore.productForm(requested);
  const namedCodes=new Set(index.names[productQueryKey(view.query,index.aliases)]);
  const named=new Set(view.hiraRows.filter(row=>namedCodes.has(row[0])&&SearchCore.productNameMatches(row[1],requested)));
  const inactive=row=>row[4]==='삭제'||row[4]==='비급여';
  const exactCode=code&&view.hiraRows.find(row=>row[0].toLowerCase()===code);
  const exact=exactCode?[exactCode]:[...named].filter(row=>!inactive(row)&&(!dose||SearchCore.productDoseMatches(row[1],dose)));
  const lead=exact.length===1?exact[0]:null;
  const primary=[],other=[],archived=[];
  let single,archivedCount=0;
  for(const [ingredient,rows] of hiraProductGroups(view.hiraRows)){
    const preferred=[],remaining=[],history=[];
    for(const row of rows){
      if(row===lead)single=[ingredient,[row]];
      else if(inactive(row)&&!(form&&named.has(row)))history.push(row);
      else if(named.has(row))preferred.push(row);
      else remaining.push(row);
    }
    if(preferred.length)primary.push([ingredient,preferred]);
    if(remaining.length)other.push([ingredient,remaining]);
    if(history.length){archived.push([ingredient,history]);archivedCount+=history.length;}
  }
  const shown=view.hiraRows.length-archivedCount;
  view.hiraShown=shown;
  view.hiraLabel=`약가기준 품목 ${shown.toLocaleString()}개`+
    (exactCode&&inactive(exactCode)?` (${exactCode[4]})`:'')+
    (archivedCount?` · 삭제·비급여 ${archivedCount.toLocaleString()}개`:'');
  const section=el('section',undefined,'block');section.id='sec-hira-products';
  const heading=el('h2',view.hiraLabel);heading.tabIndex=-1;
  section.append(heading,el('p','현재 약가 목록 기준','meta'));
  let visible=primary,remaining=other;
  jumpFree=true;
  if(single){
    if(!code)view.hiraNamed=SearchCore.permitLabel(lead[1])[0];
    visible=[single];remaining=[...primary,...other];
  }else if(!primary.length){
    visible=other.splice(0,1);
  }
  if(!lead&&dose&&primary.length){
    const incomplete=[...named].some(row=>SearchCore.incompleteCombinationDose(SearchCore.permitDose(row[1]),dose));
    section.append(el('p',incomplete?'복합제의 모든 함량을 입력하세요.':'요청한 함량과 일치하는 약가 품목 확인 불가','meta'));
  }
  for(const group of visible)section.append(hiraIngredientCard(group,index));
  if(remaining.length||view.hiraNamed&&archivedCount){
    const related=el('section',undefined,'block');related.id='sec-hira-other';
    if(remaining.length)related.append(el('h2',view.hiraNamed?'다른 약가기준 품목':'다른 주성분·제형 품목'));
    for(const group of remaining)related.append(hiraIngredientCard(group,index));
    view.hiraRemaining=related;
  }
  jumpFree=false;
  if(archivedCount){
    const summary=el('summary',`삭제·비급여 품목 ${archivedCount.toLocaleString()}개 보기`);
    (view.hiraRemaining||section).append(lazyDetails(summary,details=>{
      for(const group of archived)details.append(hiraIngredientCard(group,index,Infinity));
    }));
  }
  view.hiraSection=section;
}
function updateHiraPriceDates(day){
  for(const [note,effective] of view.hiraPriceDates||[])note.hidden=!day||day>=effective;
}
function placeHiraProducts(){
  const section=view.hiraSection;
  if(!section)return;
  const remaining=view.hiraRemaining;
  const visible=matchesFilters(hiraFacets);
  section.hidden=!visible;
  if(remaining)remaining.hidden=!visible;
  if(section.parentElement!==root)root.append(section);
  if(remaining&&remaining.parentElement!==root)root.append(remaining);
  orderSections();
}
