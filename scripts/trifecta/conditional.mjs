// Input and output use the lexicographic order of ordered triples of distinct runners.
// Browser-compatible, with no API call, clock, odds or post-race data.
export function conditional(p, n, mode, beta) {
  const block = (n-1)*(n-2);
  if (!Number.isInteger(n) || n < 5 || n > 18 || p.length !== n*block ||
      p.some(x => !Number.isFinite(x) || x <= 0) ||
      Math.abs(p.reduce((a,b) => a+b, 0)-1) > 1e-9) throw Error('Invalid forecast');
  if (mode === 'live') return p.slice();
  if (mode !== 'pre' || beta.length !== 8 || !beta.every(Number.isFinite)) {
    throw Error('Unknown mode or parameters');
  }
  const win = new Float64Array(n);
  p.forEach((v, a) => {win[Math.floor(a/block)] += v;});
  const first = win.indexOf(Math.max(...win));
  const log = win.map(w => Math.log(n*w));
  function effect(r, offset, i) {
    return log[r]*(beta[offset]+(i===first ? beta[offset+2] : 0)) +
      (r===first ? beta[offset+1] : 0);
  }
  const out = [];
  for (let i=0; i<n; i++) {
    const from = out.length;
    let sum = 0;
    for (let j=0; j<n; j++) if (j!==i) {
      for (let k=0; k<n; k++) if (k!==i && k!==j) {
        const v = p[out.length]*Math.exp(effect(j,0,i)+effect(k,4,i));
        out.push(v);
        sum += v;
      }
    }
    if (!(sum > 0 && Number.isFinite(sum))) throw Error('Invalid normalization');
    for (let a=from; a<out.length; a++) out[a] *= win[i]/sum;
  }
  return out;
}

// Use the same corrected distribution for every displayed market.
export function markets(p,n) {
  const win = new Float64Array(n), top2 = new Float64Array(n), top3 = new Float64Array(n);
  const exacta = new Float64Array(n*n), quinella = new Float64Array(n*n);
  const trio = new Float64Array(n*n*n), wide = new Float64Array(n*n);
  let f = 0;
  const pair = (i,j) => Math.min(i,j)*n+Math.max(i,j);
  for (let i=0; i<n; i++) for (let j=0; j<n; j++) if (i!==j) {
    for (let k=0; k<n; k++) if (k!==i && k!==j) {
      const v = p[f++];
      win[i]+=v;
      top2[i]+=v; top2[j]+=v;
      top3[i]+=v; top3[j]+=v; top3[k]+=v;
      exacta[i*n+j]+=v;
      quinella[pair(i,j)]+=v;
      wide[pair(i,j)]+=v; wide[pair(j,k)]+=v; wide[pair(k,i)]+=v;
      const low = Math.min(i,j,k), high = Math.max(i,j,k);
      trio[(low*n+(i+j+k-low-high))*n+high]+=v;
    }
  }
  return [p,win,top2,top3,exacta,quinella,trio,wide];
}
