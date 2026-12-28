import fs from "node:fs";
import { performance } from "node:perf_hooks";

const [, , wasmPath, manifestPath, warmupStr, itersStr] = process.argv;
if (!wasmPath || !manifestPath || !warmupStr || !itersStr) {
  console.error("usage: node wasm_node.mjs <wasm> <manifest.tsv> <warmup> <iters>");
  process.exit(2);
}
const warmup = Number(warmupStr);
const iters = Number(itersStr);
if (!Number.isInteger(warmup) || warmup < 0 || !Number.isInteger(iters) || iters < 1) {
  console.error("warmup must be an integer >= 0 and iters must be an integer >= 1");
  process.exit(2);
}

const wasmBytes = fs.readFileSync(wasmPath);
const { instance } = await WebAssembly.instantiate(wasmBytes, {});
const ex = instance.exports;
if (typeof ex.__wasm_call_ctors === "function") {
  ex.__wasm_call_ctors();
}
if (
  typeof ex.blood_alloc !== "function" ||
  typeof ex.blood_free !== "function" ||
  typeof ex.ktx_bench_decode !== "function" ||
  typeof ex.ktx_bench_decode_sha256 !== "function"
) {
  console.error("missing required WASM exports");
  process.exit(1);
}

const lines = fs
  .readFileSync(manifestPath, "utf8")
  .split(/\r?\n/)
  .filter((l) => l.length > 0);

const jobs = lines.map((line) => {
  const [id, suite, filePath, levelStr] = line.split("\t");
  return { id, suite, filePath, data: fs.readFileSync(filePath), level: Number(levelStr) >>> 0 };
});

function stageBytes(buf) {
  const len = buf.byteLength;
  const ptr = ex.blood_alloc(len, 16) >>> 0;
  if (ptr === 0 && len > 0) throw new Error("blood_alloc failed");
  new Uint8Array(ex.memory.buffer, ptr, len).set(buf);
  return ptr;
}

function toHex(view) {
  let out = "";
  for (let i = 0; i < view.length; i++) out += view[i].toString(16).padStart(2, "0");
  return out;
}

function median(arr) {
  const s = [...arr].sort((a, b) => a - b);
  const n = s.length;
  return n === 0 ? 0 : n % 2 === 1 ? s[n >> 1] : 0.5 * (s[(n >> 1) - 1] + s[n >> 1]);
}

const digestPtr = ex.blood_alloc(32, 8) >>> 0;
if (digestPtr === 0) throw new Error("digest alloc failed");

// Pre-stage unique file buffers once in linear memory so timing measures decode, not JS memcpy.
const fileCache = new Map();
for (const job of jobs) {
  if (!fileCache.has(job.filePath)) {
    const ptr = stageBytes(job.data);
    fileCache.set(job.filePath, { ptr, len: job.data.byteLength });
  }
  job.staged = fileCache.get(job.filePath);
}

const hashes = new Array(jobs.length);
let totalBytes = 0;
let uastcBytes = 0;
let etc1sBytes = 0;

for (let w = 0; w < Math.max(1, warmup); w++) {
  totalBytes = 0;
  uastcBytes = 0;
  etc1sBytes = 0;
  for (let i = 0; i < jobs.length; i++) {
    const job = jobs[i];
    const nBig = ex.ktx_bench_decode_sha256(job.staged.ptr, job.staged.len, job.level, digestPtr, 32);
    if (nBig < 0n) {
      console.error(`wasm decode failed: ${job.id}`);
      process.exit(1);
    }
    const n = Number(nBig);
    totalBytes += n;
    if (job.suite === "ktx2_uastc_zstd") uastcBytes += n;
    else if (job.suite === "ktx2_etc1s_basislz") etc1sBytes += n;
    if (w === 0) {
      hashes[i] = toHex(new Uint8Array(ex.memory.buffer, digestPtr, 32));
    }
  }
}

const totalMs = [];
const uastcMs = [];
const etc1sMs = [];
let sink = 0n;

for (let it = 0; it < iters; it++) {
  let tu = 0;
  let te = 0;
  const t0 = performance.now();
  for (let i = 0; i < jobs.length; i++) {
    const job = jobs[i];
    const j0 = performance.now();
    const res = ex.ktx_bench_decode(job.staged.ptr, job.staged.len, job.level);
    const j1 = performance.now();
    if (res < 0n) {
      console.error(`wasm decode failed iter=${it}: ${job.id}`);
      process.exit(1);
    }
    const dt = j1 - j0;
    if (job.suite === "ktx2_uastc_zstd") tu += dt;
    else if (job.suite === "ktx2_etc1s_basislz") te += dt;
    sink = (sink + res) & 0xffffffffffffffffn;
  }
  const t1 = performance.now();
  totalMs.push(t1 - t0);
  uastcMs.push(tu);
  etc1sMs.push(te);
}

for (const { ptr, len } of fileCache.values()) ex.blood_free(ptr, len);
ex.blood_free(digestPtr, 32);

if (sink === 0xdeadbeefn) console.log("impossible");
console.log(
  `SUMMARY\t${median(totalMs).toFixed(4)}\t${totalBytes}\t${median(uastcMs).toFixed(4)}\t${uastcBytes}\t${median(etc1sMs).toFixed(4)}\t${etc1sBytes}`,
);
for (let i = 0; i < jobs.length; i++) {
  console.log(`HASH\t${jobs[i].id}\t${hashes[i]}`);
}
