// @ts-check
// Search the DSH session logs (zstd-compressed JSONL, one frame per append) for
// regular expressions; used by tools/dev/ai_live_acceptance.py for S05 AC-13.
//   node scan-sessions.mjs <dsh-home> <patterns.json>   (a JSON array of regexes; a file,
//   because wsl.exe re-parses command-line arguments through a shell)
// Prints {"files": n, "records": n, "hits": {"<regex>": count}}.
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { zstdDecompressSync } from 'node:zlib'

const MAGIC = Buffer.from([0x28, 0xb5, 0x2f, 0xfd])

/** @param {string} dir @returns {string[]} */
function logs(dir) {
  /** @type {string[]} */
  const found = []
  for (const name of readdirSync(dir)) {
    const path = join(dir, name)
    if (statSync(path).isDirectory()) found.push(...logs(path))
    else if (name.endsWith('.jsonl.zstd') || name.endsWith('.jsonl')) found.push(path)
  }
  return found
}

/** @param {string} path */
function decode(path) {
  const buf = readFileSync(path)
  if (!path.endsWith('.zstd')) return buf.toString('utf8')
  /** @type {number[]} */
  const starts = []
  for (let i = buf.indexOf(MAGIC); i >= 0; i = buf.indexOf(MAGIC, i + 1)) starts.push(i)
  return starts.map((s, k) => zstdDecompressSync(buf.subarray(s, starts[k + 1] ?? buf.length)).toString('utf8')).join('')
}

const [home, patternFile] = process.argv.slice(2)
if (!home || !patternFile) throw new Error('usage: scan-sessions.mjs <dsh-home> <patterns.json>')
/** @type {string[]} */
const patterns = JSON.parse(readFileSync(patternFile, 'utf8'))
const files = logs(join(home, 'sessions'))
const text = files.map(decode).join('\n')
/** @type {Record<string, number>} */
const hits = {}
for (const p of patterns) hits[p] = (text.match(new RegExp(p, 'g')) ?? []).length
console.log(JSON.stringify({ files: files.length, records: text.split('\n').filter(Boolean).length, hits }))
