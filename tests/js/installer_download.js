// Serves a fake GitHub release from a folder and runs the installer's download step against it.
//   node installer_download.js <folder> <good|tampered|nosums>
// Prints the unpacked app path on success; the installer itself exits non-zero when a check fails.
"use strict";
const fs = require("fs");
const http = require("http");
const path = require("path");
const [folder, mode] = process.argv.slice(2);
const installer = require(path.join(__dirname, "..", "..", "packaging", "npm", "bin", "attention.js"));
// Test keys live only in the synthetic release folder and process memory.
const trust=require('../../packaging/npm/release-trust.json');
Object.assign(trust.keys,JSON.parse(fs.readFileSync(path.join(folder,'test-trust.json'))).keys);
const zipName = "Attention-0.1.0-macos-" + (process.arch === "arm64" ? "arm64" : "x86_64") + ".zip";

const server = http.createServer((request, response) => {
  const name = decodeURIComponent(request.url.slice(1));
  const file = name === zipName && mode === "tampered" ? "tampered-macos-arm64.zip" : name === zipName ? "Attention-0.1.0-macos-arm64.zip" : name;
  try { response.end(fs.readFileSync(path.join(folder, file))); } catch { response.statusCode = 404; response.end(); }
});
server.listen(0, "127.0.0.1", async () => {
  const base = `http://127.0.0.1:${server.address().port}/`;
  const assets = [{ name: zipName, browser_download_url: base + zipName }];
  if (mode !== "nosums") assets.push({ name: "SHA256SUMS", browser_download_url: base + "SHA256SUMS" });
  if(mode!=="nosignature")assets.push({name:'release-manifest.json',browser_download_url:base+'release-manifest.json'},{name:'release-manifest.sig',browser_download_url:base+'release-manifest.sig'});
  try {
    const seen = [];
    const app = await installer.download({ tag_name: "v0.1.0", assets }, mode === "progress" ? (received, total) => seen.push([received, total]) : null);
    console.log("UNPACKED " + app);
    if (mode === "progress") {
      const size = fs.statSync(path.join(folder, "Attention-0.1.0-macos-arm64.zip")).size;
      if (!seen.length || seen.some(([r, t], i) => t !== size || (i && r < seen[i - 1][0])) || seen.at(-1)[0] !== size) throw Error("Bad progress " + JSON.stringify(seen));
      console.log("PROGRESS ok " + seen.length);
    }
    fs.rmSync(path.dirname(app),{recursive:true,force:true});
  } catch(error){console.error(error.message);process.exitCode=1;}
  finally{server.close();}
});
