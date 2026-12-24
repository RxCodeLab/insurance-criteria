// The same layout as site/presentation/body.py. tests/test_notice_layout.py keeps the two in step.
const lineBreak=/([^\r\n]*)(\r\n|\r(?!\n)|\n|$)/g,koreanMarks='[가나다라마바사아자차카타파하]';
const lineMarkers=['[1-9][0-9]?\\.',koreanMarks+'\\.','[1-9][0-9]?\\)',koreanMarks+'\\)','\\([1-9][0-9]?\\)',`\\(${koreanMarks}\\)`]
  .map(pattern=>new RegExp(`^([^\\S\\r\\n]*)(${pattern})(?=[^\\S\\r\\n]+\\S)`));
const noteMarker=/^([^\S\r\n]*)([※*○◦•▪-]|주\))(?=[^\S\r\n]*\S)/;
const divider=/^[^\S\r\n]*-[^\S\r\n]*(?:아[^\S\r\n]*래|다[^\S\r\n]*음)[^\S\r\n]*-[^\S\r\n]*$/;
const logicPhrase=/(?:모두|동시에)[^\S\r\n]*(?:만족|충족)|(?:중|가운데)[^\S\r\n]*(?:하나|한[^\S\r\n]*가지|[1-9][^\S\r\n]*(?:가지|개))[^\S\r\n]*이상/g;
const sentenceLine=/(?:[.:,;]|경우|(?<!대상)자|함|임|음|것|이상|이하|미만|초과)[^\S\r\n]*$/;
const brokenLine=/(?:[을를은는의와과및]|에서|으로|하여|되어|또는|까지|[~∼].*)[^\S\r\n]*$|(?:생[^\S\r\n]*략|현행과[^\S\r\n]*같음|삭[^\S\r\n]*제)[^\S\r\n]*\)?[^\S\r\n]*$/;
const letters=text=>[...text].length;
function bodyLines(parts){
  const lines=[];
  let level=0;
  parts.forEach((body,part)=>{
    for(const [,text,end] of body.matchAll(lineBreak)){
      if(!text&&!end)continue;
      const line={text,end,kind:'text',level,marker:null,part};
      const rank=lineMarkers.findIndex(pattern=>pattern.test(text));
      if(!text.trim())line.kind='gap';
      else if(rank>=0)Object.assign(line,{kind:'item',level:level=rank,marker:text.match(lineMarkers[rank])});
      else if(divider.test(text))line.kind='divider';
      else if(noteMarker.test(text))Object.assign(line,{kind:'note',marker:text.match(noteMarker)});
      lines.push(line);
    }
  });
  const items=lines.filter(line=>line.kind==='item'),shallowest=items.length?Math.min(...items.map(line=>line.level)):0;
  for(const line of lines)line.level=Math.max(line.level-shallowest,0);
  const shown=lines.filter(line=>line.kind!=='gap'&&line.kind!=='divider');
  shown.slice(0,-1).forEach((line,index)=>{
    if(line.kind!=='item')return;
    const name=line.text.slice(line.marker[0].length).trim(),next=shown[index+1];
    line.heading=Boolean(name)&&letters(name)<=40&&!sentenceLine.test(name)&&!brokenLine.test(name)&&
      (next.kind==='item'?next.level>line.level:next.kind==='note'||
        next.text.length-next.text.trimStart().length>line.marker[1].length);
  });
  return lines;
}
function contentsItems(lines){
  for(const level of [...new Set(lines.filter(line=>line.heading).map(line=>line.level))].sort()){
    const items=lines.filter(line=>line.kind==='item'&&line.level===level);
    if(items.length>=3&&items.length<=20&&new Set(items.map(line=>line.marker[2])).size===items.length&&
      2*items.filter(line=>line.heading).length>=items.length)return items;
  }
  return [];
}
function contentsLabel(line){
  const words=line.text.trim().split(/\s+/).join(' ');
  if(line.heading||letters(words)<=44)return words;
  const cut=[...words].slice(0,44).join(''),space=cut.lastIndexOf(' ');
  return (space<0?cut:cut.slice(0,space))+' …';
}
let contentsId=0;
function contentsNode(lines){
  const items=contentsItems(lines);
  if(!items.length)return null;
  const nav=el('nav',undefined,'notice-contents'),list=el('ul'),prefix=`search-contents-${++contentsId}`;
  nav.setAttribute('aria-label','이 기준의 항목');
  items.forEach((line,index)=>{
    line.anchor=`${prefix}-item-${index+1}`;
    const item=el('li');
    item.append(jump(contentsLabel(line),line.anchor));
    list.append(item);
  });
  nav.append(el('p','이 기준의 항목'),list);
  return nav;
}
function appendProse(node,text){
  let start=0;
  for(const match of text.matchAll(logicPhrase)){
    node.append(text.slice(start,match.index),el('strong',match[0],'notice-logic'));
    start=match.index+match[0].length;
  }
  node.append(text.slice(start));
}
function linesNode(lines){
  const body=el('pre',undefined,'notice-body');
  for(const {text,end,kind,level,marker,heading,anchor} of lines){
    if(kind==='gap'){body.append(el('span',text+end,'notice-paragraph-gap'));continue}
    const node=el('span',undefined,`notice-line notice-${kind}${heading?' notice-heading':''}`);
    node.dataset.level=level;
    if(anchor){node.id=anchor;node.tabIndex=-1}
    const space=marker?marker[1]:text.match(/^[^\S\r\n]*/)[0];
    if(marker||space)node.append(el('span',space,'notice-space'));
    if(marker)node.append(el('span',marker[2],kind==='note'?'notice-mark':marker[2].endsWith('.')?'notice-clause':'notice-subclause'));
    appendProse(node,text.slice(marker?marker[0].length:space.length));
    node.append(end);
    body.append(node);
  }
  return body;
}
