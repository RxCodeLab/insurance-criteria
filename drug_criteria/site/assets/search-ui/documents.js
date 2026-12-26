const roleRanks=__ROLE_RANKS__;
const roleRank=role=>roleRanks[role]??Object.keys(roleRanks).length;
const byRole=(a,b)=>roleRank(a.role)-roleRank(b.role)||a.ordinal-b.ordinal;
function groupDocuments(records){return groupsBy(records,'sequence').map(items=>items.sort(byRole)).sort((a,b)=>byNewest(a[0],b[0]))}
// The stored text of a table parts its cells with bars.
const cellsApart=text=>text.replaceAll(' | ',' · ');
function documentMatch(record,terms,words=[]){
  const lined=record.body.trim().replace(/\s+/g,space=>space.includes('\n')?'\n':' '),body=lined.replaceAll('\n',' '),folded=body.toLowerCase();
  let hit;
  const marks=words.length?(SearchCore.closestWords(folded,words)?.spots||[]).sort((a,b)=>a[0]-b[0]):terms.some(value=>hit=SearchCore.proseAt(folded,value))?[hit]:[];
  if(marks.length){
    const end=marks.at(-1)[1]+48,match=el('p',undefined,'document-match');
    // From the start of its line, or else of a word.
    const first=marks[0][0],line=lined.lastIndexOf('\n',first-1)+1;
    let shown=first-line<=60?line:Math.min(first,body.indexOf(' ',first-25)+1);
    if(shown)match.append('…');
    for(const [at,to] of marks){
      if(at<shown)continue;
      match.append(cellsApart(body.slice(shown,at)),el('mark',body.slice(at,to)));
      shown=to;
    }
    match.append(cellsApart(body.slice(shown,end)),end<body.length?'…':'');
    return match;
  }
  const date=dateLabel(record.effective_date);
  const fields=[
    ['시행일',date,[date,record.effective_date]],
    ['고시번호',`제${record.notice_number}호`,[`고시 제${record.notice_number}호`.toLowerCase()]],
    ['파일명','',[record.title.replace(/\s+/g,' ').trim().toLowerCase()]],
  ];
  const labels=fields.filter(([, ,values])=>terms.some(value=>values.some(field=>SearchCore.textIn(field,value))))
    .map(([label,value])=>value?`${label} ${value}`:label);
  return labels.length?el('p',`${labels.join(', ')} 일치`,'document-match'):null;
}
function documentSourceLink(record){
  const name=record.publisher==='mohw.go.kr'?'복지부 게시물':record.publisher==='hira.or.kr'?'심평원 게시물':'공식 게시물';
  const link=el('a',name);
  link.href=record.source_page;
  return link;
}
const attachmentName=title=>title.match(/개정\s*주요내용|일부\s*개정\s*고시/)?.[0]||title;
function appendDocuments(groups,container,terms){
  for(const items of groups){
    const section=el('section',undefined,'notice'),head=el('h3',undefined,'revision');
    head.append(versionHeader(items[0],''));
    const source=el('p',undefined,'meta revision-source');
    const first=items[0];
    source.append(first.sequence.startsWith('mohw-')&&first.source_page
      ?documentSourceLink(first):noticeLink(first.sequence));
    section.append(head,source);
    for(const record of items){
      const summary=el('summary'),title=el('h4');
      const peers=items.filter(other=>other!==record&&other.role===record.role);
      const name=attachmentName(record.title);
      const duplicate=peers.some(other=>other.title===record.title);
      if(peers.length){
        title.append(peers.some(other=>other.title!==record.title&&attachmentName(other.title)===name)?record.title:name);
      }
      title.append(`${peers.length?' ':''}제${record.notice_number}호 ${actionLabel(record.role)}`);
      if(duplicate)title.append(` 첨부 ${record.ordinal}번`);
      summary.append(title,el('span',record.title,'document-filename'));
      const match=documentMatch(record,terms);
      if(match)summary.append(match);
      const attachment=lazyDetails(summary,details=>{
        if(record.source_page&&record.attribution){
          const credit=el('p',record.attribution+' ','meta');
          credit.append(documentSourceLink(record));
          if(record.source_ordinal)credit.append(` 첨부 ${record.source_ordinal}번`);
          details.append(credit);
        }
        if(record.has_source_figure&&record.source_url){
          const link=el('a','그림은 원문에서 확인');
          link.href=record.source_url;
          const note=el('p',undefined,'meta');
          note.append(link);
          details.append(note);
        }
        details.append(noticeBody(record,false).body);
        if(record.annex_path){
          const link=el('a','고시 원문 표 보기');link.href=record.annex_path;
          if(coveragePin){
            link.dataset.coverageLink='';
            coverageDates?.carry?.(link);
          }
          details.append(link);
        }
      },'rev');
      Object.assign(attachment.dataset,{documentSequence:record.sequence,documentRole:record.role,documentOrdinal:record.ordinal});
      section.append(attachment);
    }
    container.append(section);
  }
}
function documentsNode(documents,terms){
  if(!documents.length)return null;
  return documentsSection(details=>appendDocuments(groupDocuments(documents),details,terms),documents.length);
}
function documentsSection(build,total){
  const heading=el('summary'),related=lazyDetails(heading,build,'block related');
  const title=el('h2');
  title.append(el('span',filterHost||!total?documentsLabel:`${documentsLabel} ${total.toLocaleString()}건`));
  title.append(' ',el('span','펼치기','show-body'),el('span','접기','hide-body'));
  heading.append(title);
  related.id='sec-docs';
  return related;
}
function refreshDocuments(){
  const terms=queryTerms();
  if(!view||view.query!==terms.join(' ')){render();return}
  const effective=documentWords(terms);
  view.documentTerms=effectiveSearchTerms(terms).join(' ');
  view.documents=matching(data.documents.rows,effective);
  const previous=view.documentsSection,wasOpen=previous?.open,focused=previous&&document.activeElement===previous.firstElementChild;
  view.documentsPending=false;
  view.documentsSection=documentsNode(view.documents,effective);
  if(!view.documentsSection&&(wasOpen||focused))view.documentsSection=documentsSection(details=>details.append(
    el('p',data.documents.state==='failed'?'관련 문서를 불러오지 못했습니다.':'검색어와 일치하는 문서가 없습니다.','meta')),0);
  if(wasOpen&&view.documentsSection)revealDetails(view.documentsSection);
  placeSection('sec-docs',view.documentsSection);
  if(focused)view.documentsSection?.firstElementChild.focus({preventScroll:true});
}
const documentGramPin=document.querySelector('meta[name="document-grams"]');
let noticeGrams;
try{noticeGrams=documentGramPin&&atob(documentGramPin.content)}catch{noticeGrams=null}
function needsDocuments(current){
  return documentWords([current.query]).some(term=>SearchCore.documentMayMatch(noticeGrams,term));
}
// With a criterion on screen, the 1.2 MB notice file waits until the reader opens its section.
function documentsDeferred(current){
  return data.documents.state==='idle'&&!current.documentsWanted&&activeFilters.type!==documentFacets.type&&
    current.criteria.some(group=>group.tier!=='semantic');
}
const documentsUnread=current=>phasedSearch&&data.documents.state==='idle'&&current.supporting&&!searchLanes(current).oncology&&needsDocuments(current);
function offerDocuments(current){
  const offered=documentsUnread(current)&&documentsDeferred(current)&&matchesFilters(documentFacets);
  if(offered===Boolean(current.documentsPending))return;
  current.documentsPending=offered;
  current.documentsSection=offered?documentsSection(details=>{
    details.append(el('p','관련 문서를 불러오는 중…','meta'));
    current.documentsWanted=true;
    ensureDocuments();
  },0):null;
  placeSection('sec-docs',current.documentsSection);
}
function ensureDocuments(){
  if(!view||data.criteria.state==='loading'||data.documents.state!=='idle'||data.mfds.state==='loading')return;
  if(phasedSearch&&view.supporting&&!view.documentsWanted)offerDocuments(view);
  if(phasedSearch&&(!view.supporting||!searchLanes(view).documents))return;
  data.documents.state='loading';
  renderStatus();
  getJson('documents-index.json',{priority:'low'}).then(raw=>{
    data.documents={rows:raw.map(searchableCriterion),state:'ready'};refreshDocuments();
  })
    .catch(e=>{data.documents={rows:null,state:'failed'};refreshDocuments();console.error(e)});
}
function retryDocuments(){
  if(view)view.documentsWanted=true;
  const section=view?.documentsSection;
  if(section?.open){
    [...section.children].at(-1).textContent='관련 문서를 불러오는 중…';
    section.firstElementChild.focus({preventScroll:true});
  }
  data.documents.state='idle';
  ensureDocuments();
}
function updateDocumentScope(lead,complete){
  const documents=view.documentsSection;
  if(!documents)return;
  documents.className=lead?'block related documents-only':'block related';
  let note=[...documents.children].find(child=>child.className==='meta document-scope');
  const label=view.products.state==='ready'?'급여기준·허가 품목은':'급여기준은';
  const text=lead?criteriaWithheld()??(complete?`일치하는 ${label} 없습니다. 급여 적용 여부는 공식 고시 또는 심평원에서 확인하세요.`:null):null;
  if(lead&&!view.documentsOpened){
    view.documentsOpened=true;
    revealDetails(documents);
  }
  if(!text){
    note?.remove();
    return;
  }
  if(!note){
    note=el('p',undefined,'meta document-scope');
    documents.insertBefore(note,documents.children[1]||null);
  }
  if(note.textContent!==text)note.textContent=text;
}
