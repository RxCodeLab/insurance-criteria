const noticeHeading=/(?:^|(?<=[\r\n]))([ \t]{0,2}(?:[가나다라마바사아자차카타파하]|[1-9][0-9]?)\.)[ \t]+\S[^\r\n]*/g;
let tableId=0,tableTools=null,tablesReady=typeof NoticeTables!=='undefined';
const plainTables=new Set();
// The first page leaves out the tools of a table; a result that has a table fetches them.
function loadTableTools(){
  return tableTools??=tablesReady?Promise.resolve():new Promise((resolve,reject)=>{
    const script=el('script');
    script.src='__TABLE_SCRIPT__';
    script.addEventListener('load',()=>{
      tablesReady=true;
      for(const enhance of plainTables)enhance();
      plainTables.clear();
      resolve();
    });
    script.addEventListener('error',()=>{tableTools=null;script.remove();reject(new Error('표 도구를 불러오지 못했습니다.'))});
    document.head.append(script);
  });
}
function renderTable(caption,headers,rows,identity){
  const section=el('div',undefined,'notice-table');
  const scroll=el('div',undefined,'table-scroll'),table=el('table');
  const id=`search-table-${++tableId}`;
  const title=el('caption');
  title.id=id+'-caption';
  title.append(el('span',caption));
  scroll.tabIndex=0;
  scroll.setAttribute('role','region');
  scroll.setAttribute('aria-labelledby',title.id);
  table.append(title);
  const columns=rows[0]?.reduce((count,cell)=>count+cell[2],0);
  if(columns===1)section.dataset.single='';
  const qaLabels=['연번','질의','답변','비고'];
  if(identity.attribution&&headers===1&&(columns===3||columns===4)&&rows[0].length===columns
      &&rows[0].every((cell,index)=>cell[0].replace(/\s/g,'')===qaLabels[index])){
    section.dataset.qa='';
    const cols=el('colgroup');
    for(const label of ['number','question','answer','note'].slice(0,columns)){
      cols.append(el('col',undefined,'qa-'+label));
    }
    table.append(cols);
  }
  if(headers&&columns>2&&rows[0][0][2]===2&&rows.some(row=>row.some(cell=>cell[3]&16))){
    section.dataset.matrix='';
    table.style.setProperty('--drug-columns',columns-2);
    const cols=el('colgroup');
    const drugs=el('col');
    drugs.span=columns-2;
    cols.append(el('col',undefined,'table-matrix-group'),el('col',undefined,'table-matrix-row'),drugs);
    table.append(cols);
  }
  const scopes=['','col','row','colgroup','rowgroup'];
  const prefix=id+'-h';
  let cellIndex=0;
  for(const [tag,groupRows] of [['thead',rows.slice(0,headers)],['tbody',rows.slice(headers)]]){
    if(!groupRows.length)continue;
    const group=el(tag);
    for(const cells of groupRows){
      const row=el('tr');
      for(const [text,rowSpan,colSpan,flags,headerIds] of cells){
        const scope=scopes[flags&7];
        const node=el(scope?'th':'td');
        node.rowSpan=rowSpan;
        node.colSpan=colSpan;
        if(scope){
          node.id=prefix+cellIndex;
          if(scope==='col'||scope==='row')node.scope=scope;
        }
        if(headerIds)node.setAttribute('headers',headerIds.map(id=>prefix+id).join(' '));
        cellIndex++;
        if(flags&8)node.dataset.first='';
        if(flags&16){
          const mark=el('span','✓ ','table-check');
          mark.setAttribute('aria-hidden','true');
          node.append(mark);
        }
        node.append(text);
        row.append(node);
      }
      group.append(row);
    }
    table.append(group);
  }
  scroll.append(table);
  section.append(scroll);
  const enhance=()=>NoticeTables.enhance(section,scroll,title,id,identity,caption,headers,rows);
  // The table reads the same without them.
  if(tablesReady)enhance();
  else{plainTables.add(enhance);loadTableTools().catch(()=>{})}
  return section;
}
function noticeBody(record,style=true){
  const parts=[];
  let offset=0;
  for(const view of record.table_views??[]){
    const [start,end]=view;
    parts.push(record.body.slice(offset,start),view);
    offset=end;
  }
  parts.push(bodyText(record).slice(offset));
  const prose=parts.filter(part=>typeof part==='string');
  const hasSections=style&&prose.reduce((count,part)=>count+[...part.matchAll(noticeHeading)].length,0)>=2;
  const lines=style?bodyLines(prose):null,contents=lines&&contentsNode(lines);
  const proseNode=(part,index)=>lines?linesNode(lines.filter(line=>line.part===index)):el('pre',part,'notice-body');
  if(!record.table_views?.length&&!contents)return {body:proseNode(parts[0],0),hasSections};
  const body=el('div',undefined,'notice-content');
  if(contents)body.append(contents);
  const identity={...record,url:record.hira_url?officialHiraUrl(record.hira_url):record.source_page||noticeLink(record.sequence).href};
  let index=0;
  for(const part of parts){
    if(typeof part!=='string')body.append(renderTable(...part.slice(2),identity));
    else{if(part)body.append(proseNode(part,index));index++}
  }
  return {body,hasSections};
}
