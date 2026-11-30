"use strict";
// Exact bytes signed with RSA-PSS/SHA256, fixed salt length 32. Trust comes from
// the installed distribution, never from a downloaded manifest or environment.
const crypto=require('crypto');
const VERSION=/^(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)$/;
const NAME=/^Attention-[0-9.]+-macos-(?:arm64|x86_64)\.(?:zip|dmg)$/;
const KEY=/^[a-z0-9][a-z0-9_-]{0,63}$/;
function exact(value,keys){if(!value || typeof value!=='object' || Array.isArray(value) || Object.keys(value).sort().join(',')!==keys.sort().join(','))throw Error('Invalid release manifest fields');}
function version(value){if(typeof value!=='string' || !VERSION.test(value))throw Error('Invalid release version');return value;}
function compare(a,b){const x=version(a).split('.').map(BigInt),y=version(b).split('.').map(BigInt);for(let i=0;i<3;i++)if(x[i]!==y[i])return x[i]>y[i]?1:-1;return 0;}
function validateManifest(m){
 exact(m,['schema','key_id','version','artifacts']);
 if(m.schema!==1 || typeof m.key_id!=='string' || !KEY.test(m.key_id))throw Error('Invalid release signing key');version(m.version);
 if(!Array.isArray(m.artifacts) || !m.artifacts.length || m.artifacts.length>8)throw Error('Invalid release artifacts');
 const seen=new Set();
 for(const a of m.artifacts){
  exact(a,['name','architecture','sha256','bytes']);
  if(typeof a.name!=='string' || !NAME.test(a.name) || !['arm64','x86_64'].includes(a.architecture) || a.name!==`Attention-${m.version}-macos-${a.architecture}.${a.name.endsWith('.zip')?'zip':'dmg'}` || seen.has(a.name))throw Error('Invalid release artifact identity');
  if(!/^[a-f0-9]{64}$/.test(a.sha256) || !Number.isSafeInteger(a.bytes) || a.bytes<1 || a.bytes>536870912)throw Error('Invalid release artifact checksum/size');seen.add(a.name);
 }
 return m;
}
function verifyManifest(bytes,signature,trust,expected){
 if(!Buffer.isBuffer(bytes) || bytes.length<1 || bytes.length>16384 || !Buffer.isBuffer(signature) || signature.length<256 || signature.length>512)throw Error('Release manifest/signature exceeds bounds');
 let m;try{m=JSON.parse(bytes.toString('utf8'));}catch{throw Error('Invalid signed release manifest');}validateManifest(m);
 exact(trust,['schema','keys']);if(trust.schema!==1 || !trust.keys || Array.isArray(trust.keys))throw Error('Release trust is not configured');
 const entry=trust.keys[m.key_id];if(!entry)throw Error('Release signing key is not trusted');
 exact(entry,['public_key','min_version','max_version']);
 if(compare(m.version,entry.min_version)<0 || compare(m.version,entry.max_version)>0)throw Error('Signing key is outside its version range');
 const publicKey=crypto.createPublicKey(entry.public_key);const bits=publicKey.asymmetricKeyDetails?.modulusLength;
 if(publicKey.asymmetricKeyType!=='rsa' || ![3072,4096].includes(bits))throw Error('Release key must be RSA 3072 or 4096');
 if(!crypto.verify('sha256',bytes,{key:publicKey,padding:crypto.constants.RSA_PKCS1_PSS_PADDING,saltLength:32},signature))throw Error('Release manifest signature is invalid');
 if(expected?.version && m.version!==version(expected.version.replace(/^v/,'')))throw Error('Release version does not match requested tag');
 return m;
}
function artifact(m,name,arch){const a=m.artifacts.find(a=>a.name===name && a.architecture===arch);if(!a)throw Error('Artifact architecture/name not signed');return a;}
module.exports={validateManifest,verifyManifest,artifact,compare};
