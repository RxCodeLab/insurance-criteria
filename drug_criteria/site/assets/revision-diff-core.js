const RevisionDiff=(()=>{
  const normalize=value=>value.normalize('NFC').replace(/[ \t\u00a0]+/g,' ').trim();
  function changed(before,after){
    const n=before.length,m=after.length;
    if(n*m>2500000){
      const remaining=new Map();
      for(const row of after)remaining.set(row,(remaining.get(row)||0)+1);
      const remove=before.flatMap((row,index)=>{
        const count=remaining.get(row)||0;
        if(!count)return [{kind:'del',index}];
        remaining.set(row,count-1);
        return [];
      });
      return [...remove,...after.flatMap((row,index)=>{
        const count=remaining.get(row);
        if(!count)return [];
        remaining.set(row,count-1);
        return [{kind:'ins',index}];
      })];
    }
    const width=m+1,lengths=new Uint32Array((n+1)*width);
    for(let i=n-1;i>=0;i--)for(let j=m-1;j>=0;j--){
      const at=i*width+j;
      lengths[at]=before[i]===after[j]?1+lengths[at+width+1]:Math.max(lengths[at+width],lengths[at+1]);
    }
    const edits=[];
    let i=0,j=0;
    while(i<n||j<m){
      if(i<n&&j<m&&before[i]===after[j]){i++;j++;continue}
      if(i<n&&(j===m||lengths[(i+1)*width+j]>=lengths[i*width+j+1]))edits.push({kind:'del',index:i++});
      else edits.push({kind:'ins',index:j++});
    }
    return edits;
  }
  function splitText(blocks){
    const lines=[],rows=[];
    for(const line of blocks.join('\n').split(/\r\n?|\n/)){
      if(/\s\|\s/.test(line))rows.push({caption:'원문 표',cells:line.split(/\s+\|\s+/).map(normalize)});
      else if(normalize(line))lines.push(normalize(line));
    }
    return {lines,rows};
  }
  // One line in both wordings, word by word: null when they share less than half of their letters.
  function reworded(before,after){
    const old=before.split(' '),next=after.split(' '),letters=words=>words.join('').length;
    const edits=changed(old,next),dropped=new Set(),added=new Set();
    for(const {kind,index} of edits)(kind==='del'?dropped:added).add(index);
    const kept=letters(old.filter((_,index)=>!dropped.has(index)));
    if(4*kept<letters(old)+letters(next))return null;
    const parts=[],put=(kind,word)=>{if(parts.at(-1)?.kind===kind)parts.at(-1).text+=' '+word;else parts.push({kind,text:word})};
    for(let i=0,j=0;i<old.length||j<next.length;){
      if(dropped.has(i))put('del',old[i++]);
      else if(added.has(j))put('ins',next[j++]);
      else{put('same',next[j++]);i++}
    }
    return parts;
  }
  // Changed lines that stand in the same place in both editions and say nearly the same are one reworded line.
  function pairLines(old,next){
    const found=[],edits=changed(old,next);
    let i=0,j=0,del=[],ins=[];
    const settle=()=>{
      for(const index of del){
        const at=ins.findIndex(other=>reworded(old[index],next[other]));
        if(at<0){found.push({kind:'del',text:old[index]});continue}
        for(const other of ins.splice(0,at))found.push({kind:'ins',text:next[other]});
        const [other]=ins.splice(0,1);
        found.push({kind:'edit',text:next[other],parts:reworded(old[index],next[other])});
      }
      for(const index of ins)found.push({kind:'ins',text:next[index]});
      del=[];ins=[];
    };
    for(const {kind,index} of edits){
      const same=index-(kind==='del'?i:j);
      if(same){settle();i+=same;j+=same}
      if(kind==='del'){del.push(index);i++}else{ins.push(index);j++}
    }
    settle();
    return found;
  }
  function compare(before,after){
    const old=splitText(before.prose),next=splitText(after.prose);
    const oldRows=[...old.rows,...before.rows],newRows=[...next.rows,...after.rows];
    const rowKey=row=>JSON.stringify([normalize(row.caption),row.cells.map(normalize),row.spans||[]]);
    return {
      prose:pairLines(old.lines,next.lines),
      rows:changed(oldRows.map(rowKey),newRows.map(rowKey)).map(({kind,index})=>
        ({kind,...(kind==='ins'?newRows:oldRows)[index]})),
    };
  }
  return {compare};
})();
if(typeof module!=='undefined'&&module.exports)module.exports=RevisionDiff;
