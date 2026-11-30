#!/usr/bin/env node
"use strict";
// Author-controlled local/CI signing only. Never generate production keys here.
const fs=require('fs'),path=require('path'),crypto=require('crypto');
const {validateManifest}=require('../packaging/npm/bin/release-verifier');
function signRelease({directory,version,keyId,keyFile}){
 const dir=path.resolve(directory),file=path.resolve(keyFile),st=fs.lstatSync(file);
 for(let p=file;p!==path.dirname(p);p=path.dirname(p))if(fs.lstatSync(p).isSymbolicLink())throw Error('Signing key path must not contain symlinks');
 if(!st.isFile() || st.uid!==process.getuid() || (st.mode&0o077) || st.size>16384)throw Error('Signing key must be an owner-private regular file');
 const privateKey=crypto.createPrivateKey(fs.readFileSync(file));
 if(privateKey.asymmetricKeyType!=='rsa' || ![3072,4096].includes(privateKey.asymmetricKeyDetails?.modulusLength))throw Error('Release key must be RSA 3072 or 4096');
 const artifacts=fs.readdirSync(dir).filter(name=>/^Attention-.*-macos-(arm64|x86_64)\.(zip|dmg)$/.test(name)).sort().map(name=>{
  const target=path.join(dir,name),info=fs.lstatSync(target);if(!info.isFile() || info.size<1 || info.size>536870912)throw Error('Invalid release artifact');
  return {name,architecture:name.includes('-macos-arm64.')?'arm64':'x86_64',sha256:crypto.createHash('sha256').update(fs.readFileSync(target)).digest('hex'),bytes:info.size};
 });
 const manifest=validateManifest({schema:1,key_id:keyId,version,artifacts});const bytes=Buffer.from(JSON.stringify(manifest));
 const signature=crypto.sign('sha256',bytes,{key:privateKey,padding:crypto.constants.RSA_PKCS1_PSS_PADDING,saltLength:32});
 // Validate every output before writing any: never replace a previous manifest.
 const outputs=[['release-manifest.json',bytes],['release-manifest.sig',signature],['SHA256SUMS',Buffer.from(artifacts.map(a=>`${a.sha256}  ${a.name}`).join('\n')+'\n')]];
 if(outputs.some(([name])=>fs.existsSync(path.join(dir,name))))throw Error('Release signature/checksum output already exists');
 for(const [name,data] of outputs)fs.writeFileSync(path.join(dir,name),data,{flag:'wx',mode:0o644});
 return manifest;
}
if(require.main===module){
 const args=process.argv.slice(2),opts={};for(let i=0;i<args.length;i+=2){if(!['--directory','--version','--key-id','--private-key'].includes(args[i]) || !args[i+1])throw Error('Expected --directory --version --key-id --private-key');opts[args[i]]=args[i+1];}
 if(Object.keys(opts).length!==4)throw Error('Expected all signing arguments');
 try{const m=signRelease({directory:opts['--directory'],version:opts['--version'],keyId:opts['--key-id'],keyFile:opts['--private-key']});process.stdout.write(`Signed ${m.artifacts.length} artifacts for ${m.version}\n`);}catch{process.stderr.write('Release signing failed; no release should be published.\n');process.exitCode=1;}
}
module.exports={signRelease};
