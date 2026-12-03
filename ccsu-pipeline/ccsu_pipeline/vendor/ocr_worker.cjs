// Local OCR only. The first run downloads Hindi/English models; images stay local.
const fs = require('node:fs');
const readline = require('node:readline');
const { createWorker, PSM } = require(process.env.INEXT_OCR_MODULE || 'tesseract.js');

(async () => {
  const cachePath = process.argv[2];
  fs.mkdirSync(cachePath, { recursive: true });
  const worker = await createWorker(['hin', 'eng'], 1, { cachePath });
  await worker.setParameters({ tessedit_pageseg_mode: PSM.AUTO });
  const lines = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
  try {
    for await (const line of lines) {
      if (!line.trim()) continue;
      let job;
      try {
        job = JSON.parse(line);
        const { data } = await worker.recognize(job.path, {}, { text: true, tsv: !!job.tsv });
        process.stdout.write(JSON.stringify({ id: job.id, text: data.text, confidence: data.confidence, tsv: data.tsv }) + '\n');
      } catch (error) {
        process.stdout.write(JSON.stringify({ id: job?.id, error: String(error) }) + '\n');
      }
    }
  } finally { await worker.terminate(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
