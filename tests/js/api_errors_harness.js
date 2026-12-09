// The window's error messages: the server's own (English, technical) reasons never reach the user.
const fs=require('fs'),assert=require('assert');
const source=fs.readFileSync(process.argv[2],'utf8');
const start=source.indexOf('  const SERVER_REASONS = [');
const snippet=source.slice(start,source.indexOf('  async function api(',start));
let refreshed=0,cleared=0;
const failureMessage=new Function('t','signatures','refresh',snippet+';return failureMessage;')(x=>x,{clear(){cleared++;}},()=>{refreshed++;});
const plain=/^[^A-Za-z]*(Attention[^A-Za-z]*)*$/;   // Chinese, and the app's name at most
const cases=[
  [409,'Record revision changed; reload before updating','这件事刚被更新过，已经刷新，请再操作一次。',true],
  [409,'This item was deleted','这件事已经删除了。',true],
  [409,'Decision changed or was already resolved differently','这个问题已经回答过了。',true],
  [409,'Background work is stopped','工作暂停中，重新打开 Attention 后再试。',false],
  [409,'Interactive session is unavailable or ticket expired','没能打开这个会话，稍后再试。',false],
  [422,"Pick the project's own folder, not the home or root folder",'请选这个项目自己的文件夹，不要选整个用户目录。',false],
  [409,'Artifact integrity check failed','这份结果打不开了：文件可能被移动、删除或改动过。',false],
  [404,'Artifact not found','这份结果打不开了：文件可能被移动、删除或改动过。',false],
  [404,'Work item not found','找不到这件事了，可能已经删除。',true],
  [401,'Local UI authentication required','和 Attention 后台的连接断了，请重新打开窗口。',false],
  [500,'Traceback: something internal','没能完成，请再试一次。如果一直不行，重新打开 Attention。',false],
  [409,'','没能完成，请再试一次。如果一直不行，重新打开 Attention。',false],
];
for(const [status,detail,expected,refreshes] of cases){
  const before=refreshed,message=failureMessage(status,detail);
  assert.equal(message,expected,detail);
  assert(plain.test(message),'no server words: '+message);
  assert.equal(refreshed-before,refreshes?1:0,'refreshes when the window was behind: '+detail);
}
assert.equal(cleared,refreshed);
console.log('error messages: plain sentences for known reasons, a plain fallback for the rest, never the server\'s words');
