let permitDirectory,drugCardLinks,cardLinksRequest,cardLinksFailed=false,cardLinksWaiting=[];
function loadCardLinks(){
  const pin=document.querySelector('meta[name="drug-card-links"]');
  return cardLinksRequest??=(pin?verifiedJson(pin.getAttribute('content'),pin.dataset.sha256):Promise.resolve({})).then(links=>{
    drugCardLinks=links;
    for(const draw of cardLinksWaiting.splice(0))draw();
    return false;
  },error=>{console.error(error);cardLinksRequest=null;return true}).then(failed=>{
    const changed=failed!==cardLinksFailed;
    cardLinksFailed=failed;
    if(changed&&view)renderStatus();
  });
}
function whenCardLinks(draw){
  if(drugCardLinks)return draw();
  cardLinksWaiting.push(draw);loadCardLinks();
}
function appendPermitLabel(article,record){
  const pin=document.querySelector('meta[name="permit-labels"]');
  if(!pin)return;
  if(!drugCardLinks){
    const slot=el('span');article.append(slot);
    whenCardLinks(()=>{
      const drawn=el('div');appendPermitLabel(drawn,record);
      slot.replaceWith(...drawn.childNodes);
    });
    return;
  }
  const linkInfo=drugCardLinks[record.key];
  if(linkInfo?.target){
    const line=el('p',undefined,'meta');
    const link=el('a',linkInfo.label+' 약제 정보 보기');
    link.href=linkInfo.target;link.dataset.coverageLink='';coverageDates?.carry?.(link);
    line.append(link);article.append(line);
  }
  for(const [title,path] of linkInfo?.successors||[]){
    const link=el('a','후속 기준: '+title);
    link.href=path;link.dataset.coverageLink='';coverageDates?.carry?.(link);article.append(link);
  }
  if(record.series&&record.series!=='hira_drug')return;
  const day=coverageDates?.current?.();
  if(!linkInfo||linkInfo.unlinked){
    const ingredient=record.aliases?.split('\n')[0];
    if(ingredient&&ingredient!==view?.query){
      const line=el('p',undefined,'meta'),link=el('a',ingredient+' 성분으로 검색');
      link.href='?'+new URLSearchParams({q:ingredient,...day?{date:day}:{}});
      line.append(link);article.append(line);
    }
    return;
  }
  const details=el('details',undefined,'catalog permit-label'),body=el('div');
  details.append(el('summary','식약처 허가사항'),body);
  article.append(details);
  loadOnOpen(details,body,'허가사항',async()=>{
    permitDirectory??=verifiedJson(pin.getAttribute('content'),pin.dataset.sha256).catch(error=>{permitDirectory=null;throw error});
    const route=(await permitDirectory)[record.key];
    const labels=route?.digest&&route.sequence===record.sequence?
      await verifiedJson('mfds/labels/'+route.digest+'.json',route.digest):[];
    return {route,labels};
  },({route,labels})=>{
    if(!labels.length){
      const message=el('p','이 개정에 연결된 허가 품목을 확인할 수 없습니다.','meta');
      const ingredient=record.aliases?.split('\n')[0];
      if(ingredient){
        const link=el('a',ingredient+' 성분으로 검색');
        link.href='?'+new URLSearchParams({q:ingredient,date:day});
        message.append(' ',link);
      }
      body.append(message);
      return;
    }
    const groups=new Map();
    for(const item of labels){
      const observed=rows=>rows.find(([at])=>at.slice(0,10).replaceAll('-','')<=day);
      const ee=observed(item.efficacy),ud=observed(item.usage);
      const key=JSON.stringify([ee,ud]);
      if(!groups.has(key))groups.set(key,{ee,ud,items:[]});
      groups.get(key).items.push(item);
    }
    for(const {ee,ud,items} of groups.values()){
      const group=groups.size===1?body:el('details',undefined,'catalog');
      if(group!==body){
        group.append(el('summary',items[0].name+(items.length>1?' 외 '+(items.length-1)+'개':'')));
        body.append(group);
      }
      for(const item of items){
        const link=el('a',item.name+' 의약품안전나라');
        link.href=SearchCore.MFDS_DETAIL_URL+item.item_seq;link.target='_blank';link.rel='noopener';
        const line=el('p');line.append(link);group.append(line);
      }
      for(const [title,revision] of [['효능·효과',ee],['용법·용량',ud]]){
        group.append(el('h4',title));
        if(!revision){group.append(el('p','선택한 진료일까지 확인한 자료가 없습니다.','meta'));continue}
        group.append(el('p','식약처 공개 자료 '+revision[0].slice(0,10)+' 확인','meta'),el('div',revision[1],'ee'));
      }
    }
  });
}
