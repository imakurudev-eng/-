// Both experiments run outside the Pages bundle. No current race result fields.
import fs from 'node:fs'
import {predictRace as frozenBoat} from '../../boatrace/frozen/race-model-v6.mjs'
import {ratingFeatures} from '../../boatrace/ratings.mjs'
import {CLASS_MAP, assembleModelContext, predictRace as boat} from '../../boatrace/race-model.mjs'
import {COND_CODE, GRADE_ORD, SEX_CODE, SURF_CODE, logPrizeVal, predictRace as turf} from '../../jra/race-model.mjs'

const {app, races} = JSON.parse(fs.readFileSync(0, 'utf8'))
const read = name => JSON.parse(fs.readFileSync(app+'/data/'+name+'.json'))
const model = read('model_params')
const isBoat = app === 'boatrace'
const ratios = JSON.parse(fs.readFileSync(new URL('./b1.json', import.meta.url)))
const branches = '群馬 埼玉 東京 東京 東京 静岡 愛知 愛知 三重 福井 滋賀 大阪 兵庫 徳島 香川 岡山 広島 山口 山口 福岡 福岡 福岡 佐賀 長崎'.split(' ')
const data = isBoat && read('boatrace_data')
const features = isBoat && read('racer_features')
const local = isBoat && read('local_affinity')
const direct = isBoat && read('local_course_counts')
const racers = isBoat && new Map(data.racers.map(r=>[r[0],r]))

// Only the public board opts in. The frozen B1 trial still requires all six histories.
function validFallback(entries) {
  return entries.every(e => e.length >= 13 &&
      Number.isInteger(e[1]) && e[1] >= 1000 && e[1] <= 9999 &&
      typeof e[2] === 'string' && e[2].trim() && typeof e[3] === 'string' && Object.hasOwn(CLASS_MAP,e[3]) &&
      typeof e[8] === 'string' &&
      [4,6].every(k=>Number.isInteger(e[k]) && e[k] > 0) &&
      [5,7,9,10,11,12].every(k=>Number.isFinite(e[k]) && e[k] >= 0 &&
        e[k] <= (k === 9 || k === 11 ? 12 : 100)))
}

function boatPre({day,venue,number,entries,grade,clock,ids,board_only=false,frozen_grade=false,header=""}) {
  const stadium = data.stadiums.find(s=>s.jcd===venue)
  if (!stadium) return null
  if (board_only && (entries.length !== 6 || ids.length !== 6 || new Set(ids).size !== 6 ||
      entries.some((e,i)=>!Array.isArray(e) || e[0] !== i+1 || e[1] !== ids[i]))) return null
  const fallback = board_only && ids.some(id=>!racers.has(id))
  if (fallback && !validFallback(entries)) return null
  const season = ['winter','spring','summer','autumn'][Math.floor(Number(day.slice(5,7))%12/3)]
  const hour = Number(clock.slice(0,2))
  const meta = [0,null,null,null,null,0,0,+(hour>=18),+(hour<=11),(number-6.5)/5.5,+['SG','G1'].includes(grade)]
  const ratings = model.version === 7 ?
    ratingFeatures(entries, header, id => racers.get(id)?.[5], features, venue) : null
  const slots = [], ctx = [], missing = []
  for (const e of entries) {
    const [frame,id] = e
    const a = racers.get(id)
    if (!a && !board_only) return null
    if (!a) missing.push(frame)
    // Match app.js getSlotRacer: B-card grade, no inferred age or racer history.
    const r = a ? {reg:id,ability:a[7],eff_wr:a[9],courses:a[11],entryChanges:a[15],
      features:features.racers[id],recent:features.recent[id],tactical:features.tactical[id]} : {reg:id}
    const ext = [...Array(8).fill(null), a?.[6]??null, (frozen_grade ? CLASS_MAP[a?.[4]] : CLASS_MAP[e[3]] ?? CLASS_MAP[a?.[4]]) ?? -.33]
    if (model.version === 7 && e.length >= 15) {
      ext[7] = e[14]
      ext[8] = e[13]
    }
    slots.push([frame,frame,e[5],null,e[7],e[9],e[10],e[11],e[12],e[8],ext,null,
      ...(ratings ? [ratings[frame - 1]] : [])])
    ctx.push(assembleModelContext(r,stadium,frame,frame,season,grade,null,null,
      local[id]?.[venue],a?.[3]===branches[Number(venue)-1],direct.counts[id]?.[venue]?.[frame-1],meta))
  }
  const tickets = (frozen_grade ? frozenBoat : boat)(model,slots,ctx).trifecta.map(([code,p])=>[...code.split('-').map(x=>Number(x)-1),p])
  return {mode:'pre',trifecta:tickets,missing}
}

function turfCard({card:r}) {
  const g = GRADE_ORD[r.grade]??2
  const ctx = [SURF_CODE[r.surf],r.dist,COND_CODE[r.cond]??0,g,...r.biases,
    logPrizeVal(r.prize,g),Number(/ハンデ/.test(r.wtc||''))]
  const entries = r.horses.map(h=>[h.u,h.w||1,SEX_CODE[h.sex]??0,h.age||4,h.wt??56,
    h.alw||0,h.blk||0,+(h.st==='栗東'),h.hw??null,h.hwd??null])
  return turf(model,ctx,entries,r.horses.map(h=>h.snap),true)
}

function score(r) {
  const result = isBoat ? boatPre(r) : turfCard(r)
  if (!result) return null
  const n = r.ids.length
  const ordered = result.trifecta.sort((a,b)=>a[0]-b[0]||a[1]-b[1]||a[2]-b[2])
  const pre = ordered.map(t=>t[3])
  if (isBoat && r.board_only) return result.missing.length ?
    {mode:result.mode,pre,missing_history:result.missing} : {mode:result.mode,pre}
  const sum = Array(n).fill(0), old = Array(n).fill(0)
  let total = 0
  const alt = ordered.map(([i,j,k,p],a)=>{
    const f = isBoat ? ratios[a] : result.mode==='live' ? 1 :
      Math.exp(.35*r.z[i]+.20*r.z[j]+.10*r.z[k])
    old[i]+=p
    sum[i]+=p*f
    total+=p*f
    return p*f
  })
  ordered.forEach(([i],a)=>{
    alt[a] *= isBoat ? old[i]/sum[i] : 1/total
  })
  return {mode:result.mode,pre,alt:result.mode==='live'?pre:alt}
}
process.stdout.write(JSON.stringify(races.map(score)))
