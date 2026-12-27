let revisionId=0;
const revisionKey=record=>JSON.stringify([record.key,record.sequence,record.effective_date,record.coverage_ordinal]);
const criterionParts=new WeakMap();
const baseCriteria=new WeakMap();
const careStates=new WeakMap();
const datedBadges=new WeakMap();
function officialHiraUrl(url){
  if(typeof url!=='string'||/[\\\x00-\x20\x7f]/.test(url)||!/^https:\/\/[a-z.]+(?::[0-9]*)?(?:[/?#]|$)/i.test(url))return '';
  try{
    const parsed=new URL(url);
    if(parsed.protocol==='https:'&&!parsed.port&&!parsed.username&&!parsed.password&&
      ['www.hira.or.kr','repository.hira.or.kr'].includes(parsed.hostname))return parsed.href;
  }catch(error){
    if(!(error instanceof TypeError))throw error;
  }
  return '';
}
function criterionPath(record){
  if(record.page_path)return record.page_path;
  const slug=record.key.normalize('NFKC').replaceAll('[','').replaceAll(']','-').toLowerCase()
    .replace(/[^0-9a-z가-힣]+/g,'-').replace(/^-|-$/g,'').slice(0,80).replace(/-$/,'');
  return `criteria/${encodeURIComponent(slug||'criteria')}.html`;
}
// The same sentences as contracts/site_series.py stay_line.
function stayLine(stay){
  const notice=`고시 제${stay.notice_no}호`,day=dateLabel(stay.from);
  if(stay.state==='lifted')return `${day}부터 집행정지되었다가 ${dateLabel(stay.until)} 해제되어 다시 적용됨`;
  if(stay.state==='delayed')return `${notice}가 ${day}부터 집행정지되었다가 ${dateLabel(stay.until)}부터 적용됨`;
  const effect=stay.effect?` (${stay.effect})`:'';
  const lasting=stay.checked?`. ${dateLabel(stay.checked)}까지 해제 안내 없음`:'';
  return stay.state==='stayed'?`${notice} 중 이 기준이 집행정지되어 ${day}부터 적용되지 않음${effect}${lasting}`
    :`${notice}의 변경이 집행정지(${day} 결정)되어 변경 전 기준이 적용됨${effect}${lasting}`;
}
// A criterion in force shows its own text: whole when it is short, otherwise from the start.
// The first answer shows enough to read its conditions, line by line; the others show what they are about.
const WHOLE_TEXT=280,TEXT_START=120,FIRST_TEXT=420;
function textStart({body,table_views:tables},first){
  // The first answer stops before a table, which reads as loose words here.
  const lead=tables?.length?body.slice(0,tables[0][0]).replace(/(?:\s*(?:\[표\]|-\s*아\s*래\s*-))+\s*$/,'').trim():body;
  if(!first||!lead)return Array.from(body.replace(/\s+/g,' ').trim()).slice(0,TEXT_START).join('').replace(/\s+\S*$/,'')+' …';
  const lines=lead.split('\n').map(line=>line.replace(/\s+/g,' ').trim()).filter(Boolean).join('\n');
  const letters=Array.from(lines);
  return (letters.length>FIRST_TEXT?letters.slice(0,FIRST_TEXT).join('').replace(/\s+\S*$/,''):lines)+' …';
}
// The same rule as TEXT_GAP in contracts/site_series.py: the published text leaves a part out.
const TEXT_GAP=/[생중후]\s*략\s*[>)〉》\]]|이하\s*생략|현행과\s*(?:같음|동일)|(?:- 다\s*음 -|다음과 같이 산정함\.|다음과 같은 경우에 (?:시행 시 )?요양급여(?:로 인정)?함\.)\s*$/;
const textGapNote=()=>el('p','이 본문에는 빠진 부분이 있습니다. 이전 개정이나 고시 원문에서 확인하세요.','meta');
function revisionNode(record,latest,primary=false,recent=null,withText=false,first=false){
  const hira=Boolean(record.hira_url);
  if(record.table_views?.length)loadTableTools().catch(()=>{});
  const revision=el('div',undefined,primary?'criterion-revision is-primary':'criterion-revision');
  Object.assign(revision.dataset,{memberId:record.sequence,targetId:record.key,edition:record.notice_number,
    effective:record.effective_date,linkOnly:String(Boolean(record.link_only)),memberTitle:record.title});
  const head=el('h4',undefined,'revision');
  const badges=el('span',undefined,'revision-badges');
  const kindDated=!hira&&record.effective_date&&DATED_KINDS.has(record.action);
  if(!kindDated&&record.action&&(!hira||!record.series&&record.action!=='기준'))badges.append(badge(actionLabel(record.action),record.action));
  const member=careDateMember(record);
  const steps=(record.notice_history||[]).filter(step=>['최초 수록','문구 시행','전부개정 문구 시행','변경','삭제'].includes(step.kind))
    .map(({effective_date,notice,url,kind})=>({effective_date,notice,url,...(kind==='삭제'?{kind}:{})}));
  let state;
  if(member){
    state=el('span',undefined,'coverage-state');
    Object.assign(state.dataset,{coverageState:'',kind:member.kind,start:member.valid_from||'',
      end:member.valid_to||'',knownFrom:member.known_from||'',unverified:member.unverified_from||'',
      checked:member.proof.reduce((latest,item)=>item.checked_through>latest?item.checked_through:latest,''),conflicts:JSON.stringify(member.conflicts||[]),
      intervals:JSON.stringify(member.intervals||[])});
    if(member.earlier_unknown)state.dataset.earlierUnknown='true';
    if(member.kind==='operative'&&steps.length&&record.notice_url){
      state.dataset.steps=JSON.stringify(steps);state.dataset.noticeLabel=record.notice_label||'공고';
      revision.dataset.noticeScope='';
    }
    if(member.kind==='snapshot')state.dataset.points=member.proof.map(item=>item.checked_through).join(',');
    if(responsePin)datedBadges.set(state,record);
    coverageDates.paintState(state);
    badges.append(state);
  }
  if(!member&&responsePin){
    const status=el('span',undefined,'coverage-state');
    status.dataset.coverageState='';
    datedBadges.set(status,record);
    if(coverageDates)coverageDates.paintState(status);
    else{const {state,label}=datedEntry(record,'');status.textContent=label;status.dataset.status=state}
    badges.append(status);
  }
  else if(filterHost&&!member){
    const status=el('span','해당일 확인 불가','coverage-state');
    badges.append(status);
  }
  if(filterHost&&primary){
    const member=record.coverageMember;
    const dated=member?.valid_from&&member.kind!=='snapshot'?{...record,effective_date:member.valid_from}:record;
    head.append(el('span',revisionDateText(dated),'criterion-care-date'));
  }
  else head.append(versionHeader(record),' ',badges);
  if(state?.dataset.steps){
    const dates=head.querySelectorAll('.criterion-care-date,.revision-date');
    if(dates[0])dates[0].dataset.noticeRole='date';
    if(dates[1])dates[1].dataset.noticeRole='notice';
  }
  if(recent)head.append(el('span',`${recent.series?"최근 기록":"최근 개정"} ${criterionRevisionDate(recent)}`,'recent-revision'));
  head.id=`revision-${++revisionId}`;head.tabIndex=-1;
  const source=el('p',undefined,'meta revision-source');
  let currentNote=null,proofLink;
  if(hira){
    let label=record.attribution?.credit||'건강보험심사평가원 보험인정기준';
    // The regimen changed after the booklet was made, so the notice prints its conditions, not the booklet.
    const olderBook=record.series==='hira_onc'&&record.link_only&&record.notice_url&&record.baseline_date&&record.effective_date>record.baseline_date;
    if(record.book_pages){
      const [first,last]=record.book_pages;
      label=`${record.link_only&&!olderBook?(record.series==='hira_onc'?'급여 조건: ':'본문: '):''}심평원 책자 ${first===last?first:`${first}~${last}`}쪽 (${olderBook?dateLabel(record.baseline_date)+' 기준 ':''}PDF)`;
    }
    const board=record.notice_url&&officialHiraUrl(record.notice_url);
    if(board){
      const link=el('a',`${olderBook?'급여 조건: ':''}${criterionNoticeHeading(record)} 원문 (심평원 게시판)`);
      link.href=board;link.target='_blank';link.rel='noopener';source.append(link);
      proofLink=link;
      if(state?.dataset.steps)link.dataset.noticeRole='link';
      if(record.book_pages)source.append(' ');
    }
    const url=board&&!record.book_pages?'':officialHiraUrl(record.hira_url);
    const shown=filterHost&&primary&&!record.series?label.replace(/^건강보험심사평가원 보험인정기준 · /,''):label;
    if(url){
      const link=el('a',shown);
      if(shown!==label)link.setAttribute('aria-label',label);
      link.href=url;link.target='_blank';link.rel='noopener';source.append(link);
      proofLink??=link;
    }else if(!board)source.append(shown);
  }else{
    const original=record.series?'보건복지부 보험급여 고시 원문':'보건복지부 고시 원문';
    const link=noticeLink(record.sequence,filterHost&&primary?(criterionNoticeHeading(record)||'').replace(/^고시 /,'')||original:original);
    if(record.source_url)link.href=record.source_url;
    source.append(link);
    proofLink=link;
    const newest=newestNotices?.[record.series||''];
    if(member&&newest&&String(record.sequence).split(':')[0]!==newest){
      revision.dataset.currentScope='';
      currentNote=el('span',undefined,'notice-current');currentNote.dataset.noticeCurrent='';currentNote.hidden=true;
    }
  }
  if(proofLink&&member?.proof?.length)proofLink.dataset.proof=JSON.stringify(member.proof);
  const credit=el('p',undefined,'meta hira-credit');
  if(record.series&&record.attribution){
    const link=el('a',record.attribution.credit),url=officialHiraUrl(record.attribution.url);
    if(url)link.href=url;
    credit.append(link,record.attribution.terms?` ${record.attribution.terms}`:'');
  }
  const summary=el('summary');
  const openLabel=filterHost&&primary?'기준 본문 보기':record.book_pages?'수록 본문 보기':
    primary?(latest?'최신 기준 본문 보기':'일치 개정 본문 보기'):'기준 본문 펼치기';
  summary.append(el('span',openLabel,'show-body'),el('span','기준 본문 접기','hide-body'));
  if(filterHost&&primary){
    const {area,cancer,line}=criterionFacets(record);
    const row=el('div',undefined,'criterion-facts');
    const regimen=[cancer,line].filter(Boolean).join(' ');
    if(regimen)revision.append(el('p',regimen,'criterion-regimen'));
    row.append(badges,head);
    if(record.end_unknown&&!stands(record))row.append(el('span','종료일 미확인','criterion-end'));
    if(!regimen)row.append(el('span',area||'영역 미확인','criterion-area'));
    row.append(el('span',sourceName(record),'criterion-source'),source);
    revision.append(row);
  }else revision.append(head,source);
  if(currentNote){source.append(currentNote);coverageDates?.paintState(state);}
  let attachment;
  if(record.attachment_name){
    const locator=record.source_locator.comparison||record.source_locator;
    const position=[`첨부 ${record.attachment_ordinal}번`,record.attachment_name];
    if('table' in locator)position.push(`표 ${locator.table}`);
    if(locator.rows?.length){
      const [first,last]=locator.rows;
      position.push(`행 ${first===last?first:`${first}~${last}`}`);
    }
    attachment=facts(position,'meta attachment');
    if(!filterHost||!primary)revision.append(attachment);
  }
  const evidence=[
    record.stay?stayLine(record.stay):'',
    record.enacted_by?`고시 제${record.enacted_by}호로 정한 내용을 제${record.notice_number}호 전문에서 확인`:'',
    record.notice_issued?`고시 발령일 ${dateLabel(record.notice_issued)}, ${dateLabel(record.effective_date)}부터 소급 적용`:'',
    record.valid_to?`${dateLabel(record.valid_to)} 종료 (해당일 제외)`:'',
    record.end_unknown&&!(filterHost&&primary)?'종료일 미확인':'',
    record.unverified_from?`${dateLabel(record.unverified_from)} 이후 적용 미확인`:'',
    record.partial?'본문 일부만 확인':'',
    record.date_note||'',
  ].filter(Boolean);
  if(record.stay){
    const link=el('a','복지부 집행정지 안내');link.href=record.stay.url;link.target='_blank';link.rel='noopener';
    evidence.splice(1,0,link);
  }
  if(evidence.length)revision.append(facts(evidence));
  if(record.addendum){
    const articles=el('details',undefined,'catalog addendum');
    articles.append(el('summary','함께 적용되는 부칙: '+record.addendum.map(article=>article.slice(0,article.indexOf(')')+1)).join(', ')),
      ...record.addendum.map(article=>el('p',article)));
    revision.append(articles);
  }
  // The page a card opens has the notices one by one; here they explain why a regimen no longer runs.
  if(record.notice_history?.length&&!(filterHost&&primary&&stands(record))){
    const steps=el('ul');
    for(const step of record.notice_history){
      const item=el('li',`${dateLabel(step.effective_date)} ${step.kind}, 공고 제${step.notice}호`+
        (step.disposition?`, ${step.disposition}`:''));
      if(step.successor_title){
        const next=data.criteria.latest.get(step.successor),path=next&&criterionPath(next);
        const name=path?el('a',step.successor_title):document.createTextNode(step.successor_title);
        if(path){name.href=path;name.dataset.coverageLink='';coverageDates?.carry?.(name);}
        item.append(' (대체 요법: ',name,step.successor_scope?`, ${step.successor_scope})`:')');
      }
      item.append(' ');
      const stepUrl=officialHiraUrl(step.url);
      if(stepUrl){const link=el('a','게시판');link.href=stepUrl;link.target='_blank';link.rel='noopener';item.append(link);}
      steps.append(item);
    }
    const history=el('details',undefined,'catalog notice-history');
    history.append(el('summary',`공고별 이력 ${record.notice_history.length}건`),steps);
    revision.append(history);
  }
  if(state?.dataset.steps)coverageDates.paintState(state);
  const pin=data.coverage.reviewedClaims;
  if(pin?.revisions.includes(member?.revision_id)&&careState(record)==='시행 중'){
    const loadRenderer=reviewedClaimLoader(pin.sha256);
    revision.append(reviewedClaimDisclosure(async content=>{
      const {renderClaims}=await loadRenderer();
      await renderClaims(content,member,pin,loadPinned,el,pinnedTargetLink);
    }));
  }
  if(record.link_only){if(filterHost&&primary&&attachment)revision.append(attachment);return revision;}
  const text=withText&&stands(record)?Array.from((record.body||'').replace(/\s+/g,' ').trim()):[];
  if(text.length){
    const partly=record.partial||record.truncated,gap=TEXT_GAP.test(record.body);
    revision.dataset.text='';
    if(text.length<=WHOLE_TEXT&&!partly){
      const shown=el('div',undefined,'criterion-text');
      shown.append(noticeBody(record).body);
      if(gap)shown.append(textGapNote());
      revision.append(shown);
      if(record.series&&record.attribution)revision.append(credit);
      return revision;
    }
    summary.prepend(el('span',textStart(record,first),first?'text-start is-first':'text-start'));
    if(!partly&&!gap)summary.children[1].textContent='본문 전체 보기';
  }
  if(record.series&&record.attribution)revision.append(credit);
  revision.append(lazyDetails(summary,details=>{
    const {body,hasSections}=noticeBody(record);
    details.append(body);
    if(TEXT_GAP.test(record.body))details.append(textGapNote());
    if(filterHost&&primary){
      if(attachment)details.append(attachment);
      const classification=record.classDisplay||record.class_header;
      if(classification)details.append(el('p',classification,'meta'));
    }
    if(primary&&/허가사항|허가\s*범위/.test(record.body)){
      whenCardLinks(()=>{
        const label=details.closest?.('article')?.querySelector('.permit-label');
        if(!label)return;
        const button=el('button','식약처 허가사항 보기','more');
        button.type='button';
        button.addEventListener('click',()=>{label.open=true;label.firstElementChild.focus()});
        body.after(button);
      });
    }
    if(hasSections||Array.from(record.body).length>=600)details.append(jump('시행일·원문 링크로 돌아가기',head.id));
  },'rev'));
  return revision;
}
// The card shows one edition, and what was typed stands only in another one.
function matchEditionLabel(record,shown){
  const member=record.coverageMember;
  const start=member?.valid_from||record.effective_date;
  const end=member?.valid_to||record.valid_to;
  const when=[start&&dateLabel(start)+' 시행',end?dateLabel(end)+' 종료':careState(record)].filter(Boolean).join(', ');
  const other=record.effective_date<shown.effective_date?'이전':record.effective_date>shown.effective_date?'이후':'다른';
  return `입력한 말은 ${other} 개정에 나옵니다${when&&` (${when})`}`;
}
function criterionNode(items,first=false){
  const article=el('article',undefined,'criterion'),newest=items[0],latest=data.criteria.latest.get(newest.key);
  Object.assign(article.dataset,{tier:items.tier,targetId:newest.key,
    representative:(items.representative||newest).sequence,matched:(items.matched||newest).sequence});
  const heading=el('h3'),title=el('a');
  title.href=criterionPath(newest);heading.append(title);
  if(coveragePin){
    title.dataset.coverageLink='';
    coverageDates?.carry?.(title);
  }
  const parts=newest.title.split(/(?<=[+/,])(?=\S)/u);
  for(const [index,part] of parts.entries()){
    if(index)title.append(el('wbr'));
    title.append(part);
  }
  const tierLabel=TIER_LABELS[items.tier]||(items.tier==='related'?'관련 기준':
    items.matchType==='본문에서 코드 언급'||items.matchType==='기준명·코드 근거 연결'?items.matchType:
    items.matchType==='본문 문구 일치'?'본문에서 언급':'');
  const historicalMatch=items.matched&&items.matched!==newest;
  if(tierLabel&&!historicalMatch)title.append(' ',el('span',tierLabel,'match-tier'));
  article.append(heading);
  const partsByRevision=new Map();
  const drawRevision=(record,primary=false)=>{
    const revision=revisionNode(record,primary&&latest===record,primary,primary&&latest!==record?latest:null,
      filterHost&&primary&&items.tier!=='semantic',first);
    if(record===items.matched&&record!==newest){
      const link=revision.querySelector('.revision-source > a');
      const evidence=el('p',matchEditionLabel(record,newest),'meta edition-match');
      if(link)evidence.append(' ',link.cloneNode(true));
      revision.prepend(evidence);
    }
    partsByRevision.set(revisionKey(record),revision);
    return revision;
  };
  article.append(drawRevision(newest,true));
  const day=coverageDates?.current?.();
  if(items.matchType&&items.tier!=='semantic'){
    article.dataset.matchType=items.matchType;
    const label=historicalMatch?matchEditionLabel(items.matched,newest):items.matchType;
    const labelled=tierLabel&&!historicalMatch&&items.tier!=='related';
    // The heading above already shows a title match, and the line below it the cancer.
    const obvious=!historicalMatch&&['제목 문구 일치','암종 일치',SearchCore.TITLE_WORDS].includes(items.matchType);
    const evidence=el('p',labelled||obvious?'':label,'meta evidence-summary');
    if(historicalMatch){
      const source=items.matched.source_url||(!items.matched.hira_url&&noticeLink(items.matched.sequence).href);
      if(source)evidence.append(' ',pinnedTargetLink('그 개정 원문',source));
    }
    if(evidence.textContent)article.append(evidence);
    if(items.matchType.includes('본문')&&!items.matched.link_only){
      const {terms:[query],typed}=criteriaMeaning([view?.query||'']);
      const snippet=documentMatch(items.matched,[query,typed].filter(Boolean),items.words),start=historicalMatch?null:article.querySelector('.text-start');
      // A card that shows the whole text already shows the words; one that shows the start shows them in its place.
      if(snippet&&start)start.replaceChildren(...snippet.childNodes);
      else if(snippet&&(historicalMatch||!article.querySelector('.criterion-text')))article.append(snippet);
    }
    const route=view?.routeEvidence?.get(items.matched.sequence.split(':').at(-1));
    const location=route?.locator?.find(proof=>proof.locator)?.locator;
    if(location&&items.matchType.includes('코드')&&route.path){
      const cell=location.new||location.comparison||location;
      const positions=[route.notice&&`제${route.notice}호`,cell.table!==undefined&&`표 ${cell.table}`,
        cell.rows?.length&&`행 ${[...new Set(cell.rows)].join('–')}`].filter(Boolean).join(' ');
      const locator=el('p',undefined,'meta');
      locator.append(pinnedTargetLink('코드 연결 근거'+(positions&&': '+positions),route.path));
      article.append(locator);
    }
  }
  const meta=[];
  if(newest.series_label&&!filterHost)meta.push(newest.series_label);
  if(!filterHost){
    if(newest.classDisplay)meta.push(newest.classDisplay);
    else if(distinctClassHeader(newest))meta.push(newest.class_header);
  }
  const revisionCount=data.criteria.revisionsOf.get(newest.key)||items.length;
  if(!filterHost&&!newest.book_pages)meta.push(newest.hira_url&&revisionCount===1?'기준 1건 수록':`개정 이력 ${revisionCount.toLocaleString()}건`);
  if(meta.length)article.append(facts(meta));
  if(newest.aliases&&!newest.book_pages){
    const[ingredient,brands]=newest.aliases.split('\n');
    const names=facts([`식약처 허가 성분명: ${ingredient}`,brands&&`허가 품목: ${brands} 등`],'meta names');
    // Found by one of these names, the card says so before its text.
    if(items.matchType?.startsWith('다른 이름'))heading.after(names);
    else article.append(names);
  }
  let earlier=null;
  if(items.length>1){
    const older=items.slice(1);
    const label=latest&&newest!==latest?'다른 개정':'이전 개정';
    earlier=lazyDetails(el('summary',`${label} ${older.length.toLocaleString()}건`),details=>{
      for(const record of older){
        const revision=drawRevision(record);
        if(!matchesFilters(criterionFacets(record)))revision.prepend(el('p','선택한 필터 밖의 자료','meta'));
        details.append(revision);
      }
    },'older');
    article.append(earlier);
  }
  if(typeof appendPermitLabel==='function')appendPermitLabel(article,newest);
  criterionParts.set(article,{items,first,tier:items.tier,latest,heading,earlier,partsByRevision,day});
  return article;
}
function careDateMember(record){
  return record.series==='hira_onc'?CoverageDate.noticeMember(record):record.coverageMember;
}
function activeOnCareDate(record){
  return careState(record)==='시행 중';
}
function careState(record){
  const day=coverageDates?.current?.();
  if(responsePin&&datedStatus()==='ready')return datedState(record,day);
  return memberCareState(record,day);
}
// After the last check a criterion counts by what was known then, read from the same check dates as its badge. The CLI does the same.
function standing(record){
  const day=coverageDates?.current?.();
  if(responsePin&&datedStatus()==='ready'){
    const {state,stands}=datedEntry(record,day);
    return stands?'시행 중':state;
  }
  const member=careDateMember(record);
  return member&&CoverageDate.valid(day)&&CoverageDate.stands(member,day)?'시행 중':memberCareState(record,day);
}
const stands=record=>standing(record)==='시행 중';
function rankState(record){
  const state=standing(record);
  return responsePin&&state==='해당일 확인 불가'?memberCareState(record,coverageDates?.current?.()):state;
}
function memberCareState(record,day){
  const cached=careStates.get(record);
  if(cached&&cached.day===day)return cached.state;
  const member=careDateMember(record);
  const state=member&&CoverageDate.valid(day)?CoverageDate.state(member,day):'해당일 확인 불가';
  careStates.set(record,{day,state});
  return state;
}
function dateFiltered(record){
  return !coverageDates?.inForceOnly?.()||stands(record);
}
function effectiveSearchTerms(terms){
  return terms.map(phrase=>{
    const parsed=SearchCore.parseQuery(phrase);
    if(parsed.literal===ownedQuery&&Object.values(ownedFilters).includes(parsed.literal))return '';
    const products=data.hiraProducts.value;
    if(products?.drugs&&products.literal===parsed.literal)return SearchCore.withIngredients(everydayWords,parsed.literal,products.drugs);
    return criteriaPhrase(parsed.literal,officialNames(parsed.literal),data.lookup.value,everydayWords);
  }).filter(Boolean);
}
// Documents match only the typed spacing, so a joined word is looked for joined as well.
function documentWords(terms){
  const effective=effectiveSearchTerms(terms),joined=effective.map(phrase=>phrase.replaceAll(' ',''));
  return [...new Set([...effective,...terms.map(phrase=>SearchCore.parseQuery(phrase).literal).filter(phrase=>joined.includes(phrase.replaceAll(' ','')))])];
}
function searchMeaning(terms){
  const effective=effectiveSearchTerms(terms),brand=brandQuery(data.hiraProducts.value,productNamed(terms[0]||''));
  const typed=SearchCore.typedName(SearchCore.parseQuery(terms[0]||'').literal,data.hiraProducts.value?.aliases||{},data.lookup.value,everydayWords,writtenWords);
  // A criterion for the drug itself writes the name that was typed, and may not say the ingredient: 갑상선암 타이로젠.
  const products=data.hiraProducts.value,named=products?.drugs&&products.literal===SearchCore.parseQuery(terms[0]||'').literal?products:null;
  const spoken=named?[...named.drugs.keys()].join(' '):typed,reading=named?named.literal:typed;
  return {terms:effective,brand,typed,spoken,reading,key:JSON.stringify([effective,brand?.[0]??null,typed,spoken])};
}
const criteriaMeaning=terms=>data.criteria.partial?data.criteria.meaning:searchMeaning(terms);
let lexicalMatch;
function filteredCriteria(terms){
  const dated=datedCriteria();
  if(dated!==null)return dated;
  return settleDatedCriteria(rankedCriteria(terms));
}
function matchingRecords(effective,brand,typed){
  const korean=effective.map(term=>/^[가-힣 ]+$/.test(term));
  return (data.criteria.rows||[]).filter(record=>effective.some((term,index)=>
    record.searchFields.some(field=>SearchCore.textIn(field,term))||[1,2,10].some(at=>SearchCore.proseIn(record.searchFields[at],term))||
    record.nameFields.some((field,at)=>SearchCore.proseIn(field,term)||
      korean[index]&&SearchCore.spacedIn(field,term,record.compactNames[at])))
    ||brand&&titleNamesBrand(record.title,brand[0])||SearchCore.writesName(record,typed,writtenWords));
}
function rankedCriteria(terms){
  const {terms:effective,brand,typed,spoken,reading,key}=criteriaMeaning(terms);
  const rows=data.criteria.rows;
  if(!lexicalMatch||lexicalMatch.rows!==rows||lexicalMatch.key!==key){
    const matches=matchingRecords(effective,brand,typed);
    const facetOnly=!effective.length&&terms.length>0;
    lexicalMatch={rows,key,matches:facetOnly?rows||[]:matches};
  }
  const records=lexicalMatch.matches;
  let candidates=criteriaCandidates(effective,spoken);
  if(coveragePin&&CoverageDate.valid(coverageDates?.current?.())){
    const parsed=SearchCore.parseQuery(terms[0]||'');
    const qualifies=record=>dateFiltered(record)&&matchesFilters(criterionFacets(record))&&
      Object.entries(parsed.filters).every(([key,value])=>filterMatches(criterionFacets(record),key,value));
    const assignments=view?.assignmentDay===coverageDates.current()?view.assignments:new Map();
    const navigational=view?.assignmentDay===coverageDates.current()?view.navigational:new Map();
    // Under a filter a criterion that writes the words is the answer.
    const asked=view?.query===terms.join(' '),filtered=Object.keys(activeFilters).length||Object.keys(parsed.filters).length;
    const places=!asked||!view.found?null:!filtered?view.places||null:records.some(qualifies)?new Map():
      foundAmong(view,new Set((rows||[]).filter(qualifies).map(({key})=>key)));
    if(responsePin&&datedStatus()==='ready'&&!records.length&&!brand&&!assignments.size&&!navigational.size)
      candidates=SearchCore.benefitCandidates(data.lookup.value,effective[0]||'',candidates,rows||[],standing);
    if(!brand&&!assignments.size&&!navigational.size&&
       !records.some(record=>qualifies(record)&&SearchCore.namedInForce(record,effective[0]||'',standing))){
      const held=records.some(qualifies),silent=held?null:data.lookup.value,shown=(rows||[]).filter(qualifies);
      const phrases=[effective[0]||'',reading].filter(Boolean);
      if(!held&&places?.size&&view.wordRules)candidates=SearchCore.nearCandidates(view.wordRules,places,data.criteria.partial?null:silent,phrases,candidates,shown,standing,everydayWords);
      else{
        candidates=SearchCore.titleCandidates(silent,effective[0]||'',candidates,shown,standing);
        candidates=SearchCore.textCandidates(silent,phrases,candidates,shown,standing);
      }
    }
    if(asked)candidates={...candidates,found:places?[...places.keys()]:view.found};
    const ranked=SearchCore.rankPublished(records,effective[0]||'',candidates,key=>data.criteria.byKey.get(key)||[],
      {brand,assignments,qualifies,code:codeKey(effective[0]||''),state:rankState,navigational,typed});
    // Until the finder answers, the rows it is about to replace are not shown.
    return slicePin&&view&&view.found===undefined&&!data.criteria.partial?ranked.filter(({tier})=>tier!=='semantic'):ranked;
  }
  const exactEditions=new Map();
  if(coverageDates?.inForceOnly?.()){
    const code=codeKey(effective[0]||'')||effective[0];
    for(const key of candidates.codes){
      const editions=criterionRecordsOf(key).filter(record=>record.cited_codes?.includes(code)&&stands(record));
      if(editions.length)exactEditions.set(key,editions);
    }
    candidates.codes=[...exactEditions.keys()];
  }
  const direct=records.filter(record=>dateFiltered(record)&&matchesFilters(criterionFacets(record))
    &&(!exactEditions.has(record.key)||exactEditions.get(record.key).includes(record)));
  for(const editions of exactEditions.values())for(const record of editions){
    if(!direct.includes(record))direct.push(record);
  }
  const groups=groupCriteria(direct,effective,candidates,key=>criterionRecordsOf(key).filter(dateFiltered),brand);
  if(coverageDates?.current?.())for(const items of groups){
    const active=items.findIndex(stands);
    if(active>0)items.unshift(items.splice(active,1)[0]);
  }
  return groups;
}
// Nothing holds the whole phrase: look up its words, brand names included, and offer the ones that find something.
async function countWord(word){
  const products=hiraProductPin?await hiraQuery(word).catch(()=>null):null;
  const term=criteriaPhrase(SearchCore.parseQuery(word).literal,products?.aliases||{},data.lookup.value,everydayWords);
  const related=lookupCandidates(data.lookup.value,[term],data.criteria.codes).relations.flatMap(key=>data.criteria.byKey.get(key)||[]);
  const found=[...matchingRecords([term],brandQuery(products,word),SearchCore.typedName(word,products?.aliases||{},data.lookup.value,everydayWords,writtenWords)),...related]
    .filter(record=>dateFiltered(record)&&matchesFilters(criterionFacets(record)));
  return [word,new Set(found.map(record=>record.key)).size];
}
function offeredWords(){
  if(!phasedSearch||criteriaWithheld()||!countsComplete()||criterionTotals(view.criteria).count||view.hiraRows?.length||view.products.matches?.length||
    view.stage4bCounts?.length)return [];
  const current=view,phrase=effectiveSearchTerms([current.query])[0]||'';
  const key=JSON.stringify([phrase,coverageDates?.inForceOnly?.()&&coverageDates.current(),activeFilters,data.lookup.state,activeDatedResponse?.state]);
  if(current.words?.key!==key){
    const words=current.words={key,found:[]};
    Promise.all(SearchCore.searchWords(data.lookup.value,phrase).map(countWord)).then(found=>{
      words.found=SearchCore.offeredWords(found,data.criteria.latest.size);
      if(view===current&&words.found.length)renderStatus();
    });
  }
  return current.words.found;
}
function wordsNode(found){
  const node=el('p','낱말로 찾기','examples words');
  const typed=q.value.normalize('NFKC');
  for(const [word,count] of found){
    const at=typed.toLowerCase().indexOf(word),label=at<0?word:typed.slice(at,at+word.length);
    const button=el('button',`${label} ${count.toLocaleString()}개`);
    button.type='button';
    button.addEventListener('click',event=>{
      // The count was made under a cancer type or treatment line typed in the query, so the search keeps it.
      ownedFilters=Object.fromEntries(Object.entries(activeFilters).filter(([key,value])=>manualFilters[key]!==value));
      q.value=label;ownedQuery=SearchCore.parseQuery(label).literal||SearchCore.parseQuery(label).query;
      commitInput();render();
      if(event.detail===0)q.focus();
    });
    node.append(button);
  }
  return node;
}
function countsComplete(){
  const lanes=phasedSearch&&view?searchLanes(view):{documents:true,products:true,oncology:false};
  const direct=view?.criteria.some(group=>group.tier!=='semantic');
  return data.criteria.state==='ready'&&!data.criteria.partial&&(!slicePin||view?.found!==undefined)&&(!lanes.documents||data.documents.state==='ready')&&lookupSettled()&&
    (lanes.oncology&&direct||hiraProductsSettled())&&(!lanes.products||['ready','short','none'].includes(view.products.state))&&
    (!coveragePin||data.coverage.state==='ready')&&(!phasedSearch||view.supporting);
}
function criterionTotals(groups){
  if(activeDatedResponse?.groups===groups&&activeDatedResponse.totals)return activeDatedResponse.totals;
  let count=0,current=0,earlier=false;
  for(const items of groups){
    if(items.tier==='semantic')continue;
    count++;
    if(items.some(stands))current++;
    if(items.some(record=>stands(record)&&!activeOnCareDate(record)))earlier=true;
  }
  return {count,similar:groups.length-count,current,earlier};
}
// ‘MRI’ 관련, when one word is all that the rows share.
const nearWord=groups=>groups[0]?.matchType?.startsWith('‘')?`${groups[0].matchType} `:'관련 ';
function criteriaCount(groups){
  const {count,similar,current,earlier}=criterionTotals(groups);
  if(filterHost&&groups.length&&!countsComplete())return '급여기준';
  const extra=similar?` · 유사 기준 ${similar.toLocaleString()}개`:'';
  // Rows below are close to what was typed, so the heading does not deny them.
  if(!count&&similar)return `${nearWord(groups)}급여기준 ${similar.toLocaleString()}개`;
  if(!count)return coveragePin&&data.coverage.state!=='ready'?'현재 검색 자료에서 일치하는 급여기준 없음':'일치하는 급여기준 없음';
  const active=current&&current<count?` (${earlier?'마지막 확인일 기준':'진료일에'} 시행 중 ${current.toLocaleString()}개)`:'';
  return `급여기준 ${count.toLocaleString()}개${active}${coveragePin&&data.coverage.state!=='ready'?' (현재 검색 자료)':''}${extra}`;
}
function similarNote(list){
  if(!list.note){
    list.note=el('div',undefined,'similar-note');
    const title=el('h3');title.id='similar-criteria';
    list.note.append(title,el('p',SIMILAR_NOTE,'meta'));
  }
  const count=view?.criteria.filter(items=>items.tier==='semantic').length||0;
  list.note.firstElementChild.textContent=`유사 기준 ${count.toLocaleString()}개`;
  list.note.firstElementChild.hidden=count===view?.criteria.length;
  return list.note;
}
function matchedProcedure(){
  if(!data.lookup.value?.procedureMap)return null;
  const literal=SearchCore.parseQuery(queryTerms()[0]||'').literal;
  const [key]=SearchCore.productQuery(literal);
  if(data.hiraProducts.value?.aliases?.[key])return null;
  return SearchCore.procedureName(literal,data.lookup.value);
}
// A criterion that prints a code itself is found by the code.
const officialNames=literal=>{
  const products=data.hiraProducts.value,code=codeKey(literal);
  return {...code&&!data.criteria.codes?.get(code)?.size&&!data.lookup.value?.codes[code]?SearchCore.codedNames(products):{},...products?.aliases};
};
// How the search read a name that the notices write differently.
function readingNote(){
  const pair=matchedProcedure();
  if(pair)return '고시 영문 행위명: '+pair[0]+' → '+pair[1];
  const literal=SearchCore.parseQuery(queryTerms()[0]||'').literal;
  const [name]=SearchCore.productQuery(literal),ingredient=officialNames(literal)[name];
  if(ingredient)return ingredient===name?'':`‘${literal}’ → 성분명 ‘${ingredient}’`;
  const [cancer,part]=SearchCore.cancerPart(everydayWords,literal);
  const drugs=[...data.hiraProducts.value?.drugs||[]].filter(([word,name])=>word!==name).map(([word,name])=>`‘${word}’ → 성분명 ‘${name}’`);
  return [...drugs,...[...SearchCore.everydayNames(everydayWords,literal),...SearchCore.chapterNames(literal)].map(([word,official])=>`‘${word}’ → 고시 용어 ‘${official}’`),
    ...part?[`공고에는 ${part} 구분이 없어 ${cancer} 기준을 모두 보입니다.`]:[]].join(', ');
}
function syncProcedureNote(section,heading){
  const text=readingNote();
  if(!text){section.procedureNote?.remove();section.procedureNote=null;return}
  const note=section.procedureNote??=el('p',undefined,'meta reading-note');
  if(note.textContent!==text)note.textContent=text;
  if(!note.parentElement)section.insertBefore(note,section.children[heading?1:0]||null);
}
// One drug can have dozens of regimens, and the reader knows the cancer: name each with its number, without changing the order.
const NARROW_FROM=8,NARROW_SHOWN=4;
function cancerCounts(groups){
  const counts=new Map();
  if(!filterHost||activeFilters.cancer||groups.length<NARROW_FROM)return [];
  for(const items of groups){
    const {cancer}=criterionFacets(items[0]);
    if(cancer&&items.tier!=='semantic')counts.set(cancer,(counts.get(cancer)||0)+1);
  }
  const last=([name])=>Number(name.startsWith('기타'));
  return counts.size>2?[...counts].sort((a,b)=>last(a)-last(b)||b[1]-a[1]||a[0].localeCompare(b[0],'ko')):[];
}
function syncNarrow(list,groups){
  const counts=cancerCounts(groups),key=JSON.stringify(counts);
  if(list.narrow?.dataset.key===key)return;
  list.narrow?.remove();list.narrow=null;
  if(!counts.length)return;
  const node=list.narrow=el('p','암종으로 좁히기','examples narrow');
  node.dataset.key=key;
  const add=([cancer,count])=>{
    const button=el('button',`${cancer} ${count}`);button.type='button';
    button.setAttribute('aria-label',`${cancer} ${count}개만 보기`);
    button.addEventListener('click',()=>{
      // Its own step in the browser history, so that Back undoes it.
      history.pushState(null,'',location.href);
      manualFilters.cancer=cancer;applyQuery(false);updateCriteria();
      list.heading.focus({preventScroll:true});
    });
    node.append(button);
    return button;
  };
  counts.slice(0,NARROW_SHOWN).forEach(add);
  const rest=counts.slice(NARROW_SHOWN);
  if(rest.length){
    const more=el('button',`암종 ${rest.length}개 더`);more.type='button';
    more.addEventListener('click',()=>{more.remove();rest.map(add)[0].focus()});
    node.append(more);
  }
}
function criteriaNode(groups){
  const section=el('section',undefined,'block criteria');section.id='sec-criteria';
  if(!groups.length){
    syncProcedureNote(section);
    const note=facts(['일치하는 급여기준 없음',officialDrugNoticeLink()]);
    section.append(note);
    return section;
  }
  const heading=el('h2',criteriaCount(groups));heading.tabIndex=-1;
  heading.setAttribute('aria-live','polite');
  section.append(heading);
  const more=el('button',undefined,'more');more.type='button';
  section.append(more);
  const list={section,heading,more,cards:new Map(),visible:CRITERIA_LIMIT};
  view.criteriaList=list;
  more.addEventListener('click',()=>{
    const first=view.criteria[list.visible]?.[0].key;
    list.visible+=CRITERIA_LIMIT;
    reconcileCriteria(list,view.criteria);
    const card=list.cards.get(first);
    if(card){card.tabIndex=-1;card.focus()}
  });
  reconcileCriteria(list,groups);
  return section;
}
function relativeFocus(node,ancestor){
  const path=[];
  while(node&&node!==ancestor){
    const parent=node.parentElement;
    if(!parent)return null;
    path.unshift(Array.from(parent.children).indexOf(node));
    node=parent;
  }
  return node===ancestor?path:null;
}
function restoreCriterion(previous,next,focused){
  const old=criterionParts.get(previous),current=criterionParts.get(next);
  const detailsOf=revision=>Array.from(revision.children).find(node=>node.className==='rev');
  if(old.earlier?.open&&current.earlier)revealDetails(current.earlier);
  let target=null;
  for(const [key,revision] of old.partsByRevision){
    const details=detailsOf(revision),path=relativeFocus(focused,revision);
    if(!details?.open&&!path)continue;
    if(!current.partsByRevision.has(key)&&current.earlier&&current.items.some(record=>revisionKey(record)===key)){
      revealDetails(current.earlier);
    }
    const replacement=current.partsByRevision.get(key);
    if(!replacement)continue;
    const nextDetails=detailsOf(replacement);
    if(details?.open&&nextDetails)revealDetails(nextDetails);
    if(path)target=path.reduce((node,index)=>node?.children[index],replacement)??replacement.firstElementChild;
  }
  if(target||!relativeFocus(focused,previous))return target;
  if(focused===old.earlier?.firstElementChild&&current.earlier)return current.earlier.firstElementChild;
  next.tabIndex=-1;
  return focused===old.heading.firstElementChild&&current.heading.firstElementChild
    ?current.heading.firstElementChild:next;
}
function reconcileCriteria(list,groups){
  const {section,heading,more,cards}=list;
  const focused=document.activeElement;
  const focusedEntry=[...cards].find(([,article])=>relativeFocus(focused,article));
  const focusedIndex=focusedEntry?groups.findIndex(([row])=>row.key===focusedEntry[0]):-1;
  list.visible=Math.max(list.visible,focusedIndex+1);
  const shown=groups.slice(0,list.visible),keys=new Set(shown.map(([row])=>row.key));
  const matchingKeys=new Set(groups.map(([row])=>row.key));
  section.className=groups.length===1?'block criteria single-criterion':'block criteria';
  const label=criteriaCount(groups);
  if(heading.textContent!==label)heading.textContent=label;
  let focusTarget=focusedIndex>=0?focused:focusedEntry?heading:null;
  for(const [key,article] of cards){
    if(!keys.has(key))article.remove();
    if(!matchingKeys.has(key))cards.delete(key);
  }
  const nodes=[];
  for(const items of shown){
    const key=items[0].key,old=cards.get(key),parts=old&&criterionParts.get(old),first=items===shown[0];
    let article=old;
    if(!parts||old.parentElement!==section||parts.tier!==items.tier||first&&!parts.first||parts.latest!==data.criteria.latest.get(key)||parts.items.length!==items.length||
      parts.day!==coverageDates?.current?.()||parts.items.matchType!==items.matchType||
      parts.items.matched!==items.matched||parts.items.representative!==items.representative||
      items.some((record,i)=>record!==parts.items[i])){
      article=criterionNode(items,first);
      if(old){
        focusTarget=restoreCriterion(old,article,focused)||focusTarget;
        old.remove();
      }
      cards.set(key,article);
    }
    if(items.tier==='semantic'&&!nodes.includes(list.note))nodes.push(similarNote(list));
    nodes.push(article);
  }
  if(list.note&&!nodes.includes(list.note))list.note.remove();
  syncProcedureNote(section,heading);
  syncNarrow(list,groups);
  let firstCard=section.procedureNote?2:1;
  if(list.narrow){
    if(section.children[firstCard]!==list.narrow)section.insertBefore(list.narrow,section.children[firstCard]||more);
    firstCard++;
  }
  for(const [index,node] of nodes.entries()){
    const position=section.children[index+firstCard];
    if(position!==node)section.insertBefore(node,position||more);
  }
  const left=groups.length-shown.length;
  more.hidden=!left;
  if(left)more.textContent=filterHost&&!countsComplete()?'급여기준 더 보기':`남은 급여기준 ${left.toLocaleString()}개 더 보기`;
  if(focused===more&&!left)focusTarget=heading;
  if(focusTarget&&focusTarget!==document.activeElement)focusTarget.focus({preventScroll:true});
}
function updateCriteria(){
  const terms=queryTerms();
  if(!view||view.query!==terms.join(' ')){render();return}
  refreshSlices();
  view.criteria=filteredCriteria(terms);
  const titles=document.getElementById('sec-titles');
  if(view.criteria.length||coreArrived||data.criteria.state==='failed'||titles?.dataset.day!==plainDay())titles?.remove();
  if(view.criteria.length&&view.criteriaList){
    reconcileCriteria(view.criteriaList,view.criteria);
  }
  else{
    document.getElementById('sec-criteria')?.remove();
    view.criteriaList=null;
    if(view.criteria.length||matchedProcedure()){root.append(criteriaNode(view.criteria));orderSections();}
  }
  repaintDatedStates();
  updateMfdsNotice();
  view.refreshStage4b?.();
  renderStatus();
  if(phasedSearch){
    scheduleSearchSources(view);
    startSupportingSearch(view);
  }else showStage4b(view);
}
function reviewedClaimLoader(checksum,load=url=>import(url)){
  let renderer, failureCount=0;
  return async()=>{
    if(!renderer){
      const retry=failureCount?`&retry=${failureCount}`:'';
      try{renderer=await load(`./coverage/reviewed-claims.js?v=${checksum}${retry}`);}
      catch(error){failureCount++;throw error;}
    }
    return renderer;
  };
}

function reviewedClaimDisclosure(load){
  const summary=el('summary','확인된 산정 근거');
  async function build(details){
    details.replaceChildren(summary);
    delete details.dataset.claimLoad;
    const content=el('div');
    try{
      await load(content);
      const show=()=>details.append(...content.children);
      if(details.open)show();
      else detailBuilders.set(details,show);
    }catch(error){
      details.dataset.claimLoad='failed';
      details.append(el('p','산정 근거를 불러오지 못했습니다. 다시 열어 시도하세요.'));
      detailBuilders.set(details,()=>build(details));
      console.error(error);
    }
  }
  return lazyDetails(summary,build);
}

async function fetchCoverage(){
  const response=await fetch(coveragePin.content);
  if(!response.ok)throw new Error('수록 범위 자료를 불러오지 못했습니다.');
  const bytes=await response.arrayBuffer();
  const hash=await crypto.subtle.digest('SHA-256',bytes);
  const hex=Array.from(new Uint8Array(hash),byte=>byte.toString(16).padStart(2,'0')).join('');
  if(hex!==coveragePin.dataset.sha256)throw new Error('수록 범위 자료의 버전이 다릅니다.');
  const view=JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(bytes));
  if(view.schema_version!==1)throw new Error('수록 범위 자료 형식을 확인할 수 없습니다.');
  return view;
}
function useCoverage(view){
  data.coverage.sources=view.sources||[];
  data.coverage.build=view.build_id;
  data.coverage.responseView=view;
  const claims=document.querySelector('meta[name="reviewed-claims"]');
  if(claims)data.coverage.reviewedClaims={sha256:claims.dataset.sha256,
    revisions:(claims.dataset.revisions||'').split(/[\p{White_Space}\u001c-\u001f]+/u).filter(Boolean)};
  data.coverage.members=new Map([...view.benefit_members,...(view.date_members||[])].map(member=>[
    CoverageDate.memberKey(member.item_id,member.revision_id,member.attachment_ordinal),member
  ]));
  data.coverage.state='ready';
}
function showCatalogSize(revisions){
  catalogStats.textContent=`수록 이력 ${Number(revisions).toLocaleString()}건`;
}
const emptyCriteria=()=>({rows:null,raw:null,latest:new Map(),revisionsOf:new Map(),byKey:new Map(),codes:undefined});
function applyCriteria(){
  const {raw}=data.criteria;
  const {members}=data.coverage;
  const rows=raw.map(record=>{
    if(!baseCriteria.has(record))baseCriteria.set(record,searchableCriterion(record));
    const base=baseCriteria.get(record);
    const member=members&&CoverageDate.forRecord(record,members);
    if(member)return searchableCriterion({...record,title:member.title_display||record.title,
      classDisplay:member.path_display?.join(' › '),coverageMember:member},base);
    return base;
  }),latest=new Map(),revisionsOf=new Map(),byKey=new Map();
  for(const record of rows){
    const current=latest.get(record.key);if(!current||byNewest(record,current)<0)latest.set(record.key,record);
    revisionsOf.set(record.key,(revisionsOf.get(record.key)||0)+1);
    if(!byKey.has(record.key))byKey.set(record.key,[]);
    byKey.get(record.key).push(record);
  }
  Object.assign(data.criteria,{rows,latest,revisionsOf,byKey,codes:criterionCodePostings(rows),revisions:rows.length,state:'ready'});
  if(!data.criteria.partial)showCatalogSize(rows.length);
  updateCriteria();
}
async function loadCoverage(){
  if(data.coverage.state==='loading')return;
  data.coverage.state='loading';
  if(view)renderStatus();else setStatus();
  try{
    useCoverage(await fetchCoverage());
  }catch(error){
    data.coverage.state='failed';
    console.error(error);
  }
  if(data.coverage.state==='ready'&&data.criteria.state==='ready')applyCriteria();
  else if(view&&responsePin&&data.criteria.state==='ready')updateCriteria();
  else if(view){
    renderStatus();
    scheduleSearchSources(view);
  }else setStatus();
}
async function fetchCriteria(){
  const response=await fetch('search-index.json');
  if(!response.ok)throw new Error('급여기준 검색 자료를 불러오지 못했습니다.');
  if(typeof response.arrayBuffer!=='function')return {raw:await response.json()};
  const bytes=await response.arrayBuffer();
  return {bytes,raw:JSON.parse(new TextDecoder().decode(bytes))};
}
function useCriteria({bytes,raw}){
  if(bytes)data.criteria.responseBytes=bytes;
  data.criteria.raw=raw;
}
function loadCriteria(){
  data.criteria.state='loading';
  if(view)renderStatus();else setStatus();
  return fetchCriteria().then(loaded=>{
    useCriteria(loaded);
    if(loaded.bytes)hashCriteria(loaded.bytes);
    applyCriteria();
  }).catch(error=>{data.criteria.state='failed';console.error(error);updateCriteria()});
}
