// The window drops bare mouse moves before they reach the tool: Claude asks for every move, and each one used to be
// a request to the Host that wheel scrolls had to queue behind.
const fs=require('fs'), assert=require('assert');
const source=fs.readFileSync(process.argv[2],'utf8');
const start=source.indexOf('  function withoutBareMouseMoves(');
const snippet=source.slice(start,source.indexOf('\n  }\n',start)+4);
const strip=new Function(snippet+'; return withoutBareMouseMoves;')();
assert.equal(strip('\x1b[<35;10;5M'),'');                       // a move with no button
assert.equal(strip('\x1b[<39;10;5M\x1b[<51;11;5M'),'');         // with Shift / Ctrl held
assert.equal(strip('\x1b[<32;10;5M'),'\x1b[<32;10;5M');          // a drag (button held) still selects
assert.equal(strip('\x1b[<64;10;5M'),'\x1b[<64;10;5M');          // wheel up
assert.equal(strip('\x1b[<65;10;5M'),'\x1b[<65;10;5M');          // wheel down
assert.equal(strip('\x1b[<0;10;5M\x1b[<0;10;5m'),'\x1b[<0;10;5M\x1b[<0;10;5m');   // click
assert.equal(strip('\x1b[<35;1;1Mhi\x1b[<64;2;2M\x1b[<35;3;3M'),'hi\x1b[<64;2;2M');
assert.equal(strip('plain text 35;10;5M'),'plain text 35;10;5M');
console.log('mouse: bare moves dropped; clicks, drags, wheel and text kept');
