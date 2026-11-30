// Runs the app's Markdown renderer (secretary.js) against a file with a minimal fake DOM and prints the HTML it built.
const fs = require("fs");
const js = fs.readFileSync(process.argv[2], "utf8");
const src = js.slice(js.indexOf("  // Copying commands"), js.indexOf("  async function artifact("));
class N { constructor(tag){ this.tag=tag; this.children=[]; this.attrs={}; this._text=null; }
  append(...xs){ for(const x of xs){ if(x.tag==="#frag") this.children.push(...x.children); else this.children.push(x);} }
  set textContent(v){ this._text=String(v); this.children=[]; } set className(v){ this.attrs.class=v; }
  set href(v){ this.attrs.href=v; } set target(v){ this.attrs.target=v; } set rel(v){}
  set type(v){} addEventListener(){} set title(v){}
  get lastChild(){ return this.children[this.children.length-1]; }
  html(){ if(this.tag==="#text") return this._text.replace(/</g,"&lt;"); const inner=(this._text!=null?this._text.replace(/</g,"&lt;"):"")+this.children.map(c=>c.html()).join(""); if(this.tag==="#frag") return inner; const a=Object.entries(this.attrs).map(([k,v])=>` ${k}="${v}"`).join(""); return `<${this.tag}${a}>${inner}</${this.tag}>`; } }
const document = { createElement:t=>new N(t), createTextNode:t=>{const n=new N("#text"); n._text=String(t); return n;}, createDocumentFragment:()=>new N("#frag") };
const node = (tag, value, cls) => { const el = document.createElement(tag); if(value !== undefined) el.textContent = String(value); if(cls) el.className = cls; return el; };
const language = process.argv[4] || "zh";
const window = {};
new Function("window", fs.readFileSync(require("path").join(require("path").dirname(process.argv[2]), "strings.js"), "utf8"))(window);
const translation = js.slice(js.indexOf("  function t("), js.indexOf("  const localized"));
const renderMarkdown = new Function("document", "node", "window", "lang", translation + src + "; return renderMarkdown;")(document, node, window, language);
console.log(renderMarkdown(fs.readFileSync(process.argv[3],"utf8")).html().replace(/></g,">\n<"));
