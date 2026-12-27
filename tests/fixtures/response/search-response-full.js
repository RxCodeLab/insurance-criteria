function createFullResponse({compareValues,compareKeys,lookupWords,lookupCandidates,ledgerOf,responseEmptyState,
    responseInventory}){
  const {responseIdentityValue}=require('./request-gate.js');
  const publishedIndexCache=new WeakMap();
  async function responseDirectEvidence(request, trusted, spec, grammar, digest){
    const {normalization,checker_tables:tables}=spec;
    const canonical=value=>JSON.stringify(responseIdentityValue(value));
    const whitespace=new RegExp(normalization.regex_classes.space,'gu');
    const norm=text=>grammar.casefold(text.normalize('NFKC'),normalization).replace(whitespace,'');
    const query=norm(request.query), code=grammar.codeInterpreter(spec);
    const sha=new Map();
    function hash(text){
      if(!sha.has(text))sha.set(text,digest(text));
      return sha.get(text);
    }
    const allGrants=new Map(await Promise.all((trusted.grants??[]).map(async grant=>[await hash(canonical(grant)),grant])));
    const revision=(row)=>canonical([row.series,row.item_id,row.revision_id]);
    const fieldFamily=field=>field.startsWith('tables.')?'tables':field.split('.')[0];
    const fields=spec.work_winner.proof_order[1].order;
    const result=[];
    function renditionLocator(rendition){
      if(rendition.kind==='mohw')return {sequence:rendition.sequence,ordinal:rendition.ordinal};
      return rendition.locator??{edition_id:rendition.edition_id,attachment:rendition.attachment};
    }
    const interval=(span,day)=>!span||!span.start&&!span.end||span.start<=day&&(!span.end||day<span.end);
    const roleField=(role,field)=>Object.hasOwn(tables.role_fields,role)&&
      new RegExp('^(?:'+tables.role_fields[role]+')$','u').test(field);
    const granted=(grant,use,destination)=>grant.use===use&&grant.destination===destination&&
      Object.hasOwn(tables.destinations,destination)&&tables.destinations[destination].includes(grant.transform);
    async function witness(row,ref){
      const matched=row.matched_on;
      const grant=allGrants.get(ref);
      if(!grant||grant.source!==tables.series_source[row.series]||grant.edition!==row.revision_id)return null;
      let rendition,witnessOrder,navigation,tiers=[],lexical=false;
      if(matched.code){
        if(!code.has(request.query,matched.code)||grant.field!=='code'||!roleField(grant.role,'code')||
            !granted(grant,'exact_route','result_row'))return null;
        const assignment=(trusted.assignments??[]).find(entry=>revision(entry)===revision(row)&&entry.code===matched.code&&
          canonical(entry.locator)===canonical(matched.assignment_locator)&&interval(entry.interval,request.date));
        if(!assignment)return null;
        rendition=assignment.rendition;
        navigation=assignment.navigation;
        if(navigation&&navigation.matched_code!==matched.code)return null;
        witnessOrder=[-1,-1,-1,'code:'+matched.code];
        tiers=['code'];
      }else{
        const span=matched.span,family=fieldFamily(span.field);
        if(span.revision_id!==row.revision_id||span.field!==matched.field||grant.field!==span.field||
            span.lineage||row.lineage_grants?.length||row.source==='semantic')return null;
        const use=Object.hasOwn(tables.field_use,family)?tables.field_use[family]:null;
        if(!use||!roleField(grant.role,span.field)||!granted(grant,...use))return null;
        rendition=span.rendition;
        const text=(trusted.renditions??[]).find(entry=>entry.revision_id===row.revision_id&&
            canonical(entry.rendition)===canonical(rendition))?.fields[span.field];
        if(typeof text!=='string'||!Number.isInteger(span.start)||!Number.isInteger(span.end))return null;
        const chars=Array.from(text);
        if(span.start<0||span.start>=span.end||span.end>chars.length)return null;
        const quote=chars.slice(span.start,span.end).join('');
        if(await hash(text)!==span.field_sha256||await hash(quote)!==span.quote_sha256)return null;
        if(query&&norm(quote).includes(query)){
          tiers=['phrase'];
          if(family==='title'&&norm(text.replace(/\s*\(품명\s*[:：].*\)\s*$/u,''))===query)tiers.push('title_alias');
        }
        lexical=Boolean(trusted.lexical_rank?.includes(row.item_id)&&lookupWords(request.query).some(word=>lookupWords(quote).includes(word)));
        if(!tiers.length&&!lexical)return null;
        witnessOrder=[fields.indexOf(family),span.start,span.end,
          [await hash(canonical(rendition)),span.field,span.start,span.end].join(':')];
      }
      if(!rendition||grant.artifact_sha256!==rendition.sha256||
        canonical(grant.locator)!==canonical(renditionLocator(rendition)))return null;
      const {series,item_id,revision_id,source}=row;
      const proof={series,item_id,revision_id,matched_on:matched,grant_ref:ref,rendition};
      return {series,item_id,revision_id,source,tiers,navigation,witnessOrder,matchKind:row.match_kind,
        required:row.required_exact,answerProof:tiers.length?proof:null,discoveryProof:matched.span&&(tiers.length||lexical)?proof:null};
    }
    for(const row of trusted.matches??[]){
      if(!row.matched_on.span&&!row.matched_on.code)continue;
      for(const ref of Object.hasOwn(row,'grant_ref')?[row.grant_ref]:[...allGrants.keys()]){
        const found=await witness(row,ref);
        if(found){
          result.push(found);
          break;
        }
      }
    }
    return result;
  }
  async function responseFromPublished(request,indexBytes,coverage,lookup,dates,grammar,digest,facets=()=>({})){
    const spec=lookup.response_spec, origins=lookup.response_origins;
    const cacheable=indexBytes&&typeof indexBytes==='object';
    let cached=cacheable?publishedIndexCache.get(indexBytes):null;
    if(!cached||cached.spec!==spec||cached.indexDigest!==lookup.index_sha256){
      const indexDigest=lookup.index_sha256;
      const records=(async()=>{
        if(await digest(indexBytes)!==indexDigest)throw new Error('진료일 검색 색인의 버전이 다릅니다.');
        return JSON.parse(typeof indexBytes==='string'?indexBytes:new TextDecoder().decode(indexBytes));
      })();
      cached={records,spec,indexDigest,fields:new WeakMap()};
      if(cacheable)publishedIndexCache.set(indexBytes,cached);
    }
    const records=await cached.records;
    if(!spec||!Array.isArray(origins)||origins.length!==records.length||request.build!==coverage.build_id||
        !dates.valid(request.date))throw new Error('진료일 검색의 색인과 수록 범위를 확인할 수 없습니다.');
    const canonical=value=>JSON.stringify(responseIdentityValue(value));
    const spaces=new RegExp(spec.normalization.regex_classes.space,'gu');
    const norm=value=>grammar.casefold(value.normalize('NFKC'),spec.normalization).replace(spaces,'');
    const codes=grammar.codeInterpreter(spec);
    const query=norm(request.query);
    const members=new Map([...(coverage.benefit_members??[]),...(coverage.date_members??[])].map(member=>
      [dates.memberKey(member.item_id,member.revision_id,member.attachment_ordinal),member]));
    const trusted={inventory:[],renditions:[],grants:[],assignments:[],matches:[],feeds:coverage.response_feeds??{}};
    const lexical=lookupCandidates(lookup,[request.query]).semantic;
    const lexicalRank=new Map(lexical.map((key,index)=>[key,index]));
    function fieldKeys(record){
      if(!cached.fields.has(record))cached.fields.set(record,{
        title:norm(record.title),text:norm(record.body??''),codes:codes.parse(record.title),
      });
      return cached.fields.get(record);
    }
    const selectedKeys=new Set(records.filter((record,index)=>{
      if(!origins[index])return false;
      const fields=fieldKeys(record);
      return lexicalRank.has(record.key)||query&&[fields.title,fields.text].some(value=>value.includes(query))||
        origins[index].source==='mohw_benefit'&&fields.codes.some(code=>codes.has(request.query,code));
    }).map(record=>record.key));
    trusted.lexical_rank=lexical;
    const revisions=await Promise.all(records.map(async(record,index)=>{
      const origin=origins[index];
      if(!origin||!selectedKeys.has(record.key))return null;
      const series=origin.source,item_id=record.key,sequence=record.sequence;
      if(!spec.filters.criterion_feeds.includes(series))return null;
      const member=dates.forRecord(record,members)??dates.noticeMember(record);
      const revision_id=member?.ledger_revision_id??(
        series==='mohw_benefit'&&/^[a-f0-9]{16}$/.test(sequence.split(':').at(-1))?sequence.split(':').at(-1):
          (await digest(canonical([series,item_id,sequence,origin.attachment_ordinal,origin.artifact_sha256]))).slice(0,16));
      const locator=series.startsWith('mohw_')?{sequence:sequence.split(':')[0],ordinal:origin.attachment_ordinal}:
        {sequence,attachment_ordinal:origin.attachment_ordinal};
      if(series.startsWith('mohw_')&&!/^[0-9]+$/.test(locator.sequence))return null;
      const rendition=series.startsWith('mohw_')?{kind:'mohw',...locator,sha256:origin.artifact_sha256,parser_version:'published-index'}:
        {kind:'hira',locator,sha256:origin.artifact_sha256,parser_version:'published-index'};
      const assigned=series==='mohw_benefit'&&['operative','deletion'].includes(member?.kind)&&member.proof?.some(
        proof=>proof.attachment_sha256===origin.artifact_sha256&&proof.attachment_ordinal===origin.attachment_ordinal&&proof.locator)
          ?fieldKeys(record).codes[0]:null;
      const ownCode=assigned&&codes.normalize(record.title.trimStart()).startsWith(assigned)?assigned:null;
      return {index,record,identity:{series,item_id,revision_id},locator,rendition,ledger:ledgerOf(record,member),ownCode,member};
    }));
    const words=new Set(lookupWords(request.query));
    for(const revision of revisions.filter(Boolean)){
      const {record,identity,locator,rendition,ledger,ownCode,member}=revision;
      trusted.inventory.push({...identity,ledger,role:ledger.partial?'observation':'operative',title:record.title,
        facets:facets({...record,coverageMember:member})});
      const fields={title:record.title,text:record.body??''};
      const authorisedFields=identity.series==='hira_onc'||identity.series==='hira_guideline'?['title']:['title','text'];
      const rowMatches=await Promise.all(authorisedFields.map(async field=>{
        const content=fields[field],sourceText=fieldKeys(record)[field];
        const exact=query&&sourceText.includes(query);
        const related=lexicalRank.has(identity.item_id)&&lookupWords(content).filter(word=>words.has(word))
            .sort((left,right)=>right.length-left.length||compareValues(left,right))[0];
        if(!exact&&!related)return null;
        const normalized=exact?query:related,normChars=[],offsets=[];
        for(const [index,char] of Array.from(content).entries()){
          for(const part of Array.from(norm(char))){
            normChars.push(part);
            offsets.push(index);
          }
        }
        const needle=Array.from(normalized);
        const startAt=normChars.findIndex((_,index)=>needle.every((char,i)=>char===normChars[index+i]));
        const contentChars=Array.from(content);
        const start=startAt<0?0:offsets[startAt],end=startAt<0?contentChars.length:offsets[startAt+needle.length-1]+1;
        const [use,destination]=spec.checker_tables.field_use[field];
        const grant={source:identity.series,edition:identity.revision_id,artifact_sha256:rendition.sha256,
          locator,field,role:field==='title'?'title':'body',use,destination,transform:field==='title'?'label':'excerpt'};
        const span={revision_id:identity.revision_id,rendition,field,start,end,
          field_sha256:await digest(content),quote_sha256:await digest(contentChars.slice(start,end).join(''))};
        const match={...identity,matched_on:{field,span},required_exact:Boolean(exact),grant_ref:await digest(canonical(grant))};
        if(!exact)match.source='lexical';
        return {match,grant};
      }));
      for(const row of rowMatches.filter(Boolean)){
        trusted.matches.push(row.match);
        trusted.grants.push(row.grant);
      }
      if(ownCode&&codes.has(request.query,ownCode)){
        const assignment_locator={item:ownCode,assignment:locator};
        const grant={source:identity.series,edition:identity.revision_id,artifact_sha256:rendition.sha256,locator,
          field:'code',role:'assignment',use:'exact_route',destination:'result_row',transform:'label'};
        trusted.assignments.push({...identity,code:ownCode,locator:assignment_locator,rendition});
        trusted.matches.push({...identity,required_exact:true,matched_on:{code:ownCode,assignment_locator},
          grant_ref:await digest(canonical(grant))});
        trusted.grants.push(grant);
      }
      if(rowMatches.some(Boolean))trusted.renditions.push({revision_id:identity.revision_id,rendition,fields});
    }
    trusted.matches.sort((a,b)=>(lexicalRank.get(a.item_id)??lexical.length)-(lexicalRank.get(b.item_id)??lexical.length));
    const candidates=await responseDirectEvidence(request,trusted,spec,grammar,digest);
    const response=datedResponse(request,{...trusted,candidates},spec,dates);
    return {response,editions:revisions.filter(Boolean).map(({identity,index})=>({...identity,index}))};
  }
  function editionFacts(evidence,spec,day,dates){
    const order=spec.work_winner.edition_order,work=row=>JSON.stringify([row.series,row.item_id]),winners=new Map();
    evidence.inventory=evidence.inventory.map(({member:value,...row})=>{
      const state=row.state,latest=value&&dates.proven(value,day);
      const future=Boolean(value?.valid_from&&day<value.valid_from&&!value.earlier_unknown);
      const ended=value?.valid_to&&value.valid_to<=day||value?.intervals?.some(
        span=>span.length>2&&span[0]<=day&&(!span[1]||day<span[1]));
      const active=state==='시행 중'||(!future&&!ended&&latest?.state==='시행 중');
      if(value&&row.role==='operative'){
        const start=Number(value.valid_from??0);
        const category=state==='시행 중'?'in_force':active?'unknown_proven_in_force':
          start<=Number(day)?'latest_started':'earliest_future';
        const rank=[order.indexOf(category),category==='earliest_future'?start:-start,row.revision_id];
        const previous=winners.get(work(row));
        if(!previous||compareKeys(rank,previous.rank)<0)winners.set(work(row),{rank,revision:row.revision_id});
      }
      return {...row,validFrom:value?.valid_from,ledgerStart:row.ledger.valid_from,isFuture:future,inForceOrProven:active};
    });
    evidence.operative=row=>winners.get(work(row))?.revision===row.revision_id;
    return evidence;
  }
  function datedResponse(request,trusted,spec,dates){
    const evidence=editionFacts(responseInventory(request,trusted,spec,dates),spec,request.date,dates);
    const day=request.date;
    const order=key=>spec.within_tier.find(entry=>entry.key===key)?.order;
    const tierOrder=spec.tiers.map(tier=>tier.id),stateOrder=order('state'),seriesOrder=order('series');
    const work=row=>JSON.stringify([row.series,row.item_id]);
    const revision=row=>JSON.stringify([row.series,row.item_id,row.revision_id]);
    const inventory=new Map(evidence.inventory.map(row=>[revision(row),row]));
    const address=row=>({criterion:{series:row.series,item_id:row.item_id},revision_id:row.revision_id});
    const filters=request.filters;
    const approved=trusted.candidates.filter(row=>{
      const edition=inventory.get(revision(row));
      if(!edition||!evidence.operative(edition)||!spec.discovery.sources_by_mode[request.mode].includes(row.source??'lexical'))return false;
      if(filters.series?.length&&!filters.series.includes(row.series)||filters.kinds?.length&&!filters.kinds.includes(edition.work_kind))return false;
      if(filters.state?.length&&!filters.state.includes(edition.state))return false;
      if(spec.filters.facets.some(name=>name in filters&&filters[name]!==spec.filters.all_values[name]&&
        filters[name]!==edition.facets?.[name]))return false;
      return row.source==='semantic'?edition.inForceOrProven:!row.source||!edition.isFuture;
    });
    const selected=new Map();
    for(const row of approved){
      if(!row.answerProof||!row.tiers.length||!['lexical',undefined,null].includes(row.source))continue;
      const key=work(row),before=selected.get(key),tier=tierOrder.find(name=>row.tiers.includes(name));
      if(!tier)continue;
      const rank=[tierOrder.indexOf(tier),...row.witnessOrder];
      const required=row.required||row.tiers.some(name=>name==='code'||name==='title_alias')||before?.required;
      if(!before||compareKeys(rank,before.rank)<0)selected.set(key,{row,tier,rank,required});
      else before.required=required;
    }
    const displayed=new Map(),ranked=[];
    for(const [key,{row,tier,required}] of selected){
      if(!required)continue;
      const edition=inventory.get(revision(row)),state=edition.state;
      const kinds=spec.tiers.find(entry=>entry.id===tier).match_order;
      const kind=row.matchKind??(tier==='phrase'&&row.answerProof.matched_on.field!=='title'&&
          !row.answerProof.matched_on.alias_id?'other_field':kinds[0]);
      const rank=[tierOrder.indexOf(tier),kinds.length?kinds.indexOf(kind):0,stateOrder.indexOf(state),
        -Number(edition.validFrom??0),seriesOrder.indexOf(row.series),row.item_id];
      const answer={...address(row),tier,state,label:edition.label,proof:row.answerProof};
      if(row.navigation)answer.navigation=row.navigation;
      if(edition.representative_of)answer.representative_of=edition.representative_of;
      ranked.push([rank,answer]);
    }
    const answers=ranked.sort((a,b)=>compareKeys(a[0],b[0])).map(([,answer])=>answer);
    for(const answer of answers)displayed.set(work(answer.criterion),answer.revision_id);
    const discovery=[];
    const discoveryRules=spec.discovery;
    for(const source of discoveryRules.sources_by_mode[request.mode]){
      let remaining=source==='graph'?discoveryRules.graph.cap:discoveryRules.cap;
      for(const row of approved){
        if(discovery.length>=discoveryRules.cap||remaining===0)break;
        const key=work(row);
        if(displayed.has(key)||(row.source??'lexical')!==source||!row.discoveryProof||inventory.get(revision(row)).isFuture)continue;
        if(row.seed&&!answers.some(answer=>revision({...answer.criterion,revision_id:answer.revision_id})===revision(row.seed)))continue;
        displayed.set(key,row.revision_id);
        discovery.push({...address(row),source,proof:row.discoveryProof});
        remaining--;
      }
    }
    const context_editions=[];
    const labels=spec.labels.context_editions;
    for(const [key,chosen] of displayed){
      const versions=evidence.inventory.filter(row=>work(row)===key);
      const focus=versions.find(row=>row.revision_id===chosen)?.ledgerStart??day;
      for(const row of versions){
        if(row.revision_id===chosen)continue;
        const role=row.role==='replaced'?'replaced':(row.ledgerStart??day)>focus?'future':'prior';
        context_editions.push({...address(row),label:labels[role]});
      }
    }
    const empty=responseEmptyState(evidence);
    const state=displayed.size?'answered':empty.state;
    const response={record:'response',request,state,answers,discovery,context_editions,
      uncovered_feeds:empty.uncovered_feeds,spec_version:spec.version};
    if(!displayed.size&&empty.reason)response.reason=empty.reason;
    response.sections=spec.sections.order.filter(name=>response[name].length);
    return response;
  }
  return {datedResponse,responseDirectEvidence,responseFromPublished};
}
module.exports=createFullResponse;
