const ASSETS = new URL("./ocr-assets/", import.meta.url);
const idPattern = /(?<!\d)([2-6]\d{3})(?!\d)(?:\s*[/|:]?\s*([AB8][12]))?/gi;

function findRegistrations(data, roster) {
  const lines = data.blocks?.flatMap(block => block.paragraphs.flatMap(p => p.lines)) ?? [];
  const candidates = [];
  for (const line of lines) {
    for (const word of line.words) {
      for (const match of word.text.matchAll(idPattern)) {
        const reg = Number(match[1]);
        const grade = match[2]?.toUpperCase().replace("8", "B");
        if (!roster.has(reg) && !grade) continue;
        const { x0, y0, y1 } = word.bbox;
        candidates.push({ reg, grade, x: x0, y: (y0 + y1) / 2, confidence: word.confidence });
      }
    }
    // PSM can split the number and class into separate tokens or attach a slash.
    for (const match of line.text.matchAll(idPattern)) {
      const reg = Number(match[1]);
      const grade = match[2]?.toUpperCase().replace("8", "B");
      const word = line.words.find(item => item.text.includes(match[1]));
      if (!word || !grade) continue;
      const candidate = candidates.find(item => item.reg === reg && Math.abs(item.y - (word.bbox.y0 + word.bbox.y1) / 2) < 3);
      if (candidate) candidate.grade ||= grade;
      else candidates.push({ reg, grade, x: word.bbox.x0, y: (word.bbox.y0 + word.bbox.y1) / 2, confidence: word.confidence });
    }
  }
  return candidates;
}

export function extractLineup(data, roster, width, height) {
  const candidates = findRegistrations(data, roster).sort((a, b) => a.y - b.y);
  const groups = new Map();
  for (const seed of candidates) {
    const column = candidates.filter(item => Math.abs(item.x - seed.x) < width * .08);
    const rows = [];
    for (const item of column) {
      const current = rows.at(-1);
      if (!current || item.y - current.y > height * .017) rows.push(item);
      else if (item.reg !== current.reg && item.grade && !current.grade) rows[rows.length - 1] = item;
    }
    for (let start = 0; start <= rows.length - 6; start++) {
      const six = rows.slice(start, start + 6);
      if (new Set(six.map(item => item.reg)).size !== 6) continue;
      const spacing = six.slice(1).map((item, i) => item.y - six[i].y);
      const middle = [...spacing].sort((a, b) => a - b)[2];
      if (middle < height * .018 || spacing.some(gap => gap < middle * .5 || gap > middle * 1.65)) continue;
      const score = six.reduce((total, item) => total + (item.grade ? 30 : 0) + (roster.has(item.reg) ? 20 : 0)
        + Math.max(0, item.confidence) / 20, 0) - spacing.reduce((sum, gap) => sum + Math.abs(gap - middle) / middle * 15, 0);
      const key = six.map(item => item.reg).join(",");
      if (!groups.has(key) || groups.get(key).score < score) groups.set(key, { six, score });
    }
  }
  const [best, next] = [...groups.values()].sort((a, b) => b.score - a.score);
  const observed = [...new Set(candidates.map(candidate => candidate.reg))];
  return { entries: best && (!next || best.score - next.score >= 25) ? best.six : null, observed };
}

function equipmentColumn(data, entries) {
  const words = data.blocks?.flatMap(block => block.paragraphs.flatMap(p => p.lines.flatMap(line => line.words))) ?? [];
  const numbers = words.flatMap(word => {
    const token = word.text.trim().replace(",", ".");
    if (!/^\d{1,3}(?:\.\d{2})?$/.test(token)) return [];
    return [{ value: Number(token), rate: token.includes("."), confidence: word.confidence,
      y: (word.bbox.y0 + word.bbox.y1) / 2 }];
  }).sort((a, b) => a.y - b.y);
  const rowHeight = (entries[5].y - entries[0].y) / 5;
  const column = entries.map(({ y }) => {
    const fields = numbers.filter(n => n.y >= y - .30 * rowHeight && n.y <= y + .65 * rowHeight);
    if (fields.length !== 3 || fields.some(field => field.confidence < 40)) return null;
    const [number, top2, top3] = fields;
    if (number.rate || !top2.rate || !top3.rate || number.value < 1 || number.value > 199 ||
        top2.value < 0 || top3.value < top2.value || top3.value > 100) return null;
    if ([top2.y - number.y, top3.y - top2.y].some(distance => distance < .1 * rowHeight || distance > .4 * rowHeight)) return null;
    return [number.value, top2.value, top3.value];
  });
  return column.filter(Boolean).length >= 4 ? column : entries.map(() => null);
}

function releaseCanvas(canvas) {
  if (!canvas) return;
  canvas.width = 0;
  canvas.height = 0;
}

async function readEquipment(worker, image, entries) {
  const columns = [];
  for (const [left, right] of [[.687, .847], [.848, .979]]) {
    const canvas = draw(image, left, right);
    try {
      const { data } = await worker.recognize(canvas, {}, { blocks: true });
      columns.push(equipmentColumn(data, entries));
    } finally {
      releaseCanvas(canvas);
    }
  }
  return entries.map((entry, i) => ({ ...entry, motor: columns[0][i], hull: columns[1][i] }));
}

function draw(image, left, right) {
  const start = Math.floor(image.width * left);
  const cropped = Math.ceil(image.width * right) - start;
  const scale = Math.min(2, Math.min(2200 / image.height, 1400 / image.width));
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(cropped * scale));
  canvas.height = Math.max(1, Math.round(image.height * scale));
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#fff";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.filter = "grayscale(1)";
  ctx.drawImage(image, start, 0, cropped, image.height, 0, 0, canvas.width, canvas.height);
  return canvas;
}

export async function recognizeScreenshot(file, roster, progress) {
  if (!file.type.startsWith("image/") || file.size > 15 * 1024 * 1024) {
    throw new Error("15 MB以下のPNG・JPEG・WebPなどの画像を選択してください。");
  }
  const image = await createImageBitmap(file);
  let worker, thread;
  try {
    const { default: { createWorker, OEM, PSM } } = await import(new URL("tesseract.esm.min.js", ASSETS).href);
    // When start-up fails, tesseract.js can leave this call pending with its worker running.
    // Keep a handle to the thread, and end the wait from the error report.
    const NativeWorker = globalThis.Worker;
    let fail;
    const failed = new Promise((_, reject) => { fail = reject; });
    // Either promise may still reject when the other has settled the wait.
    failed.catch(() => {});
    globalThis.Worker = class extends NativeWorker {
      constructor(...args) {
        super(...args);
        thread = this;
      }
    };
    let starting;
    try {
      starting = createWorker("eng", OEM.LSTM_ONLY, {
        corePath: ASSETS.href,
        workerPath: new URL("worker.min.js", ASSETS).href,
        langPath: ASSETS.href,
        workerBlobURL: false,
        logger: ({ status, progress: fraction }) => {
          if (status === "recognizing text") progress(Math.round(fraction * 100));
        },
        errorHandler: fail,
      });
    } finally {
      globalThis.Worker = NativeWorker;
    }
    starting.catch(() => {});
    worker = await Promise.race([starting, failed]);
    await worker.setParameters({
      tessedit_pageseg_mode: PSM.SPARSE_TEXT,
      tessedit_char_whitelist: "0123456789AB/,.-:| ",
    });
    const observed = new Set();
    for (const [left, right] of [[.06, .46], [0, .65], [0, 1]]) {
      const canvas = draw(image, left, right);
      let result;
      try {
        const { data } = await worker.recognize(canvas, {}, { blocks: true });
        result = extractLineup(data, roster, canvas.width, canvas.height);
      } finally {
        releaseCanvas(canvas);
      }
      result.observed.forEach(reg => observed.add(reg));
      if (result.entries) {
        return { ...result, entries: await readEquipment(worker, image, result.entries) };
      }
    }
    return { entries: null, observed: [...observed] };
  } finally {
    image.close();
    if (worker) await worker.terminate();
    else thread?.terminate();
  }
}
