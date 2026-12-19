import {readFileSync} from 'node:fs';
import {conditional,markets} from './conditional.mjs';

const params = JSON.parse(readFileSync(new URL('selected.json', import.meta.url)));
const rows = JSON.parse(readFileSync(0,'utf8'));
for (const [name,n,mode,p] of rows) {
  const adjusted = conditional(p,n,mode,params[name]);
  const values = markets(adjusted,n).map(a => Float64Array.from(a));
  for (const x of values) process.stdout.write(Buffer.from(x.buffer));
}
