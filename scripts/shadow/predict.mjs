// Both experiments run outside the Pages bundle. No current race result fields.
import fs from 'node:fs'
import {predictRace as frozenBoat} from '../../boatrace/frozen/race-model-v6.mjs'
import {motorDayResets, ratingFeatures} from '../../boatrace/ratings.mjs'
import {HIGH_CLASS_RE, resolveExtWeightAge, resolveGradeP, resolveRaceGrade} from '../../boatrace/live-race.mjs'
import {CLASS_MAP, assembleModelContext, predictRace as boat} from '../../boatrace/race-model.mjs'
import {COND_CODE, GRADE_ORD, SEX_CODE, SURF_CODE, logPrizeVal, predictRace as turf} from '../../jra/frozen/race-model-v3.mjs'

const {app, races, candidate} = JSON.parse(fs.readFileSync(0, 'utf8'))
const read = name => JSON.parse(fs.readFileSync(app+'/data/'+name+'.json'))
const model = read('model_params')
const isBoat = app === 'boatrace'
const ratios = JSON.parse(fs.readFileSync(new URL('./b1.json', import.meta.url)))
const branches = '群馬 埼玉 東京 東京 東京 静岡 愛知 愛知 三重 福井 滋賀 大阪 兵庫 徳島 香川 岡山 広島 山口 山口 福岡 福岡 福岡 佐賀 長崎'.split(' ')
const data = isBoat && read('boatrace_data')
const features = isBoat && read('racer_features')
const local = isBoat && read('local_affinity')
const direct = isBoat && read('local_course_counts')
const table = isBoat && read('today_races')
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

function boatPre({day,venue,number,entries,grade,clock,ids,board_only=false,frozen_grade=false,header="", preview=null}, targetModel=model) {
  const stadium = data.stadiums.find(s=>s.jcd===venue)
  if (!stadium) return null
  if (board_only && (entries.length !== 6 || ids.length !== 6 || new Set(ids).size !== 6 ||
      entries.some((e,i)=>!Array.isArray(e) || e[0] !== i+1 || e[1] !== ids[i]))) return null
  const fallback = board_only && ids.some(id=>!racers.has(id))
  if (fallback && !validFallback(entries)) return null
  const season = ['winter','spring','summer','autumn'][Math.floor(Number(day.slice(5,7))%12/3)]
  const hour = Number(clock.slice(0,2))
  const env = preview?.pv ?? []
  const g = preview?.g ?? null
  const effGrade = g === 1 ? 'SG' : ([2, 6].includes(g) ? 'G1' : grade)
  const meta = [+(!!preview && HIGH_CLASS_RE.test(preview.sub || '')),
    env[0]??null,env[1]??null,env[2]??null,env[5]??null,0,0,+(hour>=18),+(hour<=11),
    (number-6.5)/5.5,resolveGradeP(g, effGrade)]
  const ratings = targetModel.version === 7 ?
    ratingFeatures(entries, header || preview?.sub || '', id => racers.get(id)?.[5], features, venue,
      motorDayResets(features, venue, day, table?.date === day ? table.venues[venue]?.flatMap(r => r[3]) : null)) : null
  const slots = [], ctx = [], missing = []
  for (const e of entries) {
    const [frame,id] = e
    const a = racers.get(id)
    if (!a && !board_only) return null
    if (!a) missing.push(frame)
    // Match app.js getSlotRacer: B-card grade, no inferred age or racer history.
    const r = a ? {reg:id,ability:a[7],eff_wr:a[9],courses:a[11],entryChanges:a[15],
      features:features.racers[id],recent:features.recent[id],tactical:features.tactical[id]} : {reg:id}
    const pb = preview?.b[frame - 1]
    const level = (frozen_grade ? CLASS_MAP[a?.[4]] : CLASS_MAP[e[3]] ?? CLASS_MAP[a?.[4]]) ?? -.33
    const [extWeight, extAge] = resolveExtWeightAge({
      modelVersion: targetModel.version ?? 6,
      hasOpenApiProgram: Boolean(pb),
      openapiWeight: pb?.[3] ?? null,
      openapiAge: pb?.[2] ?? null,
      bWeight: e.length >= 15 ? (e[14] ?? null) : null,
      bAge: e.length >= 15 ? (e[13] ?? null) : null,
      fanAge: a?.[6] ?? null,
    })
    const ext = pb ? [pb[4],pb[5],pb[6],pb[7],pb[8],pb[9],pb[10],extWeight,extAge,level] :
      [...Array(7).fill(null), extWeight, extAge, level]
    const pv = pb ? [pb[11],pb[12],pb[14],pb[15],pb[16],pb[17]] : null
    slots.push([frame,frame,e[5],pb?.[13]??null,e[7],e[9],e[10],e[11],e[12],e[8],ext,pv,
      ...(ratings ? [ratings[frame - 1]] : [])])
    ctx.push(assembleModelContext(r,stadium,frame,frame,season,effGrade,null,null,
      local[id]?.[venue],a?.[3]===branches[Number(venue)-1],direct.counts[id]?.[venue]?.[frame-1],meta))
  }
  const tickets = (frozen_grade ? frozenBoat : boat)(targetModel,slots,ctx).trifecta.map(([code,p])=>[...code.split('-').map(x=>Number(x)-1),p])
  return {mode:preview ? 'live' : 'pre',trifecta:tickets,missing}
}

function turfCard({card:r}) {
  const g = GRADE_ORD[r.grade]??2
  const ctx = [SURF_CODE[r.surf],r.dist,COND_CODE[r.cond]??0,g,...r.biases,
    logPrizeVal(r.prize,g),Number(/ハンデ/.test(r.wtc||''))]
  const entries = r.horses.map(h=>[h.u,h.w||1,SEX_CODE[h.sex]??0,h.age||4,h.wt??56,
    h.alw||0,h.blk||0,+(h.st==='栗東'),h.hw??null,h.hwd??null])
  return turf(model,ctx,entries,r.horses.map(h=>h.snap),true)
}

function orderedProbabilities(result) {
  return result.trifecta.sort((a,b)=>a[0]-b[0]||a[1]-b[1]||a[2]-b[2]).map(t=>t[3])
}

function score(r) {
  if (isBoat && candidate) {
    if (model.version !== 6 || candidate.version !== 7) throw new Error('Expected v6 Champion and v7 candidate')
    const options = {...r, board_only:true, frozen_grade:false}
    const champion = boatPre(options)
    const challenger = boatPre(options, candidate)
    if (!champion || !challenger) return null
    return {mode:champion.mode, pre:orderedProbabilities(champion), alt:orderedProbabilities(challenger)}
  }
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
