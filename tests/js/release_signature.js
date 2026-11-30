const fs=require('fs'),path=require('path'),os=require('os'),crypto=require('crypto'),assert=require('assert');
const {signRelease}=require('../../scripts/sign_release');
const {verifyManifest,artifact}=require('../../packaging/npm/bin/release-verifier');
const dir=fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(),'attention-sign-test-')));
try{
 const {publicKey,privateKey}=crypto.generateKeyPairSync('rsa',{modulusLength:3072});
 const keyFile=path.join(dir,'private.pem');fs.writeFileSync(keyFile,privateKey.export({type:'pkcs8',format:'pem'}),{mode:0o600});
 const release=path.join(dir,'release');fs.mkdirSync(release);const name='Attention-0.1.0-macos-arm64.zip';fs.writeFileSync(path.join(release,name),'synthetic archive');
 signRelease({directory:release,version:'0.1.0',keyId:'test-v1',keyFile});
 const trust={schema:1,keys:{'test-v1':{public_key:publicKey.export({type:'spki',format:'pem'}).toString(),min_version:'0.1.0',max_version:'0.9.9'}}};
 const bytes=fs.readFileSync(path.join(release,'release-manifest.json')),sig=fs.readFileSync(path.join(release,'release-manifest.sig'));
 const m=verifyManifest(bytes,sig,trust,{version:'v0.1.0'});assert.equal(artifact(m,name,'arm64').bytes,17);
 assert.throws(()=>verifyManifest(Buffer.concat([bytes,Buffer.from(' ')]),sig,trust,{version:'v0.1.0'}),/signature/);
 const bad=Buffer.from(sig);bad[0]^=1;assert.throws(()=>verifyManifest(bytes,bad,trust),/signature/);
 assert.throws(()=>verifyManifest(bytes,sig,{schema:1,keys:{}}),/trusted/);
 assert.throws(()=>verifyManifest(bytes,sig,trust,{version:'v0.2.0'}),/version/);
 assert.throws(()=>artifact(m,name,'x86_64'),/architecture/);
 const rotated={schema:1,keys:{'test-v1':{...trust.keys['test-v1'],min_version:'0.2.0'}}};assert.throws(()=>verifyManifest(bytes,sig,rotated),/range/);
 assert.throws(()=>signRelease({directory:release,version:'0.1.0',keyId:'test-v1',keyFile}),/exists/);
 console.log('release signature: valid, tamper, wrong signature, absent trust, version, architecture, key range, no overwrite');
}finally{fs.rmSync(dir,{recursive:true,force:true})}
