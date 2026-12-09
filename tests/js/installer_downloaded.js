// The restart-to-update step installs only the app that was downloaded and verified, unchanged since.
//   node installer_downloaded.js <signed Attention.app> <scratch folder>
"use strict";
const fs=require("fs"),path=require("path"),assert=require("assert"),{execFileSync}=require("child_process");
const installer=require(path.join(__dirname,"..","..","packaging","npm","bin","attention.js"));
const [source,scratch]=process.argv.slice(2);
const updates=path.join(scratch,"updates"),app=path.join(updates,"0.1.9","Attention.app");
fs.mkdirSync(path.dirname(app),{recursive:true});
execFileSync("/usr/bin/ditto",[source,app]);
const ready=fingerprint=>fs.writeFileSync(path.join(updates,"ready.json"),JSON.stringify({version:"0.1.9",app,fingerprint}),{mode:0o600});
ready(installer.bundleFingerprint(app));
assert.equal(installer.downloadedUpdate("v0.1.9",updates),app);
assert.throws(()=>installer.downloadedUpdate("0.2.0",updates),/changed/);              // another version was asked for
fs.appendFileSync(path.join(app,"Contents","MacOS","Attention"),"# changed\n");          // changed after it was verified
assert.throws(()=>installer.downloadedUpdate("0.1.9",updates),/changed/);
ready(installer.bundleFingerprint(app));                                                  // even with a matching record,
assert.throws(()=>installer.downloadedUpdate("0.1.9",updates),/signature/);             // the signature no longer holds
console.log("downloaded update: installs only what was verified, unchanged");
