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
  const numbered=/^(?:\(?(?:\d+|[가-하])[.)]\)?|[○●•◦※-])\s+/;
  const wordsOf=lines=>lines.join(' ').replace(numbered,'').split(' ');
  const letters=words=>words.reduce((sum,word)=>sum+word.length,0);
  // Letters that both wordings hold in the same order, less a quarter of all: above zero when they share half.
  function likeness(old,next){
    const total=(letters(old)+letters(next))/4,left=new Map();
    for(const word of old)left.set(word,(left.get(word)||0)+1);
    let common=0;
    for(const word of next)if(left.get(word)){left.set(word,left.get(word)-1);common+=word.length}
    if(common<=total)return 0;
    const dropped=changed(old,next).filter(({kind})=>kind==='del').map(({index})=>old[index]);
    return Math.max(0,letters(old)-letters(dropped)-total);
  }
  // Which removed lines became which added lines: the pairing in reading order that keeps the most wording. Up to
  // three lines go together, because notices break the same sentence at different places.
  function pairs(old,next){
    const n=old.length,m=next.length,span=n*m>900?1:3;
    const best=Array.from({length:n+1},()=>Array(m+1).fill(0)),step=Array.from({length:n+1},()=>Array(m+1).fill(null));
    for(let i=n-1;i>=0;i--)for(let j=m-1;j>=0;j--){
      best[i][j]=Math.max(best[i+1][j],best[i][j+1]);
      for(let a=1;a<=span&&i+a<=n;a++)for(let b=1;b<=span&&j+b<=m;b++){
        const like=likeness(wordsOf(old.slice(i,i+a)),wordsOf(next.slice(j,j+b)));
        if(like&&like+best[i+a][j+b]>best[i][j]+1e-6){best[i][j]=like+best[i+a][j+b];step[i][j]=[a,b]}
      }
    }
    const found=[];
    for(let i=0,j=0;i<n||j<m;){
      const taken=i<n&&j<m&&step[i][j];
      if(taken){found.push([old.slice(i,i+taken[0]),next.slice(j,j+taken[1])]);i+=taken[0];j+=taken[1]}
      else if(i<n&&(j===m||best[i+1][j]>=best[i][j+1]))found.push([[old[i++]],[]]);
      else found.push([[],[next[j++]]]);
    }
    return found;
  }
  function pairLines(old,next){
    const found=[],edits=changed(old,next);
    let i=0,j=0,del=[],ins=[];
    const settle=()=>{
      for(const [before,after] of pairs(del.map(index=>old[index]),ins.map(index=>next[index]))){
        const text=after.join(' '),parts=before.length&&after.length?reworded(before.join(' '),text):null;
        if(parts){if(parts.some(({kind})=>kind!=='same'))found.push({kind:'edit',text,parts});continue}
        for(const line of before)found.push({kind:'del',text:line});
        for(const line of after)found.push({kind:'ins',text:line});
      }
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
