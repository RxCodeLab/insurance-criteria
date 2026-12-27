// Which answer belongs to the latest request, and the check of the origins file. The page itself does not need them.
const responseIdentityFields=['query','date','filters','mode','build','session','generation'];
function responseIdentityValue(value){
  if(Array.isArray(value))return value.map(responseIdentityValue);
  if(value&&typeof value==='object')return Object.fromEntries(Object.keys(value).sort().map(
    key=>[key,responseIdentityValue(value[key])]));
  return value;
}
function checkedResponseOrigins(origins){
  if(!Array.isArray(origins)||!origins.every(origin=>
      origin===null||typeof origin==='object'&&!Array.isArray(origin)&&Object.keys(origin).length===3&&
      typeof origin.source==='string'&&typeof origin.artifact_sha256==='string'&&/^[a-f0-9]{64}$/.test(origin.artifact_sha256)&&
      Number.isInteger(origin.attachment_ordinal)&&origin.attachment_ordinal>0)){
    throw new Error('진료일 검색 판본 출처 형식을 확인할 수 없습니다.');
  }
  return origins;
}
function responseRequestGate(){
  const fields=responseIdentityFields;
  let latest=null,generation=0;
  const key=request=>JSON.stringify(fields.map(field=>responseIdentityValue(request[field])));
  return {
    submit(request){
      const next={...request,generation:++generation};
      latest=key(next);
      return next;
    },
    invalidate(){latest=null},
    accepts(request,current){
      return latest!==null&&request&&key(request)===latest&&
        key({...current,generation:request.generation})===latest;
    }
  };
}
module.exports={responseIdentityFields,responseIdentityValue,responseRequestGate,checkedResponseOrigins};
