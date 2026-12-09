#!/usr/bin/env node
// Attention installer and updater. No dependencies and no install scripts: nothing runs until you type a command.
//   attention install     download the app from GitHub Releases, check it, install it and start it
//   attention update      install a newer version, keeping your data (waits until the secretary is idle)
//   attention rollback    go back to the previous version
//   attention uninstall   remove the app and its background service; your data in ~/.attention stays
//   attention doctor      check that your Claude Code can run the secretary
//   attention open        open the work window
"use strict";

const crypto = require("crypto");
const fs = require("fs");
const https = require("https");
const http = require("http");
const os = require("os");
const path = require("path");
const { spawn, spawnSync } = require("child_process");

const pkg = require("../package.json");
const RELEASE_TRUST=require("../release-trust.json");
const releaseVerifier=require("./release-verifier");
const REPOSITORY = process.env.ATTENTION_REPOSITORY || (pkg.attention && pkg.attention.repository) || "";
const HOME = os.homedir();
const DATA = path.join(HOME, ".attention");
const BACKUPS = path.join(DATA, "backups");
const LABEL = "ai.attention.host";
const PLIST = path.join(HOME, "Library", "LaunchAgents", LABEL + ".plist");
const APP_NAME = "Attention.app";
const UID = process.getuid();

// Messages follow the Mac's language (Chinese or English); ATTENTION_LANG=zh|en overrides it.
const LANG = (() => {
  if (["zh", "en"].includes(process.env.ATTENTION_LANG)) return process.env.ATTENTION_LANG;
  const out = spawnSync("/usr/bin/defaults", ["read", "-g", "AppleLanguages"], { encoding: "utf8" }).stdout || "";
  const first = (out.match(/"?([A-Za-z-]+)"?/g) || []).map(s => s.replace(/"/g, "")).find(s => s.length > 1) || "zh";
  return first.toLowerCase().startsWith("zh") ? "zh" : "en";
})();
const EN = {
  "发布签名尚未配置或验证失败，不安装。": "Release signing trust is unconfigured or verification failed; not installing.",
  "这个版本缺少独立签名清单，不安装。": "This release has no independently signed manifest; not installing.",
  "还没有配置发布仓库（package.json 里的 attention.repository）。": "No release repository is configured (attention.repository in package.json).",
  "读取发布信息失败：{error}": "Couldn't read the release: {error}",
  "这个版本没有适合你这台 Mac（{arch}）的安装包。": "This release has no build for your Mac ({arch}).",
  "这个版本缺少校验文件 SHA256SUMS，不安装。": "This release has no SHA256SUMS checksum file; not installing.",
  "下载 {name} …": "Downloading {name} …",
  "✓ {version} 已下载好，重启 Attention 就会装上。": "✓ {version} is downloaded. Restart Attention to install it.",
  "下载的文件和发布时的校验值对不上，可能被篡改或下载不完整，不安装。": "The download doesn't match the release's checksum; it may be tampered with or incomplete. Not installing.",
  "校验通过。": "Checksum OK.",
  "\n提示：attention 命令有新版本 {latest}（现在是 {current}），运行 npm install -g attention-secretary@latest 更新。": "\nTip: a newer attention command is available ({latest}, you have {current}). Update it with npm install -g attention-secretary@latest.",
  "正在解压并检查安装包 …": "Unpacking and checking the package …",
  "正在安装到 {path} …": "Installing to {path} …",
  "正在启动 Attention …": "Starting Attention …",
  "解压失败：{error}": "Couldn't unpack: {error}",
  "安装包里没有 Attention.app。": "The package has no Attention.app.",
  "安装包的签名检查没有通过，不安装。": "The package's signature check failed; not installing.",
  "秘书或执行者正在工作，等它们忙完这一轮再更新 …": "The secretary or an executor is working; waiting for it to finish its turn …",
  "等了 10 分钟它们还在忙，这次先不更新。稍后再运行一次。": "Still busy after 10 minutes; not updating now. Run it again later.",
  "后台服务启动失败：{error}": "Couldn't start the background service: {error}",
  "没找到 Claude Code 或 Codex。Attention 用你自己的 Claude Code 或 Codex 工作，请先装好其中一个并登录，比如 Claude Code：\n  curl -fsSL https://claude.ai/install.sh | bash\n  然后在终端运行 claude 完成登录，再运行 attention install。": "Neither Claude Code nor Codex was found. Attention runs on your own Claude Code or Codex; install one and sign in first, for example Claude Code:\n  curl -fsSL https://claude.ai/install.sh | bash\n  then run claude in Terminal to sign in, and run attention install again.",
  "\n第一次打开时，在工作窗口里选 Codex，窗口会检查它能不能运行秘书。": "\nWhen you first open Attention, choose Codex in the work window; it checks that Codex can run the secretary.",
  "Attention 只支持 macOS。": "Attention runs on macOS only.",
  "已经是最新版本 {version}。": "Already up to date ({version}).",
  "旧版本已备份到 ~/.attention/backups/{name}": "The previous version was backed up to ~/.attention/backups/{name}",
  "复制 Attention.app 失败。": "Couldn't copy Attention.app.",
  "✓ Attention {version} 已安装在 {path}": "✓ Attention {version} installed at {path}",
  "正在检查你的 Claude Code 能不能运行秘书 …": "Checking that your Claude Code can run the secretary …",
  "\n第一次启动时，在工作窗口的「秘书」页面里会看到 Claude 问是否信任这个文件夹，选 “Yes, I trust this folder” 回车即可。": "\nOn first start, Claude asks on the Secretary page of the work window whether to trust the folder; choose \"Yes, I trust this folder\" and press Return.",
  "\n按上面的提示处理好以后，在工作窗口里点「重新检查」，或运行 attention doctor。": "\nAfter fixing what's listed above, click \"Check again\" in the work window, or run attention doctor.",
  "没有可回退的旧版本。": "There's no previous version to go back to.",
  "✓ 已回退到 {version}": "✓ Rolled back to {version}",
  "✓ Attention 已移到废纸篓，后台服务已停止。": "✓ Attention moved to the Trash; the background service is stopped.",
  "你的数据还在 {path}，如果确定不要了，可以自己把这个文件夹移到废纸篓。": "Your data is still in {path}; if you're sure you don't need it, move that folder to the Trash yourself.",
  "还没有安装 Attention，先运行 attention install。": "Attention isn't installed; run attention install first.",
  "还没有安装 Attention。": "Attention isn't installed.",
  "用法：attention <install|update|rollback|uninstall|doctor|open>": "Usage: attention <install|update|rollback|uninstall|doctor|open>",
  "  install    安装 Attention（需要先装好并登录 Claude Code 或 Codex）": "  install    Install Attention (Claude Code or Codex must be installed and signed in)",
  "  update     更新到最新版本，数据保留": "  update     Update to the latest version, keeping your data",
  "提示：{path} 还有一份 Attention 没在用，可以把它移到废纸篓，数据不受影响。": "Note: there is another, unused copy of Attention at {path}. You can move it to the Trash; your data isn't affected.",
  "安装事务已结束，无需恢复。": "The installer transaction is already settled; no recovery is needed.",
  "已恢复中断的安装事务，数据未回退。": "The interrupted installer transaction was recovered; data was not rolled back.",
  "  recover    核对并恢复中断的安装事务": "  recover    Verify and recover an interrupted installer transaction",
  "  rollback   回到上一个版本": "  rollback   Go back to the previous version",
  "  uninstall  卸载，数据保留在 ~/.attention": "  uninstall  Uninstall; your data stays in ~/.attention",
  "  doctor     检查你的 Claude Code 能不能运行秘书": "  doctor     Check that your Claude Code can run the secretary",
  "  open       打开工作窗口": "  open       Open the work window",
};
function T(text, values = {}) {
  let out = LANG === "en" ? (EN[text] ?? text) : text;
  for (const [name, value] of Object.entries(values)) out = out.split("{" + name + "}").join(String(value));
  return out;
}
// The app's updater reads one JSON event per line instead of the terminal's words (`--progress`).
let progressEvents = false;
process.stdout.on("error", () => { progressEvents = false; });   // the app that read the events has closed
function emit(event) { if (progressEvents) process.stdout.write(JSON.stringify(event) + "\n"); }
function say(text) { if (!progressEvents) process.stdout.write((spinning ? "\r\x1b[K" : "") + text + "\n"); }
// A spinner for the slow steps, so the terminal doesn't look stuck. It runs in its own tiny process because most of
// these steps block this one (spawnSync, hashing). Without a terminal (CI, the app's updater) it just prints the line.
const SPINNER = `const label=process.argv[1],frames="⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏",start=Date.now();let i=0;
setInterval(()=>{const s=Math.floor((Date.now()-start)/1000);process.stdout.write("\\r\\x1b[K"+frames[i++%frames.length]+" "+label+(s>=5?" ("+s+"s)":""));},80);`;
let spinning = null;
function spin(label) {
  stopSpin();
  if (progressEvents) return;
  if (!process.stdout.isTTY) { say(label); return; }
  spinning = spawn(process.execPath, ["-e", SPINNER, label], { stdio: ["ignore", "inherit", "ignore"] });
}
function stopSpin() {
  if (!spinning) return;
  spinning.kill("SIGKILL"); spinning = null;
  process.stdout.write("\r\x1b[K");
}
process.on("exit", () => { if (spinning) spinning.kill("SIGKILL"); });
function fail(text) { throw new Error(text); }
function run(cmd, args, options = {}) {
  const result = spawnSync(cmd, args, { encoding: "utf8", ...options });
  return { ok: result.status === 0, out: (result.stdout || "").trim(), err: (result.stderr || "").trim() };
}
function tagged(stage, category, error) {
  const value = error instanceof Error ? error : new Error(String(error));
  value.attentionFailure = { stage, category };
  return value;
}
function failTagged(stage, category, text) { throw tagged(stage, category, new Error(text)); }
function networkUnavailable(error) {
  const text = error instanceof Error ? error.message : String(error || "");
  return /deadline exceeded|timeout|timed out|aborted|econn|enotfound|eai_again|network is unreachable|connection reset|socket hang up/i.test(text);
}
function writePrivateJson(file, value) {
  const temporary = file + ".tmp";
  fs.writeFileSync(temporary, JSON.stringify(value), { mode: 0o600 });
  fs.renameSync(temporary, file);
}
function backupReceipt(bundle) { return bundle + ".receipt.json"; }
function removeBackupReceipt(bundle) { fs.rmSync(backupReceipt(bundle), { force: true }); }

// ---- where things are --------------------------------------------------------------------------------------
const APP_DIRS = ["/Applications", path.join(HOME, "Applications")];
function installedCopies(dirs = APP_DIRS) { return dirs.map(dir => path.join(dir, APP_NAME)).filter(app => fs.existsSync(app)); }
// The program the background service runs, or null when there is none or it can't be read.
function serviceProgram(plist = PLIST) {
  try {
    if (!fs.existsSync(plist)) return null;
    const parsed = run("/usr/bin/plutil", ["-convert", "json", "-o", "-", plist], { timeout: 5000 });
    const body = parsed.ok ? JSON.parse(parsed.out) : null;
    return body && body.Label === LABEL && Array.isArray(body.ProgramArguments) ? String(body.ProgramArguments[0] || "") : null;
  } catch { return null; }
}
// With two copies (say npm put one in ~/Applications and a DMG one was dragged into /Applications), the one the
// background service runs is the one in use: update that one, not whichever folder comes first.
function installedApp(dirs = APP_DIRS, plist = PLIST) {
  const copies = installedCopies(dirs), program = serviceProgram(plist);
  return copies.find(app => program && program === backend(app)) || copies[0] || null;
}
function targetDir() {
  try { fs.accessSync("/Applications", fs.constants.W_OK); return "/Applications"; }
  catch { fs.mkdirSync(path.join(HOME, "Applications"), { recursive: true }); return path.join(HOME, "Applications"); }
}
function appVersion(app) {
  const result = run("/usr/bin/defaults", ["read", path.join(app, "Contents", "Info.plist"), "CFBundleShortVersionString"]);
  return result.ok ? result.out : "unknown";
}
function backend(app) { return path.join(app, "Contents", "Resources", "backend", "attention-backend"); }

// ---- GitHub releases -----------------------------------------------------------------------------------------
function checkedUrl(value) {
  const url=new URL(value);
  if(url.username || url.password || url.hash || !(url.protocol==="https:" || (url.protocol==="http:" && url.hostname==="127.0.0.1"))) throw Error("Invalid download URL");
  return url;
}
function get(value, asJson, redirects=0, maxBytes=asJson ? 1048576 : 1048576, deadline=Date.now()+30000) {
  return new Promise((resolve,reject)=>{
    let url;
    try {url=checkedUrl(value); if(redirects>5 || Date.now()>=deadline)throw Error("Download timeout/redirect limit");}
    catch(error){reject(error);return;}
    const request=(url.protocol==="http:"?http:https).get(url,{headers:{"User-Agent":"attention-installer",Accept:asJson?"application/vnd.github+json":"*/*"}},response=>{
      if([301,302,303,307,308].includes(response.statusCode) && response.headers.location){response.resume();return resolve(get(new URL(response.headers.location,url).href,asJson,redirects+1,maxBytes,deadline));}
      if(response.statusCode!==200){response.resume();return reject(Error(`HTTP ${response.statusCode}`));}
      const chunks=[];let bytes=0;
      response.on("data",chunk=>{bytes+=chunk.length;if(bytes>maxBytes){reject(Error("Response too large"));request.destroy();}else chunks.push(chunk);});
      response.on("error",reject);response.on("aborted",()=>reject(Error("Response aborted")));
      response.on("end",()=>{try{const body=Buffer.concat(chunks);resolve(asJson?JSON.parse(body.toString("utf8")):body);}catch(error){reject(error);}});
    });
    request.on("socket",socket=>socket.on("error",reject));
    const timer=setTimeout(()=>request.destroy(Error("Request deadline exceeded")),Math.max(1,deadline-Date.now()));
    request.on("close",()=>clearTimeout(timer));request.on("error",reject);
  });
}
async function downloadFile(value,file,redirects=0,deadline=Date.now()+120000,onProgress=null) {
  const url=checkedUrl(value);
  if(redirects>5 || Date.now()>=deadline)throw Error("Download timeout/redirect limit");
  return new Promise((resolve,reject)=>{
    const request=(url.protocol==="http:"?http:https).get(url,{headers:{"User-Agent":"attention-installer"}},response=>{
      if([301,302,303,307,308].includes(response.statusCode) && response.headers.location){response.resume();resolve(downloadFile(new URL(response.headers.location,url).href,file,redirects+1,deadline,onProgress));return;}
      if(response.statusCode!==200){response.resume();reject(Error(`HTTP ${response.statusCode}`));return;}
      const output=fs.createWriteStream(file,{flags:"wx",mode:0o600});const hash=crypto.createHash("sha256");let bytes=0;
      response.on("data",chunk=>{bytes+=chunk.length;if(bytes>512*1024*1024)request.destroy(Error("Package exceeds size limit"));else {hash.update(chunk);if(onProgress)onProgress(bytes);}});
      response.on("error",reject);response.on("aborted",()=>{output.destroy();reject(Error("Response aborted"));});
      output.on("error",reject);output.on("finish",()=>resolve(hash.digest("hex")));response.pipe(output);
    });
    request.on("socket",socket=>socket.on("error",reject));
    const timer=setTimeout(()=>request.destroy(Error("Download deadline exceeded")),Math.max(1,deadline-Date.now()));
    request.on("close",()=>clearTimeout(timer));request.on("error",reject);
  });
}
async function release(version) {
  if (!REPOSITORY) fail(T("还没有配置发布仓库（package.json 里的 attention.repository）。"));
  const url = version ? `https://api.github.com/repos/${REPOSITORY}/releases/tags/v${version.replace(/^v/, "")}`
                      : `https://api.github.com/repos/${REPOSITORY}/releases/latest`;
  try { return await get(url, true); }
  catch (error) { throw tagged("version_check", networkUnavailable(error) ? "network_unavailable" : "unknown", new Error(T("读取发布信息失败：{error}", { error: error.message }))); }
}
function newer(a, b) {
  const pa = String(a).replace(/^v/, "").split(".").map(Number), pb = String(b).replace(/^v/, "").split(".").map(Number);
  for (let i = 0; i < 3; i++) { if ((pa[i] || 0) !== (pb[i] || 0)) return (pa[i] || 0) > (pb[i] || 0); }
  return false;
}

// onProgress(received, total): bytes of the package so far, against the size the signed manifest promises.
async function download(info, onProgress=null) {
  const arch = process.arch === "arm64" ? "arm64" : "x86_64";
  const asset = (info.assets || []).find(a => a.name.endsWith(`-macos-${arch}.zip`));
  const sums = (info.assets || []).find(a => a.name === "SHA256SUMS");
  if (!asset) failTagged("version_check", "architecture_mismatch", T("这个版本没有适合你这台 Mac（{arch}）的安装包。", { arch }));
  if (!sums) failTagged("verify", "unknown", T("这个版本缺少校验文件 SHA256SUMS，不安装。"));
  const manifests=(info.assets || []).filter(a=>a.name==="release-manifest.json"),signatures=(info.assets || []).filter(a=>a.name==="release-manifest.sig");
  if(manifests.length!==1 || signatures.length!==1)failTagged("verify", "signature_failed", T("这个版本缺少独立签名清单，不安装。"));
  let signed;
  try {
    const bytes=await get(manifests[0].browser_download_url,false,0,16384),signature=await get(signatures[0].browser_download_url,false,0,512);
    if(!/^v?(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)$/.test(info.tag_name || ""))throw Error("Missing release tag");
    const manifest=releaseVerifier.verifyManifest(bytes,signature,RELEASE_TRUST,{version:info.tag_name});
    signed=releaseVerifier.artifact(manifest,asset.name,arch);
  }catch{failTagged("verify", "signature_failed", T("发布签名尚未配置或验证失败，不安装。"));}
  say(T("下载 {name} …", { name: asset.name }));
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "attention-"));
  try {
    if(!/^[A-Za-z0-9._-]+\.zip$/.test(asset.name))throw Error("Invalid package filename");
    const file = path.join(dir,asset.name);
    let sumText, actual;
    try {
      sumText=await get(sums.browser_download_url);
      actual=await downloadFile(asset.browser_download_url,file,0,Date.now()+600000,
        onProgress ? received=>onProgress(received,signed.bytes) : null);
    } catch (error) {
      throw error.attentionFailure ? error : tagged("download", networkUnavailable(error) ? "network_unavailable" : "download_failed", error);
    }
    const expected=sumText.toString("utf8").split("\n").map(line=>line.trim().split(/\s+/)).find(parts=>parts[1] && parts[1].replace(/^\*/,"")===asset.name);
    if(!expected || !/^[a-fA-F0-9]{64}$/.test(expected[0]) || expected[0].toLowerCase()!==actual || actual!==signed.sha256 || fs.statSync(file).size!==signed.bytes)failTagged("verify", "checksum_failed", T("下载的文件和发布时的校验值对不上，可能被篡改或下载不完整，不安装。"));
    say(T("校验通过。"));
    spin(T("正在解压并检查安装包 …"));
    const unzip=run("/usr/bin/ditto",["-x","-k",file,dir],{timeout:120000});
    if(!unzip.ok)failTagged("unpack", "install_failed", T("解压失败：{error}",{error:unzip.err}));
    const app=path.join(dir,APP_NAME);
    if(!fs.existsSync(app) || fs.lstatSync(app).isSymbolicLink())failTagged("unpack", "install_failed", T("安装包里没有 Attention.app。"));
    if(!run("/usr/bin/codesign",["--verify","--deep","--strict",app],{timeout:30000}).ok)failTagged("verify", "signature_failed", T("安装包的签名检查没有通过，不安装。"));
    stopSpin();
    return app;
  } catch(error) {stopSpin();fs.rmSync(dir,{recursive:true,force:true});throw error;}
}

// ---- the running app -----------------------------------------------------------------------------------------
function privatePath(file,max=16384) {
  for(let p=path.resolve(file);p!==path.dirname(p);p=path.dirname(p))if(fs.lstatSync(p).isSymbolicLink())throw Error("Symlinked private path");
  const st=fs.statSync(file);if(!st.isFile() || st.uid!==UID || (st.mode&0o077) || st.size>max)throw Error("Invalid private file");
}
function readEndpoint(file=path.join(DATA,"runtime","endpoint.json")) {
  privatePath(file);const e=JSON.parse(fs.readFileSync(file,"utf8"));const url=new URL(e.origin);
  if(url.protocol!=="http:" || url.hostname!=="127.0.0.1" || !url.port || url.pathname!=="/" || url.username || url.password || url.search || url.hash || e.origin!==url.origin
    || typeof e.ui_capability!=="string" || e.ui_capability.length<32 || typeof e.boot_id!=="string" || !e.boot_id || !Number.isInteger(e.pid) || e.pid<=0 || typeof e.process_identity!=="string" || !e.process_identity)throw Error("Invalid local endpoint");
  return e;
}
function localGet(endpoint,route) {
  return new Promise((resolve,reject)=>{
    const request=http.get(endpoint.origin+route,{agent:false,headers:{Authorization:"Bearer "+endpoint.ui_capability,Origin:endpoint.origin}},response=>{
      if(response.statusCode!==200){response.resume();reject(Error("Local state unavailable"));return;}
      const chunks=[];let n=0;response.on("data",c=>{n+=c.length;if(n>8*1024*1024){reject(Error("Local response too large"));request.destroy();}else chunks.push(c);});
      response.on("error",reject);response.on("aborted",()=>reject(Error("Local response aborted")));response.on("end",()=>{try{resolve(JSON.parse(Buffer.concat(chunks).toString()));}catch(e){reject(e);}});
    });
    request.on("socket",socket=>socket.on("error",reject));const timer=setTimeout(()=>request.destroy(Error("Local state timeout")),5000);
    request.on("close",()=>clearTimeout(timer));request.on("error",reject);
  });
}
// limit: seconds to wait (the terminal's update gives up after 10 minutes). The app's automatic install waits as long
// as it takes, but only for the background it started with: if that one is gone (the user quit), nothing is installed.
async function waitUntilIdle(limit=600, onWait=null) {
  const file=path.join(DATA,"runtime","endpoint.json");
  if(!fs.existsSync(file)){if(limit===Infinity)throw Error("The background stopped; not installing now");return;}
  const endpoint=readEndpoint(file),identity=await localGet(endpoint,"/v1/identity");
  if(identity.boot_id!==endpoint.boot_id || identity.pid!==endpoint.pid)throw Error("Local instance identity changed");
  for(let waited=0;limit===Infinity || waited<limit;waited+=5){
    const data=await localGet(endpoint,"/v1/terminals");
    if(!Array.isArray(data.terminals))throw Error("Malformed terminal status");
    const status=await localGet(endpoint,"/v1/status");
    if(!Array.isArray(status.runs))throw Error("Malformed run status");
    if(!data.terminals.some(t=>t.open && (!t.idle || t.queued || t.user_draft_pending || t.awaiting_submit)) && !status.runs.some(r=>['queued','running'].includes(r.state) && !data.terminals.some(t=>t.run_id===r.run_id && t.idle)))return;
    if(waited===0){say(T("秘书或执行者正在工作，等它们忙完这一轮再更新 …"));if(onWait)onWait();}
    await new Promise(r=>setTimeout(r,5000));
  }
  failTagged("wait_idle", "wait_timeout", T("等了 10 分钟它们还在忙，这次先不更新。稍后再运行一次。"));
}
function ownedPlist(app) {
  if(!fs.existsSync(PLIST))return null;
  privatePath(PLIST);
  const parsed=run("/usr/bin/plutil",["-convert","json","-o","-",PLIST],{timeout:5000});
  if(!parsed.ok)throw Error("Cannot inspect service descriptor");
  const body=JSON.parse(parsed.out),args=body.ProgramArguments || [],idx=args.indexOf("--root-dir");
  if(body.Label!==LABEL || args[0]!==backend(app) || idx<0 || args[idx+1]!==DATA)throw Error("Another installation owns the service");
  return body;
}
async function stop(app) {
  const descriptor=ownedPlist(app);
  const file=path.join(DATA,"runtime","endpoint.json");
  if(fs.existsSync(file)){
    readEndpoint(file);
    // --wait: stop and confirm it, and treat an endpoint left behind by a Host that already exited as stopped.
    const stopped=run(backend(app),["stop","--wait","--root-dir",DATA],{timeout:60000});
    if(!stopped.ok)throw Error(`Owned service could not be stopped (${stopped.err.split("\n").pop() || "no detail"}); not replacing app`);
  }
  if(descriptor){
    const result=run("/bin/launchctl",["bootout",`gui/${UID}/${LABEL}`],{timeout:10000});
    if(!result.ok && run("/bin/launchctl",["print",`gui/${UID}/${LABEL}`],{timeout:5000}).ok)throw Error("Service unload not confirmed");
    for(let waited=0;waited<15000 && run("/bin/launchctl",["print",`gui/${UID}/${LABEL}`],{timeout:5000}).ok;waited+=500)
      await new Promise(resolve=>setTimeout(resolve,500));   // bootout returns before the job is fully gone
  }
  // Never pkill by a broad command-line substring; unrelated UI/processes remain untouched.
}
function plistXml(app) {
  const args = [backend(app), "serve", "--root-dir", DATA, "--enable-model"];
  const esc = s => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  return `<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>${LABEL}</string>
<key>ProgramArguments</key><array>${args.map(a => `<string>${esc(a)}</string>`).join("")}</array>
<key>RunAtLoad</key><true/>
<key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
<key>ThrottleInterval</key><integer>30</integer>
<key>ProcessType</key><string>Background</string>
<key>EnvironmentVariables</key><dict><key>PATH</key><string>/usr/bin:/bin:/usr/sbin:/sbin</string><key>LANG</key><string>en_US.UTF-8</string></dict>
</dict></plist>
`;
}
function writeService(app) {
  fs.mkdirSync(path.dirname(PLIST), { recursive: true });
  if (fs.existsSync(PLIST)) {
    ownedPlist(app);
    // Keep the user's own options; only point the service at this app.
    const json = run("/usr/bin/plutil", ["-convert", "json", "-o", "-", PLIST]);
    if (json.ok) {
      const body = JSON.parse(json.out);
      body.ProgramArguments[0] = backend(app);
      const tmp = PLIST + ".tmp";
      fs.writeFileSync(tmp, JSON.stringify(body));
      if (run("/usr/bin/plutil", ["-convert", "xml1", tmp]).ok) { fs.renameSync(tmp, PLIST); fs.chmodSync(PLIST, 0o600); return; }
      fs.rmSync(tmp, { force: true });
    }
  }
  fs.writeFileSync(PLIST, plistXml(app), { mode: 0o600 });
}
async function start(app, prior, overrides={}) {
  const ops={run,endpoint:readEndpoint,identity:e=>localGet(e,"/v1/identity"),now:Date.now,
    delay:ms=>new Promise(resolve=>setTimeout(resolve,ms)),timeout:90000,...overrides};
  if(prior===undefined) {
    prior=null;
    if(fs.existsSync(path.join(DATA,"runtime","endpoint.json")))prior=ops.endpoint();
  }
  // Right after a bootout launchd can still be tearing the old job down and refuses the new one (5: Input/output
  // error) for a few seconds: try again before giving up.
  let boot;
  for(let attempt=0;attempt<6;attempt++) {
    boot=ops.run("/bin/launchctl",["bootstrap",`gui/${UID}`,PLIST],{timeout:10000});
    if(boot.ok)break;
    await ops.delay(2000);
  }
  if(!boot.ok)throw Error(`Background service registration failed (${boot.err || "launchctl bootstrap"}); startup not confirmed`);
  const deadline=ops.now()+ops.timeout;
  while(ops.now()<deadline) {
    try {
      const endpoint=ops.endpoint();
      if(prior && endpoint.boot_id===prior.boot_id)throw Error("Previous endpoint still present");
      const identity=await ops.identity(endpoint);
      if(identity.pid!==endpoint.pid || identity.boot_id!==endpoint.boot_id)throw Error("Started instance identity mismatch");
      const opened=ops.run("/usr/bin/open",[app],{timeout:10000});
      if(!opened.ok)throw Error("Verified background started but work window could not open");
      return endpoint;
    } catch(error) {
      if(error.message==="Verified background started but work window could not open")throw error;
    }
    await ops.delay(250);
  }
  throw Error("Background startup timed out; no new verified service endpoint");
}
function schemaCompatible(app) {
  const database=path.join(DATA,"runtime","runtime.sqlite3");
  if(!fs.existsSync(database))return;
  privatePath(database,512*1024*1024);
  const result=run("/usr/bin/sqlite3",["-readonly",database,"PRAGMA user_version;"],{timeout:5000});
  const metadata=path.join(app,"Contents/Resources/backend/build-info.json");
  if(!result.ok || !fs.existsSync(metadata))throw Error("Cannot verify package/database compatibility");
  const schema=Number(result.out),supported=JSON.parse(fs.readFileSync(metadata,"utf8")).runtime_schema_max;
  if(!Number.isInteger(schema)||!Number.isInteger(supported)||schema>supported)throw Error("Package cannot safely read current database; rollback blocked");
}
async function withInstallLock(action,root=DATA) {
  fs.mkdirSync(root,{recursive:true,mode:0o700});
  const directory=fs.lstatSync(root);
  if(!directory.isDirectory() || directory.isSymbolicLink() || directory.uid!==UID)throw Error("Invalid installer directory");
  const file=path.join(root,"installer-v2.lock");
  if(!fs.existsSync(file)) {
    const created=fs.openSync(file,"wx",0o600);fs.closeSync(created);
  }
  privatePath(file);
  const fd=fs.openSync(file,fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW || 0));
  try {
    const locked=spawnSync("/usr/bin/lockf",["-s","-t","0","3"],{stdio:["ignore","ignore","ignore",fd],timeout:5000});
    if(locked.status!==0)throw Error("Another installer owns the lock or locking is unavailable");
    // BSD flock attaches to the open-file description shared with the child. Parent
    // retains this descriptor through the action; OS releases it on exit/SIGKILL.
    return await action();
  } finally {fs.closeSync(fd);}
}
function journal(value) {
  const file=path.join(DATA,"installer-transaction.json"),temporary=file+".tmp";
  fs.writeFileSync(temporary,JSON.stringify(value),{mode:0o600});fs.renameSync(temporary,file);
}
const ACTIVE_TRANSACTION_PHASES = new Set(["preparing","copied","validated","stopping_old","moving_old","promoting","starting","recovering","restoring_old","restarting_old","recovery_failed"]);
function readTransaction(file=path.join(DATA,"installer-transaction.json")) {
  if(!fs.existsSync(file))return null;
  privatePath(file,65536);
  return JSON.parse(fs.readFileSync(file,"utf8"));
}
function transactionIssue(file=path.join(DATA,"installer-transaction.json")) {
  let saved;
  try { saved = readTransaction(file); }
  catch { return "Malformed installer transaction requires manual review"; }
  if(!saved) return null;
  if(saved?.format!==2) return "Malformed installer transaction requires manual review";
  if(["complete","recovered"].includes(saved.phase)) return null;
  if(saved.phase==="recovery_failed") return "The previous installer recovery failed and still needs review";
  if(ACTIVE_TRANSACTION_PHASES.has(saved.phase)) return "An interrupted installer transaction needs review before another operation";
  return "Unknown installer transaction requires manual review";
}
function bundleFingerprint(bundle) {
  const digest=crypto.createHash("sha256"),buffer=Buffer.alloc(65536);
  let bytes=0,entries=0;
  function walk(folder) {
    for(const name of fs.readdirSync(folder).sort()) {
      const file=path.join(folder,name),relative=path.relative(bundle,file),info=fs.lstatSync(file);
      if(++entries>30000)throw Error("Bundle fingerprint entry limit");
      digest.update(relative+"\0"+String(info.mode & 0o777)+"\0");
      if(info.isSymbolicLink()) {digest.update("link\0"+fs.readlinkSync(file)+"\0");}
      else if(info.isDirectory()) {digest.update("dir\0");walk(file);}
      else if(info.isFile()) {
        bytes+=info.size;if(bytes>1024*1024*1024)throw Error("Bundle fingerprint size limit");
        digest.update("file\0"+info.size+"\0");
        const fd=fs.openSync(file,"r");try{let n;while((n=fs.readSync(fd,buffer,0,buffer.length,null)))digest.update(buffer.subarray(0,n));}finally{fs.closeSync(fd);}
      } else throw Error("Unsupported bundle entry");
    }
  }
  if(fs.lstatSync(bundle).isSymbolicLink() || !fs.statSync(bundle).isDirectory())throw Error("Invalid bundle fingerprint root");
  walk(bundle);return digest.digest("hex");
}
function writeBackupReceipt(bundle, metadata = {}) {
  if(fs.lstatSync(bundle).isSymbolicLink() || !fs.statSync(bundle).isDirectory())throw Error("Invalid backup bundle");
  const reason=["replace","rollback"].includes(metadata.reason) ? metadata.reason : "replace";
  const body={
    schema:1,
    bundle:path.basename(bundle),
    created_at:typeof metadata.created_at==="string" ? metadata.created_at : new Date().toISOString(),
    reason,
    version:appVersion(bundle),
    fingerprint:bundleFingerprint(bundle),
  };
  writePrivateJson(backupReceipt(bundle),body);
  return body;
}
function readBackupReceipt(bundle, fingerprint = bundleFingerprint) {
  try {
    if(fs.lstatSync(bundle).isSymbolicLink() || !fs.statSync(bundle).isDirectory())return null;
    const file=backupReceipt(bundle);
    if(!fs.existsSync(file))return null;
    privatePath(file,65536);
    const body=JSON.parse(fs.readFileSync(file,"utf8"));
    if(body?.schema!==1 || body.bundle!==path.basename(bundle) || !["replace","rollback"].includes(body.reason)
      || typeof body.created_at!=="string" || !Date.parse(body.created_at)
      || typeof body.fingerprint!=="string" || !/^[0-9a-f]{64}$/.test(body.fingerprint))return null;
    if(fingerprint(bundle)!==body.fingerprint)return null;
    return body;
  } catch {
    return null;
  }
}
function trustedBackups(directory=BACKUPS, fingerprint=bundleFingerprint) {
  if(!fs.existsSync(directory))return [];
  return fs.readdirSync(directory).filter(name => /^Attention-[A-Za-z0-9._-]+\.app$/.test(name) && !name.includes("failed-new"))
    .map(name => path.join(directory,name))
    .map(bundle => ({bundle,receipt:readBackupReceipt(bundle,fingerprint)}))
    .filter(value => value.receipt)
    .sort((a,b) => a.receipt.created_at.localeCompare(b.receipt.created_at) || a.bundle.localeCompare(b.bundle))
    .map(value => value.bundle);
}
async function recoverBundle(state,ops) {
  if(!state || state.format!==2 || typeof state.had_old!=="boolean" || !["preparing","copied","validated","stopping_old","moving_old","promoting","starting","recovering","restoring_old","restarting_old","recovery_failed"].includes(state.phase))throw Error("Unknown installer transaction requires manual review");
  const fingerprint=ops.fingerprint || bundleFingerprint;
  const targetExists=fs.existsSync(state.target),backupExists=fs.existsSync(state.backup);
  const targetHash=targetExists?fingerprint(state.target):null;
  const backupHash=backupExists?fingerprint(state.backup):null;
  if(targetExists && targetHash!==state.old_hash && targetHash!==state.new_hash)throw Error("Current bundle identity changed; recovery blocked");
  if(backupExists && (!state.had_old || backupHash!==state.old_hash))throw Error("Backup identity changed; recovery blocked");
  if(backupExists && targetHash===state.old_hash)throw Error("Ambiguous duplicate original layout; recovery blocked");
  if(targetHash===state.new_hash && fs.existsSync(state.backup+".failed-new"))throw Error("Failed bundle path already occupied");
  if(state.had_old) {
    const previous=backupExists?state.backup:targetHash===state.old_hash?state.target:null;
    if(!previous)throw Error("Original bundle missing; recovery needs review");
    ops.verify(previous);if(ops.compatible)ops.compatible(previous);
  }
  if(targetHash===state.new_hash)ops.verify(state.target);
  const preStop=["preparing","copied","validated"].includes(state.phase);
  if(preStop && state.had_old && targetHash!==state.old_hash)throw Error("Pre-stop transaction layout changed");
  const startRecovered=ops.startRecovered || ops.start;
  const saved={...state};const persist=phase=>{saved.phase=phase;ops.journal({...saved});};
  // Before stop, leave the original service alone and only settle the journal.
  if(preStop){persist("recovered");return {recovered:true,original_restored:state.had_old};}
  persist("recovering");
  try {
    if(targetHash===state.new_hash) {
      const failed=state.backup+".failed-new";
      if(fs.existsSync(failed))throw Error("Failed bundle path already occupied");
      await ops.stop(state.target);ops.move(state.target,failed);
    }
    if(backupExists){persist("restoring_old");ops.move(state.backup,state.target);if(ops.forgetBackup)ops.forgetBackup(state.backup);}
    if(state.had_old && !preStop){persist("restarting_old");await startRecovered(state.target);}
    persist("recovered");return {recovered:true,original_restored:state.had_old};
  } catch(error) {persist("recovery_failed");throw error;}
}
async function replaceBundle(fresh,target,backup,ops) {
  let moved=false,promoted=false,oldStopped=false;
  const staging=target+`.staging-${process.pid}`;
  if(fs.existsSync(staging)||fs.existsSync(backup))throw Error("Transaction path already exists");
  const state={format:2,fresh,target,backup,staging,phase:"preparing",had_old:fs.existsSync(target)};
  const startPromoted=ops.startPromoted || ops.start;
  const startRecovered=ops.startRecovered || ops.start;
  if(ops.fingerprint){state.old_hash=state.had_old?ops.fingerprint(target):null;state.new_hash=ops.fingerprint(fresh);}
  const persist=phase=>{state.phase=phase;ops.journal({...state});};
  try {
    persist("preparing");
    ops.copy(fresh,staging);persist("copied");
    ops.verify(staging); if(ops.compatible)ops.compatible(staging);
    persist("validated");
    if(ops.beforeReplace){persist("stopping_old");await ops.beforeReplace(target);oldStopped=fs.existsSync(target);}
    if(fs.existsSync(target)){persist("moving_old");ops.move(target,backup);moved=true;if(ops.recordBackup)ops.recordBackup(backup,{reason:ops.backupReason || "replace"});}
    persist("promoting");ops.move(staging,target);promoted=true;
    persist("starting");await startPromoted(target);persist("complete");return {backup:moved?backup:null};
  } catch(error) {
    persist("recovering");
    try {
      if(promoted) {await ops.stop(target);ops.move(target,backup+".failed-new");}
      if(moved) {if(ops.compatible)ops.compatible(backup);ops.move(backup,target);if(ops.forgetBackup)ops.forgetBackup(backup);await startRecovered(target);}
      else if(oldStopped && fs.existsSync(target)) {await startRecovered(target);}
      persist("recovered");
    } catch(recovery) {persist("recovery_failed");throw Error(`Update failed (${error.message}); recovery needs review: ${recovery.message}`);}
    throw error;
  }
}
function moveToBackup(app) {
  fs.mkdirSync(BACKUPS, { recursive: true });
  const name = `Attention-${appVersion(app)}-${new Date().toISOString().replace(/[:.]/g, "-")}.app`;
  if(!run("/bin/mv", [app, path.join(BACKUPS, name)],{timeout:30000}).ok)throw Error("Backup move failed; not continuing");
  return name;
}
// Can Attention start the user's Claude Code (command there, recent enough)? Sign-in and model are Claude's own:
// it shows them in the secretary's terminal.
function doctor(app, label) {
  const args = ["check"];
  if (label) spin(label);
  const result = spawnSync(backend(app), args, { encoding: "utf8", stdio: ["inherit", "pipe", "pipe"] });
  stopSpin();
  process.stdout.write(result.stdout || ""); process.stderr.write(result.stderr || "");
  return result.status === 0;
}

// ---- commands ------------------------------------------------------------------------------------------------
function hasCommand(name) { const found = run("/bin/zsh", ["-lic", `command -v ${name}`]); return found.ok && !!found.out; }
// Attention runs on the user's own Claude Code or Codex; at least one must be there.
function needAgent() {
  const tools = { claude: hasCommand("claude"), codex: hasCommand("codex") };
  if (!tools.claude && !tools.codex) {
    fail(T("没找到 Claude Code 或 Codex。Attention 用你自己的 Claude Code 或 Codex 工作，请先装好其中一个并登录，比如 Claude Code：\n  curl -fsSL https://claude.ai/install.sh | bash\n  然后在终端运行 claude 完成登录，再运行 attention install。"));
  }
  return tools;
}
function ensureTransactionSettled(file=path.join(DATA,"installer-transaction.json")) {
  const issue=transactionIssue(file);
  if(issue)throw Error(issue);
}
// The window app of an installed copy, if it's running. Matched by its exact executable path.
function windowProcesses(app, runner=run) {
  const executable=path.join(app,"Contents","MacOS","Attention");
  // -a: when the update starts from the app, the app is this process's ancestor, which pgrep otherwise leaves out.
  const found=runner("/usr/bin/pgrep",["-a","-f","^"+executable.replace(/[.*+?^${}()|[\]\\]/g,"\\$&")+"( |$)"],{timeout:5000});
  return found.ok ? found.out.split("\n").map(Number).filter(pid=>Number.isInteger(pid) && pid>0 && pid!==process.pid) : [];
}
// After the app is replaced, a window app still running is the old version: it would stay on screen and never run
// the new one's start-up (which also resumes the work the update paused). Close it so start() opens the new one.
// SIGTERM skips its quit dialog and doesn't stop the background service.
async function closeOldWindow(pids, alive=pid=>{try{process.kill(pid,0);return true;}catch{return false;}}) {
  for(const pid of pids){try{process.kill(pid,"SIGTERM");}catch{}}
  for(let waited=0;waited<5000 && pids.some(alive);waited+=200)await new Promise(resolve=>setTimeout(resolve,200));
}
// waitForever: the app's automatic install, which waits for the secretary to be idle however long that takes and
// says when it starts (the app covers its window only then).
function bundleOperations(current, {waitForever=false}={}) {
  let oldWindow=[];
  return {
    journal,compatible:schemaCompatible,fingerprint:bundleFingerprint,
    backupReason:"replace",
    async beforeReplace(){if(current){ownedPlist(current);
      await waitUntilIdle(waitForever?Infinity:600,()=>emit({event:"waiting"}));
      emit({event:"installing"});
      oldWindow=windowProcesses(current);await stop(current);}},
    copy(source,dest){if(!run("/usr/bin/ditto",[source,dest],{timeout:120000}).ok)throw Error("Copy failed");},
    move(source,dest){fs.renameSync(source,dest);},
    verify(app){if(!run("/usr/bin/codesign",["--verify","--deep","--strict",app],{timeout:30000}).ok)throw Error("Staged signature failed");},
    recordBackup(bundle,metadata){writeBackupReceipt(bundle,metadata);},
    forgetBackup(bundle){removeBackupReceipt(bundle);},
    async startPromoted(app){writeService(app);await closeOldWindow(oldWindow);await start(app);},
    async startRecovered(app){writeService(app);await closeOldWindow(oldWindow);try{await start(app);}catch(error){throw tagged("restore_service","restore_failed",error);}},
    stop,
  };
}
async function rollbackBundle(previous,target,backup,ops) {
  if(previous===target || previous===backup)throw Error("Rollback paths must be distinct");
  return replaceBundle(previous,target,backup,ops);
}
// Put a verified app in place of the installed one (stopping and backing up the old one) and start it.
async function replaceInstalled(fresh, current, options={}) {
  const target = path.join(current ? path.dirname(current) : targetDir(), APP_NAME);
  fs.mkdirSync(BACKUPS,{recursive:true,mode:0o700});
  const backup=path.join(BACKUPS,`Attention-${current?appVersion(current):"new"}-${Date.now()}.app`);
  const ops=bundleOperations(current, options),record=ops.journal;
  // The spinner follows the transaction: installing, then starting the new copy.
  ops.journal=state=>{record(state);emit({event:"phase",phase:state.phase});if(state.phase==="starting")spin(T("正在启动 Attention …"));};
  spin(T("正在安装到 {path} …",{path:path.dirname(target)}));
  try { await replaceBundle(fresh,target,backup,ops); } finally { stopSpin(); }
  return target;
}
// The app's update, in two steps: download and verify the new version while the user keeps working, then install it
// when they choose to restart. Only the newest download is kept, in ~/.attention/updates.
const UPDATES = path.join(DATA, "updates");
async function downloadUpdate(version) {
  const current = installedApp();
  if (!current) fail(T("还没有安装 Attention。"));
  const info = await release(version);
  const latest = String(info.tag_name || "").replace(/^v/, "");
  if (!newer(latest, appVersion(current))) { emit({event:"up_to_date",version:appVersion(current)}); say(T("已经是最新版本 {version}。", { version: appVersion(current) })); return; }
  ensureTransactionSettled();
  let reported = 0;
  const fresh = await download(info, (received, total) => {
    if (received < total && Date.now() - reported < 250) return;
    reported = Date.now(); emit({event:"progress", received, total});
  });
  try {
    fs.rmSync(UPDATES, {recursive:true, force:true});
    const app = path.join(UPDATES, latest, APP_NAME);
    fs.mkdirSync(path.dirname(app), {recursive:true, mode:0o700});
    if (!run("/usr/bin/ditto", [fresh, app], {timeout:120000}).ok) throw Error("Could not keep the downloaded update");
    writePrivateJson(path.join(UPDATES, "ready.json"), {version: latest, app, fingerprint: bundleFingerprint(app)});
  } finally { fs.rmSync(path.dirname(fresh), {recursive:true, force:true}); }
  emit({event:"ready", version: latest});
  say(T("✓ {version} 已下载好，重启 Attention 就会装上。", { version: latest }));
}
// The downloaded app, checked again: the same bytes that were verified, still validly signed.
function downloadedUpdate(version, updates=UPDATES) {
  const file = path.join(updates, "ready.json");
  if (!fs.existsSync(file)) throw Error("No downloaded update");
  privatePath(file);
  const ready = JSON.parse(fs.readFileSync(file, "utf8")), wanted = String(version || "").replace(/^v/, "");
  const app = path.join(updates, String(ready.version), APP_NAME);
  if (ready.version !== wanted || ready.app !== app || !fs.existsSync(app) || fs.lstatSync(app).isSymbolicLink() || bundleFingerprint(app) !== ready.fingerprint)
    throw Error("The downloaded update changed; download it again");
  if (!run("/usr/bin/codesign", ["--verify","--deep","--strict",app], {timeout:30000}).ok) throw Error("The downloaded update failed its signature check");
  return app;
}
async function installDownloaded(version) {
  const current = installedApp();
  if (!current) fail(T("还没有安装 Attention。"));
  const fresh = downloadedUpdate(version);
  if (!newer(version, appVersion(current))) throw Error("The downloaded update is not newer than the installed app");
  ensureTransactionSettled();
  await replaceInstalled(fresh, current, {waitForever: true});
  fs.rmSync(UPDATES, {recursive:true, force:true});
}
async function install(version, mustBeNewer,fromApp=false) {
  if (process.platform !== "darwin") fail(T("Attention 只支持 macOS。"));
  const tools = fromApp ? null : needAgent();
  const current = installedApp();
  const unused = installedCopies().filter(app => app !== current);
  if (current && unused.length) say(T("提示：{path} 还有一份 Attention 没在用，可以把它移到废纸篓，数据不受影响。", { path: unused.join(", ") }));
  try {
    const info = await release(version);
    const latest = String(info.tag_name || "").replace(/^v/, "");
    if (current && mustBeNewer && !newer(latest, appVersion(current))) { say(T("已经是最新版本 {version}。", { version: appVersion(current) })); return; }
    ensureTransactionSettled();
    const fresh = await download(info);
    let target;
    try { target = await replaceInstalled(fresh, current); }
    finally { fs.rmSync(path.dirname(fresh),{recursive:true,force:true}); }
  say(T("✓ Attention {version} 已安装在 {path}", { version: latest, path: target }));
  if(fromApp)return; // app update never triggers an extra paid model probe
  if (!tools.claude) {
    say(T("\n第一次打开时，在工作窗口里选 Codex，窗口会检查它能不能运行秘书。"));
    return;
  }
  if (doctor(target, T("正在检查你的 Claude Code 能不能运行秘书 …"))) {
    say(T("\n第一次启动时，在工作窗口的「秘书」页面里会看到 Claude 问是否信任这个文件夹，选 “Yes, I trust this folder” 回车即可。"));
  } else {
    say(T("\n按上面的提示处理好以后，在工作窗口里点「重新检查」，或运行 attention doctor。"));
  }
  } catch (error) {
    throw error;
  }
}
async function recover() {
  const file=path.join(DATA,"installer-transaction.json");
  if(!fs.existsSync(file))throw Error("No interrupted installer transaction");
  privatePath(file,65536);const saved=JSON.parse(fs.readFileSync(file,"utf8"));
  if(["complete","recovered"].includes(saved?.phase)){say(T("安装事务已结束，无需恢复。"));return;}
  const targets=[path.join("/Applications",APP_NAME),path.join(HOME,"Applications",APP_NAME)];
  if(!saved || saved.format!==2 || !targets.includes(saved.target) || typeof saved.backup!=="string" || path.dirname(saved.backup)!==BACKUPS || !/^Attention-[A-Za-z0-9._-]+\.app$/.test(path.basename(saved.backup)) || typeof saved.staging!=="string" || !saved.staging.startsWith(saved.target+".staging-") || !/^\d+$/.test(saved.staging.slice((saved.target+".staging-").length)) || typeof saved.new_hash!=="string" || !/^[0-9a-f]{64}$/.test(saved.new_hash) || (saved.had_old && !/^[0-9a-f]{64}$/.test(saved.old_hash || "")))throw Error("Installer recovery metadata/paths need review");
  const ops=bundleOperations(null);
  ops.startRecovered=async app=>{
    ownedPlist(app);
    if(fs.existsSync(path.join(DATA,"runtime","endpoint.json"))){
      const e=readEndpoint();try{const identity=await localGet(e,"/v1/identity");if(identity.pid===e.pid && identity.boot_id===e.boot_id)return;}catch{}
    }
    await stop(app);writeService(app);await start(app);
  };
  await recoverBundle(saved,ops);say(T("已恢复中断的安装事务，数据未回退。"));
}
async function rollback() {
  ensureTransactionSettled();
  const backups = trustedBackups(BACKUPS);
  if (!backups.length) fail(T("没有可回退的旧版本。"));
  const current = installedApp();
  const previous = backups[backups.length - 1];
  if(fs.lstatSync(previous).isSymbolicLink())throw Error("Symlinked previous bundle refused");
  const target = current || path.join(targetDir(), APP_NAME);
  const ops=bundleOperations(current);ops.backupReason="rollback";
  const backup=path.join(BACKUPS,`Attention-${current?appVersion(current):"new"}-${Date.now()}-before-rollback.app`);
  await rollbackBundle(previous,target,backup,ops);
  say(T("✓ 已回退到 {version}", { version: appVersion(target) }));
}
async function uninstall() {
  ensureTransactionSettled();
  const current = installedApp();
  if(!current && fs.existsSync(PLIST))throw Error("Service ownership is unknown; not uninstalling another instance");
  if(current){ownedPlist(current);await stop(current);}
  const trash = path.join(HOME, ".Trash");
  if (fs.existsSync(PLIST) && !run("/bin/mv", [PLIST, path.join(trash, `${LABEL}-${Date.now()}.plist`)],{timeout:30000}).ok)throw Error("Service descriptor move failed; uninstall incomplete");
  if (current && !run("/bin/mv", [current, path.join(trash, `Attention-${Date.now()}.app`)],{timeout:30000}).ok)throw Error("Application move failed; uninstall incomplete");
  say(T("✓ Attention 已移到废纸篓，后台服务已停止。"));
  say(T("你的数据还在 {path}，如果确定不要了，可以自己把这个文件夹移到废纸篓。", { path: DATA }));
}

// The `attention` command itself is the npm package and doesn't update with the app. Say so when npm has a newer one.
// Quiet on any failure: this never gets in the way of an install.
async function cliUpdateHint(fetch=get) {
  try {
    const latest=(await fetch("https://registry.npmjs.org/attention-secretary/latest",true,0,262144,Date.now()+5000)).version;
    if(typeof latest==="string" && newer(latest,pkg.version))
      say(T("\n提示：attention 命令有新版本 {latest}（现在是 {current}），运行 npm install -g attention-secretary@latest 更新。",{latest,current:pkg.version}));
  } catch {}
}
async function main() {
  const [command, ...rest] = process.argv.slice(2);
  const flag = name => { const i = rest.indexOf(name); return i >= 0 ? rest[i + 1] : undefined; };
  switch (command) {
    case "install": await withInstallLock(()=>install(flag("--version"), false)); return cliUpdateHint();
    case "update": {
      const selected=flag("--from-app");
      if(selected && selected!==installedApp())throw Error("Update target is not this installed app");
      progressEvents = rest.includes("--progress");
      if(rest.includes("--download")) return withInstallLock(()=>downloadUpdate(flag("--version")));
      if(rest.includes("--install-downloaded")) return withInstallLock(()=>installDownloaded(flag("--version")));
      await withInstallLock(()=>install(flag("--version"), true,!!selected));
      if(!selected) await cliUpdateHint();   // the app's own update button runs the copy inside the app
      return;
    }
    case "recover": return withInstallLock(()=>recover());
    case "rollback": return withInstallLock(()=>rollback());
    case "uninstall": return withInstallLock(()=>uninstall());
    case "doctor": { const app = installedApp(); if (!app) fail(T("还没有安装 Attention，先运行 attention install。")); process.exit(doctor(app, T("正在检查你的 Claude Code 能不能运行秘书 …")) ? 0 : 2); }
    case "open": { const app = installedApp(); if (!app) fail(T("还没有安装 Attention。")); run("/usr/bin/open", [app]); return; }
    case "--version": case "-v": say(pkg.version); return;
    default:
      say(T("用法：attention <install|update|rollback|uninstall|doctor|open>"));
      say(T("  install    安装 Attention（需要先装好并登录 Claude Code 或 Codex）"));
      say(T("  update     更新到最新版本，数据保留"));
      say(T("  recover    核对并恢复中断的安装事务"));
      say(T("  rollback   回到上一个版本"));
      say(T("  uninstall  卸载，数据保留在 ~/.attention"));
      say(T("  doctor     检查你的 Claude Code 能不能运行秘书"));
      say(T("  open       打开工作窗口"));
      if (command && command !== "help" && command !== "--help") process.exit(1);
  }
}
if (require.main === module) main().catch(error => {emit({event:"failed",message:error.message});process.stderr.write("✗ "+error.message+"\n");process.exitCode=1;});
else module.exports = { downloadUpdate, downloadedUpdate, installDownloaded, waitUntilIdle, installedApp, installedCopies, download, newer, plistXml, get, checkedUrl, readEndpoint, localGet, replaceBundle, start, rollbackBundle, ensureTransactionSettled, withInstallLock, recoverBundle, bundleFingerprint, writeBackupReceipt, readBackupReceipt, trustedBackups, spin, stopSpin, say, cliUpdateHint, windowProcesses, closeOldWindow };
